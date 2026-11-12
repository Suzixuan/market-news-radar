"""Build the existing news synchronizer without FastAPI, frontend, quotes or OpenD."""

from __future__ import annotations

from datetime import datetime

from app.core.config import (
    Settings,
    credentials_present,
    load_news,
    load_watchlist,
    provider_names,
    resolve_provider_mode,
)
from app.models.news import NewsItem, merge_news_relations
from app.providers.news_base import NewsProvider, SymbolNewsProvider
from app.providers.news_factory import build_search_provider, build_supplement_provider
from app.providers.moomoo_news import MoomooSymbolNewsProvider
from app.providers.sec_edgar import SecEdgarNewsProvider
from app.services.news_limiter import SlidingWindowRateLimiter
from app.services.news_cursor_store import NewsCursorStore
from app.services.provider_status import (
    ROLE_NEWS_PRIMARY,
    ROLE_NEWS_SUPPLEMENT,
    ROLE_NEWS_MOOMOO,
    ROLE_NEWS_SEC,
    ProviderStatusRegistry,
)
from app.services.watchlist_sync import WatchlistNewsSyncService


class SearchAsSymbolProvider(SymbolNewsProvider):
    """Offline/mock bridge only; query context is never added as a subject relation."""

    def __init__(self, provider: NewsProvider) -> None:
        self.provider = provider
        self.name = provider.name
        self.configured = True

    async def connect(self) -> None:
        await self.provider.connect()

    async def close(self) -> None:
        await self.provider.close()

    async def fetch_symbols(
        self,
        symbols: list[str],
        *,
        since: datetime,
        until: datetime,
        max_items: int,
    ) -> list[NewsItem]:
        merged: dict[str, NewsItem] = {}
        per_symbol = max(1, max_items // max(1, len(symbols)))
        for symbol in symbols:
            for item in await self.provider.search(symbol, limit=per_symbol):
                if not since <= item.published_at_utc <= until:
                    continue
                existing = merged.get(item.id)
                merged[item.id] = (
                    merge_news_relations(existing, item) if existing is not None else item
                )
        return list(merged.values())[:max_items]


def build_headless_sync(settings: Settings) -> tuple[WatchlistNewsSyncService, ProviderStatusRegistry]:
    news_cfg = load_news(settings.config_dir)
    watchlist = load_watchlist(settings.config_dir)
    names = provider_names(settings)
    mode = resolve_provider_mode(settings)
    credentials = credentials_present(settings)

    def limiter(rate: int, seconds: float) -> SlidingWindowRateLimiter:
        return SlidingWindowRateLimiter(rate=int(rate), window_seconds=float(seconds))

    primary_limiter = None
    if names["news"] == "alpaca":
        primary_limiter = limiter(
            news_cfg.alpaca_requests_per_window, news_cfg.alpaca_window_seconds
        )
    elif names["news"] == "finnhub":
        primary_limiter = limiter(
            news_cfg.finnhub_requests_per_window, news_cfg.finnhub_window_seconds
        )
    primary_raw = build_search_provider(settings, news_cfg, primary_limiter)
    if isinstance(primary_raw, SymbolNewsProvider):
        primary = primary_raw
    elif names["news"] == "mock":
        primary = SearchAsSymbolProvider(primary_raw)
    else:
        primary = None

    supplement_limiter = (
        limiter(news_cfg.finnhub_requests_per_window, news_cfg.finnhub_window_seconds)
        if names["news_supplement"] == "finnhub"
        else None
    )
    supplement = build_supplement_provider(settings, news_cfg, supplement_limiter)
    extras: dict[str, SymbolNewsProvider] = {}
    if settings.moomoo_news_enabled:
        companies = {
            symbol: str(details.get("company") or "")
            for symbol, details in watchlist.symbol_details.items()
            if isinstance(details, dict)
        }
        extras[ROLE_NEWS_MOOMOO] = MoomooSymbolNewsProvider(
            host=settings.moomoo_host,
            port=settings.moomoo_port,
            companies=companies,
            person_aliases={symbol:details.get('person_aliases',[]) for symbol,details in watchlist.symbol_details.items()},
            limiter=limiter(news_cfg.moomoo_requests_per_window, news_cfg.moomoo_window_seconds),
        )
    if settings.sec_edgar_enabled:
        extras[ROLE_NEWS_SEC] = SecEdgarNewsProvider(
            contact_email=settings.sec_contact_email,
            cache_path=settings.database_path.parent / "sec-company-tickers.json",
            timeout_seconds=news_cfg.provider_timeout_seconds,
            response_max_bytes=news_cfg.response_max_bytes,
        )
    registry = ProviderStatusRegistry()
    multiplier = float(news_cfg.stale_after_multiplier)
    if primary is not None:
        registry.register(
            ROLE_NEWS_PRIMARY,
            primary.name,
            selected=True,
            configured=credentials.get(primary.name, True),
            stale_after_seconds=float(news_cfg.alpaca_interval_seconds) * multiplier,
        )
    if supplement is not None:
        registry.register(
            ROLE_NEWS_SUPPLEMENT,
            supplement.name,
            selected=True,
            configured=credentials.get(supplement.name, True),
            stale_after_seconds=float(news_cfg.finnhub_news_interval_seconds) * multiplier,
        )
    for role, provider in extras.items():
        registry.register(
            role, provider.name, selected=True,
            configured=getattr(provider, "configured", True),
            stale_after_seconds=float(news_cfg.alpaca_interval_seconds) * multiplier,
        )
    if ROLE_NEWS_MOOMOO not in extras:
        registry.register(
            ROLE_NEWS_MOOMOO, "moomoo", selected=False, configured=True,
            stale_after_seconds=float(news_cfg.alpaca_interval_seconds) * multiplier,
        )
    if ROLE_NEWS_SEC not in extras:
        registry.register(
            ROLE_NEWS_SEC, "sec_edgar", selected=False,
            configured=bool(settings.sec_contact_email),
            stale_after_seconds=float(news_cfg.alpaca_interval_seconds) * multiplier,
        )
    service = WatchlistNewsSyncService(
        config=news_cfg,
        mode=mode,
        primary=primary,
        supplement=supplement,
        extra_providers=extras,
        watchlist_symbols=watchlist.all_symbols(),
        db_path=settings.database_path,
        registry=registry,
        hub=None,
        session_resolver=None,
        cursor_store=(NewsCursorStore(settings.collector_state_path)
                      if settings.collector_state_path is not None and news_cfg.watchlist_sync_enabled else None),
    )
    return service, registry
