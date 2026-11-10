"""来源独立性与 Evidence contribution 记账（原文 §4、§36、§37；任务包 §4.3）。

- transport provider（Yahoo / Alpaca / Finnhub）与 original source 分别记录：
  provider 不同不等于独立原始报告。
- 同原始披露的转载、多源转发、标题改写不增加独立贡献。
- 每个被计为 ``independent`` 的贡献都必须有“为何可计数”的可读理由。
- 无法证明来源独立时标 ``dependent`` / ``unknown``，绝不凭 provider 不同就判独立。
- 同一原始事件 + 同一原子事实只算一次；同报告不同事实可保存多个 Evidence，
  但保留依赖关系，不把一句话拆给多个 family 刷门槛。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable

from app.models.news import NewsItem, normalized_title
from app.themes.config import ThemeDefinition
from app.themes.extractor import (
    RootSource,
    extract_claims_for_article,
    fact_stem,
    match_theme,
    resolve_root_source,
    should_extract,
)
from app.themes.models import (
    ArticleRecord,
    Claim,
    Contribution,
    KnownAt,
    StoryView,
    stable_id,
    to_iso,
)

QUALITY_ORDER: dict[str, int] = {
    "UNKNOWN": 0,
    "LOW": 1,
    "MEDIUM": 2,
    "HIGH": 3,
    "PRIMARY": 4,
}


@dataclass
class RejectedClaim:
    """不进入 Evidence 的提取结果（保留审计痕迹）。"""

    article_id: str
    story_id: str
    claim_id: str
    fact_key: str
    family: str
    reason: str
    fact_text: str = ""


@dataclass
class EconomyCandidate:
    article_id: str
    story_id: str
    detail: str


@dataclass
class IndependenceResult:
    contributions: list[Contribution] = field(default_factory=list)
    rejected: list[RejectedClaim] = field(default_factory=list)
    economy_candidates: list[EconomyCandidate] = field(default_factory=list)
    articles: list[ArticleRecord] = field(default_factory=list)
    counters: dict[str, int] = field(default_factory=dict)
    folded_syndication: list[dict[str, Any]] = field(default_factory=list)


def _quality_for(claim: Claim, root: RootSource, transport: str, theme: ThemeDefinition) -> str:
    analyst_transport = any(
        hint.lower() in transport.lower() for hint in theme.analyst_transport_hints
    )
    if root.kind == "official_disclosure":
        return "PRIMARY"
    if root.kind == "declared_upstream":
        if root.identity and root.declared_source and "unspecified" not in root.declared_source:
            # 明确归因分析平台（SeekingAlpha 等）的稿件仍只是分析师层级。
            return "MEDIUM" if analyst_transport else "HIGH"
        return "MEDIUM"
    if root.kind == "self_report":
        if analyst_transport:
            return "MEDIUM" if QUALITY_ORDER[claim.quality_tier] > 2 else claim.quality_tier
        return "HIGH" if claim.quality_tier == "PRIMARY" else claim.quality_tier
    return "UNKNOWN"


def _independence_for(root: RootSource, transport: str, theme: ThemeDefinition) -> tuple[str, str]:
    transport_hinted = any(
        hint.lower() in transport.lower() for hint in theme.upstream_transport_hints
    )
    if root.kind == "official_disclosure":
        return (
            "independent",
            f"root={root.kind} ({root.identity}) basis={root.basis}："
            "可审计的官方/公司披露，作为独立原始事件计数",
        )
    if root.kind == "declared_upstream":
        if root.identity and root.declared_source and "unspecified" not in root.declared_source:
            return (
                "independent",
                f"root={root.kind} ({root.declared_source}) basis={root.basis}："
                "文本/URL 明确归因的原始报告，转载媒体不计独立",
            )
        return (
            "unknown",
            "已声明品牌但缺少具体原始报告身份：不能证明来源独立",
        )
    if root.kind == "self_report":
        if transport_hinted:
            return (
                "unknown",
                f"transport={transport or 'unknown'} 属聚合转载体且无声明原始来源："
                "无法证明来源独立，不计独立贡献",
            )
        return (
            "independent",
            f"root={root.kind} ({root.identity}) basis={root.basis}："
            "非聚合转载体的一手/独立报道，作为独立原始事件计数",
        )
    return (
        "unknown",
        f"transport={transport or 'unknown'} 为聚合转载体且无任何原始来源证据："
        "按 unknown 处理，不伪造跨源清单",
    )


def build_contributions(
    *,
    theme: ThemeDefinition,
    items: Iterable[NewsItem],
    articles: list[ArticleRecord],
    stories: list[StoryView],
    story_of_article: dict[str, str],
    ttl_hours_for,
    isolated_article_ids: frozenset[str] = frozenset(),
) -> IndependenceResult:
    """从既有 NewsItem / Story 构建去重后的 Evidence contributions。

    ``isolated_article_ids``：内容版本与观察/Alert 快照冲突、或 known_at 不绑定当前
    版本的 article；这些 article 的 Claim **只留审计、不进贡献准入**（不推动状态）。
    """
    result = IndependenceResult()
    article_by_id = {record.article_id: record for record in articles}
    story_by_id = {story.story_id: story for story in stories}

    # (article_id, fact_key) -> 合并桶
    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    order: list[tuple[str, str]] = []

    for item in items:
        record = article_by_id.get(item.id)
        if record is None:
            continue
        match = match_theme(theme, item)
        if not should_extract(match):
            if match.relationship_candidate:
                result.economy_candidates.append(
                    EconomyCandidate(
                        article_id=item.id,
                        story_id=record.story_id,
                        detail=match.relationship_candidate,
                    )
                )
            result.rejected.append(
                RejectedClaim(
                    article_id=item.id,
                    story_id=record.story_id,
                    claim_id="",
                    fact_key="",
                    family="UNKNOWN",
                    reason=f"theme_not_matched:{match.reason}",
                )
            )
            continue
        claims = extract_claims_for_article(theme, item, match)
        if not claims:
            result.rejected.append(
                RejectedClaim(
                    article_id=item.id,
                    story_id=record.story_id,
                    claim_id="",
                    fact_key="",
                    family="UNKNOWN",
                    reason="no_atomic_fact_extracted",
                )
            )
            continue
        for claim in claims:
            if item.id in isolated_article_ids:
                # 版本冲突 / 非本版本已知时间：**不进入贡献准入**，只留审计原因。
                result.rejected.append(
                    RejectedClaim(
                        article_id=item.id,
                        story_id=record.story_id,
                        claim_id=claim.claim_id,
                        fact_key=claim.fact_key,
                        family=claim.family,
                        reason="version_conflict_isolated:"
                        + (record.version_conflict or "not_version_bound"),
                        fact_text=claim.fact_text,
                    )
                )
                continue
            root = resolve_root_source(theme, item, claim)
            quality = _quality_for(claim, root, record.transport_source, theme)
            status, reason = _independence_for(root, record.transport_source, theme)
            key = (item.id, claim.fact_key)
            source_event_id = _source_event_id(root, claim)
            if key not in buckets:
                buckets[key] = {
                    "claim": claim,
                    "root": root,
                    "quality": quality,
                    "independence": status,
                    "independence_reason": reason,
                    "source_event_id": source_event_id,
                    "fact_group": _fact_group_id(source_event_id, claim.family, claim),
                    "article_ids": [],
                    "content_versions": [],
                    "providers": [],
                    "transports": [],
                    "known_at": [],
                    "story_ids": [],
                    "entities": set(),
                }
                order.append(key)
            bucket = buckets[key]
            bucket["article_ids"].append(item.id)
            bucket["content_versions"].append(item.content_version())
            bucket["providers"].append(item.provider)
            bucket["transports"].append(record.transport_source)
            bucket["known_at"].append(record.known_at)
            bucket["story_ids"].append(record.story_id)
            bucket["entities"].update(match.entities)

    # 跨 provider / 跨文章的同一原子事实折叠为一个贡献（保留 lineage）。
    for index, key in enumerate(order):
        bucket = buckets[key]
        claim: Claim = bucket["claim"]
        root: RootSource = bucket["root"]
        story_id = _pick_story(bucket["story_ids"], story_by_id)
        known_at = _pick_known_at(bucket["known_at"])
        first_article = article_by_id[bucket["article_ids"][0]]
        ttl = float(ttl_hours_for(claim.family))
        expires_at = None
        if known_at.usable and known_at.at is not None:
            from datetime import timedelta

            expires_at = known_at.at + timedelta(hours=ttl)
        # evidence_id 必须在**同一 as-of 快照内唯一**：加入序号，避免跨文章/跨
        # provider 展开出的不同事实因为 (event, family) 相同而共用 ID 并互相覆盖。
        evidence_id = stable_id(
            "tev:",
            theme.theme_id,
            bucket["source_event_id"],
            claim.fact_key,
            claim.family,
            str(index),
        )
        contribution = Contribution(
            evidence_id=evidence_id,
            theme_id=theme.theme_id,
            story_id=story_id,
            source_event_id=bucket["source_event_id"],
            root_kind=root.kind,
            root_identity=root.identity,
            claim_id=claim.claim_id,
            fact_key=claim.fact_key,
            family=claim.family,
            direction=claim.direction,
            fact=claim.fact_text,
            known_at=known_at.at,
            known_at_basis=known_at.basis,
            known_at_reason=known_at.reason,
            published_at=first_article.published_at,
            provider_received_at=None,
            original_source=root.declared_source,
            provider_sources=tuple(sorted(set(bucket["providers"]))),
            transport_sources=tuple(sorted({value for value in bucket["transports"] if value})),
            affected_entities=tuple(sorted(bucket["entities"])),
            confidence="unknown",
            confidence_basis="no_model_no_probability_estimate",
            quality_tier=bucket["quality"],
            evidence_status="unknown" if bucket["independence"] == "unknown" else "active",
            expires_at=expires_at,
            independence_status=bucket["independence"],
            independence_reason=bucket["independence_reason"],
            core_premise=claim.core_premise,
            counter_outcome=claim.counter_outcome,
            important_counter=claim.important_counter,
            pre_post_class=first_article.pre_post_class,
            fact_group=bucket["fact_group"],
            article_ids=tuple(sorted(set(bucket["article_ids"]))),
            content_versions=tuple(sorted(set(bucket["content_versions"]))),
            lineage={
                "story_ids": sorted(set(bucket["story_ids"])),
                "providers": sorted(set(bucket["providers"])),
                "transports": sorted({value for value in bucket["transports"] if value}),
                "root_basis": root.basis,
                "claim_source_kind": claim.source_kind,
                "matched_rule": claim.matched_rule,
                "counter_outcome": claim.counter_outcome,
                "known_at_basis_values": sorted(
                    {value.basis for value in bucket["known_at"]}
                ),
                "syndicated_article_count": len(set(bucket["article_ids"])),
            },
            source_url=first_article.url,
            uncertain=claim.uncertain,
            post_hoc=claim.post_hoc,
            ttl_hours=ttl,
        )
        if len(set(bucket["article_ids"])) > 1 or len(set(bucket["providers"])) > 1:
            result.folded_syndication.append(
                {
                    "evidence_id": evidence_id,
                    "fact_key": claim.fact_key,
                    "family": claim.family,
                    "article_ids": sorted(set(bucket["article_ids"])),
                    "providers": sorted(set(bucket["providers"])),
                    "source_event_id": bucket["source_event_id"],
                    "independence_status": bucket["independence"],
                }
            )
        result.contributions.append(contribution)

    result.contributions.sort(key=lambda value: (to_iso(value.known_at) or "", value.evidence_id))
    _collapse_same_claim(result.contributions, result.folded_syndication)
    # supersession **不再**在构建期永久改写过去；改为 as-of 感知
    # （见 `supersession_effective_at`），由状态机在每个 as-of 计算可见性。
    _apply_contradiction_links(result.contributions)
    result.counters = _counters(result)
    return result


#: 同一原子事实判定的词干相似度阈值（保守：明显改写才折叠，不同事实保持分开）。
_FACT_STEM_OVERLAP = 0.6
_FACT_STEM_TOKENS = 8


def _stem_tokens(contribution: Contribution) -> frozenset[str]:
    return frozenset(normalized_title(contribution.fact).split()[:_FACT_STEM_TOKENS])


def _claim_identity(contribution: Contribution) -> str:
    """同一原子事实的跨 provider identity（**不含 fact_key 整句哈希**）。

    ``fact_key`` 含命中句子片段，同一原始报告被两家媒体改写时它会不同；但同一个
    source event 在同一 family 内也可能有**多个真正不同的原子事实**。因此这里用
    ``(source_event_id, family, affected_entities, counter_outcome, important)``
    再加**事实词干分组**（见 :func:`_fold_groups`）：
    词干 token 重叠达到阈值的贡献视为同一原子事实，只留一份 active。
    """
    entities = ",".join(sorted(contribution.affected_entities))
    return (
        f"{contribution.source_event_id}|{contribution.family}|{entities}|{contribution.direction}"
        f"|{contribution.counter_outcome or ''}"
        f"|{'important' if contribution.important_counter else ''}"
    )


def _fold_similarity(left: frozenset[str], right: frozenset[str]) -> float:
    """事实词干相似度（Jaccard，对长度差异不敏感）。"""
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _fold_groups(
    contributions: list[Contribution],
) -> list[tuple[str, list[Contribution]]]:
    """按 identity + 事实词干重叠做并查集分组（确定性）。"""
    buckets: dict[str, list[Contribution]] = {}
    for contribution in contributions:
        buckets.setdefault(_claim_identity(contribution), []).append(contribution)

    groups: list[tuple[str, list[Contribution]]] = []
    for identity, items in sorted(buckets.items()):
        if len(items) < 2:
            groups.append((f"{identity}#0", items))
            continue
        ordered = sorted(items, key=lambda value: value.evidence_id)
        parent = list(range(len(ordered)))

        def find(index: int) -> int:
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        def union(left: int, right: int) -> None:
            root_left, root_right = find(left), find(right)
            if root_left != root_right:
                parent[max(root_left, root_right)] = min(root_left, root_right)

        tokens = [_stem_tokens(item) for item in ordered]
        for i in range(len(ordered)):
            for j in range(i + 1, len(ordered)):
                if _fold_similarity(tokens[i], tokens[j]) >= _FACT_STEM_OVERLAP:
                    union(i, j)
        clustered: dict[int, list[Contribution]] = {}
        for index, item in enumerate(ordered):
            clustered.setdefault(find(index), []).append(item)
        for root in sorted(clustered):
            groups.append((f"{identity}#{root}", clustered[root]))
    return groups


def _collapse_same_claim(
    contributions: list[Contribution], folded: list[dict[str, Any]]
) -> None:
    """同一原始事件 + 同一 family 的重复贡献只保留一份（其余标 superseded）。

    - 参与折叠者保持 ``independence_status`` 不变（独立性是逐条贡献的审计），
      但状态机按 ``evidence_status`` 排除它们，因此不重复计数。
    - 保留哪一条是确定性的：先按 ``known_at``、再按 quality、最后按 ``evidence_id``。
    - 若组内存在 ``contradicts``，保留反证方向（保守），避免把反证折叠成支持。
    """
    groups: dict[str, list[Contribution]] = {}
    for identity, items in _fold_groups(contributions):
        if len(items) < 2:
            continue
        ordered = sorted(
            items,
            key=lambda value: (
                0 if value.direction == "contradicts" else 1,
                to_iso(value.known_at) or "",
                -QUALITY_ORDER.get(value.quality_tier, 0),
                value.evidence_id,
            ),
        )
        winner = ordered[0]
        losers = ordered[1:]
        for loser in losers:
            if loser.evidence_status == "unknown" and winner.evidence_status == "active":
                continue
            loser.evidence_status = "superseded"
            loser.superseded_by = winner.evidence_id
            loser.status_reason = (
                f"same_atomic_claim_as={winner.evidence_id}"
                f"（identity={identity}；同源同 family 重复稿折叠，不重复计数）"
            )
        if len({item.evidence_id for item in items}) > 1:
            folded.append(
                {
                    "kind": "same_atomic_claim",
                    "identity": identity,
                    "kept_evidence_id": winner.evidence_id,
                    "folded_evidence_ids": sorted(loser.evidence_id for loser in losers),
                    "article_ids": sorted(
                        {article for item in items for article in item.article_ids}
                    ),
                    "providers": sorted(
                        {provider for item in items for provider in item.provider_sources}
                    ),
                    "fact_keys": sorted({item.fact_key for item in items}),
                }
            )


def _pick_story(story_ids: list[str], story_by_id: dict[str, StoryView]) -> str:
    """折叠贡献的 Story 归属：优先 alert:... （authoritative），否则取字典序最小。"""
    unique = sorted(set(story_ids))
    for story_id in unique:
        if story_id.startswith("alert:"):
            return story_id
    return unique[0] if unique else "cluster:v1:unknown"


def _pick_known_at(values: list[KnownAt]) -> KnownAt:
    """折叠同一事实的多个观察：取最早可用时点；basis 用最保守者。"""
    usable = [value for value in values if value.usable and value.at is not None]
    if not usable:
        first = values[0]
        return KnownAt(
            at=None,
            basis="UNKNOWN",
            reason=f"折叠后无可用 known_at：{first.reason}",
            version_bound=False,
        )
    earliest = min(value.at for value in usable if value.at is not None)
    chip = [value for value in usable if value.at == earliest]
    basis = "EARLIEST_VERIFIED" if all(v.basis == "EARLIEST_VERIFIED" for v in chip) else "CONSERVATIVE_UPPER_BOUND"
    chosen = chip[0]
    return KnownAt(
        at=earliest,
        basis=basis,
        reason=(
            f"折叠 {len(set(values))} 个观察后取最早可用时点；{chosen.reason}"
        ),
        version_bound=all(v.version_bound for v in chip),
    )


def _source_event_id(root: RootSource, claim: Claim) -> str:
    """**具体原始报告/披露**的身份（不含原子事实）。

    ``root.identity`` 已经是具体报告身份（canonical URL / accession / 具名引述报告 /
    本文 canonical id），因此同品牌的**不同**披露得到不同 source_event，
    同一报告的转载共享同一个 source_event；无证据时为 ``srcevt:unknown``。
    """
    del claim
    if root.kind == "unknown" or not root.identity:
        return "srcevt:unknown"
    return stable_id("srcevt:v1:", root.kind, root.identity)


def _fact_group_id(source_event_id: str, family: str, claim: Claim) -> str:
    """原子事实分组：同一原始事件 + family 内共享词干前缀的事实归一组。"""
    return f"{source_event_id}|{family}|{fact_stem(claim.fact_text, token_budget=10)}"


def _supersession_pairs(
    contributions: Sequence[Contribution],
) -> dict[str, str]:
    """as-of 感知的 supersession：返回 ``{loser_id: winner_id}``。

    只在**同一 ``fact_group``**（同一原始事件 + family + 同一事实词干）内比较，
    且 winner 必须是更高质量、``known_at`` 更晚的**同期**事实：
    - 不跨事实比较（避免把一条独立事实的错误版本化）；
    - 不预先永久删掉过去的 active 事实——真正的可见性由 ``seen_losers(as_of)`` 决定；
    - 未来到达的更高质量版本只在它自己到达之后才生效。
    """
    groups: dict[str, list[Contribution]] = {}
    for contribution in contributions:
        if contribution.independence_status != "independent":
            continue
        if contribution.family == "COUNTER_EVIDENCE":
            continue
        if not contribution.fact_group:
            continue
        groups.setdefault(contribution.fact_group, []).append(contribution)

    pairs: dict[str, str] = {}
    for items in groups.values():
        if len(items) < 2:
            continue
        ordered = sorted(
            items,
            key=lambda value: (
                to_iso(value.known_at) or "",
                QUALITY_ORDER.get(value.quality_tier, 0),
                value.evidence_id,
            ),
        )
        for index, older in enumerate(ordered):
            best_later: Contribution | None = None
            for newer in ordered[index + 1 :]:
                if QUALITY_ORDER.get(newer.quality_tier, 0) <= QUALITY_ORDER.get(
                    older.quality_tier, 0
                ):
                    continue
                if to_iso(newer.known_at) == to_iso(older.known_at):
                    continue
                if best_later is None or (to_iso(newer.known_at) or "") < (
                    to_iso(best_later.known_at) or ""
                ):
                    best_later = newer
            if best_later is not None:
                pairs[older.evidence_id] = best_later.evidence_id
    return pairs


def supersession_effective_at(
    contributions: Sequence[Contribution], as_of: datetime
) -> dict[str, str]:
    """截至 ``as_of`` 已经生效的 ``{loser_id: winner_id}``。

    只有 winner 的 ``known_at <= as_of`` 时才生效：**未来信息不得倒改过去**。
    """
    pairs = _supersession_pairs(contributions)
    if not pairs:
        return {}
    by_id = {contribution.evidence_id: contribution for contribution in contributions}
    effective: dict[str, str] = {}
    for loser_id, winner_id in pairs.items():
        winner = by_id.get(winner_id)
        if winner is None or winner.known_at is None or winner.known_at > as_of:
            continue
        effective[loser_id] = winner_id
    return effective


def _apply_contradiction_links(contributions: list[Contribution]) -> None:
    """反证与支持证据的显式链接（保留反证，不丢）。"""
    by_premise: dict[str, list[Contribution]] = {}
    for contribution in contributions:
        if contribution.core_premise:
            by_premise.setdefault(contribution.core_premise, []).append(contribution)
    for items in by_premise.values():
        counters = [item for item in items if item.direction == "contradicts"]
        supporters = [item for item in items if item.direction == "supports"]
        for counter in counters:
            counter.contradicted_by = tuple(sorted(item.evidence_id for item in supporters))
            for supporter in supporters:
                supporter.contradicted_by = tuple(
                    sorted({*supporter.contradicted_by, counter.evidence_id})
                )


def _counters(result: IndependenceResult) -> dict[str, int]:
    contributions = result.contributions
    independent = [c for c in contributions if c.independence_status == "independent"]
    return {
        "evidence_total": len(contributions),
        "evidence_independent": len(independent),
        "evidence_dependent": sum(
            1 for c in contributions if c.independence_status == "dependent"
        ),
        "evidence_unknown_independence": sum(
            1 for c in contributions if c.independence_status == "unknown"
        ),
        "unknown_family": sum(1 for c in contributions if c.family == "UNKNOWN"),
        "counter_evidence": sum(1 for c in contributions if c.direction == "contradicts"),
        "post_hoc_suppressed": sum(1 for c in contributions if c.post_hoc),
        "superseded": sum(1 for c in contributions if c.evidence_status == "superseded"),
        "folded_syndication_groups": len(result.folded_syndication),
        "rejected_claims": len(result.rejected),
        "economy_candidates": len(result.economy_candidates),
        "independent_source_events": len(
            {c.source_event_id for c in independent if c.source_event_id != "srcevt:unknown"}
        ),
    }
