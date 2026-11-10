"""WebSocket 广播中枢（任务包 §3）。

- 每个客户端独立有界队列（maxsize 可配），慢客户端不会拖垮生产者或其他客户端。
- 溢出策略：drop_oldest（丢弃最旧）| drop_new（丢弃最新），并在日志记录 warning。
- 一个客户端断开只影响自身 writer 任务。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

logger = logging.getLogger("mnr.ws_hub")


class WsHub:
    def __init__(
        self,
        *,
        queue_size: int = 256,
        drop_policy: str = "drop_oldest",
    ) -> None:
        self.queue_size = int(queue_size)
        self.drop_policy = drop_policy
        self._clients: dict[int, tuple[Any, asyncio.Queue[str], asyncio.Task]] = {}
        self._next_token = 1
        # M6 可观测性：真实丢弃计数（单调非减；客户端断开本身不算丢弃）
        self.dropped_messages = 0

    @property
    def client_count(self) -> int:
        return len(self._clients)

    @property
    def queue_capacity(self) -> int:
        """每个客户端队列容量（供 /api/runtime-status 使用）。"""
        return self.queue_size

    async def subscribe(self, websocket: Any) -> int:
        """登记客户端并启动 writer；返回 token。"""
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=self.queue_size)
        token = self._next_token
        self._next_token += 1
        writer = asyncio.create_task(self._writer(websocket, queue, token))
        self._clients[token] = (websocket, queue, writer)
        return token

    async def unsubscribe(self, token: int) -> None:
        entry = self._clients.pop(token, None)
        if entry is None:
            return
        _ws, queue, writer = entry
        if not writer.done():
            writer.cancel()
        try:
            await writer
        except (asyncio.CancelledError, Exception):
            pass

    def broadcast(self, payload: dict) -> int:
        """广播 JSON envelope；返回成功投递（进入队列）的客户端数。"""
        text = json.dumps(payload, ensure_ascii=False)
        notified = 0
        for token, (_ws, queue, _task) in list(self._clients.items()):
            if self._put(queue, text, token):
                notified += 1
        return notified

    def enqueue(self, token: int, payload: dict) -> bool:
        entry = self._clients.get(token)
        if entry is None:
            return False
        _ws, queue, _task = entry
        return self._put(queue, json.dumps(payload, ensure_ascii=False), token)

    # ---------- 内部 ----------

    def _put(self, queue: asyncio.Queue[str], text: str, token: int) -> bool:
        if queue.full():
            if self.drop_policy == "drop_new":
                self.dropped_messages += 1
                logger.warning("ws client %s queue full, dropping new message", token)
                return False
            # drop_oldest
            try:
                queue.get_nowait()
                self.dropped_messages += 1
            except asyncio.QueueEmpty:
                pass
            logger.warning("ws client %s queue full, dropped oldest message", token)
        try:
            queue.put_nowait(text)
            return True
        except asyncio.QueueFull:  # pragma: no cover - 极端竞态
            self.dropped_messages += 1
            return False

    async def _writer(
        self, websocket: Any, queue: asyncio.Queue[str], token: int
    ) -> None:
        try:
            while True:
                text = await queue.get()
                await websocket.send_text(text)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.info("ws client %s writer ended: %s", token, exc)
        finally:
            # writer 结束即认为客户端不可用，移除登记
            self._clients.pop(token, None)
