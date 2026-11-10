"""MoveDetector（计划书 §8/§9，Phase 2）。

- 每个 symbol 维护有界、按事件时间升序的 rolling buffer。
- 1m/5m/15m 变化基准 = 目标窗口时间点或其之前最近一条；历史不足为 None 不触发。
- daily 需 prev_close>0；gap 需 open+prev_close 均可靠；volume spike 本里程碑无基准不触发。
- 冷却：同一 symbol + 同一方向在 cooldown 内只生成一个事件（时钟可注入）。
- 单条 quote 命中多条规则只产生一个事件；move_type 优先级：最短 rapid > daily > gap。

本类为纯同步逻辑（无 IO），时间与阈值全部可注入，便于确定性与离线测试。
"""

from __future__ import annotations

import bisect
import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

from app.core.config import DetectionConfig
from app.core.time import utc_now
from app.models.event import MoveEvent
from app.models.quote import NormalizedQuote

logger = logging.getLogger("mnr.move_detector")


class MoveDetector:
    def __init__(
        self,
        detection: DetectionConfig,
        *,
        now: Callable[[], datetime] | None = None,
        max_history: int = 5000,
    ) -> None:
        self._daily_threshold = abs(float(detection.daily_change_percent))
        self._gap_threshold = abs(float(detection.gap_percent))
        self._cooldown = timedelta(minutes=float(detection.cooldown_minutes))
        # 窗口按分钟升序；同分钟去重
        self._windows = sorted(
            {w.minutes: w.percent for w in detection.intraday_windows}.items(),
            key=lambda kv: kv[0],
        )
        self._max_history = max_history
        self._now = now or utc_now

        # symbol -> list[(effective_ts_utc, last_price)] 按时间升序
        self._history: dict[str, list[tuple[datetime, float]]] = {}
        # (symbol, direction) -> 上一次事件时间
        self._last_event_at: dict[tuple[str, str], datetime] = {}
        self.duplicates_ignored = 0
        self.out_of_order_ignored = 0

    # ---------- 对外 ----------

    def on_quote(self, quote: NormalizedQuote) -> MoveEvent | None:
        """处理一条 quote；可能返回一个需持久化的事件。"""
        effective = quote.effective_time_utc
        symbol = quote.symbol

        hist = self._history.setdefault(symbol, [])
        if hist:
            last_ts = hist[-1][0]
            if effective == last_ts:
                self.duplicates_ignored += 1
                logger.debug("duplicate quote ignored: %s @ %s", symbol, effective)
                return None
            if effective < last_ts:
                self.out_of_order_ignored += 1
                logger.warning(
                    "out-of-order quote ignored: %s @ %s (last %s)",
                    symbol,
                    effective,
                    last_ts,
                )
                return None

        # 先按历史计算窗口变化，再追加本条
        window_changes = self._window_changes(hist, effective, quote.last_price)
        daily_pct = quote.change_day_pct
        gap_pct = self._gap_pct(quote)

        # 命中规则（change 带符号）：
        #  rapid: list[(minutes, change)]；daily/gap: 单个 change 或 None
        rapids: list[tuple[int, float]] = []
        daily_change: float | None = None
        gap_change: float | None = None
        for minutes, threshold in self._windows:
            change = window_changes.get(minutes)
            if change is not None and abs(change) >= threshold:
                rapids.append((minutes, change))
        if daily_pct is not None and abs(daily_pct) >= self._daily_threshold:
            daily_change = daily_pct
        if gap_pct is not None and abs(gap_pct) >= self._gap_threshold:
            gap_change = gap_pct

        # 追加本条（无事件也要保留历史）
        self._append(symbol, hist, effective, quote.last_price)

        if not (rapids or daily_change is not None or gap_change is not None):
            return None

        # 选择主导规则：最短 rapid > daily > gap
        chosen_kind, chosen_change = self._choose(rapids, daily_change, gap_change)
        direction = "UP" if chosen_change > 0 else "DOWN"

        now = self._now()
        last_at = self._last_event_at.get((symbol, direction))
        if last_at is not None and now - last_at < self._cooldown:
            logger.info(
                "move suppressed by cooldown: %s %s (kind=%s)",
                symbol,
                direction,
                chosen_kind,
            )
            return None

        self._last_event_at[(symbol, direction)] = now

        # 事件字段
        move_type = "RAPID"
        if not chosen_kind.startswith("rapid"):
            move_type = "DAILY" if chosen_kind == "daily" else "GAP"
        event = MoveEvent(
            id=uuid.uuid4().hex,
            symbol=symbol,
            detected_at_utc=now,
            price=quote.last_price,
            direction=direction,
            move_type=move_type,
            change_1m_pct=window_changes.get(1),
            change_5m_pct=window_changes.get(5),
            change_15m_pct=window_changes.get(15),
            change_day_pct=daily_pct,
            gap_pct=gap_pct,
            triggered_rules=self._rule_labels(rapids, daily_change, gap_change),
        )
        return event

    def history_size(self, symbol: str) -> int:
        return len(self._history.get(symbol, []))

    def reset(self) -> None:
        """清空全部状态（测试/场景切换用）。"""
        self._history.clear()
        self._last_event_at.clear()
        self.duplicates_ignored = 0
        self.out_of_order_ignored = 0

    # ---------- 内部 ----------

    @staticmethod
    def _choose(
        rapids: list[tuple[int, float]],
        daily_change: float | None,
        gap_change: float | None,
    ) -> tuple[str, float]:
        """主导规则选择：rapid 中最短窗口优先，其次 daily，最后 gap。"""
        if rapids:
            rapids.sort(key=lambda kv: kv[0])
            minutes, change = rapids[0]
            return f"rapid_{minutes}m", change
        if daily_change is not None:
            return "daily", daily_change
        return "gap", gap_change  # gap_change 必不为 None（有候选才进入）

    def _rule_labels(
        self,
        rapids: list[tuple[int, float]],
        daily_change: float | None,
        gap_change: float | None,
    ) -> list[str]:
        labels: list[str] = []
        for minutes, change in rapids:
            direction = "UP" if change > 0 else "DOWN"
            labels.append(f"rapid_{minutes}m_{direction.lower()}")
        if daily_change is not None:
            direction = "UP" if daily_change > 0 else "DOWN"
            labels.append(f"daily_{direction.lower()}")
        if gap_change is not None:
            direction = "UP" if gap_change > 0 else "DOWN"
            labels.append(f"gap_{direction.lower()}")
        return labels

    def _append(
        self,
        symbol: str,
        hist: list[tuple[datetime, float]],
        ts: datetime,
        price: float,
    ) -> None:
        hist.append((ts, price))
        if len(hist) > self._max_history:
            del hist[: len(hist) - self._max_history]

    @staticmethod
    def _gap_pct(quote: NormalizedQuote) -> float | None:
        if not quote.open_price or not quote.prev_close:
            return None
        if quote.open_price <= 0 or quote.prev_close <= 0:
            return None
        return (quote.open_price / quote.prev_close - 1.0) * 100.0

    def _window_changes(
        self,
        hist: list[tuple[datetime, float]],
        at: datetime,
        price: float,
    ) -> dict[int, float]:
        """对每个窗口计算 (price / base - 1) * 100。

        基准取目标窗口时间点或其之前最近一条；只有窗口跨度内存在数据
        （>= 窗口起点 且 < 当前时刻）才认为历史足够，否则该窗口为 None。
        """
        if not hist:
            return {}
        ts_list = [h[0] for h in hist]
        result: dict[int, float] = {}
        for minutes, _threshold in self._windows:
            target = at - timedelta(minutes=minutes)
            # 窗口跨度内是否至少有一条可用基准（含边界）
            first_in_window = bisect.bisect_left(ts_list, target)
            if first_in_window >= len(ts_list) or ts_list[first_in_window] >= at:
                continue  # 无足够历史
            base_idx = bisect.bisect_right(ts_list, target) - 1
            if base_idx < 0:
                continue
            base_price = hist[base_idx][1]
            if not base_price or base_price <= 0:
                continue
            result[minutes] = (price / base_price - 1.0) * 100.0
        return result
