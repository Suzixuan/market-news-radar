"""AlpacaNewsProvider（M8.1 主新闻源，官方 REST News API）。

边界（`PROVIDER_DATA_CONTRACT.md` §1）：
- `GET {base}/v1beta1/news`，鉴权头 `APCA-API-KEY-ID` / `APCA-API-SECRET-KEY`（**不出现在 URL**）；
- 支持 `symbols`（多 symbol 单请求）、`start/end`、`sort=desc`、`limit`、`page_token`；
  分页有上界（`max_pages`），防止无界翻页；
- `include_content=false`：不请求正文；`summary` 仍映射到 `raw_text`；
- 时间只使用官方 `created_at`（RFC3339）；缺时间/缺标题/缺 id 的行丢弃，绝不猜；
- 缺凭证 → `credentials_missing`（**不发起任何请求**）；401/403/429/5xx/超时分别形成稳定 reason_code；
- `search()` 主要是给既有调查链复用：只有“像 ticker 的查询”才按 symbol 查询，自由文本返回空。

离线测试：可注入 `httpx.AsyncClient`（`httpx.MockTransport`），本类不会关闭注入的 client。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from app.models.news import NewsItem, news_item_from_alpaca_article
from app.providers.errors import (
    REASON_CREDENTIALS_MISSING,
    ProviderError,
)
from app.providers.http_common import make_async_client, request_json
from app.providers.news_base import NewsProvider, NewsProviderError, SymbolNewsProvider

logger = logging.getLogger("mnr.providers.alpaca_news")

DEFAULT_BASE_URL = "https://data.alpaca.markets"
_NEWS_PATH = "/v1beta1/news"

#: 只把“看起来是美股 ticker”的查询当作 symbol；其余自由文本不猜、返回空。
_ALLOWED_SYMBOL_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-")


class NewsFetchResult(list[NewsItem]):
    """Per-call page exhaustion; valid item count alone cannot prove coverage."""
    truncated: bool = False


def _looks_like_symbol(query: str) -> bool:
    text = (query or "").strip().upper()
    if not (1 <= len(text) <= 12):
        return False
    return all(ch in _ALLOWED_SYMBOL_CHARS for ch in text) and any(
        ch.isalpha() for ch in text
    )


class AlpacaNewsProvider(SymbolNewsProvider, NewsProvider):
    name = "alpaca"

    def __init__(
        self,
        *,
        api_key_id: str | None = None,
        api_secret_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = 8.0,
        response_max_bytes: int = 2_000_000,
        page_limit: int = 50,
        max_pages: int = 2,
        include_content: bool = False,
        limiter=None,
        client=None,
        clock=None,
    ) -> None:
        self.api_key_id = (api_key_id or "").strip()
        self.api_secret_key = (api_secret_key or "").strip()
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.timeout_seconds = float(timeout_seconds)
        self.response_max_bytes = int(response_max_bytes)
        self.page_limit = max(1, min(int(page_limit), 50))
        self.max_pages = max(1, int(max_pages))
        self.include_content = bool(include_content)
        self.limiter = limiter
        self._client = client
        self._owns_client = False
        self._clock = clock
        self.last_page_count = 0

    # ---------- 生命周期 ----------

    @property
    def configured(self) -> bool:
        return bool(self.api_key_id and self.api_secret_key)

    async def connect(self) -> None:
        if not self.configured:
            raise NewsProviderError(
                "Alpaca 凭证未配置（缺少 MNR_ALPACA_API_KEY_ID / MNR_ALPACA_API_SECRET_KEY）",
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
            except Exception as exc:  # pragma: no cover - 关闭失败不影响状态
                logger.warning("alpaca client close error: %s", exc)

    # ---------- NewsProvider（关键词搜索复用） ----------

    async def search(self, query: str, limit: int = 10) -> list[NewsItem]:
        """仅对 ticker 形态的查询按 symbol 查询；自由文本返回空（不猜）。"""
        if not _looks_like_symbol(query):
            return []
        now = self._now()
        return await self.fetch_symbols(
            [query.strip().upper()],
            since=now - timedelta(minutes=120),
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
                "Alpaca 凭证未配置（缺少 MNR_ALPACA_API_KEY_ID / MNR_ALPACA_API_SECRET_KEY）",
                reason_code=REASON_CREDENTIALS_MISSING,
            )
        if self._client is None:
            await self.connect()

        fetched = self._now()
        limit = max(1, min(int(max_items), self.page_limit))
        params: dict[str, str | int | bool] = {
            "symbols": ",".join(wanted),
            "start": _iso_z(since),
            "end": _iso_z(until),
            "sort": "desc",
            "limit": limit,
            "include_content": "true" if self.include_content else "false",
            "exclude_contentless": "true",
        }
        headers = {
            "APCA-API-KEY-ID": self.api_key_id,
            "APCA-API-SECRET-KEY": self.api_secret_key,
        }

        items = NewsFetchResult()
        seen_ids: set[str] = set()
        self.last_page_count = 0
        for _page in range(self.max_pages):
            if self.limiter is not None:
                await self.limiter.acquire()
            payload = await request_json(
                self._client,
                "GET",
                f"{self.base_url}{_NEWS_PATH}",
                provider="alpaca",
                params=params,
                headers=headers,
                max_bytes=self.response_max_bytes,
            )
            self.last_page_count += 1
            if not isinstance(payload, dict):
                raise ProviderError(
                    "alpaca 响应结构非对象", reason_code="provider_error"
                )
            articles = payload.get("news")
            if not isinstance(articles, list):
                articles = []
            for row in articles:
                item = news_item_from_alpaca_article(row, fetched_at_utc=fetched)
                if item is None or item.id in seen_ids:
                    continue
                item = item.model_copy(update={"query_symbols": list(wanted)})
                seen_ids.add(item.id)
                items.append(item)
                if len(items) >= max(1, int(max_items)):
                    items.truncated = True
                    return items
            token = payload.get("next_page_token")
            if not token or not isinstance(token, str):
                break
            params["page_token"] = token
        else:
            items.truncated = True
        return items

    async def fetch_history_page(self, symbols: list[str], *, since: datetime,
                                 until: datetime, cursor: str | None = None):
        """One auditable page for opt-in catch-up; existing live API is unchanged."""
        from app.catchup.models import HistoryPage, utc
        since, until = utc(since), utc(until)
        if not symbols or since >= until:
            raise ValueError("bounded symbols and half-open time window required")
        if not self.configured:
            raise NewsProviderError("Alpaca credentials missing",
                                    reason_code=REASON_CREDENTIALS_MISSING)
        if self._client is None:
            await self.connect()
        params = {"symbols": ",".join(symbols), "start": _iso_z(since),
                  "end": _iso_z(until), "sort": "desc", "limit": self.page_limit,
                  "include_content": "true" if self.include_content else "false",
                  "exclude_contentless": "false"}
        if cursor:
            params["page_token"] = cursor
        if self.limiter is not None:
            await self.limiter.acquire()
        payload = await request_json(
            self._client, "GET", f"{self.base_url}{_NEWS_PATH}", provider=self.name,
            params=params, headers={"APCA-API-KEY-ID": self.api_key_id,
                                    "APCA-API-SECRET-KEY": self.api_secret_key},
            max_bytes=self.response_max_bytes)
        if not isinstance(payload, dict) or not isinstance(payload.get("news"), list):
            raise ProviderError("invalid history page", reason_code="provider_error")
        token = payload.get("next_page_token")
        if token is not None and not isinstance(token, str):
            raise ProviderError("invalid history cursor", reason_code="provider_error")
        fetched, items, rejected = self._now(), [], 0
        for row in payload["news"]:
            item = news_item_from_alpaca_article(row, fetched_at_utc=fetched)
            if item is None:
                rejected += 1
            elif since <= item.published_at_utc < until:
                items.append(item.model_copy(update={"query_symbols": list(symbols)}))
        return HistoryPage(tuple(items), len(payload["news"]), token or None,
                           not bool(token), rejected, True,
                           "invalid_rows" if rejected else "")

    # ---------- 内部 ----------

    def _now(self) -> datetime:
        if self._clock is not None:
            return self._clock()
        return datetime.now(timezone.utc)


def _iso_z(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
