"""TTE 派生模型（B 类：全部由现有事实确定性派生，不回写原库）。

- 本模块不依赖任何 Provider / Telegram / AI / 价格模块。
- 所有时间必须 UTC aware；无法确定时保持 ``None`` + ``UNKNOWN`` basis，绝不编造。
- `evidence_id` / `claim_id` / `source_event_id` / `story_id` 全部是确定性摘要，
  跨进程稳定（禁止 ``hash()``）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

#: 固定 family 集（原文 §7；``UNKNOWN`` 是内部待审出口，不能推动状态）
FAMILIES: tuple[str, ...] = (
    "DEMAND",
    "SUPPLY",
    "PRICING",
    "INVENTORY",
    "CAPEX",
    "CUSTOMER",
    "PRODUCT_MIX",
    "INDUSTRY",
    "ANALYST",
    "ROTATION",
    "PRICE_CONFIRMATION",
    "MACRO",
    "COUNTER_EVIDENCE",
    "UNKNOWN",
)

#: 可用于 forming 门槛计数的 family（``UNKNOWN`` 永远不计）
COUNTABLE_FAMILIES: frozenset[str] = frozenset(FAMILIES) - {"UNKNOWN"}

#: 本轮只有占位、不计算的 family（TTE3 才接价格）
PLACEHOLDER_FAMILIES: frozenset[str] = frozenset({"PRICE_CONFIRMATION", "ROTATION"})

DIRECTIONS: tuple[str, ...] = ("supports", "contradicts", "neutral", "uncertain")

EVIDENCE_STATUSES: tuple[str, ...] = ("active", "superseded", "expired", "contradicted")

QUALITY_TIERS: tuple[str, ...] = ("PRIMARY", "HIGH", "MEDIUM", "LOW", "UNKNOWN")

KNOWN_AT_BASES: tuple[str, ...] = (
    "EARLIEST_VERIFIED",
    "CONSERVATIVE_UPPER_BOUND",
    "UNKNOWN",
)

INDEPENDENCE_STATUSES: tuple[str, ...] = ("independent", "dependent", "unknown")

STATES: tuple[str, ...] = ("inactive", "forming", "strengthening", "weakening", "invalidated")

#: 用户可见状态（``inactive`` 为内部状态，不展示）
VISIBLE_STATES: frozenset[str] = frozenset({"forming", "strengthening", "weakening", "invalidated"})

PRE_POST_CLASSES: tuple[str, ...] = (
    "PRE_MOVE_EVIDENCE",
    "POST_MOVE_CONFIRMATION",
    "POST_HOC_COMMENTARY",
    "UNKNOWN",
)

Direction = Literal["supports", "contradicts", "neutral", "uncertain"]
IndependenceStatus = Literal["independent", "dependent", "unknown"]
KnownAtBasis = Literal["EARLIEST_VERIFIED", "CONSERVATIVE_UPPER_BOUND", "UNKNOWN"]


def sha256_hex(value: str, length: int = 32) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def stable_id(prefix: str, *parts: str, length: int = 24) -> str:
    return prefix + sha256_hex("|".join(str(part) for part in parts), length)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError("TTE 时间必须 timezone-aware")
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class KnownAt:
    """一个事实/文章的系统可知时点 + 证据强度。

    ``usable`` 是**准入条件**，不只是展示标签：

    - 必须有具体时点；
    - basis 必须是有证据的（``EARLIEST_VERIFIED`` 或 ``CONSERVATIVE_UPPER_BOUND``）；
    - 必须 ``version_bound``：即该时点确实绑定到**当前内容版本**。
      不绑定当前版本的旧 persisted/first_observed/冲突 evaluated **不能**当作
      当前事实的历史可知上界（否则会用旧观察时间给新正文伪造历史）。
    """

    at: datetime | None
    basis: KnownAtBasis
    reason: str
    version_bound: bool = False

    @property
    def usable(self) -> bool:
        return (
            self.at is not None
            and self.basis in {"EARLIEST_VERIFIED", "CONSERVATIVE_UPPER_BOUND"}
            and self.version_bound
        )


@dataclass
class StoryView:
    """既有 ``NewsDeduper.cluster`` 的投影（不新建 Story 算法）。"""

    story_id: str
    story_namespace: str
    representative_article_id: str
    member_article_ids: list[str] = field(default_factory=list)
    alert_event_id: str | None = None
    member_count: int = 0
    cluster_key: str | None = None
    note: str = ""
    #: Story 投影来源标签（TTE2 观察层审计用）：``news_deduper_full`` =
    #: 复用原 ``NewsDeduper`` 全量分组的 ``_build_stories`` 结果。
    #: 该字段只进审计与检查点，**不参与** Evidence/门槛计算。
    projection: str = "news_deduper_full"


@dataclass
class ArticleRecord:
    """TTE 侧 Article 派生视图（不改原 NewsItem）。"""

    article_id: str
    story_id: str
    provider: str
    transport_source: str
    published_at: datetime | None
    known_at: KnownAt
    content_version: str | None
    match_reason: str
    pre_post_class: str
    evidence_status: str
    url: str | None = None
    canonical_url: str | None = None
    title: str = ""
    raw_text: str | None = None
    related_symbols: tuple[str, ...] = ()
    matched_entities: tuple[str, ...] = ()
    matched_relationship_id: str | None = None
    relationship_candidate: str | None = None
    version_conflict: str | None = None


@dataclass
class Claim:
    """一个原子事实：Evidence 指事实，不指文章。"""

    claim_id: str
    fact_key: str
    fact_text: str
    family: str
    direction: Direction
    quality_tier: str
    original_source: str | None
    source_kind: str
    matched_rule: str
    core_premise: str | None = None
    counter_outcome: str | None = None
    important_counter: bool = False
    post_hoc: bool = False
    uncertain: bool = False


@dataclass
class Contribution:
    """Evidence contribution：一个 Claim 在一个 Story 中的一次贡献。"""

    evidence_id: str
    theme_id: str
    story_id: str
    source_event_id: str
    root_kind: str
    root_identity: str
    claim_id: str
    fact_key: str
    family: str
    direction: str
    fact: str
    known_at: datetime | None
    known_at_basis: str
    known_at_reason: str
    published_at: datetime | None
    provider_received_at: datetime | None
    original_source: str | None
    provider_sources: tuple[str, ...]
    transport_sources: tuple[str, ...]
    affected_entities: tuple[str, ...]
    confidence: str
    confidence_basis: str
    quality_tier: str
    evidence_status: str
    expires_at: datetime | None
    independence_status: str
    independence_reason: str
    core_premise: str | None
    counter_outcome: str | None
    important_counter: bool
    pre_post_class: str
    #: 同一原始事件 + family 内的**原子事实分组**（含词干 token 前缀）。
    #: 供 as-of 感知的 supersession 只在真正同一事实内比较，避免跨事实互相覆盖。
    fact_group: str = ""
    article_ids: tuple[str, ...] = ()
    content_versions: tuple[str, ...] = ()
    lineage: dict[str, Any] = field(default_factory=dict)
    source_url: str | None = None
    superseded_by: str | None = None
    contradicted_by: tuple[str, ...] = ()
    uncertain: bool = False
    post_hoc: bool = False
    ttl_hours: float = 72.0
    status_reason: str = ""

    def to_row(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "theme_id": self.theme_id,
            "story_id": self.story_id,
            "source_event_id": self.source_event_id,
            "root_kind": self.root_kind,
            "root_identity": self.root_identity,
            "claim_id": self.claim_id,
            "fact_key": self.fact_key,
            "fact_group": self.fact_group,
            "evidence_family": self.family,
            "direction": self.direction,
            "fact": self.fact,
            "known_at": to_iso(self.known_at),
            "known_at_basis": self.known_at_basis,
            "known_at_reason": self.known_at_reason,
            "published_at": to_iso(self.published_at),
            "provider_received_at": to_iso(self.provider_received_at),
            "original_source": self.original_source,
            "provider_sources": json_dumps(list(self.provider_sources)),
            "transport_sources": json_dumps(list(self.transport_sources)),
            "affected_entities": json_dumps(list(self.affected_entities)),
            "confidence": self.confidence,
            "confidence_basis": self.confidence_basis,
            "quality_tier": self.quality_tier,
            "evidence_status": self.evidence_status,
            "expires_at": to_iso(self.expires_at),
            "independence_status": self.independence_status,
            "independence_reason": self.independence_reason,
            "core_premise": self.core_premise,
            "counter_outcome": self.counter_outcome,
            "important_counter": 1 if self.important_counter else 0,
            "pre_post_class": self.pre_post_class,
            "article_ids": json_dumps(list(self.article_ids)),
            "content_versions": json_dumps(list(self.content_versions)),
            "lineage": json_dumps(self.lineage),
            "source_url": self.source_url,
            "superseded_by": self.superseded_by,
            "contradicted_by": json_dumps(list(self.contradicted_by)),
            "uncertain": 1 if self.uncertain else 0,
            "post_hoc": 1 if self.post_hoc else 0,
            "ttl_hours": float(self.ttl_hours),
            "status_reason": self.status_reason,
        }


@dataclass
class Verdict:
    """状态机对一个 as-of 时点的判定结果（含可审计理由）。"""

    state: str
    reason: str
    counters: dict[str, Any] = field(default_factory=dict)
    veto_reasons: tuple[str, ...] = ()
    supporting_evidence_ids: tuple[str, ...] = ()
    counter_evidence_ids: tuple[str, ...] = ()
    active_families: tuple[str, ...] = ()
    core_premise_status: dict[str, str] = field(default_factory=dict)
    invalidated_by_evidence_id: str | None = None
    strengthening_triggers: tuple[str, ...] = ()
    weakening_triggers: tuple[str, ...] = ()
    window_structure: dict[str, Any] = field(default_factory=dict)
    insufficient_reasons: tuple[str, ...] = ()
