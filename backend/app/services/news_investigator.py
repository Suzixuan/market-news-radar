"""NewsInvestigator / InvestigationService（Phase 3–5 编排）。

- 有界 asyncio.PriorityQueue + 稳定 sequence：手动 0 > symbol/alias 10 > 关系 20。
- MoveEvent 自动触发为**非阻塞** enqueue；队列满记录 warning，不阻塞行情摄取。
- 查询顺序：ticker → 公司名/aliases → 合并去重 → flash 快讯 → 无直接证据再关系查询
  （最多 max_relation_queries 个同行/sector）。
- provider 失败逐个隔离成 provider_statuses，聚合仍返回其余数据。
- worker 在 lifespan 启停；shutdown 后无悬挂 task。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.core.config import NewsConfig, RelationsConfig, WatchlistConfig
from app.core.time import utc_now
from app.db.database import (
    list_market_events,  # noqa: F401  # 未直接使用处保留引用清晰
    list_news_items,
    market_event_for_move,
    upsert_market_event,
    upsert_news_items,
)
from app.models.event import MoveEvent
from app.models.market_event import MarketEvent
from app.models.news import NewsItem
from app.providers.news_base import (
    FlashNewsProvider,
    NewsProvider,
    NewsProviderError,
)
from app.services.catalyst import MarketEventBuilder, RelationResolver
from app.services.hub import WsHub
from app.services.market_keywords import has_company_event_word
from app.services.news_deduper import NewsDeduper
from app.services.news_limiter import SearchGateway
from app.services.news_ranker import sort_items

logger = logging.getLogger("mnr.investigator")

PRIO_MANUAL = 0
PRIO_SYMBOL = 10
PRIO_RELATION = 20

# provider connect 上界（秒）：真实 SDK 在“TCP 可达但不返回”时不得拖死应用启动。
# 正常 OpenD 握手远小于该值；超时按 unavailable 如实降级，绝不换 mock。
DEFAULT_CONNECT_TIMEOUT_SECONDS = 20.0


@dataclass(order=True)
class InvestigateTask:
    priority: int
    seq: int
    move_event: MoveEvent = field(compare=False)


@dataclass
class ProviderStatusOut:
    provider: str
    state: str = "ok"
    last_error: str | None = None

    def as_json(self) -> dict:
        return {
            "provider": self.provider,
            "state": self.state,
            "last_error": self.last_error,
        }


class InvestigationService:
    def __init__(
        self,
        *,
        news_config: NewsConfig,
        watchlist: WatchlistConfig,
        relations: RelationsConfig,
        search_provider: NewsProvider,
        flash_provider: FlashNewsProvider | None,
        gateway: SearchGateway,
        hub: WsHub,
        db_path,
        clock: Callable[[], datetime] | None = None,
        connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        on_result: Callable[[MoveEvent, MarketEvent, list[NewsItem]], None] | None = None,
        priority_refresh: Callable[[list[str]], Awaitable[dict | None]] | None = None,
        priority_refresh_timeout: float = 3.0,
    ) -> None:
        self.config = news_config
        self.watchlist = watchlist
        self.resolver = RelationResolver(relations, watchlist)
        self.builder = MarketEventBuilder(news_config, self.resolver)
        self.search_provider = search_provider
        self.flash_provider = flash_provider
        self.gateway = gateway
        self.hub = hub
        self.db_path = db_path
        self._clock = clock or utc_now
        self.connect_timeout_seconds = max(0.05, float(connect_timeout_seconds))
        # M7：调查结果回调（Incident 调查状态 + CatalystEvent 关联）；未注入则不做事
        self.on_result = on_result
        # M8.1：有界优先刷新（由 WatchlistNewsSyncService 提供；未注入则不请求）
        self.priority_refresh = priority_refresh
        self.priority_refresh_timeout = max(0.1, float(priority_refresh_timeout))

        self.queue: asyncio.PriorityQueue[InvestigateTask] = asyncio.PriorityQueue(
            maxsize=int(news_config.investigation_queue_size)
        )
        self._seq = 0
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.overflow_warnings = 0
        self.queue_size_max = int(news_config.investigation_queue_size)
        self.last_error: str | None = None
        # 启动降级：记录真实连接错误；失败不阻止应用/worker/health 启动
        self.startup_errors: dict[str, str] = {}
        self.connect_ok: dict[str, bool] = {}
        # 最近一次调查得到的 provider 状态（含 degraded）：供 /api/news-provider-status
        # 与设置页复用，避免页面只看到启动基线而漏报“已连接但结果不可用”。
        self._last_run_statuses: dict[str, ProviderStatusOut] = {}
        # M6 可观测性：调查生命周期与最终可用 NewsItem 数（未发生过保持 None）
        self.last_investigation_started_at_utc: datetime | None = None
        self.last_investigation_finished_at_utc: datetime | None = None
        self.last_usable_news_at_utc: datetime | None = None
        self.last_result_count: int | None = None

    # ---------- 生命周期 ----------

    async def start(self) -> None:
        """分别隔离连接 search/flash provider；失败仅降级，不拖垮启动。

        connect 有界：真实 SDK（如 Moomoo OpenD）在“TCP 可达但握手不返回”时会一直阻塞，
        绝不允许它拖死应用启动——超时按 unavailable 降级，health/页面照常可用。
        """
        self._stop.clear()
        self.startup_errors = {}
        self.connect_ok = {}
        for role, provider in (
            ("search", self.search_provider),
            ("flash", self.flash_provider),
        ):
            if provider is None:
                self.connect_ok[role] = True  # disabled 视为无需连接
                continue
            try:
                await asyncio.wait_for(
                    provider.connect(), timeout=float(self.connect_timeout_seconds)
                )
                self.connect_ok[role] = True
            except asyncio.TimeoutError:
                self.connect_ok[role] = False
                self.startup_errors[role] = (
                    f"{role} provider connect 超时（>{self.connect_timeout_seconds:g}s），"
                    "已按 unavailable 降级启动"
                )
                logger.warning(
                    "provider %s connect 超时（%.1fs，降级启动）",
                    role,
                    float(self.connect_timeout_seconds),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.connect_ok[role] = False
                self.startup_errors[role] = str(exc)[:500]
                logger.warning("provider %s connect 失败（降级启动）: %s", role, exc)
        self._task = asyncio.create_task(self._worker(), name="news-investigator")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        # 幂等关闭所有已创建资源；单个失败不阻止其余关闭
        for provider in (self.search_provider, self.flash_provider):
            if provider is None:
                continue
            try:
                await provider.close()
            except Exception as exc:
                logger.warning("provider close error (ignored): %s", exc)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    # ---------- 提交 ----------

    def enqueue(self, move_event: MoveEvent, priority: int = PRIO_SYMBOL) -> bool:
        """非阻塞入队；队列满时记录 warning 并返回 False。"""
        self._seq += 1
        task = InvestigateTask(
            priority=max(0, int(priority)),
            seq=self._seq,
            move_event=move_event,
        )
        try:
            self.queue.put_nowait(task)
            return True
        except asyncio.QueueFull:
            self.overflow_warnings += 1
            logger.warning(
                "investigation queue full (overflow=%s), drop move %s",
                self.overflow_warnings,
                move_event.id,
            )
            return False

    async def ensure_for_move(
        self, move_event: MoveEvent, *, broadcast: bool = True
    ) -> dict:
        """执行/复用调查（手动路径同步等待结果）。"""
        existing = market_event_for_move(self.db_path, move_event.id)
        if existing is not None:
            return self._result_payload(move_event, existing, None)
        # broadcast 在 _investigate 内部以对象形式广播（避免 dict.as_json）
        try:
            return await self._investigate(move_event, broadcast_event=broadcast)
        except Exception as exc:
            # 失败也要收口：完成时间与 last_error 真实可见，不让调用方拿到静默状态
            self.last_error = str(exc)[:500]
            self._record_investigation_outcome(0)
            raise

    # ---------- worker ----------

    async def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                task = await self.queue.get()
            except asyncio.CancelledError:
                raise
            try:
                await self._investigate(task.move_event, broadcast_event=True)
            except Exception as exc:  # 单个任务失败不拖垮 worker
                self.last_error = str(exc)[:500]
                self._record_investigation_outcome(0)
                logger.warning("investigation task failed: %s", exc, exc_info=True)
            finally:
                self.queue.task_done()

    # ---------- 状态助手（启动降级可见） ----------

    def _search_status(
        self,
        run_ok: bool | None,
        run_error: str | None,
        *,
        degraded_reason: str | None = None,
        collected: int = 0,
    ) -> ProviderStatusOut:
        connected = self.connect_ok.get("search", False)
        startup_error = self.startup_errors.get("search")
        provider_name = self.search_provider.name
        if startup_error is not None:
            return ProviderStatusOut(provider=provider_name, state="unavailable", last_error=startup_error)
        if run_error is not None:
            return ProviderStatusOut(provider=provider_name, state="unavailable", last_error=run_error)
        if not connected:
            return ProviderStatusOut(
                provider=provider_name,
                state="unavailable",
                last_error=self.startup_errors.get("search") or "provider 未连接",
            )
        if degraded_reason is not None and collected <= 0:
            # provider 可用、调用成功，但本轮原始结果全部不可用（例如发布时间精度不足）：
            # 显式 degraded，不显示 connected，也不伪装成普通空结果。
            return ProviderStatusOut(provider=provider_name, state="degraded", last_error=degraded_reason)
        # run_ok=None 表示“本轮未运行”（复用已有 MarketEvent 的基线）
        ok = run_ok is None or run_ok or collected > 0
        return ProviderStatusOut(
            provider=provider_name,
            state="ok" if ok else "unavailable",
            last_error=degraded_reason,
        )

    def _flash_status(self, run_error: str | None = None) -> ProviderStatusOut:
        provider = self.flash_provider
        if provider is None:
            return ProviderStatusOut(provider="disabled", state="ok", last_error=None)
        connected = self.connect_ok.get("flash", False)
        startup_error = self.startup_errors.get("flash")
        error = startup_error or run_error
        ok = connected and startup_error is None and run_error is None
        return ProviderStatusOut(
            provider=provider.name,
            state="ok" if ok else "unavailable",
            last_error=error,
        )

    # ---------- 调查主流程 ----------

    async def _investigate(
        self, move_event: MoveEvent, *, broadcast_event: bool = False
    ) -> dict:
        reference = self._clock()
        # M6：真实调查生命周期（开始时间先记，结束/结果在函数末尾统一收口）
        self.last_investigation_started_at_utc = reference
        symbol = move_event.symbol.upper()
        ctx = self.resolver.context_for(symbol)
        limit = int(self.config.search_limit)
        collected: dict[str, NewsItem] = {}
        statuses: dict[str, ProviderStatusOut] = {}

        # M8.1：优先刷新（有界、受 cooldown/limiter 约束；失败或超时继续用已存储新闻）
        if self.priority_refresh is not None:
            try:
                await asyncio.wait_for(
                    self.priority_refresh([symbol]),
                    timeout=self.priority_refresh_timeout,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.info("priority refresh skipped/failed (ignored): %s", exc)

        # 1) ticker（去重查询集合：ticker + 公司名/aliases）
        queries: list[str] = []
        for q in [symbol] + ctx.aliases:
            qq = (q or "").strip()
            if qq and qq not in queries:
                queries.append(qq)

        search_ok = False
        search_error: str | None = None
        search_degraded: str | None = None
        for query in queries:
            try:
                items = await self.gateway.search(query, limit)
                search_ok = search_ok or True
                for item in items:
                    collected[item.id] = item
            except NewsProviderError as exc:
                # 显式降级（provider 可用但结果不可用）不得与真实故障混为一谈
                if getattr(exc, "reason_code", None):
                    search_degraded = search_degraded or str(exc)
                else:
                    search_error = search_error or str(exc)
            except Exception as exc:  # 未知异常按不可用隔离
                search_error = search_error or f"search 失败: {exc}"
        statuses["search"] = self._search_status(
            search_ok, search_error,
            degraded_reason=search_degraded, collected=len(collected),
        )

        # 2) 精确+模糊去重（当前批次）
        deduper = NewsDeduper(self.config.dedup_similarity)
        merged = deduper.dedupe(list(collected.values()))

        # 3) flash 快讯（窗口内）
        flash_error: str | None = None
        if self.flash_provider is not None:
            try:
                flash_items = await self.flash_provider.latest(
                    since_minutes=int(self.config.lookback_minutes),
                )
                for item in flash_items:
                    collected[item.id] = item
            except NewsProviderError as exc:
                flash_error = str(exc)
            except Exception as exc:
                flash_error = f"flash 失败: {exc}"
        statuses["flash"] = self._flash_status(flash_error)

        # 窗口过滤 + 再次去重
        items = self._window_filter(
            deduper.dedupe(list(collected.values())), reference
        )

        # 4) 无直接证据时才做关系补充查询（最多 max_relation_queries 个）
        has_direct_candidate = any(
            self.resolver.kind(it, symbol) == "SELF"
            and has_company_event_word(it.title, it.raw_text)
            for it in items
        )
        if not has_direct_candidate:
            relation_queries = self._relation_queries(symbol, ctx)
            for query in relation_queries:
                try:
                    rel_items = await self.gateway.search(query, limit)
                    for item in rel_items:
                        collected[item.id] = item
                except NewsProviderError as exc:  # 失败隔离，不影响其余 provider/查询
                    if getattr(exc, "reason_code", None):
                        search_degraded = search_degraded or str(exc)
                    else:
                        search_error = search_error or str(exc)
                except Exception as exc:
                    search_error = search_error or f"relation 查询失败: {exc}"
            statuses["search"] = self._search_status(
                search_ok, search_error,
                degraded_reason=search_degraded, collected=len(collected),
            )
            items = self._window_filter(
                deduper.dedupe(list(collected.values())), reference
            )

        # M8.1：把已存储 NewsItem（自选股同步服务写入）并入催化判断输入。
        # 注意：搜索/flash 的状态语义与上面的关系补充查询决策**不受影响**
        # （状态在 merge 之前已按纯搜索结果计算完毕）。
        stored_items: list[NewsItem] = []
        try:
            stored_items = list_news_items(
                self.db_path, symbol=symbol, limit=max(20, int(self.config.search_limit) * 4)
            )
        except Exception as exc:  # 读取失败不拖垮调查
            logger.warning("stored news lookup failed (ignored): %s", exc)
        if stored_items:
            combined: dict[str, NewsItem] = {item.id: item for item in stored_items}
            combined.update({item.id: item for item in collected.values()})
            items = self._window_filter(
                deduper.dedupe(list(combined.values())), reference
            )

        items = sort_items(items, symbol, ctx.aliases)
        kept = items[: int(self.config.search_limit) * 4]
        if kept:
            upsert_news_items(self.db_path, kept)

        # 5) 催化判定
        market_event: MarketEvent | None = None
        if kept:
            market_event = self.builder.build(move_event, kept)
            upsert_market_event(self.db_path, market_event)
        else:
            market_event = self.builder.build(move_event, [])
            upsert_market_event(self.db_path, market_event)
        if broadcast_event and market_event is not None:
            self._broadcast_market(market_event)
        # 记住本轮真实结果（含 degraded），供 /api/news-provider-status 与设置页展示
        self._last_run_statuses.update(statuses)
        # M6：把本轮真实结果写进可观测指标（含合法空结果与 degraded → 0）
        self.last_error = None
        self._record_investigation_outcome(len(kept))
        # M7：把结果交给上层聚合（Incident 调查状态 / CatalystEvent 关联）
        self._notify_result(move_event, market_event, kept)
        return self._result_payload(
            move_event, market_event, statuses
        )

    def _notify_result(
        self, move_event: MoveEvent, market_event: MarketEvent, kept: list[NewsItem]
    ) -> None:
        """回调上层聚合逻辑；失败只记录 warning，不影响调查结果。"""
        if self.on_result is None or market_event is None:
            return
        try:
            self.on_result(move_event, market_event, kept)
        except Exception as exc:  # pragma: no cover - 聚合失败不得拖垮调查
            logger.warning("on_result 回调失败（已忽略）: %s", exc)

    # ---------- 运行指标（M6） ----------

    def _record_investigation_outcome(self, kept_count: int) -> None:
        """收口一次调查的完成时间与最终可用 NewsItem 数（0 也真实记录）。"""
        finished = self._clock()
        self.last_investigation_finished_at_utc = finished
        self.last_result_count = int(kept_count)
        if kept_count > 0:
            # 只有最终确实存在可用 NewsItem 才更新；degraded/空结果不更新
            self.last_usable_news_at_utc = finished

    def runtime_metrics(self) -> dict:
        """真实运行指标（队列/溢出/最近调查），供 /api/runtime-status 使用。"""
        return {
            "last_investigation_started_at_utc": self.last_investigation_started_at_utc,
            "last_investigation_finished_at_utc": self.last_investigation_finished_at_utc,
            "last_usable_news_at_utc": self.last_usable_news_at_utc,
            "last_result_count": self.last_result_count,
            "queue_size": self.queue.qsize(),
            "queue_capacity": int(self.queue_size_max),
            "overflow_count": int(self.overflow_warnings),
            "last_error": self.last_error,
        }

    # ---------- 内部 ----------

    def _relation_queries(self, symbol: str, ctx) -> list[str]:
        queries: list[str] = []
        max_queries = int(self.config.max_relation_queries)
        peers = sorted(ctx.peer_symbols)
        for peer in peers:
            if len(queries) >= max_queries:
                break
            queries.append(peer)
        if len(queries) < max_queries and ctx.sector_keywords:
            joined = " ".join(ctx.sector_keywords[:3])
            queries.append(joined)
        return queries[:max_queries]

    def _window_filter(
        self, items: list[NewsItem], reference: datetime
    ) -> list[NewsItem]:
        if not items:
            return []
        cutoff = reference - timedelta(minutes=int(self.config.lookback_minutes))
        allowed = [
            it
            for it in items
            if it.published_at_utc.tzinfo is not None
            and cutoff <= it.published_at_utc <= reference + timedelta(minutes=5)
        ]
        allowed.sort(key=lambda it: (it.published_at_utc, it.provider, it.id))
        return allowed

    def _broadcast_market(self, event: MarketEvent) -> None:
        self.hub.broadcast({"type": "market_event", "data": event.as_json()})

    def base_provider_statuses(self) -> dict:
        """provider 状态（复用既有 MarketEvent 时返回；启动失败不得伪报 ok）。

        启动失败（连接不上）优先：它是进程级事实，不会被后续一次成功掩盖；
        无启动失败时回落到最近一次调查的真实结果（可能为 degraded/unavailable）。
        """
        out: dict[str, dict] = {}
        for role in ("search", "flash"):
            base = (
                self._search_status(None, None)
                if role == "search"
                else self._flash_status(None)
            )
            remembered = self._last_run_statuses.get(role)
            if remembered is not None and base.state == "ok":
                base = remembered
            out[role] = base.as_json()
        return out

    def _result_payload(
        self,
        move_event: MoveEvent,
        market_event: MarketEvent | None,
        statuses: dict[str, ProviderStatusOut] | None,
    ) -> dict:
        status_map = {
            k: v.as_json()
            for k, v in (statuses or {}).items()
        }
        return {
            "move_event": move_event.as_json(),
            "news_items": [],
            "market_event": market_event.as_json() if market_event else None,
            "provider_statuses": status_map,
        }
