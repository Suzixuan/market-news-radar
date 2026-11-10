"""TTE0/TTE1 引擎：把只读输入桥接 + 提取 + 独立性 + 状态机 + 派生持久化串起来。

- 默认关闭：只有调用方显式 ``enabled=True`` 才会聚合；``enabled=False`` 时
  不提取、不建 State、不写 History、不产生 Theme 消息/outbox，也不改变单事件结果。
- 不接 main / worker / provider；不调用 AI / Telegram / 价格模块。
- fail-open：单个 theme 配置无效或提取异常只记录到该 theme 的审计结果，
  不抛出到原链（调用方在 CLI 层决定是否把错误写进报告）。
"""

from __future__ import annotations

import logging
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Sequence

from app.models.news import NewsItem
from app.themes.config import ThemeDefinition, TteConfigError, load_theme_definition
from app.themes.extractor import match_theme
from app.themes.independence import (
    EconomyCandidate,
    IndependenceResult,
    RejectedClaim,
    build_contributions,
)
from app.themes.input_bridge import (
    ReplayInputs,
    known_at_for_article,
    load_replay_inputs,
    provenance_fingerprint,
    provenance_summary,
)
from app.themes.models import (
    ArticleRecord,
    Contribution,
    KnownAt,
    StoryView,
    to_iso,
)
from app.themes.state_machine import counts_toward_state, evaluate, tick_times
from app.themes.store import ThemeStore

logger = logging.getLogger("mnr.themes.engine")


@dataclass
class ThemeRunResult:
    theme_id: str
    enabled: bool
    verdicts: list[tuple[str, Any, str]] = field(default_factory=list)
    history: list[tuple[Any, ...]] = field(default_factory=list)
    contributions: list[Contribution] = field(default_factory=list)
    articles: list[ArticleRecord] = field(default_factory=list)
    stories: list[StoryView] = field(default_factory=list)
    rejected: list[RejectedClaim] = field(default_factory=list)
    economy_candidates: list[EconomyCandidate] = field(default_factory=list)
    counters: dict[str, int] = field(default_factory=dict)
    folded_syndication: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    final_state: str = "inactive"
    final_episode: int = 1


def materialize_articles(
    *,
    theme: ThemeDefinition,
    inputs: ReplayInputs,
) -> tuple[list[ArticleRecord], list[StoryView]]:
    """把既有 NewsItem 投影成 TTE 侧 Article（含 known_at 审计与 pre/post 分类）。"""
    records: list[ArticleRecord] = []
    for item in inputs.articles:
        provenance = inputs.provenance.get(item.id)
        story_link = inputs.story_links.get(item.id)
        story_id = inputs.cluster_of_article.get(item.id, "cluster:v1:unknown")
        known_at, version_conflict = known_at_for_article(
            item=item,
            provenance=provenance,
            story_link=story_link,
            persisted_fallback=item.persisted_at_utc,
        )
        match = match_theme(theme, item)
        records.append(
            ArticleRecord(
                article_id=item.id,
                story_id=story_id,
                provider=item.provider,
                transport_source=(provenance.transport_source if provenance else item.source),
                published_at=item.published_at_utc,
                known_at=known_at,
                content_version=item.content_version(),
                match_reason=match.reason,
                pre_post_class=classify_pre_post(theme, item),
                evidence_status="isolated" if version_conflict else "observed",
                url=item.url,
                canonical_url=(provenance.canonical_url if provenance else None),
                title=item.title,
                raw_text=item.raw_text,
                related_symbols=tuple(item.related_symbols),
                matched_entities=match.entities,
                matched_relationship_id=match.relationship_id,
                relationship_candidate=match.relationship_candidate,
                version_conflict=version_conflict,
            )
        )
    return records, list(inputs.stories)


def classify_pre_post(theme: ThemeDefinition, item: NewsItem) -> str:
    """没有可靠 ``move_start_at`` → pre/post 一律 UNKNOWN；只识别 post-hoc 评论稿。

    本轮不接价格模块、不调用检测器、不推断异动起点。
    """
    from app.themes.extractor import is_post_hoc

    if is_post_hoc(theme, item.title or "", item.raw_text or ""):
        return "POST_HOC_COMMENTARY"
    return "UNKNOWN"


def run_theme(
    *,
    theme: ThemeDefinition,
    inputs: ReplayInputs,
    enabled: bool,
) -> ThemeRunResult:
    """执行单个 theme 的离线聚合（不落库）。"""
    result = ThemeRunResult(theme_id=theme.theme_id, enabled=bool(enabled))
    try:
        articles, stories = materialize_articles(theme=theme, inputs=inputs)
    except Exception as error:  # pragma: no cover - 防御性隔离
        result.errors.append(f"materialize_failed:{error}")
        return result
    result.articles = articles
    result.stories = stories
    if not enabled:
        result.final_state = "inactive"
        result.counters = {
            "aggregation_calls": 0,
            "evidence_total": 0,
            "history_rows": 0,
            "theme_telegram_calls": 0,
            "theme_outbox_rows": 0,
        }
        return result

    independence: IndependenceResult = build_contributions(
        theme=theme,
        items=inputs.articles,
        articles=articles,
        stories=stories,
        story_of_article=inputs.cluster_of_article,
        ttl_hours_for=theme.ttl_for,
        isolated_article_ids=frozenset(
            record.article_id
            for record in articles
            if record.version_conflict or not record.known_at.usable
        ),
    )
    result.contributions = independence.contributions
    result.rejected = independence.rejected
    result.economy_candidates = independence.economy_candidates
    result.folded_syndication = independence.folded_syndication
    result.counters = {**independence.counters, "aggregation_calls": 1}

    verdicts, history, final_state, final_episode = evaluate_timeline(
        theme=theme,
        contributions=independence.contributions,
        as_of_end=inputs.as_of,
        as_of_start=getattr(inputs, "as_of_start", None),
    )
    result.verdicts = verdicts
    result.history = history
    result.final_state = final_state
    result.final_episode = final_episode
    result.counters["history_rows"] = len(history)
    result.counters["snapshots"] = len(verdicts)
    result.counters["theme_telegram_calls"] = 0
    result.counters["theme_outbox_rows"] = 0
    return result


def evaluate_timeline(
    *,
    theme: ThemeDefinition,
    contributions: Sequence[Contribution],
    as_of_end: datetime,
    as_of_start: datetime | None = None,
) -> tuple[list[tuple[str, Any, str]], list[tuple[Any, ...]], str, int]:
    """按事件时间 tick 推进状态机，返回 (verdicts, history, final_state, final_episode)。

    - tick 只覆盖 ``[as_of_start, as_of_end]``：**绝不输出 end 之后的状态/事实**，
      且窗口退出 / TTL 到期也会推进 clock（无新闻时同样准确过期）。
    - ``as_of_start`` 是**输出下界**，不是"清空历史"：起点状态、episode 与已计事实
      来自截至 ``as_of_start`` 的历史基线（首条快照准确表示该基线，不回填 start 前 History）。
    - strengthening 只承认上一次判定之后新到达的事实（``new_since``）。
    """
    ticks = tick_times(
        contributions,
        as_of_end,
        primary_window_hours=float(theme.windows.primary_hours),
    )
    verdicts: list[tuple[str, Any, str]] = []
    history: list[tuple[Any, ...]] = []
    seq_by_episode: dict[int, int] = {}
    started_at: str | None = None
    last_changed_at: str | None = None
    episode_closed = False

    if as_of_start is not None:
        ticks = sorted(set(ticks) | {as_of_start})
    period_start = ticks[0] if ticks else as_of_end
    state = "inactive"
    episode = 1
    previous_tick: datetime | None = None

    for moment in ticks:
        as_of = to_iso(moment)
        assert as_of is not None
        previous_episode = episode
        verdict = evaluate(
            theme=theme,
            contributions=contributions,
            as_of=moment,
            period_start=period_start,
            episode=episode,
            previous_state=state,
            previous_episode=previous_episode,
            new_since=previous_tick,
        )
        new_episode = int(verdict.counters.get("episode", episode))
        if episode_closed and verdict.state == "forming":
            new_episode = episode + 1
            verdict.counters["episode"] = new_episode
            episode_closed = False
        if new_episode != episode:
            episode = new_episode
            forming = [
                contribution
                for contribution in contributions
                if contribution.known_at is not None
                and contribution.known_at <= moment
                and contribution.known_at >= period_start
                and contribution.direction == "supports"
                and counts_toward_state(contribution)
            ]
            period_start = (
                min(c.known_at for c in forming if c.known_at is not None)
                if forming
                else moment
            )
            started_at = to_iso(period_start)

        changed = verdict.state != state or new_episode != previous_episode
        if changed:
            if started_at is None:
                started_at = as_of
            last_changed_at = as_of
        verdict.counters["last_changed_at_utc"] = last_changed_at
        verdict.counters["thesis_started_at_utc"] = started_at
        if changed:
            seq = seq_by_episode.get(episode, 0) + 1
            seq_by_episode[episode] = seq
            trigger_ids = _trigger_ids(state, verdict)
            reason = verdict.reason
            history_row = (
                episode,
                seq,
                state,
                verdict.state,
                as_of,
                trigger_ids,
                reason,
                {
                    **verdict.counters,
                    "insufficient_reasons": list(verdict.insufficient_reasons),
                    "veto_reasons": list(verdict.veto_reasons),
                    "strengthening_triggers": list(verdict.strengthening_triggers),
                    "weakening_triggers": list(verdict.weakening_triggers),
                    "core_premise_status": verdict.core_premise_status,
                },
            )
            if as_of_start is None or moment >= as_of_start:
                history.append(history_row)
            state = verdict.state
            if state == "invalidated":
                episode_closed = True
                # 已推翻episode的旧支持不能在反证退出后被自动复用。
                period_start = moment
        if as_of_start is None or moment >= as_of_start:
            verdicts.append((as_of, verdict, episode))
        previous_tick = moment
    return verdicts, history, state, episode


def _trigger_ids(old_state: str, verdict: Any) -> list[str]:
    """状态变化的触发 evidence：优先新增/反证，其次当前支持链。"""
    candidates: list[str] = []
    if verdict.invalidated_by_evidence_id:
        candidates.append(verdict.invalidated_by_evidence_id)
    if verdict.state in {"weakening", "invalidated"}:
        candidates.extend(verdict.counter_evidence_ids)
    if verdict.state in {"forming", "strengthening"}:
        candidates.extend(verdict.supporting_evidence_ids)
    if not candidates:
        candidates.extend(verdict.supporting_evidence_ids)
        candidates.extend(verdict.counter_evidence_ids)
    return sorted(set(candidates))


def persist_theme_run(
    *,
    store: ThemeStore,
    result: ThemeRunResult,
    theme: ThemeDefinition,
    run_id: str,
    inputs: ReplayInputs,
    input_hashes: dict[str, str],
    enabled: bool,
) -> None:
    """把单个 theme 的运行结果写入派生库（单事务）。"""
    store.write_run(
        theme_id=theme.theme_id,
        run_id=run_id,
        inputs={
            "input_market_sha256": input_hashes.get("market.db", ""),
            "input_state_sha256": input_hashes.get("state.sqlite", ""),
            "input_fingerprint": provenance_fingerprint(inputs),
            "enabled": "true" if enabled else "false",
            "input_summary": _json_summary(provenance_summary(inputs)),
        },
        as_window={
            "start": to_iso(getattr(inputs, "as_of_start", None)) or (result.verdicts[0][0] if result.verdicts else to_iso(inputs.as_of)) or "",
            "end": to_iso(inputs.as_of) or "",
        },
        articles=result.articles,
        stories=result.stories,
        contributions=result.contributions,
        verdicts=result.verdicts,
        history=result.history,
        economy_candidates=[
            {
                "candidate_id": f"{candidate.article_id}:{candidate.detail}",
                "article_id": candidate.article_id,
                "story_id": candidate.story_id,
                "detail": candidate.detail,
            }
            for candidate in result.economy_candidates
        ],
    )


def _json_summary(value: Any) -> str:
    from app.themes.models import json_dumps

    return json_dumps(value)


def replay(
    *,
    theme: ThemeDefinition,
    inputs: ReplayInputs,
    store: ThemeStore,
    run_id: str,
    input_hashes: dict[str, str],
    enabled: bool,
) -> ThemeRunResult:
    """完整 loop：提取 → 独立性 → 状态机 → 派生持久化。"""
    result = run_theme(theme=theme, inputs=inputs, enabled=enabled)
    if not enabled:
        store.initialize()
        store.set_meta("enabled", "false")
        store.set_meta("aggregation_calls", "0")
        store.set_meta("run_id", run_id)
        return result
    store.initialize()
    persist_theme_run(
        store=store,
        result=result,
        theme=theme,
        run_id=run_id,
        inputs=inputs,
        input_hashes=input_hashes,
        enabled=enabled,
    )
    return result


def load_inputs(
    market_db: str,
    state_db: str,
    *,
    as_of: datetime,
) -> ReplayInputs:
    return load_replay_inputs(market_db, state_db, as_of=as_of)


__all__ = [
    "ReplayInputs",
    "ThemeRunResult",
    "TteConfigError",
    "load_inputs",
    "load_theme_definition",
    "materialize_articles",
    "replay",
    "run_theme",
    "evaluate_timeline",
    "traceback",
]
