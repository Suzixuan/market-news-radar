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
import sqlite3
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
    ROLE_NEWS_MOOMOO,
    ROLE_NEWS_SEC,
    ProviderStatusRegistry,
)
from app.services.watchlist_sync import WatchlistNewsSyncService, pick_interval
from app.services.news_cursor_store import NewsCursorStore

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
    cursor_store=None,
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
        cursor_store=cursor_store,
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


def test_primary_batches_all_watchlist_symbols_without_starving_tail(tmp_path) -> None:
    symbols = tuple(f"T{i:02d}" for i in range(45))
    primary = StubSymbolProvider(name="alpaca", items=[])
    config = NewsConfig(alpaca_symbols_per_request=20)
    service, _, registry = _service(
        tmp_path,
        primary=primary,
        symbols=symbols,
        config=config,
    )

    outcome = asyncio.run(service.sync_once())

    assert outcome["primary"]["status"] == "ok"
    assert [call["symbols"] for call in primary.calls] == [
        list(symbols[:20]),
        list(symbols[20:40]),
        list(symbols[40:]),
    ]
    assert {symbol for call in primary.calls for symbol in call["symbols"]} == set(symbols)
    entry = registry.entry(ROLE_NEWS_PRIMARY)
    assert entry is not None and entry.last_success_at_utc == NOW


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
    with sqlite3.connect(db_path) as conn:
        observations = conn.execute(
            "SELECT article_id, canonical_news_id FROM news_observations ORDER BY article_id"
        ).fetchall()
    assert observations == [("alpaca:1", "alpaca:1"), ("finnhub:9", "alpaca:1")]


def test_same_round_title_cluster_keeps_each_provider_observation(tmp_path) -> None:
    shared = "Company Announces Major Contract"
    primary = StubSymbolProvider(name="alpaca", items=[
        _news("alpaca:cluster", title=shared, url="https://example.invalid/a"),
        _news("finnhub:cluster", provider="finnhub", title=shared,
              url="https://example.invalid/b"),
    ])
    service, db_path, _ = _service(tmp_path, primary=primary)
    asyncio.run(service.sync_once())
    with sqlite3.connect(db_path) as conn:
        observations = conn.execute(
            "SELECT article_id, canonical_news_id FROM news_observations ORDER BY article_id"
        ).fetchall()
    assert len(observations) == 2
    assert observations[0][1] == observations[1][1]


def test_sync_same_article_id_persists_content_revision_but_not_timestamp_only(tmp_path) -> None:
    original = _news("alpaca:revision").model_copy(
        update={"raw_text": "LITE says the outage will last two weeks."}
    )
    primary = StubSymbolProvider(name="alpaca", items=[original])
    service, db_path, _registry = _service(tmp_path, primary=primary)
    assert asyncio.run(service.sync_once())["written"] == 1

    timestamp_only = original.model_copy(
        update={"source_updated_at_utc": NOW + timedelta(minutes=1)}
    )
    primary.items = [timestamp_only]
    assert asyncio.run(service.sync_once())["written"] == 0

    revised = timestamp_only.model_copy(
        update={"raw_text": "LITE says the outage will now last six weeks."}
    )
    primary.items = [revised]
    assert asyncio.run(service.sync_once())["written"] == 1
    stored = list_news_items(db_path, limit=10)
    assert stored[0].raw_text == "LITE says the outage will now last six weeks."
    assert stored[0].fetched_at_utc == original.fetched_at_utc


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


def test_persisted_cursors_resume_bounded_backfill_and_fair_rotation(tmp_path) -> None:
    now = {"value": NOW}
    clock = lambda: now["value"]
    cursor_path = tmp_path / "collector-state.sqlite"
    primary = StubSymbolProvider(name="alpaca", items=[])
    supplement = StubSymbolProvider(name="finnhub", items=[])
    service, db_path, _ = _service(
        tmp_path, primary=primary, supplement=supplement, clock=clock,
        cursor_store=NewsCursorStore(cursor_path),
    )
    asyncio.run(service.sync_once())
    cursors = NewsCursorStore(cursor_path).snapshot()
    assert cursors[(ROLE_NEWS_PRIMARY, "*")][1] == NOW
    assert cursors[(ROLE_NEWS_SUPPLEMENT, "LITE")][1] == NOW
    assert cursors[(ROLE_NEWS_SUPPLEMENT, "GLW")][1] == NOW

    now["value"] = NOW + timedelta(hours=26)
    gap_item = _news(
        "alpaca:gap", title="LITE Announces a New Contract",
        url="https://example.invalid/gap", published=NOW + timedelta(hours=1),
    )
    primary = StubSymbolProvider(name="alpaca", items=[gap_item])
    supplement = StubSymbolProvider(name="finnhub", items=[])
    resumed, _, _ = _service(
        tmp_path, primary=primary, supplement=supplement, clock=clock,
        cursor_store=NewsCursorStore(cursor_path),
    )
    asyncio.run(resumed.sync_once())
    assert primary.calls[0]["since"] == NOW - timedelta(minutes=10)
    assert primary.calls[0]["until"] == NOW + timedelta(hours=23, minutes=50)
    assert [call["symbols"][0] for call in supplement.calls] == ["CRWV", "LITE"]
    assert supplement.calls[1]["since"] == now["value"] - timedelta(hours=24)
    snapshot = NewsCursorStore(cursor_path).snapshot()
    assert snapshot[(ROLE_NEWS_SUPPLEMENT, "LITE")][1] == NOW
    assert snapshot[(ROLE_NEWS_SUPPLEMENT + ":recent", "LITE")][1] == now["value"]
    assert NewsCursorStore(cursor_path).snapshot()[(ROLE_NEWS_PRIMARY, "*")][1] == primary.calls[0]["until"]
    asyncio.run(resumed.sync_once())
    assert len(list_news_items(db_path, limit=20)) == 1


def test_capped_provider_result_does_not_claim_coverage(tmp_path) -> None:
    cursor = NewsCursorStore(tmp_path / "collector-state.sqlite")
    primary = StubSymbolProvider(name="alpaca", items=[_news("alpaca:cap")])
    cfg = NewsConfig(alpaca_page_limit=1, alpaca_max_pages=1)
    service, _, registry = _service(
        tmp_path, primary=primary, config=cfg, cursor_store=cursor,
    )
    result = asyncio.run(service.sync_once())
    assert result["primary"]["status"] == "limited"
    assert cursor.snapshot()[(ROLE_NEWS_PRIMARY, "*")][1] is None
    assert registry.entry(ROLE_NEWS_PRIMARY).as_json(NOW)["health_state"] == "degraded"


def test_dense_primary_batch_shrinks_without_skipping_other_batch(tmp_path) -> None:
    class DenseAlpaca(StubSymbolProvider):
        async def fetch_symbols(self, symbols, *, since, until, max_items):
            self.calls.append({"symbols": list(symbols), "since": since, "until": until,
                               "max_items": max_items})
            rows = [item for item in self.items
                    if since <= item.published_at_utc <= until
                    and set(item.related_symbols).intersection(symbols)]
            rows.sort(key=lambda item: item.published_at_utc, reverse=True)
            return rows[:max_items]

    items = [
        _news(f"alpaca:dense-{index}", title=f"LITE Event {index}",
              url=f"https://example.invalid/dense-{index}",
              published=NOW - timedelta(hours=24) + timedelta(minutes=3 * index))
        for index in range(150)
    ]
    items.append(_news("alpaca:glw", title="GLW Reports New Contract",
                       url="https://example.invalid/glw", related=["GLW"]))
    primary = DenseAlpaca(name="alpaca", items=items)
    cursor = NewsCursorStore(tmp_path / "collector-state.sqlite")
    service, db_path, _ = _service(
        tmp_path, primary=primary, symbols=("LITE", "GLW"), cursor_store=cursor,
        config=NewsConfig(alpaca_page_limit=10, alpaca_max_pages=10,
                          alpaca_symbols_per_request=1),
    )

    first = asyncio.run(service.sync_once())
    assert first["primary"]["status"] == "backfill"
    assert [call["until"] for call in primary.calls[:4]] == [
        NOW, NOW - timedelta(hours=12), NOW - timedelta(hours=18),
        NOW - timedelta(hours=21),
    ]
    assert primary.calls[4]["symbols"] == ["GLW"]
    assert cursor.snapshot()[(ROLE_NEWS_PRIMARY, "*")][1] == NOW - timedelta(hours=21)

    second = asyncio.run(service.sync_once())
    assert second["primary"]["status"] == "ok"
    assert cursor.snapshot()[(ROLE_NEWS_PRIMARY, "*")][1] == NOW
    with sqlite3.connect(db_path) as conn:
        total, unique = conn.execute("SELECT count(*), count(DISTINCT id) FROM news_items").fetchone()
    assert total == unique


def test_finnhub_dense_window_shrinks_before_advancing_cursor(tmp_path) -> None:
    class DenseFinnhub(StubSymbolProvider):
        async def fetch_symbols(self, symbols, *, since, until, max_items):
            self.calls.append({"symbols": list(symbols), "since": since, "until": until,
                               "max_items": max_items})
            rows = [item for item in self.items if since <= item.published_at_utc <= until]
            rows.sort(key=lambda item: item.published_at_utc, reverse=True)
            return rows[:max_items]

    items = [
        _news(f"finnhub:{index}", provider="finnhub", title=f"NVDA Event {index}",
              url=f"https://example.invalid/nvda-{index}", related=["NVDA"],
              published=NOW - timedelta(hours=24) + timedelta(minutes=30 * index))
        for index in range(40)
    ]
    supplement = DenseFinnhub(name="finnhub", items=items)
    cursor = NewsCursorStore(tmp_path / "collector-state.sqlite")
    service, _, _ = _service(
        tmp_path, primary=None, supplement=supplement, symbols=("NVDA",),
        config=NewsConfig(finnhub_symbols_per_round=1, finnhub_max_items_per_symbol=20),
        cursor_store=cursor,
    )
    result = asyncio.run(service.sync_once())
    assert len(supplement.calls) == 3  # 24h cap, 12h cap, 6h below cap
    assert result["supplement"]["status"] == "backfill"
    assert cursor.snapshot()[(ROLE_NEWS_SUPPLEMENT, "NVDA")][1] == NOW - timedelta(hours=18)


def test_failed_cursor_attempt_never_moves_success_backward(tmp_path) -> None:
    cursor = NewsCursorStore(tmp_path / "collector-state.sqlite")
    cursor.initialize()
    cursor.record(ROLE_NEWS_SUPPLEMENT, "LITE", attempted_at=NOW, successful_until=NOW)
    cursor.record(ROLE_NEWS_SUPPLEMENT, "LITE", attempted_at=NOW + timedelta(minutes=1))
    cursor.record(ROLE_NEWS_SUPPLEMENT, "LITE", attempted_at=NOW - timedelta(minutes=1),
                  successful_until=NOW - timedelta(minutes=1))
    assert cursor.snapshot()[(ROLE_NEWS_SUPPLEMENT, "LITE")] == (NOW + timedelta(minutes=1), NOW)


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


def test_extra_provider_outage_recovery_does_not_stop_primary(tmp_path) -> None:
    primary = StubSymbolProvider(name="alpaca", items=[_news("alpaca:healthy")])
    sec = StubSymbolProvider(name="sec_edgar", error=RuntimeError("fixture outage"))
    service, db_path, registry = _service(tmp_path, primary=primary)
    service.extra_providers[ROLE_NEWS_SEC] = sec
    registry.register(ROLE_NEWS_SEC, sec.name, selected=True, configured=True,
                      stale_after_seconds=600)
    first = asyncio.run(service.sync_once())
    assert first["primary"]["status"] == "ok"
    assert first["extra"][ROLE_NEWS_SEC]["status"] == "error"
    assert registry.overall_news_status() == "operational"
    assert registry.entry(ROLE_NEWS_SEC).consecutive_failures == 1
    sec.error = None
    sec.items = [_news("sec_edgar:recovered", provider="sec_edgar",
                       url="https://example.invalid/sec-recovered")]
    second = asyncio.run(service.sync_once(forced=True))
    assert second["extra"][ROLE_NEWS_SEC]["status"] == "ok"
    assert registry.entry(ROLE_NEWS_SEC).consecutive_failures == 0
    assert registry.entry(ROLE_NEWS_SEC).last_recovery_at_utc == NOW
    assert {row.provider for row in list_news_items(db_path)} == {"alpaca", "sec_edgar"}


def test_moomoo_rotation_reaches_all_watchlist_symbols(tmp_path) -> None:
    symbols = tuple(f"T{i:02d}" for i in range(61))
    moomoo = StubSymbolProvider(name="moomoo")
    service, _, registry = _service(
        tmp_path, primary=None, symbols=symbols,
        config=NewsConfig(moomoo_symbols_per_round=4),
    )
    service.extra_providers[ROLE_NEWS_MOOMOO] = moomoo
    registry.register(ROLE_NEWS_MOOMOO, moomoo.name, selected=True,
                      configured=True, stale_after_seconds=600)
    for _ in range(16):
        asyncio.run(service.sync_once())
    assert {call["symbols"][0] for call in moomoo.calls} == set(symbols)


def test_extra_provider_uses_its_own_bounded_timeout(tmp_path) -> None:
    class SlowMoomoo(StubSymbolProvider):
        async def fetch_symbols(self, symbols, *, since, until, max_items):
            await asyncio.sleep(0.02)
            return await super().fetch_symbols(
                symbols, since=since, until=until, max_items=max_items
            )

    moomoo = SlowMoomoo(name="moomoo")
    service, _, registry = _service(tmp_path, primary=None, symbols=("ORCL",))
    service.provider_timeout_seconds = 0.001
    service.extra_providers[ROLE_NEWS_MOOMOO] = moomoo
    registry.register(ROLE_NEWS_MOOMOO, moomoo.name, selected=True,
                      configured=True, stale_after_seconds=600)
    assert service._per_symbol_timeout(ROLE_NEWS_MOOMOO) == 40.0
    assert service._per_symbol_timeout(ROLE_NEWS_SEC) == 60.0
    assert asyncio.run(service.sync_once())["extra"][ROLE_NEWS_MOOMOO]["status"] == "ok"


def test_slow_primary_does_not_block_supplement_persistence_or_change_canonical(tmp_path):
    async def run():
        release = asyncio.Event()
        class Slow(StubSymbolProvider):
            async def fetch_symbols(self, *args, **kwargs):
                await release.wait()
                return await super().fetch_symbols(*args, **kwargs)
        primary = Slow(name="alpaca", items=[_news("alpaca:slow")])
        supplement = StubSymbolProvider(name="finnhub", items=[_news("finnhub:fast", provider="finnhub")])
        service, db_path, registry = _service(tmp_path, primary=primary, supplement=supplement, symbols=("LITE",))
        task = asyncio.create_task(service.sync_once())
        try:
            for _ in range(100):
                if list_news_items(db_path): break
                await asyncio.sleep(.005)
            assert [row.id for row in list_news_items(db_path)] == ["finnhub:fast"]
            assert not task.done()
            assert registry.entry(ROLE_NEWS_SUPPLEMENT).last_success_at_utc == NOW
            release.set()
            result = await asyncio.wait_for(task, 1)
            assert result["primary"]["status"] == result["supplement"]["status"] == "ok"
            assert [row.id for row in list_news_items(db_path)] == ["finnhub:fast"]
            with sqlite3.connect(db_path) as conn:
                assert conn.execute("SELECT COUNT(*) FROM news_observations").fetchone()[0] == 2
            assert len(primary.calls) == len(supplement.calls) == 1
        finally:
            release.set()
            if not task.done(): await task
    asyncio.run(run())


def test_cancelled_parallel_round_joins_provider_tasks_and_can_resume(tmp_path):
    async def run():
        entered, finished = asyncio.Event(), asyncio.Event()
        release = asyncio.Event()
        class Blocked(StubSymbolProvider):
            async def fetch_symbols(self, *args, **kwargs):
                entered.set()
                try:
                    await release.wait()
                    return await super().fetch_symbols(*args, **kwargs)
                finally:
                    finished.set()
        service, _, _ = _service(tmp_path, primary=Blocked(name="alpaca"), supplement=StubSymbolProvider(name="finnhub"), symbols=("LITE",))
        task = asyncio.create_task(service.sync_once())
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        assert finished.is_set() and not service._sync_lock.locked()
        release.set()
        assert (await asyncio.wait_for(service.sync_once(), 1))["primary"]["status"] == "ok"
    asyncio.run(run())


def test_current_news_query_escapes_stuck_backfill_without_erasing_history_gap(tmp_path):
    now = {"value": NOW}
    path = tmp_path / "collector-state.sqlite"
    cursor = NewsCursorStore(path)
    cursor.initialize()
    old = NOW - timedelta(days=23)
    cursor.record(ROLE_NEWS_SUPPLEMENT, "LITE", attempted_at=old, successful_until=old)
    supplement = StubSymbolProvider(name="finnhub", items=[_news("finnhub:fresh", provider="finnhub", published=NOW - timedelta(minutes=1))])
    service, db_path, _ = _service(tmp_path, primary=None, supplement=supplement, symbols=("LITE",), cursor_store=cursor, clock=lambda: now["value"])
    first = asyncio.run(service.sync_once())
    assert supplement.calls[0]["until"] == NOW
    assert supplement.calls[0]["since"] == NOW - timedelta(hours=24)
    assert list_news_items(db_path)[0].id == "finnhub:fresh"
    assert cursor.snapshot()[(ROLE_NEWS_SUPPLEMENT, "LITE")][1] == old
    assert cursor.snapshot()[(ROLE_NEWS_SUPPLEMENT + ":recent", "LITE")][1] == NOW
    assert first["supplement"]["status"] == "backfill"
    # A fresh process must spend the next slot on the original pending gap.
    now["value"] += timedelta(seconds=60)
    resumed, _, _ = _service(tmp_path, primary=None, supplement=supplement, symbols=("LITE",), cursor_store=cursor, clock=lambda: now["value"])
    asyncio.run(resumed.sync_once())
    assert supplement.calls[1]["since"] == old - timedelta(minutes=10)
    assert supplement.calls[1]["until"] < NOW - timedelta(days=20)
    assert cursor.snapshot()[(ROLE_NEWS_SUPPLEMENT, "LITE")][1] == supplement.calls[1]["until"]
    assert len(supplement.calls) == 2


def test_recent_frontier_covers_long_rotation_and_cap_does_not_claim_complete(tmp_path):
    now = {"value": NOW}
    path = tmp_path / "collector-state.sqlite"
    cursor = NewsCursorStore(path)
    cursor.initialize()
    old = NOW - timedelta(days=23)
    cursor.record(ROLE_NEWS_SUPPLEMENT, "LITE", attempted_at=old, successful_until=old)
    provider = StubSymbolProvider(name="finnhub", items=[])
    service, _, _ = _service(tmp_path, primary=None, supplement=provider, symbols=("LITE",), cursor_store=cursor, clock=lambda: now["value"])
    asyncio.run(service.sync_once())  # current window
    now["value"] += timedelta(hours=2)
    asyncio.run(service.sync_once())  # pending history
    now["value"] += timedelta(hours=2)
    asyncio.run(service.sync_once())  # current window resumes, not just latest hour
    assert provider.calls[2]["since"] == NOW - timedelta(minutes=10)
    assert provider.calls[2]["until"] == NOW + timedelta(hours=4)
    frontier = cursor.snapshot()[(ROLE_NEWS_SUPPLEMENT + ":recent", "LITE")][1]
    assert frontier == NOW + timedelta(hours=4)
    now["value"] += timedelta(hours=2)
    asyncio.run(service.sync_once())  # history
    now["value"] += timedelta(hours=2)
    provider.items = [_news(f"finnhub:dense-{i}", url=f"https://example.invalid/{i}") for i in range(20)]
    result = asyncio.run(service.sync_once())  # capped current query
    assert result["supplement"]["status"] == "limited"
    assert cursor.snapshot()[(ROLE_NEWS_SUPPLEMENT + ":recent", "LITE")][1] == frontier
