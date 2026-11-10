"""QuoteProvider 协议（计划书 §6）。

实现必须可替换：核心业务只消费 NormalizedQuote，不直接读取
Moomoo DataFrame 字段。connect/subscribe 失败由上层转为
unavailable/reconnecting 状态，不向上抛导致进程崩溃。
"""

from __future__ import annotations

import abc
from collections.abc import AsyncIterator

from app.models.quote import NormalizedQuote
from app.providers.errors import ProviderError


class QuoteProviderError(ProviderError):
    """行情 provider 失败（M8.1）：带稳定 reason_code，供状态 API/UI 如实展示。

    消息中**不得**包含密钥、Authorization 头或带 token 的 URL query。
    """


class QuoteProvider(abc.ABC):
    """异步行情 provider 接口。"""

    name: str = "base"

    @abc.abstractmethod
    async def connect(self) -> None:
        """建立连接；失败抛异常交由上层转 unavailable。"""

    @abc.abstractmethod
    async def subscribe(self, symbols: list[str]) -> None:
        """订阅行情。"""

    @abc.abstractmethod
    def stream_quotes(self) -> AsyncIterator[NormalizedQuote]:
        """消费规范化行情；停止时抛 StopAsyncIteration/正常结束。"""

    @abc.abstractmethod
    async def close(self) -> None:
        """释放所有资源；必须可重复调用。"""
