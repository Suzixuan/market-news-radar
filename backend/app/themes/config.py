"""TTE 集中配置（唯一可运行 Theme）。

本模块**不**被 ``app.core.config`` / ``app.main`` 引用：TTE 不接生产入口，
``TTE_ENABLED`` 也不是 ``Settings`` 字段。只有离线工具 / replay 显式加载本配置。

- 配置是 family / 关系 / 模式规则的唯一来源，不把 ``MU/SNDK/DRAM/NAND`` 散落硬编码。
- 未知 family 名、未知方向、未验证关系、空成员等一律在校验期拒绝（fail-closed 到 TTE 自身）。
- ``benchmarks`` 只是占位；本轮禁读行情。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.themes.models import DIRECTIONS, FAMILIES

DEFAULT_THEME_CONFIG = (
    Path(__file__).resolve().parents[3] / "config" / "themes" / "memory_storage.yaml"
)


class TteConfigError(ValueError):
    """配置无效。只影响 TTE 入口，不影响原链。"""


def _validate_pattern(pattern: str, label: str) -> None:
    """配置里的正则必须能编译（含 ``(?i)`` 归一化），否则 fail-closed 到配置校验。"""
    import re

    cleaned = re.sub(r"\(\?i\)", "", str(pattern))
    try:
        re.compile(cleaned, re.IGNORECASE)
    except re.error as error:
        raise ValueError(f"{label} 正则无法编译: {error}") from error


class TrustedRelationship(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    from_entity: str = Field(alias="from")
    to_entity: str = Field(alias="to")
    basis: str
    verified: bool = False
    families: list[str] = Field(default_factory=list)

    @field_validator("families", mode="after")
    @classmethod
    def _known_families(cls, value: list[str]) -> list[str]:
        for name in value:
            if name not in FAMILIES:
                raise ValueError(f"trusted_relationship 含未知 family: {name}")
        return value


class ClaimFamilyRule(BaseModel):
    """一条确定性 family 规则（有序，第一个命中的赢）。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    family: str
    pattern: str
    quality_tier: Literal["PRIMARY", "HIGH", "MEDIUM", "LOW"] = "MEDIUM"
    core_premise: str | None = None
    require_context_keyword: bool = False
    note: str = ""

    @field_validator("family", mode="after")
    @classmethod
    def _known_family(cls, value: str) -> str:
        if value not in FAMILIES:
            raise ValueError(f"claim_families 含未知 family: {value}")
        return value


class CounterRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    pattern: str
    family: str = "COUNTER_EVIDENCE"
    core_premise: str | None = None
    #: ``counter_signal`` = 重要的近期反证（触发 weakening）；
    #: ``premise_refutation`` = 直接推翻核心 premise（才允许 invalidated）。
    outcome: Literal["counter_signal", "premise_refutation"] = "counter_signal"
    #: 需要**优先于**同名 fundamental family 规则占用该句话。
    #: 例如 "供给过剩/产能扩张潮"（INVENTORY/SUPPLY）与 "供给追上需求"（SUPPLY）
    #: 会被 family 规则读成普通行业事实，从而丢掉反证方向；这类规则必须显式声明。
    priority_over_family: bool = False
    quality_tier: Literal["PRIMARY", "HIGH", "MEDIUM", "LOW"] = "HIGH"
    fact: str

    @field_validator("family", mode="after")
    @classmethod
    def _known_family(cls, value: str) -> str:
        if value not in FAMILIES:
            raise ValueError(f"counter 规则含未知 family: {value}")
        return value

    @model_validator(mode="after")
    def _outcome_needs_premise(self) -> "CounterRule":
        if self.outcome == "premise_refutation" and not self.core_premise:
            raise ValueError(f"counter[{self.id}] premise_refutation 必须指向 core_premise")
        if self.outcome == "premise_refutation" and not self.priority_over_family:
            # 推翻核心 premise 的反证必须真的占用该句，否则会被 family 规则读成支持。
            raise ValueError(
                f"counter[{self.id}] premise_refutation 必须设置 priority_over_family=true"
            )
        return self


class CorePremise(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    statement: str
    families: list[str] = Field(default_factory=list)

    @field_validator("families", mode="after")
    @classmethod
    def _known_families(cls, value: list[str]) -> list[str]:
        for name in value:
            if name not in FAMILIES:
                raise ValueError(f"core_premise 含未知 family: {name}")
        return value


class Windows(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recent_hours: float = 6.0
    primary_hours: float = 24.0
    background_hours: float = 72.0

    @field_validator("recent_hours", "primary_hours", "background_hours", mode="after")
    @classmethod
    def _positive(cls, value: float) -> float:
        number = float(value)
        if number <= 0:
            raise ValueError("窗口必须 > 0")
        return number

    @model_validator(mode="after")
    def _ordered(self) -> "Windows":
        if not (self.recent_hours <= self.primary_hours <= self.background_hours):
            raise ValueError("窗口必须满足 recent <= primary <= background")
        return self


class NotificationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    channel: str = "disabled"


class ShadowConfig(BaseModel):
    """TTE2 观察层参数（**只影响调度，不影响任何冻结规则/门槛/可见性规则**）。

    R1 返修已移除 `visible_after_seconds` / `visibility_lag_seconds`：
    "published + 固定预算"不能证明系统当时看过，可见性一律由**观察绑定**
    （`max(persisted_at, 版本绑定 evaluated_at)`）决定，不能用配置猜。
    """

    model_config = ConfigDict(extra="forbid")

    #: 默认仍然关闭：观察入口必须显式 ``--enable`` 才聚合。
    enabled: bool = False
    #: 持续模式的最小间隔秒数（`shadow-loop`）。
    interval_seconds: float = 60.0
    #: 持续模式的轮次上限；null = 不限（仍可被停止信号中断）。
    max_cycles: int | None = None
    #: 单轮最多消费多少个新观察版本；null = 不限。
    #: 超出部分留 backlog，**计算输入与提交水位同时受限**。
    max_versions_per_cycle: int | None = None

    @field_validator("interval_seconds")
    @classmethod
    def _positive_interval(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("shadow.interval_seconds 必须为正数")
        return value

    @field_validator("max_cycles", "max_versions_per_cycle")
    @classmethod
    def _positive_optional(cls, value: int | None) -> int | None:
        if value is not None and value <= 0:
            raise ValueError("shadow 的轮次/批量上限必须为正整数或 null")
        return value


class ThemeDefinition(BaseModel):
    """Theme Definition Contract（原文 §54）。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    theme_id: str
    display_name: str
    members: list[str]
    benchmarks: list[str] = Field(default_factory=list)
    trusted_entities: list[str] = Field(default_factory=list)
    trusted_relationships: list[TrustedRelationship] = Field(default_factory=list)
    evidence_families: list[str] = Field(default_factory=list)
    high_value_families: list[str] = Field(default_factory=list)
    aliases: dict[str, list[str]] = Field(default_factory=dict)
    keywords: list[str] = Field(default_factory=list)
    context_keywords: list[str] = Field(default_factory=list)
    ambiguous_entity_tokens: list[str] = Field(default_factory=list)
    upstream_slug_map: dict[str, str] = Field(default_factory=dict)
    official_source_domains: dict[str, list[str]] = Field(default_factory=dict)
    analyst_source_domains: list[str] = Field(default_factory=list)
    upstream_transport_hints: list[str] = Field(default_factory=list)
    analyst_transport_hints: list[str] = Field(default_factory=list)
    official_markers: list[str] = Field(default_factory=list)
    attribution_markers: list[str] = Field(default_factory=list)
    claim_families: list[ClaimFamilyRule] = Field(default_factory=list)
    counter: list[CounterRule] = Field(default_factory=list)
    post_hoc_patterns: list[str] = Field(default_factory=list)
    price_action_patterns: list[str] = Field(default_factory=list)
    core_premises: list[CorePremise] = Field(default_factory=list)
    windows: Windows = Field(default_factory=Windows)
    default_ttl_hours: float = 72.0
    ttl_overrides: dict[str, float] = Field(default_factory=dict)
    long_ttl_families: list[str] = Field(default_factory=list)
    long_ttl_hours: float = 720.0
    notification_policy: NotificationPolicy = Field(default_factory=NotificationPolicy)
    shadow: ShadowConfig = Field(default_factory=ShadowConfig)
    fact_text_max_chars: int = 240
    strict_thresholds: dict[str, int] = Field(
        default_factory=lambda: {
            "min_independent_evidence": 3,
            "min_families": 2,
            "min_independent_source_events": 2,
        }
    )

    @field_validator("members", "benchmarks", "trusted_entities", mode="after")
    @classmethod
    def _upper_unique(cls, value: list[str]) -> list[str]:
        seen: list[str] = []
        for item in value:
            symbol = str(item).strip().upper()
            if symbol and symbol not in seen:
                seen.append(symbol)
        return seen

    @field_validator("members", mode="after")
    @classmethod
    def _members_required(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("members 不得为空")
        return value

    @field_validator("evidence_families", "high_value_families", "long_ttl_families", mode="after")
    @classmethod
    def _known_family_list(cls, value: list[str]) -> list[str]:
        for name in value:
            if name not in FAMILIES:
                raise ValueError(f"未知 family: {name}")
        return value

    @field_validator("ttl_overrides", mode="after")
    @classmethod
    def _known_ttl_keys(cls, value: dict[str, float]) -> dict[str, float]:
        for key, hours in value.items():
            if key not in FAMILIES:
                raise ValueError(f"ttl_overrides 含未知 family: {key}")
            if float(hours) <= 0:
                raise ValueError(f"ttl_overrides[{key}] 必须 > 0")
        return {key: float(hours) for key, hours in value.items()}

    @field_validator("default_ttl_hours", "long_ttl_hours", mode="after")
    @classmethod
    def _positive_ttl(cls, value: float) -> float:
        number = float(value)
        if number <= 0:
            raise ValueError("TTL 必须 > 0")
        return number

    @model_validator(mode="after")
    def _cross_checks(self) -> "ThemeDefinition":
        premises = {premise.id for premise in self.core_premises}
        for rule in self.claim_families:
            if rule.core_premise and rule.core_premise not in premises:
                raise ValueError(f"claim_families[{rule.id}] 指向未知 core_premise")
            _validate_pattern(rule.pattern, f"claim_families[{rule.id}]")
        for rule in self.counter:
            if rule.core_premise and rule.core_premise not in premises:
                raise ValueError(f"counter[{rule.id}] 指向未知 core_premise")
            _validate_pattern(rule.pattern, f"counter[{rule.id}]")
        for index, pattern in enumerate(self.post_hoc_patterns):
            _validate_pattern(pattern, f"post_hoc_patterns[{index}]")
        for index, pattern in enumerate(self.price_action_patterns):
            _validate_pattern(pattern, f"price_action_patterns[{index}]")
        for relationship in self.trusted_relationships:
            if relationship.verified and not relationship.basis.strip():
                raise ValueError(f"trusted_relationships[{relationship.id}] 缺少 basis")
        if self.notification_policy.enabled:
            raise ValueError("notification_policy.enabled 本轮必须为 false（不产生 Theme Telegram）")
        return self

    # --- 便捷查询 -------------------------------------------------------

    def aliases_for(self, symbol: str) -> list[str]:
        values = self.aliases.get(symbol.upper(), [])
        return [str(value).strip() for value in values if str(value).strip()]

    def ttl_for(self, family: str) -> float:
        if family in self.ttl_overrides:
            return float(self.ttl_overrides[family])
        if family in self.long_ttl_families:
            return float(self.long_ttl_hours)
        return float(self.default_ttl_hours)

    def premise(self, premise_id: str | None) -> CorePremise | None:
        if not premise_id:
            return None
        for premise in self.core_premises:
            if premise.id == premise_id:
                return premise
        return None

    def verified_relationships(self) -> list[TrustedRelationship]:
        return [item for item in self.trusted_relationships if item.verified]

    @property
    def min_independent_evidence(self) -> int:
        return int(self.strict_thresholds.get("min_independent_evidence", 3))

    @property
    def min_families(self) -> int:
        return int(self.strict_thresholds.get("min_families", 2))

    @property
    def min_independent_source_events(self) -> int:
        return int(self.strict_thresholds.get("min_independent_source_events", 2))


def load_theme_definition(path: Path | str | None = None) -> ThemeDefinition:
    """加载并严格校验唯一 Theme 配置。失败抛 :class:`TteConfigError`。"""
    config_path = Path(path) if path is not None else DEFAULT_THEME_CONFIG
    if not config_path.is_file():
        raise TteConfigError(f"Theme 配置不存在: {config_path}")
    try:
        with config_path.open("r", encoding="utf-8") as handle:
            payload: Any = yaml.safe_load(handle)
    except yaml.YAMLError as error:  # pragma: no cover - 由测试覆盖非法 YAML 分支
        raise TteConfigError(f"Theme 配置 YAML 解析失败: {error}") from error
    if not isinstance(payload, dict):
        raise TteConfigError("Theme 配置根节点必须是映射")
    try:
        return ThemeDefinition.model_validate(payload)
    except Exception as error:  # pydantic ValidationError -> 统一出口
        raise TteConfigError(f"Theme 配置校验失败: {error}") from error


def load_all_theme_definitions(
    config_dir: Path | str | None = None,
) -> dict[str, ThemeDefinition]:
    """读取目录下所有 ``*.yaml``（本轮实际只有一个可运行 Theme）。"""
    directory = Path(config_dir) if config_dir is not None else DEFAULT_THEME_CONFIG.parent
    definitions: dict[str, ThemeDefinition] = {}
    for path in sorted(directory.glob("*.yaml")):
        definition = load_theme_definition(path)
        if definition.theme_id in definitions:
            raise TteConfigError(f"重复 theme_id: {definition.theme_id}")
        definitions[definition.theme_id] = definition
    return definitions
