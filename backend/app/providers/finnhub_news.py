"""FinnhubNewsProvider（M8.1 补充新闻源，官方 Company News REST）。

边界（`PROVIDER_DATA_CONTRACT.md` §2）：
- `GET {base}/company-news?symbol=&from=YYYY-MM-DD&to=YYYY-MM-DD`；
- 鉴权使用**请求头 `X-Finnhub-Token`**（不把 token 放进 URL query，避免进入日志/Referer）；
- 逐 symbol 查询 → 由调用方（同步服务）做 symbol 轮转与限流；
- `datetime`（Unix 秒）→ UTC；缺 id 时使用既有 `stable_news_id`；
- 失败带稳定 reason_code；缺凭证 → `credentials_missing`（不发请求）。

离线测试：可注入 `httpx.AsyncClient`（`httpx.MockTransport`）。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.models.news import NewsItem, merge_news_relations, news_item_from_finnhub_company_news
from app.providers.errors import REASON_CREDENTIALS_MISSING
from app.providers.http_common import make_async_client, request_json
from app.providers.news_base import NewsProvider, NewsProviderError, SymbolNewsProvider

logger = logging.getLogger("mnr.providers.finnhub_news")

DEFAULT_BASE_URL = "https://api.finnhub.io/api/v1"
_COMPANY_NEWS_PATH = "/company-news"


class FinnhubNewsProvider(SymbolNewsProvider, NewsProvider):
    name = "finnhub"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = 8.0,
        response_max_bytes: int = 2_000_000,
        limiter=None,
        client=None,
        clock=None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.timeout_seconds = float(timeout_seconds)
        self.response_max_bytes = int(response_max_bytes)
        self.limiter = limiter
        self._client = client
        self._owns_client = False
        self._clock = clock
        self.last_request_count = 0

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def connect(self) -> None:
        if not self.configured:
            raise NewsProviderError(
                "Finnhub 凭证未配置（缺少 MNR_FINNHUB_API_KEY）",
                reason_code=REASON_CREDENTIALS_MISSING,
            )
        if self._client is None:
            self._client, self._owns_client = make_async_client(
                timeout_seconds=self.timeout_seconds
            )

    async def close(self) -> None:
        client, self._client = self._client, None
        owns, self._owns_client = self._owns_client, False
        if client is not None and owns:
            try:
                await client.aclose()
            except Exception as exc:  # pragma: no cover
                logger.warning("finnhub news client close error: %s", exc)

    # ---------- NewsProvider（关键词搜索复用） ----------

    async def search(self, query: str, limit: int = 10) -> list[NewsItem]:
        """仅对 ticker 形态查询按 symbol 查询（与 Alpaca 一致的保守语义）。"""
        from app.providers.alpaca_news import _looks_like_symbol

        if not _looks_like_symbol(query):
            return []
        now = self._now()
        return await self.fetch_symbols(
            [query.strip().upper()],
            since=now.replace(hour=0, minute=0, second=0, microsecond=0),
            until=now,
            max_items=max(1, int(limit)),
        )

    # ---------- SymbolNewsProvider ----------

    async def fetch_symbols(
        self,
        symbols: list[str],
        *,
        since: datetime,
        until: datetime,
        max_items: int,
    ) -> list[NewsItem]:
        wanted: list[str] = []
        for raw in symbols or []:
            symbol = str(raw).strip().upper()
            if symbol and symbol not in wanted:
                wanted.append(symbol)
        if not wanted:
            return []
        if not self.configured:
            raise NewsProviderError(
                "Finnhub 凭证未配置（缺少 MNR_FINNHUB_API_KEY）",
                reason_code=REASON_CREDENTIALS_MISSING,
            )
        if self._client is None:
            await self.connect()

        fetched = self._now()
        headers = {"X-Finnhub-Token": self.api_key}
        items_by_id: dict[str, NewsItem] = {}
        self.last_request_count = 0
        for symbol in wanted:
            if self.limiter is not None:
                await self.limiter.acquire()
            payload = await request_json(
                self._client,
                "GET",
                f"{self.base_url}{_COMPANY_NEWS_PATH}",
                provider="finnhub",
                params={
                    "symbol": symbol,
                    "from": _iso_date(since),
                    "to": _iso_date(until),
                },
                headers=headers,
                max_bytes=self.response_max_bytes,
            )
            self.last_request_count += 1
            if not isinstance(payload, list):
                raise NewsProviderError("Finnhub 响应结构非数组", reason_code="provider_error")
            symbol_items: dict[str, NewsItem] = {}
            for row in payload:
                item = news_item_from_finnhub_company_news(
                    row, query_symbol=symbol, fetched_at_utc=fetched
                )
                if item is None or not since <= item.published_at_utc <= until:
                    continue
                previous = symbol_items.get(item.id)
                symbol_items[item.id] = merge_news_relations(previous, item) if previous else item
            newest = sorted(symbol_items.values(), key=lambda item: (item.published_at_utc, item.id), reverse=True)
            for item in newest[:max(1, int(max_items))]:
                existing = items_by_id.get(item.id)
                items_by_id[item.id] = (
                    merge_news_relations(existing, item) if existing is not None else item
                )
        return list(items_by_id.values())

    async def fetch_history_page(self, symbols: list[str], *, since: datetime,
                                 until: datetime, cursor: str | None = None):
        """Untruncated company/day response; upstream completeness stays unknown."""
        from datetime import timedelta
        from app.catchup.models import HistoryPage, utc
        since, until = utc(since), utc(until)
        if (len(symbols) != 1 or cursor or since >= until
                or since.date() != (until - timedelta(microseconds=1)).date()):
            raise ValueError("Finnhub history requires one symbol and one UTC day")
        if not self.configured:
            raise NewsProviderError("Finnhub credentials missing",
                                    reason_code=REASON_CREDENTIALS_MISSING)
        if self._client is None:
            await self.connect()
        if self.limiter is not None:
            await self.limiter.acquire()
        payload = await request_json(
            self._client, "GET", f"{self.base_url}{_COMPANY_NEWS_PATH}",
            provider=self.name,
            params={"symbol": symbols[0], "from": _iso_date(since),
                    "to": _iso_date(until - timedelta(microseconds=1))},
            headers={"X-Finnhub-Token": self.api_key},
            max_bytes=self.response_max_bytes)
        if not isinstance(payload, list):
            raise NewsProviderError("invalid company history response",
                                    reason_code="provider_error")
        fetched, items, rejected = self._now(), [], 0
        for row in payload:
            item = news_item_from_finnhub_company_news(
                row, query_symbol=symbols[0], fetched_at_utc=fetched)
            if item is None:
                rejected += 1
            elif since <= item.published_at_utc < until:
                items.append(item)
        return HistoryPage(tuple(items), len(payload), rejected=rejected,
                           completeness_known=False,
                           reason="unpaginated_upstream_coverage_unknown")

    # ---------- 内部 ----------

    def _now(self) -> datetime:
        if self._clock is not None:
            return self._clock()
        return datetime.now(timezone.utc)


def _iso_date(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).date().isoformat()
