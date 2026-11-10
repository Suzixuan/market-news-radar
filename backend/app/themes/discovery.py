"""Bounded, opt-in neutral fact retention and theme candidate observation."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from app.models.news import NewsItem
from app.themes.ai_claims import verified_claims
from app.themes.config import ThemeDefinition
from app.themes.extractor import compile_config_pattern, is_hedged
from app.themes.models import Claim


@dataclass(frozen=True)
class RetainedFact:
    fact_key: str
    canonical_fact: str
    quote: str
    fact_text: str
    family: str
    direction: str
    fact_type: str
    product_scope: str
    source_url: str | None
    story_id: str
    article_id: str
    known_at: datetime | None
    subjects: tuple[str, ...]
    claim: Claim | None = None
    uncertainty: tuple[str, ...] = ()
    core_premise: str | None = None
    counter_outcome: str | None = None
    important_counter: bool = False
    source_independence: str = "unknown"
    source_name: str | None = None
    published_at: datetime | None = None
    claim_status: str = "reported_fact"
    known_at_quality: str | None = None
    research_only: bool = False
    research_summary_zh: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "fact_key": self.fact_key, "canonical_fact": self.canonical_fact,
            "quote": self.quote, "fact_text": self.fact_text, "family": self.family,
            "direction": self.direction, "fact_type": self.fact_type,
            "product_scope": self.product_scope, "source_url": self.source_url,
            "story_id": self.story_id, "article_id": self.article_id,
            "known_at": self.known_at.isoformat() if self.known_at else None,
            "known_at_quality": self.known_at_quality or ("upper_bound" if self.known_at else "unknown"),
            "chronology_eligible": self.known_at is not None and self.known_at_quality != "unknown" and not self.research_only,
            "research_only": self.research_only,
            "research_summary_zh": self.research_summary_zh,
            "subjects": list(self.subjects),
            "claim": ({
                "claim_id": self.claim.claim_id, "fact_key": self.claim.fact_key,
                "fact_text": self.claim.fact_text, "family": self.claim.family,
                "direction": self.claim.direction, "quality_tier": self.claim.quality_tier,
                "original_source": self.claim.original_source,
                "source_kind": self.claim.source_kind, "matched_rule": self.claim.matched_rule,
                "core_premise": self.claim.core_premise,
                "counter_outcome": self.claim.counter_outcome,
                "important_counter": self.claim.important_counter,
                "post_hoc": self.claim.post_hoc, "uncertain": self.claim.uncertain,
            } if self.claim else None),
            "uncertainty": list(self.uncertainty), "uncertain": bool(self.uncertainty),
            "core_premise": self.core_premise, "counter_outcome": self.counter_outcome,
            "important_counter": self.important_counter,
            "source_independence": self.source_independence,
            "source_name": self.source_name,
            "published_at": self.published_at.isoformat() if self.published_at else None,
            "claim_status": self.claim_status,
        }


_HYPOTHETICAL = re.compile(
    r"\b(?:may|might|could|would|should|possibly|potential(?:ly)?|expected|projected|"
    r"forecasts?|expects|guid(?:e|ed|ance|ing)|will|if|assuming|scenario|speculat(?:e|ion))\b|\b(?:假设|可能|或将|预计|预期|若|如果)"
    , re.I
)
_REVENUE = re.compile(r"\b(?:revenue|sales)\b", re.I)
_GROSS_MARGIN = re.compile(r"\bgross\s+margin\b", re.I)
_FISCAL_PERIOD = re.compile(r"\b(?:fiscal\s+)?Q[1-4](?:\s+20\d{2})?\b|\bFY\s?20\d{2}\b|\b(?:first|second|third|fourth)[- ]quarter\b", re.I)
_LICENSE = re.compile(r"\b(?:patent\s+)?licen[cs]e\b|\bsettlement\b", re.I)
_STRIKE_AUTH = re.compile(r"\bstrike\s+authori[sz]ation\b|\bauthori[sz]ation\s+(?:for|to)\s+strike\b", re.I)
_NO_SHUTDOWN = re.compile(r"\bno\s+(?:walkout|strike|shutdown|work stoppage)\b|\bhas not (?:walked out|struck|shut down)\b", re.I)
_PRODUCTS = re.compile(r"\b(HBM|DRAM|NAND|SSD|HDD|hard[- ]disk|hard[- ]drive|memory|storage)\b", re.I)
_SPACE = re.compile(r"\s+")
_SUPPLY_HYPOTHESIS = re.compile(
    r"(?:\b(?:shortage|supply|crunch|squeeze)\b[^.!?]{0,100}\b(?:resolve|ease|catch up|end)\w*"
    r"|\b(?:resolve|ease|catch up|end)\w*[^.!?]{0,100}\b(?:shortage|supply|crunch|squeeze)\b)", re.I)
_NUMBER = re.compile(r"(?:(?:USD|KRW|EUR|JPY|CNY)\s*|\$)?\d[\d,]*(?:\.\d+)?\s*(?:million|billion|trillion|%)?", re.I)
_PRICE_SIGNAL = re.compile(
    r"\b(?:paying|charging)\s+more\b|\b(?:memory|nand|dram|hdd|hard disk)\b\s+"
    r"(?:(?:chip|contract|storage)\s+)?(?:cost|price|pricing)s?\b[^.!?]{0,25}"
    r"\b(?:higher|increas\w*|ris(?:e|ing)|rose|more)\b|"
    r"\b(?:higher|rising|increasing)\s+(?:costs?|prices?|pricing)\s+(?:of|for)\s+"
    r"(?:memory|nand|dram|hdd|hard disk)\b", re.I)
_GENERIC_MARKET_NARRATIVE = re.compile(
    r"\b(?:\d+(?:\.\d+)?%\s+gains?|shares?\s+(?:surged|soared|rallied|gained|rose)|"
    r"stock\s+(?:returns?|performance)|ETF\s+(?:offers?|provides?)\s+(?:diversified\s+)?exposure|"
    r"key beneficiaries|scenario(?:s)?\s+(?:tell|show)|stake\s+lands?)\b", re.I)
_SPECIFIC_FUNDAMENTAL = re.compile(
    r"\b(?:revenue|sales|gross margin|operating income|earnings|cash flow|order|contract|"
    r"capacity|production|shipment|inventory|licen[cs]e|settlement|plant|fab|strike|"
    r"supply (?:disruption|cut|reduction|expansion|shortage))\b", re.I)


def _source_sentences(source: str) -> list[str]:
    """Split original lines without rewriting punctuation or whitespace inside quotes."""
    chunks: list[str] = []
    def append_clause(part: str) -> None:
        split = re.search(r",\s+(?=while\b)", part, re.I)
        if split:
            left, right = part[:split.start()].strip(), part[split.end():].strip()
            if _PRODUCTS.search(left) and _PRODUCTS.search(right):
                chunks.extend((left, right))
                return
        chunks.append(part)
    for line in source.splitlines() or [source]:
        start = 0
        for match in re.finditer(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", line):
            part = line[start:match.start()].strip()
            if part:
                append_clause(part)
            start = match.end()
        part = line[start:].strip()
        if part:
            append_clause(part)
    return chunks


def _aware(value: datetime) -> bool:
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None


def _source_text(item: NewsItem) -> str:
    return "\n".join(part for part in (item.title or "", item.raw_text or "") if part)


def _quote_for_claim(theme: ThemeDefinition, claim: Claim, source: str, body: str = "") -> str | None:
    chunks = _source_sentences(source)
    body_chunks = _source_sentences(body)
    rule = next((r for r in theme.claim_families if r.id == claim.matched_rule), None)
    if rule is None:
        rule = next((r for r in theme.counter if r.id == claim.matched_rule), None)
    if rule and body_chunks:
        try:
            pattern = compile_config_pattern(rule.pattern)
            matches = [part for part in body_chunks if pattern.search(part) and part in source]
            if matches:
                if claim.family == "SUPPLY" and _STRIKE_AUTH.search(" ".join(matches)):
                    return max(matches, key=lambda part: (bool(_NO_SHUTDOWN.search(part)), len(part)))
                return max(matches, key=lambda part: (len(_NUMBER.findall(part)), len(part)))
        except Exception:
            pass
    # Claim.fact_text may prepend a counter explanation; use only an exact source span.
    candidates = [claim.fact_text.split("｜")[-1], claim.fact_text]
    for candidate in candidates:
        clean = _SPACE.sub(" ", candidate).strip()
        if clean and clean in source:
            for chunk in chunks:
                if clean in chunk and chunk in source:
                    return chunk
        if clean:
            match = re.search(r"\s+".join(re.escape(token) for token in clean.split()), source)
            if match:
                return match.group(0)
    if rule:
        try:
            pattern = compile_config_pattern(rule.pattern)
            return next((chunk for chunk in chunks if pattern.search(chunk) and chunk in source), None)
        except Exception:
            return None
    return None


def _entities(theme: ThemeDefinition, text: str) -> tuple[str, ...]:
    found: list[str] = []
    for entity in [*theme.members, *theme.trusted_entities]:
        terms = [entity, *theme.aliases_for(entity)]
        if any(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.I) for term in terms):
            found.append(entity)
    return tuple(dict.fromkeys(found))


def _product(text: str) -> str:
    found: set[str] = set()
    for match in _PRODUCTS.finditer(text):
        value = match.group(1).upper().replace("-", " ")
        found.add("HDD" if value in {"HDD", "HARD DISK", "HARD DRIVE"} else value)
    if "HDD" in found:
        found.discard("STORAGE")
    return " + ".join(sorted(found)) if found else "unspecified storage product"


def _metric_value(text: str, metric: re.Pattern[str]) -> str:
    for match in metric.finditer(text):
        value = _NUMBER.search(text[match.end():])
        if not value:
            continue
        between=text[match.end():match.end()+value.start()].strip()
        if re.fullmatch(r'(?:(?:to|reach|reached|of|at|was|is|were|totaled|came|in|about|roughly|approximately|rose|grew|increase[ds]?|expects|expected)\s*)*',between,re.I):
            return _SPACE.sub(" ", value.group(0).strip().lower())
    return 'value-unknown'


def _add(theme: ThemeDefinition, item: NewsItem, story_id: str, known_at: datetime | None,
         quote: str, family: str, key: str, subjects: tuple[str, ...], *,
         fact_type: str = "fact", uncertainty: tuple[str, ...] = (),
         premise: str | None = None, outcome: str | None = None,
         important_counter: bool = False, claim: Claim | None = None,
         claim_status: str | None = None) -> RetainedFact:
    # Adopt the neutral, evidence-bound interpretation, never the original
    # extractor's stronger premise/counter wording as a nested usable Claim.
    normalized = replace(claim, fact_key=key, fact_text=quote, direction="neutral",
                         quality_tier="MEDIUM", original_source=None,
                         source_kind="opt11_neutral_quote", uncertain=bool(uncertainty),
                         counter_outcome=None, important_counter=False) if claim else None
    return RetainedFact(
        fact_key=key, canonical_fact=key, quote=quote, fact_text=quote,
        family=family, direction="neutral", fact_type=fact_type,
        product_scope=_product(quote), source_url=item.url, story_id=story_id,
        article_id=item.id, known_at=known_at, subjects=subjects,
        source_name=item.source, published_at=item.published_at_utc,
        claim=normalized,
        uncertainty=uncertainty, core_premise=premise,
        counter_outcome=None,
        important_counter=False,
        claim_status=claim_status or ("assumption" if fact_type == "hypothesis" else "reported_fact"),
    )


def _anchored(theme: ThemeDefinition, item: NewsItem, story_id: str,
              known_at: datetime | None, source: str) -> list[RetainedFact]:
    entities = _entities(theme, source)
    document_members = [name for name in theme.members if name in entities]
    out: list[RetainedFact] = []
    for quote in _source_sentences(source):
        if _GENERIC_MARKET_NARRATIVE.search(quote) and not _SPECIFIC_FUNDAMENTAL.search(quote):
            continue
        period = _FISCAL_PERIOD.search(source)
        entity = next((name for name in entities if re.search(
            r"(?<!\w)" + re.escape(name) + r"(?!\w)", quote, re.I)), None)
        if entity is None and len(document_members) == 1:
            entity = document_members[0]
        elif entity is None and len(entities) == 1:
            # A single named configured entity in the exact source can anchor a
            # neighboring financial sentence split by an abbreviation.
            entity = entities[0]
        if period and entity and _REVENUE.search(quote):
            value = _metric_value(quote, _REVENUE)
            hypothetical = is_hedged(quote) or bool(_HYPOTHETICAL.search(quote))
            caveats = (("forecast or conditional financial value",) if hypothetical else
                       ("reported historical fiscal quarter; does not establish current demand",))
            if not re.search(r'20\d{2}',period.group(0)):
                caveats += ('fiscal year not stated in the quote; never inferred from publication',)
            if value != 'value-unknown':
                out.append(_add(theme, item, story_id, known_at, quote, "DEMAND",
                                f"financial:{entity}:{period.group(0).lower()}:revenue:{value}",
                                (entity,), fact_type="hypothesis" if hypothetical else "fact",
                                uncertainty=caveats,
                                claim_status="company_forecast" if hypothetical else "reported_financial_result"))
        if period and entity and _GROSS_MARGIN.search(quote):
            value = _metric_value(quote, _GROSS_MARGIN)
            hypothetical = is_hedged(quote) or bool(_HYPOTHETICAL.search(quote))
            caveats = (("forecast or conditional financial value",) if hypothetical else
                       ("reported historical fiscal quarter; not ASP or current pricing",))
            if value != 'value-unknown':
                out.append(_add(theme, item, story_id, known_at, quote, "INDUSTRY",
                                f"financial:{entity}:{period.group(0).lower()}:gross-margin:{value}",
                                (entity,), fact_type="hypothesis" if hypothetical else "fact",
                                uncertainty=caveats,
                                claim_status="company_forecast" if hypothetical else "reported_financial_result"))

        # Keep product-specific input-cost statements as neutral price facts. They do not
        # imply contract ASP, a supplier identity, or a member company's realized pricing.
        scope = _product(quote)
        if scope != "unspecified storage product" and _PRICE_SIGNAL.search(quote):
            quote_entities = _entities(theme, quote)
            subject = quote_entities[0] if quote_entities else None
            if subject is None:
                named = re.search(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s+(?:finds|is|are|pays|paid|faces)\b", quote)
                subject = named.group(1) if named else "unmapped named company"
            out.append(_add(theme, item, story_id, known_at, quote, "PRICING",
                            f"input-pricing:{subject.lower()}:{scope.lower()}:" + ",".join(m.group(0) for m in _NUMBER.finditer(quote)), (subject,),
                            fact_type="hypothesis" if is_hedged(quote) or _HYPOTHETICAL.search(quote) else "fact",
                            uncertainty=("reported input-cost/pricing statement; supplier, contract price, ASP, and timing are not established",)))

        # A configured, verified relationship must establish both sides of an indirect event.
        if _LICENSE.search(quote):
            for relation in theme.verified_relationships():
                left, right = relation.from_entity, relation.to_entity
                if left in entities and right in entities and "INDUSTRY" in relation.families:
                    out.append(_add(theme, item, story_id, known_at, quote, "INDUSTRY",
                                    f"license:{left}:{right}:" + ",".join(m.group(0) for m in _NUMBER.finditer(quote)), (left, right)))
                    break
        if _STRIKE_AUTH.search(quote) and (not item.raw_text or quote in item.raw_text):
            if any(name in entities for name in theme.members):
                no_shutdown = bool(_NO_SHUTDOWN.search(source))
                caveat = ("authorization is not a shutdown; source says no walkout announced",) if no_shutdown else (
                    "authorization records a vote, not an actual shutdown",)
                out.append(_add(theme, item, story_id, known_at, quote, "SUPPLY",
                                "labor:strike-authorization", entities,
                                uncertainty=caveat))
        if _SUPPLY_HYPOTHESIS.search(quote) and any(name in entities for name in theme.members):
            out.append(_add(theme, item, story_id, known_at, quote, "SUPPLY",
                            "supply-easing-hypothesis:" + ":".join(sorted(entities)), entities,
                            fact_type="hypothesis",
                            uncertainty=("conditional supply easing is a scenario, not a realized counter",),
                            claim_status="conditional_risk"))
    return out


def _industry_research(theme: ThemeDefinition, item: NewsItem, story_id: str,
                       known_at: datetime | None) -> list[RetainedFact]:
    """Keep quoted industry measurements without inventing a member exposure."""
    body = item.raw_text or ""
    url = urlsplit(item.url or "")
    if not body or url.scheme not in {"http", "https"} or not url.netloc or item.source.lower() == "unknown":
        return []
    if _entities(theme, _source_text(item)):
        return []
    product = r"\b(?:memory|storage|DRAM|NAND|HBM)\b"
    cost = r"\b(?:costs?|prices?|pricing)\b"
    effect = r"\b(?:constrain\w*|prompt\w*|curtail\w*|reduc\w*|scale\w*\s+back|limit\w*|pressure\w*)\b"
    sentences = _source_sentences(body)
    anchored = [quote for quote in sentences
                if re.search(product, quote, re.I) and re.search(cost, quote, re.I)
                and (re.search(effect, quote, re.I) or
                     re.search(r"\b(?:rose|fell|increased|declined)\b.{0,50}\d+(?:\.\d+)?%", quote, re.I))
                and not re.search(r"\b(?:stock|shares?|share price|target price)\b", quote, re.I)]
    if not anchored:
        return []
    output = []
    for quote in sentences:
        if quote in anchored:
            family, scope = "PRICING", "memory/storage input costs; supplier ASP unknown"
            summary = "原文报告存储相关投入成本压力或变动；不能据此确认供应商ASP或实际短缺。"
        elif (re.search(r"\b(?:smartphones?|handsets?|tablets?|devices?|PCs?)\b", quote, re.I)
              and re.search(r"\bshipments?\b", quote, re.I)
              and re.search(r"\b(?:fell|declined|rose|increased|decreased|grew)\b.{0,65}\d+(?:\.\d+)?%", quote, re.I)):
            family, scope = "DEMAND", "downstream device units; memory consumption unknown"
            percent = re.search(r"\d+(?:\.\d+)?%", quote)[0]
            change = "下降" if re.search(r"\b(?:fell|declined|decreased)\b", quote, re.I) else "增长"
            summary = f"原文报告终端设备出货{change}{percent}；设备数量不等于内存消费量或AI内存需求。"
        else:
            continue
        key = "industry-research:" + family + ":" + hashlib.sha256(quote.encode()).hexdigest()[:24]
        hypothetical = is_hedged(quote) or bool(_HYPOTHETICAL.search(quote))
        if hypothetical:
            summary = "原文提出条件性行业情景，尚未证实发生；不能据此确认短缺、需求或个股方向。"
        elif re.search(r"\bpreliminary\b|\bestimat\w*\b", quote, re.I):
            summary = "初步估算，非最终确认：" + summary
        fact = _add(theme, item, story_id, known_at, quote, family, key, (),
                    uncertainty=("reported industry observation; member impact, source independence and causal direction are unknown",
                                 "device units are not memory demand; input costs are not supplier ASP or confirmed shortage"),
                    fact_type="hypothesis" if hypothetical else "fact",
                    claim_status="assumption" if hypothetical else "reported_industry_observation")
        output.append(replace(fact, product_scope=scope, research_only=True, research_summary_zh=summary))
    return output


def retain_facts(theme: ThemeDefinition, item: NewsItem, story_id: str,
                 known_at: datetime | None, raw_claims: list[dict], enabled: bool = False,
                 known_at_quality: str | None = None) -> list[RetainedFact]:
    """Retain exact-quote, neutral facts for the configured MEMORY_STORAGE theme only."""
    if (not enabled or theme.theme_id != "MEMORY_STORAGE" or not story_id
            or (known_at is not None and not _aware(known_at))):
        return []
    if known_at_quality not in {None, "verified", "upper_bound", "unknown"}:
        return []
    try:
        source = _source_text(item)
        if not source:
            return []
        result: list[RetainedFact] = []
        for claim in verified_claims(theme, item, raw_claims or [], enabled=True):
            quote = _quote_for_claim(theme, claim, source, item.raw_text or "")
            if not quote or claim.family == "UNKNOWN":
                continue
            if (_GENERIC_MARKET_NARRATIVE.search(quote)
                    and not _SPECIFIC_FUNDAMENTAL.search(quote)):
                continue
            vote_uncertainty: tuple[str, ...] = ()
            if claim.family == "SUPPLY" and _STRIKE_AUTH.search(quote) and item.raw_text:
                body_quotes = [part for part in _source_sentences(item.raw_text)
                               if _STRIKE_AUTH.search(part)]
                if body_quotes:
                    quote = max(body_quotes, key=lambda part: (bool(_NO_SHUTDOWN.search(part)), len(part)))
                    if _NO_SHUTDOWN.search(item.raw_text):
                        vote_uncertainty = ("authorization is not a shutdown; source says no walkout announced",)
                    else:
                        vote_uncertainty = ("authorization records a vote, not an actual shutdown",)
            hypothetical = is_hedged(quote) or bool(_HYPOTHETICAL.search(quote))
            number_key = ",".join(_SPACE.sub("", n.group(0).lower()) for n in _NUMBER.finditer(quote))
            growth = re.search(r"\bNAND\s+revenue\s+(?:surged?|rose|grew|increased)\s+(\d+(?:\.\d+)?%)", quote, re.I)
            canonical = (f"reported:NAND:revenue-growth:{growth.group(1)}" if growth and claim.family == "DEMAND"
                         else f"native:{claim.family}:{claim.fact_key}:values:{number_key or 'none'}")
            result.append(_add(
                theme, item, story_id, known_at, quote, claim.family,
                canonical, _entities(theme, quote),
                fact_type="hypothesis" if hypothetical or claim.uncertain else "fact",
                uncertainty=(vote_uncertainty or
                             (("hypothetical or hedged source wording",) if hypothetical or claim.uncertain else ())),
                premise=claim.core_premise,
                outcome=claim.counter_outcome,
                important_counter=claim.important_counter,
                claim=claim,
                claim_status=("conditional_risk" if re.search(
                    r"\bpotential(?:ly)?\s+oversupply\b|\bcould\s+(?:still\s+)?threaten\b", quote, re.I
                ) else "assumption" if hypothetical or claim.uncertain else "reported_fact"),
            ))
        result.extend(_anchored(theme, item, story_id, known_at, source))
        result.extend(_industry_research(theme, item, story_id, known_at))
        research_quotes = {fact.quote for fact in result if fact.research_only}
        unique: dict[tuple[str, str], RetainedFact] = {}
        unique_quotes: set[tuple[str, str, str, str]] = set()
        for fact in result:
            if fact.quote in research_quotes and not fact.research_only:
                continue
            key = (fact.story_id, fact.canonical_fact)
            quote_key = (fact.story_id, fact.family, fact.quote, fact.fact_type)
            if key in unique or quote_key in unique_quotes:
                continue
            unique[key] = fact
            unique_quotes.add(quote_key)
        quality = known_at_quality or ("upper_bound" if known_at is not None else "unknown")
        return [replace(fact, known_at_quality=quality) for fact in unique.values()]
    except Exception:
        # This optional layer must never affect the source item or its caller.
        return []


def _coerce_fact(value: RetainedFact | dict[str, Any]) -> RetainedFact:
    if isinstance(value, RetainedFact):
        return value
    payload = dict(value)
    payload.pop("uncertain", None)
    payload.pop("chronology_eligible", None)
    at = payload.get("known_at")
    if isinstance(at, str):
        payload["known_at"] = datetime.fromisoformat(at.replace("Z", "+00:00"))
    elif at is None:
        payload["known_at"] = None
    if isinstance(payload.get('published_at'),str):
        payload['published_at']=datetime.fromisoformat(payload['published_at'].replace('Z','+00:00'))
    payload["subjects"] = tuple(payload.get("subjects") or ())
    payload["uncertainty"] = tuple(payload.get("uncertainty") or ())
    if isinstance(payload.get("claim"), dict):
        payload["claim"] = Claim(**payload["claim"])
    return RetainedFact(**payload)


def _mechanism_inferences(rows: list[RetainedFact]) -> list[dict[str, Any]]:
    """Return cautious operating-mechanism hypotheses anchored to exact retained facts."""
    inferences: list[dict[str, Any]] = []
    samsung_forecasts = [f for f in rows if f.claim_status == "company_forecast"
                         and (any(subject.upper() == "SAMSUNG" for subject in f.subjects)
                              or "samsung" in f.quote.lower())]
    samsung_stories = {f.story_id for f in samsung_forecasts}
    samsung_supply = [f for f in rows if f.story_id in samsung_stories
                      and re.search(r"\b(?:tightens?|tightening)\s+supply\b", f.quote, re.I)]
    if samsung_forecasts and samsung_supply:
        samsung = [*samsung_forecasts, *samsung_supply]
        inferences.append({
            "text": ("同篇报道同时记载 Samsung 第三季度销售指引和 AI 内存需求令行业供给趋紧；"
                     "若需求兑现为内存出货，可能支撑营收并加剧供给紧张。报道未提供 DRAM/NAND 合同价或 ASP，"
                     "不能据此确认提价。"),
            "basis_fact_keys": sorted({f.canonical_fact for f in samsung}),
        })
    micron_shortage = [f for f in rows if 'micron' in f.quote.lower()
                      and re.search(r'\bmemory shortage\b',f.quote,re.I)
                      and f.story_id not in samsung_stories]
    if samsung_forecasts and samsung_supply and micron_shortage:
        inferences.append({
            'text': ('Micron关于内存短缺持续性的表述，与Samsung销售预测及需求令供给趋紧的报道，'
                     '共同提出一个待核实问题：AI相关需求能否转化为持续的内存出货与经营收入？'
                     '这是跨报道的研究联系；DRAM/NAND/HBM口径、出货量和合约价仍缺，'
                     '同源转载不能当独立验证，也不能确认ASP上涨。'),
            'basis_fact_keys':sorted({f.canonical_fact for f in [*samsung_forecasts,*samsung_supply,*micron_shortage]}),
            'relationship_status':'unverified_theme_lead',
        })
    financial = [f for f in rows if f.claim_status == "reported_financial_result"
                 and ("revenue" in f.quote.lower() or "gross margin" in f.quote.lower())]
    if financial:
        inferences.append({
            "text": ("公司收入和毛利率能反映已报告的经营结果；要判断是否来自 NAND 定价，"
                     "还缺产品组合、出货量、成本和单价拆分。"),
            "basis_fact_keys": sorted({f.canonical_fact for f in financial}),
        })
    licenses = [f for f in rows if f.family == "INDUSTRY" and _LICENSE.search(f.quote)]
    if licenses:
        inferences.append({
            "text": ("专利许可/和解可能影响一次性许可收入或法律成本；它本身不能证明持续产品需求、"
                     "存储供给或产品定价变化。"),
            "basis_fact_keys": sorted({f.canonical_fact for f in licenses}),
        })
    risks = [f for f in rows if f.claim_status == "conditional_risk"]
    if risks:
        inferences.append({
            "text": ("若库存继续上升且需求无法消化供给，厂商后续出货和毛利可能承压；"
                     "当前材料只提出潜在风险，没有证明过剩已发生。"),
            "basis_fact_keys": sorted({f.canonical_fact for f in risks}),
        })
    if samsung_forecasts and risks and any(f.story_id not in samsung_stories for f in risks):
        inferences.append({
            'text': ('Samsung销售预测与长期内存合约报道中的潜在库存/供过于求风险可并列追问：'
                     '合约需求是否最终转化为出货和收入，还是可能留下库存？'
                     '两篇材料并未提供一致的产品口径、真实库存变化或客户提货量；'
                     '这是值得核实的需求兑现问题，不是已经发生供给过剩或已确认综合催化。'),
            'basis_fact_keys':sorted({f.canonical_fact for f in [*samsung_forecasts,*risks]}),
            'relationship_status':'unverified_theme_lead',
        })
    return inferences


def observe_theme(theme: ThemeDefinition, facts: list[RetainedFact],
                  as_of: datetime, enabled: bool = False,
                  formal_state: str | None = None) -> dict | None:
    """Build a non-forming observation; unknown-time facts stay research-only."""
    if not enabled or theme.theme_id != "MEMORY_STORAGE" or not _aware(as_of):
        return None
    try:
        cutoff = as_of.astimezone(timezone.utc)
        selected: dict[tuple[str, str], RetainedFact] = {}
        research_only: dict[tuple[str, str], RetainedFact] = {}
        for value in facts:
            fact = _coerce_fact(value)
            at = fact.known_at
            if not fact.story_id:
                continue
            if at is not None:
                if not _aware(at) or at.astimezone(timezone.utc) > cutoff:
                    continue
                if (cutoff - at.astimezone(timezone.utc)).total_seconds() > float(theme.ttl_for(fact.family)) * 3600:
                    continue
            if at is None or fact.known_at_quality == "unknown" or fact.research_only:
                research_only.setdefault((fact.story_id, fact.canonical_fact), fact)
                continue
            if not _aware(at) or at.astimezone(timezone.utc) > cutoff:
                continue
            ttl = float(theme.ttl_for(fact.family))
            age = (cutoff - at.astimezone(timezone.utc)).total_seconds()
            if age < 0 or age > ttl * 3600:
                continue
            selected.setdefault((fact.story_id, fact.canonical_fact), fact)
        rows = list(selected.values())
        stories = sorted({f.story_id for f in rows})
        families = sorted({f.family for f in rows if f.family in theme.evidence_families
                           and f.family not in {"UNKNOWN", "ANALYST", "MACRO", "ROTATION", "PRICE_CONFIRMATION"}})
        history_qualified = len(stories) >= 2 and len(families) >= 2
        if not history_qualified and not research_only:
            return None
        facts_out = [f.to_dict() for f in sorted(rows, key=lambda x: (x.story_id, x.canonical_fact))]
        research_out = [f.to_dict() for f in sorted(research_only.values(), key=lambda x: (x.story_id, x.canonical_fact))]
        basis = [(f.story_id, f.canonical_fact, f.family, f.direction)
                 for f in sorted(rows, key=lambda x: (x.story_id, x.canonical_fact))]
        research_basis = [(f.story_id, f.canonical_fact, f.family)
                          for f in sorted(research_only.values(), key=lambda x: (x.story_id, x.canonical_fact))]
        fingerprint = hashlib.sha256(json.dumps(
            [theme.theme_id, basis, research_basis], ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")).hexdigest()
        all_rows = [*rows, *research_only.values()]
        assumptions = [f.to_dict() for f in rows if f.claim_status in {"assumption", "conditional_risk"}]
        supporting = [f.to_dict() for f in rows if f.claim_status not in {"assumption", "conditional_risk"}]
        mechanisms = _mechanism_inferences(all_rows)
        gaps = ["source independence is unknown", "causal linkage is unestablished"]
        if any(not f.known_at or f.known_at_quality == "unknown" for f in research_only.values()):
            gaps.append("部分事实 known_at 未知，仅作研究候选，不能证明在价格变动前已获知")
        if any(f.research_only for f in research_only.values()):
            gaps.append("行业原句仅作中性研究材料；不能据成本推出短缺、据终端出货推出AI内存需求或个股方向")
        if not history_qualified:
            gaps.append("有时点事实尚不足以形成历史候选依据")
        if any(f.claim_status == "company_forecast" for f in all_rows):
            gaps.append("公司预测能否兑现仍未知；预测数值不是已实现收入")
        if any(f.claim_status == "conditional_risk" for f in all_rows):
            gaps.append("潜在供过于求是条件性风险，尚无已证重大反证")
        return {
            "theme_id": theme.theme_id, "candidate_id": fingerprint,
            "state": "candidate_not_forming",
            "candidate_status": "worth_review" if history_qualified else "research_only",
            "facts": facts_out, "research_only_facts": research_out,
            "supporting_facts": supporting, "assumptions": assumptions,
            "verified_counter_evidence": [], "mechanism_inferences": mechanisms,
            "inference": " ; ".join(value["text"] for value in mechanisms) or "当前事实不足以支持具体经营机制推断。",
            "why_interesting": ("存在可核对的经营事实及其可能机制，适合研究；候选不证明因果或正式 Thesis。"
                                if all_rows else ""),
            "unknowns": gaps,
            "source_urls": sorted({f.source_url for f in all_rows if f.source_url}),
            "story_ids": stories, "family_coverage": families,
            "research_story_ids": sorted({f.story_id for f in research_only.values()}),
            "independence_status": "unknown", "independent_source_count": 0,
            "formal_thesis_state": formal_state, "formal_state_unchanged": True,
            "formal_vote_count": 0,
            "history_eligible": history_qualified,
            "as_of": cutoff.isoformat(),
        }
    except Exception:
        return None
