"""FastAPI 应用入口（计划书 §30 main.py）。

本地启动（PowerShell，backend 目录下）:
    .venv\\Scripts\\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000

M1 起 lifespan 初始化 SQLite 并启动 QuotePipeline（默认 mock，完全离线）。
M2 起额外启动 NewsInvestigator（Search News + flash 快讯 → NewsItem → MarketEvent）：
- MoveEvent 持久化后非阻塞投递调查；新闻超时/队列拥堵不影响行情摄取。
- shutdown 后 worker/HTTP client/Moomoo context 全部关闭。
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    catalyst_events,
    editorial,
    health,
    incidents,
    move_events,
    news,
    quotes,
    runtime,
    translate,
    ws,
)
from app.core.config import (
    Settings,
    credentials_present,
    load_detection,
    load_news,
    load_relations,
    load_watchlist,
    provider_names,
    resolve_provider_mode,
)
from app.core.logging import get_logger, setup_logging
from app.db.database import init_db
from app.providers.base import QuoteProvider
from app.providers.factory import build_provider
from app.providers.news_factory import (
    build_flash_provider,
    build_search_provider,
    build_supplement_provider,
)
from app.providers.news_base import SymbolNewsProvider
from app.providers.moomoo_news import MoomooSymbolNewsProvider
from app.providers.sec_edgar import SecEdgarNewsProvider
from app.services.hub import WsHub
from app.services.incident_service import IncidentService
from app.services.news_investigator import InvestigationService
from app.services.news_cursor_store import NewsCursorStore
from app.services.news_limiter import SearchGateway, SlidingWindowRateLimiter
from app.services.pipeline import QuotePipeline
from app.services.provider_status import (
    ROLE_FLASH,
    ROLE_NEWS_PRIMARY,
    ROLE_NEWS_SUPPLEMENT,
    ROLE_NEWS_MOOMOO,
    ROLE_NEWS_SEC,
    ROLE_QUOTE,
    ProviderStatusRegistry,
)
from app.services.runtime_status import RuntimeStatusTracker
from app.services.watchlist_sync import WatchlistNewsSyncService


def create_app(
    settings: Settings | None = None,
    *,
    provider: QuoteProvider | None = None,
    news_search_provider=None,
    news_supplement_provider=None,
    flash_news_provider=None,
    runtime_tracker: RuntimeStatusTracker | None = None,
) -> FastAPI:
    """应用工厂：配置 -> 日志 -> 数据库 -> 行情/新闻管线 -> CORS -> 路由。

    provider / news_*_provider / runtime_tracker 仅测试注入用；生产由对应 build_* 决定。
    """

    cfg = settings or Settings()
    setup_logging(
        cfg.log_dir,
        cfg.log_level,
        max_bytes=cfg.log_max_bytes,
        backup_count=cfg.log_backup_count,
    )
    logger = get_logger("main")
    tracker = runtime_tracker if runtime_tracker is not None else RuntimeStatusTracker()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        tracker.mark_start()
        init_db(cfg.database_path)
        watchlist_cfg = load_watchlist(cfg.config_dir)
        relations_cfg = load_relations(cfg.config_dir)
        detection_cfg = load_detection(cfg.config_dir)
        news_cfg = load_news(cfg.config_dir)

        watchlist_symbols = watchlist_cfg.all_symbols()
        # ---- M8.1：运行模式 / 凭证 / Provider 状态登记（全部由配置显式决定，不探测） ----
        mode = resolve_provider_mode(cfg)
        names = provider_names(cfg)
        credentials = credentials_present(cfg)
        registry = ProviderStatusRegistry()
        multiplier = float(news_cfg.stale_after_multiplier)

        def _limiter(rate: int, window_seconds: float) -> SlidingWindowRateLimiter:
            return SlidingWindowRateLimiter(
                rate=int(rate), window_seconds=float(window_seconds)
            )

        quote_limiter = (
            _limiter(
                news_cfg.finnhub_quote_requests_per_window,
                news_cfg.finnhub_quote_window_seconds,
            )
            if (provider is None and names["quote"] == "finnhub")
            else None
        )
        chosen = provider if provider is not None else build_provider(cfg, news_cfg, quote_limiter)
        hub = WsHub(queue_size=cfg.ws_queue_size, drop_policy=cfg.ws_drop_policy)

        # ---- M2：新闻 provider / 全局限流 / 缓存网关 / InvestigationService ----
        if news_search_provider is not None:
            search_provider = news_search_provider
        else:
            search_limiter = None
            if names["news"] == "alpaca":
                search_limiter = _limiter(
                    news_cfg.alpaca_requests_per_window, news_cfg.alpaca_window_seconds
                )
            elif names["news"] == "finnhub":
                search_limiter = _limiter(
                    news_cfg.finnhub_requests_per_window, news_cfg.finnhub_window_seconds
                )
            search_provider = build_search_provider(cfg, news_cfg, search_limiter)
        if news_supplement_provider is not None:
            supplement_provider = news_supplement_provider
        else:
            supplement_limiter = (
                _limiter(
                    news_cfg.finnhub_requests_per_window, news_cfg.finnhub_window_seconds
                )
                if names["news_supplement"] == "finnhub"
                else None
            )
            supplement_provider = build_supplement_provider(
                cfg, news_cfg, supplement_limiter
            )
        flash_provider = flash_news_provider if flash_news_provider is not None else build_flash_provider(cfg, news_cfg)
        limiter = None
        if search_provider.name == "moomoo":
            limiter = SlidingWindowRateLimiter(
                rate=int(news_cfg.moomoo_requests_per_window),
                window_seconds=float(news_cfg.moomoo_window_seconds),
            )
        gateway = SearchGateway(
            search_fn=search_provider.search,
            limiter=limiter,
            cache_ttl_seconds=float(news_cfg.cache_ttl_seconds),
            clock=time.monotonic,
        )

        # 状态登记：selected/configured 全部来自配置；缺凭证只表达为 credentials_missing。
        # 只登记**由同步服务实际拥有**的 role：其余 role（moomoo/mock 的 search、flash）
        # 由状态视图从既有 provider 状态实时推导，避免出现永远停在 starting 的死条目。
        registry.register(
            ROLE_QUOTE,
            chosen.name,
            selected=True,
            configured=credentials.get(chosen.name, True),
            stale_after_seconds=(
                float(news_cfg.finnhub_quote_poll_seconds) * multiplier
                if chosen.name == "finnhub"
                else 180.0
            ),
        )
        if news_cfg.watchlist_sync_enabled and isinstance(search_provider, SymbolNewsProvider):
            registry.register(
                ROLE_NEWS_PRIMARY,
                search_provider.name,
                selected=True,
                configured=credentials.get(search_provider.name, True),
                stale_after_seconds=(
                    float(news_cfg.alpaca_interval_seconds) * multiplier
                    if search_provider.name == "alpaca"
                    else float(news_cfg.finnhub_news_interval_seconds) * multiplier
                ),
            )
        if (
            news_cfg.watchlist_sync_enabled
            and supplement_provider is not None
            and isinstance(supplement_provider, SymbolNewsProvider)
        ):
            registry.register(
                ROLE_NEWS_SUPPLEMENT,
                supplement_provider.name,
                selected=True,
                configured=credentials.get(supplement_provider.name, True),
                stale_after_seconds=float(news_cfg.finnhub_news_interval_seconds) * multiplier,
            )

        # ---- M8.1：独立于 MoveEvent 的自选股新闻同步 ----
        extras = {}
        active_flash = flash_provider if (flash_provider is not None and flash_provider.name == 'wallstreetcn') else None
        if active_flash is not None and news_cfg.watchlist_sync_enabled:
            registry.register(ROLE_FLASH, active_flash.name, selected=True, configured=True,
                              stale_after_seconds=float(news_cfg.alpaca_interval_seconds) * multiplier)
        if cfg.moomoo_news_enabled and news_cfg.watchlist_sync_enabled:
            moomoo_limiter = limiter or SlidingWindowRateLimiter(
                rate=news_cfg.moomoo_requests_per_window,window_seconds=news_cfg.moomoo_window_seconds)
            extras[ROLE_NEWS_MOOMOO] = MoomooSymbolNewsProvider(
                host=cfg.moomoo_host,port=cfg.moomoo_port,
                companies={symbol:str(detail.get('company') or '') for symbol,detail in watchlist_cfg.symbol_details.items()},
                person_aliases={symbol:detail.get('person_aliases',[]) for symbol,detail in watchlist_cfg.symbol_details.items()},
                limiter=moomoo_limiter)
            registry.register(ROLE_NEWS_MOOMOO,'moomoo',selected=True,configured=True,
                stale_after_seconds=float(news_cfg.alpaca_interval_seconds)*multiplier)
        if cfg.sec_edgar_enabled and news_cfg.watchlist_sync_enabled:
            extras[ROLE_NEWS_SEC] = SecEdgarNewsProvider(
                contact_email=cfg.sec_contact_email,
                cache_path=cfg.database_path.parent / 'sec-company-tickers.json',
                timeout_seconds=news_cfg.provider_timeout_seconds,
                response_max_bytes=news_cfg.response_max_bytes,
            )
            registry.register(ROLE_NEWS_SEC,'sec_edgar',selected=True,
                              configured=extras[ROLE_NEWS_SEC].configured,
                              stale_after_seconds=float(news_cfg.alpaca_interval_seconds)*multiplier)
        sync_service = WatchlistNewsSyncService(
            config=news_cfg,
            mode=mode,
            primary=search_provider,
            supplement=supplement_provider,
            flash=active_flash,
            extra_providers=extras,
            watchlist_symbols=watchlist_symbols,
            db_path=cfg.database_path,
            registry=registry,
            hub=hub,
            session_resolver=None,  # 项目无可靠交易日历 → UNKNOWN → 单一保守周期
            cursor_store=(
                NewsCursorStore(cfg.collector_state_path)
                if cfg.collector_state_path is not None and news_cfg.watchlist_sync_enabled
                else None
            ),
        )

        # ---- M7：Incident / CatalystEvent 聚合（additive；旧表与旧 API 全部保留） ----
        incident_service = IncidentService(
            db_path=cfg.database_path,
            news_config=news_cfg,
            timeout_minutes=float(cfg.incident_timeout_minutes),
        )

        def _on_investigation_result(move_event, market_event, kept_items) -> None:
            incident_service.apply_investigation_result(
                move=move_event, market_event=market_event, news_items=kept_items
            )
            # 只通知“有更新”，前端据此刷新 Incident/CatalystEvent REST；不复制业务数据
            hub.broadcast({"type": "incident_updated", "data": {"symbol": move_event.symbol}})

        news_service = InvestigationService(
            news_config=news_cfg,
            watchlist=watchlist_cfg,
            relations=relations_cfg,
            search_provider=search_provider,
            flash_provider=flash_provider,
            gateway=gateway,
            hub=hub,
            db_path=cfg.database_path,
            on_result=_on_investigation_result,
            priority_refresh=sync_service.refresh_symbols_now,
        )

        pipeline = QuotePipeline(
            settings=cfg,
            provider=chosen,
            hub=hub,
            watchlist_symbols=watchlist_symbols,
            detection=detection_cfg,
            db_path=cfg.database_path,
        )

        def _on_move_event(move_event) -> None:
            """先幂等聚合 Incident，再按原路径入队调查；失败不影响行情/调查。"""
            try:
                incident_service.ingest_move_event(move_event)
            except Exception as exc:  # pragma: no cover - 聚合失败不得影响行情
                logger.warning("incident ingest failed (ignored): %s", exc)
            news_service.enqueue(move_event)

        _app.state.settings = cfg
        _app.state.watchlist_config = watchlist_cfg
        _app.state.hub = hub
        _app.state.pipeline = pipeline
        _app.state.news_service = news_service
        _app.state.incident_service = incident_service
        _app.state.runtime_tracker = tracker
        # M8.1：模式 / 状态登记 / 同步服务（只读 API 与诊断使用）
        _app.state.provider_mode = mode
        _app.state.provider_registry = registry
        _app.state.news_sync_service = sync_service

        await news_service.start()
        await sync_service.start()
        catchup = None
        # Disabled unless an explicit bounded local authorization file is supplied.
        import os
        if os.environ.get("MNR_CATCHUP_ACTIVATION"):
            from pathlib import Path
            from app.catchup.lifecycle import CatchupLifecycle
            try:
                catchup = CatchupLifecycle(sync_service, cfg.config_dir,
                                          Path(os.environ["MNR_CATCHUP_ACTIVATION"]))
                catchup.start()
            except Exception as exc:
                logger.warning("catchup startup isolated: %s", type(exc).__name__)
        pipeline.start()
        pipeline.move_event_sink = _on_move_event
        logger.info(
            "startup: db/quote/news ready (mode=%s quote=%s news=%s supplement=%s flash=%s)",
            mode,
            chosen.name,
            search_provider.name,
            supplement_provider.name if supplement_provider else "disabled",
            flash_provider.name if flash_provider else "disabled",
            extra={"component": "backend"},
        )
        try:
            yield
        finally:
            if catchup is not None:
                try:
                    await catchup.stop()
                except Exception as exc:
                    logger.warning("catchup shutdown isolated: %s", type(exc).__name__)
            pipeline.move_event_sink = None
            await pipeline.stop()
            await sync_service.stop()
            await news_service.stop()
            logger.info("shutdown", extra={"component": "backend"})

    application = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        lifespan=lifespan,
    )
    application.state.settings = cfg
    application.state.runtime_tracker = tracker  # 供只读诊断/测试在 lifespan 之外读取

    # CORS 仅放行显式配置的本地 origin；POST 仅用于 investigate，不允许生产式 *
    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    application.include_router(health.router, prefix=cfg.api_prefix)
    application.include_router(quotes.router, prefix=cfg.api_prefix)
    application.include_router(move_events.router, prefix=cfg.api_prefix)
    application.include_router(news.router, prefix=cfg.api_prefix)
    application.include_router(translate.router, prefix=cfg.api_prefix)
    application.include_router(runtime.router, prefix=cfg.api_prefix)
    # M7 新增只读接口（旧接口保持不变，作为兼容与回滚路径）
    application.include_router(incidents.router, prefix=cfg.api_prefix)
    application.include_router(catalyst_events.router, prefix=cfg.api_prefix)
    application.include_router(ws.router)
    application.include_router(editorial.router)
    return application


app = create_app()
