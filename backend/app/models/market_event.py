"""MarketEvent / EvidenceRef（PM 冻结契约，Phase 5）。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.core.time import utc_now

CatalystType = Literal["DIRECT", "INDIRECT", "MACRO", "TRADING", "UNKNOWN"]
RelationKind = Literal["SELF", "PEER", "SECTOR", "MACRO", "TRADING"]
Direction = Literal["UP", "DOWN"]


class EvidenceRef(BaseModel):
    """一条可被验证的证据引用。"""

    news_id: str
    source: str
    title: str
    url: Optional[str] = None
    published_at_utc: datetime
    relation_kind: RelationKind
    rationale: str

    def as_json(self) -> dict:
        return self.model_dump(mode="json")


class MarketEvent(BaseModel):
    """对一次 MoveEvent 的催化判断结果（最多 5 条证据；UNKNOWN 可为空）。"""

    id: str
    move_event_id: str
    symbol: str
    direction: Direction
    catalyst_type: CatalystType
    headline: str
    explanation: str
    evidence: list[EvidenceRef] = Field(default_factory=list)
    created_at_utc: datetime = Field(default_factory=utc_now)
    updated_at_utc: datetime = Field(default_factory=utc_now)

    def as_json(self) -> dict:
        return self.model_dump(mode="json")
