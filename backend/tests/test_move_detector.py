"""MoveDetector 纯逻辑测试（验收 1–4，Phase 2）。

构造 quote 时以 source_time_utc 表达市场时间；cooldown 用注入时钟。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.core.config import DetectionConfig, IntradayWindow
from app.models.quote import NormalizedQuote
from app.services.move_detector import MoveDetector

T0 = datetime(2026, 9, 9, 14, 0, 0, tzinfo=timezone.utc)

CFG = DetectionConfig(
    version=2,
    daily_change_percent=5.0,
    cooldown_minutes=15.0,
    intraday_windows=[
        IntradayWindow(minutes=1, percent=1.5),
        IntradayWindow(minutes=5, percent=2.5),
        IntradayWindow(minutes=15, percent=4.0),
    ],
    gap_percent=3.0,
    volume_spike_multiplier=2.0,
    dynamic_thresholds={"enabled": False, "method": None},
)


class FakeClock:
    def __init__(self, value: datetime) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value

    def advance(self, delta: timedelta) -> None:
        self.value = self.value + delta


def mk_quote(
    symbol: str,
    price: float,
    *,
    minute_offset: int = 0,
    prev_close: float | None = 100.0,
    open_price: float | None = 100.0,
    volume: float | None = None,
) -> NormalizedQuote:
    ts = T0 + timedelta(minutes=minute_offset)
    return NormalizedQuote(
        symbol=symbol,
        provider_code=f"US.{symbol}",
        provider="mock",
        last_price=price,
        prev_close=prev_close,
        open_price=open_price,
        high_price=price,
        low_price=price,
        volume=volume,
        source_time_utc=ts,
        observed_at_utc=T0,
        market_session="REGULAR",
    )


def new_detector(clock_value: datetime | None = None) -> tuple[MoveDetector, FakeClock]:
    clock = FakeClock(clock_value or T0)
    return MoveDetector(CFG, now=clock), clock


def test_100_to_103_exactly_5m_triggers_up_rapid() -> None:
    detector, _ = new_detector()
    assert detector.on_quote(mk_quote("LITE", 100.0, minute_offset=0)) is None
    event = detector.on_quote(mk_quote("LITE", 103.0, minute_offset=5))
    assert event is not None
    assert event.symbol == "LITE"
    assert event.direction == "UP"
    assert event.move_type == "RAPID"
    assert event.price == 103.0
    assert event.change_1m_pct is None
    assert event.change_5m_pct is not None
    assert event.change_5m_pct == pytest.approx(3.0, abs=1e-6)
    assert event.change_15m_pct is None
    assert event.change_day_pct == pytest.approx(3.0, abs=1e-6)
    assert event.triggered_rules == ["rapid_5m_up"]


def test_cooldown_suppresses_same_direction() -> None:
    detector, _clock = new_detector(T0)
    assert detector.on_quote(mk_quote("LITE", 100.0, minute_offset=0)) is None
    event1 = detector.on_quote(mk_quote("LITE", 103.0, minute_offset=5))
    assert event1 is not None
    # cooldown 内：103.1 同向不重复触发
    suppressed = detector.on_quote(mk_quote("LITE", 103.1, minute_offset=6))
    assert suppressed is None
    # 同向冷却未过，即使再涨也不触发
    suppressed2 = detector.on_quote(mk_quote("LITE", 104.0, minute_offset=8))
    assert suppressed2 is None
    # 反向（DOWN）不受 UP 冷却限制
    down = detector.on_quote(mk_quote("LITE", 96.0, minute_offset=9))
    assert down is not None and down.direction == "DOWN"


def test_cooldown_expires_allows_new_event() -> None:
    detector, clock = new_detector(T0)
    detector.on_quote(mk_quote("LITE", 100.0, minute_offset=0))
    event1 = detector.on_quote(mk_quote("LITE", 103.0, minute_offset=5))
    assert event1 is not None
    clock.advance(timedelta(minutes=16))
    # 冷却过后再触发 daily（+5.5% >= 5%）
    event2 = detector.on_quote(mk_quote("LITE", 105.5, minute_offset=20))
    assert event2 is not None
    assert event2.direction == "UP"
    assert event2.move_type == "DAILY"
    assert event2.triggered_rules == ["daily_up"]


def test_small_fluctuation_does_not_trigger_with_volume_spike() -> None:
    detector, _ = new_detector()
    detector.on_quote(mk_quote("LITE", 100.0, minute_offset=0, volume=1000))
    # 5 分钟仅 +0.5%；即使成交量放大 10 倍，本里程碑无均量基准，不得伪造触发
    event = detector.on_quote(
        mk_quote("LITE", 100.5, minute_offset=5, volume=10_000)
    )
    assert event is None
    assert detector.history_size("LITE") == 2


def test_reverse_103_to_100_triggers_down() -> None:
    detector, _ = new_detector()
    detector.on_quote(mk_quote("LITE", 103.0, minute_offset=0, prev_close=103.0))
    event = detector.on_quote(mk_quote("LITE", 100.0, minute_offset=5, prev_close=103.0))
    assert event is not None
    assert event.direction == "DOWN"
    assert event.move_type == "RAPID"
    assert event.change_5m_pct == pytest.approx(-2.9126, abs=1e-3)
    assert event.triggered_rules == ["rapid_5m_down"]


def test_insufficient_history_no_fake_metric() -> None:
    detector, _ = new_detector()
    # 只有一条历史：任何窗口均不足，不触发
    assert detector.on_quote(mk_quote("NVDA", 100.0, minute_offset=0)) is None
    assert detector.history_size("NVDA") == 1
    # prev_close 缺失 → 当日变化为 null，不参与 daily 判定
    quote = mk_quote("NVDA", 101.0, minute_offset=1, prev_close=None, open_price=None)
    assert quote.change_day_pct is None
    assert detector.on_quote(quote) is None


def test_duplicate_and_out_of_order_ignored() -> None:
    detector, _ = new_detector()
    q1 = mk_quote("LITE", 100.0, minute_offset=0)
    assert detector.on_quote(q1) is None
    # 完全相同 event time 的重复：幂等忽略
    dup = mk_quote("LITE", 100.0, minute_offset=0)
    assert detector.on_quote(dup) is None
    # 乱序（早于已收最新时间）：忽略且不破坏 buffer
    stale = mk_quote("LITE", 99.0, minute_offset=-1)
    assert detector.on_quote(stale) is None
    assert detector.history_size("LITE") == 1
    assert detector.duplicates_ignored == 1
    assert detector.out_of_order_ignored == 1


def test_gap_triggers_gap_event() -> None:
    detector, _ = new_detector()
    # open=104, prev_close=100 → gap +4%（>=3%）首条即可触发；daily +4% < 5% 不抢
    event = detector.on_quote(mk_quote("LITE", 104.0, minute_offset=0, open_price=104.0))
    assert event is not None
    assert event.move_type == "GAP"
    assert event.direction == "UP"
    assert event.gap_pct == pytest.approx(4.0, abs=1e-6)
    assert event.triggered_rules == ["gap_up"]


def test_multiple_rules_single_event_shortest_rapid_wins() -> None:
    detector, _ = new_detector()
    # t0=100（open 104 会在首条就触发 gap，因此这里只用平开避免首条事件）
    detector.on_quote(mk_quote("LITE", 100.0, minute_offset=0, open_price=100.0))
    # t+5 = 106 → rapid_5m +6% 与 daily +6% 同时命中，只产生一个事件且 rapid 优先
    event = detector.on_quote(mk_quote("LITE", 106.0, minute_offset=5))
    assert event is not None
    assert event.move_type == "RAPID"
    assert set(event.triggered_rules) == {"rapid_5m_up", "daily_up"}
