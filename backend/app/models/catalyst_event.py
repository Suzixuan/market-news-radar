"""CatalystEvent：现实世界发生了什么、为什么市场会动（M7 信息架构）。

一个 CatalystEvent 聚合多个 NewsItem（同一现实事件的多个来源），并可关联多个
Incident / 股票：
- 只有可靠 evidence（有效 catalyst，即 DIRECT|INDIRECT|MACRO|TRADING）才能形成；
- UNKNOWN / 无证据不创建；
- 复用 NewsDeduper 的精确 + 模糊簇规则判定“同一现实事件”，不做 AI/模型推断；
- 同一个 CatalystEvent 可被多个 ticker 的 Incident 共用（例如一条产业链新闻）。
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.time import utc_now

CatalystEventType = Literal["DIRECT", "INDIRECT", "MACRO", "TRADING"]


class CatalystEvent(BaseModel):
    """一条现实事件（新闻簇）的用户可见表示。"""

    model_config = ConfigDict(extra="ignore")

    id: str
    headline: str
    summary: str
    event_type: CatalystEventType
    published_at_utc: datetime
    created_at_utc: datetime = Field(default_factory=utc_now)
    updated_at_utc: datetime = Field(default_factory=utc_now)

    def as_json(self) -> dict:
        return self.model_dump(mode="json")


def stable_catalyst_event_id(news_ids: list[str]) -> str:
    """由簇成员 NewsItem ID 确定性生成幂等键（禁止 Python hash()）。"""
    members = sorted({str(nid) for nid in news_ids if nid})
    digest = hashlib.sha256(("catalyst-event:" + "|".join(members)).encode("utf-8")).hexdigest()
    return f"ce_{digest[:32]}"
