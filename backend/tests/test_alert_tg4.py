from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

import pytest
from pydantic import SecretStr

from app.alerts.adapters import resolve_ai_adapter
from app.alerts.cli import dry_run_recent
from app.alerts.decision import (
    AIRateLimitError,
    AIServerError,
    AlertDecision,
    DecisionService,
    StaticDecisionAdapter,
)
from app.alerts.policy import NotificationPolicy
from app.alerts.novelty import EventNoveltyGate
from app.alerts.rules import UrgentRuleEngine
from app.alerts.store import AlertStore, destination_key
from app.alerts.telegram import DeliveryStatus, SendReceipt, SendResult
from app.alerts.worker import AlertWorker, build_event_id, format_alert_message
from app.core.config import Settings, load_relations, load_watchlist
from app.db.database import init_db, upsert_news_items
from app.models.news import NewsItem, normalized_title


NOW = datetime(2026, 9, 25, 6, 30, tzinfo=timezone.utc)
CONFIG = Path(__file__).parents[2] / "config"
NOVELTY_FIXTURE = Path(__file__).parent / "fixtures" / "telegram_novelty_cases.json"


def news(
    article_id: str,
    title: str,
    summary: str,
    *,
    symbol: str = "ORCL",
    provider_received: datetime | None = None,
) -> NewsItem:
    return NewsItem(
        id=article_id,
        provider="finnhub",
        provider_id=article_id,
        source="Yahoo",
        title=title,
        normalized_title=normalized_title(title),
        url=f"https://example.test/{article_id}",
        published_at_utc=NOW - timedelta(minutes=4),
        provider_received_at_utc=provider_received,
        related_symbols=[symbol],
        raw_text=summary,
        fetched_at_utc=NOW - timedelta(minutes=2),
        persisted_at_utc=NOW - timedelta(minutes=1),
    )


def engine() -> UrgentRuleEngine:
    return UrgentRuleEngine(load_watchlist(CONFIG), load_relations(CONFIG))


@pytest.mark.parametrize(
    ("rule_id", "title", "summary", "symbol"),
    [
        ("guidance_change", "Oracle cuts full-year guidance", "Oracle lowered its revenue outlook.", "ORCL"),
        ("financing", "Oracle announces convertible notes offering", "Oracle plans to raise $2 billion.", "ORCL"),
        ("bankruptcy_restructuring", "Oracle unit files Chapter 11 bankruptcy", "Oracle announced the filing.", "ORCL"),
        ("merger_acquisition", "Oracle agrees to acquire TargetCo", "Oracle announced an acquisition.", "ORCL"),
        ("major_contract", "Oracle wins major multi-year contract", "Oracle secured the largest customer agreement.", "ORCL"),
        ("customer_loss", "Oracle loses major customer", "Oracle said a key client terminated its contract.", "ORCL"),
        ("executive_departure", "Oracle CFO resigns", "Oracle confirmed the CFO resignation.", "ORCL"),
        ("regulatory_investigation", "DOJ opens investigation into Oracle", "Oracle received a DOJ subpoena.", "ORCL"),
        ("material_lawsuit", "Oracle sued in billion-dollar lawsuit", "Oracle faces material antitrust damages.", "ORCL"),
        ("export_sanction", "US imposes export restrictions on Nvidia", "Nvidia is subject to new export controls.", "NVDA"),
        ("product_ban_recall", "Apple recalls device model", "Apple announced a product recall.", "AAPL"),
        ("data_center_delay_cancel", "Oracle data center project delayed", "Oracle said Project Jupiter permitting is delayed.", "ORCL"),
        ("force_majeure", "Oracle issues force majeure notice", "Oracle sent the notice for Project Jupiter.", "ORCL"),
        ("outage_cyber", "Microsoft confirms cybersecurity breach", "Microsoft disclosed a data breach.", "MSFT"),
        ("fda_regulatory_decision", "FDA approves Apple health feature", "Apple received the FDA decision.", "AAPL"),
        ("dividend_suspension", "Oracle suspends dividend", "Oracle announced the dividend suspension.", "ORCL"),
        ("material_buyback", "Oracle announces $10 billion buyback", "Oracle authorized a share repurchase.", "ORCL"),
    ],
)
def test_minimum_urgent_rule_coverage(rule_id, title, summary, symbol) -> None:
    assessment = engine().assess(news(f"case:{rule_id}", title, summary, symbol=symbol))
    assert assessment.is_critical
    assert assessment.matched_rule is not None
    assert assessment.matched_rule.rule_id == rule_id
    assert assessment.primary_symbol == symbol


def test_keyword_or_provider_relation_without_subject_context_does_not_trigger() -> None:
    unrelated = news(
        "no-subject",
        "Developer issues force majeure notice",
        "A New Mexico developer sent a notice; the company is not named.",
    )
    assert engine().assess(unrelated).is_critical is False

    keyword_only = news(
        "keyword-only",
        "Oracle force majeure explainer",
        "A glossary explains the phrase but reports no notice or company action.",
    )
    assert engine().assess(keyword_only).is_critical is False


@pytest.mark.parametrize(
    ("article_id", "title", "summary", "symbol"),
    [
        (
            "credit-outlook",
            "S&P Global raises Western Digital outlook to positive",
            "S&P Global Ratings revised its credit outlook on Western Digital.",
            "WDC",
        ),
        (
            "analyst-outlook",
            "Taiwan Semiconductor: AI Hiccups, But Growth Persists",
            "Taiwan Semiconductor remains a buy as growth lifts results and outlook.",
            "TSM",
        ),
        (
            "ray-ban",
            "Meta expands Ray-Ban AI glasses",
            "Meta unveiled a new Ray-Ban device and expanded it to more styles.",
            "META",
        ),
        (
            "negated-guidance",
            "Alphabet drops below $350",
            "Alphabet fell with no earnings warning and no guidance cut.",
            "GOOG",
        ),
        (
            "platform-mention",
            "F2 Strategy acquires Callaway Cloud Consulting",
            "F2 acquired a consultancy specializing in Salesforce engineering.",
            "CRM",
        ),
    ],
)
def test_rating_outlook_analyst_prose_and_ray_ban_are_not_urgent_events(
    article_id, title, summary, symbol
) -> None:
    assert engine().assess(news(article_id, title, summary, symbol=symbol)).is_critical is False


def test_project_delay_and_force_majeure_reprints_share_one_rule_event() -> None:
    force = news(
        "force",
        "Oracle issues force majeure notice on Project Jupiter",
        "Oracle sent a force majeure notice for the data center.",
    )
    delay = news(
        "delay",
        "Oracle data center delay warning rattles partners",
        "Oracle said Project Jupiter permitting is delayed.",
    )
    force_decision = fallback_decision(force)
    delay_decision = fallback_decision(delay)
    assert force_decision.rule_id == "force_majeure"
    assert delay_decision.rule_id == "data_center_delay_cancel"
    assert build_event_id(force, force_decision) == build_event_id(delay, delay_decision)

    next_day = delay.model_copy(
        update={"published_at_utc": delay.published_at_utc + timedelta(days=1)}
    )
    assert build_event_id(next_day, delay_decision) != build_event_id(delay, delay_decision)


def test_affected_peer_price_reaction_is_not_mislabelled_as_its_company_event() -> None:
    dell = news(
        "dell-reaction",
        "Dell Stock Edges Lower Thursday",
        "Dell Technologies is trading lower as reports of delays at Oracle's Project Jupiter data center pressured AI infrastructure stocks.",
        symbol="DELL",
    ).model_copy(update={"related_symbols": ["DELL", "ORCL"]})
    assert engine().assess(dell).is_critical is False

    bloom = news(
        "bloom-reaction",
        "Oracle's Data Center Delay Warning Rattles Bloom Energy",
        "Oracle stock and Bloom Energy were falling on a report of delays to a data-center campus.",
        symbol="BE",
    ).model_copy(update={"related_symbols": ["BE", "ORCL"]})
    assessment = engine().assess(bloom)
    assert assessment.is_critical
    assert assessment.primary_symbol == "ORCL"


def test_buyback_without_amount_or_percentage_is_not_assumed_material() -> None:
    item = news(
        "small-buyback",
        "Oracle announces share repurchase program",
        "Oracle approved a buyback without disclosing its size.",
    )
    assert engine().assess(item).is_critical is False


class RaisingAdapter:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def evaluate_news(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        raise self.error


class SlowAdapter:
    async def evaluate_news(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        await asyncio.sleep(0.05)
        return {}


@pytest.mark.parametrize(
    ("adapter", "expected_reason"),
    [
        (SlowAdapter(), "ai_timeout"),
        (RaisingAdapter(AIRateLimitError()), "ai_rate_limited"),
        (RaisingAdapter(AIServerError()), "ai_server_error"),
        (StaticDecisionAdapter({"orcl": {"importance": "critical"}}), "ai_invalid_output"),
    ],
)
def test_ai_failure_never_blocks_high_confidence_rule_fallback(adapter, expected_reason) -> None:
    item = news(
        "orcl",
        "Oracle issues force majeure notice on Project Jupiter",
        "Oracle sent a force majeure notice as the data center faces permitting delays.",
    )
    ai = DecisionService(
        adapter=adapter,
        enabled=True,
        timeout_seconds=0.001 if isinstance(adapter, SlowAdapter) else 1,
        symbol_context=load_watchlist(CONFIG).symbol_details,
    )
    outcome = asyncio.run(NotificationPolicy(rules=engine(), ai=ai).evaluate(item))
    assert outcome.decision.action == "BREAKING"
    assert outcome.decision.analysis_mode == "rule_fallback"
    assert outcome.ai_evaluated is True
    assert expected_reason in outcome.decision.uncertainty_zh


def test_ai_disabled_noncritical_news_is_not_promoted_to_notification() -> None:
    item = news("ordinary", "Oracle holds annual user conference", "Oracle discussed products.")
    ai = DecisionService(adapter=None, enabled=False)
    outcome = asyncio.run(NotificationPolicy(rules=engine(), ai=ai).evaluate(item))
    assert outcome.decision.action == "REVIEW_PENDING"
    assert outcome.rule.is_critical is False


def test_budget_rejection_is_not_counted_as_ai_evaluation() -> None:
    item = news(
        "budget",
        "Oracle issues force majeure notice",
        "Oracle sent a force majeure notice.",
    )
    ai = DecisionService(
        adapter=StaticDecisionAdapter({}),
        enabled=True,
        budget_authorizer=lambda _: False,
    )
    outcome = asyncio.run(NotificationPolicy(rules=engine(), ai=ai).evaluate(item))
    assert outcome.ai_evaluated is False
    assert "ai_budget_exhausted" in outcome.decision.uncertainty_zh


def test_ai_adapter_resolution_is_explicit_and_secret_safe() -> None:
    disabled = resolve_ai_adapter(Settings(ai_evaluation_enabled=False))
    assert disabled.status == "ai_disabled"
    assert disabled.adapter is None

    missing = resolve_ai_adapter(Settings(ai_evaluation_enabled=True))
    assert missing.status == "ai_provider_not_configured"

    settings = Settings(
        ai_evaluation_enabled=True,
        ai_provider="approved-test",
        ai_model="test-model",
        ai_api_key=SecretStr("never-print-this"),
    )
    unresolved = resolve_ai_adapter(settings)
    assert unresolved.status == "ai_provider_adapter_not_installed"
    assert "never-print-this" not in repr(unresolved)

    ready = resolve_ai_adapter(
        settings,
        factories={
            "approved-test": lambda **_: StaticDecisionAdapter({})
        },
    )
    assert ready.status == "ready"
    assert ready.adapter is not None


def fallback_decision(item: NewsItem) -> AlertDecision:
    assessment = engine().assess(item)
    return engine().fallback_decision(item, assessment, ai_reason="ai_disabled")


class EditingSender:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.edited: list[tuple[int, str]] = []

    async def send_text(self, text: str, **kwargs) -> SendResult:
        self.sent.append(text)
        return SendResult(
            DeliveryStatus.SENT,
            (SendReceipt(message_id=77, accepted_at="2026-09-25T06:31:00Z"),),
        )

    async def edit_text(self, message_id: int, text: str) -> SendResult:
        self.edited.append((message_id, text))
        return SendResult(
            DeliveryStatus.SENT,
            (SendReceipt(message_id=message_id, accepted_at="2026-09-25T06:32:00Z"),),
        )


def test_ai_recovery_edits_original_message_only_for_material_increment(tmp_path) -> None:
    market = tmp_path / "market.db"
    init_db(market)
    item = news(
        "orcl-edit",
        "Oracle issues force majeure notice on Project Jupiter",
        "Oracle sent a force majeure notice as the data center faces permitting delays.",
    )
    upsert_news_items(market, [item])
    stored = item.model_copy(update={"persisted_at_utc": NOW - timedelta(minutes=1)})
    store = AlertStore(tmp_path / "state.db", clock=lambda: NOW)
    store.initialize()
    rule = fallback_decision(stored)
    event_id = build_event_id(stored, rule)
    store.record_decision(
        item=stored,
        decision=rule,
        event_id=event_id,
        message_text=format_alert_message(stored, rule, observed_at=NOW),
        destination=destination_key("123"),
        enqueue=True,
        ai_started_at=NOW,
        ai_finished_at=NOW,
    )
    first = store.claim_due()
    assert first is not None
    store.complete_delivery(
        first,
        SendResult(
            DeliveryStatus.SENT,
            (SendReceipt(message_id=77, accepted_at="2026-09-25T06:31:00Z"),),
        ),
    )

    ai_decision = {
        "action": "MATERIAL_UPDATE",
        "primary_symbols": ["ORCL"],
        "event_type": "项目执行",
        "new_fact_zh": "ORCL 确认通知仅用于成本与付款保护，项目尚未取消",
        "fact_detail_zh": "公司确认项目仍在推进，通知用于在延期时保护合同权利。",
        "why_it_matters_zh": "这缩小了事件边界，但延期与成本风险仍需跟踪。",
        "uncertainty_zh": "尚无最终许可时间表。",
        "status_label": "已确认",
        "evidence_ids": [stored.id],
        "material_change_from_previous": "新增公司确认项目未取消",
    }
    service = DecisionService(
        adapter=StaticDecisionAdapter({stored.id: ai_decision}),
        enabled=True,
        symbol_context=load_watchlist(CONFIG).symbol_details,
        model_name="test-model",
    )
    sender = EditingSender()
    worker = AlertWorker(
        news_db_path=market,
        store=store,
        decisions=service,
        alert_mode="live",
        telegram_sender=sender,
        telegram_chat_id="123",
    )
    enriched = asyncio.run(worker.enrich_rule_fallbacks_once())
    assert enriched == {"status": "ok", "checked": 1, "queued_edits": 1}
    result = asyncio.run(worker.deliver_due_once())
    assert result["operation"] == "edit"
    assert sender.sent == []
    assert sender.edited and sender.edited[0][0] == 77
    with store.connect() as conn:
        event = conn.execute(
            "SELECT analysis_mode,ai_update_status,first_message_id FROM event_state WHERE event_id=?",
            (event_id,),
        ).fetchone()
    assert dict(event) == {
        "analysis_mode": "ai",
        "ai_update_status": "complete",
        "first_message_id": 77,
    }


def test_latency_audit_keeps_missing_provider_time_null(tmp_path) -> None:
    store = AlertStore(tmp_path / "state.db", clock=lambda: NOW)
    store.initialize()
    item = news(
        "latency",
        "Oracle issues force majeure notice",
        "Oracle sent a force majeure notice.",
        provider_received=None,
    )
    decision = fallback_decision(item)
    store.record_decision(
        item=item,
        decision=decision,
        event_id=build_event_id(item, decision),
        message_text="message",
        destination=destination_key("123"),
        enqueue=False,
        ai_started_at=NOW - timedelta(milliseconds=25),
        ai_finished_at=NOW,
    )
    row = store.latency_audit(limit=1)[0]
    assert row["provider_received_at"] is None
    assert row["provider_latency"] is None
    assert row["ingestion_latency"] is None
    assert row["ai_latency"] == 0.025
    assert row["telegram_sent_at"] is None


def test_realistic_dry_run_reports_would_send_without_network(tmp_path, capsys) -> None:
    market = tmp_path / "market.db"
    init_db(market)
    now = datetime.now(timezone.utc)
    urgent = news(
        "dry-orcl",
        "Oracle issues force majeure notice on Project Jupiter",
        "Oracle sent a force majeure notice as the data center faces permitting delays.",
    ).model_copy(
        update={
            "published_at_utc": now - timedelta(minutes=5),
            "fetched_at_utc": now - timedelta(minutes=3),
            "persisted_at_utc": now - timedelta(minutes=2),
        }
    )
    ordinary = news(
        "dry-ordinary",
        "Oracle holds annual user conference",
        "Oracle discussed product updates.",
    ).model_copy(
        update={
            "published_at_utc": now - timedelta(minutes=4),
            "fetched_at_utc": now - timedelta(minutes=2),
            "persisted_at_utc": now - timedelta(minutes=1),
        }
    )
    upsert_news_items(market, [urgent, ordinary])
    assert asyncio.run(dry_run_recent(market, tmp_path / "state.db")) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["candidate_count"] == 2
    assert payload["rule_critical_count"] == 1
    assert payload["ai_evaluated_count"] == 0
    assert payload["telegram_would_send_count"] == 1
    assert payload["telegram_network_calls"] == 0
    assert payload["examples"][0]["rule_id"] == "force_majeure"
    assert "⚙️ 自动规则识别" in payload["examples"][0]["message"]
    assert payload["latency_audit"][0]["evaluation_started_at"] is not None
    assert payload["latency_audit"][0]["ai_latency"] is None
    assert payload["latency_audit"][0]["telegram_queued_at"] is None


def shadow_worker(market: Path, state: Path, *, clock=lambda: NOW) -> AlertWorker:
    store = AlertStore(state, clock=clock)
    store.initialize()
    ai = DecisionService(adapter=None, enabled=False)
    return AlertWorker(
        news_db_path=market,
        store=store,
        decisions=ai,
        policy=NotificationPolicy(rules=engine(), ai=ai),
        alert_mode="shadow",
        telegram_sender=None,
        telegram_chat_id=None,
        clock=clock,
    )


def test_novelty_fixture_filters_be_lrcx_but_keeps_orcl_and_new_analysis_fact(tmp_path) -> None:
    raw = json.loads(NOVELTY_FIXTURE.read_text(encoding="utf-8"))
    market = tmp_path / "market.db"
    init_db(market)
    worker = shadow_worker(market, tmp_path / "state.db")
    worker.store.establish_baseline([])

    outcomes = {}
    for case in raw["cases"]:
        item = news(
            case["id"],
            case["title"],
            case["summary"],
            symbol=case["symbol"],
        )
        upsert_news_items(market, [item])
        outcome = asyncio.run(worker.evaluate_item(item))
        outcomes[case["id"]] = outcome
        assert outcome.novelty is not None
        assert outcome.novelty.status == case["expected"]

    assert outcomes["be-commentary"].decision.action == "SILENT"
    assert outcomes["lrcx-retrospective"].decision.action == "SILENT"
    assert outcomes["orcl-stock-reaction"].decision.action == "SILENT"
    assert outcomes["orcl-sensational-commentary"].decision.action == "SILENT"
    assert outcomes["vst-monthly-recap"].decision.action == "SILENT"
    assert outcomes["orcl-force-majeure"].decision.action == "BREAKING"
    assert outcomes["orcl-force-majeure"].decision.analysis_mode == "rule_fallback"
    assert outcomes["analysis-new-filing"].decision.action == "BREAKING"


def test_incremental_shadow_cursor_restart_dedupe_metadata_and_material_update(tmp_path) -> None:
    market = tmp_path / "market.db"
    state = tmp_path / "state.db"
    init_db(market)
    baseline = news(
        "baseline",
        "Oracle holds annual user conference",
        "Oracle discussed products.",
    )
    upsert_news_items(market, [baseline])
    worker = shadow_worker(market, state)
    first = asyncio.run(worker.scan_once())
    assert first["baseline"] == 1
    assert first["news_received"] == 0

    urgent = news(
        "incremental-force",
        "Oracle issues force majeure notice on Project Jupiter",
        "Oracle sent a force majeure notice for Project Jupiter.",
    )
    upsert_news_items(market, [urgent])
    incremental = asyncio.run(worker.scan_once())
    assert incremental["news_received"] == 1
    assert incremental["rule_critical"] == 1
    assert incremental["would_send"] == 1
    assert incremental["queued"] == 0

    assert asyncio.run(worker.scan_once())["news_received"] == 0
    restarted = shadow_worker(market, state)
    assert asyncio.run(restarted.scan_once())["news_received"] == 0

    reprint = news(
        "incremental-reprint",
        "Oracle force majeure notice raises Project Jupiter questions",
        "Oracle has sent a force majeure notice for Project Jupiter.",
    ).model_copy(update={"published_at_utc": urgent.published_at_utc + timedelta(minutes=1)})
    upsert_news_items(market, [reprint])
    duplicate = asyncio.run(restarted.scan_once())
    assert duplicate["news_received"] == 1
    assert duplicate["would_send"] == 0
    assert duplicate["deduped"] == 1

    metadata_only = urgent.model_copy(
        update={"source_updated_at_utc": NOW + timedelta(minutes=10)}
    )
    upsert_news_items(market, [metadata_only])
    assert asyncio.run(restarted.scan_once())["news_received"] == 0

    material = urgent.model_copy(
        update={
            "raw_text": (
                "Oracle sent a force majeure notice and now confirmed today that "
                "Project Jupiter was cancelled rather than delayed."
            ),
            "source_updated_at_utc": NOW + timedelta(minutes=11),
        }
    )
    upsert_news_items(market, [material])
    update = asyncio.run(restarted.scan_once())
    assert update["news_received"] == 1
    assert update["would_send"] == 1
    with restarted.store.connect() as conn:
        row = conn.execute(
            "SELECT material_revision FROM event_state ORDER BY updated_at_utc DESC LIMIT 1"
        ).fetchone()
    assert row["material_revision"] == 2


def test_stale_first_seen_article_is_suppressed_even_if_inside_query_batch(tmp_path) -> None:
    market = tmp_path / "market.db"
    init_db(market)
    stale = news(
        "stale-force",
        "Oracle issues force majeure notice",
        "Oracle sent a force majeure notice.",
    ).model_copy(
        update={
            "published_at_utc": NOW - timedelta(days=3),
            "fetched_at_utc": NOW,
            "persisted_at_utc": NOW,
        }
    )
    upsert_news_items(market, [stale])
    worker = shadow_worker(market, tmp_path / "state.db")
    worker.store.establish_baseline([])
    outcome = asyncio.run(worker.evaluate_item(stale))
    assert outcome.novelty is not None
    assert outcome.novelty.status == "stale"
    assert outcome.decision.action == "SILENT"
