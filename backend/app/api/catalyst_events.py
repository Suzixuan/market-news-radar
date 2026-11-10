"""M7 CatalystEvent API（新增，不改动既有接口）。

- `GET /api/catalyst-events?limit=`：只返回有可靠 evidence 关系的 CatalystEvent，
  按 published_at_utc DESC；汇总计数统计 CatalystEvent（不是 raw MoveEvent）。
- `GET /api/catalyst-events/{id}`：事件 + 全部关联 NewsItem + affected symbols + 关联 Incidents。
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request

from app.core.config import load_relations, load_watchlist
from app.core.time import utc_now_iso
from app.db.database import (
    count_catalyst_events,
    get_catalyst_event_by_id,
    incidents_for_catalyst_event,
    list_catalyst_event_news_ids,
    list_catalyst_event_symbol_impacts,
    list_catalyst_event_symbols,
    list_catalyst_events,
    list_news_items_by_ids,
)
from app.services.catalyst_quality import CatalystQualityService
from app.services.ticker_news_relevance import TickerNewsRelevanceService

router = APIRouter()


@router.get("/catalyst-events")
def catalyst_events(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    view: Literal["core", "all"] = Query(default="core"),
) -> dict:
    db_path = request.app.state.settings.database_path
    settings = request.app.state.settings
    quality_service = CatalystQualityService(
        TickerNewsRelevanceService(
            load_watchlist(settings.config_dir), load_relations(settings.config_dir)
        )
    )
    events = list_catalyst_events(db_path, limit=500)
    payload: list[dict] = []
    for event in events:
        symbols = list_catalyst_event_symbols(db_path, event.id)
        news_ids = list_catalyst_event_news_ids(db_path, event.id)
        news_items = list_news_items_by_ids(db_path, news_ids)
        incidents = incidents_for_catalyst_event(db_path, event.id)
        quality = quality_service.assess(event, news_items, symbols, incidents)
        if view == "core" and not quality.include_in_default:
            continue
        incident_ids = [i.id for i in incidents]
        item = event.as_json()
        item["summary"] = quality.display_summary
        item["quality_type"] = quality.quality_type
        item["quality_reason"] = quality.reason
        item["primary_news_item_id"] = quality.primary_news_item_id
        item["symbol_relations"] = quality.symbol_relations
        item["symbols"] = symbols
        # 冻结的“关联当时”影响快照（与实时行情严格分开；源值为空则保持 null）
        item["symbol_impacts"] = list_catalyst_event_symbol_impacts(db_path, event.id)
        item["news_item_ids"] = news_ids
        item["news_count"] = len(news_ids)
        item["incident_ids"] = incident_ids
        item["incident_count"] = len(incident_ids)
        payload.append(item)
        if len(payload) >= limit:
            break

    return {
        "generated_at_utc": utc_now_iso(),
        "count": len(payload) if view == "core" else count_catalyst_events(db_path),
        "limit": int(limit),
        "events": payload,
    }


@router.get("/catalyst-events/{catalyst_event_id}")
def catalyst_event_detail(request: Request, catalyst_event_id: str) -> dict:
    db_path = request.app.state.settings.database_path
    event = get_catalyst_event_by_id(db_path, catalyst_event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="CatalystEvent 不存在或时间字段不可用")

    news_ids = list_catalyst_event_news_ids(db_path, event.id)
    news_items = list_news_items_by_ids(db_path, news_ids)
    incidents = incidents_for_catalyst_event(db_path, event.id)
    settings = request.app.state.settings
    symbols = list_catalyst_event_symbols(db_path, event.id)
    quality = CatalystQualityService(
        TickerNewsRelevanceService(
            load_watchlist(settings.config_dir), load_relations(settings.config_dir)
        )
    ).assess(event, news_items, symbols, incidents)
    event_payload = event.as_json()
    event_payload["summary"] = quality.display_summary
    event_payload["quality_type"] = quality.quality_type
    event_payload["quality_reason"] = quality.reason
    event_payload["primary_news_item_id"] = quality.primary_news_item_id
    event_payload["symbol_relations"] = quality.symbol_relations

    return {
        "generated_at_utc": utc_now_iso(),
        "catalyst_event": event_payload,
        "news_items": [item.as_json() for item in news_items],
        "symbols": symbols,
        "symbol_impacts": list_catalyst_event_symbol_impacts(db_path, event.id),
        "incidents": [incident.as_json() for incident in incidents],
    }
