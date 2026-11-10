"""Incident：用户可见的“一只股票刚才发生了什么异常”（M7 信息架构）。

一个 Incident 聚合多个底层 MoveEvent：
- 同 ticker、同方向、且在 `incident_timeout_minutes` 窗口内连续触发 → 并入同一 Incident；
- 方向反转或超过窗口 → 关闭旧 Incident，创建新 Incident；
- 同一个 MoveEvent 只允许出现在一个 Incident 中（关系表 `move_event_id` 唯一，幂等）。

不变量：CURRENT STATE(QuoteState) != SIGNAL(Incident) != CATALYST(CatalystEvent)。
本模型不复制 raw MoveEvent 价格路径，只保留用户需要的最新状态与触发统计。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.core.time import utc_now

LifecycleStatus = Literal["ACTIVE", "CLOSED"]
InvestigationStatus = Literal["INVESTIGATING", "NO_CATALYST", "CATALYST_FOUND"]

# 最新变化值优先级（PM 冻结）：change_1m -> 5m -> 15m -> day -> gap；全空则 null
CHANGE_PRIORITY = ("change_1m_pct", "change_5m_pct", "change_15m_pct", "change_day_pct", "gap_pct")


class Incident(BaseModel):
    """聚合后的用户可见异动；同 ticker 同时最多一个 ACTIVE。"""

    id: str
    symbol: str
    direction: Literal["UP", "DOWN"]
    first_detected_at_utc: datetime
    last_detected_at_utc: datetime
    latest_price: float
    latest_change_pct: Optional[float] = None
    trigger_count: int = 1
    trigger_types: list[str] = Field(default_factory=list)
    lifecycle_status: LifecycleStatus = "ACTIVE"
    investigation_status: InvestigationStatus = "INVESTIGATING"
    catalyst_event_id: Optional[str] = None
    created_at_utc: datetime = Field(default_factory=utc_now)
    updated_at_utc: datetime = Field(default_factory=utc_now)

    def as_json(self) -> dict:
        return self.model_dump(mode="json")


def pick_latest_change(move) -> float | None:
    """按冻结优先级取最新 MoveEvent 中最相关的变化值；全部为空返回 None（绝不编造）。"""
    for field in CHANGE_PRIORITY:
        value = getattr(move, field, None)
        if value is not None:
            return float(value)
    return None
