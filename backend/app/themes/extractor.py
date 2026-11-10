"""确定性 Evidence 提取（无 AI、无情绪、无评分）。

输入是既有 Story / 已标准化事实（``NewsItem`` 的 title / raw_text / provider metadata），
输出是 0..N 个原子 :class:`~app.themes.models.Claim`。

硬规则（见 THEME_THESIS_ENGINE.md §5）：

1. 泛泛 “AI” 不算需求证据：DEMAND 规则必须命中具体载体。
2. ticker provider relation（``related_symbols``）只用于候选与主体证据，不单独产生 Claim。
3. ``DRAM`` 等 watchlist 中真实存在的 ticker 代码必须排除，主题侧只作产品词才匹配。
4. 股价目标上调 / 评级升级最高只能到 ANALYST。
5. why-rally / 回顾稿标 post-hoc，无新事实不得成为前置因果证据。
6. 未验证关系只进审计候选，不产 Evidence。
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Iterable

from app.models.news import NewsItem, canonical_url, normalized_title
from app.themes.config import ClaimFamilyRule, CounterRule, ThemeDefinition
from app.themes.models import Claim, Direction, sha256_hex, stable_id

#: 多条候选文章在提取阶段使用的最大文本长度（原始 raw_text 已被模型层截到 2000）。
_MAX_TEXT = 4000

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_NEGATION = re.compile(
    r"(?i)\b(?:no|not|never|denies|denied|without|fails? to|isn'?t|aren'?t|don'?t|doesn'?t)\b"
)
_QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'|“[^”]*”|‘[^’]*’")
#: 引述从句标记：**只有**明确的转述结构（``as X says`` / ``according to X`` /
#: ``X said:``）才把之后的内容视为被引述者观点；普通的 ``Micron says the …`` 不算，
#: 因此“Micron says the shortage is not ending”仍按直接否定处理。
_REPORTING = re.compile(
    r"(?i)(?:\bas\b|\baccording to\b|\bper\b)[^,.;:]{0,40}?\b"
    r"(?:says?|said|saying|reported|wrote|noted|warned|told)\b"
    r"|\b(?:says?|said|told|noted|warned|wrote)\s*[:,]"
)
_NEGATION_WINDOW_BEFORE = 60
_NEGATION_WINDOW_AFTER = 20
#: 命中片段被“驳回/否认”动词支配时，句首的否定词属于该动词（如 “Analyst Dismisses
#: Supply Glut Fears”），不能当成对主题的直接否定。
_NEGATED_BY_VERB = re.compile(
    r"(?i)\b(?:dismiss\w*|reject\w*|den(?:y|ies|ied)|refut\w*|debunk\w*|downplay\w*|"
    r"disput\w*|quash\w*|doubt\w*)\b"
)
# 只有明确具名报告标题可以成为文本报告身份；普通引语不证明报告身份。
_NAMED_REPORT = re.compile(
    r"(?i)(?:\b(?:report|note|study|survey)\s+(?:titled|named|called)\s*|\breported earlier,?\s*)"
    r"[\"'‘“]([^\"'’”]{10,200})[\"'’”]"
)
#: 弱化/假设/将来可能措辞：命中的反证一律降级为 `counter_signal`，
#: **不得**充当“核心 premise 已被证实推翻”。
_HEDGED = re.compile(
    r"(?i)\b(?:signs? of|show(?:s|ing)? signs?|could|would|may|might|possibly|perhaps|"
    r"potential(?:ly)?|if |unless|expected to|likely to|set to|reportedly|rumou?r|"
    r"speculat\w*|anticipat\w*|could still|may still|risk of)\b"
)


@dataclass(frozen=True)
class ThemeMatch:
    """一篇新闻对某个 Theme 的候选判定。"""

    matched: bool
    reason: str
    entities: tuple[str, ...] = ()
    keyword_hits: tuple[str, ...] = ()
    relationship_id: str | None = None
    relationship_candidate: str | None = None


@dataclass(frozen=True)
class RootSource:
    """一个 Claim 的原始来源归属。

    ``identity`` 是可核查的具体报告/披露身份。只有品牌归因时为空，
    保留品牌与lineage，但不证明独立性；不同事实不能补足报告身份。
    """

    kind: str  # official_disclosure | declared_upstream | self_report | unknown
    identity: str
    declared_source: str | None
    basis: str
    brand: str | None = None


_INLINE_IGNORECASE = re.compile(r"\(\?i\)")


def compile_config_pattern(pattern: str) -> re.Pattern[str]:
    """统一编译配置里的正则。

    配置用可读的 ``(?i)`` 声明大小写不敏感；``re.search(pattern_string, ...)`` 不允许
    内联 flag，因此这里先剥离 ``(?i)`` 再用 ``re.IGNORECASE`` 编译，保证**所有**匹配路径
    （提取、反证、post-hoc、否定范围、价格叙事）行为一致。
    """
    cleaned = _INLINE_IGNORECASE.sub("", str(pattern))
    return re.compile(cleaned, re.IGNORECASE)


def _word_pattern(token: str) -> re.Pattern[str]:
    """纯 ticker/数字符号用大写边界匹配，避免 ``MU`` 命中 ``music``。"""
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])")


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    return re.compile(rf"(?i)(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])")


def is_all_caps_symbol(token: str) -> bool:
    return bool(token) and token.isupper() and token.isalpha()


def entity_tokens(theme: ThemeDefinition) -> list[str]:
    tokens: list[str] = []
    for symbol in list(theme.members) + list(theme.trusted_entities):
        if symbol not in tokens:
            tokens.append(symbol)
        for alias in theme.aliases_for(symbol):
            if alias not in tokens:
                tokens.append(alias)
    return tokens


def match_theme(theme: ThemeDefinition, item: NewsItem) -> ThemeMatch:
    """判断一篇既有新闻是否属于该 Theme（不使用 Score，不做语义猜测）。"""
    title = item.title or ""
    text = f"{title}\n{item.raw_text or ''}"[:_MAX_TEXT]
    ambiguous = {token.upper() for token in theme.ambiguous_entity_tokens}

    entities: list[str] = []
    for symbol in theme.members:
        if symbol in ambiguous:
            continue
        aliases = theme.aliases_for(symbol)
        if _word_pattern(symbol).search(text) or any(
            _phrase_pattern(alias).search(text) for alias in aliases
        ):
            entities.append(symbol)
    for entity in theme.trusted_entities:
        if entity in theme.members or entity in ambiguous:
            continue
        if _word_pattern(entity).search(text):
            entities.append(entity)

    keywords: list[str] = []
    for keyword in theme.keywords:
        if keyword.upper() in ambiguous:
            # watchlist 里真实存在的 ticker 代码不能当作主题产品词。
            continue
        if _phrase_pattern(keyword).search(text):
            keywords.append(keyword)

    if entities and keywords:
        return ThemeMatch(True, "member_entity+theme_keyword", tuple(entities), tuple(keywords))

    related = {str(value).strip().upper() for value in item.related_symbols}
    member_related = sorted(related & set(theme.members))
    if member_related and keywords:
        return ThemeMatch(
            True,
            "provider_relation+theme_keyword(provider relation alone is not evidence)",
            tuple(member_related),
            tuple(keywords),
        )

    if entities and _has_context(theme, text):
        return ThemeMatch(True, "member_entity+context_keyword", tuple(entities), ())

    if is_post_hoc(theme, title, text) or price_action_only(theme, title, text):
        # 无基本面事实的价格/回顾稿：只为审计与“不形成”证据保留，不推动状态。
        return ThemeMatch(True, "post_hoc_or_price_only_candidate", tuple(entities), tuple(keywords))

    # 未验证关系/未知产业链关系只进审计候选，不产 Evidence。
    candidate = _unknown_relationship_candidate(theme, text)
    if candidate:
        return ThemeMatch(False, "unknown_relationship_candidate", (), (), None, candidate)

    if entities:
        return ThemeMatch(False, "member_entity_without_fundamental_fact")
    if keywords:
        return ThemeMatch(False, "theme_keyword_without_member_entity")
    return ThemeMatch(False, "out_of_theme")


def _has_context(theme: ThemeDefinition, text: str) -> bool:
    return any(_phrase_pattern(keyword).search(text) for keyword in theme.context_keywords)


def _unknown_relationship_candidate(theme: ThemeDefinition, text: str) -> str | None:
    """配置未列出的产业链关系：只作候选，不升级映射、不推状态。"""
    del theme
    for noun in ("hyperscaler", "cloud provider", "foundry", "equipment maker", "substrate"):
        if _phrase_pattern(noun).search(text):
            return f"unverified_relationship:{noun}"
    return None


#: 允许进入 Evidence 提取的候选理由。
#: 仅凭 provider ticker relation 的候选**不产** Evidence（原链 relation 不是主题证据）；
#: 但 “provider relation + 主题关键词 + 主体证据规则命中” 可以（关键词提供了事实语义）。
ELIGIBLE_MATCH_REASONS: frozenset[str] = frozenset(
    {
        "member_entity+theme_keyword",
        "member_entity+context_keyword",
        "provider_relation+theme_keyword(provider relation alone is not evidence)",
        "post_hoc_or_price_only_candidate",
    }
)


def should_extract(match: ThemeMatch) -> bool:
    return bool(match.matched) and match.reason in ELIGIBLE_MATCH_REASONS


def sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_SPLIT.split(text or "") if part.strip()]


def clip(text: str, limit: int) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


def _context_ok(rule: ClaimFamilyRule, theme: ThemeDefinition, text: str) -> bool:
    if not rule.require_context_keyword:
        return True
    return _has_context(theme, text)


def negated_near(sentence: str, pattern: str) -> bool:
    """判断命中片段是否处于**直接**否定范围内。

    只在命中位置前后有限窗口内寻找否定词，并跳过引号内内容与引述从句之后的部分：
    - 引号里的标题或引语（``No 'line of sight'``）不把主题判成反证；
    - ``Micron Says …`` 之后的被引述内容不因引述动词外的词被翻转。
    """
    try:
        compiled = compile_config_pattern(pattern)
    except re.error:  # pragma: no cover - 配置校验外的兜底
        return False
    match = compiled.search(sentence)
    if match is None:
        return False
    start, end = match.span()
    quoted = [span for span in (m.span() for m in _QUOTED.finditer(sentence))]
    for quote_start, quote_end in quoted:
        if quote_start <= start < quote_end:
            return False
    window = sentence[
        max(0, start - _NEGATION_WINDOW_BEFORE) : min(len(sentence), end + _NEGATION_WINDOW_AFTER)
    ]
    prefix = sentence[max(0, start - _NEGATION_WINDOW_BEFORE) : start]
    if _NEGATED_BY_VERB.search(prefix):
        return False
    for negation in _NEGATION.finditer(window):
        absolute = max(0, start - _NEGATION_WINDOW_BEFORE) + negation.start()
        if _inside_quoted(absolute, quoted):
            continue
        if _after_reporting_clause(sentence[:absolute]):
            continue
        return True
    return False


def _inside_quoted(position: int, quoted: list[tuple[int, int]]) -> bool:
    return any(quote_start <= position < quote_end for quote_start, quote_end in quoted)


def _after_reporting_clause(prefix: str) -> bool:
    """前缀里出现过引述从句标记（``as`` / ``says`` / ``according to``）时不再翻转方向。"""
    return _REPORTING.search(prefix) is not None


def classify_claim(
    theme: ThemeDefinition, rule: ClaimFamilyRule, sentence: str
) -> tuple[str, Direction, bool]:
    """返回 ``(family, direction, uncertain)``。

    - 直接否定语境下的正向规则 → ``contradicts``（同一规则的方向翻转）；
    - ``ANALYST`` 且带不确定性措辞 → ``uncertain``。
    """
    del theme
    if negated_near(sentence, rule.pattern):
        return rule.family, "contradicts", False
    if rule.family == "ANALYST":
        return rule.family, "uncertain", True
    return rule.family, "supports", False


def extract_claims_for_article(
    theme: ThemeDefinition, item: NewsItem, match: ThemeMatch
) -> list[Claim]:
    """从一篇既有新闻提取 0..N 个原子事实。"""
    title = item.title or ""
    body = item.raw_text or ""
    text = f"{title}\n{body}"[:_MAX_TEXT]
    max_chars = int(theme.fact_text_max_chars)
    claims: list[Claim] = []
    seen_fact_keys: set[str] = set()

    post_hoc = is_post_hoc(theme, title, text)
    price_only = bool(price_action_only(theme, title, text))

    # 单一有序规则集：**priority_over_family 的 counter 规则在前**（它们必须占用该句，
    # 否则会被 family 规则读成普通行业事实而丢掉反证方向），随后是 family 规则，
    # 最后是其余 counter 规则（只补齐"没有对应基本面 family"的反证表述）。
    # **第一命中的赢**：同一句话只产生一个原子事实，不重复计一次、不双向计数。
    counter_rules = {
        f"counter:{rule.id}": rule for rule in theme.counter
    }
    priority_counters = [rule for rule in theme.counter if rule.priority_over_family]
    other_counters = [rule for rule in theme.counter if not rule.priority_over_family]
    ordered: list[tuple[str, ClaimFamilyRule | CounterRule]] = (
        [(f"counter:{rule.id}", rule) for rule in priority_counters]
        + [(rule.id, rule) for rule in theme.claim_families]
        + [(f"counter:{rule.id}", rule) for rule in other_counters]
    )
    priority_keys = {f"counter:{rule.id}" for rule in priority_counters}

    stems_by_family: dict[str, set[str]] = {}
    claimed_by: dict[str, str] = {}
    for rule_key, rule in ordered:
        if isinstance(rule, ClaimFamilyRule) and not _context_ok(rule, theme, text):
            continue
        sentence = _first_sentence_with(rule.pattern, text)
        if sentence is None:
            continue
        stem = fact_stem(sentence)
        is_counter = rule_key in counter_rules

        if stem and is_counter:
            owner = claimed_by.get(stem)
            if owner is None:
                claimed_by[stem] = rule_key
            elif owner in priority_keys or _rule_priority(owner) <= _rule_priority(rule_key):
                continue
            else:
                claimed_by[stem] = rule_key
        elif stem and stem in claimed_by:
            owner = claimed_by[stem]
            if _rule_priority(owner) <= _rule_priority(rule_key):
                continue
            claimed_by[stem] = rule_key
        elif stem:
            claimed_by[stem] = rule_key

        if is_counter:
            family = rule.family
            direction: Direction = "contradicts"
            uncertain = False
            counter_outcome: str | None = rule.outcome
            if counter_outcome == "premise_refutation" and is_hedged(sentence):
                # 弱化/假设/将来可能措辞不构成“核心逻辑已被推翻”，降级为 counter_signal。
                counter_outcome = "counter_signal"
                uncertain = True
            core_premise = rule.core_premise
            quality = rule.quality_tier
            important = True
            fact_text = clip(f"{rule.fact}｜{sentence}", max_chars)
            source_kind = "counter_rule"
        else:
            override = _meta_family_override(sentence)
            if override == "ANALYST" and rule.family != "ANALYST":
                # 分析师观点句：只允许 ANALYST family，不生成价格/需求/库存事实。
                continue
            if rule.family == "ANALYST" and override is None:
                # ANALYST 规则只能命中真正的观点句。
                continue
            family, direction, uncertain = classify_claim(theme, rule, sentence)
            counter_outcome = None
            core_premise = rule.core_premise
            quality = rule.quality_tier
            important = False
            fact_text = clip(sentence, max_chars)
            source_kind = "family_rule"
            if price_only and family in {
                "DEMAND", "SUPPLY", "PRICING", "INVENTORY", "CAPEX", "CUSTOMER",
            }:
                # 只有价格叙事、没有新基本面 → 不伪造成基本面事实。
                continue
            if post_hoc and family in {
                "DEMAND", "SUPPLY", "PRICING", "INVENTORY", "CAPEX", "CUSTOMER",
            }:
                # why-rally / 回顾稿不得伪造成订单/价格/库存事实。
                continue

        if stem and stem in stems_by_family.setdefault(family, set()):
            # 同一篇文章同一 family 内同一句话只算一个原子事实。
            continue
        fact_key = _fact_key(rule_key, sentence)
        if fact_key in seen_fact_keys:
            continue
        seen_fact_keys.add(fact_key)
        if stem:
            stems_by_family.setdefault(family, set()).add(stem)
        claims.append(
            Claim(
                claim_id=stable_id("claim:", fact_key),
                fact_key=fact_key,
                fact_text=fact_text,
                family=family,
                direction=direction,
                quality_tier=quality,
                original_source=None,
                source_kind=source_kind,
                matched_rule=rule.id,
                core_premise=core_premise,
                counter_outcome=counter_outcome,
                important_counter=important,
                post_hoc=post_hoc if not is_counter else False,
                uncertain=uncertain,
            )
        )

    if not claims and (post_hoc or price_only):
        # 保留审计痕迹，但 family=UNKNOWN / 不推动状态。
        fact_key = "post_hoc_or_price_only:no_atomic_fact"
        claims.append(
            Claim(
                claim_id=stable_id("claim:", fact_key, item.id),
                fact_key=fact_key,
                fact_text=clip(title, max_chars),
                family="UNKNOWN",
                direction="uncertain",
                quality_tier="LOW",
                original_source=None,
                source_kind="suppressed",
                matched_rule="post_hoc_or_price_only",
                core_premise=None,
                counter_outcome=None,
                post_hoc=post_hoc,
                uncertain=True,
            )
        )
    return claims


def _first_sentence_with(pattern: str, text: str) -> str | None:
    try:
        compiled = compile_config_pattern(pattern)
    except re.error:  # pragma: no cover - 配置校验外的兜底
        return None
    if compiled.search(text):
        for sentence in sentences(text):
            if compiled.search(sentence):
                return sentence
        return text[:200]
    return None


def _fact_key(rule_id: str, sentence: str, *, token_budget: int = 6) -> str:
    """原子事实 key：**规则 id + 规范化后的少量 token**。

    刻意不使用整句哈希：同一份原始报告被不同媒体改写、或标题与正文重复表述同一句话时，
    整句哈希会产生不同的 ``fact_key``，从而让同一原始事件被重复计为多份 Evidence。
    只保留少量 token 前缀，使改写/重复表述收敛到同一原子事实 identity。
    """
    return f"{rule_id}:{fact_stem(sentence)}"


def fact_stem(sentence: str, *, token_budget: int = 6) -> str:
    """一句话的事实词干：规范化后的前若干 token（不含规则 id）。

    用于两层“同一句话只算一次”的抑制：
    - 同一篇文章内同一 family 只保留第一个命中的规则；
    - 同一句子的反证判定优先于支持型规则。
    """
    tokens = normalized_title(sentence).split()[:token_budget]
    return " ".join(tokens)


def _overlaps_counter(sentence: str, counter_sentences: list[str]) -> bool:
    key = fact_stem(sentence)
    if not key:
        return False
    return any(key == fact_stem(other) for other in counter_sentences if fact_stem(other))


#: 分析师“观点句”信号：目标价/评级/看多看空措辞。
#: 这类句子只允许落进 ANALYST family（低一级证据），不得伪造成价格/需求/库存事实。
_META_ANALYST = re.compile(
    r"(?i)price target|\btarget\b|upgrade[sd]? |downgrade[sd]? |"
    r"(?:maintains|reiterates|raises?|cuts?|lifts?)[^.]{0,24}"
    r"(?:outperform|buy|neutral|sell|overweight|underweight|rating|target)|"
    r"top pick|strong buy|bull of the day|analyst|broker"
)


def _meta_family_override(sentence: str) -> str | None:
    """句子级的 family 覆盖：分析师观点句 → ANALYST。"""
    return "ANALYST" if _META_ANALYST.search(sentence) else None


def _rule_priority(rule_key: str) -> int:
    """family 规则优先于 counter 规则（0 = 更高优先级）。

    正常基本面的方向/家族由 family 规则给出；counter 规则只负责"没有对应
    基本面 family"的反证表述（如 oversupply、看空降级）。
    """
    return 0 if not rule_key.startswith("counter:") else 1


def is_hedged(sentence: str) -> bool:
    """弱化/假设/将来可能措辞（“signs of easing”“could decline”“如果…”）。"""
    return _HEDGED.search(sentence) is not None


def is_post_hoc(theme: ThemeDefinition, title: str, text: str = "") -> bool:
    """Post-hoc 评论稿判据（按原文 §11 保留）。

    命中任一即算：标题为 why-rally/回顾/recap 表述；或标题只有价格走强/走弱叙事
    且没有任何基本面载体（此时再检查正文，若正文确有新披露则不算 post-hoc）。
    """
    for pattern in theme.post_hoc_patterns:
        try:
            if compile_config_pattern(pattern).search(title):
                return True
        except re.error:  # pragma: no cover
            continue
    if not price_action_only(theme, title, text):
        return False
    # 正文若含明确新披露载体，则不是纯回顾稿。
    body_markers = (
        "contract", "order", "capacity", "shortage", "inventory", "capex",
        "pricing", "guidance", "announced", "signed", "reported that",
    )
    lowered = f"{title}\n{text}".lower()
    return not any(marker in lowered for marker in body_markers)


def price_action_only(theme: ThemeDefinition, title: str, text: str = "") -> bool:
    """标题只有价格走强/走弱叙事且没有明确基本面载体。"""
    del text
    price_hit = False
    for pattern in theme.price_action_patterns:
        try:
            if compile_config_pattern(pattern).search(title):
                price_hit = True
                break
        except re.error:  # pragma: no cover
            continue
    if not price_hit:
        return False
    fundamental_markers = (
        "contract", "demand", "supply", "shortage", "price", "pricing", "inventory",
        "capex", "capacity", "revenue", "order", "hbm", "nand", "dram",
    )
    lowered = title.lower()
    return not any(marker in lowered for marker in fundamental_markers)


def _canonical_id(item: NewsItem) -> str:
    """本文自身的规范身份：canonical URL 优先，其次 stable news id。"""
    return canonical_url(item.url) or item.id


def _url_upstream(theme: ThemeDefinition, item: NewsItem) -> tuple[str, str] | None:
    """URL **主机名**指向已知上游媒体时返回 ``(品牌, 报告身份)``。

    只认主机名：``.../reuters/...`` 这样的路径字样不构成一手稿证据。
    """
    canon = canonical_url(item.url)
    if not canon:
        return None
    try:
        host = urllib.parse.urlsplit(canon).netloc.lower()
    except ValueError:  # pragma: no cover - canonical_url 已校验
        return None
    for slug, display in theme.upstream_slug_map.items():
        key = slug.replace(" ", "")
        if not key:
            continue
        host_key = host.replace("-", "")
        if host_key == f"{key}.com" or host_key.endswith(f".{key}.com"):
            return display, canon
    return None


def _article_anchor(theme: ThemeDefinition, text: str) -> str | None:
    """**主题主体**锚点：文本里明确出现的成员/可信实体，取不到就 None。

    绝不回落到 provider 名称——provider 渠道不是“官方披露方”。
    """
    for symbol in theme.members:
        aliases = theme.aliases_for(symbol)
        if _word_pattern(symbol).search(text) or any(
            _phrase_pattern(alias).search(text) for alias in aliases
        ):
            return symbol
    for entity in theme.trusted_entities:
        if entity in theme.members:
            continue
        if _word_pattern(entity).search(text):
            return entity
    return None


def _external_disclosure_identity(item: NewsItem) -> str | None:
    """确有记录的官方披露外部身份（accession / filing 标识）；没有就 None。"""
    accession = (item.accession_number or "").strip()
    if accession:
        return f"accession:{accession}"
    return None


def _declared_report_identity(text: str) -> str | None:
    match = _NAMED_REPORT.search(text)
    if match:
        return "report:" + normalized_title(match.group(1))
    return None


def resolve_root_source(
    theme: ThemeDefinition, item: NewsItem, claim: Claim
) -> RootSource:
    """用正面来源证据区分原始报告与传输文章；无法证明时保留UNKNOWN。"""
    del claim
    text = f"{item.title or ''}\n{item.raw_text or ''}"[:_MAX_TEXT]
    transport = (item.source or "").strip()
    analyst = any(hint.casefold() in transport.casefold() for hint in theme.analyst_transport_hints)
    upstream = _url_upstream(theme, item)
    if upstream:
        brand, identity = upstream
        return RootSource("declared_upstream", f"url:{identity}", brand, "upstream_url_host", brand)

    canon = canonical_url(item.url)
    host = urllib.parse.urlsplit(canon).hostname if canon else None
    anchor = _article_anchor(theme, text)
    official_host = anchor is not None and host is not None and any(
        host == domain or host.endswith("." + domain)
        for domain in theme.official_source_domains.get(anchor, [])
    )
    sec_filing = (
        item.provider == "sec_edgar" and item.official_source is True
        and _external_disclosure_identity(item) is not None
        and host is not None and (host == "sec.gov" or host.endswith(".sec.gov"))
    )
    if anchor and (official_host or sec_filing) and _official_disclosure(theme, text):
        identity = _external_disclosure_identity(item) if sec_filing else f"url:{canon}"
        return RootSource("official_disclosure", f"{anchor}|{identity}", anchor,
                          "verified_official_source", anchor)

    declared = _declared_upstream(theme, text)
    if declared:
        report = _declared_report_identity(text)
        if report and "unspecified" not in declared:
            return RootSource("declared_upstream", f"{declared}|{report}", declared,
                              "text_declared_upstream_with_report_identity", declared)
        # 品牌归因只证明来自谁，不证明这是哪一份报告。
        return RootSource("declared_upstream", "", declared,
                          "text_declared_upstream_without_report_identity", declared)

    if analyst and host and any(
        host == domain or host.endswith("." + domain)
        for domain in theme.analyst_source_domains
    ):
        return RootSource("self_report", f"analyst:{_canonical_id(item)}", None,
                          "analyst_platform")
    return RootSource("unknown", "", None, "unverified_original_source")


def _declared_upstream(theme: ThemeDefinition, text: str) -> str | None:
    lowered = text.lower()
    for marker in theme.attribution_markers:
        if marker.lower() in lowered:
            for slug, display in theme.upstream_slug_map.items():
                if slug.lower() in lowered:
                    return display
            return "declared_upstream(unspecified)"
    for slug, display in theme.upstream_slug_map.items():
        if slug.lower() in lowered and slug.lower() not in {"cnbc"}:
            return display
    return None


_COMPANY_STATEMENT_VERBS = (
    "says|said|saying|announced|announces|reported|reports|confirms|confirmed|"
    "warns|warned|expects|expected|guided|guides|disclosed"
)


def _company_statement_pattern(name: str) -> re.Pattern[str]:
    return re.compile(
        r"(?<![a-z0-9])"
        + re.escape(name.lower())
        + r"(?![a-z0-9])(?:\s+\w{0,12}){0,2}\s+(?:"
        + _COMPANY_STATEMENT_VERBS
        + r")"
    )


_COMPANY_STATEMENT_CACHE: dict[str, tuple[re.Pattern[str], ...]] = {}


def _company_statement_patterns(theme: ThemeDefinition) -> tuple[re.Pattern[str], ...]:
    cached = _COMPANY_STATEMENT_CACHE.get(theme.theme_id)
    if cached is not None:
        return cached
    patterns: list[re.Pattern[str]] = []
    for symbol in theme.members:
        for name in [symbol, *theme.aliases_for(symbol)]:
            patterns.append(_company_statement_pattern(name))
    result = tuple(patterns)
    _COMPANY_STATEMENT_CACHE[theme.theme_id] = result
    return result


def _official_disclosure(theme: ThemeDefinition, text: str) -> bool:
    """可审计的官方/公司口径：配置标记，或"<成员公司/别名> says|said|CEO/CFO"组合。

    **只在非聚合转载体上成立**：Yahoo/Benzinga 这类转载体上的"Company says …"是
    媒体对官方口径的**二手改写**，不是一手官方披露，不能升级为 PRIMARY。
    """
    lowered = text.lower()
    if any(marker.lower() in lowered for marker in theme.official_markers):
        return True
    return any(pattern.search(lowered) for pattern in _company_statement_patterns(theme))


def _primary_subject(theme: ThemeDefinition, text: str) -> str | None:
    for symbol in theme.members:
        aliases = theme.aliases_for(symbol)
        if _word_pattern(symbol).search(text) or any(
            _phrase_pattern(alias).search(text) for alias in aliases
        ):
            return symbol
    return None


def extract_for_items(
    theme: ThemeDefinition, items: Iterable[NewsItem]
) -> list[tuple[NewsItem, ThemeMatch, list[Claim]]]:
    output: list[tuple[NewsItem, ThemeMatch, list[Claim]]] = []
    for item in items:
        match = match_theme(theme, item)
        if not match.matched:
            continue
        claims = extract_claims_for_article(theme, item, match)
        if claims:
            output.append((item, match, claims))
    return output
