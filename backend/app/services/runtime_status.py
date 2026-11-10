"""M6 运行时状态采集（只读可观测性）。

职责：为 `GET /api/runtime-status` 提供**真实**的运行指标，不猜、不兜底：

- `uptime_seconds` 基于 monotonic clock（非负，不受墙钟跳变影响）；
- 行情/新闻/队列/WebSocket 指标全部来自各自对象的真实计数；
- 缺失即 `None`/`null`，绝不用“当前时间”“启动时间”填充。

本模块只组装数据，不修改任何业务语义，也不记录价格、标题、URL、账号或路径。
"""

from __future__ import annotations

import time
from collections.abc import Callable

from app.core.time import to_utc_iso, utc_now_iso


class RuntimeStatusTracker:
    """进程级 uptime 记录：monotonic 起点可注入（测试用）。"""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._started_at_monotonic: float = self._clock()

    def mark_start(self) -> None:
        """记录“开始对外服务”的 monotonic 起点（lifespan 进入时调用）。"""
        self._started_at_monotonic = self._clock()

    def uptime_seconds(self) -> float:
        """非负 uptime（秒）；基于 monotonic clock，不从墙钟差值猜测。"""
        elapsed = float(self._clock()) - float(self._started_at_monotonic)
        return max(0.0, elapsed)


def build_runtime_status(
    *,
    tracker: RuntimeStatusTracker,
    pipeline,
    hub,
    news_service,
    mode: str | None = None,
    providers: list[dict] | None = None,
    news_sync=None,
) -> dict:
    """组装冻结契约的 runtime-status 响应体（M8.1 additive：mode/providers/news.sync）。

    字段名与空值语义固定（M6 任务包）：只返回契约内字段，不额外暴露路径/命令行/行情/标题。
    """
    quote_status = pipeline.status
    news_metrics = news_service.runtime_metrics()
    provider_statuses = news_service.base_provider_statuses()

    return {
        "generated_at_utc": utc_now_iso(),
        "uptime_seconds": round(tracker.uptime_seconds(), 3),
        "mode": mode,
        "quote": {
            "provider": quote_status.provider,
            "state": quote_status.state,
            "reason_code": getattr(quote_status, "reason_code", None),
            "last_received_at_utc": to_utc_iso(pipeline.last_received_at_utc),
            "reconnect_attempt": int(quote_status.reconnect_attempt),
            "last_error": quote_status.last_error,
        },
        "providers": list(providers or []),
        "news": {
            "sync": _sync_metrics(news_sync),
            "provider_statuses": {
                "search": provider_statuses.get("search", {}),
                "flash": provider_statuses.get("flash", {}),
            },
            "last_investigation_started_at_utc": to_utc_iso(
                news_metrics.get("last_investigation_started_at_utc")
            ),
            "last_investigation_finished_at_utc": to_utc_iso(
                news_metrics.get("last_investigation_finished_at_utc")
            ),
            "last_usable_news_at_utc": to_utc_iso(
                news_metrics.get("last_usable_news_at_utc")
            ),
            "last_result_count": news_metrics.get("last_result_count"),
            "queue_size": int(news_metrics.get("queue_size") or 0),
            "queue_capacity": int(news_metrics.get("queue_capacity") or 0),
            "overflow_count": int(news_metrics.get("overflow_count") or 0),
            "last_error": news_metrics.get("last_error"),
        },
        "websocket": {
            "connected_clients": int(hub.client_count),
            "queue_capacity": int(hub.queue_capacity),
            "dropped_messages": int(hub.dropped_messages),
        },
    }


def _sync_metrics(news_sync) -> dict | None:
    """把自选股新闻同步服务的真实计数转成 JSON 安全值；未启用返回 None。"""
    if news_sync is None:
        return None
    try:
        metrics = dict(news_sync.metrics())
    except Exception:  # 诊断不得影响主接口
        return None
    metrics["last_round_at_utc"] = to_utc_iso(metrics.get("last_round_at_utc"))
    return metrics
