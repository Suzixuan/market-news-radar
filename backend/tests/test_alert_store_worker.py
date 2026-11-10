from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from app.alerts.decision import AlertDecision, DecisionService, StaticDecisionAdapter
from app.alerts.store import AlertStore, destination_key
from app.alerts.telegram import DeliveryStatus, SendReceipt, SendResult
from app.alerts.worker import AlertWorker, build_event_id, format_alert_message
from app.db.database import init_db, upsert_news_items
from app.models.news import NewsItem


NOW = datetime(2026, 9, 24, 16, 0, tzinfo=timezone.utc)


def article(
    article_id: str,
    title: str,
    *,
    raw: str = "ACME confirms the factory closure.",
    published: datetime = NOW,
    fetched: datetime = NOW,
    source_updated: datetime | None = None,
) -> NewsItem:
    return NewsItem(
        id=article_id,
        provider="alpaca",
        provider_id=article_id,
        source="Reuters",
        title=title,
        normalized_title=title.lower(),
        url=f"https://example.test/{article_id}",
        published_at_utc=published,
        source_updated_at_utc=source_updated,
        provider_received_at_utc=None,
        related_symbols=["ACME"],
        raw_text=raw,
        fetched_at_utc=fetched,
    )


def decision(item: NewsItem, *, action: str = "BREAKING", fact: str = "工厂停产六周") -> AlertDecision:
    return AlertDecision(
        action=action,
        primary_symbols=["ACME"],
        event_type="运营",
        new_fact_zh=fact,
        why_it_matters_zh="影响近期产能",
        uncertainty_zh="以公司披露为准",
        evidence_ids=[item.id],
        material_change_from_previous=("停产期由两周改为六周" if action == "MATERIAL_UPDATE" else None),
    )


def record(
    store: AlertStore,
    item: NewsItem,
    verdict: AlertDecision,
    *,
    enqueue: bool = True,
    event_id: str | None = None,
) -> str | None:
    return store.record_decision(
        item=item,
        decision=verdict,
        event_id=event_id or build_event_id(item, verdict),
        message_text="测试消息",
        destination=destination_key("123"),
        enqueue=enqueue,
        ai_started_at=NOW,
        ai_finished_at=NOW,
    )


def counts(store: AlertStore, table: str) -> int:
    with store.connect() as conn:
        return int(conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"])


def test_cold_start_baseline_never_enqueues_history(tmp_path) -> None:
    market = tmp_path / "market.db"
    init_db(market)
    old = article("old", "ACME old factory update")
    upsert_news_items(market, [old])
    store = AlertStore(tmp_path / "state.db", clock=lambda: NOW)
    store.initialize()
    adapter = StaticDecisionAdapter({old.id: decision(old).model_dump()})
    worker = AlertWorker(
        news_db_path=market,
        store=store,
        decisions=DecisionService(adapter=adapter, enabled=True),
        alert_mode="live",
        telegram_sender=object(),  # only establishes baseline; never called
        telegram_chat_id="123",
    )
    result = asyncio.run(worker.scan_once())
    assert result["baseline"] == 1
    assert result["evaluated"] == 0
    assert result["queued"] == 0
    assert result["news_received"] == 0
    assert adapter.calls == 0
    assert counts(store, "outbox") == 0


def test_duplicate_reprints_once_but_distinct_same_ticker_events_survive(tmp_path) -> None:
    store = AlertStore(tmp_path / "state.db", clock=lambda: NOW)
    store.initialize()
    first = article("a", "ACME factory closes")
    reprint = article("b", "ACME confirms production halt after supplier report")
    first_id = record(store, first, decision(first))
    assert first_id is not None
    assert record(store, reprint, decision(reprint)) is None
    assert counts(store, "outbox") == 1

    second_event = article("c", "ACME chief executive resigns")
    assert record(store, second_event, decision(second_event, fact="CEO 辞职")) is not None
    assert counts(store, "outbox") == 2


def test_three_publishers_with_different_headlines_share_one_fact_event(tmp_path) -> None:
    store = AlertStore(tmp_path / "state.db", clock=lambda: NOW)
    store.initialize()
    rows = [
        article("wire-1", "ACME factory closes for six weeks"),
        article("wire-2", "Supplier disruption halts ACME production"),
        article("wire-3", "ACME confirms extended manufacturing shutdown"),
    ]
    for item in rows:
        record(store, item, decision(item, fact="工厂停产六周"))
    assert counts(store, "event_state") == 1
    assert counts(store, "outbox") == 1


def test_material_revision_replies_to_first_receipt_and_timestamp_only_is_not_revision(tmp_path) -> None:
    store = AlertStore(tmp_path / "state.db", clock=lambda: NOW)
    store.initialize()
    original = article("same", "ACME factory closes", raw="ACME closes for two weeks.")
    event_id = build_event_id(original, decision(original))
    assert record(store, original, decision(original), event_id=event_id)
    claimed = store.claim_due()
    assert claimed is not None
    store.complete_delivery(
        claimed,
        SendResult(
            DeliveryStatus.SENT,
            (SendReceipt(message_id=77, accepted_at="2026-09-24T16:00:01Z"),),
        ),
    )

    timestamp_only = original.model_copy(
        update={"source_updated_at_utc": NOW + timedelta(minutes=3)}
    )
    assert timestamp_only.content_version() == original.content_version()
    assert store.article_needs_evaluation(timestamp_only) is False

    revised = original.model_copy(
        update={
            "raw_text": "ACME now closes for six weeks.",
            "source_updated_at_utc": NOW + timedelta(minutes=4),
        }
    )
    assert store.article_needs_evaluation(revised) is True
    update = decision(revised, action="MATERIAL_UPDATE", fact="停产期延长至六周")
    outbox_id = record(store, revised, update, event_id=event_id)
    assert outbox_id is not None
    with store.connect() as conn:
        row = conn.execute("SELECT * FROM outbox WHERE id=?", (outbox_id,)).fetchone()
    assert row["material_revision"] == 2
    assert row["reply_to_message_id"] == 77


def test_unsent_older_revision_is_suppressed_before_latest_is_claimed(tmp_path) -> None:
    store = AlertStore(tmp_path / "state.db", clock=lambda: NOW)
    store.initialize()
    original = article("supersede", "ACME factory closes", raw="ACME closes for two weeks.")
    event_id = build_event_id(original, decision(original))
    record(store, original, decision(original), event_id=event_id)
    revised = original.model_copy(update={"raw_text": "ACME now closes for six weeks."})
    record(
        store,
        revised,
        decision(revised, action="MATERIAL_UPDATE", fact="停产期延长至六周"),
        event_id=event_id,
    )
    claimed = store.claim_due()
    assert claimed is not None and claimed.material_revision == 2
    assert store.snapshot()["outbox"] == {
        "expired_or_suppressed": 1,
        "sending": 1,
    }


def test_shadow_records_suppressed_outbox_and_null_provider_received_time(tmp_path) -> None:
    store = AlertStore(tmp_path / "state.db", clock=lambda: NOW)
    store.initialize()
    news = article("shadow", "ACME factory closes")
    outbox_id = record(store, news, decision(news), enqueue=False)
    with store.connect() as conn:
        outbox = conn.execute("SELECT status FROM outbox WHERE id=?", (outbox_id,)).fetchone()
        state = conn.execute(
            "SELECT collector_received_at_utc FROM article_state WHERE article_id=?",
            (news.id,),
        ).fetchone()
    assert outbox["status"] == "expired_or_suppressed"
    # Collector fetch time is known, but provider-internal receive time remains
    # null on the NewsItem rather than being fabricated.
    assert news.provider_received_at_utc is None
    assert state["collector_received_at_utc"] == "2026-09-24T16:00:00+00:00"


def test_delivery_retry_recovery_budget_and_single_instance_lease(tmp_path) -> None:
    now = [NOW]
    store = AlertStore(tmp_path / "state.db", clock=lambda: now[0])
    store.initialize()
    news = article("delivery", "ACME factory closes")
    record(store, news, decision(news))
    claimed = store.claim_due()
    assert claimed is not None
    store.complete_delivery(
        claimed,
        SendResult(DeliveryStatus.RETRY_WAIT, retry_after=17, error="rate_limited"),
    )
    assert store.claim_due() is None
    now[0] += timedelta(seconds=17)
    retry = store.claim_due()
    assert retry is not None and retry.attempts == 2

    assert store.recover_interrupted_sends() == 1
    unknown_retry = store.claim_due()
    assert unknown_retry is not None
    assert unknown_retry.status_before_claim == "delivery_unknown"
    assert unknown_retry.unknown_retry_count == 1
    store.complete_delivery(
        unknown_retry,
        SendResult(DeliveryStatus.DELIVERY_UNKNOWN, error="response_lost"),
    )
    now[0] += timedelta(minutes=2)
    assert store.claim_due() is None

    assert store.reserve_ai_budget(call_limit=1, token_limit=10, tokens=7) is True
    assert store.reserve_ai_budget(call_limit=1, token_limit=10, tokens=1) is False
    assert store.acquire_lease("worker", "one", ttl_seconds=30) is True
    assert store.acquire_lease("worker", "two", ttl_seconds=30) is False
    store.release_lease("worker", "one")
    assert store.acquire_lease("worker", "two", ttl_seconds=30) is True


def test_permanent_target_error_disables_following_outbox_rows(tmp_path) -> None:
    store = AlertStore(tmp_path / "state.db", clock=lambda: NOW)
    store.initialize()
    first = article("denied-1", "ACME factory closes")
    second = article("denied-2", "ACME chief executive resigns")
    record(store, first, decision(first))
    record(store, second, decision(second, fact="CEO 辞职"))
    claimed = store.claim_due()
    assert claimed is not None
    store.complete_delivery(
        claimed,
        SendResult(
            DeliveryStatus.FAILED_PERMANENT,
            error="access_rejected",
            disable_destination=True,
        ),
    )
    assert store.claim_due() is None
    with store.connect() as conn:
        statuses = {
            row["status"]: row["n"]
            for row in conn.execute(
                "SELECT status,count(*) AS n FROM outbox GROUP BY status"
            ).fetchall()
        }
    assert statuses == {"failed_permanent": 2}

    third = article("denied-3", "ACME board chair resigns")
    record(store, third, decision(third, fact="董事长辞职"))
    assert store.snapshot()["outbox"] == {"failed_permanent": 3}


def test_message_time_rendering_marks_late_future_and_dst() -> None:
    late = article(
        "late",
        "ACME factory closes",
        published=datetime(2026, 1, 15, 17, 0, tzinfo=timezone.utc),
    )
    late = late.model_copy(update={"raw_text": "ACME completed a $600 million at-the-market offering.", "fetched_at_utc": datetime(2026, 1, 15, 18, 0, tzinfo=timezone.utc)})
    message = format_alert_message(
        late,
        decision(late),
        observed_at=datetime(2026, 1, 15, 18, 0, tzinfo=timezone.utc),
    )
    assert "2026-01-15 09:00 PST" in message
    assert "延迟发现" in message
    assert "价格" not in message

    future = article(
        "future",
        "ACME factory closes",
        published=datetime(2026, 7, 15, 18, 5, tzinfo=timezone.utc),
    )
    future = future.model_copy(update={"raw_text": "ACME completed a $600 million at-the-market offering.", "fetched_at_utc": datetime(2026, 7, 15, 18, 0, tzinfo=timezone.utc)})
    message = format_alert_message(
        future,
        decision(future),
        observed_at=datetime(2026, 7, 15, 18, 0, tzinfo=timezone.utc),
    )
    assert "2026-07-15 11:05 PDT" in message
    assert "来源时间晚于系统时钟" in message
