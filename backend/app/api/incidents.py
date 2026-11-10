"""M7 Incident API（新增，不改动既有接口）。

- `GET /api/incidents?limit=&status=`：用户可见 Incident（默认 last_detected_at_utc DESC）；
  汇总计数统计 ACTIVE Incident，不统计 raw MoveEvent。
- `GET /api/incidents/{id}`：Incident + 关联 MoveEvent 历史 + 可选 CatalystEvent；
  不存在或必需时间损坏返回 404（不使用当前时间兜底）。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from app.core.time import utc_now_iso
from app.db.database import (
    count_incidents,
    get_catalyst_event_by_id,
    get_incident_by_id,
    list_incident_move_events,
    list_incidents,
    list_catalyst_event_news_ids,
    list_catalyst_event_symbol_impacts,
    list_catalyst_event_symbols,
)

router = APIRouter()

_ALLOWED_STATUS = {"ACTIVE", "CLOSED"}


@router.get("/incidents")
def incidents(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500),
    status: str | None = Query(default=None),
) -> dict:
    db_path = request.app.state.settings.database_path
    status_norm = status.upper() if status else None
    if status_norm is not None and status_norm not in _ALLOWED_STATUS:
        raise HTTPException(status_code=400, detail="status 只支持 ACTIVE|CLOSED")

    rows = list_incidents(db_path, limit=limit, status=status_norm)
    payload: list[dict] = []
    for incident in rows:
        item = incident.as_json()
        # 关联 CatalystEvent 的轻量标题（用于行内跳转文案），不复制其完整内容
        if incident.catalyst_event_id:
            catalyst = get_catalyst_event_by_id(db_path, incident.catalyst_event_id)
            item["catalyst_headline"] = catalyst.headline if catalyst else None
        else:
            item["catalyst_headline"] = None
        payload.append(item)

    return {
        "generated_at_utc": utc_now_iso(),
        "count": count_incidents(db_path, status=status_norm),
        "active_count": count_incidents(db_path, status="ACTIVE"),
        "limit": int(limit),
        "incidents": payload,
    }


@router.get("/incidents/{incident_id}")
def incident_detail(request: Request, incident_id: str) -> dict:
    db_path = request.app.state.settings.database_path
    incident = get_incident_by_id(db_path, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident 不存在或时间字段不可用")

    move_events = list_incident_move_events(db_path, incident.id)
    catalyst_event = None
    if incident.catalyst_event_id:
        stored = get_catalyst_event_by_id(db_path, incident.catalyst_event_id)
        if stored is not None:
            catalyst_event = stored.as_json()
            catalyst_event["news_item_ids"] = list_catalyst_event_news_ids(db_path, stored.id)
            catalyst_event["symbols"] = list_catalyst_event_symbols(db_path, stored.id)
            catalyst_event["symbol_impacts"] = list_catalyst_event_symbol_impacts(
                db_path, stored.id
            )

    return {
        "generated_at_utc": utc_now_iso(),
        "incident": incident.as_json(),
        "move_events": [event.as_json() for event in move_events],
        "catalyst_event": catalyst_event,
    }
