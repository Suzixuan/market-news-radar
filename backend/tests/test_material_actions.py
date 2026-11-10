from datetime import datetime, timezone

import pytest

from app.alerts.breaking_evidence import extract_event, render_notice, review_breaking
from app.alerts.decision import AlertDecision
from app.models.news import NewsItem


def news(text, **changes):
    values = dict(id='unseen', provider='fixture', source='Reuters',
                  title='Company disclosure', normalized_title='company disclosure',
                  raw_text=text, url='https://www.reuters.com/business/disclosure',
                  published_at_utc=datetime(2026, 10, 30, tzinfo=timezone.utc),
                  fetched_at_utc=datetime(2026, 10, 30, tzinfo=timezone.utc))
    values.update(changes)
    return NewsItem(**values)


@pytest.mark.parametrize('text,kind,actor,detail', [
    ("The Northland Ministry of Commerce has approved Beacon's $400 million investment to establish a joint venture, Photon Works, with AlphaCompute.", 'investment_approval', 'Beacon', '4亿美元'),
    ("The Northland Court of Appeals has upheld temporary sanctions against Beacon, requiring the company to negotiate payments with publishers.", 'court_order', 'Beacon', '临时'),
    ("Beacon's quarterly earnings disclosure revealed that the company raised approximately $41.1 billion in capital through equity issuance and senior unsecured notes.", 'capital_disclosure', 'Beacon', '411亿美元'),
    ("Beacon Corporation reported quarterly financial results and announced an eight-for-one forward stock split.", 'stock_split', 'Beacon Corporation', '每1股拆为8股'),
    ("AlphaCompute accounted for more than a third of Beacon's revenue in the third quarter, Bloomberg News reported, citing a person familiar with the matter.", 'customer_concentration', 'Beacon', '超过三分之一'),
])
def test_material_action_roles_and_stage_survive_unseen_names(text, kind, actor, detail):
    item = news(text)
    fact = extract_event(item)
    assert fact and fact.kind == kind and fact.eligible
    assert any(name == actor for _, name in fact.actors)
    assert fact.quote in item.raw_text and detail in fact.headline
    decision = AlertDecision(action='BREAKING', primary_symbols=['BETA'], evidence_ids=[item.id])
    checked, _ = review_breaking(item, decision, symbol_context={'BETA': {'company': actor}})
    assert checked.action == 'BREAKING'
    assert render_notice(item, checked).startswith('🟠')


def test_investment_does_not_transfer_partner_funding_obligation():
    fact = extract_event(news("The Northland Ministry has approved Beacon's $400 million investment to establish a joint venture, Photon Works, with AlphaCompute."))
    assert fact.actors == (('investor', 'Beacon'), ('partner', 'AlphaCompute'))
    assert '金额属于投资方' in fact.impact


def test_conditional_and_negative_actions_do_not_establish_facts():
    for sentence in [
        "Beacon may announce an eight-for-one forward stock split.",
        "Beacon has not announced an eight-for-one forward stock split.",
        "The Northland Court may impose temporary sanctions against Beacon.",
        "AlphaCompute could account for more than a third of Beacon's revenue, Bloomberg News reported.",
    ]:
        fact = extract_event(news(sentence))
        assert fact is None or not fact.eligible


def test_low_concentration_and_unsupported_media_are_not_alerts():
    text = "AlphaCompute accounted for 5% of Beacon's revenue, Bloomberg News reported."
    assert extract_event(news(text)) is None
    material = news(text.replace('5%', '35%'), source='Anonymous Blog', url='https://example.test/a')
    assert not extract_event(material).eligible


def test_aggregate_source_retains_concrete_fact_with_specific_hold_reason():
    item = news("Beacon reported quarterly results and announced an eight-for-one forward stock split.", url='https://www.tradingview.com/symbols/BETA/news/')
    fact = extract_event(item)
    assert fact and not fact.eligible and fact.reason == 'reliable_article_link_required'
    decision = AlertDecision(action='REVIEW_PENDING')
    checked, _ = review_breaking(item, decision)
    assert 'reliable_article_link_required' in checked.reason_if_not_pushed


def test_official_guidance_keeps_new_range_without_inventing_prior_range():
    item = news("Beacon is increasing its financial guidance for full-year 2026 as follows:\nRevenue: $4.4B - $4.6B", official_source=True)
    fact = extract_event(item)
    assert fact.kind == 'guidance_range' and fact.stage == 'company_guidance'
    assert '44亿美元—46亿美元' in fact.headline
    assert '未列旧区间' in fact.impact and '分析师预期当旧公司指引' in fact.impact
    assert extract_event(item.model_copy(update={'raw_text': item.raw_text.replace('is increasing', 'is not increasing')})) is None


def test_partial_recovery_is_not_complete_or_expected_recovery():
    raw = 'Multiple services were experiencing issues. The issue has been mitigated for most of the customers and it is believed to be affecting currently a very small number of customers. Google Cloud services were unavailable in the region.'
    fact = extract_event(news(raw, official_source=True))
    assert fact.kind == 'service_recovery' and fact.stage == 'partial_recovery'
    assert '仍有少数客户受到影响' in fact.headline
    assert '已全部恢复' not in fact.headline
    predicted = 'We expect recovery of services for most workloads tomorrow. Google Cloud services are unavailable.'
    assert extract_event(news(predicted, official_source=True)) is None
    assert extract_event(news(raw, official_source=False)) is None
