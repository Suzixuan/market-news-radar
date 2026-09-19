"""QuotePipeline 重连/状态测试（验收 6）。

- 连接失败 -> provider_status=unavailable；退避序列由注入 sleeper 验证（不真等）。
- 曾连接成功后断流 -> reconnecting。
- provider 失败不影响 /api/health。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from app.core.config import DetectionConfig, IntradayWindow
from app.core.time import utc_now
from app.models.quote import NormalizedQuote
from app.providers.base import QuoteProvider
from app.services.hub import WsHub
from app.services.pipeline import QuotePipeline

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
)


class _StopSim(Exception):
    """fake sleeper 用：停止重连循环的哨兵。"""


class AlwaysFailProvider(QuoteProvider):
    name = "failing"

    def __init__(self) -> None:
        self.close_calls = 0

    async def connect(self) -> None:
        raise ConnectionError("simulated OpenD unavailable")

    async def subscribe(self, symbols: list[str]) -> None:  # pragma: no cover
        raise ConnectionError("never reached")

    async def stream_quotes(self) -> AsyncIterator[NormalizedQuote]:  # pragma: no cover
        yield  # pragma: no cover
        return  # pragma: no cover

    async def close(self) -> None:
        self.close_calls += 1


class FlakyProvider(QuoteProvider):
    name = "flaky"

    def __init__(self) -> None:
        self._yielded = False
        self.close_calls = 0

    async def connect(self) -> None:
        return

    async def subscribe(self, symbols: list[str]) -> None:
        return

    async def stream_quotes(self) -> AsyncIterator[NormalizedQuote]:
        yield NormalizedQuote(
            symbol="LITE",
            provider_code="US.LITE",
            provider="mock",
            last_price=100.0,
            prev_close=100.0,
            open_price=100.0,
            source_time_utc=utc_now(),
            observed_at_utc=utc_now(),
            market_session="REGULAR",
        )
        raise ConnectionError("simulated stream drop")

    async def close(self) -> None:
        self.close_calls += 1


class EndStreamProvider(QuoteProvider):
    """连接成功但流立即正常结束（无异常）。"""

    name = "endstream"

    def __init__(self) -> None:
        self.close_calls = 0

    async def connect(self) -> None:
        return

    async def subscribe(self, symbols: list[str]) -> None:
        return

    async def stream_quotes(self) -> AsyncIterator[NormalizedQuote]:
        if False:  # 保证是 async generator；正常结束、无任何产出
            yield None  # pragma: no cover
        return  # 正常结束

    async def close(self) -> None:
        self.close_calls += 1


def _make_pipeline(provider: QuoteProvider, sleeper, statuses: list) -> QuotePipeline:
    return QuotePipeline(
        settings=None,  # type: ignore[arg-type]  # pipeline 不直接依赖 settings
        provider=provider,
        hub=WsHub(queue_size=8, drop_policy="drop_oldest"),
        watchlist_symbols=["LITE"],
        detection=CFG,
        db_path=":memory:",
        sleeper=sleeper,
        backoff_jitter=lambda base: base,
        on_status=lambda st: statuses.append(st.state),
    )


def test_connect_failure_sets_unavailable_and_backoff_sequence() -> None:
    recorded: list[float] = []
    statuses: list[str] = []

    class Recorder:
        def __init__(self, sink: list[float]) -> None:
            self.sink = sink

        async def __call__(self, delay: float) -> None:
            self.sink.append(delay)
            if len(self.sink) >= 5:
                raise _StopSim

    provider = AlwaysFailProvider()
    pipeline = _make_pipeline(provider, Recorder(recorded), statuses)

    async def scenario() -> None:
        try:
            await pipeline._run()
        except _StopSim:
            pass

    asyncio.run(scenario())
    # 退避：1, 2, 4, 8, 30（此后封顶 30）
    assert recorded == [1.0, 2.0, 4.0, 8.0, 30.0]
    assert "unavailable" in statuses
    assert pipeline.status.state == "unavailable"
    assert pipeline.status.reconnect_attempt >= 5
    assert "simulated OpenD unavailable" in (pipeline.status.last_error or "")
    # 每次失败都先安全关闭 provider，再退避重连
    assert provider.close_calls == 5


def test_stream_drop_after_connect_sets_reconnecting() -> None:
    recorded: list[float] = []
    statuses: list[str] = []

    class Recorder:
        def __init__(self, sink: list[float]) -> None:
            self.sink = sink

        async def __call__(self, delay: float) -> None:
            self.sink.append(delay)
            raise _StopSim  # 第一次退避就停

    provider = FlakyProvider()
    pipeline = _make_pipeline(provider, Recorder(recorded), statuses)

    async def scenario() -> None:
        try:
            await pipeline._run()
        except _StopSim:
            pass

    asyncio.run(scenario())
    assert "connected" in statuses
    assert "reconnecting" in statuses
    assert recorded == [1.0]
    assert pipeline.status.last_error and "stream drop" in pipeline.status.last_error
    # 流异常中断后先关闭 provider 再退避
    assert provider.close_calls == 1


def test_stream_normal_end_closes_provider_then_reconnects() -> None:
    recorded: list[float] = []
    statuses: list[str] = []

    class Recorder:
        def __init__(self, sink: list[float]) -> None:
            self.sink = sink

        async def __call__(self, delay: float) -> None:
            self.sink.append(delay)
            raise _StopSim  # 第一次退避就停

    provider = EndStreamProvider()
    pipeline = _make_pipeline(provider, Recorder(recorded), statuses)

    async def scenario() -> None:
        try:
            await pipeline._run()
        except _StopSim:
            pass

    asyncio.run(scenario())
    # 流正常意外结束（无异常）也视为断线：先 close，再退避重连
    assert "connected" in statuses
    assert "reconnecting" in statuses
    assert recorded == [1.0]
    assert provider.close_calls == 1
    assert "quote stream ended" in (pipeline.status.last_error or "")


def test_failing_provider_health_still_ok() -> None:
    from fastapi.testclient import TestClient

    from app.core.config import Settings
    from app.main import create_app

    application = create_app(Settings(mock_scenario="quiet"), provider=AlwaysFailProvider())
    with TestClient(application) as client:
        deadline = 40
        state = None
        for _ in range(deadline):
            body = client.get("/api/provider-status").json()
            state = body["provider_status"]["state"]
            if state in ("unavailable", "reconnecting"):
                break
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert state in ("unavailable", "reconnecting")
        status_body = client.get("/api/provider-status").json()
        assert status_body["provider_status"]["provider"] == "failing"
