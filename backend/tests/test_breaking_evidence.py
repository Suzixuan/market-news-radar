from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.alerts.breaking_evidence import extract_event, review_breaking, render_notice
from app.alerts.decision import AlertDecision, DecisionService, StaticDecisionAdapter
from app.alerts.policy import NotificationPolicy, PolicyOutcome
from app.alerts.rules import UrgentRuleEngine
from app.alerts.store import AlertStore
from app.alerts.telegram import DeliveryStatus, SendReceipt, SendResult
from app.alerts.worker import AlertWorker
from app.core.config import WatchlistConfig, RelationsConfig
from app.db.database import init_db, upsert_news_items
from app.models.news import NewsItem

NOW = datetime(2026, 10, 27, 10, 35, tzinfo=timezone.utc)
CONTEXT = {"ALFA": {"company": "AlphaCompute"}, "BETA": {"company": "Beacon"}}
RULES = UrgentRuleEngine(WatchlistConfig(groups={"test": ["ALFA", "BETA"]}, symbol_details=CONTEXT), RelationsConfig())
INVESTMENT = "AlphaCompute and Beacon have announced an expanded partnership to optimize AI infrastructure, alongside a $3 billion investment by AlphaCompute in Beacon's equity offering."


def article(raw=INVESTMENT, *, title="Beacon and AlphaCompute announce equity investment", key="fixture-investment"):
    return NewsItem(id=key, provider="fixture", source="Fixture Wire", title=title,
                    normalized_title=title.lower(), url="https://example.test/" + key,
                    related_symbols=["ALFA"], raw_text=raw,
                    published_at_utc=NOW, fetched_at_utc=NOW, persisted_at_utc=NOW)


def verdict(item, **changes):
    return AlertDecision(action="BREAKING", primary_symbols=["BETA"], related_symbols=["ALFA"],
                         evidence_ids=[item.id], new_fact_zh="Beacon获宣布拟投资30亿美元", **changes)


def test_unseen_companies_extract_roles_money_and_planned_stage():
    item = article()
    checked, fact = review_breaking(item, verdict(item), symbol_context=CONTEXT)
    assert checked.action == "BREAKING"
    assert fact.actors == (("investor", "AlphaCompute"), ("recipient", "Beacon"))
    assert fact.stage == "announced"
    text = render_notice(item, checked)
    assert "30亿美元" in text and "Beacon股权投资安排" in text
    assert "ai_disabled" not in text and "报道涉及" not in text
    assert fact.quote in item.raw_text


def test_explicit_future_investment_keeps_future_stage():
    fact = extract_event(article("AlphaCompute will invest $3 billion in Beacon's equity offering."))
    assert fact.stage == "announced_planned" and "拟向Beacon" in fact.headline


@pytest.mark.parametrize("prose", ["Beacon已完成30亿美元融资", "Beacon发行30亿美元债券", "Beacon向AlphaCompute投资30亿美元", "Beacon获300亿美元投资"])
def test_ai_cannot_upgrade_stage_swap_roles_or_invent_amount(prose):
    item = article()
    decision = verdict(item, analysis_mode="ai").model_copy(update={"new_fact_zh": prose})
    assert review_breaking(item, decision, symbol_context=CONTEXT)[0].action == "REVIEW_PENDING"


def test_share_quantity_par_value_and_completion_are_different_facts():
    item = article("Beacon launched concurrent underwritten public offerings of 250 million series A depositary shares and $22.5 billion of Class A common stock, par value $0.000006 per share.")
    fact = extract_event(item)
    assert fact.money == ("$22.5 billion",)
    assert fact.share_counts and fact.par_values
    assert "225亿美元" in fact.headline and "2.5亿份" in fact.headline
    completed = article('Beacon today announced that it has completed its previously disclosed $600 million "at-the-market" equity offering program.')
    fact = extract_event(completed)
    assert fact.stage == "completed" and fact.actors == (("issuer", "Beacon"),)
    assert "既有发行计划的完成进展" in fact.impact
    assert RULES.assess(item).is_critical  # plural "offerings" must retain recall


def test_investment_denial_and_non_actor_related_ticker_cannot_escape():
    item = article("AlphaCompute and Beacon denied reports of a $3 billion investment by AlphaCompute in Beacon's equity offering. No investment was announced.")
    assert review_breaking(item, verdict(item), symbol_context=CONTEXT)[0].action == "REVIEW_PENDING"
    item = article()
    decision = verdict(item, analysis_mode="ai").model_copy(update={"related_symbols": ["UNRELATED"]})
    assert review_breaking(item, decision, symbol_context=CONTEXT)[0].action == "REVIEW_PENDING"


@pytest.mark.parametrize("title,raw", [
    ("Beacon acquisition denial", "Beacon said it wouldn't acquire a start-up."),
    ("Beacon faces earnings risk", "Beacon faces earnings risk as revenue may disappoint."),
    ("Beacon outlook", "According to analysts, power constraints could delay Beacon's data center projects."),
    ("Beacon investment interest", "Beacon expressed interest in purchasing up to $5 billion of shares."),
    ("Beacon patent licence and $600 million settlement", "Beacon and PartnerCo."),
    ("Beacon reports financing", "Beacon financing offering announced."),
    ("Beacon financing completion", "Beacon has not completed its $600 million offering."),
])
def test_insufficient_or_negative_news_does_not_become_red(title, raw):
    item = article(raw, title=title)
    assert review_breaking(item, verdict(item), symbol_context=CONTEXT)[0].action == "REVIEW_PENDING"


@pytest.mark.parametrize("ai_action", ["SILENT", "REVIEW_PENDING"])
def test_concrete_fact_fast_lane_does_not_wait_for_ai(ai_action):
    item = article()
    adapter = StaticDecisionAdapter({item.id: {"action": ai_action, "evidence_ids": [item.id], "reason_if_not_pushed": "no new material fact"}})
    ai = DecisionService(adapter=adapter, enabled=True, symbol_context=CONTEXT)
    policy = NotificationPolicy(rules=RULES, ai=ai)
    result = asyncio.run(policy.evaluate(item))
    assert result.decision.action == "BREAKING" and not result.ai_evaluated
    assert adapter.calls == 0


def test_ai_context_expands_source_supported_actors_without_changing_provider_item():
    item = article()
    adapter = StaticDecisionAdapter({item.id: verdict(item).model_dump()})
    ai = DecisionService(adapter=adapter, enabled=True, symbol_context=CONTEXT)
    result = asyncio.run(NotificationPolicy(rules=RULES, ai=ai).evaluate(item))
    assert result.decision.action == "BREAKING" and result.decision.analysis_mode == "rule_fallback"
    assert item.related_symbols == ["ALFA"]


@pytest.mark.parametrize("failure", ["disabled", "http_failure"])
def test_ai_unavailable_preserves_concrete_red(failure):
    class FailedAdapter:
        async def evaluate_news(self, payload):
            raise ConnectionError("offline simulated HTTP failure")
    ai = DecisionService(adapter=FailedAdapter() if failure == "http_failure" else None,
                         enabled=failure != "disabled", symbol_context=CONTEXT)
    result = asyncio.run(NotificationPolicy(rules=RULES, ai=ai).evaluate(article()))
    assert result.decision.action == "BREAKING"
    assert "30亿美元" in result.decision.new_fact_zh


class LocalSender:
    def __init__(self, unknown=False):
        self.calls = []
        self.unknown = unknown

    async def send_text(self, text, **kwargs):
        self.calls.append(text)
        return SendResult(DeliveryStatus.DELIVERY_UNKNOWN) if self.unknown else SendResult(
            DeliveryStatus.SENT, (SendReceipt(1, NOW.isoformat()),))

    async def edit_text(self, message_id, text):
        return await self.send_text(text)


def setup_worker(tmp_path, *, unknown=False):
    market = tmp_path / "market.db"
    init_db(market)
    item = article()
    upsert_news_items(market, [item])
    store = AlertStore(tmp_path / "state.db", clock=lambda: NOW, allow_unknown_retry=False)
    store.initialize()
    ai = DecisionService(adapter=None, enabled=False, symbol_context=CONTEXT)
    sender = LocalSender(unknown)
    worker = AlertWorker(news_db_path=market, store=store, decisions=ai,
                         policy=NotificationPolicy(rules=RULES, ai=ai), alert_mode="live",
                         telegram_sender=sender, telegram_chat_id="fixture-local",
                         clock=lambda: NOW, market_daily_limit=1)
    return worker, store, sender, item


def test_real_worker_keeps_dedup_receipt_kill_switch_daily_limit(tmp_path):
    worker, store, sender, item = setup_worker(tmp_path)
    queued = asyncio.run(worker.process_item(item))
    assert queued
    assert asyncio.run(worker.process_item(item)) is None
    store.set_market_kill_switch(True)
    assert asyncio.run(worker.deliver_due_once())["reason"] == "kill_switch"
    assert not sender.calls
    store.set_market_kill_switch(False)
    assert asyncio.run(worker.deliver_due_once())["status"] == "sent"
    assert store.outbox_status(queued) == "accepted" and len(sender.calls) == 1
    newer = article('Beacon completed a $600 million at-the-market offering.', key="second-event")
    upsert_news_items(worker.news_db_path, [newer])
    checked, _ = review_breaking(newer, verdict(newer), symbol_context=CONTEXT)
    outcome = PolicyOutcome(checked, RULES.assess(newer), False)
    assert worker.persist_outcome(newer, outcome)
    assert asyncio.run(worker.deliver_due_once())["reason"] == "daily_limit_reached"
    assert len(sender.calls) == 1


@pytest.mark.parametrize("operation", ["send", "edit"])
def test_old_generic_pending_or_edit_is_blocked_before_transport(tmp_path, operation):
    worker, store, sender, item = setup_worker(tmp_path)
    queued = asyncio.run(worker.process_item(item))
    with store.connect() as conn:
        conn.execute("UPDATE outbox SET message_text=?,operation=?,target_message_id=7 WHERE id=?",
                     ("🔴 BETA｜重大突发\nBETA 报道涉及新增股权或债务融资", operation, queued))
    result = asyncio.run(worker.deliver_due_once())
    assert result["status"] == "blocked" and "generic" in result["reason"]
    assert not sender.calls
    assert store.outbox_status(queued) == "expired_or_suppressed"


def test_changed_source_version_and_unknown_never_blind_retry(tmp_path):
    worker, store, sender, item = setup_worker(tmp_path, unknown=True)
    queued = asyncio.run(worker.process_item(item))
    assert asyncio.run(worker.deliver_due_once())["status"] == "delivery_unknown"
    worker.clock = lambda: NOW + timedelta(minutes=10)
    assert asyncio.run(worker.deliver_due_once())["status"] == "empty"
    assert len(sender.calls) == 1 and store.outbox_status(queued) == "delivery_unknown"


def test_changed_source_blocks_previously_queued_version(tmp_path):
    worker, store, sender, item = setup_worker(tmp_path)
    asyncio.run(worker.process_item(item))
    upsert_news_items(worker.news_db_path, [item.model_copy(update={"raw_text": "Beacon corrected the earlier report."})])
    result = asyncio.run(worker.deliver_due_once())
    assert result["status"] == "blocked" and "source_version" in result["reason"]
    assert not sender.calls


def test_direct_candidate_cannot_bypass_policy_before_outbox(tmp_path):
    worker, store, sender, item = setup_worker(tmp_path)
    bad = verdict(item, analysis_mode="ai").model_copy(update={"new_fact_zh": "Beacon已完成300亿美元债务融资"})
    assert worker.persist_outcome(item, PolicyOutcome(bad, RULES.assess(item), True)) is None
    with store.connect() as conn:
        row = conn.execute("SELECT decision_action FROM article_state WHERE article_id=?", (item.id,)).fetchone()
        assert row["decision_action"] == "REVIEW_PENDING"
        assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
    assert not sender.calls


@pytest.mark.parametrize("raw,kind,stage", [
    ("Beacon has announced an expansion of its preferred stock buyback program, increasing the total authorization to $3 billion.", "buyback_authorization", "authorized"),
    ("Beacon experienced a service outage in the London region, causing disruptions for major UK banks and public institutions.", "service_outage", "reported_outage"),
    ("Beacon reported a major cybersecurity breach in its healthcare unit affecting nearly 20 million people across the United States.", "cybersecurity_breach", "reported_breach"),
    ("Beacon announced strong financial results for the third quarter, featuring an upward revision of its full-year outlook.", "guidance_revision", "company_guidance"),
])
def test_other_concrete_major_events_survive(raw, kind, stage):
    item = article(raw)
    checked, fact = review_breaking(item, verdict(item), symbol_context=CONTEXT)
    assert checked.action == "BREAKING" and fact.kind == kind and fact.stage == stage
    assert fact.quote in item.raw_text


def test_completion_advances_existing_story_once_in_real_worker(tmp_path):
    worker, store, sender, _ = setup_worker(tmp_path)
    plan = article('Beacon launched a $600 million at-the-market offering.', key="plan")
    complete = article('Beacon today announced that it has completed its previously disclosed $600 million "at-the-market" equity offering program.', key="completion")
    upsert_news_items(worker.news_db_path, [plan])
    assert asyncio.run(worker.process_item(plan))
    upsert_news_items(worker.news_db_path, [complete])
    outcome = asyncio.run(worker.evaluate_item(complete))
    assert outcome.decision.action == "MATERIAL_UPDATE"
    assert outcome.novelty.reason == "source_bound_completion_is_new_stage"
    assert worker.persist_outcome(complete, outcome)
    reprint = complete.model_copy(update={"id": "completion-reprint", "url": "https://example.test/reprint"})
    upsert_news_items(worker.news_db_path, [reprint])
    outcome = asyncio.run(worker.evaluate_item(reprint))
    assert outcome.decision.action == "SILENT"
    assert worker.persist_outcome(reprint, outcome) is None
    assert not sender.calls


def test_advanced_media_talks_bypass_unavailable_ai_and_bind_both_actors():
    item = article("AlphaCompute is reportedly in advanced negotiations to acquire Beacon.", title="Acquisition talks")
    item = item.model_copy(update={"source": "Reuters", "url": "https://www.reuters.com/business/test"})
    class NeverCall:
        async def evaluate_with_status(self, *args, **kwargs):
            raise AssertionError("media fast lane waited for AI")
    policy = NotificationPolicy(rules=RULES, ai=NeverCall())
    outcome = asyncio.run(policy.evaluate(item))
    assert outcome.rule.is_critical and not outcome.ai_evaluated
    assert outcome.decision.action == "BREAKING"
    text = render_notice(item, outcome.decision)
    assert text.startswith("🟠") and "报道阶段为谈判" in text and "Reuters" in text
    assert "AlphaCompute" in text and "Beacon" in text and "PDT" in text
    from app.alerts.breaking_evidence import fact_identity
    other = item.model_copy(update={"raw_text": "AlphaCompute is in late-stage talks to buy Beacon."})
    assert fact_identity(extract_event(item)) == fact_identity(extract_event(other))
    unknown = item.model_copy(update={"source": "Unverified Blog", "url": "https://example.test/a"})
    assert extract_event(unknown) is None
    denied = item.model_copy(update={"raw_text": "AlphaCompute denied reports that it would acquire Beacon."})
    assert not extract_event(denied).eligible


@pytest.mark.parametrize("action,stage", [("denied plans to acquire", "denied"), ("terminated talks to acquire", "terminated"), ("announced a definitive agreement to acquire", "definitive_agreement")])
def test_company_acquisition_stages_do_not_become_completed(action, stage):
    item = article(f"AlphaCompute {action} Beacon.").model_copy(update={"source": "Reuters"})
    fact = extract_event(item)
    assert fact.stage == stage
    assert fact.actors == (("buyer", "AlphaCompute"), ("target", "Beacon"))
    assert RULES.assess(item).is_critical


def test_untrusted_transaction_claim_cannot_enter_confirmed_fast_lane():
    item = article("AlphaCompute announced a definitive agreement to acquire Beacon.")
    assert extract_event(item) is None


def test_media_pronoun_binds_target_from_same_sentence_and_requires_takeover_headline():
    item = article("Beacon shares surged on reports AlphaCompute may acquire the equipment maker, boosting its capabilities.", title="Beacon jumps on AlphaCompute takeover talk").model_copy(update={"source": "Reuters"})
    fact = extract_event(item)
    assert fact.actors == (("buyer", "AlphaCompute"), ("target", "Beacon"))
    assert fact.stage == "reported_talks"
    assert render_notice(item, verdict(item)).startswith("🟠")
    assert extract_event(item.model_copy(update={"title": "Market commentary"})) is None
    assert extract_event(item.model_copy(update={"title": "Beacon jumps on OtherBuyer takeover talk"})) is None
    assert extract_event(item.model_copy(update={"source": "Unknown blog"})) is None


def test_asset_agreement_preserves_currency_and_does_not_buy_seller_company():
    item = article("AlphaCompute has announced an agreement to purchase property from Beacon for a total value of NT$38.8 billion.").model_copy(update={"source": "Reuters"})
    fact = extract_event(item)
    assert fact.kind == "asset_purchase" and fact.stage == "asset_agreement"
    assert "388亿新台币" in fact.headline and "亿美元" not in fact.headline
    assert "收购卖方公司" in fact.impact
    outcome = asyncio.run(NotificationPolicy(rules=RULES, ai=DecisionService(adapter=None, enabled=False)).evaluate(item))
    assert outcome.decision.action == "BREAKING" and not outcome.ai_evaluated
    unknown = item.model_copy(update={"source": "Unknown blog"})
    assert extract_event(unknown) is None


def test_media_denial_keeps_both_parties_and_is_not_red_confirmation():
    item = article("AlphaCompute denied acquisition talks with Beacon as investors weighed its recent deals.").model_copy(update={"source": "Yahoo"})
    fact = extract_event(item)
    assert fact.stage == "denied" and fact.actors == (("buyer", "AlphaCompute"), ("target", "Beacon"))
    assert render_notice(item, verdict(item)).startswith("🟠")
    assert "否认" in fact.headline and "已完成" not in fact.headline


def test_financing_support_is_not_full_amount_guarantee_or_new_cash_investment():
    item = article("AlphaCompute has provided further clarity on its $63 billion financing arrangement with Beacon, detailing its role in providing residual-value support for the equipment-leasing structure.").model_copy(update={"source": "Reuters"})
    fact = extract_event(item)
    assert fact.kind == "financing_support" and fact.money == ("$63 billion",)
    assert fact.actors == (("support_provider", "AlphaCompute"), ("counterparty", "Beacon"))
    assert "融资总规模不等于" in fact.impact
    assert render_notice(item, verdict(item)).startswith("🟠")
    assert extract_event(item.model_copy(update={"raw_text": item.raw_text.replace("has provided", "may provide")})) is None
    assert extract_event(item.model_copy(update={"source": "Anonymous"})) is None


def test_shipments_and_supply_agreements_preserve_completed_action_not_revenue():
    item = article("Beacon has begun shipping its new Photon platform for data centers and finalized long-term supply agreements with eight enterprise customers.").model_copy(update={"source": "Reuters"})
    fact = extract_event(item)
    assert fact.kind == "commercial_supply" and "8家客户" in fact.headline
    assert "Photon platform" in fact.headline and "收入已确认" in fact.impact
    assert render_notice(item, verdict(item)).startswith("🟠")
    assert extract_event(item.model_copy(update={"raw_text": item.raw_text.replace("has begun shipping", "plans to ship")})) is None
    assert extract_event(item.model_copy(update={"raw_text": item.raw_text.replace("finalized", "hopes to finalize")})) is None


def test_syndication_requires_named_publisher_not_just_aggregator_host():
    item = article("Beacon has begun shipping its new Photon platform for data centers and finalized long-term supply agreements with eight enterprise customers.")
    assert extract_event(item.model_copy(update={"url": "https://www.tradingview.com/news/zacks:sample/"}))
    assert extract_event(item.model_copy(update={"url": "https://www.tradingview.com/news/anonymous:sample/"})) is None
