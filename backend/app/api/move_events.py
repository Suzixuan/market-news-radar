"""MoveEvent REST API（Phase 2）。"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.db.database import list_move_events

router = APIRouter()


@router.get("/move-events")
def move_events(
    request: Request,
    limit: int = Query(default=20, ge=1, le=200),
) -> dict:
    db_path = request.app.state.settings.database_path
    events = list_move_events(db_path, limit=limit)
    return {
        "count": len(events),
        "limit": int(limit),
        "events": [e.as_json() for e in events],
    }
