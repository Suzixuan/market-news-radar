"""Read-only two-path selection over existing Story mappings; no rule changes."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import math
import random
import re
from typing import Mapping, Sequence

from app.models.news import NewsItem
from app.alerts.rules import URGENT_RULES
from app.themes.config import ThemeDefinition
from app.themes.extractor import extract_claims_for_article, match_theme


_DISCLOSURE = re.compile(r"(?i)\b(?:settlement|licens\w*|signed|signs|agreement|contract|offtake|VPPA|"
                         r"confirms?|den(?:y|ies|ied)|force majeure|project jupiter|guidance|"
                         r"convertible|financing|acquisition|merger|resign\w*)\b")


@dataclass(frozen=True)
class Selection:
    article_id: str
    story_id: str | None
    paths: tuple[str, ...]
    stratum: str
    selected: bool
    audit_sample: bool
    families: tuple[str, ...]
    timing: str
    reason: str


def select_candidates(items: Sequence[NewsItem], *, story_mapping: Mapping[str, str],
                      rule_actions: Mapping[str, str], theme: ThemeDefinition,
                      known_at: Mapping[str, str] | None = None,
                      novelty: Mapping[str, str] | None = None,
                      sample_fraction: float = 0.1, seed: int = 20261013) -> list[Selection]:
    if not 0 < sample_fraction <= 1:
        raise ValueError("audit_sample_fraction_must_be_positive")
    if len({x.id for x in items}) != len(items):
        raise ValueError("duplicate_article_ids")
    rows, pools = [], defaultdict(list)
    for item in sorted(items, key=lambda x: x.id):
        story = story_mapping.get(item.id)
        action = rule_actions.get(item.id, "UNKNOWN")
        match = match_theme(theme, item)
        claims = extract_claims_for_article(theme, item, match) if match.matched else []
        families = tuple(sorted({x.family for x in claims}))
        fundamental = any(x not in ("PRICE_CONFIRMATION", "ANALYST", "UNKNOWN") for x in families)
        paths = []
        # REVIEW_PENDING is the existing uncertain-event outcome, not a new policy.
        text = item.title + "\n" + (item.raw_text or "")
        ambiguous_fact = action == "REVIEW_PENDING" and (
            any(rule.matches(text) for rule in URGENT_RULES) or bool(_DISCLOSURE.search(text)))
        if action in ("BREAKING", "MATERIAL_UPDATE") or ambiguous_fact:
            paths.append("single_event")
        if match.matched and fundamental:
            paths.append("theme_evidence")
        stratum = "theme_low_information" if match.matched else "other_filtered"
        if (novelty or {}).get(item.id) in ("duplicate", "unchanged", "old"):
            stratum = "theme_old_or_duplicate" if match.matched else "other_old_or_duplicate"
            paths = []
        if not story:
            paths = []
        selected = bool(paths)
        row = Selection(item.id, story, tuple(paths), stratum, selected, False, families,
                        "BOUND_OBSERVATION" if (known_at or {}).get(item.id) else "TIMING_UNKNOWN",
                        "candidate" if selected else ("missing_existing_story" if not story else "retained_for_audit"))
        rows.append(row)
        if not selected and story:
            pools[stratum].append(len(rows) - 1)
    from dataclasses import replace
    for stratum, indexes in sorted(pools.items()):
        local_seed = int(hashlib.sha256(f"{seed}:{stratum}".encode()).hexdigest(), 16)
        for index in random.Random(local_seed).sample(indexes, math.ceil(len(indexes) * sample_fraction)):
            row = rows[index]
            tasks = ("single_event", "theme_evidence") if row.stratum.startswith("theme_") else ("single_event",)
            rows[index] = replace(row, paths=tasks, selected=True, audit_sample=True, reason="stratified_random_audit")
    return rows
