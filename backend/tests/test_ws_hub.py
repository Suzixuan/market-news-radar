"""WS 广播中枢测试（验收 7）。

- 有界队列 + drop_oldest / drop_new 策略定向测试；
- 多客户端广播、单客户端断开不影响其他客户端；
- 慢客户端有界，不阻塞快客户端。
"""

from __future__ import annotations

import asyncio

from app.services.hub import WsHub


class _FakeWs:
    """writer 消费极快的假客户端。"""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(text)


def _count(ws) -> int:
    return len(ws.sent) if isinstance(ws.sent, list) else ws.sent


async def _drain(ws, expect: int, timeout: float = 2.0) -> None:
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    while _count(ws) < expect:
        if loop.time() > deadline:
            raise AssertionError(
                f"timeout waiting {expect} messages, got {_count(ws)}"
            )
        await asyncio.sleep(0.005)


def test_drop_oldest_policy() -> None:
    async def scenario() -> None:
        hub = WsHub(queue_size=2, drop_policy="drop_oldest")
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=2)
        assert hub._put(q, "m1", 1)
        assert hub._put(q, "m2", 1)
        assert hub._put(q, "m3", 1)  # 满：丢弃最旧 m1
        assert q.qsize() == 2
        assert q.get_nowait() == "m2"
        assert q.get_nowait() == "m3"

    asyncio.run(scenario())


def test_drop_new_policy() -> None:
    async def scenario() -> None:
        hub = WsHub(queue_size=2, drop_policy="drop_new")
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=2)
        hub._put(q, "m1", 1)
        hub._put(q, "m2", 1)
        assert hub._put(q, "m3", 1) is False  # 满：丢弃新消息
        assert q.qsize() == 2
        assert q.get_nowait() == "m1"
        assert q.get_nowait() == "m2"

    asyncio.run(scenario())


def test_multi_client_broadcast_and_disconnect_isolation() -> None:
    async def scenario() -> None:
        hub = WsHub(queue_size=32, drop_policy="drop_oldest")
        ws_a, ws_b = _FakeWs(), _FakeWs()
        token_a = await hub.subscribe(ws_a)
        token_b = await hub.subscribe(ws_b)

        hub.broadcast({"type": "quote", "data": {"n": 1}})
        await _drain(ws_a, 1)
        await _drain(ws_b, 1)
        assert ws_a.sent[0] and ws_b.sent[0]

        # 断开 A，不影响 B
        await hub.unsubscribe(token_a)
        hub.broadcast({"type": "move_event", "data": {"n": 2}})
        await _drain(ws_b, 2)
        await asyncio.sleep(0.02)
        assert len(ws_a.sent) == 1  # A 不再收到
        assert len(ws_b.sent) == 2
        assert hub.client_count == 1

        await hub.unsubscribe(token_b)

    asyncio.run(scenario())


def test_slow_client_does_not_block_fast_client() -> None:
    class _SlowWs:
        def __init__(self) -> None:
            self.sent = 0

        async def send_text(self, text: str) -> None:
            self.sent += 1
            await asyncio.sleep(0.02)  # 慢客户端

    class _FastWs:
        def __init__(self) -> None:
            self.sent = 0

        async def send_text(self, text: str) -> None:
            self.sent += 1

    async def scenario() -> None:
        hub = WsHub(queue_size=4, drop_policy="drop_oldest")
        slow, fast = _SlowWs(), _FastWs()
        await hub.subscribe(slow)
        await hub.subscribe(fast)
        for i in range(10):
            hub.broadcast({"type": "quote", "data": {"n": i}})
            await asyncio.sleep(0)  # 让 writer 有机会消费
        await _drain(fast, 10)
        # 慢客户端因队列有界被丢弃，不拖垮快客户端
        assert fast.sent == 10
        assert slow.sent < 10

    asyncio.run(scenario())
