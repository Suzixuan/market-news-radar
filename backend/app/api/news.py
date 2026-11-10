"""Phase 3–5 REST API：调查触发、新闻与 MarketEvent 查询（M8.1 additive）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from app.core.config import Settings, load_news, load_relations, load_watchlist, provider_names
from app.core.time import utc_now
from app.db.database import (
    get_market_event_by_id,
    get_move_event_by_id,
    latest_move_event_for_symbol,
    list_market_events,
    list_news_items,
    list_news_items_for_symbol_window,
    news_coverage_by_symbols,
)
from app.services.provider_status import build_provider_status_view, quote_status_view
from app.services.ticker_news_relevance import TickerNewsRelevanceService

router = APIRouter()

#: 允许作为 `provider=` 过滤的 provider 名称
_KNOWN_NEWS_PROVIDERS = frozenset(
    {"alpaca", "finnhub", "moomoo", "mock", "wallstreetcn"}
)


def _parse_since(value: str | None) -> datetime | None:
    """RFC3339/ISO-8601 → UTC datetime；非法值抛 400（不静默忽略）。"""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="since 必须是 RFC3339/ISO-8601 时间（例如 2026-09-11T00:00:00Z）",
        )
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _watchlist_symbols(settings: Settings) -> list[str]:
    try:
        return load_watchlist(settings.config_dir).all_symbols()
    except Exception:
        return []


def _quote_stale_seconds(settings: Settings) -> float:
    names = provider_names(settings)
    return 90.0 if names["quote"] == "finnhub" else 180.0


def _provider_status_payload(request: Request) -> dict:
    """additive 状态视图：旧 `provider_statuses` 键与语义保持不变。"""
    service = request.app.state.news_service
    settings: Settings = request.app.state.settings
    pipeline = request.app.state.pipeline
    registry = getattr(request.app.state, "provider_registry", None)
    mode = getattr(request.app.state, "provider_mode", None)
    statuses = service.base_provider_statuses()
    if registry is None:
        return {"provider_statuses": statuses, "mode": mode, "providers": []}
    quote_override = quote_status_view(
        provider=pipeline.status.provider,
        state=pipeline.status.state,
        reason_code=getattr(pipeline.status, "reason_code", None),
        last_error=pipeline.status.last_error,
        updated_at=pipeline.status.updated_at_utc,
        last_received_at=pipeline.last_received_at_utc,
        stale_after_seconds=_quote_stale_seconds(settings),
    )
    providers = build_provider_status_view(
        registry=registry,
        mode=mode,
        quote=quote_override,
        search_status=statuses.get("search"),
        flash_status=statuses.get("flash"),
    )
    return {"provider_statuses": statuses, "mode": mode, "providers": providers}


@router.post("/symbols/{symbol}/investigate")
async def investigate(request: Request, symbol: str) -> dict:
    """对该 symbol 最近一次 MoveEvent 执行/复用调查。没有 MoveEvent 则 404。"""
    db_path = request.app.state.settings.database_path
    move_event = latest_move_event_for_symbol(db_path, symbol)
    if move_event is None:
        raise HTTPException(status_code=404, detail="该 symbol 没有最近的 MoveEvent")

    service = request.app.state.news_service
    result = await service.ensure_for_move(move_event, broadcast=True)
    news_items = list_news_items(db_path, symbol=move_event.symbol, limit=50)
    if not result["provider_statuses"]:
        # 复用既有 MarketEvent 时提供 provider 基线状态
        result["provider_statuses"] = service.base_provider_statuses()
    return {
        "move_event": result["move_event"],
        "news_items": [item.as_json() for item in news_items],
        "market_event": result["market_event"],
        "provider_statuses": result["provider_statuses"],
    }


@router.get("/news")
def news(
    request: Request,
    symbol: str | None = Query(default=None, max_length=32),
    symbols: str | None = Query(default=None, max_length=512),
    provider: str | None = Query(default=None, max_length=32),
    source: str | None = Query(default=None, max_length=200),
    since: str | None = Query(default=None, max_length=64),
    watchlist: bool | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=200),
) -> dict:
    """NewsItem 查询。

    旧参数 `symbol` / `limit` 语义完全不变；M8.1 additive：
    `symbols=NVDA,LITE`（与 `symbol` 取并集）、`provider=`、`source=`、
    `since=`（RFC3339，非法 400）、`watchlist=true`（限制为当前自选股）。
    """
    settings: Settings = request.app.state.settings
    symbol_list: list[str] = []
    if symbols:
        parts = [part.strip() for part in symbols.split(",") if part.strip()]
        if len(parts) > 32:
            raise HTTPException(status_code=400, detail="symbols 最多 32 个")
        symbol_list = parts
    if watchlist:
        watchlist_symbols = _watchlist_symbols(settings)
        symbol_list = (
            [s for s in symbol_list if s.upper() in watchlist_symbols]
            if symbol_list
            else watchlist_symbols
        )
        if not symbol_list:
            return {"count": 0, "limit": int(limit), "news": []}
    if provider and provider.strip().lower() not in _KNOWN_NEWS_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail="provider 只支持 alpaca|finnhub|moomoo|mock|wallstreetcn",
        )
    since_dt = _parse_since(since)
    items = list_news_items(
        settings.database_path,
        symbol=symbol.upper() if symbol else None,
        symbols=symbol_list or None,
        provider=provider.strip().lower() if provider else None,
        source=source,
        since=since_dt,
        limit=limit,
    )
    return {
        "count": len(items),
        "limit": int(limit),
        "news": [item.as_json() for item in items],
    }


@router.get("/news/ticker/{symbol}")
def ticker_news(
    request: Request,
    symbol: str,
    view: Literal["focus", "related", "all"] = Query(default="focus"),
    limit: int = Query(default=200, ge=1, le=200),
) -> dict:
    """Ticker presentation feed; raw NewsItem storage remains unchanged."""
    settings: Settings = request.app.state.settings
    target = symbol.strip().upper()
    watchlist = load_watchlist(settings.config_dir)
    if target not in watchlist.all_symbols():
        raise HTTPException(status_code=404, detail="symbol 不在当前自选股")
    config = load_news(settings.config_dir)
    as_of = utc_now()
    window_start = as_of - timedelta(hours=int(config.news_coverage_window_hours))
    raw_items = list_news_items_for_symbol_window(
        settings.database_path, symbol=target, since=window_start, until=as_of
    )
    classifier = TickerNewsRelevanceService(
        watchlist, load_relations(settings.config_dir)
    )
    classified = [(item, classifier.classify(item, target)) for item in raw_items]
    counts = {key: 0 for key in ("DIRECT", "RELATED", "BROAD", "IRRELEVANT")}
    for _, result in classified:
        counts[result.classification] += 1
    allowed = {
        "focus": {"DIRECT"},
        "related": {"RELATED", "BROAD"},
        "all": {"DIRECT", "RELATED", "BROAD", "IRRELEVANT"},
    }[view]
    visible = [pair for pair in classified if pair[1].classification in allowed][:limit]
    news_payload: list[dict] = []
    for item, result in visible:
        payload = item.as_json()
        payload["ticker_relevance"] = result.classification
        payload["relevance_reason"] = result.reason
        news_payload.append(payload)
    return {
        "symbol": target,
        "view": view,
        "window_hours": int(config.news_coverage_window_hours),
        "as_of_utc": as_of.isoformat(timespec="seconds"),
        "raw_count": len(raw_items),
        "direct_count": counts["DIRECT"],
        "related_count": counts["RELATED"],
        "broad_count": counts["BROAD"],
        "irrelevant_count": counts["IRRELEVANT"],
        "count": len(news_payload),
        "limit": int(limit),
        "news": news_payload,
    }


@router.get("/news/coverage")
def news_coverage(request: Request) -> dict:
    """当前自选股统一 coverage window 的只读计数与查询状态。"""
    settings: Settings = request.app.state.settings
    symbols = _watchlist_symbols(settings)
    config = load_news(settings.config_dir)
    as_of = utc_now()
    window_hours = int(config.news_coverage_window_hours)
    window_start = as_of - timedelta(hours=window_hours)
    counts = news_coverage_by_symbols(
        settings.database_path,
        symbols=symbols,
        since=window_start,
        until=as_of,
    )
    service = getattr(request.app.state, "news_sync_service", None)
    checked = service.coverage_last_checked() if service is not None else {}
    payload: dict[str, dict] = {}
    for symbol in symbols:
        row = counts.get(symbol, {"count": 0, "latest_news_at_utc": None})
        count = int(row["count"])
        last_checked = checked.get(symbol)
        status = "HAS_NEWS" if count > 0 else ("CHECKED_ZERO" if last_checked else "UNQUERIED")
        payload[symbol] = {
            "count": count,
            "latest_news_at_utc": row["latest_news_at_utc"],
            "last_checked_at_utc": (
                last_checked.astimezone(timezone.utc).isoformat(timespec="seconds")
                if last_checked is not None
                else None
            ),
            "status": status,
        }
    return {
        "window_hours": window_hours,
        "as_of_utc": as_of.isoformat(timespec="seconds"),
        "window_start_utc": window_start.isoformat(timespec="seconds"),
        "symbols": payload,
    }


@router.get("/news/relevance-coverage")
def news_relevance_coverage(request: Request) -> dict:
    """Additive 24h presentation counts; the frozen raw coverage API is unchanged."""
    settings: Settings = request.app.state.settings
    watchlist = load_watchlist(settings.config_dir)
    symbols = watchlist.all_symbols()
    config = load_news(settings.config_dir)
    as_of = utc_now()
    window_hours = int(config.news_coverage_window_hours)
    window_start = as_of - timedelta(hours=window_hours)
    classifier = TickerNewsRelevanceService(
        watchlist, load_relations(settings.config_dir)
    )
    payload: dict[str, dict] = {}
    for symbol in symbols:
        raw_items = list_news_items_for_symbol_window(
            settings.database_path, symbol=symbol, since=window_start, until=as_of
        )
        counts = {key: 0 for key in ("DIRECT", "RELATED", "BROAD", "IRRELEVANT")}
        for item in raw_items:
            counts[classifier.classify(item, symbol).classification] += 1
        payload[symbol] = {
            "count": counts["DIRECT"],
            "direct_count": counts["DIRECT"],
            "related_count": counts["RELATED"],
            "broad_count": counts["BROAD"],
            "irrelevant_count": counts["IRRELEVANT"],
            "raw_count": len(raw_items),
        }
    return {
        "window_hours": window_hours,
        "as_of_utc": as_of.isoformat(timespec="seconds"),
        "window_start_utc": window_start.isoformat(timespec="seconds"),
        "symbols": payload,
    }


@router.get("/market-events")
def market_events(
    request: Request,
    limit: int = Query(default=30, ge=1, le=200),
) -> dict:
    events = list_market_events(request.app.state.settings.database_path, limit=limit)
    return {
        "count": len(events),
        "limit": int(limit),
        "events": [event.as_json() for event in events],
    }


@router.get("/market-events/{event_id}")
def market_event_detail(request: Request, event_id: str) -> dict:
    """M3 详情页只读：MarketEvent + 关联 MoveEvent（缺任一即 404，不编造）。"""
    db_path = request.app.state.settings.database_path
    market = get_market_event_by_id(db_path, event_id)
    if market is None:
        raise HTTPException(status_code=404, detail="MarketEvent 不存在")
    move = get_move_event_by_id(db_path, market.move_event_id)
    if move is None:
        # 关联 MoveEvent 缺失：不编造价格/幅度，按冻结口径 404
        raise HTTPException(status_code=404, detail="关联 MoveEvent 缺失")
    return {
        "market_event": market.as_json(),
        "move_event": move.as_json(),
    }


@router.get("/news-provider-status")
def news_provider_status(request: Request) -> dict:
    """只读：news provider 真实状态；M8.1 additive 增加 `mode` 与 `providers[]`。

    旧键 `provider_statuses.{search,flash}` 的名称与语义保持不变。
    """
    return _provider_status_payload(request)
