"""MockQuoteProvider（Phase 1 默认 provider）。

完全离线、可重复、不依赖 OpenD/网络/市场时段。场景由 MNR_MOCK_SCENARIO 选择：
- default     ：自选股的小幅确定性波动（不触发 MoveDetector 阈值）
- up100to103  ：脚本注入 LITE 100 → 103（market 5 分钟）→ 只应产生一次 UP/RAPID 事件
- quiet       ：不发行情（供连接/WS 测试，保持连接打开）

价格由稳定哈希（md5，跨进程一致）驱动，多次运行序列可复现。
来源时间基于 America/New_York 的固定市场日（REGULAR session）推进。
"""

from __future__ import annotations

import asyncio
import hashlib
import math
from collections.abc import AsyncIterator
from datetime import datetime, timedelta

from app.core.time import NY_TZ, parse_ny_naive, utc_now
from app.models.quote import NormalizedQuote
from app.providers.base import QuoteProvider

# 固定 mock 市场起点：美东 2026-09-09 10:00（周三，REGULAR 时段）
_MARKET_START_NAIVE = datetime(2026, 9, 9, 10, 0, 0)


def _stable_int(text: str, mod: int) -> int:
    digest = hashlib.md5(text.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % mod


def _ny_naive_dt(ts: datetime) -> str:
    return ts.astimezone(NY_TZ).strftime("%Y-%m-%d %H:%M:%S")


class MockQuoteProvider(QuoteProvider):
    name = "mock"

    def __init__(
        self,
        symbols: list[str] | None = None,
        *,
        scenario: str = "default",
        step_seconds: float = 0.5,
    ) -> None:
        self.symbols = list(symbols or [])
        self.scenario = scenario
        self.step_seconds = max(0.05, float(step_seconds))
        self._closed = False
        self._subscribed: list[str] = []

    # ---------- QuoteProvider ----------

    async def connect(self) -> None:
        """mock 无需真实连接。"""
        self._closed = False

    async def subscribe(self, symbols: list[str]) -> None:
        self._subscribed = list(symbols)
        if not self.symbols:
            self.symbols = list(symbols)

    async def stream_quotes(self) -> AsyncIterator[NormalizedQuote]:
        """按场景持续产出规范化行情，直到 close()。"""
        market = _MARKET_START_NAIVE
        minute = 0
        while not self._closed:
            if self.scenario == "up100to103":
                step_quotes, market, minute = _step_up100to103(market, minute)
            elif self.scenario == "quiet":
                await asyncio.sleep(0.2)
                continue
            else:  # default
                step_quotes, market, minute = _step_default(
                    self.symbols, market, minute
                )
            for raw in step_quotes:
                if self._closed:
                    return
                yield self._to_quote(raw)
            await asyncio.sleep(self.step_seconds)

    async def close(self) -> None:
        self._closed = True

    # ---------- 内部 ----------

    def _to_quote(self, raw: dict) -> NormalizedQuote:
        symbol: str = raw["symbol"]
        price: float = raw["price"]
        dt_naive: datetime = raw["dt_naive"]
        prev_close: float | None = raw.get("prev_close")
        open_price: float | None = raw.get("open_price")
        volume = float(raw.get("volume") or 0)
        turnover = float(raw.get("turnover") or 0)
        raw_time = _ny_naive_dt(dt_naive)
        return NormalizedQuote(
            symbol=symbol,
            provider_code=f"US.{symbol}",
            provider="mock",
            last_price=price,
            prev_close=prev_close,
            open_price=open_price,
            high_price=round(price * 1.001, 4),
            low_price=round(price * 0.999, 4),
            volume=volume,
            turnover=turnover,
            source_time_raw=raw_time,
            source_time_utc=parse_ny_naive(raw_time),
            observed_at_utc=utc_now(),
            market_session="REGULAR",
        )


def _step_up100to103(
    market: datetime, minute: int
) -> tuple[list[dict], datetime, int]:
    """LITE：0min 100 → 5min 103（+3% RAPID）→ 6min 103.1（cooldown 内）→ 之后平稳刷新。"""
    if minute == 0:
        quote = {
            "symbol": "LITE",
            "price": 100.0,
            "prev_close": 100.0,
            "open_price": 100.0,
            "dt_naive": market,
            "volume": 1_000_000,
            "turnover": 1e8,
        }
        return [quote], market, 5
    if minute == 5:
        quote = {
            "symbol": "LITE",
            "price": 103.0,
            "prev_close": 100.0,
            "open_price": 100.0,
            "dt_naive": market + timedelta(minutes=5),
            "volume": 1_000_000,
            "turnover": 1.03e8,
        }
        return [quote], market + timedelta(minutes=5), 6
    if minute == 6:
        quote = {
            "symbol": "LITE",
            "price": 103.1,
            "prev_close": 100.0,
            "open_price": 100.0,
            "dt_naive": market + timedelta(minutes=6),
            "volume": 1_000_000,
            "turnover": 1.031e8,
        }
        return [quote], market + timedelta(minutes=6), 7
    # 平稳刷新，价格维持 103.1（cooldown 内不应再触发）
    quote = {
        "symbol": "LITE",
        "price": 103.1,
        "prev_close": 100.0,
        "open_price": 100.0,
        "dt_naive": market + timedelta(minutes=1),
        "volume": 1_000_000,
        "turnover": 1.031e8,
    }
    return [quote], market + timedelta(minutes=1), minute


def _step_default(
    symbols: list[str], market: datetime, minute: int
) -> tuple[list[dict], datetime, int]:
    """小幅确定性正弦波动：保证任何窗口不越过阈值，但价格持续可见变化。"""
    quotes: list[dict] = []
    for symbol in symbols:
        base_price = 100.0 + _stable_int(symbol, 500) / 10.0
        phase = _stable_int(symbol + ":phase", 7) + 1
        omega = (_stable_int(symbol + ":omega", 3) + 1) * 0.04
        price = base_price + 0.5 * math.sin(omega * minute * phase)
        price = round(price, 4)
        volume = 100_000 + _stable_int(symbol + ":vol", 1000) * 10
        quotes.append(
            {
                "symbol": symbol,
                "price": price,
                "prev_close": round(base_price, 4),
                "open_price": round(base_price, 4),
                "dt_naive": market,
                "volume": volume,
                "turnover": round(price * volume, 2),
            }
        )
    return quotes, market + timedelta(minutes=1), minute + 1
