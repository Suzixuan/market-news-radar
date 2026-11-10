"""MockNewsProvider / MockFlashNewsProvider（Phase 3–5 默认离线实现）。

基于最小合成 fixtures，确定性、可重复，不依赖 OpenD/网络/权限。
时钟可注入（测试把 fixture 锚到参考时间，保证落在 lookback 窗口内）。
"""

from __future__ import annotations

from collections.abc import Callable  # noqa: F401
from datetime import datetime

from app.models.news import NewsItem
from app.providers.news_base import FlashNewsProvider, NewsProvider
from app.providers.news_fixtures import build_flash_items, build_search_items


class MockNewsProvider(NewsProvider):
    name = "mock"

    def __init__(
        self,
        scenario: str = "direct",
        symbol: str = "LITE",
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.scenario = scenario
        self.symbol = symbol
        self._now = now or (lambda: datetime.now().astimezone())

    async def connect(self) -> None:
        return

    async def close(self) -> None:
        return

    async def search(self, query: str, limit: int = 10) -> list[NewsItem]:
        items = build_search_items(
            self.scenario,
            query=query,
            fetched_at_utc=self._now(),
            symbol=self.symbol,
        )
        return items[: max(1, min(limit, 200))]


class MockFlashNewsProvider(FlashNewsProvider):
    name = "mock_flash"

    def __init__(
        self,
        scenario: str = "direct",
        *,
        now_override: datetime | None = None,
        now: Callable[[], datetime] | None = None,
        macro_offset_minutes: int = 2,
    ) -> None:
        self.scenario = scenario
        self.now_override = now_override
        self._now = now or (lambda: datetime.now().astimezone())
        self.macro_offset_minutes = macro_offset_minutes

    async def connect(self) -> None:
        return

    async def close(self) -> None:
        return

    async def latest(
        self,
        *,
        since_minutes: int = 120,
        now: Callable[[], datetime] | None = None,
    ) -> list[NewsItem]:
        base = self._now()
        return build_flash_items(
            self.scenario,
            fetched_at_utc=base,
            now_override=now,
            macro_offset_minutes=self.macro_offset_minutes,
        )
