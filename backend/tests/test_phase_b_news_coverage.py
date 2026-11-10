"""Phase B 回归：新闻覆盖公平性 / identity relation union / coverage API（离线表驱动）。

对应 `NEWS_COVERAGE_CONTRACT.md`（0.9.1）与 PM 核心框架提交 `973e4fa`，覆盖任务包
`D_TASK_PHASE_B_COVERAGE_TESTS_UI.md`「必需测试」A–J：

- A `test_a_per_symbol_budget_prevents_global_query_starvation`（含 provider 层同口径）
- B `test_b_relation_coverage_is_query_order_independent`
- C `test_c_identity_relation_unions_at_provider_and_persistence_layers`
- D `test_d_fair_scheduler_visits_every_symbol_within_bounded_rounds`（含轮转窗口内不饿死）
- E `test_e_only_real_successful_empty_query_is_checked_zero`（含 API status 推导）
- F `test_f_coverage_endpoint_counts_unique_ids_inside_24h_window`（含响应形状冻结）
- G `test_g_mock_and_cloud_paths_keep_working_without_opend`
- H `test_h_disabled_sync_leaves_every_symbol_unqueried`
- I `test_i_coverage_query_log_stays_within_the_frozen_field_whitelist`
- J `test_j_merge_news_relations_is_trim_uppercase_unique_sorted`

全部离线：stub provider / `httpx.MockTransport` / 临时数据库，零真实网络、零凭证、零 OpenD。
本文件只做**只读验证**，不修改 `backend/app/**`；若发现框架缺陷，交由「待审问题」复现上报。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import NewsConfig, Settings, load_watchlist
from app.db.database import connect, init_db, list_news_items, upsert_news_items
from app.models.news import NewsItem, merge_news_relations, normalized_title
from app.providers.errors import REASON_PROVIDER_ERROR, ProviderError
from app.providers.finnhub_news import FinnhubNewsProvider
from app.providers.news_base import SymbolNewsProvider
from app.services.news_deduper import NewsDeduper
from app.services.provider_status import (
    ROLE_NEWS_PRIMARY,
    ROLE_NEWS_SUPPLEMENT,
    ProviderStatusRegistry,
)
from app.services.watchlist_sync import WatchlistNewsSyncService

NOW = datetime(2026, 9, 13, 19, 0, tzinfo=timezone.utc)
#: 与 `config/news.yaml` 冻结值一致的 coverage window
WINDOW_HOURS = 24

#: 生成「互不相似」标题用的英文词表，避免 NewsDeduper 模糊合并把合成语料误伤坍缩
_WORDS = (
    "alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel",
    "india", "juliet", "kilo", "lima", "mike", "november", "oscar", "papa",
    "quebec", "romeo", "sierra", "tango", "uniform", "victor", "whiskey",
    "xray", "yankee", "zulu", "amber", "basil", "cedar", "dune", "ember",
    "fjord", "glacier", "harbor", "ivory", "jasper", "kelp", "lagoon",
    "marble", "nectar", "onyx", "pebble", "quartz", "reef", "slate",
    "tundra", "umber", "verdant", "willow", "xenon", "yarrow", "zephyr",
)


def _title(index: int, prefix: str = "") -> str:
    """确定性且互不相似的标题；仅用于批量造真实比例的语料，不代表任何真实新闻。

    `prefix` 把不同 symbol 的合成语料隔开，避免跨 symbol 标题相似而被模糊去重合并。
    """
    stem = f"{_WORDS[index % len(_WORDS)]} {_WORDS[(index // len(_WORDS)) % len(_WORDS)]}"
    return f"{prefix} {stem} report".strip()


# ---------------- 构造助手 ----------------


def _news(
    news_id: str,
    symbol: str,
    *,
    published: datetime | None = None,
    provider: str = "stub",
    url: str | None = None,
    title: str | None = None,
    provider_id: str | None = None,
    related: list[str] | None = None,
) -> NewsItem:
    """确定性 NewsItem；URL 默认由 id 派生，保证同 id 必同 canonical URL。"""
    moment = published or (NOW - timedelta(minutes=5))
    text = title or f"{symbol} headline {news_id}"
    return NewsItem(
        id=news_id,
        provider=provider,
        provider_id=provider_id if provider_id is not None else news_id.split(":", 1)[-1],
        source="Stub Wire",
        title=text,
        normalized_title=normalized_title(text),
        url=url or f"https://example.invalid/{news_id.replace(':', '-')}",
        published_at_utc=moment,
        related_symbols=related if related is not None else [symbol],
        fetched_at_utc=moment,
    )


def _bulk_news(prefix: str, symbol: str, count: int) -> list[NewsItem]:
    """批量合成语料：标题来自 `_title(index, symbol)`，跨 symbol 也互不相似。"""
    return [
        _news(f"{prefix}-{index}", symbol, title=_title(index, symbol))
        for index in range(count)
    ]


def _deduper(config: NewsConfig) -> NewsDeduper:
    """真实 NewsDeduper（与生产同一实现与阈值）。"""
    return NewsDeduper(config.dedup_similarity)


class StubSymbolProvider(SymbolNewsProvider):
    """离线 stub：按 symbol 返回条目，并遵守 `max_items`（每 symbol 独立预算）。"""

    def __init__(
        self,
        *,
        name: str = "finnhub",
        per_symbol: dict[str, list[NewsItem]] | None = None,
        errors: dict[str, Exception] | None = None,
        error: Exception | None = None,
        configured: bool = True,
    ) -> None:
        self.name = name
        self.per_symbol = per_symbol or {}
        self.errors = errors or {}
        self.error = error
        self.configured = configured
        self.calls: list[dict] = []

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def fetch_symbols(self, symbols, *, since, until, max_items):
        self.calls.append(
            {
                "symbols": list(symbols),
                "since": since,
                "until": until,
                "max_items": int(max_items),
            }
        )
        if self.error is not None:
            raise self.error
        rows: list[NewsItem] = []
        for symbol in symbols:
            failure = self.errors.get(symbol)
            if failure is not None:
                raise failure
            rows.extend(
                item.model_copy(deep=True)
                for item in self.per_symbol.get(symbol, [])[: max(1, int(max_items))]
            )
        return rows


def _advancing_clock(start: datetime | None = None):
    """真实调度会推进时钟；测试用可推进时钟，避免同一时间戳上的排序退化。"""
    state = {"now": start or NOW}

    def clock() -> datetime:
        return state["now"]

    def advance(seconds: float = 60.0) -> None:
        state["now"] = state["now"] + timedelta(seconds=seconds)

    return clock, advance


def _service(
    tmp_path,
    *,
    symbols: list[str],
    primary=None,
    supplement=None,
    config: NewsConfig | None = None,
    clock=lambda: NOW,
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
        deduper=_deduper(cfg),
        clock=clock,
        monotonic=lambda: clock().timestamp(),
        random_fn=lambda: 0.5,
    )
    return service, db_path, registry


def _watchlist_symbols() -> list[str]:
    """`/api/news/coverage` 的 symbol 集合来自当前 `config/watchlist.yaml`（只读）。

    只读 `config_dir` 定位配置文件，`_env_file=None` 保证不读真实凭证。
    """
    return load_watchlist(Settings(_env_file=None).config_dir).all_symbols()


def _started_app(tmp_path, **overrides):
    """真实 `create_app` + 临时库；返回 `(app, db_path)`。

    `_env_file=None`（与 `test_m8_1_mode_config.py` 同一离线纪律）：**绝不读取真实
    `backend/.env` 凭证**，本文件全部用例只依赖显式参数与 stub。
    """
    from app.main import create_app

    tmp_path.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        _env_file=None,
        database_path=str(tmp_path / "api.db"),
        log_dir=str(tmp_path / "logs"),
        **overrides,
    )
    init_db(settings.database_path)
    return create_app(settings), settings.database_path


def _cloud_app(tmp_path):
    """cloud 模式 + 双云源（缺凭证）：让同步服务真实存在，零网络、零 OpenD。"""
    return _started_app(
        tmp_path,
        provider_mode="cloud",
        news_provider="alpaca",
        news_supplement_provider="finnhub",
        alpaca_api_key_id=None,
        alpaca_api_secret_key=None,
        finnhub_api_key=None,
    )


# ---------------- A：per-symbol 预算消除全局饥饿 ----------------


def test_a_per_symbol_budget_prevents_global_query_starvation(tmp_path) -> None:
    """NVDA 100 / INTC 3 / per-symbol limit 20：两次请求都发生，NVDA<=20、INTC=3。"""
    config = NewsConfig(finnhub_symbols_per_round=2, finnhub_max_items_per_symbol=20)
    supplement = StubSymbolProvider(
        per_symbol={
            "NVDA": _bulk_news("finnhub:nvda", "NVDA", 100),
            "INTC": _bulk_news("finnhub:intc", "INTC", 3),
        }
    )
    service, db_path, _registry = _service(
        tmp_path,
        symbols=["NVDA", "INTC"],
        supplement=supplement,
        config=config,
    )

    outcome = asyncio.run(service.sync_once())

    # 关键回归：NVDA 吃满预算不再阻止 INTC 的请求被发出
    assert len(supplement.calls) == 2
    assert [call["symbols"] for call in supplement.calls] == [["NVDA"], ["INTC"]]
    assert [call["max_items"] for call in supplement.calls] == [20, 20]
    assert outcome["supplement"]["status"] == "ok"
    # 旧 batch-call 语义（整组共享 80）不得再出现
    assert [call["max_items"] for call in supplement.calls] != [80, 80]

    rows = list_news_items(db_path, limit=200)
    stored_nvda = [row for row in rows if "NVDA" in row.related_symbols]
    stored_intc = [row for row in rows if "INTC" in row.related_symbols]
    assert len(stored_nvda) == 20  # per-symbol 上限
    assert len(stored_intc) == 3  # 3 条真实 INTC 全部进入产品链
    assert len(rows) == 23


def test_a_finnhub_adapter_budget_is_per_symbol_not_per_batch() -> None:
    """provider 层同口径：上界是 sum(per_symbol)，单 symbol 不得吃满整组预算。"""
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        symbol = dict(request.url.params)["symbol"]
        requests.append(symbol)
        return httpx.Response(
            200,
            json=[
                {
                    "category": "company",
                    "datetime": int(NOW.timestamp()),
                    "headline": _title(index, symbol),
                    "id": f"{symbol}-{index}",
                    "related": symbol,
                    "source": "Reuters",
                    "summary": "",
                    "url": f"https://example.invalid/{symbol.lower()}-{index}",
                }
                for index in range(100)
            ],
        )

    provider = FinnhubNewsProvider(
        api_key="offline-test-key",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        try:
            return await provider.fetch_symbols(
                ["NVDA", "INTC"], since=NOW - timedelta(hours=24), until=NOW, max_items=20
            )
        finally:
            await provider.close()

    items = asyncio.run(run())
    assert requests == ["NVDA", "INTC"]  # 两个 ticker 都真实发出请求
    assert len(items) == 40  # 20 + 20，而不是 20
    assert {symbol for item in items for symbol in item.related_symbols} == {"NVDA", "INTC"}


# ---------------- B：relation coverage 与查询顺序无关 ----------------


def test_b_relation_coverage_is_query_order_independent(tmp_path) -> None:
    """`[NVDA,INTC]` 与 `[INTC,NVDA]` 的最终 relation coverage 完全一致。"""
    shared_id = "finnhub:9001"

    def build(order: list[str]) -> list[NewsItem]:
        db_path = tmp_path / f"order-{'-'.join(order)}.db"
        init_db(db_path)
        config = NewsConfig()
        registry = ProviderStatusRegistry(clock=lambda: NOW)
        provider = StubSymbolProvider(
            name="finnhub",
            per_symbol={
                "NVDA": [_news(shared_id, "NVDA")],
                "INTC": [_news(shared_id, "INTC")],
            },
        )
        service = WatchlistNewsSyncService(
            config=config,
            mode="cloud",
            primary=None,
            supplement=provider,
            watchlist_symbols=list(order),
            db_path=db_path,
            registry=registry,
            deduper=_deduper(config),
            clock=lambda: NOW,
            monotonic=lambda: NOW.timestamp(),
            random_fn=lambda: 0.5,
        )
        # force 路径不做公平裁剪：查询顺序即给定顺序，用来对比两种先后
        for symbol in order:
            asyncio.run(service.sync_once(force_symbols=[symbol]))
        return list_news_items(db_path, limit=10)

    forward = build(["NVDA", "INTC"])
    reverse = build(["INTC", "NVDA"])

    assert len(forward) == 1 and len(reverse) == 1
    assert forward[0].id == reverse[0].id == shared_id
    assert forward[0].related_symbols == ["INTC", "NVDA"]
    assert reverse[0].related_symbols == ["INTC", "NVDA"]
    assert forward[0].related_symbols == reverse[0].related_symbols


# ---------------- C：两层 identity union ----------------


def test_c_identity_relation_unions_at_provider_and_persistence_layers(tmp_path) -> None:
    """相同 provider ID 在 provider accumulator 与 persistence 两层都 union 为 `INTC,NVDA`。"""
    article_id = 4242

    def handler(request: httpx.Request) -> httpx.Response:
        symbol = dict(request.url.params)["symbol"]
        # 同一篇文章：NVDA 请求时 related 只标 NVDA，INTC 请求时只标 INTC
        return httpx.Response(
            200,
            json=[
                {
                    "category": "company",
                    "datetime": int(NOW.timestamp()),
                    "headline": "Intel and Nvidia jointly announce a platform",
                    "id": article_id,
                    "related": symbol,
                    "source": "Reuters",
                    "summary": "",
                    "url": "https://example.invalid/joint-platform",
                }
            ],
        )

    # (1) provider accumulator 层
    provider = FinnhubNewsProvider(
        api_key="offline-test-key",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        clock=lambda: NOW,
    )

    async def run_provider():
        await provider.connect()
        try:
            return await provider.fetch_symbols(
                ["NVDA", "INTC"], since=NOW - timedelta(hours=24), until=NOW, max_items=20
            )
        finally:
            await provider.close()

    provider_items = asyncio.run(run_provider())
    assert len(provider_items) == 1, "相同 provider ID 只能保留一个对象"
    assert provider_items[0].id == f"finnhub:{article_id}"
    assert provider_items[0].related_symbols == ["INTC", "NVDA"]

    # (2) persistence 层：同 identity 跨轮次再出现也必须 union，而不是 skip
    shared_url = "https://example.invalid/joint-platform"
    persisting = StubSymbolProvider(
        name="finnhub",
        per_symbol={
            "NVDA": [
                _news(
                    f"finnhub:{article_id}",
                    "NVDA",
                    url=shared_url,
                    provider_id=str(article_id),
                )
            ],
            "INTC": [
                _news(
                    f"finnhub:{article_id}",
                    "INTC",
                    url=shared_url,
                    provider_id=str(article_id),
                )
            ],
        },
    )
    service, db_path, _registry = _service(
        tmp_path, symbols=["NVDA", "INTC"], supplement=persisting
    )

    asyncio.run(service.sync_once(force_symbols=["NVDA"]))
    after_first = list_news_items(db_path, limit=10)
    assert [row.related_symbols for row in after_first] == [["NVDA"]]

    asyncio.run(service.sync_once(force_symbols=["INTC"]))
    after_second = list_news_items(db_path, limit=10)

    assert len(after_second) == 1
    assert after_second[0].id == f"finnhub:{article_id}"
    assert after_second[0].related_symbols == ["INTC", "NVDA"]
    assert [row.id for row in after_second] == [row.id for row in after_first]


# ---------------- D：公平调度有界覆盖 ----------------


def test_d_fair_scheduler_visits_every_symbol_within_bounded_rounds(tmp_path) -> None:
    """5 ticker、round size=2：有限轮次内每只都被调度（不会永久饿死列表尾部）。"""
    symbols = ["NVDA", "INTC", "AVGO", "AMD", "MU"]
    config = NewsConfig(finnhub_symbols_per_round=2)
    supplement = StubSymbolProvider(name="finnhub", per_symbol={})
    clock, advance = _advancing_clock()
    service, _db, _registry = _service(
        tmp_path, symbols=symbols, supplement=supplement, config=config, clock=clock
    )

    for _ in range(6):
        asyncio.run(service.sync_once())
        advance()  # 真实调度两轮之间时间会前进

    scheduled = [call["symbols"][0] for call in supplement.calls]
    assert len(scheduled) == 12  # 6 轮 × 2 只，每轮都是真实请求
    missing = set(symbols) - set(scheduled)
    assert not missing, f"存在从未被调度的 ticker：{missing}"
    counts = {symbol: scheduled.count(symbol) for symbol in symbols}
    assert min(counts.values()) >= 2, counts  # 无饿死
    assert max(counts.values()) <= 4, counts  # 无垄断
    # last_checked 只在真实成功返回后更新，且 6 轮后覆盖全部 symbol
    assert set(service.coverage_last_checked()) == set(symbols)


def test_d_fair_scheduler_does_not_starve_inside_one_rotation_window(tmp_path) -> None:
    """固定 5 只、round size=2：10 轮内每只至少被调度 3 次（无永久头部垄断）。"""
    symbols = ["A", "B", "C", "D", "E"]
    config = NewsConfig(finnhub_symbols_per_round=2)
    supplement = StubSymbolProvider(name="finnhub", per_symbol={})
    clock, advance = _advancing_clock()
    service, _db, _registry = _service(
        tmp_path, symbols=symbols, supplement=supplement, config=config, clock=clock
    )

    for _ in range(10):
        asyncio.run(service.sync_once())
        advance()

    scheduled = [call["symbols"][0] for call in supplement.calls]
    counts = {symbol: scheduled.count(symbol) for symbol in symbols}
    assert len(scheduled) == 20
    assert min(counts.values()) >= 3, counts
    assert max(counts.values()) <= 6, counts  # 无垄断（公平队列允许 ±1~2 轮偏差）


# ---------------- E：CHECKED_ZERO / UNQUERIED 语义 ----------------


def test_e_only_real_successful_empty_query_is_checked_zero(tmp_path) -> None:
    """只有真实成功空查询才是 CHECKED_ZERO；未查询或失败保持 UNQUERIED。"""
    failure = ProviderError("finnhub 上游 503", reason_code=REASON_PROVIDER_ERROR)
    supplement = StubSymbolProvider(
        name="finnhub", per_symbol={}, errors={"LITE": failure}
    )
    # 主源用独立空 stub：本用例只断言补充源的 coverage 证据
    primary = StubSymbolProvider(name="alpaca", per_symbol={})
    clock, advance = _advancing_clock()
    service, _db, registry = _service(
        tmp_path,
        symbols=["LITE", "GLW", "CRWV"],
        primary=primary,
        supplement=supplement,
        config=NewsConfig(finnhub_symbols_per_round=2),
        clock=clock,
    )

    first = asyncio.run(service.sync_once())

    # 单股错误不伪造检查时间；同轮另一只真实成功的空查询仍保留证据。
    assert first["supplement"]["status"] == "error"
    assert supplement.calls[0]["symbols"] == ["LITE"]
    assert set(service.coverage_last_checked()) == {"GLW"}
    assert "LITE" not in service.coverage_last_checked()
    entry = registry.entry(ROLE_NEWS_SUPPLEMENT)
    assert entry is not None and entry.last_success_at_utc is None  # 整轮失败不更新 last_success

    # 失败后进入退避；退避期内即使 provider 已修好也不得绕过 limiter 重试
    supplement.errors = {}
    assert asyncio.run(service.sync_once())["supplement"]["status"] == "backoff"
    assert set(service.coverage_last_checked()) == {"GLW"}

    # 退避窗口过后，真实成功空查询才把 LITE 推进到已检查
    advance(3600)
    second = asyncio.run(service.sync_once())
    assert second["supplement"]["status"] == "ok"
    assert "LITE" in service.coverage_last_checked()  # 真实成功空查询 = CHECKED_ZERO 证据
    # 同一轮里另一只 ticker 也真实成功返回空数组
    assert len(service.coverage_last_checked()) == 3


def test_e_coverage_api_derives_status_from_real_evidence(tmp_path) -> None:
    """API 层 status 推导：HAS_NEWS / CHECKED_ZERO / UNQUERIED 与真实证据一致。"""
    app, db_path = _cloud_app(tmp_path)
    fresh = datetime.now(timezone.utc) - timedelta(hours=1)
    upsert_news_items(db_path, [_news("finnhub:1", "INTC", published=fresh)])

    with TestClient(app) as client:
        # lifespan 启动后才把真实同步服务挂到 app.state（缺凭证=不可用，但对象真实存在）
        service = getattr(app.state, "news_sync_service", None)
        assert service is not None, "cloud 模式必须真实构造同步服务"
        assert service.coverage_last_checked() == {}  # 尚未有任何成功 coverage query
        payload = client.get("/api/news/coverage").json()

        # 本进程尚无成功 coverage query → 无新闻的 ticker 一律 UNQUERIED
        assert payload["symbols"]["NVDA"] == {
            "count": 0,
            "latest_news_at_utc": None,
            "last_checked_at_utc": None,
            "status": "UNQUERIED",
        }
        # 窗口内有新闻但从未查询过 → HAS_NEWS（不要求本轮已查询）
        assert payload["symbols"]["INTC"]["count"] == 1
        assert payload["symbols"]["INTC"]["status"] == "HAS_NEWS"
        assert payload["symbols"]["INTC"]["last_checked_at_utc"] is None
        assert payload["symbols"]["INTC"]["latest_news_at_utc"] is not None

        # 注入一次真实成功空查询证据 → CHECKED_ZERO
        checked_at = datetime.now(timezone.utc)
        service._coverage_last_checked["NVDA"] = checked_at  # noqa: SLF001 - 测试注入真实证据
        after = client.get("/api/news/coverage").json()
        assert after["symbols"]["NVDA"]["count"] == 0
        assert after["symbols"]["NVDA"]["status"] == "CHECKED_ZERO"
        assert after["symbols"]["NVDA"]["last_checked_at_utc"] == checked_at.isoformat(
            timespec="seconds"
        )
        # Provider 错误/未请求不得进入 CHECKED_ZERO
        assert after["symbols"]["GLW"]["status"] == "UNQUERIED"


# ---------------- F：coverage API 24h unique 口径 ----------------


def test_f_coverage_endpoint_counts_unique_ids_inside_24h_window(tmp_path) -> None:
    """coverage API 按 24h unique ID 计数；25h old 不计入，lifetime/global top-200 不影响。"""
    app, db_path = _cloud_app(tmp_path)
    now = datetime.now(timezone.utc)
    rows: list[NewsItem] = []
    # NVDA：窗口内 3 条
    for index in range(3):
        rows.append(
            _news(
                f"finnhub:nvda-{index}",
                "NVDA",
                published=now - timedelta(hours=1 + index),
                title=_title(index, "NVDA"),
            )
        )
    # NVDA：25h old（窗口外，不得计入）
    rows.append(
        _news(
            "finnhub:nvda-old",
            "NVDA",
            published=now - timedelta(hours=25),
            title=_title(40, "NVDA"),
        )
    )
    # INTC：窗口内 2 条
    for index in range(2):
        rows.append(
            _news(
                f"finnhub:intc-{index}",
                "INTC",
                published=now - timedelta(hours=2),
                title=_title(50 + index, "INTC"),
            )
        )
    # 同一条新闻同时关联 NVDA 与 INTC：两边各 +1，且各自的 unique ID 计数仍成立
    rows.append(
        _news(
            "finnhub:shared",
            "NVDA",
            published=now - timedelta(minutes=30),
            title=_title(60, "SHARED"),
            related=["NVDA", "INTC"],
        )
    )
    # 未来时间戳（时钟漂移）不得计入窗口
    rows.append(
        _news(
            "finnhub:future",
            "MU",
            published=now + timedelta(hours=3),
            title=_title(61, "MU"),
        )
    )
    # 大量其他 ticker 新闻，且全部比 NVDA/INTC 更新：
    # 把 global top-200 切片彻底挤出 NVDA/INTC，证明新口径不是本地已加载切片推算
    for index in range(400):
        rows.append(
            _news(
                f"finnhub:filler-{index}",
                "LITE",
                published=now - timedelta(seconds=index),
                title=_title(index, "LITE"),
            )
        )
    upsert_news_items(db_path, rows)

    with TestClient(app) as client:
        payload = client.get("/api/news/coverage").json()
        legacy = client.get("/api/news?limit=200").json()

    # 旧接口（global top-200）确实看不到 NVDA/INTC
    assert legacy["count"] == 200
    legacy_symbols = {symbol for row in legacy["news"] for symbol in row["related_symbols"]}
    assert "NVDA" not in legacy_symbols and "INTC" not in legacy_symbols

    # 窗口字段
    assert payload["window_hours"] == WINDOW_HOURS
    as_of = datetime.fromisoformat(payload["as_of_utc"])
    start = datetime.fromisoformat(payload["window_start_utc"])
    assert as_of.tzinfo is not None and start.tzinfo is not None
    assert abs((as_of - start) - timedelta(hours=WINDOW_HOURS)) < timedelta(seconds=5)

    symbols = payload["symbols"]
    # NVDA：3 条窗口内 + 1 条共享 = 4；25h old 与未来时间都不计
    assert symbols["NVDA"]["count"] == 4
    assert symbols["NVDA"]["status"] == "HAS_NEWS"
    assert datetime.fromisoformat(symbols["NVDA"]["latest_news_at_utc"]) >= now - timedelta(
        minutes=31
    )
    # INTC：2 条窗口内 + 1 条共享 = 3
    assert symbols["INTC"]["count"] == 3
    assert symbols["MU"]["count"] == 0  # 未来时间戳不入窗（不夹取、不猜测）
    # LITE 的 24h 计数远大于 global top-200：再次证明不是切片推算
    assert symbols["LITE"]["count"] >= 200

    # 25h old 的新闻确实在库（lifetime 不为 0），但没有进入 24h count
    conn = connect(db_path)
    try:
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM news_items WHERE related_symbols LIKE '%\"NVDA\"%'"
        ).fetchone()["n"]
    finally:
        conn.close()
    assert total == 5  # 3 fresh + 1 shared + 1 old
    assert symbols["NVDA"]["count"] == 4


def test_f_coverage_endpoint_symbol_set_and_shape_are_frozen(tmp_path) -> None:
    """symbol 集合固定来自当前 watchlist，且响应形状与冻结契约一致。"""
    app, _db = _started_app(tmp_path)
    expected_symbols = _watchlist_symbols()
    assert expected_symbols, "config/watchlist.yaml 必须可解析"

    with TestClient(app) as client:
        response = client.get("/api/news/coverage")

    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"window_hours", "as_of_utc", "window_start_utc", "symbols"}
    assert list(payload["symbols"]) == expected_symbols
    for entry in payload["symbols"].values():
        assert set(entry) == {
            "count",
            "latest_news_at_utc",
            "last_checked_at_utc",
            "status",
        }
        assert entry["status"] in {"UNQUERIED", "CHECKED_ZERO", "HAS_NEWS"}
        assert isinstance(entry["count"], int) and entry["count"] >= 0
        if entry["count"] == 0:
            assert entry["latest_news_at_utc"] is None
        else:
            assert entry["status"] == "HAS_NEWS"
            assert entry["latest_news_at_utc"] is not None
    assert json.dumps(payload)  # 全部字段可 JSON 序列化


# ---------------- G/H：模式无关回归 ----------------


def test_g_mock_and_cloud_paths_keep_working_without_opend(tmp_path) -> None:
    """mock/cloud 无 OpenD 回归：两端都不构造 Moomoo、不依赖 OpenD。"""
    mock_app, _db = _started_app(tmp_path / "mock")
    with TestClient(mock_app) as client:
        health = client.get("/api/health").json()
        assert health["version"] == "0.12.0"
        status = client.get("/api/news-provider-status").json()
        assert status["mode"] == "mock"
        assert all(entry["provider"] != "moomoo" for entry in status["providers"])
        assert client.get("/api/news/coverage").status_code == 200
        assert client.get("/api/quotes").status_code == 200

    # cloud 模式：新闻双云源被选中，但缺凭证时不得静默回退 mock，也不得连 OpenD
    cloud_app, _cloud_db = _cloud_app(tmp_path / "cloud")
    with TestClient(cloud_app) as client:
        status = client.get("/api/news-provider-status").json()
        assert status["mode"] == "cloud"
        providers = {entry["role"]: entry for entry in status["providers"]}
        assert all(entry["provider"] != "moomoo" for entry in status["providers"])
        assert providers["news_primary"]["provider"] == "alpaca"
        assert providers["news_supplement"]["provider"] == "finnhub"
        assert providers["news_primary"]["reason_code"] == "credentials_missing"
        assert providers["news_supplement"]["reason_code"] == "credentials_missing"
        assert providers["news_primary"]["configured"] is False
        assert providers["news_supplement"]["configured"] is False
        # 缺凭证是诚实的不可用，不是「实时」，也不是 mock 顶替
        assert providers["news_primary"]["status"] != "ok"
        assert client.get("/api/news/coverage").status_code == 200


def test_h_disabled_sync_leaves_every_symbol_unqueried(tmp_path) -> None:
    """同步未启用时不得伪造 CHECKED_ZERO；coverage 仍可读且全部 UNQUERIED。"""
    app, _db = _started_app(tmp_path, provider_mode="mock")
    service = getattr(app.state, "news_sync_service", None)
    assert service is None or service.enabled is False
    assert service is None or service.coverage_last_checked() == {}

    with TestClient(app) as client:
        payload = client.get("/api/news/coverage").json()

    assert payload["symbols"]
    assert all(entry["status"] == "UNQUERIED" for entry in payload["symbols"].values())
    assert all(entry["count"] == 0 for entry in payload["symbols"].values())
    assert all(entry["last_checked_at_utc"] is None for entry in payload["symbols"].values())


def test_h_coverage_endpoint_is_read_only_and_never_triggers_provider_requests(
    tmp_path,
) -> None:
    """`GET /api/news/coverage` 只读：不触发同步、不发 provider 请求、不写库。"""
    from app.main import create_app

    calls: list[list[str]] = []

    class NeverCallProvider(StubSymbolProvider):
        async def fetch_symbols(self, symbols, *, since, until, max_items):  # pragma: no cover
            calls.append(list(symbols))
            raise AssertionError("coverage endpoint 不得触发任何 provider 请求")

    settings = Settings(
        _env_file=None,  # 绝不读取真实凭证
        database_path=str(tmp_path / "readonly.db"),
        log_dir=str(tmp_path / "logs"),
        provider_mode="cloud",
        news_provider="alpaca",
        news_supplement_provider="finnhub",
        alpaca_api_key_id=None,
        alpaca_api_secret_key=None,
        finnhub_api_key=None,
    )
    init_db(settings.database_path)
    app = create_app(settings)

    with TestClient(app) as client:
        service = app.state.news_sync_service
        # 用「一旦被调用就失败」的 provider 顶替真实补充源：只读端点必须完全不碰它
        service.supplement = NeverCallProvider(name="finnhub")
        before = list_news_items(settings.database_path, limit=5)
        for _ in range(3):
            response = client.get("/api/news/coverage")
            assert response.status_code == 200
        after = list_news_items(settings.database_path, limit=5)
        assert service.coverage_last_checked() == {}

    assert calls == []  # 零 provider 调用
    assert before == after  # 零写入


# ---------------- I：coverage query 日志白名单 ----------------


def test_i_coverage_query_log_stays_within_the_frozen_field_whitelist(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每个真实 coverage 请求一条 `news_coverage_query`，字段仅限冻结白名单。

    本环境未安装 pytest logging 插件（`caplog` 不可用），因此直接截获
    `mnr.watchlist_sync` logger 的真实调用，断言字段与敏感信息边界。
    """
    from app.services import watchlist_sync as module

    captured: list[dict] = []
    original_info = module.logger.info

    def spy(message, *args, **kwargs):
        captured.append({"message": message, **kwargs.get("extra", {})})
        return original_info(message, *args, **kwargs)

    monkeypatch.setattr(module.logger, "info", spy)

    supplement = StubSymbolProvider(
        name="finnhub",
        per_symbol={"LITE": [_news("finnhub:lite-1", "LITE")]},
    )
    service, _db, _registry = _service(
        tmp_path,
        symbols=["LITE", "GLW", "CRWV"],
        supplement=supplement,
        config=NewsConfig(finnhub_symbols_per_round=2),
    )

    asyncio.run(service.sync_once())

    records = [row for row in captured if row["message"] == "news_coverage_query"]
    assert len(records) == 2  # 本轮真实查询了 2 只 ticker
    allowed = {
        "message",
        "component",
        "provider",
        "symbol",
        "started_at_utc",
        "returned_items",
        "stored_items",
    }
    for record in records:
        assert set(record) <= allowed, set(record) - allowed
        assert record["provider"] == "finnhub"
        assert record["symbol"] in {"LITE", "GLW"}
        assert isinstance(record["returned_items"], int)
        assert isinstance(record["stored_items"], int)
        assert isinstance(record["started_at_utc"], str)
        # 不得出现凭证/请求头/正文等敏感上下文
        rendered = json.dumps(record, ensure_ascii=False).lower()
        for forbidden in ("api_key", "authorization", "token", "secret", "bearer"):
            assert forbidden not in rendered

    lite_record = next(row for row in records if row["symbol"] == "LITE")
    assert lite_record["returned_items"] == 1
    assert lite_record["stored_items"] == 1
    glw_record = next(row for row in records if row["symbol"] == "GLW")
    assert glw_record["returned_items"] == 0
    assert glw_record["stored_items"] == 0


# ---------------- J：relation 规范化口径 ----------------


@pytest.mark.parametrize(
    "existing, incoming, expected",
    [
        (["nvda"], ["INTC"], ["INTC", "NVDA"]),
        ([" NVDA "], ["nvda"], ["NVDA"]),
        ([], [], []),
        (["GLW", "LITE"], ["aaoi"], ["AAOI", "GLW", "LITE"]),
    ],
)
def test_j_merge_news_relations_is_trim_uppercase_unique_sorted(
    existing: list[str], incoming: list[str], expected: list[str]
) -> None:
    """相同 identity 合并只 union relation：trim、uppercase、unique、字母排序。"""
    base = _news("finnhub:j", "NVDA", related=existing)
    other = _news("finnhub:j", "INTC", related=incoming)

    merged = merge_news_relations(base, other)

    assert merged.related_symbols == expected
    # 代表项的真实字段保持不变（不因合并改写标题/来源/URL/时间/provider）
    assert merged.id == base.id
    assert merged.title == base.title
    assert merged.source == base.source
    assert merged.url == base.url
    assert merged.published_at_utc == base.published_at_utc
    assert merged.provider == base.provider
