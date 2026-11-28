"""新闻 provider 工厂（Phase 3–5，M8.1 additive：alpaca / finnhub）。"""

from __future__ import annotations

from app.core.config import NewsConfig, Settings
from app.providers.alpaca_news import DEFAULT_BASE_URL as ALPACA_DEFAULT_BASE_URL
from app.providers.alpaca_news import AlpacaNewsProvider
from app.providers.finnhub_news import DEFAULT_BASE_URL as FINNHUB_DEFAULT_BASE_URL
from app.providers.finnhub_news import FinnhubNewsProvider
from app.providers.mock_news import MockFlashNewsProvider, MockNewsProvider
from app.providers.moomoo_news import MoomooNewsProvider
from app.providers.news_base import FlashNewsProvider, NewsProvider
from app.providers.sina_finance import SinaFinanceProvider
from app.providers.wallstreetcn import WallstreetCNProvider


def build_search_provider(
    settings: Settings, news_config: NewsConfig | None = None, limiter=None
) -> NewsProvider:
    """主新闻源：`mock` | `moomoo`（需 OpenD）| `alpaca`（M8.1 主源）| `finnhub`。"""
    choice = (settings.news_provider or "mock").lower()
    if choice == "mock":
        return MockNewsProvider(
            scenario=settings.mock_news_scenario,
        )
    if choice == "moomoo":
        return MoomooNewsProvider(host=settings.moomoo_host, port=settings.moomoo_port)
    if choice == "alpaca":
        return AlpacaNewsProvider(
            api_key_id=settings.alpaca_api_key_id,
            api_secret_key=settings.alpaca_api_secret_key,
            base_url=settings.alpaca_base_url or ALPACA_DEFAULT_BASE_URL,
            timeout_seconds=_timeout(news_config),
            response_max_bytes=_max_bytes(news_config),
            page_limit=int(getattr(news_config, "alpaca_page_limit", 50) or 50),
            max_pages=int(getattr(news_config, "alpaca_max_pages", 2) or 2),
            limiter=limiter,
        )
    if choice == "finnhub":
        return FinnhubNewsProvider(
            api_key=settings.finnhub_api_key,
            base_url=settings.finnhub_base_url or FINNHUB_DEFAULT_BASE_URL,
            timeout_seconds=_timeout(news_config),
            response_max_bytes=_max_bytes(news_config),
            limiter=limiter,
        )
    raise ValueError(
        f"未知 news_provider: {settings.news_provider}"
        "（可选 mock|moomoo|alpaca|finnhub）"
    )


def build_supplement_provider(
    settings: Settings, news_config: NewsConfig | None = None, limiter=None
) -> NewsProvider | None:
    """新闻补充源（M8.1）：`disabled` → None；`finnhub` → FinnhubNewsProvider。"""
    choice = (settings.news_supplement_provider or "disabled").lower()
    if choice in ("disabled", "", "none"):
        return None
    if choice == "finnhub":
        return FinnhubNewsProvider(
            api_key=settings.finnhub_api_key,
            base_url=settings.finnhub_base_url or FINNHUB_DEFAULT_BASE_URL,
            timeout_seconds=_timeout(news_config),
            response_max_bytes=_max_bytes(news_config),
            limiter=limiter,
        )
    raise ValueError(
        f"未知 news_supplement_provider: {settings.news_supplement_provider}"
        "（可选 disabled|finnhub）"
    )


def build_flash_provider(
    settings: Settings, news_config: NewsConfig
) -> FlashNewsProvider | None:
    choice = (settings.flash_news_provider or "disabled").lower()
    if choice == "disabled":
        return None
    if choice == "mock":
        return MockFlashNewsProvider(scenario=settings.mock_news_scenario)
    if choice == "wallstreetcn":
        return WallstreetCNProvider(
            public_url=news_config.wallstreetcn_public_url,
            timeout_seconds=news_config.provider_timeout_seconds,
            response_max_bytes=news_config.response_max_bytes,
            cache_ttl_seconds=news_config.alpaca_interval_seconds,
        )
    if choice == "sina_finance":
        # Chinese flash feed that actually carries article bodies; moomoo only has
        # headlines, which is why its pending rows never gained evidence.
        return SinaFinanceProvider(
            timeout=news_config.provider_timeout_seconds,
            fetch_bodies=True,
            max_items=int(getattr(news_config, 'sina_max_items', 40) or 40),
        )
    raise ValueError(
        f"未知 flash_news_provider: {settings.flash_news_provider}"
        "（可选 mock|wallstreetcn|sina_finance|disabled）"
    )


def _timeout(news_config: NewsConfig | None) -> float:
    return float(getattr(news_config, "provider_timeout_seconds", 8.0) or 8.0)


def _max_bytes(news_config: NewsConfig | None) -> int:
    return int(getattr(news_config, "response_max_bytes", 2_000_000) or 2_000_000)
