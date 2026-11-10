"""M2 第 1 次窄返修定向回归（D_REPAIR_M2_1 验收 1–6）。"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, load_news, load_relations, load_watchlist
from app.db.database import init_db, insert_move_event, upsert_market_event
from app.models.event import MoveEvent
from app.models.news import NewsItem, normalized_title
from app.providers.mock_news import MockFlashNewsProvider, MockNewsProvider
from app.providers.news_base import NewsProviderError
from app.providers.wallstreetcn import (
    WallstreetCNProvider,
    _Page,
    canonical_public_url,
)
from app.services.catalyst import MarketEventBuilder, RelationResolver
from app.services.news_deduper import NewsDeduper
from app.services.news_investigator import InvestigationService
from app.services.news_limiter import SearchGateway, SlidingWindowRateLimiter

NOW = datetime(2026, 9, 9, 14, 0, 0, tzinfo=timezone.utc)


def _move() -> MoveEvent:
    return MoveEvent(
        id="move-LITE", symbol="LITE", detected_at_utc=NOW, price=103.0,
        direction="UP", move_type="RAPID", change_5m_pct=3.0,
        triggered_rules=["rapid_5m_up"], created_at_utc=NOW,
    )


def _mk(title: str, related=None, raw=None, provider_id: str | None = None) -> NewsItem:
    return NewsItem(
        id=f"moomoo:{provider_id or title}", provider="moomoo", provider_id=provider_id,
        source="Reuters", title=title, normalized_title=normalized_title(title),
        published_at_utc=NOW, related_symbols=[s.upper() for s in (related or [])],
        raw_text=raw, fetched_at_utc=NOW,
    )


def _builder():
    cfg = Settings()
    return MarketEventBuilder(
        load_news(cfg.config_dir),
        RelationResolver(load_relations(cfg.config_dir), load_watchlist(cfg.config_dir)),
    )


# ============ 验收 1：启动降级 ============


class _FailingConnectSearch(MockNewsProvider):
    async def connect(self) -> None:
        raise NewsProviderError("connect boom")


class _FailingConnectFlash(MockFlashNewsProvider):
    async def connect(self) -> None:
        raise NewsProviderError("flash connect boom")


def _mk_app(tmp_path, *, search, flash) -> TestClient:
    from app.main import create_app

    return TestClient(
        create_app(
            Settings(database_path=str(tmp_path / "app.db"), mock_scenario="quiet"),
            news_search_provider=search,
            flash_news_provider=flash,
        )
    )


def _seed_move(db) -> None:
    init_db(db)
    insert_move_event(db, _move())


@pytest.mark.parametrize(
    "search_kind,flash_kind",
    [("fail", "ok"), ("ok", "fail"), ("fail", "fail")],
)
def test_startup_degradation_health_and_investigate(
    tmp_path, search_kind, flash_kind
) -> None:
    search = (
        _FailingConnectSearch(scenario="empty", now=lambda: NOW)
        if search_kind == "fail"
        else MockNewsProvider(scenario="empty", now=lambda: NOW)
    )
    flash = (
        _FailingConnectFlash(scenario="empty", now=lambda: NOW)
        if flash_kind == "fail"
        else MockFlashNewsProvider(scenario="empty", now=lambda: NOW)
    )
    db = tmp_path / "app.db"
    _seed_move(db)
    with _mk_app(tmp_path, search=search, flash=flash) as client:
        assert client.get("/api/health").status_code == 200
        r = client.post("/api/symbols/LITE/investigate")
        assert r.status_code == 200
        payload = r.json()
        assert payload["market_event"]["catalyst_type"] == "UNKNOWN"
        search_st = payload["provider_statuses"]["search"]
        flash_st = payload["provider_statuses"]["flash"]
        if search_kind == "fail":
            assert search_st["state"] == "unavailable"
            assert "connect boom" in (search_st["last_error"] or "")
        else:
            assert search_st["state"] == "ok"
        if flash_kind == "fail":
            assert flash_st["state"] == "unavailable"
            assert "flash connect boom" in (flash_st["last_error"] or "")
        else:
            assert flash_st["state"] == "ok"


def test_startup_failure_base_statuses_not_ok(tmp_path) -> None:
    settings = Settings()
    service = InvestigationService(
        news_config=load_news(settings.config_dir),
        watchlist=load_watchlist(settings.config_dir),
        relations=load_relations(settings.config_dir),
        search_provider=_FailingConnectSearch(now=lambda: NOW),
        flash_provider=_FailingConnectFlash(now=lambda: NOW),
        gateway=SearchGateway(search_fn=MockNewsProvider().search),
        hub=None,  # type: ignore[arg-type]  # 本测试只做启动与状态读取
        db_path=tmp_path,
        clock=lambda: NOW,
    )

    async def scenario() -> None:
        await service.start()
        statuses = service.base_provider_statuses()
        assert statuses["search"]["state"] == "unavailable"
        assert "connect boom" in (statuses["search"]["last_error"] or "")
        assert statuses["flash"]["state"] == "unavailable"
        assert "flash connect boom" in (statuses["flash"]["last_error"] or "")
        await service.stop()

    asyncio.run(scenario())


# ============ 验收 2：词边界负例/正例 ============


def test_resolver_no_substring_false_self() -> None:
    resolver = _builder().resolver
    # LITE 不匹配 satellite 子串
    assert resolver.kind(_mk("Satellite operator wins major contract"), "LITE") is None
    assert resolver.kind(_mk("FedEx ups guidance"), "LITE") is None
    assert resolver.kind(_mk("Company announces adoption of new accounting policy"), "LITE") is None
    assert resolver.kind(_mk("Oiling the wheels of trade"), "LITE") is None
    # 正例仍命中
    assert resolver.kind(_mk("LITE wins major contract", related=["LITE"]), "LITE") == "SELF"
    assert resolver.kind(_mk("Federal Reserve keeps rates on hold"), "LITE") == "MACRO"
    assert resolver.kind(_mk("LITE options squeeze develops"), "LITE") in ("SELF", "TRADING")


def test_builder_satellite_not_direct() -> None:
    event = _builder().build(_move(), [_mk("Satellite operator wins major contract")], now=NOW)
    assert event.catalyst_type == "UNKNOWN"
    assert event.headline == "暂未找到明确新催化"


def test_peer_macro_not_swallowed_into_macro() -> None:
    # 明确 peer（GLW）且含宏观词的新闻必须判 PEER，不能被吞成 MACRO
    item = _mk("Fed minutes; Corning fiber supply agreement expands", related=["GLW"])
    kind = _builder().resolver.kind(item, "LITE")
    assert kind == "PEER"


# ============ 验收 3：limiter 严格边界 + 并发不超发 ============


class _FakeMono:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value


def test_limiter_t30_boundary_not_allowed() -> None:
    async def scenario() -> None:
        clock = _FakeMono()
        sleeps: list[float] = []

        async def fake_sleep(secs: float) -> None:
            sleeps.append(secs)
            clock.value += secs

        limiter = SlidingWindowRateLimiter(
            rate=10, window_seconds=30.0, clock=clock, sleeper=fake_sleep
        )
        for _ in range(10):
            await limiter.acquire()
        clock.value = 30.0  # 恰在边界：不得放行
        await limiter.acquire()
        assert sleeps and sleeps[0] > 0  # 必须等待过 sleeper
        assert clock.value > 30.0

    asyncio.run(scenario())


def test_limiter_concurrent_no_overshoot() -> None:
    async def scenario() -> None:
        clock = _FakeMono()
        sleeps: list[float] = []

        async def fake_sleep(secs: float) -> None:
            sleeps.append(secs)
            clock.value += secs

        limiter = SlidingWindowRateLimiter(
            rate=3, window_seconds=10.0, clock=clock, sleeper=fake_sleep
        )
        results = await asyncio.gather(*[limiter.acquire() for _ in range(6)])
        assert len(results) == 6
        assert limiter.used_in_window <= 3  # 并发未超发
        assert sleeps  # 后续请求确实等待过

    asyncio.run(scenario())


def test_limiter_cancel_waiter_no_quota_no_deadlock() -> None:
    async def scenario() -> None:
        clock = _FakeMono()
        limiter = SlidingWindowRateLimiter(
            rate=1, window_seconds=60.0, clock=clock,
            sleeper=lambda s: asyncio.sleep(30),
        )
        await limiter.acquire()  # 占满唯一额度
        waiter_b = asyncio.create_task(limiter.acquire())
        waiter_c = asyncio.create_task(limiter.acquire())
        await asyncio.sleep(0.05)
        waiter_b.cancel()
        try:
            await waiter_b
        except asyncio.CancelledError:
            pass
        waiter_c.cancel()
        try:
            await waiter_c
        except asyncio.CancelledError:
            pass
        # 被取消的等待者不得占用额度、不得死锁
        assert limiter.used_in_window == 1

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


# ============ 验收 4：single-flight 等待者取消不击穿共享请求 ============


def test_single_flight_cancel_one_waiter_others_succeed() -> None:
    async def scenario() -> None:
        calls = 0

        async def fake_search(query: str, limit: int):
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.03)
            return [_mk(f"{query} news")]

        gateway = SearchGateway(search_fn=fake_search, cache_ttl_seconds=300.0)
        t1 = asyncio.create_task(gateway.search("LITE", 5))
        await asyncio.sleep(0.01)
        t2 = asyncio.create_task(gateway.search("LITE", 5))
        await asyncio.sleep(0.01)
        t1.cancel()
        try:
            await t1
        except asyncio.CancelledError:
            pass
        result2 = await t2  # 第二等待者正常取到共享结果
        assert result2 and result2[0].title == "LITE news"
        assert calls == 1  # 真实 provider 只调用一次
        # 成功后缓存命中，不产生新调用
        cached = await gateway.search("LITE", 5)
        assert cached and calls == 1
        # inflight 已清理：新 query 可正常执行
        other = await gateway.search("NVDA", 5)
        assert other and calls == 2

    asyncio.run(scenario())


# ============ 验收 5：WallstreetCN 固定公开页边界 ============


@pytest.mark.parametrize(
    "url",
    [
        "http://wallstreetcn.com/live",
        "https://wallstreetcn.com/other",
        "https://wallstreetcn.com/live/extra",
        "https://wallstreetcn.com/live?x=1",
        "https://wallstreetcn.com/live#frag",
        "https://wallstreetcn.com:8080/live",
        "https://evil.example.com/live",
    ],
)
def test_ws_rejects_non_fixed_public_url(url) -> None:
    assert canonical_public_url(url) is None
    with pytest.raises(NewsProviderError):
        WallstreetCNProvider(public_url=url)


def _fetcher_that(status: int, final_url: str, body: bytes = b"<html>x</html>"):
    async def fetch(url):
        return _Page(url=final_url, status=status, body=body)

    return fetch


@pytest.mark.parametrize(
    "final_url,status",
    [
        ("https://wallstreetcn.com/other", 200),   # 同域其他路径
        ("http://wallstreetcn.com/live", 200),     # 最终 URL 非 HTTPS
        ("https://wallstreetcn.com/live", 301),    # 3xx
        ("https://wallstreetcn.com/live", 302),
        ("https://evil.example.com/live", 200),    # 跨域
    ],
)
def test_ws_final_url_and_3xx_rejected(tmp_path, final_url, status) -> None:
    async def scenario() -> None:
        provider = WallstreetCNProvider(
            fetcher=_fetcher_that(status, final_url), now=lambda: NOW
        )
        await provider.connect()
        with pytest.raises(NewsProviderError):
            await provider.latest(since_minutes=120)
        await provider.close()

    asyncio.run(scenario())


def test_ws_fixed_live_still_works() -> None:
    html = (
        '<html><a href="/live/101"><time>2026-09-09 21:30:00+0800</time>'
        " Fed keeps rates on hold as inflation cools</a></html>"
    )

    async def scenario() -> None:
        async def fetch(url):
            return _Page(url="https://wallstreetcn.com/live", status=200, body=html.encode())

        provider = WallstreetCNProvider(fetcher=fetch, now=lambda: NOW)
        await provider.connect()
        items = await provider.latest(since_minutes=120)
        assert items
        await provider.close()

    asyncio.run(scenario())


# ============ 验收 6：空 normalized_title 不误合并 ============


def test_deduper_empty_normalized_titles_stay_distinct() -> None:
    # 短标题归一化为空；无 provider_id/url → 无精确 key，三条必须保持独立
    a2 = _mk("A", provider_id=None)
    b2 = _mk("B", provider_id=None)
    c2 = _mk("C", provider_id=None)
    for it in (a2, b2, c2):
        it.normalized_title = ""
    result = NewsDeduper(0.82, similarity=lambda x, y: 0.99).dedupe([a2, b2, c2])
    assert len(result) == 3  # 空标题三条保持独立，不被全量合并


def test_deduper_same_empty_and_fuzzy_skip() -> None:
    a = _mk("A", provider_id=None)
    b = _mk("B", provider_id=None)
    a.normalized_title = ""
    b.normalized_title = ""
    result = NewsDeduper(0.82, similarity=lambda x, y: 0.99).dedupe([a, b])
    assert len(result) == 2


# ============ M2 第 2 次极窄返修：中文列表中的 ASCII 词不得走子串 ============


def test_ascii_words_never_match_cjk_substring_path() -> None:
    from app.services import market_keywords as mk

    # PM 复现的 3 个函数级负例
    assert mk.has_company_event_word("afdata platform launch") is False
    assert mk.has_macro_marker("cpilot platform") is False
    assert mk.has_macro_marker("acpi subsystem") is False
    # 独立词正例仍命中
    assert mk.has_company_event_word("LITE receives FDA approval") is True
    assert mk.has_macro_marker("US CPI inflation rises") is True


def test_cjk_word_lists_contain_only_cjk_entries() -> None:
    import re

    from app.services import market_keywords as mk

    cjk_re = re.compile(r"[\u4e00-\u9fff]+")
    for words in (
        mk.COMPANY_EVENT_WORDS_ZH,
        mk.TRADING_MARKERS_ZH,
        mk.MACRO_MARKERS_ZH,
    ):
        assert all(cjk_re.search(w) for w in words), words
    # fda / cpi 不在中文列表（英文列表已覆盖）
    assert "fda" not in mk.COMPANY_EVENT_WORDS_ZH
    assert "cpi" not in mk.MACRO_MARKERS_ZH


def test_afdata_platform_builds_unknown() -> None:
    event = _builder().build(
        _move(), [_mk("LITE unveils AFData platform", related=[])], now=NOW
    )
    assert event.catalyst_type == "UNKNOWN"
    assert event.evidence == []
    assert event.headline == "暂未找到明确新催化"
    # cpilot/acpi 相关标题也不得判为 MACRO
    macro_builder = _builder()
    assert macro_builder.build(
        _move(), [_mk("cpilot platform launch")], now=NOW
    ).catalyst_type == "UNKNOWN"
    assert macro_builder.build(
        _move(), [_mk("acpi subsystem update")], now=NOW
    ).catalyst_type == "UNKNOWN"
