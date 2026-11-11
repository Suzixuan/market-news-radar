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
import math
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone

from app.core.config import NewsConfig
from app.core.time import utc_now
from app.db.database import (
    list_news_identity_matches,
    list_news_items_by_ids,
    news_coverage_by_symbols,
    record_news_observations,
    upsert_news_items,
)
from app.models.news import NewsItem, canonical_url, merge_news_relations
from app.providers.errors import ProviderError
from app.providers.news_base import NewsProviderError, SymbolNewsProvider, FlashNewsProvider
from app.services.news_deduper import NewsDeduper
from app.services.news_cursor_store import NewsCursorStore
from app.services.provider_status import (
    ROLE_NEWS_PRIMARY,
    ROLE_NEWS_SUPPLEMENT,
    ROLE_NEWS_MOOMOO,
    ROLE_NEWS_SEC,
    ROLE_FLASH,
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
        flash: FlashNewsProvider | None = None,
        extra_providers: dict[str, SymbolNewsProvider] | None = None,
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
        cursor_store: NewsCursorStore | None = None,
    ) -> None:
        self.config = config
        self.mode = mode
        self.db_path = db_path
        self.registry = registry
        self.cursor_store = cursor_store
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
        self.flash = flash
        self.extra_providers = {
            role: provider for role, provider in (extra_providers or {}).items()
            if isinstance(provider, SymbolNewsProvider)
        }
        self._extra_rotation: dict[str, int] = {}
        self._symbols = _normalize_symbols(watchlist_symbols)
        self._rotation_index = 0
        self._coverage_last_checked: dict[str, datetime] = {}
        self._coverage_last_attempted: dict[str, datetime] = {}
        self._startup_backfill_pending = True
        self._primary_synced_until: datetime | None = None
        self._cursor_attempt: dict[tuple[str, str], datetime] = {}
        self._cursor_success: dict[tuple[str, str], datetime] = {}
        if cursor_store is not None:
            cursor_store.initialize()
            for key, (attempt, success) in cursor_store.snapshot().items():
                if attempt is not None:
                    self._cursor_attempt[key] = attempt
                if success is not None:
                    self._cursor_success[key] = success
                if attempt is not None and key[0] == ROLE_NEWS_SUPPLEMENT:
                    self._coverage_last_attempted[key[1]] = attempt
            self._primary_synced_until = self._cursor_success.get((ROLE_NEWS_PRIMARY, "*"))
            self._startup_backfill_pending = self._primary_synced_until is None

        self.recovery_started_at = self._clock()
        self._startup_peek_done: set[tuple[str, str]] = set()
        self._recovery_tasks: dict[str, asyncio.Task] = {}
        self._recovery_pending: dict[str, dict] = {}
        self._recovery_retry_at: dict[str, float] = {}
        self._recovery_failures: dict[str, int] = {}
        self.recovery_coverage_gaps: dict[tuple, dict] = {}
        self._priority_symbols: list[str] = []
        self._priority_last: dict[str, datetime] = {}
        self._priority_skipped = 0
        self._priority_refreshes = 0
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._moomoo_task: asyncio.Task | None = None
        self._moomoo_wake = asyncio.Event()
        self._moomoo_priority: list[str] = []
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
            self.primary is not None or self.supplement is not None or self.flash is not None or bool(self.extra_providers)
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
        moomoo = self.extra_providers.get(ROLE_NEWS_MOOMOO)
        if moomoo is not None and moomoo is not self.primary and moomoo is not self.supplement:
            self._moomoo_task = asyncio.create_task(self._run_moomoo(),name='watchlist-news-moomoo')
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
        self._moomoo_wake.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        if self._moomoo_task is not None:
            self._moomoo_task.cancel()
            await asyncio.gather(self._moomoo_task,return_exceptions=True)
            self._moomoo_task = None
        recovery = list(self._recovery_tasks.values())
        for task in recovery:
            task.cancel()
        await asyncio.gather(*recovery, return_exceptions=True)
        self._recovery_tasks.clear()
        for provider in (self.primary, self.supplement, *self.extra_providers.values()):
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

    async def _run_moomoo(self):
        provider = self.extra_providers[ROLE_NEWS_MOOMOO]
        while not self._stop.is_set():
            started = self._monotonic()
            scope = self._moomoo_priority or self._extra_symbols(ROLE_NEWS_MOOMOO,self._symbols)
            self._moomoo_priority = []
            self._moomoo_wake.clear()
            try:
                outcome = await self._sync_role(role=ROLE_NEWS_MOOMOO,provider=provider,symbols=scope,forced=False)
                if outcome['written']:
                    self.written_total += outcome['written']
                    self._broadcast(outcome['written'])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning('Moomoo round isolated: %s',type(exc).__name__)
            try:
                await asyncio.wait_for(self._moomoo_wake.wait(),timeout=max(1,self._next_interval()-(self._monotonic()-started)))
            except asyncio.TimeoutError:
                pass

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

    def next_interval_seconds(self) -> float:
        """Public scheduler contract for headless callers.

        A caller may scan its local DB more frequently, but it must not turn the
        alert scan interval into the Provider polling interval.
        """
        return self._next_interval()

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

    def _per_symbol_timeout(self, role: str) -> float:
        if role == ROLE_NEWS_SEC:
            return max(60.0, self.provider_timeout_seconds * 8)
        if role == ROLE_NEWS_MOOMOO:
            return max(40.0, self.provider_timeout_seconds * 5)
        return self.provider_timeout_seconds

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
            "extra": {},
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
            selected = symbols if force_symbols else self._fair_coverage_symbols(symbols)
            jobs = []
            if self.primary is not None:
                jobs.append((ROLE_NEWS_PRIMARY,self.primary,symbols))
            if self.supplement is not None:
                jobs.append((ROLE_NEWS_SUPPLEMENT,self.supplement,selected))
            if self.flash is not None:
                jobs.append((ROLE_FLASH,self.flash,['*']))
            autonomous = self._moomoo_task is not None and not self._moomoo_task.done()
            jobs.extend((role,provider,symbols if force_symbols else self._extra_symbols(role,symbols))
                        for role,provider in self.extra_providers.items()
                        if not (role == ROLE_NEWS_MOOMOO and autonomous))
            by_provider = {}
            for role,provider,scope in jobs:
                by_provider.setdefault(id(provider),[]).append((role,provider,scope))
            outcomes = {}
            async def sync_provider(group):
                for role,provider,scope in group:
                    outcomes[role] = await self._sync_role(role=role,provider=provider,symbols=scope,forced=forced)
            # Independent contexts begin immediately; shared contexts stay serial.
            async with asyncio.TaskGroup() as group:
                for provider_jobs in by_provider.values():
                    group.create_task(sync_provider(provider_jobs))
            result['primary'] = outcomes.pop(ROLE_NEWS_PRIMARY,None)
            result['supplement'] = outcomes.pop(ROLE_NEWS_SUPPLEMENT,None)
            result['extra'] = outcomes
            for outcome in (result["primary"], result["supplement"], *result["extra"].values()):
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
        attempt_started = self._monotonic()
        until = self._clock()
        coverage_queries: list[dict] = []
        coverage_errors: list[Exception] = []
        try:
            primary_batches = (
                math.ceil(
                    len(symbols)
                    / max(1, int(self.config.alpaca_symbols_per_request))
                )
                if role == ROLE_NEWS_PRIMARY
                else 1
            )
            per_symbol_timeout = self._per_symbol_timeout(role)
            items = await asyncio.wait_for(
                self._fetch(role, provider, symbols, until, coverage_queries=coverage_queries, coverage_errors=coverage_errors),
                timeout=max(1.0, per_symbol_timeout * (
                    len(symbols) + 1
                    if role != ROLE_NEWS_PRIMARY
                    else primary_batches * (1 + self.config.alpaca_max_pages) * (
                        9 if self.cursor_store is not None else 1
                    )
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
        finally:
            entry = self.registry.entry(role)
            if entry is not None:
                entry.latency_ms = max(0.0, (self._monotonic() - attempt_started) * 1000)
                if role == ROLE_FLASH and getattr(provider, 'last_attempt_at_utc', None) is not None:
                    entry.last_attempt_at_utc = provider.last_attempt_at_utc

        written, skipped, written_items = self._store_fetched(items, until)
        for query in coverage_queries:
            symbol = query["symbol"]
            if (
                query.get("role") == ROLE_NEWS_SUPPLEMENT
                and query["checked_at_utc"] is not None
            ):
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
            if self.cursor_store is not None and role != ROLE_NEWS_PRIMARY:
                recent_only = query.get("recent_only", False)
                success_until = (
                    query["window_until"]
                    if query["checked_at_utc"] is not None and not query["limit_reached"]
                    else None
                )
                self.cursor_store.record(
                    role, symbol,
                    attempted_at=datetime.fromisoformat(query["started_at_utc"]),
                    successful_until=None if recent_only else success_until,
                )
                attempted = datetime.fromisoformat(query["started_at_utc"])
                self._cursor_attempt[(role, symbol)] = attempted
                if recent_only:
                    self.cursor_store.record(role + ":recent", symbol, attempted_at=attempted, successful_until=success_until)
                    self._cursor_attempt[(role + ":recent", symbol)] = attempted
                    if success_until is not None:
                        self._cursor_success[(role + ":recent", symbol)] = success_until
                elif success_until is not None:
                    self._cursor_success[(role, symbol)] = success_until
        capped = self.cursor_store is not None and any(
            query["limit_reached"] for query in coverage_queries
        )
        catching_up = self.cursor_store is not None and any(
            query["window_until"] < until or query.get("recent_only", False) for query in coverage_queries
        )
        if self.cursor_store is not None and role == ROLE_NEWS_PRIMARY:
            recent_success = until if (coverage_queries and not coverage_errors and not capped
                and {q['symbol'] for q in coverage_queries} >= set(self._symbols)) else None
            self.cursor_store.record(role + ":recent", "*", attempted_at=until, successful_until=recent_success)
            self._cursor_attempt[(role + ":recent", "*")] = until
            if recent_success is not None:
                self._cursor_success[(role + ":recent", "*")] = recent_success
            primary_scope=[q for q in coverage_queries if not q.get('recent_only',False)]
            successful_until = (
                min(query["window_until"] for query in primary_scope)
                if primary_scope and not coverage_errors and not any(q['limit_reached'] for q in primary_scope)
                and {q['symbol'] for q in primary_scope} >= set(self._symbols)
                else None
            )
            self.cursor_store.record(
                role, "*", attempted_at=until, successful_until=successful_until,
            )
            if successful_until is not None:
                self._cursor_success[(role, "*")] = successful_until
        if coverage_errors:
            failure = coverage_errors[0]
            reason = getattr(failure, "reason_code", None) or "provider_error"
            # ProviderError's message is redacted at the HTTP boundary. Keep
            # its transport/status diagnosis instead of discarding the cause.
            detail = str(failure) if provider.name in {'alpaca','finnhub'} and isinstance(failure, ProviderError) else type(failure).__name__
            self._record_failure(role, reason_code=reason, error=f"{provider.name} 单股查询失败 ({type(failure).__name__}): {detail}")
            return {"role": role, "provider": provider.name, "status": "error",
                    "written": written, "fetched": len(items), "skipped_duplicates": skipped}
        self._failures[role] = 0
        if role == ROLE_NEWS_PRIMARY and set(symbols) >= set(self._symbols):
            self._startup_backfill_pending = False
            if not capped:
                self._primary_synced_until = min(
                    query["window_until"] for query in coverage_queries
                )
        self._next_retry_at.pop(role, None)
        self.registry.mark_success(
            role,
            limited=capped or catching_up,
            status="degraded" if capped or catching_up else "ok",
            counters={
                "fetched": len(items),
                "written": written,
                "deduped": skipped,
            },
        )
        if role == ROLE_FLASH and getattr(provider, 'last_fetched_at_utc', None) is not None:
            self.registry.entry(role).last_success_at_utc = provider.last_fetched_at_utc
        return {
            "role": role,
            "provider": provider.name,
            "status": "limited" if capped else "backfill" if catching_up else "ok",
            "written": written,
            "fetched": len(items),
            "skipped_duplicates": skipped,
        }

    def _store_fetched(self, items, until):
        clusters = self.deduper.cluster(items)
        unique = [cluster.representative for cluster in clusters]
        written, skipped, written_items = self._persist(
            unique, since=until - timedelta(days=3)
        )
        if clusters:
            canonical_rows = list_news_identity_matches(self.db_path, unique)
            canonical_by_id = {row["id"]: row["id"] for row in canonical_rows}
            canonical_by_url = {
                canon: row["id"] for row in canonical_rows
                if row.get("url") and (canon := canonical_url(row["url"]))
            }
            members = []
            for cluster in clusters:
                representative = cluster.representative
                canonical_id = canonical_by_id.get(representative.id)
                if canonical_id is None:
                    canonical_id = canonical_by_url.get(canonical_url(representative.url))
                if canonical_id:
                    members.extend(
                        (member, canonical_id) for member in cluster.members
                        if member.id != representative.id
                    )
            record_news_observations(self.db_path, members)
        return written, skipped, written_items

    async def _fetch(self, role: str, provider, symbols: list[str], until: datetime, *, coverage_queries: list[dict] | None = None, coverage_errors: list[Exception] | None = None) -> list[NewsItem]:
        coverage_queries = [] if coverage_queries is None else coverage_queries
        coverage_errors = [] if coverage_errors is None else coverage_errors
        if role == ROLE_FLASH:
            since = until - timedelta(minutes=int(self.config.lookback_minutes))
            prior = self._cursor_success.get((role + ':recent', '*'), since)
            rows = await provider.latest(since_minutes=int(self.config.lookback_minutes))
            checked = getattr(provider, 'last_fetched_at_utc', None) or self._clock()
            earliest = min((n.published_at_utc for n in rows), default=until)
            if earliest > prior:
                self._recovery_gap(role, ['*'], prior, earliest, 'public_visible_page_history_not_covered')
            coverage_queries.append(dict(role=role, provider=provider.name, symbol='*',
                started_at_utc=until.isoformat(timespec='seconds'), checked_at_utc=checked,
                returned_items=len(rows), recent_only=True, window_until=checked, limit_reached=False))
            return [n.model_copy(update={'provider_metadata': {**n.provider_metadata,
                'mnr_collection_mode': 'startup_catchup' if n.published_at_utc < self.recovery_started_at else 'current',
                'mnr_recovery_started_at': self.recovery_started_at.isoformat(),
                'source_coverage': 'public_visible_page_only'}}) for n in rows]
        if role == ROLE_NEWS_PRIMARY:
            # 主源：按 provider 单次 symbol 上限遍历全部启用 ticker；不能只取列表头部。
            use_symbols = list(symbols)
            startup_backfill = self._startup_backfill_pending
            if self.cursor_store is not None:
                since, window_until = self._recovery_window(role, "*", until)
            elif startup_backfill:
                since = until - timedelta(hours=int(self.config.news_coverage_window_hours))
                window_until = until
            else:
                since = max(
                    until - timedelta(hours=int(self.config.news_coverage_window_hours)),
                    self._primary_synced_until - timedelta(minutes=int(self.config.sync_overlap_minutes)),
                )
                window_until = until
            max_items = max(
                1, int(self.config.alpaca_page_limit) * int(self.config.alpaca_max_pages)
            )
            batch_size = max(1, int(self.config.alpaca_symbols_per_request))
            merged: dict[str, NewsItem] = {}
            history_batches = []
            def retain(rows, historical):
                for row in rows:
                    annotated = self._recovery_item(row,role,historical)
                    if annotated.id not in merged:
                        merged[annotated.id] = annotated
                    else:
                        merged[annotated.id] = merge_news_relations(merged[annotated.id],annotated)
            for start in range(0, len(use_symbols), batch_size):
                batch = use_symbols[start : start + batch_size]
                started = self._clock()
                batch_until = until
                recent_key=(role+":recent","*")
                peek_days=(self.config.recovery_max_lookback_days if recent_key not in self._startup_peek_done
                           else self.config.news_coverage_window_hours/24)
                current_since=max(since,until-timedelta(days=peek_days))
                try:
                    batch_rows = await provider.fetch_symbols(
                        batch,
                        since=current_since,
                        until=batch_until,
                        max_items=max_items,
                    )
                    retain(batch_rows,False)
                    if self.cursor_store is not None and (window_until<until or len(batch_rows)>=max_items or getattr(batch_rows,"truncated",False)):
                        history_batches.append(batch)
                    checked_at = self._clock()
                except Exception as exc:
                    coverage_errors.append(exc)
                    batch_rows, checked_at = [], None
                for symbol in batch:
                    coverage_queries.append(
                        {
                            "role": role,
                            "provider": provider.name,
                            "symbol": symbol,
                            "started_at_utc": started.isoformat(timespec="seconds"),
                            "checked_at_utc": checked_at,
                            "returned_items": sum(
                                symbol in item.related_symbols for item in batch_rows
                            ),
                            "window_until": batch_until,
                            "limit_reached": checked_at is not None and (len(batch_rows) >= max_items or getattr(batch_rows,"truncated",False)),
                            "recent_only": window_until<until or (checked_at is not None and (len(batch_rows)>=max_items or getattr(batch_rows,"truncated",False))),
                        }
                    )
            if not coverage_errors and set(use_symbols) >= set(self._symbols):
                self._startup_peek_done.add((role+":recent","*"))
            if not coverage_errors and history_batches:
                self._start_recovery(role, provider,
                    [(use_symbols[start:start+batch_size],since,window_until)
                     for start in range(0,len(use_symbols),batch_size)], max_items)
            return list(merged.values())
        else:
            # 补充源：公平队列选中的 symbol 逐个串行查询，每 ticker 独立 budget。
            use_symbols = list(symbols)
            max_items = int(
                self.config.moomoo_max_items_per_query if role == ROLE_NEWS_MOOMOO
                else self.config.sec_max_items_per_symbol if role == ROLE_NEWS_SEC
                else self.config.finnhub_max_items_per_symbol
            )
            merged: dict[str, NewsItem] = {}
            for symbol in use_symbols:
                if self.cursor_store is not None:
                    since, window_until = self._recovery_window(role, symbol, until)
                else:
                    since = until - timedelta(hours=int(self.config.news_coverage_window_hours))
                    window_until = until
                recent_only = False
                historical_since,historical_until=since,window_until
                if self.cursor_store is not None and role == ROLE_NEWS_MOOMOO:
                    # Search has no time-range pagination. Fetch newest available
                    # results once, retaining the bounded offline window locally.
                    earliest = until-timedelta(days=self.config.recovery_max_lookback_days)
                    cursor = self._cursor_success.get((role,symbol))
                    since = max(earliest,cursor-timedelta(minutes=int(self.config.sync_overlap_minutes))) if cursor else earliest
                    window_until = until
                    recent_only = True
                    self._recovery_gap(role,[symbol],since,until,'keyword_search_not_complete_history')
                if self.cursor_store is not None and role in {ROLE_NEWS_SUPPLEMENT,ROLE_NEWS_SEC}:
                    cursor = self._cursor_success.get((role, symbol))
                    behind = ((cursor is None and (role,symbol) in self._cursor_attempt)
                              or (cursor is not None and until - cursor > timedelta(hours=1)))
                    last_recent = self._cursor_attempt.get((role + ":recent", symbol))
                    last_any = self._cursor_attempt.get((role, symbol))
                    if behind:
                        historical_since,historical_until=since,window_until
                        recent_cursor=self._cursor_success.get((role+":recent",symbol))
                        earliest=until-timedelta(days=(self.config.recovery_max_lookback_days
                            if (role,symbol) not in self._startup_peek_done else self.config.news_coverage_window_hours/24))
                        if (role,symbol) not in self._startup_peek_done:
                            recent_cursor = None
                        since=max(earliest,recent_cursor-timedelta(minutes=int(self.config.sync_overlap_minutes))) if recent_cursor else earliest
                        window_until=until;recent_only=True
                started = self._clock()
                self._coverage_last_attempted[symbol] = started
                try:
                    rows = await asyncio.wait_for(
                        provider.fetch_symbols([symbol], since=since, until=window_until, max_items=max_items),
                        timeout=max(1.0, self._per_symbol_timeout(role)),
                    )
                    checked_at = self._clock()
                    self._startup_peek_done.add((role,symbol))
                except Exception as exc:
                    coverage_errors.append(exc)
                    rows, checked_at = [], None
                if (self.cursor_store is not None and role in {ROLE_NEWS_SUPPLEMENT,ROLE_NEWS_SEC}
                        and checked_at is not None and (recent_only or len(rows)>=max_items)):
                    recent_only = True
                    self._start_recovery(role,provider,[([symbol],historical_since,historical_until)],max_items)
                coverage_queries.append(
                    {
                        "role": role,
                        "provider": provider.name,
                        "symbol": symbol,
                        "started_at_utc": started.isoformat(timespec="seconds"),
                        "checked_at_utc": checked_at,
                        "returned_items": len(rows),
                        "recent_only": recent_only,
                        "window_until": window_until,
                        "limit_reached": checked_at is not None and len(rows) >= max_items,
                    }
                )
                for item in rows:
                    item=self._recovery_item(item,role,False)
                    existing = merged.get(item.id)
                    merged[item.id] = (
                        merge_news_relations(existing, item)
                        if existing is not None
                        else item
                    )
                if checked_at is None and role in {ROLE_NEWS_SEC, ROLE_NEWS_MOOMOO}:
                    break
            return list(merged.values())
        raise AssertionError("unreachable news provider role")

    def _recovery_item(self, item, role, historical):
        keys = ["*"] if role == ROLE_NEWS_PRIMARY else item.related_symbols
        cursors = [self._cursor_success[(role, key)] for key in keys if (role, key) in self._cursor_success]
        offline_since = min(cursors) if cursors else None
        moment = item.source_updated_at_utc or item.published_at_utc
        catchup = historical or (offline_since is not None and offline_since < moment < self.recovery_started_at)
        metadata = dict(item.provider_metadata)
        metadata.update(mnr_collection_mode="startup_catchup" if catchup else "current",
                        mnr_recovery_started_at=self.recovery_started_at.isoformat())
        if offline_since is not None:
            metadata["mnr_offline_since"] = offline_since.isoformat()
        return item.model_copy(update={"provider_metadata": metadata})

    def _recovery_gap(self, role, symbols, since, until, reason):
        key = (role, tuple(symbols), reason)
        self.recovery_coverage_gaps[key] = dict(role=role, symbols=symbols,
            since=since.isoformat(), until=until.isoformat(), reason=reason,
            observed_at=self._clock().isoformat())
        logger.warning("news_recovery_gap %s", self.recovery_coverage_gaps[key])

    def _start_recovery(self, role, provider, windows, max_items):
        if self.cursor_store is None or self._stop.is_set():
            return
        pending = self._recovery_pending.setdefault(role, {})
        for symbols, since, until in windows:
            pending[tuple(symbols)] = (symbols, since, until)
        task = self._recovery_tasks.get(role)
        if task is not None and not task.done():
            return
        if self._recovery_retry_at.get(role, 0) > self._monotonic():
            return
        # Freeze a bounded generation. Newly scheduled work waits for the next poll.
        jobs = list(pending.values())
        pending.clear()
        self._recovery_tasks[role] = asyncio.create_task(
            self._recover_history(role, provider, jobs, max_items), name="news-recovery-" + role)

    async def _recover_history(self, role, provider, jobs, max_items):
        primary = role == ROLE_NEWS_PRIMARY
        prefix = "alpaca" if primary else "finnhub"
        quota = max(1, int(getattr(self.config, prefix + "_requests_per_window")))
        pages = int(self.config.alpaca_max_pages) if primary else 1
        spacing = float(getattr(self.config, prefix + "_window_seconds")) * pages / max(1, quota // 4)
        ends = []
        complete = True
        try:
            for symbols, since, end in jobs:
                earliest = self._clock() - timedelta(days=self.config.recovery_max_lookback_days)
                if since < earliest:
                    self._recovery_gap(role,symbols,since,earliest,"outside_bounded_lookback_not_covered")
                    since = earliest
                    if since >= end:
                        complete = False
                        continue
                cursor = since
                queried_until = end
                covered = None
                for _ in range(8 if primary else 4):
                    await self._sleeper(spacing)
                    attempted = self._clock()
                    self.cursor_store.record(role, "*" if primary else symbols[0], attempted_at=attempted)
                    rows = await asyncio.wait_for(provider.fetch_symbols(symbols,since=cursor,
                        until=queried_until,max_items=max_items), timeout=max(1,self._per_symbol_timeout(role)))
                    self._store_fetched([self._recovery_item(row,role,True) for row in rows],attempted)
                    if len(rows) >= max_items or getattr(rows,"truncated",False):
                        if queried_until-cursor <= timedelta(minutes=1):
                            self._recovery_gap(role,symbols,cursor,queried_until,"provider_page_cap")
                            break
                        queried_until = cursor + (queried_until-cursor)/2
                        continue
                    # Empty is query coverage, not evidence that no event occurred.
                    self._recovery_gap(role,symbols,cursor,queried_until,
                        "provider_returned_no_items_coverage_not_guaranteed" if not rows else "provider_scope_only")
                    covered = queried_until
                    break
                if covered is None:
                    complete = False
                    self._recovery_gap(role,symbols,cursor,queried_until,"request_budget_or_page_cap")
                elif primary:
                    ends.append(covered)
                else:
                    cursor_role = self._coverage_cursor_role(role,symbols[0])
                    self.cursor_store.record(cursor_role,symbols[0],attempted_at=self._clock(),successful_until=covered)
                    self._cursor_success[(cursor_role,symbols[0])] = max(covered,self._cursor_success.get((cursor_role,symbols[0]),covered))
            if (primary and complete and len(ends) == len(jobs) and ends
                    and {symbol for symbols,_,_ in jobs for symbol in symbols} >= set(self._symbols)):
                covered = min(ends)
                cursor_role = self._coverage_cursor_role(role,"*")
                self.cursor_store.record(cursor_role,"*",attempted_at=self._clock(),successful_until=covered)
                self._cursor_success[(cursor_role,"*")] = max(covered,self._cursor_success.get((cursor_role,"*"),covered))
            self._recovery_failures[role] = 0
            self._recovery_retry_at.pop(role,None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failures = self._recovery_failures.get(role,0)+1
            self._recovery_failures[role] = failures
            self._recovery_retry_at[role] = self._monotonic()+min(self.config.retry_max_seconds,
                self.config.retry_base_seconds*2**min(failures-1,10))
            self._recovery_gap(role,symbols,cursor,queried_until,"recovery_failed_"+type(exc).__name__)

    def _coverage_cursor_role(self, role, symbol):
        original = self._cursor_success.get((role,symbol))
        earliest = self._clock()-timedelta(days=self.config.recovery_max_lookback_days)
        return role+":bounded" if original is not None and original < earliest else role

    def _recovery_window(self, role: str, symbol: str, until: datetime) -> tuple[datetime, datetime]:
        window = timedelta(hours=int(self.config.news_coverage_window_hours))
        cursor = self._cursor_success.get((role, symbol))
        if cursor is None:
            return until - window, until
        earliest = until-timedelta(days=self.config.recovery_max_lookback_days)
        if cursor < earliest:
            self._recovery_gap(role,[symbol],cursor,earliest,"outside_bounded_lookback_not_covered")
            bounded = self._cursor_success.get((role+":bounded",symbol),earliest)
            since = max(earliest,bounded-timedelta(minutes=int(self.config.sync_overlap_minutes)))
        else:
            since = cursor - timedelta(minutes=int(self.config.sync_overlap_minutes))
        if since > until:
            return until - window, until
        return since, min(until, since + window)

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

    def _extra_symbols(self, role: str, symbols: list[str]) -> list[str]:
        if not symbols:
            return []
        size = int(
            self.config.moomoo_symbols_per_round if role == ROLE_NEWS_MOOMOO
            else self.config.sec_symbols_per_round
        )
        start = self._extra_rotation.get(role, 0) % len(symbols)
        selected = [symbols[(start + index) % len(symbols)]
                    for index in range(min(size, len(symbols)))]
        self._extra_rotation[role] = (start + len(selected)) % len(symbols)
        return selected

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
        duplicate_observations: list[tuple[NewsItem, str]] = []
        skipped = 0
        for item in items:
            if item.id in existing_ids:
                current = full_existing.get(item.id)
                merged = merge_news_relations(current, item) if current is not None else item
                content_changed = (
                    current is not None
                    and item.content_version() != current.content_version()
                )
                candidate = (
                    item.model_copy(update={
                        "related_symbols": merged.related_symbols,
                        "query_symbols": merged.query_symbols,
                    })
                    if content_changed
                    else merged
                )
                if (
                    current is not None
                    and candidate.related_symbols == current.related_symbols
                    and candidate.query_symbols == current.query_symbols
                    and not content_changed
                ):
                    skipped += 1
                else:
                    to_write[candidate.id] = candidate
                    full_existing[candidate.id] = candidate
                continue
            canon = canonical_url(item.url)
            duplicate_id = existing_urls.get(canon) if canon else None
            if duplicate_id:
                duplicate_observations.append((item, duplicate_id))
                current = full_existing.get(duplicate_id)
                merged = merge_news_relations(current, item) if current is not None else None
                if (current is not None and merged is not None and
                    (merged.related_symbols != current.related_symbols or
                     merged.query_symbols != current.query_symbols)):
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
        record_news_observations(self.db_path, duplicate_observations)
        return len(to_write), skipped, list(to_write.values())

    def coverage_last_checked(self) -> dict[str, datetime]:
        return dict(self._coverage_last_checked)

    def _record_failure(self, role: str, *, reason_code: str, error: str) -> None:
        if role == ROLE_FLASH and self.flash is not None:
            attempt = getattr(self.flash, 'last_attempt_at_utc', None)
            if attempt is not None and getattr(self, '_flash_failed_attempt', None) == attempt:
                return
            self._flash_failed_attempt = attempt
        self._failures[role] = self._failures.get(role, 0) + 1
        delay = min(
            float(self.config.retry_max_seconds),
            float(self.config.retry_base_seconds) * (2 ** (self._failures[role] - 1)),
        )
        if role == ROLE_FLASH and self.flash is not None:
            delay = max(float(self.config.alpaca_interval_seconds), float(getattr(self.flash, 'cache_ttl_seconds', 0)))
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
            if self._moomoo_task is not None and not self._moomoo_task.done():
                self._moomoo_priority = list(dict.fromkeys([*self._moomoo_priority,*accepted]))
                self._moomoo_wake.set()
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
