from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.alerts.decision import DecisionService
from app.alerts.policy import NotificationPolicy
from app.alerts.rules import UrgentRuleEngine
from app.alerts.session import classify_news_session, safe_news_session
from app.alerts.store import AlertStore
from app.alerts.worker import AlertWorker
from app.core.config import load_relations, load_watchlist
from app.db.database import init_db, upsert_news_items
from app.models.news import NewsItem, normalized_title


CONFIG = Path(__file__).parents[2] / "config"


def item(
    article_id: str,
    title: str,
    summary: str,
    *,
    published: datetime,
    received: datetime,
    symbol: str = "ORCL",
) -> NewsItem:
    return NewsItem(
        id=article_id,
        provider="finnhub",
        provider_id=article_id,
        source="Yahoo",
        title=title,
        normalized_title=normalized_title(title),
        url=f"https://example.test/{article_id}",
        published_at_utc=published,
        provider_received_at_utc=received,
        related_symbols=[symbol],
        raw_text=summary,
        fetched_at_utc=received,
        persisted_at_utc=received,
    )


def worker(
    market: Path,
    state: Path,
    *,
    now: datetime,
    display_timezone: str = "America/Los_Angeles",
) -> AlertWorker:
    store = AlertStore(state, clock=lambda: now)
    store.initialize()
    ai = DecisionService(adapter=None, enabled=False)
    return AlertWorker(
        news_db_path=market,
        store=store,
        decisions=ai,
        policy=NotificationPolicy(
            rules=UrgentRuleEngine(load_watchlist(CONFIG), load_relations(CONFIG)),
            ai=ai,
        ),
        alert_mode="shadow",
        display_timezone=display_timezone,
        clock=lambda: now,
    )


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 9, 25, 9, 0, tzinfo=timezone.utc), "overnight"),
        (datetime(2026, 9, 25, 11, 0, tzinfo=timezone.utc), "premarket"),
        (datetime(2026, 9, 25, 15, 0, tzinfo=timezone.utc), "regular"),
        (datetime(2026, 9, 25, 21, 0, tzinfo=timezone.utc), "afterhours"),
        (datetime(2026, 9, 26, 15, 0, tzinfo=timezone.utc), "weekend"),
    ],
)
def test_session_labels_are_pt_metadata_only(moment, expected) -> None:
    assert classify_news_session(moment) == expected


def test_bad_session_label_is_non_blocking_but_news_times_require_timezone() -> None:
    assert safe_news_session(datetime(2026, 9, 25, 12, 0)) == "unknown"
    with pytest.raises(ValidationError, match="timezone-aware"):
        item(
            "naive",
            "Oracle issues force majeure notice",
            "Oracle sent a force majeure notice.",
            published=datetime(2026, 9, 25, 12, 0),
            received=datetime(2026, 9, 25, 12, 1, tzinfo=timezone.utc),
        )
    aware = item(
        "aware",
        "Oracle publishes an update",
        "Oracle published an update.",
        published=datetime(
            2026, 9, 25, 4, 0, tzinfo=timezone(timedelta(hours=-7))
        ),
        received=datetime(2026, 9, 25, 11, 1, tzinfo=timezone.utc),
    )
    assert aware.published_at_utc == datetime(2026, 9, 25, 11, 0, tzinfo=timezone.utc)


def test_session_label_failure_does_not_block_material_notification(tmp_path) -> None:
    market = tmp_path / "market.db"
    state = tmp_path / "state.db"
    init_db(market)
    now = datetime(2026, 9, 25, 15, 2, tzinfo=timezone.utc)
    breach = item(
        "invalid-zone-breach",
        "Microsoft confirms material cybersecurity breach",
        "Microsoft disclosed a material cybersecurity breach affecting customers.",
        published=now - timedelta(minutes=2),
        received=now - timedelta(minutes=1),
        symbol="MSFT",
    )
    upsert_news_items(market, [breach])
    alert_worker = worker(
        market,
        state,
        now=now,
        display_timezone="Invalid/Timezone",
    )
    alert_worker.store.establish_baseline([])
    scan = asyncio.run(alert_worker.scan_once())
    assert scan["session"] == "unknown"
    assert scan["rule_critical"] == 1
    assert scan["would_send"] == 1


def test_weekend_major_news_is_evaluated_and_session_is_persisted(tmp_path) -> None:
    market = tmp_path / "market.db"
    state = tmp_path / "state.db"
    init_db(market)
    now = datetime(2026, 9, 26, 15, 2, tzinfo=timezone.utc)
    breach = item(
        "weekend-breach",
        "Microsoft confirms material cybersecurity breach",
        "Microsoft disclosed a material cybersecurity breach affecting customers.",
        published=now - timedelta(minutes=2),
        received=now - timedelta(minutes=1),
        symbol="MSFT",
    )
    upsert_news_items(market, [breach])
    alert_worker = worker(market, state, now=now)
    alert_worker.store.establish_baseline([])
    scan = asyncio.run(alert_worker.scan_once())
    assert scan["session"] == "weekend"
    assert scan["rule_critical"] == 1
    assert scan["would_send"] == 1
    assert scan["queued"] == 0
    with alert_worker.store.connect() as conn:
        article = conn.execute(
            "SELECT source_session,received_session FROM article_state WHERE article_id=?",
            (breach.id,),
        ).fetchone()
        event = conn.execute("SELECT session FROM event_state").fetchone()
    assert dict(article) == {"source_session": "weekend", "received_session": "weekend"}
    assert event["session"] == "weekend"


def test_one_worker_continues_across_all_session_labels(tmp_path) -> None:
    market = tmp_path / "market.db"
    state = tmp_path / "state.db"
    init_db(market)
    clock = {"now": datetime(2026, 9, 24, 9, 0, tzinfo=timezone.utc)}
    store = AlertStore(state, clock=lambda: clock["now"])
    store.initialize()
    ai = DecisionService(adapter=None, enabled=False)
    alert_worker = AlertWorker(
        news_db_path=market,
        store=store,
        decisions=ai,
        policy=NotificationPolicy(
            rules=UrgentRuleEngine(load_watchlist(CONFIG), load_relations(CONFIG)),
            ai=ai,
        ),
        alert_mode="shadow",
        clock=lambda: clock["now"],
    )
    alert_worker.store.establish_baseline([])

    moments = [
        (datetime(2026, 9, 24, 9, 0, tzinfo=timezone.utc), "overnight"),
        (datetime(2026, 9, 24, 11, 0, tzinfo=timezone.utc), "premarket"),
        (datetime(2026, 9, 24, 15, 0, tzinfo=timezone.utc), "regular"),
        (datetime(2026, 9, 24, 21, 0, tzinfo=timezone.utc), "afterhours"),
        (datetime(2026, 9, 26, 15, 0, tzinfo=timezone.utc), "weekend"),
    ]
    for index, (moment, expected_session) in enumerate(moments):
        clock["now"] = moment
        upsert_news_items(
            market,
            [
                item(
                    f"continuous-{index}",
                    f"Oracle publishes routine company update {index}",
                    "Oracle published a routine company update without a material event.",
                    published=moment - timedelta(minutes=2),
                    received=moment - timedelta(minutes=1),
                )
            ],
        )
        scan = asyncio.run(alert_worker.scan_once())
        assert scan["session"] == expected_session
        assert scan["news_received"] == 1


def test_weekday_holiday_label_does_not_suppress_material_news(tmp_path) -> None:
    market = tmp_path / "market.db"
    state = tmp_path / "state.db"
    init_db(market)
    now = datetime(2026, 12, 25, 15, 2, tzinfo=timezone.utc)
    breach = item(
        "holiday-breach",
        "Microsoft confirms material cybersecurity breach",
        "Microsoft disclosed a material cybersecurity breach affecting customers.",
        published=now - timedelta(minutes=2),
        received=now - timedelta(minutes=1),
        symbol="MSFT",
    )
    upsert_news_items(market, [breach])
    alert_worker = worker(market, state, now=now)
    alert_worker.store.establish_baseline([])
    scan = asyncio.run(alert_worker.scan_once())
    # The lightweight label has no exchange-calendar authority. Notification
    # policy must therefore still evaluate a material event on a market holiday.
    assert scan["session"] == "regular"
    assert scan["rule_critical"] == 1
    assert scan["would_send"] == 1


def test_pt_midnight_reprint_reuses_story_and_restart_cursor(tmp_path) -> None:
    market = tmp_path / "market.db"
    state = tmp_path / "state.db"
    init_db(market)
    first_published = datetime(2026, 9, 26, 6, 58, tzinfo=timezone.utc)  # 23:58 PT
    first_received = first_published + timedelta(minutes=1)
    first = item(
        "midnight-first",
        "Oracle invokes force majeure on Project Jupiter",
        "Oracle sent a force majeure notice for Project Jupiter.",
        published=first_published,
        received=first_received,
    )
    upsert_news_items(market, [first])
    first_worker = worker(market, state, now=first_received)
    first_worker.store.establish_baseline([])
    assert asyncio.run(first_worker.scan_once())["would_send"] == 1

    reprint_published = datetime(2026, 9, 26, 7, 3, tzinfo=timezone.utc)  # 00:03 PT
    reprint_received = reprint_published + timedelta(minutes=1)
    reprint = item(
        "midnight-reprint",
        "Project Jupiter concerns follow Oracle force majeure notice",
        "The Oracle Project Jupiter force majeure notice was repeated without a new fact.",
        published=reprint_published,
        received=reprint_received,
    )
    upsert_news_items(market, [reprint])
    restarted = worker(market, state, now=reprint_received)
    scan = asyncio.run(restarted.scan_once())
    assert scan["news_received"] == 1
    assert scan["would_send"] == 0
    assert scan["deduped"] == 1
    with restarted.store.connect() as conn:
        rows = conn.execute(
            "SELECT article_id,event_id FROM article_state "
            "WHERE article_id IN (?,?) ORDER BY article_id",
            (first.id, reprint.id),
        ).fetchall()
    assert len({row["event_id"] for row in rows}) == 1
    assert asyncio.run(worker(market, state, now=reprint_received).scan_once())["news_received"] == 0


def test_shadow_runner_has_no_market_session_start_gate() -> None:
    script = (Path(__file__).parents[2] / "scripts" / "run-telegram-shadow-window.ps1").read_text(
        encoding="utf-8"
    )
    assert "AllowOutsideWindow" not in script
    assert "Outside the required 04:00-08:00" not in script
    assert "[ValidateRange(1, 10000)]" in script
    assert "-ConsumeExistingDb" in script
    assert '$env:MNR_TELEGRAM_SEND_ENABLED = "false"' in script
