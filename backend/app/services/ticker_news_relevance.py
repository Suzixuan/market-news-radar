"""Deterministic presentation relevance for one ticker.

Provider ``related_symbols`` is retained as raw ingestion evidence, but it is
not sufficient to make an article user-visible as a primary ticker story.
This module deliberately has no persistence or model-provider dependency.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from app.core.config import RelationsConfig, WatchlistConfig
from app.models.news import NewsItem
from app.services.market_keywords import keyword_in

TickerNewsRelevance = Literal["DIRECT", "RELATED", "BROAD", "IRRELEVANT"]

_GENERIC_PATTERNS = (
    r"\b\d+\s+(?:top\s+)?(?:[a-z]+\s+)?stocks?\b",
    r"\bstocks?\s+to\s+buy\b",
    r"\bif\s+you(?:'d|\s+had)?\s+invested\b",
    r"\bwhale\s+(?:alerts?|activity)\b",
    r"\bstock\s+market\s+today\b",
    r"\bmarket\s+(?:wrap|roundup|update)\b",
    r"\bfutures\b.*\b(?:dow|nasdaq|s&p)\b",
    r"\b(?:dow|nasdaq|s&p)\b.*\bfutures\b",
    r"\bmarket\s+indexes?\b",
    r"\bbitcoin\b.*\b(?:stocks?|nvidia|intel|amd)\b",
)
_MULTI_SUBJECT = re.compile(r"\b(?:vs\.?|versus)\b|\bwhich\b.*\bstock\b", re.I)


@dataclass(frozen=True)
class RelevanceResult:
    classification: TickerNewsRelevance
    reason: str


class TickerNewsRelevanceService:
    """Classify raw NewsItem fields for a single ticker view."""

    def __init__(self, watchlist: WatchlistConfig, relations: RelationsConfig) -> None:
        self.watchlist = watchlist
        self.relations = relations
        self._symbols = {symbol.upper() for symbol in watchlist.all_symbols()}

    def classify(self, item: NewsItem, symbol: str) -> RelevanceResult:
        target = symbol.strip().upper()
        headline = item.title.strip()
        summary = (item.raw_text or "").strip()
        aliases, person_aliases = self._aliases(target)
        headline_target = self._matches_any(headline, [target, *aliases])
        summary_lead = summary[:320]
        summary_target = self._matches_any(summary_lead, [target, *aliases])
        person_hit = self._matches_any(headline, person_aliases)

        other_subjects = self._headline_company_symbols(headline) - {target}
        related_subjects = other_subjects & self._related_symbols(target)

        if self._is_generic(headline):
            if not headline_target and other_subjects:
                return RelevanceResult("IRRELEVANT", "其他公司 listicle，仅有 provider 关联")
            return RelevanceResult("BROAD", "泛市场/listicle 标题，不进入重点")

        if headline_target:
            if _MULTI_SUBJECT.search(headline):
                return RelevanceResult("BROAD", "比较型文章不是原始公司事件")
            if other_subjects and (
                self._first_company_symbol(headline) != target
                or self._target_position(headline, target) > 15
            ):
                return RelevanceResult("RELATED", "标题同时涉及目标与其他公司/同行")
            return RelevanceResult("DIRECT", "目标 ticker 或公司别名出现在标题")

        if person_hit:
            return RelevanceResult("RELATED", "人物别名仅提高关联性，不单独判重点")

        if related_subjects:
            return RelevanceResult("RELATED", "标题主体是明确同行或产业链公司")

        if other_subjects:
            return RelevanceResult("IRRELEVANT", "标题主体是其他非关联公司")

        if self._is_broad_context(headline, ""):
            return RelevanceResult("BROAD", "行业或市场背景新闻")

        if summary_target:
            if self.subject_evidence(item, target):
                return RelevanceResult("DIRECT", "摘要有目标公司自身具体变化的主谓证据")
            return RelevanceResult("IRRELEVANT", "摘要仅提及目标或表现对照，没有自身具体变化证据")

        if self._is_broad_context(headline, summary):
            return RelevanceResult("BROAD", "行业或市场背景新闻")

        if target in {value.upper() for value in item.related_symbols}:
            return RelevanceResult("IRRELEVANT", "仅有 provider ticker relation，正文无可见主体证据")
        return RelevanceResult("IRRELEVANT", "没有目标 ticker 的可证明关联")

    def subject_evidence(self, item: NewsItem, symbol: str) -> str | None:
        """Require an explicit company action, not a price-comparison mention."""
        aliases, _ = self._aliases(symbol)
        names = "|".join(re.escape(v) for v in [symbol, *aliases] if v)
        action = (r"(?:announc(?:es|ed)|launch(?:es|ed)|introduc(?:es|ed)|"
                  r"report(?:s|ed)|cut(?:s)?|rais(?:es|ed)|recall(?:s|ed)|"
                  r"sign(?:s|ed)|win(?:s)?|won|receiv(?:es|ed)|reduc(?:es|ed)|"
                  r"expand(?:s|ed)|delay(?:s|ed)|secur(?:es|ed)|cancel(?:s|led))\b")
        pattern = rf"(?<![a-z0-9])(?:{names})(?![a-z0-9])\s+(?:(?:has|had|just|today)\s+)*{action}"
        for sentence in re.split(r"(?<=[.!?])\s+", item.raw_text or ""):
            if re.search(pattern, sentence, re.I):
                return sentence
        return None

    def content_evidence(self, item: NewsItem, symbol: str) -> tuple[str, str] | None:
        """Evidence for editorial display; raw/peer relations never suffice."""
        result = self.classify(item, symbol)
        aliases, _ = self._aliases(symbol)
        if re.search(r"\b(?:dow|nasdaq|market roundup|market wrap)\b", item.title, re.I):
            # A market wrap's ticker roll-call is not per-company evidence.
            specific = self.subject_evidence(item, symbol)
            return ("raw_text", specific) if specific else None
        # Bare ticker evidence preserves case: ordinary 'be'/'now' is not a company.
        named_in_title = self._matches_any(item.title, aliases) or bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(symbol)}(?![A-Za-z0-9])", item.title))
        if result.classification in {"DIRECT", "RELATED"} and named_in_title:
            return "title", item.title
        evidence = self.subject_evidence(item, symbol)
        named_in_summary = self._matches_any(evidence or "", aliases) or bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(symbol)}(?![A-Za-z0-9])", evidence or ""))
        if evidence and named_in_summary and result.classification == "DIRECT":
            return "raw_text", evidence
        return None

    def _aliases(self, symbol: str) -> tuple[list[str], list[str]]:
        details = self.watchlist.symbol_details.get(symbol, {})
        aliases: list[str] = []
        people: list[str] = []
        if isinstance(details, dict):
            company = str(details.get("company") or "").strip()
            if company:
                aliases.append(company)
            aliases.extend(str(value).strip() for value in details.get("aliases", []) if value)
            people.extend(str(value).strip() for value in details.get("person_aliases", []) if value)
        return aliases, people

    def _headline_company_symbols(self, headline: str) -> set[str]:
        matched: set[str] = set()
        for symbol in self._symbols:
            aliases, _ = self._aliases(symbol)
            if self._matches_any(headline, [symbol, *aliases]):
                matched.add(symbol)
        return matched

    def _first_company_symbol(self, headline: str) -> str | None:
        positions: list[tuple[int, str]] = []
        lowered = headline.lower()
        for symbol in self._symbols:
            aliases, _ = self._aliases(symbol)
            for value in [symbol, *aliases]:
                match = re.search(rf"(?<![0-9a-z]){re.escape(value.lower())}(?![0-9a-z])", lowered)
                if match:
                    positions.append((match.start(), symbol))
        return min(positions)[1] if positions else None

    def _target_position(self, headline: str, symbol: str) -> int:
        aliases, _ = self._aliases(symbol)
        lowered = headline.lower()
        positions = [
            match.start()
            for value in [symbol, *aliases]
            if (match := re.search(rf"(?<![0-9a-z]){re.escape(value.lower())}(?![0-9a-z])", lowered))
        ]
        return min(positions) if positions else 10_000

    def _related_symbols(self, symbol: str) -> set[str]:
        related = {value.upper() for value in self.relations.peers.get(symbol, [])}
        for info in self.relations.sectors.values():
            if not isinstance(info, dict):
                continue
            members = {str(value).upper() for value in info.get("symbols", [])}
            if symbol in members:
                related.update(members - {symbol})
        return related

    @staticmethod
    def _matches_any(text: str, values: list[str]) -> bool:
        return any(value and keyword_in(text, value) for value in values)

    @staticmethod
    def _is_generic(headline: str) -> bool:
        return any(re.search(pattern, headline, re.I) for pattern in _GENERIC_PATTERNS)

    def _is_broad_context(self, headline: str, summary: str) -> bool:
        text = f"{headline} {summary[:500]}"
        markers = ("stock market", "nasdaq", "dow jones", "s&p 500", "fed ",
                   "interest rate", "inflation", "ai stocks", "ai backlash",
                   "ai slowdown", "ai safety", "semiconductor stocks")
        mentioned = self._headline_company_symbols(headline)
        return len(mentioned) >= 3 or any(keyword_in(text, marker) for marker in markers)
