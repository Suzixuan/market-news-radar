"""NewsItem / 去重 / 限流纯逻辑测试（验收 1–6 核心）。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from app.core.config import NewsConfig
from app.models.news import (
    NewsItem,
    canonical_url,
    normalized_title,
    parse_moomoo_publish_time,
    parse_wallstreetcn_time,
    stable_news_id,
)
from app.services.news_deduper import NewsDeduper
from app.services.news_limiter import SearchGateway, SlidingWindowRateLimiter

NOW = datetime(2026, 9, 9, 14, 0, 0, tzinfo=timezone.utc)


def mk_item(
    *,
    provider: str = "moomoo",
    source: str = "Reuters",
    title: str = "LITE Reports Earnings Results",
    url: str | None = None,
    provider_id: str | None = None,
    published: datetime = NOW,
    related: list[str] | None = None,
    raw_text: str | None = None,
) -> NewsItem:
    return NewsItem(
        id=stable_news_id(provider, provider_id=provider_id, url=url,
                          title=title, published_at_utc=published),
        provider=provider,
        provider_id=provider_id,
        source=source,
        title=title,
        normalized_title=normalized_title(title),
        url=url,
        published_at_utc=published,
        related_symbols=related or [],
        raw_text=raw_text,
        fetched_at_utc=NOW,
    )


# ---------- 验收 1：字段防御 / UTC / 稳定 ID ----------


def test_stable_id_is_deterministic_and_cross_process() -> None:
    a = stable_news_id("moomoo", provider_id="p1")
    b = stable_news_id("moomoo", provider_id="p1")
    c = stable_news_id("moomoo", provider_id="p1")
    assert a == b == c
    # provider_id 优先
    assert a == "moomoo:p1"
    # 无 provider_id/url → sha256 摘要（不因 dict/hash 随机变化）
    d = stable_news_id("wallstreetcn", title=" Some   Title ", published_at_utc=NOW)
    e = stable_news_id("wallstreetcn", title=" Some   Title ", published_at_utc=NOW)
    assert d == e and d.startswith("wallstreetcn:sha256:")
    assert "hash(" not in d


def test_moomoo_publish_time_ny_to_utc() -> None:
    parsed = parse_moomoo_publish_time("2026-09-09 10:00:00")
    assert parsed is not None
    assert parsed.isoformat() == "2026-09-09T14:00:00+00:00"
    assert parse_moomoo_publish_time("garbage") is None
    assert parse_moomoo_publish_time(None) is None


def test_wallstreetcn_time_with_tz_and_without_not_guessed() -> None:
    parsed = parse_wallstreetcn_time("2026-09-09 10:00:00+0800")
    assert parsed is not None
    assert parsed.isoformat() == "2026-09-09T02:00:00+00:00"
    # 无时区不猜（不拿本地墙钟冒充）
    assert parse_wallstreetcn_time("2026-09-09 10:00:00") is None


def test_canonical_url_strips_fragment_and_trackers() -> None:
    assert (
        canonical_url("https://x.com/a?utm_source=rss&id=1#frag")
        == "https://x.com/a?id=1"
    )
    assert canonical_url("ftp://x.com/a") is None
    assert canonical_url("javascript:alert(1)") is None


def test_news_item_bad_fields_defensive() -> None:
    # 标题过长截断、raw_text 超长截断、related 大写去重
    item = NewsItem(
        id="x", provider="mock", source="s", title="  " + "t" * 600 + "  ",
        normalized_title="ttt", published_at_utc=NOW,
        related_symbols=["lite", "LITE", "nvda"], fetched_at_utc=NOW,
        raw_text="r" * 3000,
    )
    assert len(item.title) <= 500
    assert len(item.raw_text) <= 2000
    assert item.related_symbols == ["LITE", "NVDA"]


# ---------- 验收 2/3：精确/模糊去重边界（fake similarity 注入） ----------


def test_exact_dedupe_by_provider_id_and_url() -> None:
    items = [
        mk_item(provider_id="p1", source="Reuters", title="T1"),
        mk_item(provider_id="p1", source="Moomoo", title="T1 different wording"),
        mk_item(url="https://x.com/a?utm_source=rss", source="Benzinga", title="T2"),
        mk_item(url="https://x.com/a#frag", source="PR Newswire", title="T2'"),
        mk_item(provider_id="other", source="Reuters", title="T3"),
    ]
    dedup = NewsDeduper(similarity_threshold=0.82)
    result = dedup.dedupe(items)
    # provider_id p1 两条合并；url 两条合并；other 独立 → 3 条
    assert len(result) == 3


def test_fuzzy_threshold_boundary() -> None:
    similar = ("lite reports earnings results", "lite reports earnings results today")
    low_sim = lambda a, b: 0.82  # 边界：不 > 0.82 → 不去重
    high_sim = lambda a, b: 0.83  # > 0.82 → 去重
    a1 = mk_item(title="Lite beats", source="Reuters")
    b1 = mk_item(title="Lite misses", source="Benzinga")
    dedup_low = NewsDeduper(0.82, similarity=lambda x, y: low_sim(x, y))
    assert len(dedup_low.dedupe([a1, b1])) == 2
    dedup_high = NewsDeduper(0.82, similarity=lambda x, y: high_sim(x, y))
    kept = dedup_high.dedupe([a1, b1])
    assert len(kept) == 1


def test_three_cross_source_duplicates_collapse_to_one() -> None:
    items = [
        mk_item(provider_id="r", source="Reuters", title="LITE beats earnings",
                published=NOW),
        mk_item(provider_id="m", source="Moomoo", title="LITE beats earnings – Update",
                published=NOW),
        mk_item(provider_id="b", source="Benzinga", title="LITE beats earnings: quick take",
                published=NOW + timedelta(minutes=1)),
    ]
    dedup = NewsDeduper(0.82, similarity=lambda x, y: 0.95)
    result = dedup.dedupe(items)
    assert len(result) == 1
    # 合并后保留来源合并/related symbols 并集
    assert "·" in result[0].source


# ---------- 验收 4：全局限流（fake clock 不真等） ----------


class _FakeMonoClock:
    def __init__(self, start: float = 0.0) -> None:
        self.value = start

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def test_limiter_11th_call_waits_strictly_past_window() -> None:
    async def scenario() -> None:
        clock = _FakeMonoClock()
        sleeps: list[float] = []

        async def fake_sleep(secs: float) -> None:
            sleeps.append(secs)
            clock.advance(secs)

        limiter = SlidingWindowRateLimiter(
            rate=10, window_seconds=30.0, clock=clock, sleeper=fake_sleep
        )
        for _ in range(10):
            await limiter.acquire()  # 前 10 次立即通过
        assert sleeps == []
        await limiter.acquire()  # 第 11 次等待
        assert len(sleeps) == 1
        assert sleeps[0] > 30.0  # 严格超过 30 秒
        assert limiter.used_in_window == 1  # 窗口滑过后的当前占位仅新的一次

    asyncio.run(scenario())


def test_limiter_shared_across_providers() -> None:
    """所有 provider/query 共享同一个进程级 limiter。"""

    async def scenario() -> None:
        clock = _FakeMonoClock()
        sleeps: list[float] = []

        async def fake_sleep(secs: float) -> None:
            sleeps.append(secs)
            clock.advance(secs)

        shared = SlidingWindowRateLimiter(
            rate=3, window_seconds=30.0, clock=clock, sleeper=fake_sleep
        )
        # 模拟不同 provider/query 各占额度
        await shared.acquire()
        await shared.acquire()
        await shared.acquire()
        await shared.acquire()  # 来自“另一个 provider”的第 4 次也必须等待
        assert len(sleeps) == 1
        assert sleeps[0] > 30.0

    asyncio.run(scenario())


# ---------- 验收 6：缓存命中不耗额度、并发 single-flight ----------


def test_gateway_cache_hit_no_quota_and_single_flight() -> None:
    async def scenario() -> None:
        clock = _FakeMonoClock()
        calls = 0
        sleeps: list[float] = []

        async def fake_search(query: str, limit: int) -> list[NewsItem]:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0)  # 模拟耗时，制造并发窗口
            return [mk_item(title=f"{query} news")]

        async def fake_sleep(secs: float) -> None:
            sleeps.append(secs)
            clock.advance(secs)

        limiter = SlidingWindowRateLimiter(
            rate=10, window_seconds=30.0, clock=clock, sleeper=fake_sleep
        )
        gateway = SearchGateway(
            search_fn=fake_search,
            limiter=limiter,
            cache_ttl_seconds=300.0,
            clock=clock,
        )
        # 两个并发同 query → 只触发一次真实请求
        results = await asyncio.gather(
            gateway.search("LITE", 5), gateway.search("LITE", 5)
        )
        assert calls == 1
        assert len(results[0]) == 1 and len(results[1]) == 1
        # 缓存命中不消耗额度
        cached = await gateway.search("LITE", 5)
        assert cached
        assert calls == 1
        assert limiter.used_in_window == 1  # 只有第一个真实请求占额度

    asyncio.run(scenario())
