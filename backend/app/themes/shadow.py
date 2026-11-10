"""TTE2｜MEMORY_STORAGE Shadow 观察编排（默认关闭、只读输入、可重启）。

返修后的核心合同（对应 `D_REPAIR_TTE2_SHADOW_R1.md` §1–§4）：

1. **观察时钟**：判断用真实观察处理时钟，边界不得超过该轮 clock，水位不倒退。
   文章可见性用**观察绑定**（`shadow_observation.observable_at_utc`
   = max(persisted_at, 版本绑定 evaluated_at)）而不是 "published + 固定预算"。
2. **事实时间保留**：`known_at` 沿用父版已验证的内容版本时间；
   TTE first_seen 仅供观察审计，不参与事实窗口/TTL。
3. **没新文章也要合法过期**：clock 推进时用已提交 Evidence 重放窗口/TTL 边界，
   状态该变就变（不伪 `invalidated`）。
4. **Story 分组复用原链**：调用 `input_bridge._build_stories`（原 NewsDeduper 全量），
   按输入指纹缓存；源未变复用缓存，不做自制精确键分组。
5. **评价合同复用**：`evaluate_timeline` / `evaluate` 原样使用，含 episode 关闭语义。
6. **唯一写入者**：提交用 `commit_epoch` CAS；竞争失败重读重试，不吞竞争。
7. **失败不假成功**：失败只记录、不推进水位、不写 History。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from app.alerts.store import read_state_snapshot
from app.db import database
from app.models.news import NewsItem
from app.themes.config import ThemeDefinition
from app.themes.engine import materialize_articles
from app.themes.independence import build_contributions
from app.themes.input_bridge import ReplayInputs, _build_provenance, _build_stories
from app.themes.models import (
    Contribution,
    StoryView,
    json_dumps,
    parse_iso,
    sha256_hex,
    to_iso,
    utc_now,
)
from app.themes.state_machine import counts_toward_state, evaluate
from app.themes.shadow_store import (
    CycleRecord,
    ObserverPosition,
    ShadowConfigMismatch,
    ShadowContentionError,
    ShadowSourceUnavailable,
    ShadowStore,
    ShadowStoreError,
    assert_config_compatible,
)

logger = logging.getLogger("mnr.themes.shadow")

CYCLE_OK = "ok"
CYCLE_SKIPPED = "skipped"
CYCLE_DISABLED = "disabled"
CYCLE_FAILED = "failed"

#: 并发竞争时的最大重试次数（每次都会重读检查点）。
MAX_COMMIT_ATTEMPTS = 4

#: Story 投影来源标签（原链，不再自制分组）。
PROJECTION_SOURCE = "news_deduper_full"


@dataclass
class ShadowSettings:
    """观察层运行参数（只影响调度与可见性，不改任何冻结规则/门槛）。"""

    #: 连续模式的最小间隔秒数（`shadow-loop` 用）。
    interval_seconds: float = 60.0
    #: 连续模式的轮次上限（None = 不限，仍可被 stop 回调停止）。
    max_cycles: int | None = None
    #: 单轮允许消费的最大新观察版本数；超出部分留 backlog。
    #: **计算输入与提交水位同时受限**，不只是裁登记。
    max_versions_per_cycle: int | None = None

    @classmethod
    def from_theme(cls, theme: ThemeDefinition) -> "ShadowSettings":
        config = getattr(theme, "shadow", None)
        if config is None:  # pragma: no cover
            return cls()
        return cls(
            interval_seconds=float(getattr(config, "interval_seconds", 60.0)),
            max_cycles=getattr(config, "max_cycles", None),
            max_versions_per_cycle=getattr(config, "max_versions_per_cycle", None),
        )


@dataclass
class CycleOutcome:
    """一轮观察的结果（审计记录 + 计算明细）。"""

    cycle: CycleRecord
    position_before: ObserverPosition
    position_after: ObserverPosition
    status: str
    reason: str
    contributions: list[Contribution] = field(default_factory=list)
    articles: list[Any] = field(default_factory=list)
    stories: list[StoryView] = field(default_factory=list)
    history_rows: list[tuple[Any, ...]] = field(default_factory=list)
    snapshots: int = 0
    verdict: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "cycle_seq": self.cycle.cycle_seq,
            "cycle_id": self.cycle.cycle_id,
            "status": self.status,
            "reason": self.reason,
            "enabled": self.cycle.enabled,
            "clock_utc": self.cycle.clock_utc,
            "boundary_utc": self.cycle.boundary_utc,
            "boundary_requested_utc": self.cycle.boundary_requested_utc,
            "boundary_rejected": self.cycle.boundary_rejected,
            "duration_ms": self.cycle.duration_ms,
            "generation": self.cycle.generation,
            "input_changed": self.cycle.input_changed,
            "change_reasons": list(self.cycle.change_reasons),
            "aggregation_calls": self.cycle.aggregation_calls,
            "new_versions": self.cycle.new_versions,
            "reappeared_versions": self.cycle.reappeared_versions,
            "total_versions": self.cycle.total_versions,
            "backlog_versions": self.cycle.backlog_versions,
            "articles_total": self.cycle.articles_total,
            "evidence_total": self.cycle.evidence_total,
            "independent_source_events": self.cycle.independent_source_events,
            "snapshots": self.snapshots,
            "state_before": self.cycle.state_before,
            "state_after": self.cycle.state_after,
            "episode_after": self.cycle.episode_after,
            "history_rows_added": self.cycle.history_rows_added,
            "history_digest": self.cycle.history_digest,
            "error": self.cycle.error,
            "detail": self.cycle.detail,
        }


class ShadowError(RuntimeError):
    """观察层无法继续（配置/检查点问题）。"""


@dataclass
class _Visible:
    items: list[NewsItem]
    observable: dict[str, datetime]
    conflicts: dict[str, str | None]
    new_versions: list[tuple[str, str]]
    reappeared: list[tuple[str, str]]
    backlog: list[tuple[str, str]]
    version_of: dict[str, str]


class ShadowObserver:
    """把一次观察周期绑定到某个 theme 与某个检查点。"""

    def __init__(
        self,
        *,
        theme: ThemeDefinition,
        market_db: Path | str,
        state_db: Path | str,
        store: ShadowStore,
        settings: ShadowSettings | None = None,
        clock: Any = None,
        observer_id: str | None = None,
    ) -> None:
        self.theme = theme
        self.market_db = Path(market_db)
        self.state_db = Path(state_db)
        self.store = store
        self.settings = settings or ShadowSettings.from_theme(theme)
        self._clock = clock or (lambda: utc_now())
        self.observer_id = observer_id or _config_hash(theme)

    # --- 对外入口 ---------------------------------------------------------

    def observe_once(
        self, *, enabled: bool, projection_as_of: datetime | None = None
    ) -> CycleOutcome:
        """执行一轮观察；``enabled=False`` 时不做聚合、不建派生状态。"""
        started = self._clock()
        position_before = self.store.get_position()
        cycle_seq = position_before.last_cycle_seq + 1
        cycle = CycleRecord(
            theme_id=self.theme.theme_id,
            cycle_seq=cycle_seq,
            cycle_id="shadow:v2:"
            + sha256_hex(f"{self.theme.theme_id}|{cycle_seq}|{to_iso(started)}", 24),
            status=CYCLE_OK,
            reason="",
            enabled=bool(enabled),
            started_at_utc=to_iso(started) or "",
            finished_at_utc=to_iso(started) or "",
            clock_utc=to_iso(started),
            boundary_requested_utc=to_iso(projection_as_of),
            generation=position_before.generation,
            state_before=position_before.state,
        )
        outcome = CycleOutcome(
            cycle=cycle,
            position_before=position_before,
            position_after=position_before,
            status=CYCLE_OK,
            reason="",
        )
        if not enabled:
            cycle.status = CYCLE_DISABLED
            cycle.reason = "disabled_by_default：未显式启用，未聚合、未建状态、未写 History"
            outcome.status = CYCLE_DISABLED
            outcome.reason = cycle.reason
            return outcome

        # 配置/合同身份绑定：不兼容配置必须**明确拒绝**（不静默重解释旧记录）。
        # 这是所有者级别的拒绝：直接抛出，避免任何调用方把旧检查点当成新配置的成功继续。
        assert_config_compatible(self.store.get_position(), self.theme)
        if position_before.code_identity not in (None, _code_identity()):
            raise ShadowConfigMismatch(
                "检查点代码合同不兼容；保留旧派生库，使用新输出路径重建"
            )

        # 边界：不得超过本轮 clock；绝不倒退到已提交水位之前。
        committed = parse_iso(position_before.committed_boundary_utc)
        boundary = started if projection_as_of is None else min(projection_as_of, started)
        if committed is not None and boundary < committed:
            cycle.boundary_rejected = True
            boundary = committed
        cycle.boundary_utc = to_iso(boundary)
        cycle.detail["boundary_policy"] = (
            "boundary = min(请求边界或观察时钟, 观察时钟)，且不低于已提交水位"
        )

        attempts = 0
        while True:
            attempts += 1
            try:
                outcome.position_before = self.store.get_position()
                self._run_cycle(outcome, boundary=boundary)
                break
            except ShadowContentionError as error:
                if attempts >= MAX_COMMIT_ATTEMPTS:
                    cycle.status = CYCLE_FAILED
                    cycle.reason = f"checkpoint_contention:{error}"
                    cycle.error = str(error)
                    outcome.status = CYCLE_FAILED
                    outcome.reason = cycle.reason
                    self._record_failure(outcome)
                    return outcome
                cycle.detail["contention_retries"] = attempts
                continue
            except ShadowSourceUnavailable as error:
                # 来源缺失/不可用：明确失败，保留最后已提交 Thesis，不推进成功水位。
                cycle.status = CYCLE_FAILED
                cycle.reason = f"source_unavailable:{error}"
                cycle.error = f"{type(error).__name__}: {error}"
                outcome.status = CYCLE_FAILED
                outcome.reason = cycle.reason
                self._record_failure(outcome)
                return outcome
            except ShadowStoreError:
                raise
            except Exception as error:  # 失败隔离：只影响本轮
                logger.exception("shadow cycle failed")
                cycle.status = CYCLE_FAILED
                cycle.reason = _failure_reason(error)
                cycle.error = f"{type(error).__name__}: {error}"
                outcome.status = CYCLE_FAILED
                outcome.reason = cycle.reason
                self._record_failure(outcome)
                return outcome
        return outcome

    # --- 单轮实现 ---------------------------------------------------------

    def _run_cycle(self, outcome: CycleOutcome, *, boundary: datetime) -> None:
        cycle = outcome.cycle
        theme = self.theme
        started = parse_iso(cycle.started_at_utc) or self._clock()

        articles = database.list_all_news_items_for_alerts(self.market_db, read_only=True)
        raw_provenance = database.list_news_replay_provenance(self.market_db, read_only=True)
        snapshot = read_state_snapshot(self.state_db, read_only=True)
        # 来源可用性：空快照 != 源不可读。market 有文章但 state 一条 article_state
        # 都没有 → 视为源缺失/不可用，本轮**明确失败**，不推进成功水位、不改当前 Thesis。
        if not self.state_db.is_file():
            raise ShadowSourceUnavailable(f"state 源不存在: {self.state_db}")
        if not self.market_db.is_file():
            raise ShadowSourceUnavailable(f"market 源不存在: {self.market_db}")
        if articles and not snapshot.article_states:
            raise ShadowSourceUnavailable(
                f"state 源返回 0 条 article_state（market 有 {len(articles)} 篇）："
                "视为来源不可用，不伪装成空成功"
            )
        provenance = _build_provenance(raw_provenance)
        story_links = {row.article_id: row for row in snapshot.article_states}

        visible = self._select_visible(
            articles,
            story_links=story_links,
            boundary=boundary,
            cycle_seq=cycle.cycle_seq,
            started=started,
        )
        cycle.new_versions = len(visible.new_versions)
        cycle.reappeared_versions = len(visible.reappeared)
        cycle.backlog_versions = len(visible.backlog)
        cycle.total_versions = len(visible.items)

        # --- 变化检测（不要求"必须有新文章版本"） -----------------------
        reasons: list[str] = []
        if visible.new_versions:
            reasons.append("new_article_version")
        if visible.reappeared:
            reasons.append("metadata_recovery")
        source_fingerprint = _source_fingerprint(visible, story_links, provenance)
        if source_fingerprint != (outcome.position_before.last_input_fingerprint or ""):
            reasons.append("input_fingerprint_changed")
        previous_boundary = parse_iso(outcome.position_before.last_evaluated_at_utc)
        if previous_boundary is None or boundary > previous_boundary:
            reasons.append("clock_advanced")
        cycle.change_reasons = tuple(reasons)
        cycle.input_changed = bool(reasons)
        cycle.input_fingerprint = source_fingerprint

        if not cycle.input_changed:
            cycle.status = CYCLE_SKIPPED
            cycle.reason = "no_change：输入指纹、观察版本与时钟均未变化，跳过聚合"
            outcome.status = CYCLE_SKIPPED
            outcome.reason = cycle.reason
            self._commit(
                outcome,
                boundary=boundary,
                observations=[],
                evidence=[],
                thesis=None,
                history_rows=[],
                stories=[],
                story_of_article={},
                projection_meta=None,
            )
            return

        cycle.aggregation_calls = 1

        # --- Story 投影：复用原链，按输入指纹缓存 -----------------------
        stories, cluster_of_article, projection_meta = self._project_stories(
            visible.items, story_links, source_fingerprint, started
        )

        # --- Evidence：原链计算 + 首次观察时刻绑定 ----------------------
        inputs = ReplayInputs(
            as_of=boundary,
            market_db=self.market_db,
            state_db=self.state_db,
            articles=list(visible.items),
            provenance=provenance,
            story_links=story_links,
            event_states=snapshot,
            stories=stories,
            cluster_of_article=cluster_of_article,
            counters={},
        )
        records, story_views = materialize_articles(theme=theme, inputs=inputs)
        # **事实时间完全沿用父版冻结规则，观察层不改写**（返修 R1 §1）：
        #   - 当前版本已有可核查 known_at → 原值保留（冷启动/恢复也不例外）；
        #   - 无可核查 known_at（版本冲突 / 只有 first_observed / 无 article_state）
        #     → 保持 UNKNOWN 并隔离，观察层不替它造时间。
        # TTE 自己"第一次读到这一版"的时刻只写 `shadow_observation.first_seen_at_utc`
        # 供审计，**不参与窗口/TTL**，因此晚启动不会让库存旧新闻重新变"新"。
        preserved = 0
        isolated = 0
        for record in records:
            conflict = visible.conflicts.get(record.article_id)
            if conflict:
                isolated += 1
                record.version_conflict = conflict
                continue
            if not record.known_at.usable:
                isolated += 1
                continue
            preserved += 1
            record.evidence_status = "observed"
        cycle.detail["known_at_preserved"] = preserved
        cycle.detail["known_at_policy"] = (
            "沿用父版冻结规则；观察层不改写 known_at，TTE 首次观察时刻只入审计"
        )
        cycle.detail["observation_clock_utc"] = cycle.boundary_utc
        cycle.detail["isolated_articles"] = isolated
        cycle.detail["version_conflict_articles"] = sum(
            1 for record in records if record.version_conflict
        )
        cycle.detail["unbound_known_at_articles"] = isolated - int(
            cycle.detail["version_conflict_articles"]
        )
        cycle.detail["admission_policy"] = (
            "已有可核查 known_at 保留；版本冲突或无可核查 known_at 沿父版规则隔离；"
            "观察层不放宽准入门槛"
        )

        independence = build_contributions(
            theme=theme,
            items=visible.items,
            articles=records,
            stories=story_views,
            story_of_article=cluster_of_article,
            ttl_hours_for=theme.ttl_for,
            isolated_article_ids=frozenset(
                record.article_id
                for record in records
                if record.version_conflict or not record.known_at.usable
            ),
        )

        # 用已提交前态推进**实际观察状态**（不是从 inactive 重算整段历史）。
        # 观察层不重放过去：过去已经真实发生过的转换保存在检查点里，
        # 修订/恢复只追加"从已提交态到本轮实际态"的变化。
        #
        # episode 生命周期**逐字沿用父版 `evaluate_timeline` 的合同**：
        #   - 首次 forming 属于 episode 1（不因初态 inactive 递增）；
        #   - 进入 invalidated 时把 period_start 记为关闭起点；
        #   - 空轮**不重设**该起点（仍有效的核心反证不因多跑空轮被排除）；
        #   - episode_closed 跨 inactive gap 保留，直到**新 period 形成**才递增并清除；
        #   - 新 period_start 只从新 period 的有效支持中取（不全局取最早旧支持）。
        committed_position = outcome.position_before
        committed_period_start = parse_iso(committed_position.period_start_utc)
        period_start = (
            committed_period_start
            or _earliest_known_at(independence.contributions)
            or boundary
        )
        actual = evaluate(
            theme=theme,
            contributions=independence.contributions,
            as_of=boundary,
            period_start=period_start,
            episode=committed_position.episode,
            previous_state=committed_position.state,
            previous_episode=committed_position.episode,
            new_since=parse_iso(committed_position.last_evaluated_at_utc),
        )
        new_episode = int(actual.counters.get("episode", committed_position.episode))
        episode_closed = committed_position.episode_closed
        if episode_closed and actual.state == "forming":
            # 关闭的 episode 之后满足新 period 的形成条件 → 开新 episode。
            new_episode = committed_position.episode + 1
            episode_closed = False
        if new_episode != committed_position.episode:
            # 新 period 起点只能从**新 period 的有效支持**中取。
            forming = [
                contribution
                for contribution in independence.contributions
                if contribution.known_at is not None
                and contribution.known_at <= boundary
                and contribution.known_at >= period_start
                and contribution.direction == "supports"
                and counts_toward_state(contribution)
            ]
            period_start = (
                min(c.known_at for c in forming if c.known_at is not None)
                if forming
                else boundary
            )
        actual.counters["episode"] = new_episode
        if actual.state == "invalidated" and committed_position.state != "invalidated":
            # 事实期从触发反证的 canonical 时间开始；实际 History 仍记录观察 boundary。
            trigger = next(
                contribution for contribution in independence.contributions
                if contribution.evidence_id == actual.invalidated_by_evidence_id
            )
            if trigger.known_at is None:
                raise ValueError("invalidating evidence has no canonical known_at")
            period_start = trigger.known_at
            episode_closed = True
        actual.counters["period_start_utc"] = to_iso(period_start)
        actual.counters["episode_closed"] = episode_closed

        actual_history = self._actual_history(
            committed=committed_position,
            verdict=actual,
            episode=new_episode,
            boundary=boundary,
        )

        verdict = actual
        outcome.contributions = list(independence.contributions)
        outcome.articles = records
        outcome.stories = story_views
        outcome.history_rows = actual_history
        outcome.snapshots = 1
        outcome.verdict = verdict

        cycle.articles_total = len(records)
        cycle.evidence_total = len(independence.contributions)
        cycle.independent_source_events = int(
            independence.counters.get("independent_source_events", 0)
        )
        cycle.state_after = actual.state
        cycle.episode_after = new_episode
        cycle.history_rows_added = len(actual_history)
        cycle.detail.update(
            {
                "story_projection": PROJECTION_SOURCE,
                "story_clusters": len(story_views),
                "rejected_claims": len(independence.rejected),
                "economy_candidates": len(independence.economy_candidates),
                "evidence_counters": dict(independence.counters),
                "final_state": actual.state,
                "final_episode": new_episode,
                "state_before_committed": committed_position.state,
                "history_policy": (
                    "实际 History 由已提交前态推进；retrospective 重算不写入实际 History"
                ),
                "period_start_utc": actual.counters.get("period_start_utc"),
                "episode_closed": episode_closed,
            }
        )

        self._commit(
            outcome,
            boundary=boundary,
            observations=self._observation_rows(
                visible,
                story_of_article=cluster_of_article,
                started=started,
                cycle_seq=cycle.cycle_seq,
            ),
            evidence=_evidence_rows(independence.contributions),
            thesis=_thesis_payload(verdict, actual.state, new_episode),
            history_rows=actual_history,
            stories=story_views,
            story_of_article=cluster_of_article,
            projection_meta=projection_meta,
        )

    # --- 可见性与观察绑定 -------------------------------------------------

    def _select_visible(
        self,
        articles: list[NewsItem],
        *,
        story_links: dict[str, Any],
        boundary: datetime,
        cycle_seq: int,
        started: datetime,
    ) -> _Visible:
        existing = self.store.observation_index()
        latest = self.store.latest_versions()
        items: list[NewsItem] = []
        observable: dict[str, datetime] = {}
        conflicts: dict[str, str | None] = {}
        version_of: dict[str, str] = {}
        new_versions: list[tuple[str, str]] = []
        reappeared: list[tuple[str, str]] = []

        # --- 观察绑定（物理可见）：这一版什么时候**可能被系统看到** ---
        # 锚点取 `max(persisted_at, 版本绑定的 evaluated_at)`（都缺则回落到另一个），
        # 再按本轮评价边界收口。注意：这只是"看得到"，**不等于**可知时间；
        # `known_at` 仍由父版冻结规则给出。
        # 原 Story 贪心合并和 Evidence 首次出现序号都依赖 repository 顺序。
        for item in articles:
            version = item.content_version() or ""
            link = story_links.get(item.id)
            state_version = getattr(link, "content_version", None) if link else None
            # 只有"**版本不匹配**"才是版本冲突；没有 article_state 只是缺证据，
            # 仍按父版规则判 UNKNOWN 并隔离，不应在这里被提前丢弃。
            conflict: str | None = None
            if (
                link is not None
                and state_version is not None
                and state_version != version
            ):
                conflict = (
                    f"article_state.content_version={str(state_version)[:12]} != "
                    f"news_items.content_version={version[:12]}"
                )
            evaluated_at = (
                parse_iso(getattr(link, "evaluated_at_utc", None)) if link else None
            )
            moments = [
                moment
                for moment in (item.persisted_at_utc, evaluated_at)
                if moment is not None
            ]
            if not moments:
                continue  # 连"何时入库/何时评估"都没有 → 不进入观察（宁缺勿造）
            moment = min(max(moments), boundary)
            if moment > boundary:
                continue
            items.append(item)
            observable[item.id] = moment
            conflicts[item.id] = conflict
            version_of[item.id] = version
            if (item.id, version) not in existing:
                if item.id in latest:
                    reappeared.append((item.id, version))
                else:
                    new_versions.append((item.id, version))

        backlog: list[tuple[str, str]] = []
        limit = self.settings.max_versions_per_cycle
        if limit is not None:
            pending = sorted(set(new_versions) | set(reappeared))
            if len(pending) > int(limit):
                admitted = set(pending[: int(limit)])
                backlog = [pair for pair in pending if pair not in admitted]
                # 计算输入与提交水位同时受限：未获批的版本本轮不进入计算。
                items = [
                    item
                    for item in items
                    if (item.id, version_of[item.id]) in existing
                    or (item.id, version_of[item.id]) in admitted
                ]
                new_versions = [pair for pair in new_versions if pair in admitted]
                reappeared = [pair for pair in reappeared if pair in admitted]

        return _Visible(
            items=items,
            observable=observable,
            conflicts=conflicts,
            new_versions=new_versions,
            reappeared=reappeared,
            backlog=backlog,
            version_of=version_of,
        )

    def _observation_rows(
        self,
        visible: _Visible,
        *,
        story_of_article: dict[str, str],
        started: datetime,
        cycle_seq: int,
    ) -> list[dict[str, Any]]:
        existing = self.store.observation_index()
        rows: list[dict[str, Any]] = []
        for item in visible.items:
            version = visible.version_of.get(item.id) or (item.content_version() or "")
            key = (item.id, version)
            known = existing.get(key)
            verdict = "conflict" if visible.conflicts.get(item.id) else "observed"
            rows.append(
                {
                    "article_id": item.id,
                    "content_version": version,
                    "provider": item.provider,
                    "published_at_utc": to_iso(item.published_at_utc),
                    "observable_at_utc": to_iso(visible.observable.get(item.id)),
                    "first_seen_at_utc": (
                        known["first_seen_at_utc"] if known else to_iso(started)
                    ),
                    "first_seen_cycle_seq": (
                        int(known["first_seen_cycle_seq"]) if known else cycle_seq
                    ),
                    "last_verdict": verdict,
                    "last_verdict_at_utc": to_iso(started),
                    "story_id": story_of_article.get(item.id),
                }
            )
        return rows

    # --- Story 投影（原链 + 缓存） ---------------------------------------

    def _project_stories(
        self,
        items: list[NewsItem],
        story_links: dict[str, Any],
        fingerprint: str,
        started: datetime,
    ) -> tuple[list[StoryView], dict[str, str], dict[str, Any] | None]:
        cached = self.store.load_projection(fingerprint)
        if cached is not None:
            stories, mapping = cached
            return stories, mapping, None
        began = time.perf_counter()
        stories, mapping = _build_stories(items, story_links)
        seconds = time.perf_counter() - began
        meta = {
            "source_fingerprint": fingerprint,
            "projection": PROJECTION_SOURCE,
            "story_count": len(stories),
            "built_at_utc": to_iso(started),
            "build_seconds": seconds,
        }
        return stories, mapping, meta

    # --- 提交与失败 -------------------------------------------------------

    def _commit(
        self,
        outcome: CycleOutcome,
        *,
        boundary: datetime,
        observations: Sequence[dict[str, Any]],
        evidence: Sequence[dict[str, Any]],
        thesis: dict[str, Any] | None,
        history_rows: Sequence[tuple[Any, ...]],
        stories: Sequence[Any],
        story_of_article: dict[str, str],
        projection_meta: dict[str, Any] | None,
    ) -> None:
        cycle = outcome.cycle
        position = outcome.position_before
        finished = self._clock()
        cycle.finished_at_utc = to_iso(finished) or ""
        cycle.duration_ms = int(
            max(
                0.0,
                (
                    finished - (parse_iso(cycle.started_at_utc) or finished)
                ).total_seconds()
                * 1000,
            )
        )
        history_for_store = self._merge_history(history_rows) if history_rows else []

        committed = parse_iso(position.committed_boundary_utc)
        new_committed = boundary if committed is None else max(committed, boundary)
        # 关闭状态由本轮实际态推进（invalidated → episode 关闭；再次形成才开新 episode）。
        actual_state = cycle.state_after or position.state
        episode_closed = bool(cycle.detail.get("episode_closed", position.episode_closed))
        if actual_state == "invalidated":
            episode_closed = True
        after = ObserverPosition(
            theme_id=position.theme_id,
            observer_id=self.observer_id,
            config_hash=position.config_hash or _config_hash(self.theme),
            code_identity=_code_identity(),
            schema_version=position.schema_version,
            generation=position.generation + (1 if cycle.aggregation_calls else 0),
            commit_epoch=position.commit_epoch,
            state=actual_state,
            episode=cycle.episode_after or position.episode,
            episode_closed=episode_closed,
            started_at_utc=position.started_at_utc,
            last_changed_at_utc=position.last_changed_at_utc,
            period_start_utc=(
                str(cycle.detail.get("period_start_utc"))
                if cycle.detail.get("period_start_utc")
                else position.period_start_utc or to_iso(boundary)
            ),
            last_evaluated_at_utc=to_iso(boundary)
            if cycle.aggregation_calls
            else position.last_evaluated_at_utc,
            last_boundary_utc=to_iso(boundary),
            committed_boundary_utc=to_iso(new_committed),
            last_cycle_seq=cycle.cycle_seq,
            last_cycle_id=cycle.cycle_id,
            last_input_fingerprint=cycle.input_fingerprint
            or position.last_input_fingerprint,
            last_attempt_at_utc=cycle.finished_at_utc,
            last_success_at_utc=cycle.finished_at_utc,
            consecutive_failures=0,
            backlog_versions=cycle.backlog_versions,
            last_error=None,
            total_cycles=position.total_cycles + 1,
            total_aggregations=position.total_aggregations
            + (1 if cycle.aggregation_calls else 0),
            total_skipped=position.total_skipped
            + (1 if cycle.status == CYCLE_SKIPPED else 0),
            total_history_rows=position.total_history_rows + len(history_for_store),
        )
        if history_for_store:
            after.last_changed_at_utc = str(history_for_store[-1][4])
            if after.started_at_utc is None:
                after.started_at_utc = str(history_for_store[0][4])
            if after.period_start_utc is None:
                after.period_start_utc = str(history_for_store[0][4])

        epoch = self.store.commit_cycle(
            position=after,
            expected_epoch=position.commit_epoch,
            cycle=cycle,
            observations=observations,
            evidence=evidence,
            thesis=thesis,
            history_rows=history_for_store,
            stories=stories,
            story_of_article=story_of_article,
            projection_meta=projection_meta,
            replace_content=bool(cycle.aggregation_calls),
            updated_at_utc=cycle.finished_at_utc,
        )
        after.commit_epoch = epoch
        outcome.position_after = after
        outcome.status = cycle.status
        outcome.reason = cycle.reason
        cycle.history_digest = self.store.history_digest()
        cycle.commit_epoch = epoch

    def _merge_history(
        self, history_rows: Sequence[tuple[Any, ...]]
    ) -> list[tuple[Any, ...]]:
        """只保留检查点里还没有的真实变化（主键 (episode, seq)）。"""
        existing = {
            (int(row["episode"]), int(row["seq"])) for row in self.store.history_rows()
        }
        return [
            row for row in history_rows if (int(row[0]), int(row[1])) not in existing
        ]

    def _actual_history(
        self,
        *,
        committed: ObserverPosition,
        verdict: Any,
        episode: int,
        boundary: datetime,
    ) -> list[tuple[Any, ...]]:
        """由**已提交前态**推进的实际观察 History（只追加真实变化）。

        - 前态 == 本轮实际态 → 无行（不重复保存 retrospective 重算）。
        - 前态 != 本轮实际态 → 追加一行 ``前态 → 实际态``，``changed_at`` 取本轮评价边界
          （即我们真正观察到变化并据此改变判断的时点）。
        - 修订/恢复**不会**从历史里移除过去已发生的转换。
        """
        if committed.state == verdict.state:
            return []
        seq = 1 + max(
            (
                int(row["seq"])
                for row in self.store.history_rows()
                if int(row["episode"]) == int(episode)
            ),
            default=0,
        )
        return [
            (
                int(episode),
                seq,
                committed.state,
                verdict.state,
                to_iso(boundary) or "",
                tuple(verdict.supporting_evidence_ids or ())
                + tuple(verdict.counter_evidence_ids or ()),
                verdict.reason,
                {
                    **verdict.counters,
                    "insufficient_reasons": list(verdict.insufficient_reasons),
                    "veto_reasons": list(verdict.veto_reasons),
                    "strengthening_triggers": list(verdict.strengthening_triggers),
                    "weakening_triggers": list(verdict.weakening_triggers),
                    "core_premise_status": verdict.core_premise_status,
                    "history_origin": "actual_observation",
                    "state_before_committed": committed.state,
                },
            )
        ]

    def _record_failure(self, outcome: CycleOutcome) -> None:
        cycle = outcome.cycle
        position = outcome.position_before
        finished = self._clock()
        cycle.finished_at_utc = to_iso(finished) or cycle.finished_at_utc
        after = ObserverPosition(
            **{
                **position.__dict__,
                "last_cycle_seq": cycle.cycle_seq,
                "last_cycle_id": cycle.cycle_id,
                "last_attempt_at_utc": cycle.finished_at_utc,
                "consecutive_failures": position.consecutive_failures + 1,
                "last_error": cycle.error,
                "total_cycles": position.total_cycles + 1,
                "backlog_versions": cycle.backlog_versions,
            }
        )
        try:
            self.store.commit_cycle(
                position=after,
                expected_epoch=position.commit_epoch,
                cycle=cycle,
                replace_content=False,
                updated_at_utc=cycle.finished_at_utc,
            )
        except ShadowStoreError:  # pragma: no cover - 失败记录失败不再升级
            logger.exception("无法记录失败轮次")
        outcome.position_after = after


# ---------- 辅助 -----------------------------------------------------------


def _config_hash(theme: ThemeDefinition) -> str:
    return sha256_hex(json_dumps(theme.model_dump(mode="json")), 32)


def _code_identity() -> str:
    """检查点绑定的代码/合同身份（可恢复；不做 git 依赖）。"""
    return sha256_hex(
        "|".join(
            [
                "tte2-shadow-v4-source-order",
                "news_deduper_full",
                "thresholds:3/2/2",
                "reuse:evaluate_timeline",
            ]
        ),
        32,
    )


def _source_fingerprint(
    visible: "_Visible",
    story_links: dict[str, Any],
    provenance: dict[str, Any],
) -> str:
    """变化签名：NewsItem 版本 + 实际读取的 provenance/observations + Alert 版本绑定。

    比旧的 `provenance_fingerprint` 更宽：只改元数据（article_state 版本绑定、
    observations、Alert 时间、Story 链接）也会触发派生重评。
    """
    payload: list[Any] = []
    for item in visible.items:
        link = story_links.get(item.id)
        prov = provenance.get(item.id)
        payload.append(
            [
                item.id,
                visible.version_of.get(item.id) or item.content_version(),
                item.provider,
                item.title,
                to_iso(item.published_at_utc),
                to_iso(item.persisted_at_utc),
                getattr(link, "content_version", None),
                getattr(link, "evaluated_at_utc", None),
                getattr(link, "first_observed_at_utc", None),
                getattr(link, "event_id", None),
                list(getattr(prov, "observation_providers", ()) or ()),
                list(getattr(prov, "observation_first_seen_at", ()) or ()),
                list(getattr(prov, "observation_original_urls", ()) or ()),
            ]
        )
    return sha256_hex(json_dumps(payload), 64)


def _contribution_payload(contribution: Contribution) -> dict[str, Any]:
    return {
        "evidence_id": contribution.evidence_id,
        "theme_id": contribution.theme_id,
        "story_id": contribution.story_id,
        "source_event_id": contribution.source_event_id,
        "root_kind": contribution.root_kind,
        "root_identity": contribution.root_identity,
        "claim_id": contribution.claim_id,
        "fact_key": contribution.fact_key,
        "fact_group": contribution.fact_group,
        "family": contribution.family,
        "direction": contribution.direction,
        "fact": contribution.fact,
        "known_at": to_iso(contribution.known_at),
        "known_at_basis": contribution.known_at_basis,
        "known_at_reason": contribution.known_at_reason,
        "published_at": to_iso(contribution.published_at),
        "original_source": contribution.original_source,
        "provider_sources": list(contribution.provider_sources),
        "transport_sources": list(contribution.transport_sources),
        "affected_entities": list(contribution.affected_entities),
        "quality_tier": contribution.quality_tier,
        "evidence_status": contribution.evidence_status,
        "expires_at": to_iso(contribution.expires_at),
        "independence_status": contribution.independence_status,
        "independence_reason": contribution.independence_reason,
        "core_premise": contribution.core_premise,
        "counter_outcome": contribution.counter_outcome,
        "important_counter": bool(contribution.important_counter),
        "uncertain": bool(contribution.uncertain),
        "post_hoc": bool(contribution.post_hoc),
        "ttl_hours": float(contribution.ttl_hours),
        "article_ids": list(contribution.article_ids),
        "content_versions": list(contribution.content_versions),
        "source_url": contribution.source_url,
        "pre_post_class": contribution.pre_post_class,
        "confidence": contribution.confidence,
        "confidence_basis": contribution.confidence_basis,
        "lineage": contribution.lineage,
    }


def _evidence_rows(contributions: Sequence[Contribution]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for contribution in contributions:
        payload = _contribution_payload(contribution)
        rows.append({**payload, "payload": payload})
    return rows


def _thesis_payload(verdict: Any, state: str, episode: int) -> dict[str, Any] | None:
    """当前 Thesis 的可复核快照（顶层与 payload 都带有效支持/反证集合）。"""
    if verdict is None:
        return None
    supporting = list(verdict.supporting_evidence_ids)
    contradicting = list(verdict.counter_evidence_ids)
    payload = {
        "state": state,
        "episode": episode,
        "reason": verdict.reason,
        "counters": dict(verdict.counters),
        "supporting_evidence_ids": supporting,
        "counter_evidence_ids": contradicting,
        "active_families": list(verdict.active_families),
        "core_premise_status": dict(verdict.core_premise_status),
        "insufficient_reasons": list(verdict.insufficient_reasons),
        "veto_reasons": list(verdict.veto_reasons),
        "strengthening_triggers": list(verdict.strengthening_triggers),
        "weakening_triggers": list(verdict.weakening_triggers),
        "invalidated_by_evidence_id": verdict.invalidated_by_evidence_id,
        "window_structure": verdict.window_structure,
    }
    return {
        **payload,
        "supporting": supporting,
        "contradicting": contradicting,
        "payload": payload,
    }


def _failure_reason(error: BaseException) -> str:
    """失败原因分类前缀（便于审计区分来源/配置/计算失败）。"""
    name = type(error).__name__
    if name == "ShadowSourceUnavailable":
        return f"source_unavailable:{error}"
    if name == "ShadowConfigMismatch":
        return f"config_incompatible:{error}"
    if name == "ShadowPathConflict":
        return f"path_conflict:{error}"
    return f"cycle_failed:{name}:{error}"


def _earliest_known_at(contributions: Sequence[Contribution]) -> datetime | None:
    moments = [
        contribution.known_at
        for contribution in contributions
        if contribution.known_at is not None
        and contribution.direction == "supports"
        and counts_toward_state(contribution)
    ]
    return min(moments) if moments else None


def _derive_period_start(
    *,
    contributions: Sequence[Contribution],
    state: str,
    boundary: datetime,
    previous: datetime | None,
) -> datetime:
    """（备用）按当前实际态推导 period 起点；主路径已改为逐字沿用父版推进。"""
    if state == "invalidated":
        return boundary
    if state in {"forming", "strengthening"}:
        earliest = _earliest_known_at(contributions)
        if earliest is not None:
            return earliest
    return previous or _earliest_known_at(contributions) or boundary


def run_loop(
    observer: "ShadowObserver",
    *,
    enabled: bool,
    interval_seconds: float,
    max_cycles: int | None,
    stop: Any = None,
    sleep: Any = None,
) -> list[CycleOutcome]:
    """有限轮次 / 可停止的持续入口（开发只在临时或冻结副本上跑）。"""
    sleeper = sleep or time.sleep
    outcomes: list[CycleOutcome] = []
    count = 0
    while max_cycles is None or count < int(max_cycles):
        if stop is not None and stop():
            break
        outcomes.append(observer.observe_once(enabled=enabled))
        count += 1
        if max_cycles is not None and count >= int(max_cycles):
            break
        if stop is not None and stop():
            break
        sleeper(max(0.0, float(interval_seconds)))
    return outcomes
