from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.core.config import Settings, load_relations, load_watchlist
from app.models.catalyst_event import CatalystEvent
from app.models.incident import Incident
from app.models.news import NewsItem, normalized_title
from app.services.catalyst_quality import CatalystQualityService
from app.services.ticker_news_relevance import TickerNewsRelevanceService

NOW = datetime(2026, 9, 14, 16, 0, tzinfo=timezone.utc)


def _news(title: str, symbols: list[str], *, at: datetime = NOW, news_id: str = "n1") -> NewsItem:
    return NewsItem(
        id=news_id,
        provider="finnhub",
        provider_id=news_id,
        source="Yahoo",
        title=title,
        normalized_title=normalized_title(title),
        url=f"https://example.invalid/{news_id}",
        published_at_utc=at,
        related_symbols=symbols,
        fetched_at_utc=at,
    )


def _relevance() -> TickerNewsRelevanceService:
    settings = Settings()
    return TickerNewsRelevanceService(
        load_watchlist(settings.config_dir), load_relations(settings.config_dir)
    )


def _incident(symbol: str, at: datetime) -> Incident:
    return Incident(
        id=f"i-{symbol}", symbol=symbol, direction="DOWN",
        first_detected_at_utc=at, last_detected_at_utc=at,
        latest_price=100.0,
    )


def _event(item: NewsItem, event_type: str = "DIRECT") -> CatalystEvent:
    return CatalystEvent(
        id="ce-1", headline=item.title, summary="wrong unrelated explanation",
        event_type=event_type, published_at_utc=item.published_at_utc,
    )


def test_provider_relation_alone_does_not_make_netflix_direct_for_nvda() -> None:
    result = _relevance().classify(_news("Why Netflix Stock Rallied Today", ["NVDA"]), "NVDA")
    assert result.classification == "IRRELEVANT"


def test_broadcom_is_direct_for_avgo_and_related_for_nvda() -> None:
    item = _news("Broadcom Drops 4% as AI Forecast Meets Slowdown Fears", ["AVGO", "NVDA"])
    service = _relevance()
    assert service.classify(item, "AVGO").classification == "DIRECT"
    assert service.classify(item, "NVDA").classification == "RELATED"


def test_nvidia_in_headline_is_direct_for_nvda() -> None:
    result = _relevance().classify(_news("Nvidia launches a new Blackwell platform", ["NVDA"]), "NVDA")
    assert result.classification == "DIRECT"


def test_catalyst_summary_and_primary_id_come_from_same_news_item() -> None:
    item = _news("Corning Stock Slides Monday: What's Happening?", ["GLW"], news_id="glw")
    quality = CatalystQualityService(_relevance()).assess(
        _event(item), [item], ["GLW"], [_incident("GLW", NOW + timedelta(minutes=1))]
    )
    assert quality.primary_news_item_id == "glw"
    assert item.title in quality.display_summary
    assert "wrong unrelated explanation" not in quality.display_summary


def test_glw_offering_is_direct_and_lite_is_sympathy() -> None:
    item = _news(
        "Corning Tumbles 12% on $2B Equity Offering; Coherent Sinks, Lumentum Drops",
        ["GLW", "COHR", "LITE"], news_id="offering",
    )
    quality = CatalystQualityService(_relevance()).assess(
        _event(item), [item], ["GLW", "LITE"], [_incident("GLW", NOW + timedelta(minutes=1))]
    )
    assert quality.symbol_relations == {"GLW": "DIRECT", "LITE": "SYMPATHY"}


def test_generic_whale_article_is_excluded_from_default_catalyst() -> None:
    item = _news("10 Information Technology Stocks With Whale Activity", ["INTC"])
    quality = CatalystQualityService(_relevance()).assess(
        _event(item, "TRADING"), [item], ["INTC"], [_incident("INTC", NOW)]
    )
    assert quality.quality_type == "TRADING_ACTIVITY"
    assert quality.include_in_default is False


def test_article_after_move_is_explanation_not_original_direct_catalyst() -> None:
    item = _news("Palo Alto Networks explains why shares rose today", ["PANW"], at=NOW)
    quality = CatalystQualityService(_relevance()).assess(
        _event(item), [item], ["PANW"], [_incident("PANW", NOW - timedelta(minutes=10))]
    )
    assert quality.quality_type == "EXPLANATION_ARTICLE"
    assert quality.include_in_default is True
