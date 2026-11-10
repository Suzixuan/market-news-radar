"""MoomooQuoteProvider 定向回归（D_REPAIR_M1_1 复现 1–5）。

策略：把 SDK 模块属性替换为 fake 后 reload provider 模块，从而在无 OpenD/网络下
验证 callback 单参数签名、父类契约、队列溢出、context 关闭语义；
纯数据规整函数（时间合并/数值防御/整行校验）直接单测。
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import types
from datetime import datetime, timezone

import pytest

import app.providers.moomoo as provider_mod

RET_OK_FAKE = 0


class FakeHandlerBase:
    """模拟 StockQuoteHandlerBase.on_recv_rsp(self, rsp_pb) -> (ret, data)。"""

    def on_recv_rsp(self, rsp_pb):
        return RET_OK_FAKE, getattr(rsp_pb, "rows", None)


class FakeRsp:
    def __init__(self, rows):
        self.rows = rows


class FakeCtx:
    instances: list["FakeCtx"] = []
    class_var_set_handler_fail = False
    class_var_subscribe_ok = True

    def __init__(self, host="127.0.0.1", port=11111):
        self.host = host
        self.port = port
        self.closed = False
        self.set_handler_called = False
        self.subscribed_codes = None
        FakeCtx.instances.append(self)

    def set_handler(self, handler):
        self.set_handler_called = True
        if FakeCtx.class_var_set_handler_fail:
            raise RuntimeError("set_handler boom")
        self.handler = handler

    def subscribe(self, codes, subtypes, subscribe_push=False):
        self.subscribed_codes = codes
        if FakeCtx.class_var_subscribe_ok:
            return RET_OK_FAKE, None
        return 99, "permission denied"

    def close(self):
        self.closed = True


@pytest.fixture
def fake_mod():
    """把 provider 模块 reload 到 fake SDK 上；测试后恢复真实 SDK 绑定。"""
    import moomoo as real_sdk

    saved = {
        name: getattr(real_sdk, name)
        for name in ("OpenQuoteContext", "RET_OK", "StockQuoteHandlerBase", "SubType")
    }
    real_sdk.OpenQuoteContext = FakeCtx
    real_sdk.RET_OK = RET_OK_FAKE
    real_sdk.StockQuoteHandlerBase = FakeHandlerBase
    real_sdk.SubType = types.SimpleNamespace(QUOTE="QUOTE")
    FakeCtx.instances = []
    FakeCtx.class_var_set_handler_fail = False
    FakeCtx.class_var_subscribe_ok = True

    mod = importlib.reload(provider_mod)
    yield mod

    for name, value in saved.items():
        setattr(real_sdk, name, value)
    importlib.reload(provider_mod)  # 恢复 provider 对真实 SDK 的绑定


def _row(code: str = "US.NVDA", price: float = 100.0, **extra) -> dict:
    base = {
        "code": code,
        "last_price": price,
        "data_date": "2026-09-09",
        "data_time": "10:00:00",
        "prev_close_price": 100.0,
        "open_price": 100.0,
        "high_price": 100.5,
        "low_price": 99.5,
        "volume": 1000,
        "turnover": 100000.0,
    }
    base.update(extra)
    return base


# ---------- 复现 1：callback 单参数签名 + 父类契约 ----------


def test_handler_signature_is_single_rsp_pb(fake_mod) -> None:
    params = list(inspect.signature(fake_mod._QuotePushHandler.on_recv_rsp).parameters)
    assert params == ["self", "rsp_pb"]


def test_handler_returns_parent_contract_and_delivers(fake_mod) -> None:
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        errors: list[dict] = []
        loop.set_exception_handler(lambda _l, ctx: errors.append(ctx))
        queue: asyncio.Queue = asyncio.Queue(maxsize=8)
        handler = fake_mod._QuotePushHandler(loop, queue)
        rows = [_row()]
        result = handler.on_recv_rsp(FakeRsp(rows))
        await asyncio.sleep(0)  # 让 call_soon_threadsafe 的入队回调执行
        assert result == (RET_OK_FAKE, rows)
        assert queue.qsize() == 1
        assert errors == []

    asyncio.run(scenario())


# ---------- 复现 4：满队列 drop-new + warning，无未捕获异常 ----------


def test_queue_overflow_drops_new_and_no_uncaught(fake_mod, caplog) -> None:
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        errors: list[dict] = []
        loop.set_exception_handler(lambda _l, ctx: errors.append(ctx))
        queue: asyncio.Queue = asyncio.Queue(maxsize=2)
        handler = fake_mod._QuotePushHandler(loop, queue)
        handler.on_recv_rsp(FakeRsp([_row("US.NVDA")]))
        await asyncio.sleep(0)
        # 队列已 1 条；再推 2 条 → 第二条触发满队列（drop-new）
        with caplog.at_level(logging.WARNING, logger="mnr.providers.moomoo"):
            handler.on_recv_rsp(FakeRsp([_row("US.AAPL"), _row("US.MSFT")]))
            await asyncio.sleep(0.05)
        assert queue.qsize() == 2
        first = queue.get_nowait()
        second = queue.get_nowait()
        assert first["code"] == "US.NVDA"
        assert second["code"] == "US.AAPL"  # MSFT 被丢弃（drop-new）
        assert errors == []  # event loop 未捕获异常为 0
        assert any("dropping new" in r.message for r in caplog.records)

    asyncio.run(scenario())


# ---------- 复现 2：data_date + data_time 合并转 UTC ----------


def test_source_time_merge_and_ny_to_utc() -> None:
    row = _row()
    raw = provider_mod._merge_source_time(row)
    assert raw == "2026-09-09 10:00:00"
    quote = provider_mod._normalize_row(row, observed=datetime(2026, 9, 9, 12, 0, tzinfo=timezone.utc))
    assert quote is not None
    assert quote.source_time_raw == "2026-09-09 10:00:00"
    assert quote.source_time_utc.isoformat() == "2026-09-09T14:00:00+00:00"


def test_source_time_prefers_update_time() -> None:
    row = _row(update_time="2026-09-09 09:31:05")
    raw = provider_mod._merge_source_time(row)
    assert raw == "2026-09-09 09:31:05"


def test_source_time_missing_date_does_not_guess() -> None:
    assert provider_mod._merge_source_time({"data_time": "10:00:00"}) is None
    assert provider_mod._merge_source_time({"data_date": "2026-09-09"}) is None
    assert provider_mod._merge_source_time({}) is None


# ---------- 复现 3：N/A/NaN/Infinity/负数数值防御 ----------


def test_optional_numbers_are_null_safe() -> None:
    opt = provider_mod._opt_number
    for bad in (None, "", "N/A", "n/a", "--", "-", float("nan"), float("inf"), float("-inf"), "abc", "-5", -3):
        assert opt(bad) is None, f"{bad!r} should map to None"
    assert opt(0) == 0.0
    assert opt("1234.5") == 1234.5


def test_normalize_row_handles_na_volume_and_turnover() -> None:
    row = _row(volume="N/A", turnover="--")
    quote = provider_mod._normalize_row(row, observed=datetime(2026, 9, 9, 12, 0, tzinfo=timezone.utc))
    assert quote is not None
    assert quote.volume is None
    assert quote.turnover is None


def test_normalize_row_rejects_invalid_last_price() -> None:
    observed = datetime(2026, 9, 9, 12, 0, tzinfo=timezone.utc)
    assert provider_mod._normalize_row(_row(price="N/A"), observed) is None
    assert provider_mod._normalize_row(_row(price=0), observed) is None
    assert provider_mod._normalize_row(_row(price=float("nan")), observed) is None
    assert provider_mod._normalize_row(_row(price=float("inf")), observed) is None


def test_normalize_row_rejects_non_finite_prices() -> None:
    observed = datetime(2026, 9, 9, 12, 0, tzinfo=timezone.utc)
    row = _row(prev_close_price=float("nan"), open_price=float("inf"), high_price="N/A")
    quote = provider_mod._normalize_row(row, observed)
    assert quote is not None  # last_price 有效则整行保留
    assert quote.prev_close is None
    assert quote.open_price is None
    assert quote.high_price is None


# ---------- 复现 5：connect/close 的 context 生命周期 ----------


def test_connect_replaces_and_closes_old_context(fake_mod) -> None:
    async def scenario() -> None:
        p = fake_mod.MoomooQuoteProvider(host="h", port=1)
        await p.connect()
        first = FakeCtx.instances[-1]
        assert not first.closed
        assert first.set_handler_called
        await p.connect()  # 第二次 connect 必须先关闭第一个
        second = FakeCtx.instances[-1]
        assert first.closed is True
        assert not second.closed
        await p.close()
        assert second.closed is True
        await p.close()  # 重复 close 安全
        assert FakeCtx.instances[0].closed and FakeCtx.instances[1].closed

    asyncio.run(scenario())


def test_set_handler_failure_closes_context(fake_mod) -> None:
    async def scenario() -> None:
        FakeCtx.class_var_set_handler_fail = True
        p = fake_mod.MoomooQuoteProvider(host="h", port=1)
        with pytest.raises(RuntimeError, match="set_handler boom"):
            await p.connect()
        assert FakeCtx.instances and FakeCtx.instances[-1].closed

    asyncio.run(scenario())


def test_subscribe_failure_leaves_context_until_pipeline_close(fake_mod) -> None:
    """订阅失败时 provider 自身不吞错；由 pipeline 负责 close（见 pipeline 测试）。"""
    async def scenario() -> None:
        FakeCtx.class_var_subscribe_ok = False
        p = fake_mod.MoomooQuoteProvider(host="h", port=1)
        await p.connect()
        with pytest.raises(ConnectionError, match="subscribe 失败"):
            await p.subscribe(["LITE"])
        await p.close()
        assert FakeCtx.instances[-1].closed

    asyncio.run(scenario())
