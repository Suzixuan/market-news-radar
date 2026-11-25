"""FinnhubQuoteProvider（M8.1 无 OpenD 行情）。

边界（`PROVIDER_DATA_CONTRACT.md` §3）：
- `GET {base}/quote?symbol=`，鉴权头 `X-Finnhub-Token`；
- REST 轮询形成异步行情流（默认 30s，可配置）；连接失败/整轮失败交由
  `QuotePipeline` 转 `unavailable/reconnecting` 并按既有退避重连（不换 mock、不伪造价格）；
- `c/pc/o/h/l` 缺失或 `<= 0` → 保留 `None`；`volume/turnover/market_session` 恒为 `null`/`UNKNOWN`；
- `t`（Unix 秒）→ `source_time_utc`；缺失则 `null`（由既有 `effective_time_utc` 回退到 observed）；
- **单 symbol 失败不清空其他 symbol 的最后有效状态**；429 进入冷却，不忙轮询。

离线测试：可注入 `httpx.AsyncClient`（`httpx.MockTransport`）与 sleeper。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timezone

from app.models.news import parse_unix_seconds
from app.models.quote import NormalizedQuote
from app.providers.base import QuoteProvider, QuoteProviderError
from app.providers.errors import (
    REASON_CREDENTIALS_MISSING,
    REASON_RATE_LIMITED,
    ProviderError,
)
from app.providers.http_common import make_async_client, request_json

logger = logging.getLogger("mnr.providers.finnhub_quote")

DEFAULT_BASE_URL = "https://api.finnhub.io/api/v1"
_QUOTE_PATH = "/quote"
DEFAULT_POLL_SECONDS = 30.0
DEFAULT_COOLDOWN_SECONDS = 60.0
DEFAULT_STALE_AFTER_SECONDS = 300.0


def quote_from_payload(symbol: str, payload: dict) -> NormalizedQuote | None:
    """Finnhub `/quote` 响应 → NormalizedQuote；无有效价格返回 None（不造值）。"""
    if not isinstance(payload, dict):
        return None

    def _positive(key: str) -> float | None:
        raw = payload.get(key)
        if raw is None or isinstance(raw, bool):
            return None
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        if value <= 0:
            return None
        return value

    last_price = _positive("c")
    if last_price is None:
        return None
    source_time = parse_unix_seconds(payload.get("t"))
    raw_time = payload.get("t")
    source_time_raw = None
    if raw_time is not None and str(raw_time).strip():
        source_time_raw = str(raw_time).strip()[:64]
    return NormalizedQuote(
        symbol=symbol.upper(),
        provider_code=f"US.{symbol.upper()}",
        provider="finnhub",
        last_price=last_price,
        prev_close=_positive("pc"),
        open_price=_positive("o"),
        high_price=_positive("h"),
        low_price=_positive("l"),
        volume=None,  # /quote 不提供成交量：保持 null，绝不写 0
        turnover=None,
        source_time_raw=source_time_raw,
        source_time_utc=source_time,
        observed_at_utc=datetime.now(timezone.utc),
        market_session="UNKNOWN",  # 无可靠 session 证据：不猜盘前/盘后
    )


class FinnhubQuoteProvider(QuoteProvider):
    name = "finnhub"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = 8.0,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
        response_max_bytes: int = 250_000,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        stale_after_seconds: float = DEFAULT_STALE_AFTER_SECONDS,
        limiter=None,
        client=None,
        sleeper: Callable[[float], Awaitable[None]] | None = None,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.timeout_seconds = float(timeout_seconds)
        self.poll_seconds = max(1.0, float(poll_seconds))
        self.response_max_bytes = int(response_max_bytes)
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.stale_after_seconds = max(0.0, float(stale_after_seconds))
        self.limiter = limiter
        self._client = client
        self._owns_client = False
        self._sleeper = sleeper or asyncio.sleep
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._monotonic = monotonic or (
            lambda: datetime.now(timezone.utc).timestamp()
        )
        self._symbols: list[str] = []
        self._closed = False
        self._cooldown_until = 0.0
        # 真实计数（供状态/日志，不含价格）
        self.rounds = 0
        self.quotes_yielded = 0
        self.symbol_errors = 0
        self.stale_quotes = 0
        self.rate_limited = 0
        self.last_error: str | None = None

    # ---------- 生命周期 ----------

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def connect(self) -> None:
        if not self.configured:
            raise QuoteProviderError(
                "Finnhub 凭证未配置（缺少 MNR_FINNHUB_API_KEY）",
                reason_code=REASON_CREDENTIALS_MISSING,
            )
        # 注意：不能在这里 close()，否则会丢弃注入的 client（测试/复用场景）。
        self._closed = False
        if self._client is None:
            self._client, self._owns_client = make_async_client(
                timeout_seconds=self.timeout_seconds
            )

    async def subscribe(self, symbols: list[str]) -> None:
        self._symbols = [s.strip().upper() for s in (symbols or []) if s and s.strip()]

    async def stream_quotes(self) -> AsyncIterator[NormalizedQuote]:
        if self._client is None:
            await self.connect()
        while not self._closed:
            self.rounds += 1
            first_error: ProviderError | None = None
            attempted = 0
            delivered = 0
            stale_symbols: list[str] = []
            for symbol in list(self._symbols):
                if self._closed:
                    return
                await self._wait_cooldown()
                attempted += 1
                try:
                    if self.limiter is not None:
                        await self.limiter.acquire()
                    payload = await request_json(
                        self._client,
                        "GET",
                        f"{self.base_url}{_QUOTE_PATH}",
                        provider="finnhub",
                        params={"symbol": symbol},
                        headers={"X-Finnhub-Token": self.api_key},
                        max_bytes=self.response_max_bytes,
                    )
                    quote = quote_from_payload(symbol, payload)
                except ProviderError as exc:
                    self.symbol_errors += 1
                    self.last_error = str(exc)[:500]
                    if exc.reason_code == REASON_RATE_LIMITED:
                        self.rate_limited += 1
                        self._cooldown_until = self._now_seconds() + (
                            exc.retry_after_seconds or self.cooldown_seconds
                        )
                    if first_error is None:
                        first_error = exc
                    logger.warning("finnhub quote %s 失败：%s", symbol, exc)
                    continue
                except Exception as exc:  # 单 symbol 隔离
                    self.symbol_errors += 1
                    self.last_error = f"{type(exc).__name__}: {exc}"[:500]
                    if first_error is None:
                        first_error = QuoteProviderError(
                            f"finnhub quote {symbol} 异常：{type(exc).__name__}"
                        )
                    logger.warning("finnhub quote %s 异常：%s", symbol, exc)
                    continue
                if quote is None:
                    # 无有效价格（例如无效 symbol）：不伪造、不清空快照
                    logger.info("finnhub quote %s 无有效价格，跳过", symbol)
                    continue
                if self._is_stale(quote):
                    self.stale_quotes += 1
                    stale_symbols.append(symbol)
                self.quotes_yielded += 1
                delivered += 1
                yield quote
            if stale_symbols:
                # One line per round instead of one per symbol (weekend data is all stale).
                logger.info("finnhub quote 本轮 stale %d 只：%s", len(stale_symbols),
                            ",".join(stale_symbols[:10]))
            if attempted > 0 and delivered == 0 and first_error is not None:
                # 整轮全部失败：如实抛错，由 QuotePipeline 转 unavailable/reconnecting
                raise first_error
            if self._closed:
                return
            await self._sleeper(self.poll_seconds)

    async def close(self) -> None:
        self._closed = True
        client, self._client = self._client, None
        owns, self._owns_client = self._owns_client, False
        if client is not None and owns:
            try:
                await client.aclose()
            except Exception as exc:  # pragma: no cover
                logger.warning("finnhub quote client close error: %s", exc)

    def stats(self) -> dict:
        """只读计数（无价格、无密钥），供状态与诊断使用。"""
        return {
            "rounds": self.rounds,
            "quotes_yielded": self.quotes_yielded,
            "symbol_errors": self.symbol_errors,
            "stale_quotes": self.stale_quotes,
            "rate_limited": self.rate_limited,
            "last_error": self.last_error,
        }

    # ---------- 内部 ----------

    def _now_seconds(self) -> float:
        return float(self._monotonic())

    async def _wait_cooldown(self) -> None:
        wait = self._cooldown_until - self._now_seconds()
        if wait > 0 and not self._closed:
            logger.info("finnhub quote 冷却中，等待 %.1fs", wait)
            await self._sleeper(wait)

    def _is_stale(self, quote: NormalizedQuote) -> bool:
        if quote.source_time_utc is None:
            return False
        age = (self._clock() - quote.source_time_utc).total_seconds()
        return age > self.stale_after_seconds


__all__ = ["FinnhubQuoteProvider", "quote_from_payload"]
