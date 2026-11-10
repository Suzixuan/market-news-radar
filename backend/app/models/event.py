"""MoveEvent：异动事件模型（PM 冻结契约，Phase 2）。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.core.time import utc_now

Direction = Literal["UP", "DOWN"]
MoveType = Literal["RAPID", "DAILY", "GAP"]


class MoveEvent(BaseModel):
    """一次被持久化的异动事件。"""

    id: str
    symbol: str
    detected_at_utc: datetime
    price: float
    direction: Direction
    move_type: MoveType
    change_1m_pct: Optional[float] = None
    change_5m_pct: Optional[float] = None
    change_15m_pct: Optional[float] = None
    change_day_pct: Optional[float] = None
    gap_pct: Optional[float] = None
    triggered_rules: list[str] = Field(default_factory=list)
    created_at_utc: datetime = Field(default_factory=utc_now)

    def as_json(self) -> dict:
        return self.model_dump(mode="json")
