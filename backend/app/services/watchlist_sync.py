"""WatchlistNewsSyncService（M8.1）：不依赖 MoveEvent 的自选股新闻同步。

职责（只做这些）：
1. 读取当前 watchlist；
2. 按 Provider 策略构造**有界**查询（Alpaca 多 symbol 主源、Finnhub 逐 symbol 轮转补充）；
3. 小幅 overlap lookback + 有限分页，防漏页；
4. 复用 `NewsDeduper` 与既有 `upsert_news_items` 幂等写入（另加 canonical URL 只读防重）；
5. 更新 provider-specific 状态与 `last_success_at_utc`（**只在真实成功时**）；
6. 单 Provider 失败不影响 quote/flash/API/另一新闻源；
7. shutdown 取消任务并关闭自己持有的资源，无残留线程/进程；
8. Incident/MoveEvent 只通过 `request_priority()` / `refresh_symbols_now()` 触发**有界**优先刷新，
   遵守同一 limiter、cooldown 与去重，不绕过周期服务另开不受控路径。

不修改 MoveDetector / Incident 聚合 / Catalyst 判断 / News Ranking。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone

from app.core.config import NewsConfig
from app.core.time import utc_now
from app.db.database import (
    list_news_identity_matches,
    list_news_items_by_ids,
    news_coverage_by_symbols,
    upsert_news_items,
)
from app.models.news import NewsItem, canonical_url, merge_news_relations
from app.providers.errors import ProviderError
from app.providers.news_base import NewsProviderError, SymbolNewsProvider
from app.services.news_deduper import NewsDeduper
from app.services.provider_status import (
    ROLE_NEWS_PRIMARY,
    ROLE_NEWS_SUPPLEMENT,
    ProviderStatusRegistry,
)

logger = logging.getLogger("mnr.watchlist_sync")

SESSION_REGULAR = "REGULAR"
SESSION_PREPOST = ("PRE", "AFTER", "OVERNIGHT")


def pick_interval(
    *,
    regular: float,
    prepost: float,
    closed: float,
    session: str | None,
) -> tuple[float, str]:
    """按 session 选择周期；无法判定（UNKNOWN/None）时使用**常规档单保守值**。

    返回 `(interval_seconds, session_label)`。项目当前没有可靠交易日历，
    因此现实总是走 `UNKNOWN` 分支（见 `API_LIMITATIONS.md`）。
    """
    label = (session or "UNKNOWN").strip().upper()
    if label in SESSION_PREPOST:
        return float(prepost), label
    if label == SESSION_REGULAR:
        return float(regular), label
    if label in ("CLOSED", "HOLIDAY"):
        return float(closed), label
    return float(regular), "UNKNOWN"


class WatchlistNewsSyncService:
    def __init__(
        self,
        *,
        config: NewsConfig,
        mode: str,
        primary: object | None,
        supplement: object | None,
        watchlist_symbols: list[str],
        db_path,
        registry: ProviderStatusRegistry,
        deduper: NewsDeduper | None = None,
        hub=None,
        session_resolver: Callable[[], str] | None = None,
        clock: Callable[[], datetime] | None = None,
        sleeper: Callable[[float], Awaitable[None]] | None = None,
        monotonic: Callable[[], float] | None = None,
        random_fn: Callable[[], float] | None = None,
        provider_timeout_seconds: float | None = None,
    ) -> None:
        self.config = config
        self.mode = mode
        self.db_path = db_path
        self.registry = registry
        self.deduper = deduper or NewsDeduper(config.dedup_similarity)
        self.hub = hub
        self._clock = clock or utc_now
        self._sleeper = sleeper or asyncio.sleep
        self._monotonic = monotonic or (lambda: datetime.now(timezone.utc).timestamp())
        self._random = random_fn or __import__("random").random
        self.session_resolver = session_resolver or (lambda: "UNKNOWN")
        self.provider_timeout_seconds = float(
            provider_timeout_seconds or config.provider_timeout_seconds
        )

        self.primary = primary if isinstance(primary, SymbolNewsProvider) else None
        self.supplement = supplement if isinstance(supplement, SymbolNewsProvider) else None
        self._symbols = _normalize_symbols(watchlist_symbols)
        self._rotation_index = 0
        self._coverage_last_checked: dict[str, datetime] = {}
        self._coverage_last_attempted: dict[str, datetime] = {}
        self._coverage_errors: list[Exception] = []
        self._startup_backfill_pending = True
        self._primary_synced_until: datetime | None = None
        self._coverage_queries: list[dict] = []

        self._priority_symbols: list[str] = []
        self._priority_last: dict[str, datetime] = {}
        self._priority_skipped = 0
        self._priority_refreshes = 0
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._sync_lock = asyncio.Lock()

        self._failures: dict[str, int] = {}
        self._next_retry_at: dict[str, float] = {}
        self.rounds = 0
        self.written_total = 0
        self.last_round_at_utc: datetime | None = None
        self.last_error: str | None = None
        self.last_session = "UNKNOWN"

    # ---------- 生命周期 ----------

    @property
    def enabled(self) -> bool:
        return bool(self.config.watchlist_sync_enabled) and (
            self.primary is not None or self.supplement is not None
        )

    async def start(self) -> None:
        if not self.enabled:
            logger.info(
                "watchlist news sync disabled (mode=%s primary=%s supplement=%s)",
                self.mode,
                self.primary.name if self.primary else "none",
                self.supplement.name if self.supplement else "none",
            )
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="watchlist-news-sync")
        logger.info(
            "watchlist news sync started (mode=%s primary=%s supplement=%s symbols=%s)",
            self.mode,
            self.primary.name if self.primary else "none",
            self.supplement.name if self.supplement else "none",
            len(self._symbols),
        )

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        for provider in (self.primary, self.supplement):
            if provider is None:
                continue
            try:
                await provider.close()
            except Exception as exc:  # 单个关闭失败不阻止其余
                logger.warning("news sync provider close error (ignored): %s", exc)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def set_symbols(self, symbols: list[str]) -> None:
        self._symbols = _normalize_symbols(symbols)

    # ---------- 主循环 ----------

    async def _run(self) -> None:
        # 启动即做一轮（不等待第一个周期），失败只记录状态
        while not self._stop.is_set():
            started = self._monotonic()
            pending = self.consume_priority_symbols()
            try:
                # 优先刷新只覆盖相关 symbol；退避中的 provider 仍按 backoff 跳过（不绕过限流纪律）
                await self.sync_once(force_symbols=pending or None)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 任何未预期异常都不得终止服务
                self.last_error = f"{type(exc).__name__}: {exc}"[:500]
                logger.warning("watchlist sync round failed: %s", exc, exc_info=True)
            if self._stop.is_set():
                return
            interval = self._next_interval()
            timeout = max(1.0, interval - (self._monotonic() - started))
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=timeout)
                self._wake.clear()
                if self._stop.is_set():
                    return
                logger.info("watchlist sync woken by priority refresh request")
            except asyncio.TimeoutError:
                continue

    def _next_interval(self) -> float:
        session = self._session()
        primary_interval, label = pick_interval(
            regular=float(self.config.alpaca_interval_seconds),
            prepost=float(self.config.alpaca_prepost_interval_seconds),
            closed=float(self.config.alpaca_closed_interval_seconds),
            session=session,
        )
        self.last_session = label
        if self.supplement is not None:
            supplement_interval, _ = pick_interval(
                regular=float(self.config.finnhub_news_interval_seconds),
                prepost=float(self.config.finnhub_news_prepost_interval_seconds),
                closed=float(self.config.finnhub_news_closed_interval_seconds),
                session=session,
            )
            primary_interval = min(primary_interval, supplement_interval)
        return self._jitter(primary_interval)

    def _session(self) -> str:
        try:
            return str(self.session_resolver() or "UNKNOWN")
        except Exception:  # 判定失败不猜：退回 UNKNOWN
            return "UNKNOWN"

    def _jitter(self, seconds: float) -> float:
        ratio = float(self.config.jitter_ratio)
        if ratio <= 0:
            return max(1.0, seconds)
        # uniform(1-ratio, 1+ratio)
        factor = 1.0 + (self._random() * 2.0 - 1.0) * ratio
        return max(1.0, seconds * factor)

    # ---------- 一轮同步 ----------

    async def sync_once(
        self,
        *,
        force_symbols: list[str] | None = None,
        forced: bool = False,
    ) -> dict:
        """执行一轮同步；返回真实计数与各 role 结果（不抛异常给调用方）。"""
        result: dict = {
            "primary": None,
            "supplement": None,
            "written": 0,
            "fetched": 0,
            "skipped_duplicates": 0,
        }
        if not self.enabled:
            return result
        symbols = self._symbols if not force_symbols else _normalize_symbols(force_symbols)
        async with self._sync_lock:
            self.rounds += 1
            self.last_round_at_utc = self._clock()
            if self.primary is not None:
                result["primary"] = await self._sync_role(
                    role=ROLE_NEWS_PRIMARY,
                    provider=self.primary,
                    symbols=symbols,
                    forced=forced,
                )
            if self.supplement is not None:
                selected = (
                    symbols
                    if force_symbols
                    else self._fair_coverage_symbols(symbols)
                )
                result["supplement"] = await self._sync_role(
                    role=ROLE_NEWS_SUPPLEMENT,
                    provider=self.supplement,
                    symbols=selected,
                    forced=forced,
                )
            for key in ("primary", "supplement"):
                outcome = result[key]
                if outcome:
                    result["written"] += outcome["written"]
                    result["fetched"] += outcome["fetched"]
                    result["skipped_duplicates"] += outcome["skipped_duplicates"]
            if result["written"] > 0:
                self.written_total += int(result["written"])
                self._broadcast(result["written"])
            return result

    async def _sync_role(
        self,
        *,
        role: str,
        provider,
        symbols: list[str],
        forced: bool,
    ) -> dict:
        if not symbols:
            return {"role": role, "provider": provider.name, "status": "empty", "written": 0,
                    "fetched": 0, "skipped_duplicates": 0}
        if not getattr(provider, "configured", True):
            # 缺凭证：不发起任何请求，状态保持 credentials_missing（登记时已写入）
            self.registry.mark_skipped(role, reason="凭证未配置")
            return {"role": role, "provider": provider.name, "status": "credentials_missing",
                    "written": 0, "fetched": 0, "skipped_duplicates": 0}
        now_mono = self._monotonic()
        retry_at = self._next_retry_at.get(role, 0.0)
        if not forced and retry_at > now_mono:
            self.registry.mark_skipped(
                role, reason=f"退避中，{int(retry_at - now_mono)}s 后重试"
            )
            return {"role": role, "provider": provider.name, "status": "backoff", "written": 0,
                    "fetched": 0, "skipped_duplicates": 0}

        self.registry.mark_attempt(role, provider=provider.name)
        until = self._clock()
        self._coverage_queries = []
        self._coverage_errors = []
        try:
            items = await asyncio.wait_for(
                self._fetch(role, provider, symbols, until),
                timeout=max(1.0, self.provider_timeout_seconds * (
                    len(symbols) + 1 if role == ROLE_NEWS_SUPPLEMENT else 1 + self.config.alpaca_max_pages
                )),
            )
        except asyncio.TimeoutError:
            self._record_failure(
                role, reason_code="timeout", error=f"{provider.name} 同步超时"
            )
            return {"role": role, "provider": provider.name, "status": "timeout", "written": 0,
                    "fetched": 0, "skipped_duplicates": 0}
        except NewsProviderError as exc:
            self._record_failure(
                role, reason_code=exc.reason_code or "provider_error", error=str(exc)[:500]
            )
            return {"role": role, "provider": provider.name, "status": "error", "written": 0,
                    "fetched": 0, "skipped_duplicates": 0}
        except ProviderError as exc:
            self._record_failure(
                role, reason_code=exc.reason_code or "provider_error", error=str(exc)[:500]
            )
            return {"role": role, "provider": provider.name, "status": "error", "written": 0,
                    "fetched": 0, "skipped_duplicates": 0}
        except Exception as exc:  # 未知异常同样隔离
            self._record_failure(
                role,
                reason_code="provider_error",
                error=f"{type(exc).__name__}: {exc}"[:500],
            )
            return {"role": role, "provider": provider.name, "status": "error", "written": 0,
                    "fetched": 0, "skipped_duplicates": 0}

        unique = [cluster.representative for cluster in self.deduper.cluster(items)]
        written, skipped, written_items = self._persist(
            unique, since=until - timedelta(days=3)
        )
        for query in self._coverage_queries:
            symbol = query["symbol"]
            if query["checked_at_utc"] is not None:
                self._coverage_last_checked[symbol] = query["checked_at_utc"]
            stored = sum(symbol in item.related_symbols for item in written_items) if query["checked_at_utc"] else 0
            logger.info(
                "news_coverage_query",
                extra={
                    "component": "news_coverage_query",
                    "provider": query["provider"],
                    "symbol": symbol,
                    "started_at_utc": query["started_at_utc"],
                    "returned_items": query["returned_items"],
                    "stored_items": stored,
                },
            )
        if self._coverage_errors:
            failure = self._coverage_errors[0]
            reason = getattr(failure, "reason_code", None) or "provider_error"
            self._record_failure(role, reason_code=reason, error=f"{provider.name} 单股查询失败 ({type(failure).__name__})")
            return {"role": role, "provider": provider.name, "status": "error",
                    "written": written, "fetched": len(items), "skipped_duplicates": skipped}
        self._failures[role] = 0
        if role == ROLE_NEWS_PRIMARY and set(symbols) >= set(self._symbols):
            self._startup_backfill_pending = False
            self._primary_synced_until = until
        self._next_retry_at.pop(role, None)
        self.registry.mark_success(
            role,
            limited=False,
            counters={
                "fetched": len(items),
                "written": written,
                "deduped": skipped,
            },
        )
        return {
            "role": role,
            "provider": provider.name,
            "status": "ok",
            "written": written,
            "fetched": len(items),
            "skipped_duplicates": skipped,
        }

    async def _fetch(self, role: str, provider, symbols: list[str], until: datetime) -> list[NewsItem]:
        if role == ROLE_NEWS_PRIMARY:
            # 主源：多 symbol 单请求（按 alpaca_symbols_per_request 分批）
            use_symbols = symbols[: max(1, int(self.config.alpaca_symbols_per_request))]
            startup_backfill = self._startup_backfill_pending
            if startup_backfill:
                since = until - timedelta(hours=int(self.config.news_coverage_window_hours))
            else:
                since = max(
                    until - timedelta(hours=int(self.config.news_coverage_window_hours)),
                    self._primary_synced_until - timedelta(minutes=int(self.config.sync_overlap_minutes)),
                )
            max_items = max(
                1, int(self.config.alpaca_page_limit) * int(self.config.alpaca_max_pages)
            )
        else:
            # 补充源：公平队列选中的 symbol 逐个串行查询，每 ticker 独立 budget。
            use_symbols = list(symbols)
            since = until - timedelta(hours=int(self.config.news_coverage_window_hours))
            max_items = int(self.config.finnhub_max_items_per_symbol)
            merged: dict[str, NewsItem] = {}
            for symbol in use_symbols:
                started = self._clock()
                self._coverage_last_attempted[symbol] = started
                try:
                    rows = await asyncio.wait_for(
                        provider.fetch_symbols([symbol], since=since, until=until, max_items=max_items),
                        timeout=max(1.0, self.provider_timeout_seconds),
                    )
                    checked_at = self._clock()
                except Exception as exc:
                    self._coverage_errors.append(exc)
                    rows, checked_at = [], None
                self._coverage_queries.append(
                    {
                        "provider": provider.name,
                        "symbol": symbol,
                        "started_at_utc": started.isoformat(timespec="seconds"),
                        "checked_at_utc": checked_at,
                        "returned_items": len(rows),
                    }
                )
                for item in rows:
                    existing = merged.get(item.id)
                    merged[item.id] = (
                        merge_news_relations(existing, item)
                        if existing is not None
                        else item
                    )
            return list(merged.values())
        rows = await provider.fetch_symbols(
            use_symbols, since=since, until=until, max_items=max_items
        )
        return rows

    def _rotated_symbols(self, symbols: list[str]) -> list[str]:
        if not symbols:
            return []
        size = max(1, int(self.config.finnhub_symbols_per_round))
        if size >= len(symbols):
            return list(symbols)
        start = self._rotation_index % len(symbols)
        picked = [symbols[(start + i) % len(symbols)] for i in range(size)]
        self._rotation_index = (start + size) % len(symbols)
        return picked

    def _fair_coverage_symbols(self, symbols: list[str]) -> list[str]:
        """按未检查/最旧/零覆盖/稳定顺序选取，不让列表头部永久占用机会。"""
        wanted = _normalize_symbols(symbols)
        if not wanted:
            return []
        now = self._clock()
        since = now - timedelta(hours=int(self.config.news_coverage_window_hours))
        coverage = news_coverage_by_symbols(
            self.db_path, symbols=wanted, since=since, until=now
        )
        index = {symbol: idx for idx, symbol in enumerate(wanted)}
        unseen = datetime.min.replace(tzinfo=timezone.utc)
        ordered = sorted(
            wanted,
            key=lambda symbol: (
                0 if symbol not in self._coverage_last_attempted and symbol not in self._coverage_last_checked else 1,
                max(self._coverage_last_checked.get(symbol, unseen), self._coverage_last_attempted.get(symbol, unseen)),
                0 if coverage.get(symbol, {}).get("count", 0) == 0 else 1,
                index[symbol],
            ),
        )
        return ordered[: max(1, int(self.config.finnhub_symbols_per_round))]

    def _persist(self, items: list[NewsItem], *, since: datetime) -> tuple[int, int, list[NewsItem]]:
        """幂等写入；相同 identity 先 union relation，再复用既有 upsert。"""
        if not items:
            return 0, 0, []
        existing = list_news_identity_matches(self.db_path, items)
        existing_ids = {row["id"] for row in existing}
        existing_urls = {
            canon: row["id"]
            for row in existing
            if row.get("url") and (canon := canonical_url(row["url"]))
        }
        full_existing = {
            item.id: item for item in list_news_items_by_ids(self.db_path, list(existing_ids))
        }
        to_write: dict[str, NewsItem] = {}
        skipped = 0
        for item in items:
            if item.id in existing_ids:
                current = full_existing.get(item.id)
                merged = merge_news_relations(current, item) if current is not None else item
                if current is not None and merged.related_symbols == current.related_symbols:
                    skipped += 1
                else:
                    to_write[merged.id] = merged
                    full_existing[merged.id] = merged
                continue
            canon = canonical_url(item.url)
            duplicate_id = existing_urls.get(canon) if canon else None
            if duplicate_id:
                current = full_existing.get(duplicate_id)
                merged = merge_news_relations(current, item) if current is not None else None
                if current is not None and merged is not None and merged.related_symbols != current.related_symbols:
                    to_write[merged.id] = merged
                    full_existing[merged.id] = merged
                else:
                    skipped += 1
                continue
            to_write[item.id] = item
            existing_ids.add(item.id)
            full_existing[item.id] = item
            if canon:
                existing_urls[canon] = item.id
        if to_write:
            upsert_news_items(self.db_path, list(to_write.values()))
        return len(to_write), skipped, list(to_write.values())

    def coverage_last_checked(self) -> dict[str, datetime]:
        return dict(self._coverage_last_checked)

    def _record_failure(self, role: str, *, reason_code: str, error: str) -> None:
        self._failures[role] = self._failures.get(role, 0) + 1
        delay = min(
            float(self.config.retry_max_seconds),
            float(self.config.retry_base_seconds) * (2 ** (self._failures[role] - 1)),
        )
        self._next_retry_at[role] = self._monotonic() + self._jitter(delay)
        self.last_error = error
        self.registry.mark_failure(role, reason_code=reason_code, error=error)
        logger.warning("watchlist sync %s failed (reason=%s): %s", role, reason_code, error)

    def _broadcast(self, written: int) -> None:
        if self.hub is None:
            return
        try:
            self.hub.broadcast({"type": "news_updated", "data": {"written": int(written)}})
        except Exception as exc:  # pragma: no cover - 广播失败不影响同步
            logger.warning("news_updated broadcast failed (ignored): %s", exc)

    # ---------- 优先刷新（Incident / 调查路径） ----------

    def request_priority(self, symbols: list[str], *, reason: str = "incident") -> list[str]:
        """非阻塞请求优先刷新；受 cooldown 约束，返回被接受的 symbol。"""
        accepted: list[str] = []
        now = self._clock()
        for symbol in _normalize_symbols(symbols):
            last = self._priority_last.get(symbol)
            if last is not None and (
                now - last
            ).total_seconds() < float(self.config.priority_cooldown_seconds):
                self._priority_skipped += 1
                continue
            self._priority_last[symbol] = now
            if symbol not in self._priority_symbols:
                self._priority_symbols.append(symbol)
            accepted.append(symbol)
        if accepted and self.enabled:
            self._wake.set()
            logger.info("priority news refresh requested (%s): %s", reason, accepted)
        return accepted

    async def refresh_symbols_now(
        self, symbols: list[str], *, timeout: float | None = None
    ) -> dict | None:
        """Incident/调查路径：在 cooldown 与 limiter 约束下做一次**有界**优先刷新。

        返回 None 表示被 cooldown 跳过、服务未启用或超时；调用方应继续使用已存储新闻。
        """
        if not self.enabled:
            return None
        accepted = self.request_priority(symbols, reason="investigation")
        if not accepted:
            return None
        wait = float(timeout) if timeout is not None else max(
            2.0, self.provider_timeout_seconds + 1.0
        )
        self._priority_refreshes += 1
        try:
            return await asyncio.wait_for(
                self.sync_once(force_symbols=accepted, forced=True), timeout=wait
            )
        except asyncio.TimeoutError:
            self.registry.mark_skipped(ROLE_NEWS_PRIMARY, reason="优先刷新超时")
            logger.warning("priority news refresh timed out after %.1fs", wait)
            return None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("priority news refresh failed (ignored): %s", exc)
            return None

    def consume_priority_symbols(self) -> list[str]:
        """主循环取走待处理的优先 symbol（取走后清空）。"""
        pending, self._priority_symbols = self._priority_symbols, []
        return pending

    # ---------- 指标 ----------

    def metrics(self) -> dict:
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "symbols": len(self._symbols),
            "rounds": self.rounds,
            "written_total": self.written_total,
            "last_round_at_utc": self.last_round_at_utc,
            "last_session": self.last_session,
            "priority_refreshes": self._priority_refreshes,
            "priority_skipped": self._priority_skipped,
            "last_error": self.last_error,
        }


def _normalize_symbols(symbols) -> list[str]:
    out: list[str] = []
    for raw in symbols or []:
        text = str(raw).strip().upper()
        if text and text not in out:
            out.append(text)
    return out
