"""Synthetic adversarial terms; cached real originals are replayed separately."""
from app.alerts.breaking_evidence import extract_event, evidence_analysis, render_notice
from app.providers.sec_edgar import select_official_fact_passages
from test_event_evidence_value import news, official_guidance, assess
from test_breaking_evidence import verdict


def pricing(extra=''):
    body='''$1,000,000,000
Beacon
$500,000,000 5.000% Notes due 2028
$500,000,000 5.800% Notes due 2031
We are offering the notes.
Price to
public(1)
Per 2028 Note
99.959%
Per 2031 Note
99.846%
'''+extra
    return news('pricing',body,title='Beacon pricing').model_copy(update={
        'url':'https://www.sec.gov/Archives/edgar/data/123/filing.htm',
        'filing_type':'424B5','company_name_evidence':'Beacon'})


TERMS='''We estimate that the net proceeds of this offering, after deducting underwriting discounts and our offering expenses, will be approximately $0.98 billion. We intend to use the net proceeds from this offering to repay all $0.5 billion of our outstanding fixed-rate 3.250% notes due May 20, 2027 by their stated maturity and the remainder for general corporate purposes. See “Use of Proceeds” in this prospectus supplement for more information.
Delivery of the notes is expected to be made against payment on or about November 12, 2026.
Prospectus Supplement Dated November 9, 2026'''


def detailed_guidance():
    i=official_guidance('detailed')
    more=('We are also raising our full year 2026 adjusted operating income2 guidance to a range of $1.275 billion to $1.375 billion, representing a 26% increase at the midpoint compared with our prior guidance.\n'
          'We expect interest expense for Q4 2026 in the range of $1.05 to $1.15 billion.\n'
          'Our growth is supported by operating cash flow, and approximately $9 billion in customer prepayments and deposits expected in the next three months alone.')
    return i.model_copy(update={'raw_text':i.raw_text+'\n'+more})


def test_net_proceeds_repayment_and_settlement_keep_distinct_amounts_and_stages():
    f=extract_event(pricing(TERMS));d={x['key']:x for x in f.details}
    assert f.money==('$1 billion',) and f.stage=='priced'
    assert d['net_proceeds']['value']=='9.8亿美元' and d['net_proceeds']['stage']=='expected'
    assert d['planned_debt_repayment']['value']=='5亿美元' and d['planned_debt_repayment']['stage']=='planned'
    assert d['settlement_date']['stage']=='expected' and d['document_date']['value']=='2026-11-09'
    assert all(x['quote'] in f.quote for x in f.details)
    assert '不晚于原定到期日' in f.headline and '全部发行额算成净增负债' in evidence_analysis(f)


def test_original_projection_retains_use_beyond_model_cap_and_reports_budget_failure():
    full=pricing().raw_text+'\n'+('irrelevant material\n'*150)+TERMS
    p=select_official_fact_passages(full,'424B5')
    assert p['within_limit'] and not p['missing_fields'] and len(p['raw_text'])<2000
    assert '$0.98 billion' in p['raw_text'] and 'repay all $0.5 billion' in p['raw_text']
    for s in p['passages']:assert full[s['start']:s['end']]
    too_small=select_official_fact_passages(full,'424B5',max_chars=50)
    assert not too_small['within_limit'] and too_small['raw_text'] is None
    incomplete=select_official_fact_passages(pricing().raw_text,'424B5')
    assert 'net_proceeds_and_use' in incomplete['missing_fields']
    preliminary=select_official_fact_passages(full+'\nSubject to Completion','424B5')
    f=extract_event(pricing().model_copy(update={'raw_text':preliminary['raw_text']}))
    assert not (f and f.eligible and f.stage=='priced')


def test_proceeds_plan_is_not_extracted_from_hypothetical_or_historical_clause():
    altered=TERMS.replace('We intend to use','We previously intended to use')
    f=extract_event(pricing(altered))
    assert not any(d['key']=='planned_debt_repayment' for d in f.details)


def test_source_attribution_and_document_date_do_not_invent_pricing_time():
    i=pricing(TERMS).model_copy(update={'provider_metadata':{'published_time_basis':'sec_acceptance'}})
    t=render_notice(i,verdict(i))
    assert '根据公司向SEC提交的文件' in t and '据Reuters报道' not in t
    assert '文件落款日期：2026-11-09（具体定价时刻未知）' in t and 'SEC受理时间' in t


def test_guidance_secondary_facts_are_period_bound_and_not_received_cash_or_net_income():
    f=extract_event(detailed_guidance());d={x['key']:x for x in f.details}
    assert d['adjusted_operating_income_low']['value']=='12.75亿美元'
    assert d['adjusted_operating_income_midpoint_increase_pct']['value']=='26'
    assert d['interest_expense_high']['period']=='Q4 2026'
    assert d['customer_prepayments_deposits']['stage']=='expected'
    assert '并非已到账或已确认收入' in f.headline and '不能直接相减' in evidence_analysis(f)
    assert all(x['quote'] in f.quote for x in f.details)


def test_same_primary_terms_with_new_secondary_facts_update_then_reprints_are_silent():
    old=official_guidance('old');new=detailed_guidance()
    assert assess(new,[old],[old.id]).status=='material_update'
    reprint=new.model_copy(update={'id':'reprint'})
    assert assess(reprint,[new],[new.id]).status=='duplicate'
    assert assess(old,[new],[new.id]).status=='duplicate'


def test_wrong_profit_direction_cannot_emit_confident_guidance():
    i=detailed_guidance();bad=i.model_copy(update={'raw_text':i.raw_text.replace('26% increase','26% decrease')})
    f=extract_event(bad)
    assert not f.eligible and f.reason=='profit_guidance_numbers_or_direction_invalid'


def test_equivalent_coupon_precision_is_not_a_new_financing_fact():
    old=pricing(TERMS)
    new=old.model_copy(update={'id':'equivalent-coupon','raw_text':old.raw_text.replace('3.250%','3.25%')})
    assert assess(new,[old],[old.id]).status=='duplicate'
    assert assess(pricing().model_copy(update={'id':'shorter-reprint'}),[old],[old.id]).status=='duplicate'
