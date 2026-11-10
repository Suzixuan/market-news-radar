"""TG4 closeout counterexamples and their independent positive boundaries."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.alerts.novelty import EventNoveltyGate, PriorStoryEvidence, material_fact_keys
from app.alerts.rules import UrgentRuleEngine
from app.core.config import load_relations, load_watchlist
from app.models.news import NewsItem, normalized_title

NOW = datetime(2026, 9, 25, 22, tzinfo=timezone.utc)
CONFIG = Path(__file__).parents[2] / "config"


def item(title, summary, symbol="ORCL", article_id="test"):
    return NewsItem(id=article_id, provider="finnhub", source="Yahoo", title=title,
                    normalized_title=normalized_title(title), raw_text=summary,
                    related_symbols=[symbol], published_at_utc=NOW-timedelta(minutes=10),
                    fetched_at_utc=NOW-timedelta(minutes=2))


def assess(article, prior=()):
    rules = UrgentRuleEngine(load_watchlist(CONFIG), load_relations(CONFIG))
    rule = rules.assess(article)
    novelty = EventNoveltyGate().assess(article, is_rule_critical=rule.is_critical,
                                      prior_story=prior, observed_at=NOW)
    return rules, rule, novelty


def test_borrowed_palantir_name_is_not_the_contract_owner():
    article = item("Why Is a Stock Down 97% This Year Paying to Appear Next to Palantir?",
                   "A stock that has lost nearly everything this year just announced a $20 million defense order alongside Palantir's name, and the fine print tells a very different story than the headline.", "PLTR")
    _, rule, novelty = assess(article)
    assert "PLTR" in rule.candidate_symbols
    assert not rule.is_critical
    assert not novelty.allows_notification


@pytest.mark.parametrize("title", [
    "Palantir wins major $20 million defense contract",
    "A major $20 million contract awarded to Palantir",
    "Palantir cancels major multi-year contract",
    "Palantir has been awarded a major multi-year contract",
    "Palantir announced that it secured a major multi-year contract",
])
def test_actual_contract_owner_remains_eligible(title):
    _, rule, novelty = assess(item(title, "", "PLTR"))
    assert rule.is_critical
    assert rule.primary_symbol == "PLTR"
    assert novelty.allows_notification


@pytest.mark.parametrize("summary,expected", [
    ("Eaton agreed to acquire COL Group for an enterprise value of 810 million euros ($", "duplicate"),
    ("Eaton agreed to acquire COL Group for an enterprise value of 810 million euros ($923 million).", "duplicate"),
    ("Eaton agreed to acquire COL Group for an enterprise value of 820 million euros ($934 million).", "material_update"),
    ("Eaton agreed to acquire COL Group for an enterprise value of 810 million euros ($923 million). The company also announced a $50 million additional payment.", "material_update"),
])
def test_fx_equivalent_is_not_new_consideration_but_actual_amount_change_is(summary, expected):
    first = item("Eaton Adds European Power Capacity as Data Center Demand Keeps Rising",
                 "Eaton agreed to acquire COL Group for an enterprise value of 810 million euros (~$921.32 million).", "ETN")
    # Include old format keys to prove persisted pre-repair state remains usable.
    prior = [PriorStoryEvidence("original", ("amount:810 million", "amount:$921.32 million"), "媒体报道")]
    next_article = item("Eaton to Buy COL Group in $923 Million Deal to Expand European Footprint", summary, "ETN")
    _, _, novelty = assess(next_article, prior)
    assert novelty.status == expected
    assert "amount:$921.32 million" not in material_fact_keys(first)


def test_equivalent_units_do_not_create_update():
    article = item("Oracle announces acquisition", "Oracle agreed to acquire a company for $0.81 billion.")
    _, _, novelty = assess(article, [PriorStoryEvidence("old", ("amount:$810 million",), "媒体报道")])
    assert novelty.status == "duplicate"


@pytest.mark.parametrize("prefix,expected", [("", "new_fact"), ("Last week, ", "commentary")])
def test_cfo_disclosure_survives_stock_reaction_but_not_old_recap(prefix, expected):
    article = item("Circle stock dips as CFO Fox-Geen steps down and co-founder leaves board",
                   prefix + "Circle Internet Group Inc (NYSE:CRCL) stock fell 2.6% in Friday's extended session after the company announced Chief Financial Officer Jeremy Fox-Geen is stepping down after more than five years. The executive transition was detailed in regulatory filings.", "CRCL")
    _, rule, novelty = assess(article)
    assert rule.is_critical
    assert novelty.status == expected
    assert "status:executive_departure" in novelty.material_fact_keys


def test_closed_investigation_preserves_outcome_in_notification():
    article = item("CRWD Stock Slips: US Department Of Justice Reportedly Closes Investigation Of CrowdStrike Deals",
                   "Federal authorities have ended a criminal and civil probe into cybersecurity provider CrowdStrike regarding distributor transactions without pursuing legal action.", "CRWD")
    rules, rule, novelty = assess(article)
    assert novelty.allows_notification
    assert "status:investigation_closed" in novelty.material_fact_keys
    decision = rules.fallback_decision(article, rule, ai_reason="ai_disabled")
    assert "调查已结束" in decision.new_fact_zh
    assert "未采取法律行动" in decision.fact_detail_zh


def test_reaffirmation_is_material_once_and_does_not_claim_official_source():
    article = item("Bloom Energy Jumps 8% as Oracle Reaffirms 2.4 GW Fuel Cell Contract After Force Majeure Notice",
                   "Oracle just told investors that its massive fuel cell contract is safe, yet it quietly filed legal protection against the very project that contract depends on.", "BE")
    prior = [PriorStoryEvidence("original", ("status:force_majeure_notice",), "媒体报道")]
    rules, rule, novelty = assess(article, prior)
    assert rule.primary_symbol == "ORCL"
    assert novelty.status == "material_update"
    decision = rules.fallback_decision(article, rule, ai_reason="ai_disabled")
    assert "重申合同承诺" in decision.new_fact_zh
    assert decision.status_label == "媒体报道"
    prior.append(PriorStoryEvidence("confirmation", novelty.material_fact_keys, "媒体报道"))
    assert not assess(article, prior)[2].allows_notification


def test_cli_json_is_flushed(monkeypatch):
    from app.alerts.cli import _print_json
    calls = []
    monkeypatch.setattr("builtins.print", lambda *args, **kwargs: calls.append(kwargs))
    _print_json({"round": 1})
    assert calls == [{"flush": True}]


def test_old_force_majeure_discussion_does_not_become_a_new_first_story():
    article = item("AI financing fears are mounting, sparked by Oracle's force majeure notice",
                   "The hosts chat with a reporter about Oracle's force majeure at its AI data center and what it signals about the broader AI build-out.")
    _, rule, novelty = assess(article)
    assert rule.is_critical
    assert novelty.status == "commentary"
