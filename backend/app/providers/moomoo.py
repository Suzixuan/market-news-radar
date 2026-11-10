"""MoomooQuoteProvider（Phase 1 可选真实适配器）。

- 使用官方 `moomoo-api` 包（本机已验证 10.10.7008，导入名 `moomoo`，非 `futu`）。
- OpenD 默认 127.0.0.1:11111；只订阅 watchlist 的 SubType.QUOTE push，不轮询。
- SDK 回调线程与 asyncio 之间用有界队列桥接；溢出在 event loop 内安全处理
  （drop-new + warning），不产生未捕获异常、不无限吃内存。
- 连接/订阅/流失败由上层 QuotePipeline 先 close 再退避重连；
  connect() 与 close() 幂等，不泄漏 SDK context/线程。
- 本文件不写任何账号、密码、Token。

回调契约（moomoo-api 10.10.7008 实测）：
    StockQuoteHandlerBase.on_recv_rsp(self, rsp_pb)
    -> super() 内部 parse_rsp_pb 后返回 (RET_OK, DataFrame) / (ret_code, content)
    DataFrame 列含 data_date / data_time（分开）；部分接口另有完整 update_time。
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

from app.core.time import parse_ny_naive, utc_now
from app.models.quote import NormalizedQuote
from app.providers.base import QuoteProvider

logger = logging.getLogger("mnr.providers.moomoo")

try:  # 可选依赖：未安装时 MoomooQuoteProvider 不可用（显式报错）
    import moomoo as _moomoo  # type: ignore
    from moomoo import (  # type: ignore
        OpenQuoteContext,
        RET_OK,
        StockQuoteHandlerBase,
        SubType,
    )

    _SDK_IMPORT_ERROR: str | None = None
except Exception as exc:  # pragma: no cover - 取决于本机是否安装
    _SDK_IMPORT_ERROR = f"moomoo-api 未安装或导入失败: {exc}"
    OpenQuoteContext = None  # type: ignore
    RET_OK = None  # type: ignore
    StockQuoteHandlerBase = object  # type: ignore
    SubType = None  # type: ignore

_MAX_QUEUE = 1024

_NON_FINITE = (math.inf, -math.inf, math.nan)


class _QuotePushHandler(StockQuoteHandlerBase):  # type: ignore[misc, valid-type]
    """SDK 回调线程 → asyncio 有界队列桥接。

    覆写签名必须与父类一致：on_recv_rsp(self, rsp_pb)。
    成功投递后仍返回父类 (ret_code, data) 契约。
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue) -> None:
        super().__init__()
        self._loop = loop
        self._queue = queue

    def on_recv_rsp(self, rsp_pb: Any) -> Any:
        try:
            result = super().on_recv_rsp(rsp_pb)
        except Exception as exc:
            # 父类解析失败：不吞契约也不伪造投递
            logger.warning("moomoo quote push parse failed: %s", exc)
            raise
        if not isinstance(result, tuple) or len(result) < 2:
            logger.warning("moomoo quote push unexpected return shape")
            return result
        ret_code, data = result[0], result[1]
        if ret_code != RET_OK:
            return result
        self._push_rows(data)
        return result

    # ---------- 队列投递 ----------

    def _push_rows(self, data: Any) -> None:
        for row in _iter_rows(data):
            # 调度 loop 内 helper：QueueFull 在 loop 内捕获，不会成为未捕获异常
            try:
                self._loop.call_soon_threadsafe(self._enqueue, row)
            except RuntimeError:
                return  # event loop 已关闭：安全退出

    def _enqueue(self, row: dict) -> None:
        try:
            self._queue.put_nowait(row)
        except asyncio.QueueFull:
            # 本 provider 溢出策略固定为 drop-new + warning
            logger.warning("moomoo push queue full, dropping new quote row")
        except RuntimeError:
            pass  # 队列已关闭等竞态


def _iter_rows(data: Any) -> list[dict]:
    """把 SDK 返回（DataFrame / list）规整为 dict 行；无法解析返回空列表。"""
    if data is None:
        return []
    if hasattr(data, "to_dict"):
        try:
            return [r for r in data.to_dict(orient="records")]
        except Exception:  # pragma: no cover
            return []
    if isinstance(data, list):
        rows: list[dict] = []
        for item in data:
            if isinstance(item, dict):
                rows.append(item)
            else:
                rows.append(_tuple_row(item))
        return rows
    return []


def _tuple_row(item: Any) -> dict:
    """把命名元组/普通元组转 dict；无法识别返回空 dict（调用方会 warning）。"""
    if hasattr(item, "_asdict"):
        try:
            return dict(item._asdict())
        except Exception:
            pass
    return {}


class MoomooQuoteProvider(QuoteProvider):
    name = "moomoo"

    def __init__(self, host: str = "127.0.0.1", port: int = 11111) -> None:
        self.host = host
        self.port = int(port)
        self._ctx: Any = None
        self._queue: asyncio.Queue | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closed = False

    # ---------- QuoteProvider ----------

    async def connect(self) -> None:
        if _SDK_IMPORT_ERROR:
            raise RuntimeError(_SDK_IMPORT_ERROR)
        # 幂等：先关闭任何现存 context，避免替换时泄漏 SDK context/线程
        await self.close()
        self._closed = False
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=_MAX_QUEUE)

        def _open() -> Any:
            # 同步 SDK 构造函数放到线程，避免阻塞事件循环
            return OpenQuoteContext(host=self.host, port=self.port)

        ctx = await asyncio.to_thread(_open)
        self._ctx = ctx
        try:
            handler = _QuotePushHandler(self._loop, self._queue)
            ctx.set_handler(handler)
        except Exception:
            # set_handler 失败：立即关闭刚创建 context，不泄漏
            await self.close()
            raise

    async def subscribe(self, symbols: list[str]) -> None:
        if self._ctx is None:
            raise RuntimeError("MoomooQuoteProvider 未连接")
        codes = [f"US.{s}" for s in symbols]

        def _sub() -> tuple[int, str | None]:
            return self._ctx.subscribe(codes, [SubType.QUOTE], subscribe_push=True)

        ret, err = await asyncio.to_thread(_sub)
        if ret != RET_OK:
            raise ConnectionError(
                f"moomoo subscribe 失败: {err} (可能权限不足或 OpenD 未就绪)"
            )

    async def stream_quotes(self) -> AsyncIterator[NormalizedQuote]:
        if self._queue is None:
            raise RuntimeError("MoomooQuoteProvider 未连接")
        while not self._closed:
            row = await self._queue.get()
            quote = _normalize_row(row, observed=utc_now())
            if quote is None:
                continue
            yield quote

    async def close(self) -> None:
        """幂等关闭：重复调用安全；单次关闭失败只记录 warning。"""
        self._closed = True
        ctx, self._ctx = self._ctx, None
        self._queue = None
        if ctx is not None:
            try:
                await asyncio.to_thread(ctx.close)
            except Exception as exc:  # pragma: no cover - 关闭路径防御
                logger.warning("moomoo close error: %s", exc)


# ---------- 纯数据规整（可独立单测） ----------


def _clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if text in ("", "nan", "None"):
        return None
    return text


def _opt_number(value: Any) -> float | None:
    """可选数值：None/空/N/A/--/NaN/Infinity/不可转换/负数 -> None，不抛异常。"""
    text = _clean_str(value)
    if text is None:
        return None
    lowered = text.lower()
    if lowered in ("n/a", "na", "--", "-", "null", "none"):
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if number in _NON_FINITE or number != number:  # NaN / ±Infinity
        return None
    if number < 0:
        return None
    return number


def _finite_positive(value: Any) -> float | None:
    """价格类：必须为有限正数；无效返回 None（last_price 由调用方判行丢弃）。"""
    text = _clean_str(value)
    if text is None:
        return None
    lowered = text.lower()
    if lowered in ("n/a", "na", "--", "-", "null", "none"):
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if number in _NON_FINITE or number != number:
        return None
    if number <= 0:
        return None
    return number


def _merge_source_time(row: dict) -> str | None:
    """优先完整 update_time；否则合并 data_date + data_time；无可靠日期返回 None。"""
    update_time = _clean_str(row.get("update_time"))
    if update_time is not None and ":" in update_time and "-" in update_time:
        return update_time
    date_part = _clean_str(row.get("data_date"))
    time_part = _clean_str(row.get("data_time"))
    if date_part and time_part:
        return f"{date_part} {time_part}"
    # 有 time 无 date（或反之）：日期不可靠，不猜
    return None


def _pick(row: dict, *names: str) -> Any:
    lowered = {str(k).lower(): v for k, v in row.items()}
    for name in names:
        if name in lowered:
            return lowered[name]
    return None


def _normalize_row(row: dict, observed: datetime) -> NormalizedQuote | None:
    """把 moomoo push 行规整为 NormalizedQuote；无效则返回 None（调用方跳过）。"""
    code = _pick(row, "code", "stock_code")
    if not isinstance(code, str) or "." not in code:
        logger.warning("moomoo row missing code, skip")
        return None
    provider_code = code
    symbol = code.split(".", 1)[1]

    last_price = _finite_positive(_pick(row, "last_price", "current_price", "price"))
    if last_price is None:
        logger.warning("moomoo row invalid last_price, skip: %s", code)
        return None
    prev_close = _finite_positive(_pick(row, "prev_close_price", "prev_close"))
    open_price = _finite_positive(_pick(row, "open_price", "open"))
    high_price = _finite_positive(_pick(row, "high_price", "high"))
    low_price = _finite_positive(_pick(row, "low_price", "low"))
    volume = _opt_number(_pick(row, "volume"))
    turnover = _opt_number(_pick(row, "turnover"))

    source_raw = _merge_source_time(row)
    source_utc = parse_ny_naive(source_raw) if source_raw else None

    session_raw = _pick(row, "market_session", "session")
    session = str(session_raw).upper() if session_raw else "UNKNOWN"
    if session not in ("PRE", "REGULAR", "AFTER", "OVERNIGHT", "UNKNOWN"):
        session = "UNKNOWN"

    try:
        return NormalizedQuote(
            symbol=symbol,
            provider_code=provider_code,
            provider="moomoo",
            last_price=last_price,
            prev_close=prev_close,
            open_price=open_price,
            high_price=high_price,
            low_price=low_price,
            volume=volume,
            turnover=turnover,
            source_time_raw=source_raw,
            source_time_utc=source_utc,
            observed_at_utc=observed,
            market_session=session,
        )
    except ValueError as exc:  # 契约校验失败（如非正价格）
        logger.warning("moomoo normalized quote invalid: %s", exc)
        return None
