"""Read-time Catalyst quality gate without changing the database schema."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from app.models.catalyst_event import CatalystEvent
from app.models.incident import Incident
from app.models.news import NewsItem
from app.services.ticker_news_relevance import TickerNewsRelevanceService

CatalystQualityType = Literal[
    "DIRECT_EVENT", "SYMPATHY", "MARKET_CONTEXT", "TRADING_ACTIVITY", "EXPLANATION_ARTICLE"
]

_GENERIC_FLOW = re.compile(r"\bwhale\s+(?:alerts?|activity)\b|\boptions?\s+activity\b", re.I)


@dataclass(frozen=True)
class CatalystQuality:
    quality_type: CatalystQualityType
    include_in_default: bool
    primary_news_item_id: str | None
    display_summary: str
    symbol_relations: dict[str, str]
    reason: str


class CatalystQualityService:
    def __init__(self, relevance: TickerNewsRelevanceService) -> None:
        self.relevance = relevance

    def assess(
        self,
        event: CatalystEvent,
        news_items: list[NewsItem],
        symbols: list[str],
        incidents: list[Incident],
    ) -> CatalystQuality:
        primary = self._primary(event, news_items)
        relations: dict[str, str] = {}
        for symbol in symbols:
            result = self.relevance.classify(primary, symbol) if primary else None
            relations[symbol] = {
                "DIRECT": "DIRECT",
                "RELATED": "SYMPATHY",
                "BROAD": "MARKET_CONTEXT",
                "IRRELEVANT": "UNRELATED",
            }.get(result.classification if result else "IRRELEVANT", "UNRELATED")

        title = primary.title if primary else event.headline
        if _GENERIC_FLOW.search(title):
            quality_type: CatalystQualityType = "TRADING_ACTIVITY"
            include = False
            reason = "generic whale/options flow 不进入默认催化"
        elif primary and self._published_after_move(primary, incidents):
            quality_type = "EXPLANATION_ARTICLE"
            include = any(value in {"DIRECT", "SYMPATHY"} for value in relations.values())
            reason = "报道发布时间晚于异动，标记为事后解释"
        elif any(value == "DIRECT" for value in relations.values()):
            quality_type = "DIRECT_EVENT"
            include = True
            reason = "至少一个 affected ticker 与来源新闻为直接关系"
        elif any(value == "SYMPATHY" for value in relations.values()):
            quality_type = "SYMPATHY"
            include = True
            reason = "affected ticker 为同行或产业链映射"
        elif event.event_type == "MACRO":
            quality_type = "MARKET_CONTEXT"
            include = False
            reason = "市场背景保留在全部视图"
        else:
            quality_type = "TRADING_ACTIVITY"
            include = False
            reason = "缺少进入默认催化流的 ticker-specific 证据"

        source = (primary.source or "").strip() if primary else ""
        display_summary = title
        if source:
            display_summary = f"{title}（来源：{source}）"
        return CatalystQuality(
            quality_type=quality_type,
            include_in_default=include,
            primary_news_item_id=primary.id if primary else None,
            display_summary=display_summary,
            symbol_relations=relations,
            reason=reason,
        )

    @staticmethod
    def _primary(event: CatalystEvent, items: list[NewsItem]) -> NewsItem | None:
        if not items:
            return None
        exact = next((item for item in items if item.title.strip() == event.headline.strip()), None)
        return exact or min(items, key=lambda item: (item.published_at_utc, item.id))

    @staticmethod
    def _published_after_move(item: NewsItem, incidents: list[Incident]) -> bool:
        if not incidents:
            return False
        earliest_move = min(incident.first_detected_at_utc for incident in incidents)
        return item.published_at_utc > earliest_move + timedelta(minutes=2)
