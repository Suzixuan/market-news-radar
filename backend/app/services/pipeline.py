"""QuotePipeline（Phase 1/2 编排核心）。

职责：
- 持有 provider、检测器、WS hub、SQLite 与最新行情快照；
- connect/subscribe 失败 -> provider_status=unavailable/reconnecting，健康接口不受影响；
- 断线重连退避 1/2/4/8...30 秒（sleeper 可注入，测试不真等）；
- 每条规范化 quote：幂等去重/乱序忽略 -> 更新快照 -> 广播 quote -> MoveDetector 判定
  -> 命中则持久化 MoveEvent 并广播 move_event。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.config import DetectionConfig, Settings
from app.core.time import utc_now
from app.db.database import insert_move_event
from app.models.quote import NormalizedQuote
from app.models.status import ProviderStatus
from app.providers.base import QuoteProvider
from app.services.backoff import next_backoff_seconds
from app.services.hub import WsHub
from app.services.move_detector import MoveDetector

logger = logging.getLogger("mnr.pipeline")

Sleeper = Callable[[float], Awaitable[None]]


class QuotePipeline:
    def __init__(
        self,
        *,
        settings: Settings,
        provider: QuoteProvider,
        hub: WsHub,
        watchlist_symbols: list[str],
        detection: DetectionConfig,
        db_path: Path,
        sleeper: Sleeper = asyncio.sleep,
        clock: Callable[[], datetime] | None = None,
        backoff_jitter: Callable[[float], float] | None = None,
        on_status: Callable[[ProviderStatus], None] | None = None,
        move_event_sink: Callable[["MoveEvent"], None] | None = None,
    ) -> None:
        self.settings = settings
        self.provider = provider
        self.hub = hub
        self.symbols = list(watchlist_symbols)
        self.detection = detection
        self.db_path = Path(db_path)
        self._sleeper = sleeper
        self._clock = clock or utc_now
        self._backoff_jitter = backoff_jitter
        self._on_status = on_status
        # M2: MoveEvent 持久化后非阻塞回调（NewsInvestigator 入队）；None 则不通知
        self.move_event_sink = move_event_sink

        self.status = ProviderStatus(provider=provider.name)
        self.detector = MoveDetector(detection, now=self._clock)
        self._latest: dict[str, NormalizedQuote] = {}
        self._task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()
        self._ever_connected = False
        # M6 可观测性：只在真实接受规范化行情后更新；没有行情时保持 None
        # （绝不拿启动时间或当前时间兜底）
        self.last_received_at_utc: datetime | None = None

    # ---------- 生命周期 ----------

    def start(self) -> None:
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run(), name="quote-pipeline")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        await self.provider.close()
        self.status.state = "closed"
        self._broadcast_status()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    # ---------- 数据访问（API 用） ----------

    def latest_snapshot(self) -> list[tuple[str, NormalizedQuote | None, datetime | None]]:
        """按 watchlist 顺序返回 (symbol, quote|None, updated_at|None)。"""
        result: list[tuple[str, NormalizedQuote | None, datetime | None]] = []
        for symbol in self.symbols:
            quote = self._latest.get(symbol)
            updated = quote.effective_time_utc if quote else None
            result.append((symbol, quote, updated))
        return result

    # ---------- 内部 ----------

    async def _run(self) -> None:
        attempt = 0
        while not self._stop_event.is_set():
            try:
                await self.provider.connect()
                await self.provider.subscribe(self.symbols)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                attempt += 1
                # 先安全关闭旧 context/provider，再退避重连（避免累积 SDK context/线程）
                await self._safe_close_provider()
                self._fail(exc, attempt)
                await self._backoff(attempt)
                continue
            attempt = 0
            self._ever_connected = True
            self.status.state = "connected"
            self.status.last_error = None
            self.status.reason_code = None
            self.status.reconnect_attempt = 0
            self._broadcast_status()
            logger.info("provider connected: %s", self.provider.name)
            try:
                async for quote in self.provider.stream_quotes():
                    if self._stop_event.is_set():
                        break
                    self._ingest(quote)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # 流中断：先关闭，转 reconnecting，进入退避重连
                attempt += 1
                await self._safe_close_provider()
                self._fail(exc, attempt)
                await self._backoff(attempt)
                continue
            if self._stop_event.is_set():
                break
            # 流正常结束（provider 停止）：先关闭，也按断线处理进入退避重连
            await self._safe_close_provider()
            attempt += 1
            self._fail(RuntimeError("quote stream ended"), attempt)
            await self._backoff(attempt)

    async def _safe_close_provider(self) -> None:
        """安全关闭 provider；失败只记录 warning，不遮蔽原始连接错误。"""
        try:
            await self.provider.close()
        except Exception as exc:
            logger.warning("provider close error (ignored): %s", exc)

    def _fail(self, exc: Exception, attempt: int) -> None:
        self.status.state = "unavailable" if not self._ever_connected else "reconnecting"
        self.status.last_error = str(exc)[:500]
        # M8.1（additive）：把 provider 的稳定原因码透传给状态 API/UI；无则 None
        self.status.reason_code = getattr(exc, "reason_code", None)
        self.status.reconnect_attempt = attempt
        self.status.updated_at_utc = utc_now()
        self._broadcast_status()
        logger.warning(
            "provider %s unavailable (attempt=%s): %s",
            self.provider.name,
            attempt,
            exc,
        )

    async def _backoff(self, attempt: int) -> None:
        delay = next_backoff_seconds(attempt, jitter=self._backoff_jitter)
        logger.info("provider reconnect backoff: %.1fs (attempt=%s)", delay, attempt)
        try:
            await self._sleeper(delay)
        except asyncio.CancelledError:
            raise

    def _broadcast_status(self) -> None:
        self.hub.broadcast({"type": "provider_status", "data": self.status.as_json()})
        if self._on_status is not None:
            self._on_status(self.status.model_copy(deep=True))

    def _ingest(self, quote: NormalizedQuote) -> None:
        dup_before = self.detector.duplicates_ignored
        ooo_before = self.detector.out_of_order_ignored
        event = self.detector.on_quote(quote)
        accepted = (
            self.detector.duplicates_ignored == dup_before
            and self.detector.out_of_order_ignored == ooo_before
        )
        if not accepted:
            return  # 重复/乱序已由 detector 记录
        self._latest[quote.symbol] = quote
        self.last_received_at_utc = self._clock()
        self.hub.broadcast({"type": "quote", "data": quote.as_json()})
        if event is not None:
            insert_move_event(self.db_path, event)
            self.hub.broadcast({"type": "move_event", "data": event.as_json()})
            logger.info(
                "move event %s %s %s price=%s",
                event.symbol,
                event.direction,
                event.move_type,
                event.price,
            )
            # M2：非阻塞投递给 NewsInvestigator（新闻超时/拥堵不影响行情摄取）
            if self.move_event_sink is not None:
                try:
                    self.move_event_sink(event)
                except Exception as exc:  # pragma: no cover - 防御
                    logger.warning("move_event_sink error: %s", exc)
