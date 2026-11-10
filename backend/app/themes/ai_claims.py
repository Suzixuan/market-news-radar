"""Quoted AI candidates verified by the existing deterministic Theme extractor."""
from __future__ import annotations

from dataclasses import replace
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.news import NewsItem
from app.themes.config import ThemeDefinition
from app.themes.extractor import extract_claims_for_article, is_hedged, match_theme
from app.themes.models import Claim


class AIClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_quote: str = Field(min_length=8, max_length=500)
    family: Literal["DEMAND", "SUPPLY", "PRICING", "INVENTORY", "CAPEX", "CUSTOMER", "PRODUCT_MIX", "INDUSTRY", "ANALYST", "MACRO", "COUNTER_EVIDENCE", "UNKNOWN"]
    direction: Literal["supports", "contradicts", "neutral", "uncertain"]
    core_premise: Literal["AI_MEMORY_DEMAND", "TIGHT_SUPPLY", "RISING_PRICING"] | None = None
    counter_outcome: Literal["counter_signal", "premise_refutation"] | None = None
    important_counter: bool = False
    uncertain: bool = False
    post_hoc: bool = False


def verified_claims(theme: ThemeDefinition, item: NewsItem, raw: list[dict], *, enabled: bool = False,
                    audit: list[dict] | None = None) -> list[Claim]:
    if not enabled:
        return []
    audit = audit if audit is not None else []
    matched = match_theme(theme, item)
    if not matched.matched:
        return []
    # Keep the existing no-AI facts. A failed AI extraction cannot remove them.
    baseline = extract_claims_for_article(theme, item, matched)
    result = list(baseline)
    seen = {(c.family, c.direction, c.core_premise, c.counter_outcome) for c in baseline}
    source = item.title + "\n" + str(item.raw_text or "")
    for index, value in enumerate(raw):
        try:
            candidate = AIClaim.model_validate(value)
            if candidate.fact_quote not in source:
                raise ValueError("quote_not_in_original")
            # A read-only excerpt DTO; it is never written to NewsRepository/Story.
            excerpt = item.model_copy(update={"title": candidate.fact_quote, "raw_text": ""})
            excerpt_match = match_theme(theme, excerpt)
            native = extract_claims_for_article(theme, excerpt, excerpt_match) if excerpt_match.matched else []
            eligible = [c for c in native if c.family == candidate.family and c.family != "UNKNOWN"
                        and c.core_premise == candidate.core_premise and c.direction == candidate.direction
                        and c.counter_outcome == candidate.counter_outcome]
            if not eligible:
                raise ValueError("native_rule_did_not_confirm_claim_semantics")
            for claim in eligible:
                key = (claim.family, claim.direction, claim.core_premise, claim.counter_outcome)
                if key in seen:
                    continue
                uncertain = claim.uncertain or candidate.uncertain or is_hedged(candidate.fact_quote)
                # Native rules, not the model, establish relation/outcome/quality.
                result.append(replace(claim, original_source=None,
                                      uncertain=uncertain, post_hoc=claim.post_hoc or candidate.post_hoc,
                                      source_kind="ai_quote_verified_by_native_rule"))
                seen.add(key)
            audit.append({"index": index, "status": "native_semantics_confirmed"})
        except (ValueError, TypeError):
            audit.append({"index": index, "status": "rejected", "reason": "invalid_quote_or_unconfirmed_native_semantics"})
    return result
