"""新闻采集 provider 协议（Phase 3–5）。

NewsProvider：关键词搜索（Moomoo Search News / mock）。
FlashNewsProvider：近期快讯流（华尔街见闻 / mock / disabled）。

失败以 NewsProviderError 显式上报，由编排层转 provider unavailable；
不得静默吞掉、不得冒充真实结果。核心服务不直接出现 Moomoo/网页字段名。
"""

from __future__ import annotations

import abc
from collections.abc import Callable
from datetime import datetime

from app.models.news import NewsItem
from app.providers.errors import (  # noqa: F401  # 供既有调用方继续导入
    REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION,
    ProviderError,
)


class NewsProviderError(ProviderError):
    """provider 不可用/失败。message 用于 provider_statuses 展示（不含敏感信息）。

    reason_code：可选的稳定机器可读原因；供编排层区分“真实故障”与
    “provider 可用但本轮输出不可用”。
    """

    def __init__(
        self,
        message: str,
        *,
        reason_code: str | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(
            message,
            reason_code=reason_code,
            retry_after_seconds=retry_after_seconds,
        )


class NewsProviderDegraded(NewsProviderError):
    """provider 可用、调用成功，但本轮结果全部不可用（必须显式降级）。

    不得当作普通空结果，也不得显示为 connected；调用方应把状态标为 degraded
    并保留稳定原因码，页面/API 如实展示。
    """

    def __init__(self, message: str, *, reason_code: str | None = None) -> None:
        super().__init__(
            message,
            reason_code=reason_code or REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION,
        )


class NewsProvider(abc.ABC):
    name: str = "news"

    @abc.abstractmethod
    async def search(self, query: str, limit: int = 10) -> list[NewsItem]:
        """关键词搜索；失败抛 NewsProviderError。"""

    @abc.abstractmethod
    async def connect(self) -> None:
        """建立连接/资源（幂等）。"""

    @abc.abstractmethod
    async def close(self) -> None:
        """释放资源（幂等，重复调用安全）。"""


class SymbolNewsProvider(abc.ABC):
    """按 symbol 列表按时间窗拉取新闻（M8.1：Alpaca 主源 / Finnhub 补充源）。

    与 `NewsProvider.search` 的区别：这里是**显式 symbol 语义 + 有界时间窗**，
    供 `WatchlistNewsSyncService` 周期同步使用；失败语义与 NewsProvider 一致
    （抛 `NewsProviderError`，带稳定 reason_code）。
    """

    name: str = "symbol-news"

    @abc.abstractmethod
    async def fetch_symbols(
        self,
        symbols: list[str],
        *,
        since: datetime,
        until: datetime,
        max_items: int,
    ) -> list[NewsItem]:
        """拉取 `since..until` 内与 symbols 相关的新闻；无结果返回空列表。"""

    @abc.abstractmethod
    async def connect(self) -> None:
        """建立连接/资源（幂等）。"""

    @abc.abstractmethod
    async def close(self) -> None:
        """释放资源（幂等，重复调用安全）。"""


class FlashNewsProvider(abc.ABC):
    name: str = "flash"

    @abc.abstractmethod
    async def latest(
        self,
        *,
        since_minutes: int = 120,
        now: Callable[[], datetime] | None = None,
    ) -> list[NewsItem]:
        """最近窗口内快讯；失败抛 NewsProviderError。"""

    @abc.abstractmethod
    async def connect(self) -> None:
        """建立连接/资源（幂等）。"""

    @abc.abstractmethod
    async def close(self) -> None:
        """释放资源（幂等）。"""
