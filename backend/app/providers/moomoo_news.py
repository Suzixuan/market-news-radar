"""MoomooNewsProvider（Phase 3 可选真实 Search News）。

- 复用独立、生命周期明确的 OpenQuoteContext（绝不借用行情 provider 的 context）。
- 同步 SDK 调用放入线程；connect/search/close 幂等；失败抛 NewsProviderError。
- 行级防御复用 models.news.news_item_from_moomoo_row；坏行丢弃不击穿批次。
- 原始结果非空、但所有行都因发布时间精度不足（只有 M/D，如 `9/10`）被丢弃时，
  抛 NewsProviderDegraded（reason_code=insufficient_publish_time_precision）：
  显式降级，绝不伪装成普通空结果或 connected。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

from app.models.news import (
    NewsItem,
    news_item_from_moomoo_row,
    parse_moomoo_publish_time,
)
from app.providers.news_base import (
    REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION,
    NewsProvider,
    NewsProviderDegraded,
    NewsProviderError,
    SymbolNewsProvider,
)
from app.services.news_limiter import SlidingWindowRateLimiter

logger = logging.getLogger("mnr.providers.moomoo_news")


async def _check_opend_listener(host, port):
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host,port),2)
        writer.close()
        await writer.wait_closed()
    except (OSError, asyncio.TimeoutError) as exc:
        raise NewsProviderError('OpenD unavailable: local listener not ready',reason_code='opend_unavailable') from exc

try:  # 可选依赖
    import moomoo as _moomoo  # type: ignore
    from moomoo import OpenQuoteContext, RET_OK  # type: ignore

    _SDK_IMPORT_ERROR: str | None = None
except Exception as exc:  # pragma: no cover
    _SDK_IMPORT_ERROR = f"moomoo-api 未安装或导入失败: {exc}"
    OpenQuoteContext = None  # type: ignore
    RET_OK = None  # type: ignore


class MoomooNewsProvider(NewsProvider):
    name = "moomoo"

    def __init__(self, host: str = "127.0.0.1", port: int = 11111) -> None:
        self.host = host
        self.port = int(port)
        self._ctx: Any = None
        self._closed = False
        self.last_search_raw_count = 0

    async def connect(self) -> None:
        if _SDK_IMPORT_ERROR:
            raise NewsProviderError(_SDK_IMPORT_ERROR)
        await self.close()
        self._closed = False

        def _open() -> Any:
            return OpenQuoteContext(host=self.host, port=self.port)

        try:
            ctx = await asyncio.to_thread(_open)
        except Exception as exc:
            raise NewsProviderError(f"moomoo news connect 失败: {exc}") from exc
        self._ctx = ctx

    async def search(self, query: str, limit: int = 10) -> list[NewsItem]:
        if self._ctx is None:
            raise NewsProviderError("MoomooNewsProvider 未连接")
        query = str(query or "").strip()
        if not query:
            return []

        def _search() -> tuple[int, Any]:
            return self._ctx.get_search_news(
                keyword=query,
                max_count=max(1, min(int(limit), 100)),
                news_sub_type="ALL",
            )

        try:
            ret, data = await asyncio.to_thread(_search)
        except Exception as exc:
            raise NewsProviderError(f"moomoo search_news 调用失败: {exc}") from exc
        if ret != RET_OK:
            err = data if isinstance(data, str) else str(data)
            raise NewsProviderError(f"moomoo search_news 失败: {err}")

        fetched = datetime.now(timezone.utc)
        rows = _rows(data)
        self.last_search_raw_count = len(rows)
        items: list[NewsItem] = []
        precision_drops = 0
        for row in rows:
            raw_time = row.get("publish_time") if isinstance(row, dict) else None
            if raw_time is not None and str(raw_time).strip():
                if parse_moomoo_publish_time(raw_time) is None:
                    precision_drops += 1
            try:
                item = news_item_from_moomoo_row(row, fetched_at_utc=fetched)
            except Exception:  # 坏行不击穿批次
                logger.warning("moomoo news bad row, drop")
                continue
            if item is not None:
                items.append(item)
        if not items and rows and precision_drops > 0:
            # 原始非空但没有任何一行有可靠发布时间：显式降级，不冒充空结果/connected
            raise NewsProviderDegraded(
                f"{REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION}: "
                f"{precision_drops}/{len(rows)} 行 publish_time 缺少可用完整日期/时间（不猜年份或时刻），"
                "本轮无可用新闻",
                reason_code=REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION,
            )
        return items

    async def close(self) -> None:
        self._closed = True
        ctx, self._ctx = self._ctx, None
        if ctx is not None:
            try:
                await asyncio.to_thread(ctx.close)
            except Exception as exc:
                logger.warning("moomoo news close error: %s", exc)


def _rows(data: Any) -> list[dict]:
    if data is None:
        return []
    if hasattr(data, "to_dict"):
        try:
            return [r for r in data.to_dict(orient="records")]
        except Exception:  # pragma: no cover
            return []
    if isinstance(data, list):
        return [dict(r) for r in data if isinstance(r, dict)]
    return []


class MoomooSymbolNewsProvider(SymbolNewsProvider):
    """Bounded ticker/company search; query context never becomes subject evidence."""

    name = "moomoo"
    configured = True

    def __init__(
        self,
        *,
        host: str,
        port: int,
        companies: dict[str, str],
        limiter: SlidingWindowRateLimiter,
        person_aliases: dict[str, list[str]] | None = None,
    ) -> None:
        self.search_provider = MoomooNewsProvider(host=host, port=port)
        self.companies = {key.upper(): value.strip() for key, value in companies.items() if value.strip()}
        self.limiter = limiter
        self.person_aliases = person_aliases or {}

    async def connect(self) -> None:
        await _check_opend_listener(self.search_provider.host,self.search_provider.port)
        await self.search_provider.connect()

    async def close(self) -> None:
        await self.search_provider.close()

    async def fetch_symbols(
        self, symbols: list[str], *, since: datetime, until: datetime, max_items: int
    ) -> list[NewsItem]:
        if self.search_provider._ctx is None:
            await self.connect()
        found: dict[str, NewsItem] = {}
        for symbol in symbols:
            queries = [symbol]
            company = self.companies.get(symbol.upper())
            if company and company.casefold() != symbol.casefold():
                queries.append(company)
            people=self.person_aliases.get(symbol.upper(), [])
            if people:
                queries.extend([str(people[0]).strip(), f'{company} CEO'] if company else [str(people[0]).strip()])
            queries=list(dict.fromkeys(q for q in queries if q))
            for query in queries:
                await self.limiter.acquire()
                limit = min(100, max(1, int(max_items)))
                try:
                    rows = await self.search_provider.search(query, limit=limit)
                except NewsProviderDegraded:
                    raise
                except NewsProviderError:
                    await self.search_provider.close()
                    raise
                truncated = self.search_provider.last_search_raw_count >= limit
                for item in rows:
                    if item.provider_metadata.get("published_time_precision") == "date":
                        # Conservative day overlap while the source timezone is unknown.
                        from datetime import timedelta
                        if not since.date()-timedelta(days=1) <= item.published_at_utc.date() <= until.date()+timedelta(days=1):
                            continue
                    elif not since <= item.published_at_utc <= until:
                        continue
                    prior = found.get(item.id)
                    context = list(prior.query_symbols if prior else [])
                    if symbol.upper() not in context:
                        context.append(symbol.upper())
                    metadata = dict(item.provider_metadata)
                    metadata["search_truncated"] = truncated
                    found[item.id] = item.model_copy(update={
                        "query_symbols": context,
                        "provider_metadata": metadata,
                    })
        return list(found.values())
