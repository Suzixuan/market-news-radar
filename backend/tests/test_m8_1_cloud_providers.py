"""M8.1 Provider 契约测试（Alpaca News / Finnhub News / Finnhub Quote）。

全部离线：httpx.MockTransport（零真实网络）、无凭证、无 OpenD。
覆盖任务包 §12「Provider 契约测试」：多 symbol、分页、精确时间、空结果、重复页、
429、401/403、5xx、超时、取消、缺字段、限流、stale、单 symbol 错误、整轮错误、恢复，
以及「日志与状态不含密钥/Authorization/token query」。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.models.news import parse_rfc3339_utc
from app.providers.alpaca_news import AlpacaNewsProvider
from app.providers.errors import (
    REASON_CREDENTIALS_INVALID,
    REASON_CREDENTIALS_MISSING,
    REASON_PROVIDER_ERROR,
    REASON_RATE_LIMITED,
    REASON_TIMEOUT,
    ProviderError,
)
from app.providers.finnhub_news import FinnhubNewsProvider
from app.providers.finnhub_quote import FinnhubQuoteProvider, quote_from_payload
from app.providers.news_base import NewsProviderError

NOW = datetime(2026, 9, 11, 15, 30, tzinfo=timezone.utc)
API_KEY = "test-key-should-never-leak"


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _alpaca_handler(requests: list[httpx.Request], payloads: list[dict]):
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        index = min(len(requests) - 1, len(payloads) - 1)
        return httpx.Response(200, json=payloads[index])

    return handler


def _article(**overrides) -> dict:
    base = {
        "id": 1001,
        "headline": "LITE Reports Fourth Quarter and Full Year Earnings Results",
        "author": "newsroom",
        "created_at": "2026-09-11T15:00:00Z",
        "updated_at": "2026-09-11T15:05:00Z",
        "summary": "Revenue growth and margin expansion drove results.",
        "content": "<p>full body that must not be stored</p>",
        "symbols": ["LITE", "GLW"],
        "source": "PR Newswire",
        "url": "https://example.invalid/lite-q4",
        "images": [],
    }
    base.update(overrides)
    return base


# ---------------- Alpaca News ----------------


def test_alpaca_multi_symbol_maps_fields_and_time() -> None:
    requests: list[httpx.Request] = []
    provider = AlpacaNewsProvider(
        api_key_id="key-id",
        api_secret_key=API_KEY,
        client=_client(_alpaca_handler(requests, [{"news": [_article()], "next_page_token": None}])),
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        items = await provider.fetch_symbols(
            ["lite", "GLW", "LITE"],
            since=NOW - timedelta(hours=6),
            until=NOW,
            max_items=50,
        )
        await provider.close()
        return items

    items = asyncio.run(run())
    assert len(items) == 1
    item = items[0]
    assert item.id == "alpaca:1001"
    assert item.provider == "alpaca"
    assert item.provider_id == "1001"
    assert item.title.startswith("LITE Reports")
    assert item.related_symbols == ["LITE", "GLW"]
    assert item.source == "PR Newswire"
    assert item.url == "https://example.invalid/lite-q4"
    assert item.raw_text == "Revenue growth and margin expansion drove results."
    assert "full body" not in (item.raw_text or "")
    assert item.published_at_utc == parse_rfc3339_utc("2026-09-11T15:00:00Z")
    assert item.source_time_raw == "2026-09-11T15:00:00Z"

    request = requests[0]
    assert request.url.path == "/v1beta1/news"
    params = dict(request.url.params)
    assert params["symbols"] == "LITE,GLW"
    assert params["sort"] == "desc"
    assert params["include_content"] == "false"
    assert params["exclude_contentless"] == "true"
    assert params["start"].endswith("Z") and params["end"].endswith("Z")
    # 鉴权只在请求头，URL 中不出现密钥
    assert request.headers["APCA-API-KEY-ID"] == "key-id"
    assert request.headers["APCA-API-SECRET-KEY"] == API_KEY
    assert API_KEY not in str(request.url)


def test_alpaca_pagination_is_bounded_and_deduped() -> None:
    requests: list[httpx.Request] = []
    pages = [
        {"news": [_article(id=1)], "next_page_token": "page-2"},
        {"news": [_article(id=1), _article(id=2, headline="GLW wins fiber order")], "next_page_token": "page-3"},
        {"news": [_article(id=3)], "next_page_token": None},
    ]
    provider = AlpacaNewsProvider(
        api_key_id="k",
        api_secret_key=API_KEY,
        client=_client(_alpaca_handler(requests, pages)),
        max_pages=2,
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        items = await provider.fetch_symbols(["GLW"], since=NOW - timedelta(days=1), until=NOW, max_items=50)
        await provider.close()
        return items

    items = asyncio.run(run())
    assert [item.provider_id for item in items] == ["1", "2"]  # 重复页只算一次
    assert len(requests) == 2  # max_pages 上界
    assert "page_token" in dict(requests[1].url.params)


def test_alpaca_max_items_is_respected() -> None:
    requests: list[httpx.Request] = []
    pages = [{"news": [_article(id=i) for i in range(1, 6)], "next_page_token": None}]
    provider = AlpacaNewsProvider(
        api_key_id="k",
        api_secret_key=API_KEY,
        client=_client(_alpaca_handler(requests, pages)),
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        items = await provider.fetch_symbols(["LITE"], since=NOW - timedelta(days=1), until=NOW, max_items=3)
        await provider.close()
        return items

    assert len(asyncio.run(run())) == 3


def test_alpaca_empty_result_is_success() -> None:
    requests: list[httpx.Request] = []
    provider = AlpacaNewsProvider(
        api_key_id="k",
        api_secret_key=API_KEY,
        client=_client(_alpaca_handler(requests, [{"news": [], "next_page_token": None}])),
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        items = await provider.fetch_symbols(["LITE"], since=NOW - timedelta(hours=1), until=NOW, max_items=10)
        await provider.close()
        return items

    assert asyncio.run(run()) == []


def test_alpaca_drops_rows_without_time_or_headline() -> None:
    requests: list[httpx.Request] = []
    payload = {
        "news": [
            _article(id=1, created_at=None),
            _article(id=2, headline="   "),
            _article(id=3, created_at="not-a-time"),
            _article(id=4),
        ],
        "next_page_token": None,
    }
    provider = AlpacaNewsProvider(
        api_key_id="k",
        api_secret_key=API_KEY,
        client=_client(_alpaca_handler(requests, [payload])),
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        items = await provider.fetch_symbols(["LITE"], since=NOW - timedelta(hours=1), until=NOW, max_items=10)
        await provider.close()
        return items

    items = asyncio.run(run())
    assert [item.provider_id for item in items] == ["4"]


@pytest.mark.parametrize(
    "status,expected",
    [
        (401, REASON_CREDENTIALS_INVALID),
        (403, REASON_CREDENTIALS_INVALID),
        (429, REASON_RATE_LIMITED),
        (500, REASON_PROVIDER_ERROR),
        (503, REASON_PROVIDER_ERROR),
    ],
)
def test_alpaca_http_errors_map_to_reason_codes(status: int, expected: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"Retry-After": "7"}, text="upstream said no")

    provider = AlpacaNewsProvider(
        api_key_id="k", api_secret_key=API_KEY, client=_client(handler), clock=lambda: NOW
    )

    async def run():
        await provider.connect()
        try:
            await provider.fetch_symbols(["LITE"], since=NOW - timedelta(hours=1), until=NOW, max_items=5)
        finally:
            await provider.close()

    with pytest.raises(ProviderError) as excinfo:
        asyncio.run(run())
    assert excinfo.value.reason_code == expected
    assert API_KEY not in str(excinfo.value)
    assert "authorization" not in str(excinfo.value).lower()
    if expected == REASON_RATE_LIMITED:
        assert excinfo.value.retry_after_seconds == 7.0


def test_alpaca_timeout_maps_to_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("slow", request=request)

    provider = AlpacaNewsProvider(
        api_key_id="k", api_secret_key=API_KEY, client=_client(handler), clock=lambda: NOW
    )

    async def run():
        await provider.connect()
        try:
            await provider.fetch_symbols(["LITE"], since=NOW - timedelta(hours=1), until=NOW, max_items=5)
        finally:
            await provider.close()

    with pytest.raises(ProviderError) as excinfo:
        asyncio.run(run())
    assert excinfo.value.reason_code == REASON_TIMEOUT


def test_alpaca_cancellation_is_not_swallowed() -> None:
    async def scenario() -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise asyncio.CancelledError()

        provider = AlpacaNewsProvider(
            api_key_id="k", api_secret_key=API_KEY, client=_client(handler), clock=lambda: NOW
        )
        await provider.connect()
        with pytest.raises(asyncio.CancelledError):
            await provider.fetch_symbols(["LITE"], since=NOW - timedelta(hours=1), until=NOW, max_items=5)
        await provider.close()

    asyncio.run(scenario())


def test_alpaca_missing_credentials_sends_no_request() -> None:
    requests: list[httpx.Request] = []
    provider = AlpacaNewsProvider(
        api_key_id=None,
        api_secret_key=None,
        client=_client(_alpaca_handler(requests, [{"news": [_article()]}])),
        clock=lambda: NOW,
    )

    async def run():
        try:
            await provider.fetch_symbols(["LITE"], since=NOW - timedelta(hours=1), until=NOW, max_items=5)
        finally:
            await provider.close()

    with pytest.raises(NewsProviderError) as excinfo:
        asyncio.run(run())
    assert excinfo.value.reason_code == REASON_CREDENTIALS_MISSING
    assert requests == []


def test_alpaca_search_only_treats_ticker_like_queries() -> None:
    requests: list[httpx.Request] = []
    provider = AlpacaNewsProvider(
        api_key_id="k",
        api_secret_key=API_KEY,
        client=_client(_alpaca_handler(requests, [{"news": [_article()], "next_page_token": None}])),
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        free_text = await provider.search("Lumentum Holdings", limit=5)
        ticker = await provider.search("lite", limit=5)
        await provider.close()
        return free_text, ticker

    free_text, ticker = asyncio.run(run())
    assert free_text == []
    assert len(ticker) == 1
    assert len(requests) == 1
    assert dict(requests[0].url.params)["symbols"] == "LITE"


def test_alpaca_never_logs_credentials(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="unauthorized")

    provider = AlpacaNewsProvider(
        api_key_id="key-id-value", api_secret_key=API_KEY, client=_client(handler), clock=lambda: NOW
    )

    async def run():
        await provider.connect()
        try:
            await provider.fetch_symbols(["LITE"], since=NOW - timedelta(hours=1), until=NOW, max_items=5)
        finally:
            await provider.close()

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(ProviderError):
            asyncio.run(run())
    joined = " ".join(record.getMessage() for record in caplog.records)
    assert API_KEY not in joined
    assert "key-id-value" not in joined


# ---------------- Finnhub Company News ----------------


def _finnhub_news_row(**overrides) -> dict:
    base = {
        "category": "company",
        "datetime": int(datetime(2026, 9, 11, 14, 0, tzinfo=timezone.utc).timestamp()),
        "headline": "GLW announces fiber capacity expansion",
        "id": 555,
        "image": "https://example.invalid/i.png",
        "related": "GLW,LITE",
        "source": "Reuters",
        "summary": "Capacity expansion announced.",
        "url": "https://example.invalid/glw-expansion",
    }
    base.update(overrides)
    return base


def test_finnhub_news_per_symbol_maps_fields_and_header_token() -> None:
    requests: list[httpx.Request] = []
    provider = FinnhubNewsProvider(
        api_key=API_KEY,
        client=_client(lambda request: (requests.append(request), httpx.Response(200, json=[_finnhub_news_row()]))[1]),
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        items = await provider.fetch_symbols(
            ["GLW", "LITE"], since=NOW - timedelta(days=2), until=NOW, max_items=20
        )
        await provider.close()
        return items

    items = asyncio.run(run())
    # Phase B 契约：同一 provider ID 在逐 symbol 轮询中再次出现时**合并 relation**
    # （不再是 provider 级全局 seen 直接跳过），且每个 symbol 都真实发出请求。
    assert len(items) == 1, "同一 provider ID 只能保留一个对象"
    assert [item.provider for item in items] == ["finnhub"]
    assert [dict(request.url.params)["symbol"] for request in requests] == ["GLW", "LITE"]
    first = items[0]
    assert first.provider_id == "555"
    assert first.related_symbols == ["GLW", "LITE"]
    assert first.published_at_utc == datetime(2026, 9, 11, 14, 0, tzinfo=timezone.utc)
    assert first.source == "Reuters"
    assert first.category == "company"
    assert first.raw_text == "Capacity expansion announced."
    request = requests[0]
    assert request.url.path == "/api/v1/company-news"
    assert dict(request.url.params)["symbol"] == "GLW"
    assert "token" not in str(request.url)
    assert request.headers["X-Finnhub-Token"] == API_KEY


def test_finnhub_news_per_symbol_budget_is_not_shared_across_symbols() -> None:
    """Phase B 契约：`max_items` 是**每 symbol** 预算，单只 ticker 不得吃满整组预算。"""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        symbol = dict(request.url.params)["symbol"]
        requests.append(request)
        # 每只 ticker 各有 5 条与 symbol 绑定的不同文章（不跨 symbol 撞 ID）
        return httpx.Response(
            200,
            json=[
                _finnhub_news_row(id=f"{symbol}-{index}", headline=f"{symbol} story {index}")
                for index in range(1, 6)
            ],
        )

    provider = FinnhubNewsProvider(
        api_key=API_KEY,
        client=_client(handler),
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        try:
            only_glw = await provider.fetch_symbols(
                ["GLW"], since=NOW - timedelta(days=1), until=NOW, max_items=2
            )
            both = await provider.fetch_symbols(
                ["GLW", "LITE"], since=NOW - timedelta(days=1), until=NOW, max_items=2
            )
        finally:
            await provider.close()
        return only_glw, both

    only_glw, both = asyncio.run(run())
    assert len(only_glw) == 2  # 单 symbol 上限 2，不是全批共享
    assert len(both) == 4  # 2 + 2：两只各自拿到自己的预算
    assert [dict(request.url.params)["symbol"] for request in requests] == [
        "GLW",
        "GLW",
        "LITE",
    ]


def test_finnhub_news_related_falls_back_to_query_symbol() -> None:
    provider = FinnhubNewsProvider(
        api_key=API_KEY,
        client=_client(lambda request: httpx.Response(200, json=[_finnhub_news_row(related="")])),
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        items = await provider.fetch_symbols(["CRWV"], since=NOW - timedelta(days=1), until=NOW, max_items=5)
        await provider.close()
        return items

    items = asyncio.run(run())
    assert items[0].related_symbols == ["CRWV"]


def test_finnhub_news_missing_id_uses_existing_stable_key() -> None:
    provider = FinnhubNewsProvider(
        api_key=API_KEY,
        client=_client(lambda request: httpx.Response(200, json=[_finnhub_news_row(id=None)])),
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        items = await provider.fetch_symbols(["GLW"], since=NOW - timedelta(days=1), until=NOW, max_items=5)
        await provider.close()
        return items

    item = asyncio.run(run())[0]
    assert item.provider_id is None
    assert item.id.startswith("finnhub:")


def test_finnhub_news_drops_bad_rows_and_dedupes() -> None:
    rows = [
        _finnhub_news_row(id=1),
        _finnhub_news_row(id=1),  # 重复
        _finnhub_news_row(id=2, datetime=None),
        _finnhub_news_row(id=3, headline=""),
    ]
    provider = FinnhubNewsProvider(
        api_key=API_KEY,
        client=_client(lambda request: httpx.Response(200, json=rows)),
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        items = await provider.fetch_symbols(["GLW"], since=NOW - timedelta(days=1), until=NOW, max_items=10)
        await provider.close()
        return items

    items = asyncio.run(run())
    assert [item.provider_id for item in items] == ["1"]


def test_finnhub_news_rate_limit_and_limiter_used() -> None:
    calls: list[str] = []

    class Limiter:
        async def acquire(self) -> None:
            calls.append("acquire")

    provider = FinnhubNewsProvider(
        api_key=API_KEY,
        limiter=Limiter(),
        client=_client(lambda request: httpx.Response(429, text="too many")),
        clock=lambda: NOW,
    )

    async def run():
        await provider.connect()
        try:
            await provider.fetch_symbols(["GLW"], since=NOW - timedelta(days=1), until=NOW, max_items=5)
        finally:
            await provider.close()

    with pytest.raises(ProviderError) as excinfo:
        asyncio.run(run())
    assert excinfo.value.reason_code == REASON_RATE_LIMITED
    assert calls == ["acquire"]


def test_finnhub_news_missing_credentials_sends_no_request() -> None:
    calls: list[httpx.Request] = []
    provider = FinnhubNewsProvider(
        api_key=None,
        client=_client(lambda request: (calls.append(request), httpx.Response(200, json=[]))[1]),
        clock=lambda: NOW,
    )

    async def run():
        try:
            await provider.fetch_symbols(["GLW"], since=NOW - timedelta(days=1), until=NOW, max_items=5)
        finally:
            await provider.close()

    with pytest.raises(NewsProviderError) as excinfo:
        asyncio.run(run())
    assert excinfo.value.reason_code == REASON_CREDENTIALS_MISSING
    assert calls == []


# ---------------- Finnhub Quote ----------------


def test_quote_from_payload_maps_values_and_keeps_unknown() -> None:
    payload = {
        "c": 118.4,
        "d": 3.2,
        "dp": 2.7,
        "h": 119.0,
        "l": 114.2,
        "o": 115.0,
        "pc": 115.2,
        "t": int(datetime(2026, 9, 11, 15, 0, tzinfo=timezone.utc).timestamp()),
    }
    quote = quote_from_payload("lite", payload)
    assert quote is not None
    assert quote.symbol == "LITE"
    assert quote.last_price == 118.4
    assert quote.prev_close == 115.2
    assert quote.open_price == 115.0
    assert quote.high_price == 119.0
    assert quote.low_price == 114.2
    assert quote.volume is None and quote.turnover is None
    assert quote.market_session == "UNKNOWN"
    assert quote.source_time_utc == datetime(2026, 9, 11, 15, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("payload", [{}, {"c": 0}, {"c": None}, {"c": -3}, {"c": "N/A"}])
def test_quote_from_payload_rejects_invalid_price(payload: dict) -> None:
    assert quote_from_payload("LITE", payload) is None


def test_finnhub_quote_stream_yields_and_isolates_symbol_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        symbol = dict(request.url.params)["symbol"]
        if symbol == "BAD":
            return httpx.Response(500, text="boom")
        return httpx.Response(200, json={"c": 10.0, "pc": 9.0, "t": 1757600000})

    provider = FinnhubQuoteProvider(
        api_key=API_KEY,
        client=_client(handler),
        poll_seconds=0.01,
        sleeper=lambda _s: asyncio.sleep(0),
    )

    async def run():
        await provider.connect()
        await provider.subscribe(["BAD", "LITE"])
        stream = provider.stream_quotes()
        quote = await asyncio.wait_for(stream.__anext__(), timeout=2)
        await stream.aclose()
        await provider.close()
        return quote

    quote = asyncio.run(run())
    assert quote.symbol == "LITE"
    assert provider.symbol_errors == 1
    assert provider.quotes_yielded == 1
    assert provider.last_error is not None


def test_finnhub_quote_whole_round_failure_raises_with_reason() -> None:
    provider = FinnhubQuoteProvider(
        api_key=API_KEY,
        client=_client(lambda request: httpx.Response(503, text="down")),
        poll_seconds=0.01,
        sleeper=lambda _s: asyncio.sleep(0),
    )

    async def run():
        await provider.connect()
        await provider.subscribe(["LITE", "GLW"])
        stream = provider.stream_quotes()
        with pytest.raises(ProviderError) as excinfo:
            await asyncio.wait_for(stream.__anext__(), timeout=2)
        await stream.aclose()
        await provider.close()
        return excinfo.value

    error = asyncio.run(run())
    assert error.reason_code == REASON_PROVIDER_ERROR


def test_finnhub_quote_rate_limit_sets_cooldown() -> None:
    provider = FinnhubQuoteProvider(
        api_key=API_KEY,
        client=_client(lambda request: httpx.Response(429, headers={"Retry-After": "2"}, text="slow down")),
        cooldown_seconds=5,
        sleeper=lambda _s: asyncio.sleep(0),
    )

    async def run():
        await provider.connect()
        await provider.subscribe(["LITE"])
        stream = provider.stream_quotes()
        with pytest.raises(ProviderError):
            await asyncio.wait_for(stream.__anext__(), timeout=2)
        await stream.aclose()
        await provider.close()

    asyncio.run(run())
    assert provider.rate_limited == 1
    assert provider._cooldown_until > 0  # noqa: SLF001 - 断言真实冷却被设置


def test_finnhub_quote_missing_key_raises_credentials_missing() -> None:
    provider = FinnhubQuoteProvider(api_key=None)

    async def run():
        with pytest.raises(ProviderError) as excinfo:
            await provider.connect()
        return excinfo.value

    error = asyncio.run(run())
    assert error.reason_code == REASON_CREDENTIALS_MISSING
    assert API_KEY not in str(error)


def test_finnhub_quote_stale_timestamp_is_counted() -> None:
    old = int((datetime.now(timezone.utc) - timedelta(hours=2)).timestamp())
    provider = FinnhubQuoteProvider(
        api_key=API_KEY,
        client=_client(lambda request: httpx.Response(200, json={"c": 10.0, "pc": 9.0, "t": old})),
        stale_after_seconds=60,
        poll_seconds=0.01,
        sleeper=lambda _s: asyncio.sleep(0),
    )

    async def run():
        await provider.connect()
        await provider.subscribe(["LITE"])
        stream = provider.stream_quotes()
        await asyncio.wait_for(stream.__anext__(), timeout=2)
        await stream.aclose()
        await provider.close()

    asyncio.run(run())
    assert provider.stale_quotes == 1
    assert json.dumps(provider.stats())  # 计数可 JSON 序列化（无价格对象）
