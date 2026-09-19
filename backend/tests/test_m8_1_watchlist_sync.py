"""M8.1 编排与数据测试：自选股新闻同步、additive API、优先刷新与失败隔离。

全部离线：stub provider（零网络、零凭证、零 OpenD）。
覆盖任务包 §12「编排与数据测试」：
- 无 MoveEvent 时周期同步仍写入 NewsItem；
- 同一文章跨轮次/跨 Provider 去重，不重复入库；
- Incident priority refresh 有 cooldown、不绕过 limiter；
- 一个 Provider 失败时其他 Provider/REST/WS 继续工作；
- `last_successful_sync` 不因失败刷新；
- 旧数据库、旧 API 参数、旧 mock 模式无重大回归。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.core.config import NewsConfig, Settings
from app.db.database import init_db, list_news_items, upsert_news_items
from app.models.event import MoveEvent
from app.models.news import NewsItem, normalized_title
from app.providers.news_base import SymbolNewsProvider
from app.services.news_deduper import NewsDeduper
from app.services.provider_status import (
    ROLE_NEWS_PRIMARY,
    ROLE_NEWS_SUPPLEMENT,
    ProviderStatusRegistry,
)
from app.services.watchlist_sync import WatchlistNewsSyncService, pick_interval

NOW = datetime(2026, 9, 11, 15, 0, tzinfo=timezone.utc)


def _news(
    news_id: str,
    *,
    provider: str = "alpaca",
    title: str = "LITE Reports Fourth Quarter Earnings Results",
    url: str | None = "https://example.invalid/story-1",
    published: datetime | None = None,
    related: list[str] | None = None,
) -> NewsItem:
    moment = published or NOW - timedelta(minutes=5)
    return NewsItem(
        id=news_id,
        provider=provider,
        provider_id=news_id.split(":")[-1],
        source="PR Newswire" if provider == "alpaca" else "Reuters",
        title=title,
        normalized_title=normalized_title(title),
        url=url,
        published_at_utc=moment,
        related_symbols=related if related is not None else ["LITE"],
        fetched_at_utc=moment,
    )


class StubSymbolProvider(SymbolNewsProvider):
    """离线 stub：记录调用、可注入错误与限流计数。"""

    def __init__(
        self,
        *,
        name: str = "stub",
        items: list[NewsItem] | None = None,
        error: Exception | None = None,
        configured: bool = True,
        limiter=None,
    ) -> None:
        self.name = name
        self.items = list(items or [])
        self.error = error
        self.configured = configured
        self.limiter = limiter
        self.calls: list[dict] = []
        self.limiter_calls = 0
        self.closed = False

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        self.closed = True

    async def fetch_symbols(self, symbols, *, since, until, max_items):
        self.calls.append(
            {"symbols": list(symbols), "since": since, "until": until, "max_items": max_items}
        )
        if self.limiter is not None:
            self.limiter_calls += 1
            await self.limiter.acquire()
        if self.error is not None:
            raise self.error
        return [item.model_copy(deep=True) for item in self.items]


class RecordingHub:
    def __init__(self) -> None:
        self.payloads: list[dict] = []

    def broadcast(self, payload: dict) -> int:
        self.payloads.append(payload)
        return 1


def _service(
    tmp_path,
    *,
    primary,
    supplement=None,
    clock=lambda: NOW,
    config: NewsConfig | None = None,
    hub=None,
    symbols=("LITE", "GLW", "CRWV"),
):
    db_path = tmp_path / "market.db"
    init_db(db_path)
    cfg = config or NewsConfig()
    registry = ProviderStatusRegistry(clock=clock)
    registry.register(
        ROLE_NEWS_PRIMARY,
        getattr(primary, "name", "stub"),
        selected=primary is not None,
        configured=getattr(primary, "configured", True),
        stale_after_seconds=600,
    )
    registry.register(
        ROLE_NEWS_SUPPLEMENT,
        getattr(supplement, "name", "disabled"),
        selected=supplement is not None,
        configured=getattr(supplement, "configured", True),
        stale_after_seconds=600,
    )
    service = WatchlistNewsSyncService(
        config=cfg,
        mode="cloud",
        primary=primary,
        supplement=supplement,
        watchlist_symbols=list(symbols),
        db_path=db_path,
        registry=registry,
        deduper=NewsDeduper(cfg.dedup_similarity),
        hub=hub,
        clock=clock,
        monotonic=lambda: clock().timestamp(),
        random_fn=lambda: 0.5,  # 抖动固定，测试可确定
    )
    return service, db_path, registry


# ---------------- 周期同步 ----------------


def test_sync_writes_news_without_any_move_event(tmp_path) -> None:
    item = _news("alpaca:1")
    primary = StubSymbolProvider(name="alpaca", items=[item])
    service, db_path, registry = _service(tmp_path, primary=primary)

    outcome = asyncio.run(service.sync_once())

    assert outcome["written"] == 1
    stored = list_news_items(db_path, limit=10)
    assert [row.id for row in stored] == ["alpaca:1"]
    assert stored[0].related_symbols == ["LITE"]
    entry = registry.entry(ROLE_NEWS_PRIMARY)
    assert entry is not None and entry.last_success_at_utc == NOW
    assert primary.calls[0]["symbols"] == ["LITE", "GLW", "CRWV"]
    # 主源必须使用有界窗口
    assert primary.calls[0]["since"] < primary.calls[0]["until"]


def test_sync_dedupes_across_rounds_and_across_providers(tmp_path) -> None:
    shared_url = "https://example.invalid/same-story"
    primary_item = _news("alpaca:1", url=shared_url)
    supplement_item = _news(
        "finnhub:9",
        provider="finnhub",
        url=shared_url,
        related=["LITE"],
    )
    primary = StubSymbolProvider(name="alpaca", items=[primary_item])
    supplement = StubSymbolProvider(name="finnhub", items=[supplement_item])
    service, db_path, _registry = _service(tmp_path, primary=primary, supplement=supplement)

    first = asyncio.run(service.sync_once())
    second = asyncio.run(service.sync_once())

    stored = list_news_items(db_path, limit=10)
    assert len(stored) == 1  # 跨 Provider 同一文章只入库一次
    assert first["written"] == 1
    assert first["skipped_duplicates"] >= 1
    assert second["written"] == 0  # 跨轮次幂等


def test_sync_provider_failure_is_isolated_and_does_not_touch_last_success(tmp_path) -> None:
    from app.providers.errors import REASON_PROVIDER_ERROR, ProviderError

    failing = StubSymbolProvider(
        name="alpaca", error=ProviderError("alpaca 上游 500", reason_code=REASON_PROVIDER_ERROR)
    )
    healthy = StubSymbolProvider(name="finnhub", items=[_news("finnhub:7")])
    service, db_path, registry = _service(tmp_path, primary=failing, supplement=healthy)

    outcome = asyncio.run(service.sync_once())

    primary_entry = registry.entry(ROLE_NEWS_PRIMARY)
    supplement_entry = registry.entry(ROLE_NEWS_SUPPLEMENT)
    assert primary_entry is not None and primary_entry.last_success_at_utc is None
    assert primary_entry.reason_code == REASON_PROVIDER_ERROR
    assert primary_entry.last_attempt_at_utc == NOW
    assert supplement_entry is not None and supplement_entry.last_success_at_utc == NOW
    assert outcome["written"] == 1  # 健康的补充源照常写入
    assert [row.id for row in list_news_items(db_path, limit=10)] == ["finnhub:7"]


def test_sync_backoff_defers_failing_provider_but_keeps_healthy_one(tmp_path) -> None:
    from app.providers.errors import ProviderError

    failing = StubSymbolProvider(name="alpaca", error=ProviderError("boom"))
    healthy = StubSymbolProvider(name="finnhub", items=[_news("finnhub:8")])
    service, _db, registry = _service(tmp_path, primary=failing, supplement=healthy)

    asyncio.run(service.sync_once())
    asyncio.run(service.sync_once())

    assert len(failing.calls) == 1  # 第二次进入退避，不再调用失败的 provider
    # Phase B 契约：主源仍是整批调用；补充源改为**逐 symbol** 独立预算调用，
    # 因此每轮 = round size(2) 次独立请求，而不是 old batch-call 的 2 次总计。
    assert all(len(call["symbols"]) == 1 for call in healthy.calls)
    assert len(healthy.calls) == 4  # 2 轮 × 2 只，退避不影响健康源继续真实工作
    entry = registry.entry(ROLE_NEWS_PRIMARY)
    assert entry is not None and entry.limited is True


def test_sync_skips_when_credentials_missing_without_calling_provider(tmp_path) -> None:
    missing = StubSymbolProvider(name="alpaca", items=[_news("alpaca:2")], configured=False)
    service, db_path, registry = _service(tmp_path, primary=missing)

    outcome = asyncio.run(service.sync_once())

    assert missing.calls == []
    assert outcome["written"] == 0
    assert list_news_items(db_path, limit=10) == []
    entry = registry.entry(ROLE_NEWS_PRIMARY)
    assert entry is not None and entry.configured is False
    assert entry.status == "credentials_missing"


def test_sync_broadcasts_only_when_something_was_written(tmp_path) -> None:
    hub = RecordingHub()
    primary = StubSymbolProvider(name="alpaca", items=[_news("alpaca:3")])
    service, _db, _registry = _service(tmp_path, primary=primary, hub=hub)

    asyncio.run(service.sync_once())
    asyncio.run(service.sync_once())

    assert len(hub.payloads) == 1
    assert hub.payloads[0]["type"] == "news_updated"
    assert hub.payloads[0]["data"]["written"] == 1


def test_sync_rotation_advances_for_supplement(tmp_path) -> None:
    """Phase B 契约：补充源每轮按公平队列选 2 只，且每只是独立请求。

    旧断言按 batch-call 语义（一轮一次多 symbol 调用）与纯索引轮转；新契约下
    每只 ticker 有自己的请求与预算，轮转依据是成功 coverage query 的
    `last_checked_at_utc`（未检查者优先、其次最旧），因此断言改为逐 symbol 序列。
    """
    primary = StubSymbolProvider(name="alpaca", items=[])
    supplement = StubSymbolProvider(name="finnhub", items=[])
    config = NewsConfig(finnhub_symbols_per_round=2)
    now = {"value": NOW}

    def clock() -> datetime:
        return now["value"]

    service, _db, _registry = _service(
        tmp_path, primary=primary, supplement=supplement, config=config, clock=clock
    )

    asyncio.run(service.sync_once())
    first_round = [call["symbols"][0] for call in supplement.calls]
    now["value"] = NOW + timedelta(seconds=60)  # 真实调度两轮之间时间会前进
    asyncio.run(service.sync_once())
    second_round = [call["symbols"][0] for call in supplement.calls][len(first_round):]

    assert len(first_round) == 2  # round size = 2，但每只是独立请求
    assert len(second_round) == 2
    assert first_round == ["LITE", "GLW"]  # 未检查者按 watchlist 稳定顺序优先
    assert second_round == ["CRWV", "LITE"]  # 尾部 ticker 不被饿死，轮转真实推进
    assert set(first_round) != set(second_round)


# ---------------- 优先刷新 ----------------


def test_priority_refresh_respects_cooldown_and_limiter(tmp_path) -> None:
    class Limiter:
        def __init__(self) -> None:
            self.count = 0

        async def acquire(self) -> None:
            self.count += 1

    limiter = Limiter()
    primary = StubSymbolProvider(name="alpaca", items=[_news("alpaca:4")], limiter=limiter)
    service, _db, _registry = _service(tmp_path, primary=primary)

    accepted = service.request_priority(["LITE"], reason="incident")
    rejected = service.request_priority(["LITE"], reason="incident")
    assert accepted == ["LITE"]
    assert rejected == []  # cooldown 内不再受理
    assert service.metrics()["priority_skipped"] == 1

    assert asyncio.run(service.refresh_symbols_now(["LITE"], timeout=5)) is None  # cooldown 内
    assert primary.calls == []
    assert limiter.count == 0

    # cooldown 过后再次受理，并遵守 limiter
    later = NOW + timedelta(seconds=120)
    service._clock = lambda: later  # noqa: SLF001 - 测试用时间推进
    refreshed = asyncio.run(service.refresh_symbols_now(["LITE"], timeout=5))
    assert refreshed is not None and refreshed["written"] == 1
    assert len(primary.calls) == 1
    assert limiter.count == 1


def test_pick_interval_uses_regular_default_when_session_unknown() -> None:
    assert pick_interval(regular=120, prepost=300, closed=900, session=None) == (120.0, "UNKNOWN")
    assert pick_interval(regular=120, prepost=300, closed=900, session="PRE") == (300.0, "PRE")
    assert pick_interval(regular=120, prepost=300, closed=900, session="REGULAR") == (120.0, "REGULAR")
    assert pick_interval(regular=120, prepost=300, closed=900, session="CLOSED") == (900.0, "CLOSED")


# ---------------- additive /api/news ----------------


def _app_with_news(tmp_path, rows: list[NewsItem]):
    settings = Settings(
        database_path=str(tmp_path / "api.db"),
        log_dir=str(tmp_path / "logs"),
    )
    db_path = settings.database_path
    init_db(db_path)
    upsert_news_items(db_path, rows)
    from app.main import create_app

    return create_app(settings), db_path


def _rows() -> list[NewsItem]:
    alpaca = _news(
        "alpaca:10",
        title="NVDA unveils next-generation GPU roadmap",
        url="https://example.invalid/a",
        published=NOW - timedelta(minutes=5),
        related=["NVDA"],
    )
    finnhub = _news(
        "finnhub:11",
        provider="finnhub",
        title="LITE Reports Fourth Quarter Earnings Results",
        url="https://example.invalid/b",
        published=NOW - timedelta(minutes=10),
        related=["LITE"],
    )
    flash = _news(
        "wallstreetcn:12",
        provider="wallstreetcn",
        title="Fed minutes point to patience on rate cuts",
        url="https://example.invalid/c",
        published=NOW - timedelta(minutes=20),
        related=[],
    )
    return [
        alpaca.model_copy(update={"source": "PR Newswire"}),
        finnhub.model_copy(update={"source": "Reuters"}),
        flash.model_copy(update={"source": "华尔街见闻"}),
    ]


def test_news_api_additive_filters_and_backward_compat(tmp_path) -> None:
    app, _db = _app_with_news(tmp_path, _rows())
    with TestClient(app) as client:
        # 旧参数语义不变
        legacy = client.get("/api/news?limit=2").json()
        assert legacy["limit"] == 2 and legacy["count"] == 2
        assert client.get("/api/news?symbol=LITE").json()["count"] == 1
        # 多 symbol（与 symbol 取并集）
        multi = client.get("/api/news?symbols=NVDA,LITE").json()
        assert multi["count"] == 2
        union = client.get("/api/news?symbol=NVDA&symbols=LITE").json()
        assert union["count"] == 2
        # provider / source 过滤
        assert client.get("/api/news?provider=alpaca").json()["count"] == 1
        assert client.get("/api/news?source=reuters").json()["count"] == 1
        # since 过滤（UTC）：NOW-15min 只保留 -5min 与 -10min 两条
        cutoff = (NOW - timedelta(minutes=15)).isoformat().replace("+00:00", "Z")
        since = client.get(f"/api/news?since={cutoff}").json()
        assert since["count"] == 2
        assert all(row["published_at_utc"] >= cutoff.replace("Z", "+00:00") for row in since["news"])
        # watchlist=true 只返回自选股相关（华尔街见闻那条 related_symbols=[] 被排除）
        watch = client.get("/api/news?watchlist=true").json()
        assert watch["count"] == 2
        assert all(row["related_symbols"] for row in watch["news"])
        # 非法值必须 4xx，不静默忽略
        assert client.get("/api/news?since=yesterday").status_code == 400
        assert client.get("/api/news?provider=unknown").status_code == 400
        assert client.get("/api/news?limit=0").status_code == 422
        # 排序仍为 published_at_utc DESC
        ordered = [row["published_at_utc"] for row in client.get("/api/news").json()["news"]]
        assert ordered == sorted(ordered, reverse=True)


def test_news_provider_status_and_runtime_status_expose_mode_and_providers(tmp_path) -> None:
    app, _db = _app_with_news(tmp_path, _rows())
    with TestClient(app) as client:
        payload = client.get("/api/news-provider-status").json()
        # 旧键保持
        assert set(payload["provider_statuses"].keys()) == {"search", "flash"}
        assert payload["mode"] == "mock"
        roles = {entry["role"]: entry for entry in payload["providers"]}
        assert set(roles) == {"quote", "news_primary", "news_supplement", "flash"}
        assert all(entry["provider"] != "moomoo" for entry in payload["providers"])

        runtime = client.get("/api/runtime-status").json()
        assert runtime["mode"] == "mock"
        assert len(runtime["providers"]) == 4
        assert runtime["news"]["sync"]["enabled"] is False  # mock 模式没有云同步源
        assert json.dumps(runtime)  # 全部字段可 JSON 序列化


# ---------------- 调查链使用已存储新闻 ----------------


def test_investigation_uses_stored_news_without_provider_search(tmp_path) -> None:
    """搜索 provider 不可用时，已存储 NewsItem 仍能形成 DIRECT 催化（M8.1 语义）。"""
    from app.main import create_app

    settings = Settings(
        database_path=str(tmp_path / "investigate.db"),
        log_dir=str(tmp_path / "logs"),
    )
    db_path = settings.database_path
    init_db(db_path)
    stored = _news(
        "alpaca:21",
        title="LITE Reports Fourth Quarter and Full Year Earnings Results",
        url="https://example.invalid/lite-earnings",
        published=datetime.now(timezone.utc) - timedelta(minutes=3),
        related=["LITE"],
    )
    upsert_news_items(db_path, [stored])

    class EmptySearch:
        name = "alpaca"
        configured = True

        async def connect(self) -> None:
            return None

        async def close(self) -> None:
            return None

        async def search(self, query: str, limit: int = 10):
            return []

    app = create_app(settings, news_search_provider=EmptySearch())
    with TestClient(app) as client:
        move = MoveEvent(
            id="mv-stored-news",
            symbol="LITE",
            detected_at_utc=datetime.now(timezone.utc),
            price=118.4,
            direction="UP",
            move_type="DAILY",
            change_1m_pct=None,
            change_5m_pct=4.2,
            change_15m_pct=None,
            change_day_pct=5.1,
            gap_pct=None,
            triggered_rules=["daily_up"],
            created_at_utc=datetime.now(timezone.utc),
        )
        result = asyncio.run(app.state.news_service.ensure_for_move(move, broadcast=False))

    market_event = result["market_event"]
    assert market_event is not None
    assert market_event["catalyst_type"] == "DIRECT"
    assert "alpaca:21" in [ref["news_id"] for ref in market_event["evidence"]]
    assert "LITE" in market_event["headline"]


def test_mock_mode_startup_has_no_cloud_dependencies(tmp_path) -> None:
    """旧 mock 模式零回归：启动成功、无云同步源、无 OpenD。"""
    from app.main import create_app

    settings = Settings(
        database_path=str(tmp_path / "mock.db"),
        log_dir=str(tmp_path / "logs"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        assert client.get("/api/news-provider-status").json()["mode"] == "mock"
        assert app.state.news_sync_service.enabled is False
        assert client.get("/api/quotes").status_code == 200
