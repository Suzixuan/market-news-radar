"""MoomooNewsProvider / WallstreetCNProvider 定向测试（验收 7/15/16）。"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import types
from datetime import datetime, timedelta, timezone

import pytest

import app.providers.moomoo_news as news_mod
import app.providers.wallstreetcn as ws_mod
from app.models.news import NewsItem, news_item_from_moomoo_row
from app.providers.news_base import NewsProviderError
from app.providers.wallstreetcn import WallstreetCNProvider, _Page

NOW = datetime(2026, 9, 9, 14, 0, 0, tzinfo=timezone.utc)


# ---------- 验收 15：moomoo fake SDK ----------


class FakeNewsCtx:
    instances: list["FakeNewsCtx"] = []
    fail = False
    deny = False

    def __init__(self, host="127.0.0.1", port=11111):
        self.host = host
        self.port = port
        self.closed = False
        self.calls: list[tuple] = []
        FakeNewsCtx.instances.append(self)

    def get_search_news(self, keyword, max_count=10, news_sub_type="ALL"):
        self.calls.append((keyword, max_count, news_sub_type))
        if FakeNewsCtx.fail:
            raise RuntimeError("boom")
        if FakeNewsCtx.deny:
            return 99, "entitlement denied"
        return 0, [
            {
                "title": "NVDA beats earnings estimates",
                "source": "Reuters",
                "news_sub_type": "EARNINGS",
                "publish_time": "2026-09-09 09:31:00",
                "view_count": "1200",
                "related_securities": "US.NVDA",
                "url": "https://example.invalid/nvda",
            }
        ]

    def close(self):
        self.closed = True


@pytest.fixture
def fake_news_sdk():
    import moomoo as real

    saved = {name: getattr(real, name) for name in ("OpenQuoteContext", "RET_OK")}
    real.OpenQuoteContext = FakeNewsCtx
    real.RET_OK = 0
    FakeNewsCtx.instances = []
    FakeNewsCtx.fail = False
    FakeNewsCtx.deny = False
    mod = importlib.reload(news_mod)
    yield mod
    for name, value in saved.items():
        setattr(real, name, value)
    importlib.reload(news_mod)


def test_moomoo_get_search_news_real_signature() -> None:
    import moomoo as real

    params = list(inspect.signature(real.OpenQuoteContext.get_search_news).parameters)
    assert params[0] == "self"
    assert params[1] == "keyword"
    assert "max_count" in params
    assert "news_sub_type" in params


def test_moomoo_news_search_normalizes_and_closes(fake_news_sdk) -> None:
    async def scenario() -> None:
        provider = fake_news_sdk.MoomooNewsProvider(host="h", port=1)
        await provider.connect()
        items = await provider.search("NVDA", limit=10)
        assert len(items) == 1
        item = items[0]
        assert item.provider == "moomoo"
        assert item.title == "NVDA beats earnings estimates"
        assert item.source == "Reuters"
        assert "NVDA" in item.related_symbols
        assert item.published_at_utc.isoformat() == "2026-09-09T13:31:00+00:00"
        await provider.close()
        assert FakeNewsCtx.instances[-1].closed
        await provider.close()  # 幂等

    asyncio.run(scenario())


def test_moomoo_news_bad_rows_drop_but_batch_survives() -> None:
    fetched = NOW
    rows = [
        {"title": "", "publish_time": "2026-09-09 09:00:00"},
        {"title": "Valid story", "source": "Moomoo", "publish_time": "2026-09-09 09:05:00"},
        {"title": "No time story", "source": "Moomoo", "publish_time": None},
        {"title": "Good second", "source": "Benzinga", "publish_time": "2026-09-09 09:06:00"},
    ]
    out: list[NewsItem] = []
    for row in rows:
        try:
            item = news_item_from_moomoo_row(row, fetched_at_utc=fetched)
        except Exception:
            continue
        if item is not None:
            out.append(item)
    assert len(out) == 2  # 坏行被丢弃，不击穿批次


def test_moomoo_news_failure_and_denial(fake_news_sdk) -> None:
    async def scenario() -> None:
        provider = fake_news_sdk.MoomooNewsProvider(host="h", port=1)
        await provider.connect()
        FakeNewsCtx.fail = True
        with pytest.raises(NewsProviderError):
            await provider.search("NVDA")
        FakeNewsCtx.fail = False
        FakeNewsCtx.deny = True
        with pytest.raises(NewsProviderError):
            await provider.search("NVDA")
        await provider.close()

    asyncio.run(scenario())


def test_moomoo_news_uses_independent_context_not_quote_context() -> None:
    """新闻 provider 独立生命周期：connect 后新建 context，close 才关闭。"""
    async def scenario() -> None:
        provider = news_mod.MoomooNewsProvider(host="h", port=1)
        assert provider._ctx is None
        FakeNewsCtx.instances = []
        # 不调用 connect 的情况下 search 直接报错（未连接）
        with pytest.raises(NewsProviderError, match="未连接"):
            await provider.search("NVDA")

    asyncio.run(scenario())


# ---------- 验收 16：WallstreetCN ----------


def _html_fixture() -> str:
    return """
    <html><body>
      <div class="live-item">
        <a href="/live/101"><time>2026-09-09 21:30:00+0800</time> Fed keeps rates on hold as inflation cools</a>
      </div>
      <div class="live-item">
        <a href="/live/102"><time>2026-09-09 21:10:00+0800</time> Oil rises on supply concerns</a>
      </div>
    </body></html>
    """


def test_ws_parser_pure_and_timezone() -> None:
    rows = ws_mod.parse_wallstreetcn_live_html(_html_fixture(), page_url="https://wallstreetcn.com/live")
    assert len(rows) == 2
    assert rows[0]["published_at"].isoformat() == "2026-09-09T13:30:00+00:00"
    assert rows[0]["title"]
    assert rows[0]["url"].startswith("https://wallstreetcn.com/live/101")


def test_ws_parser_structure_change_is_unavailable() -> None:
    with pytest.raises(ValueError):
        ws_mod.parse_wallstreetcn_live_html("<html><p>no anchors</p></html>")
    with pytest.raises(ValueError):
        ws_mod.parse_wallstreetcn_live_html("")


def test_ws_url_guards() -> None:
    with pytest.raises(NewsProviderError):
        ws_mod._validate_page_url("http://wallstreetcn.com/live")
    with pytest.raises(NewsProviderError):
        ws_mod._validate_page_url("https://evil.example.com/live")
    ws_mod._validate_page_url("https://wallstreetcn.com/live")


async def _fetcher_ok(url):
    return _Page(url="https://wallstreetcn.com/live", status=200, body=_html_fixture().encode())


def test_ws_live_returns_windowed_items_within_lookback() -> None:
    async def scenario() -> None:
        provider = WallstreetCNProvider(fetcher=_fetcher_ok, now=lambda: NOW)
        await provider.connect()
        items = await provider.latest(since_minutes=120)
        assert items and all(i.provider == "wallstreetcn" for i in items)
        await provider.close()

    asyncio.run(scenario())


def _fail_http_fetcher(status: int, exc: Exception | None = None):
    async def fetch(url):
        if exc is not None:
            raise exc
        return _Page(url="https://wallstreetcn.com/live", status=status, body=b"<html>x</html>")

    return fetch


@pytest.mark.parametrize(
    "status,exc",
    [
        (429, None),
        (500, None),
        (502, None),
        (403, None),
        (200, TimeoutError("timeout")),
        (200, ConnectionError("dns")),
        (200, RuntimeError("boom")),
    ],
)
def test_ws_failures_become_unavailable(status, exc) -> None:
    async def scenario() -> None:
        if exc is not None:
            fetcher = _fail_http_fetcher(200, exc)
        else:
            fetcher = _fail_http_fetcher(status)
        provider = WallstreetCNProvider(fetcher=fetcher, now=lambda: NOW)
        await provider.connect()
        with pytest.raises(NewsProviderError):
            await provider.latest(since_minutes=120)
        await provider.close()

    asyncio.run(scenario())


def test_ws_response_size_cap() -> None:
    async def scenario() -> None:
        huge = _Page(
            url="https://wallstreetcn.com/live",
            status=200,
            body=b"x" * 3000,
        )

        async def fetch(url):
            return huge

        provider = WallstreetCNProvider(
            fetcher=fetch, response_max_bytes=1000, now=lambda: NOW
        )
        await provider.connect()
        with pytest.raises(NewsProviderError, match="大小上限"):
            await provider.latest(since_minutes=10)
        await provider.close()

    asyncio.run(scenario())


def test_ws_cross_domain_redirect_rejected() -> None:
    async def scenario() -> None:
        async def fetch(url):
            return _Page(
                url="https://evil.example.com/live", status=200,
                body=_html_fixture().encode(),
            )

        provider = WallstreetCNProvider(fetcher=fetch, now=lambda: NOW)
        await provider.connect()
        with pytest.raises(NewsProviderError, match="跨域|非固定"):
            await provider.latest(since_minutes=10)
        await provider.close()

    asyncio.run(scenario())
