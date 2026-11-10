"""Provider 运行状态（Phase 1，供 API/WS/UI 真实反映后端连接状态）。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.core.time import utc_now

ProviderState = Literal[
    "starting", "connected", "reconnecting", "unavailable", "closed"
]


class ProviderStatus(BaseModel):
    """provider 的对外可见状态；失败必须显式可见，不允许静默兜底。"""

    provider: str
    state: ProviderState = "starting"
    last_error: Optional[str] = None
    reconnect_attempt: int = 0
    updated_at_utc: datetime = Field(default_factory=utc_now)
    # M8.1（additive）：稳定失败原因码（credentials_missing / credentials_invalid /
    # rate_limited / timeout / provider_error）；无失败时为 None。旧消费方忽略该键即可。
    reason_code: Optional[str] = None

    def as_json(self) -> dict:
        return self.model_dump(mode="json")
