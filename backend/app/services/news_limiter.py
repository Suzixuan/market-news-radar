"""进程级 Search News 限流 + TTL 缓存 + 并发 single-flight（Phase 3）。

- 单实例滑动窗口 limiter：任意 window 内最多 rate 次；只有与窗口起点间隔**严格大于**
  window 才可取得第 rate+1 个额度（t=30.0 恰在边界不放行）。
- 并发 acquire 通过 asyncio.Lock 串行化，不超发；取消等待者不吞额度、不死锁。
- 缓存命中不消耗额度；并发同 query 只触发一次真实请求（single-flight）；
  取消单个等待者不会取消共享请求，其余等待者正常取到结果。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from app.models.news import NewsItem

_EPS = 1e-3


class SlidingWindowRateLimiter:
    """全局共享限流器（任意连续 window 秒内最多 rate 次）。"""

    def __init__(
        self,
        *,
        rate: int,
        window_seconds: float,
        clock: Callable[[], float] | None = None,
        sleeper: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.rate = max(1, int(rate))
        self.window = float(window_seconds)
        self._clock = clock or time.monotonic
        self._sleeper = sleeper or asyncio.sleep
        self._timestamps: list[float] = []
        self._lock = asyncio.Lock()

    @property
    def used_in_window(self) -> int:
        now = self._clock()
        self._prune(now)
        return len(self._timestamps)

    async def acquire(self) -> None:
        async with self._lock:  # 并发串行化，杜绝超发
            while True:
                now = self._clock()
                self._prune(now)
                if len(self._timestamps) < self.rate:
                    self._timestamps.append(now)
                    return
                first = self._timestamps[0]
                # 严格 > window：恰在边界也需等待
                wait = (first + self.window) - now + _EPS
                if wait <= 0:
                    continue
                await self._sleeper(wait)

    def _prune(self, now: float) -> None:
        # 仅当与窗口起点间隔 > window 时移除（严格边界：等于 window 不移除）
        while self._timestamps and now - self._timestamps[0] > self.window:
            self._timestamps.pop(0)


SearchFn = Callable[[str, int], Awaitable[list[NewsItem]]]


@dataclass
class SearchGateway:
    """限流 + TTL 缓存 + single-flight 包装的关键词搜索（进程级单例）。"""

    search_fn: SearchFn
    limiter: SlidingWindowRateLimiter | None = None
    cache_ttl_seconds: float = 300.0
    clock: Callable[[], float] = time.monotonic
    _cache: dict[str, tuple[float, list[NewsItem]]] = field(default_factory=dict)
    _inflight: dict[str, asyncio.Task] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.clock is None:  # pragma: no cover - 防御
            self.clock = time.monotonic

    async def search(self, query: str, limit: int = 20) -> list[NewsItem]:
        query = (query or "").strip()
        if not query:
            return []
        key = f"{query}|{int(limit)}"
        now = self.clock()
        cached = self._cache.get(key)
        if cached is not None and now < cached[0]:
            return [item.model_copy(deep=True) for item in cached[1]]
        inflight = self._inflight.get(key)
        if inflight is not None and not inflight.done():
            try:
                items = await asyncio.shield(inflight)
            except asyncio.CancelledError:
                # 只取消本等待者；共享请求继续并会写入缓存
                raise
            return [item.model_copy(deep=True) for item in items]

        task = asyncio.create_task(self._do(key, query, limit))
        self._inflight[key] = task

        def _cleanup(done: asyncio.Task) -> None:
            # 只清理“同一个 task”；避免误删后来同 key 的新 task
            if self._inflight.get(key) is done:
                self._inflight.pop(key, None)

        task.add_done_callback(_cleanup)
        try:
            items = await asyncio.shield(task)
        except asyncio.CancelledError:
            raise  # 不 cancel 共享任务
        return [item.model_copy(deep=True) for item in items]

    async def _do(self, key: str, query: str, limit: int) -> list[NewsItem]:
        if self.limiter is not None:
            await self.limiter.acquire()
        items = await self.search_fn(query, limit)
        self._cache[key] = (self.clock() + self.cache_ttl_seconds, items)
        return items

    def clear_cache(self) -> None:
        self._cache.clear()
