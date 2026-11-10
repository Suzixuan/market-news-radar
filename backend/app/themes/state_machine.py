"""Thesis 状态机（原文 §5、§16–§19；任务包 §4.4）。

冻结门槛（不得自行修改）：

```
forming: >=3 independent Evidence
     AND >=2 不同 family
     AND >=2 independent original/source events
     AND >=1 高价值 family（DEMAND/SUPPLY/PRICING/INVENTORY/CUSTOMER/CAPEX）
     AND 支持明显多于反证（透明结构条件 + 重要反证/核心 premise veto）
```

- 状态转换只按**主窗口**（默认 24h）的结构判定；6h/72h 只输出诊断结构，不拼门槛。
- ``UNKNOWN`` family、``unknown`` 独立性、``PRICE_CONFIRMATION``/``ROTATION`` 占位、
  ``UNKNOWN`` known_at 一律不推动状态。
- 证据自然到期 → ``inactive``（不足），**绝不**伪造 ``invalidated``。
- ``invalidated`` 必须记录 ``invalidated_by_evidence_id``，并关闭当前 episode；
  之后的新证据从 ``inactive`` 开始新 episode，可重新 forming。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable, Mapping, Sequence

from app.themes.config import ThemeDefinition
from app.themes.independence import QUALITY_ORDER
from app.themes.models import Contribution, Verdict, to_iso

HIGH_VALUE_FAMILIES: frozenset[str] = frozenset(
    {"DEMAND", "SUPPLY", "PRICING", "INVENTORY", "CUSTOMER", "CAPEX"}
)
IMPORTANT_TIERS: frozenset[str] = frozenset({"PRIMARY", "HIGH"})


def is_visible(contribution: Contribution, as_of: datetime) -> bool:
    """未来证据不得提前贡献；UNKNOWN known_at 永远不进 timeline。"""
    return contribution.known_at is not None and contribution.known_at <= as_of


def is_expired(contribution: Contribution, as_of: datetime) -> bool:
    return contribution.expires_at is not None and contribution.expires_at <= as_of


def counts_toward_state(contribution: Contribution) -> bool:
    """贡献准入（**独立 + family 可计 + 版本绑定 + 非终态**）。

    ``known_at`` 必须存在且 ``usable``（即绑定当前内容版本）；版本冲突或
    只有非绑定观察时间的事实**不推动状态**，只留审计。
    """
    known = contribution.known_at
    if known is None:
        return False
    if contribution.known_at_basis not in {"EARLIEST_VERIFIED", "CONSERVATIVE_UPPER_BOUND"}:
        return False
    return (
        contribution.independence_status == "independent"
        and contribution.direction in {"supports", "contradicts"}
        and not contribution.uncertain
        and contribution.family not in {"UNKNOWN", "PRICE_CONFIRMATION", "ROTATION"}
        and contribution.evidence_status in {"active", "contradicted"}
    )


def active_contributions(
    contributions: Iterable[Contribution],
    as_of: datetime,
    *,
    superseded_now: Mapping[str, str] | None = None,
) -> list[Contribution]:
    """as-of 时点可见的贡献。

    ``superseded_now`` 是"截至该 as-of 已生效"的 ``{loser_id: winner_id}``，
    由 :func:`app.themes.independence.supersession_effective_at` 计算：
    未来的更高质量版本不会倒改过去。
    """
    losers = superseded_now or {}
    output: list[Contribution] = []
    for contribution in contributions:
        if not is_visible(contribution, as_of):
            continue
        if contribution.evidence_id in losers:
            continue
        if contribution.evidence_status in {"superseded", "expired", "isolated"}:
            continue
        if is_expired(contribution, as_of):
            continue
        output.append(contribution)
    return sorted(output, key=lambda value: (to_iso(value.known_at) or "", value.evidence_id))


def is_premise_refutation(contribution: Contribution) -> bool:
    """``invalidated`` 的唯一准入条件：明确推翻核心 premise 的反证。

    仅有“重要的近期反证”（扩产、供给缓和信号等）**不得** invalidated，只能 weakening；
    这条区分由配置的 ``counter[].outcome`` 显式冻结，避免自造门槛。
    """
    return (
        contribution.direction == "contradicts"
        and contribution.counter_outcome == "premise_refutation"
        and contribution.core_premise is not None
        and contribution.quality_tier in IMPORTANT_TIERS
    )


def important_counter(contribution: Contribution) -> bool:
    """“重要反证”：命中配置显式声明的重要反证规则，质量为 PRIMARY/HIGH 且指向某条核心 premise。

    - ``counter_signal``（扩产、供给缓和信号等）→ 只允许 weakening，不 veto forming、不 invalidate；
    - ``premise_refutation`` → 允许 invalidated（另见 :func:`is_premise_refutation`）。
    """
    if contribution.direction != "contradicts":
        return False
    if contribution.quality_tier not in IMPORTANT_TIERS:
        return False
    return bool(contribution.important_counter and contribution.core_premise)


def premise_status(
    premise_id: str, contributions: Sequence[Contribution]
) -> str:
    """``intact`` / ``damaged`` / ``refuted`` / ``unsupported``。"""
    relevant = [c for c in contributions if c.core_premise == premise_id]
    if not relevant:
        return "unsupported"
    counters = [c for c in relevant if c.direction == "contradicts"]
    if any(is_premise_refutation(c) for c in counters):
        return "refuted"
    if any(important_counter(c) for c in relevant):
        return "damaged"
    return "intact"


def window_structure(
    theme: ThemeDefinition, contributions: Sequence[Contribution], as_of: datetime
) -> dict[str, Any]:
    """6h / 24h / 72h 三个结构窗口的诊断快照（不拼门槛）。"""
    if theme.windows.recent_hours <= 0:  # pragma: no cover - 配置已禁止
        raise ValueError("recent_hours 必须 > 0")
    output: dict[str, Any] = {}
    for label, hours in (
        ("recent_6h", theme.windows.recent_hours),
        ("primary_24h", theme.windows.primary_hours),
        ("background_72h", theme.windows.background_hours),
    ):
        lower = as_of - timedelta(hours=float(hours))
        subset = [
            c
            for c in contributions
            if c.known_at is not None and lower < c.known_at <= as_of
        ]
        countable = [c for c in subset if counts_toward_state(c)]
        output[label] = {
            "window_hours": float(hours),
            "lower_bound_utc": to_iso(lower),
            "upper_bound_utc": to_iso(as_of),
            "evidence_total": len(subset),
            "evidence_independent": len(countable),
            "families": sorted({c.family for c in countable}),
            "source_events": sorted({c.source_event_id for c in countable}),
            "counter_evidence": sum(1 for c in countable if c.direction == "contradicts"),
            "expired_in_window": sum(1 for c in subset if is_expired(c, as_of)),
        }
    return output


def evaluate(
    *,
    theme: ThemeDefinition,
    contributions: Sequence[Contribution],
    as_of: datetime,
    period_start: datetime,
    episode: int,
    previous_state: str = "inactive",
    previous_episode: int | None = None,
    new_since: datetime | None = None,
) -> Verdict:
    """计算 as-of 时点的状态判定（纯函数，可重放）。

    ``new_since``：上一次判定时点。strengthening 只承认 ``known_at > new_since``
    的**新到达**事实；``None`` 表示这是首个判定（无历史已计事实）。
    """
    from app.themes.independence import supersession_effective_at

    superseded_now = supersession_effective_at(contributions, as_of)
    all_active = active_contributions(contributions, as_of, superseded_now=superseded_now)
    countable = [c for c in all_active if counts_toward_state(c)]

    primary_hours = float(theme.windows.primary_hours)
    lower = as_of - timedelta(hours=primary_hours)
    in_window = [c for c in countable if c.known_at is not None and lower < c.known_at <= as_of]
    in_period = [c for c in in_window if c.known_at is not None and c.known_at >= period_start]

    supporting = [c for c in in_period if c.direction == "supports"]
    contradicting = [c for c in in_period if c.direction == "contradicts"]
    families = sorted({c.family for c in supporting})

    support_events = {c.source_event_id for c in supporting}
    counter_events = {c.source_event_id for c in contradicting}
    independent_events = support_events
    high_value_present = bool({c.family for c in supporting} & HIGH_VALUE_FAMILIES)
    important_counters = [c for c in contradicting if important_counter(c)]
    live_important_counters = [
        c for c in important_counters if c.evidence_status not in {"expired", "superseded"}
    ]

    support_dominates = len(support_events) >= 2 * max(1, len(counter_events))
    counters = {
        # Evidence与原始事件分别计数，门槛保持3条事实/2个事件。
        "independent_evidence": len(supporting),
        # 审计口径：独立 Evidence 条数（同源多事实会多于 source event 数）。
        "independent_contributions": len(in_period),
        "families": len(families),
        "independent_source_events": len(independent_events),
        "high_value_family_present": high_value_present,
        "supporting_evidence": len(supporting),
        "contradicting_evidence": len(contradicting),
        "supporting_source_events": len(support_events),
        "contradicting_source_events": len(counter_events),
        "important_counter_evidence": len(live_important_counters),
        "support_dominates": support_dominates,
        "primary_window_hours": primary_hours,
        "expired_total": sum(1 for c in contributions if is_expired(c, as_of)),
    }

    insufficient: list[str] = []
    if counters["independent_evidence"] < theme.min_independent_evidence:
        insufficient.append(
            f"independent_evidence {counters['independent_evidence']} < {theme.min_independent_evidence}"
        )
    if counters["families"] < theme.min_families:
        insufficient.append(f"families {counters['families']} < {theme.min_families}")
    if counters["independent_source_events"] < theme.min_independent_source_events:
        insufficient.append(
            "independent_source_events "
            f"{counters['independent_source_events']} < {theme.min_independent_source_events}"
        )
    if not high_value_present:
        insufficient.append("no high-value family contribution")
    if not support_dominates:
        insufficient.append(
            f"support_events {len(support_events)} 未明显多于 counter_events {len(counter_events)}"
        )

    veto_reasons: list[str] = []
    premise_refuting_counters = [c for c in live_important_counters if is_premise_refutation(c)]
    if premise_refuting_counters:
        # veto 只对**明确推翻核心 premise** 的反证生效；普通重要反证只参与 weakening。
        veto_reasons.append(
            "premise_refuting_counter="
            + ",".join(sorted(c.evidence_id for c in premise_refuting_counters))
        )

    refuted = [
        c
        for c in contradicting
        if is_premise_refutation(c) and c.evidence_status not in {"expired", "superseded"}
    ]
    premise_states = {
        premise.id: premise_status(premise.id, in_period)
        for premise in theme.core_premises
    }
    forming_ok = not insufficient and not veto_reasons

    episode_for_row = episode
    strengthening_triggers: list[str] = []
    weakening_triggers: list[str] = []
    invalidated_by: str | None = None

    if refuted:
        state = "invalidated"
        winner = sorted(refuted, key=lambda c: (to_iso(c.known_at) or "", c.evidence_id))[0]
        invalidated_by = winner.evidence_id
        reason = (
            f"核心 premise {winner.core_premise} 被 PRIMARY/HIGH 反证推翻；"
            f"invalidated_by_evidence_id={winner.evidence_id}"
        )
    elif previous_state == "invalidated" and forming_ok:
        state = "forming"
        episode_for_row = episode + 1
        reason = (
            f"上一 episode 已 invalidated；本 period 重新满足 forming 结构条件 "
            f"({counters['independent_evidence']} evidence / {counters['families']} families / "
            f"{counters['independent_source_events']} source events)"
        )
    elif not forming_ok:
        if previous_state in {"forming", "strengthening"}:
            state = "inactive"
            reason = (
                "支持结构不足，且不存在推翻核心 premise 的明确反证 → inactive（不足），"
                "不伪造 invalidated；原因：" + "；".join(insufficient or veto_reasons)
            )
        else:
            state = "inactive"
            reason = "未满足 forming 结构条件：" + "；".join(insufficient or veto_reasons)
        if live_important_counters and previous_state in {"forming", "strengthening"}:
            state = "weakening"
            weakening_triggers.append(
                "important_counter_without_premise_refutation="
                + ",".join(sorted(c.evidence_id for c in live_important_counters))
            )
            reason = (
                "出现新的重要反证但核心 premise 未被完全推翻 → weakening；重要反证："
                + ",".join(sorted(c.evidence_id for c in live_important_counters))
            )
    else:
        if previous_state in {"forming", "strengthening", "weakening"}:
            triggers = _strengthening_triggers(in_period, since=new_since, as_of=as_of)
            if live_important_counters:
                # 存在重要反证时，不得因同一时点的新增支持证据而 strengthening（不能自造加强）。
                state = "weakening"
                weakening_triggers.append(
                    "important_counter_without_premise_refutation="
                    + ",".join(sorted(c.evidence_id for c in live_important_counters))
                )
                reason = (
                    "出现新的重要反证但核心 premise 未被完全推翻 → weakening；重要反证："
                    + ",".join(sorted(c.evidence_id for c in live_important_counters))
                )
            elif triggers:
                state = "strengthening"
                strengthening_triggers = triggers
                reason = "新增独立高质量/官方证据 → strengthening：" + "；".join(triggers)
            elif previous_state == "weakening":
                state = "weakening"
                reason = "重要反证仍在，结构条件未完全失效 → 维持 weakening"
            else:
                state = previous_state
                reason = "结构条件未变，无新增独立高质量证据 → 状态不变"
        else:
            state = "forming"
            reason = (
                "满足 forming 结构条件："
                f"{counters['independent_evidence']} independent evidence / "
                f"{counters['families']} families / "
                f"{counters['independent_source_events']} independent source events / "
                f"high-value family present={high_value_present}"
            )

    if state == "invalidated":
        episode_for_row = episode
    elif episode_for_row == episode and previous_episode not in (None, episode):
        episode_for_row = previous_episode

    return Verdict(
        state=state,
        reason=reason,
        counters={**counters, "episode": episode_for_row, "period_start_utc": to_iso(period_start)},
        veto_reasons=tuple(veto_reasons),
        supporting_evidence_ids=tuple(sorted(c.evidence_id for c in supporting)),
        counter_evidence_ids=tuple(sorted(c.evidence_id for c in contradicting)),
        active_families=tuple(families),
        core_premise_status=premise_states,
        invalidated_by_evidence_id=invalidated_by,
        strengthening_triggers=tuple(strengthening_triggers),
        weakening_triggers=tuple(weakening_triggers),
        window_structure=window_structure(theme, contributions, as_of),
        insufficient_reasons=tuple(insufficient),
    )


def quality_rank(value: str) -> int:
    return QUALITY_ORDER.get(value, 0)


def _strengthening_triggers(
    in_period: Sequence[Contribution],
    *,
    since: datetime | None,
    as_of: datetime,
) -> list[str]:
    """strengthening 触发条件。

    只有**在 ``since`` 之后、``as_of`` 之前新到达**（``known_at``）的独立贡献才有资格，
    ``since`` 为 None（首个状态）时视为“该 tick 之前无任何已计事实”。

    允许：
    1. 新到达的 company/industry primary source（``quality_tier == PRIMARY``）；
    2. 新到达的独立高质量 family（``HIGH`` 及以上且该 family 此前未出现过）。

    **不允许**：重复评估、旧事实重扫、仅结束 tick、无新证据、
    ``LOW``/``MEDIUM`` 事实被当作“quality_upgrade”。
    """
    triggers: list[str] = []
    seen_families: set[str] = set()
    ordered = sorted(
        in_period, key=lambda value: (to_iso(value.known_at) or "", value.evidence_id)
    )
    for contribution in ordered:
        moment = contribution.known_at
        fresh = moment is not None and (since is None or moment > since) and moment <= as_of
        if contribution.direction == "contradicts":
            seen_families.add(contribution.family)
            continue
        if fresh and contribution.quality_tier in {"PRIMARY", "HIGH"}:
            if contribution.quality_tier == "PRIMARY" and contribution.core_premise:
                triggers.append(f"primary_source:{contribution.evidence_id}")
            elif contribution.family not in seen_families:
                triggers.append(
                    f"new_independent_high_quality_family:{contribution.family}:"
                    f"{contribution.evidence_id}"
                )
        seen_families.add(contribution.family)
    return sorted(set(triggers))


def tick_times(
    contributions: Sequence[Contribution],
    as_of_end: datetime,
    *,
    as_of_start: datetime | None = None,
    primary_window_hours: float | None = None,
    include_expiry: bool = True,
) -> list[datetime]:
    """事件时间 tick：**只覆盖可用窗口内**的时点，且绝不越过 ``as_of_end``。

    - 事实 tick：``as_of_start <= known_at <= as_of_end``；
    - 边界 tick（``include_expiry``）：每个贡献的 ``known_at + 主窗口`` 与 ``expires_at``，
      仅当落在 ``(as_of_start, as_of_end]`` 内——**无新闻时也要推进 clock**，
      这样窗口退出/TTL 到期不会被延迟到下一条新闻；
    - 末端 tick：``as_of_end`` 始终包含（保证结束时点被评估）。
    """
    lower = as_of_start
    moments: set[datetime] = set()
    for contribution in contributions:
        moment = contribution.known_at
        if moment is None:
            continue
        if moment > as_of_end:
            # 未来事实不得进入时间线
            continue
        if lower is None or moment >= lower:
            moments.add(moment)
        if not include_expiry:
            continue
        if primary_window_hours is not None:
            boundary = moment + timedelta(hours=float(primary_window_hours))
            if boundary <= as_of_end and (lower is None or boundary > lower):
                moments.add(boundary)
        expires = contribution.expires_at
        if expires is not None and expires <= as_of_end and (lower is None or expires > lower):
            moments.add(expires)
    if lower is not None and lower <= as_of_end:
        moments.add(lower)
    moments.add(as_of_end)
    return sorted(moment for moment in moments if moment <= as_of_end)
