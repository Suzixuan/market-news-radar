"""NormalizedQuote：核心业务唯一消费的行情模型（PM 冻结契约）。

约束：
- last_price 必须 > 0；缺失字段保留 null，不得用 0/虚构值填充。
- 美股来源时间按 America/New_York 解析转 UTC（见 core.time）。
- 窗口/排序优先使用 source_time_utc，缺失时回退 observed_at_utc。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.time import utc_now

MarketSession = Literal["PRE", "REGULAR", "AFTER", "OVERNIGHT", "UNKNOWN"]


class NormalizedQuote(BaseModel):
    """一行已被规范化的行情。所有时间均为 UTC-aware datetime。"""

    model_config = ConfigDict(extra="ignore")

    symbol: str
    provider_code: str
    # mock / moomoo（M1）/ finnhub（M8.1 无 OpenD 行情，additive）
    provider: Literal["mock", "moomoo", "finnhub"]
    last_price: float = Field(gt=0)
    prev_close: Optional[float] = Field(default=None, gt=0)
    open_price: Optional[float] = Field(default=None, gt=0)
    high_price: Optional[float] = Field(default=None, gt=0)
    low_price: Optional[float] = Field(default=None, gt=0)
    volume: Optional[float] = Field(default=None, ge=0)
    turnover: Optional[float] = Field(default=None, ge=0)
    source_time_raw: Optional[str] = None
    source_time_utc: Optional[datetime] = None
    observed_at_utc: datetime = Field(default_factory=utc_now)
    market_session: MarketSession = "UNKNOWN"

    @field_validator("high_price", "low_price", "open_price")
    @classmethod
    def _non_negative(cls, value: float | None) -> float | None:
        if value is not None and value < 0:
            raise ValueError("价格字段不得为负")
        return value

    @property
    def effective_time_utc(self) -> datetime:
        """窗口/排序用可靠时间：优先 source_time_utc，缺失用 observed_at_utc。"""
        return self.source_time_utc or self.observed_at_utc

    @property
    def change_day_pct(self) -> float | None:
        """当日涨跌百分比；prev_close 缺失/非正时为 None。"""
        if not self.prev_close or self.prev_close <= 0:
            return None
        return (self.last_price / self.prev_close - 1.0) * 100.0

    def as_json(self) -> dict:
        return self.model_dump(mode="json")
