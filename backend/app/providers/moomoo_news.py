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
)

logger = logging.getLogger("mnr.providers.moomoo_news")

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
                max_count=max(1, min(int(limit), 200)),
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
                f"{precision_drops}/{len(rows)} 行 publish_time 精度不足（仅月/日，不猜年份或时刻），"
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
