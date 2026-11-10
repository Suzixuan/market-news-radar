"""按 Settings 构建 QuoteProvider（mock | moomoo | finnhub）。"""

from __future__ import annotations

from app.core.config import Settings
from app.providers.base import QuoteProvider
from app.providers.finnhub_quote import DEFAULT_POLL_SECONDS, FinnhubQuoteProvider
from app.providers.mock import MockQuoteProvider
from app.providers.moomoo import MoomooQuoteProvider


def build_provider(settings: Settings, news_config=None, limiter=None) -> QuoteProvider:
    """构建行情 provider。

    - `mock`：完全离线；
    - `moomoo`：显式选择才连接本机 OpenD；
    - `finnhub`：无需 OpenD 的 REST 轮询（M8.1，cloud 模式）。
    """
    choice = (settings.quote_provider or "mock").lower()
    if choice == "mock":
        return MockQuoteProvider(
            scenario=settings.mock_scenario,
            step_seconds=settings.mock_step_seconds,
        )
    if choice == "moomoo":
        return MoomooQuoteProvider(host=settings.moomoo_host, port=settings.moomoo_port)
    if choice == "finnhub":
        return FinnhubQuoteProvider(
            api_key=settings.finnhub_api_key,
            base_url=settings.finnhub_base_url,
            timeout_seconds=float(
                getattr(news_config, "provider_timeout_seconds", 8.0) or 8.0
            ),
            poll_seconds=float(
                getattr(news_config, "finnhub_quote_poll_seconds", DEFAULT_POLL_SECONDS)
                or DEFAULT_POLL_SECONDS
            ),
            response_max_bytes=int(
                getattr(news_config, "response_max_bytes", 250_000) or 250_000
            ),
            limiter=limiter,
        )
    raise ValueError(
        f"未知 quote_provider: {settings.quote_provider}（可选 mock|moomoo|finnhub）"
    )
