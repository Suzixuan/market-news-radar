"""Adversarial synthetic fixtures, not claims of newly fetched real news."""
import asyncio
from datetime import timedelta

from app.alerts.breaking_evidence import extract_event
from app.alerts.novelty import compare_evidence, same_event
from app.db.database import upsert_news_items
from test_breaking_evidence import article, setup_worker, NOW, CONTEXT


def news(key,body='',*,title='Beacon financing update',minute=0,official=True,acquired=None):
    time=NOW+timedelta(minutes=minute)
    return article(body,key=key,title=title).model_copy(update={
        'source':'Reuters','related_symbols':['BETA'],'official_source':official,
        'published_at_utc':time,'fetched_at_utc':acquired or time,'persisted_at_utc':acquired or time})


def launch():
    return news('launch',title='Beacon Announces Offering of Five-Part Notes')


def priced(**kwargs):
    return news('priced','Beacon priced $3 billion of five-tranche senior notes due 2030.',minute=1,**kwargs)


def assess(item,others,notified=(),now=None):
    return compare_evidence(item,others,context=CONTEXT,now=now or NOW+timedelta(hours=1),notified_ids=set(notified))


def test_known_pricing_supersedes_amountless_launch_without_future_evidence():
    first=launch();later=priced(acquired=NOW+timedelta(minutes=8))
    assert same_event(first,later,CONTEXT)
    assert assess(first,[later],now=NOW+timedelta(minutes=4)).status=='new_fact'
    result=assess(first,[later],now=NOW+timedelta(minutes=9))
    assert result.reason=='superseded_by_later_known_stage'
    assert result.evidence_state['relations'][0]['available_at']==later.persisted_at_utc.isoformat()


def test_pricing_and_completion_are_updates_and_cross_provider_reprint_is_not():
    first=launch();second=priced()
    assert assess(second,[first],[first.id]).status=='material_update'
    reprint=second.model_copy(update={'id':'new-provider','source':'Benzinga','provider':'moomoo'})
    assert assess(reprint,[second],[second.id]).status=='duplicate'
    complete=news('complete','Beacon completed its $3 billion five-tranche notes offering.',minute=2)
    assert assess(complete,[second],[second.id]).status=='material_update'


def test_newer_recap_cannot_demote_completed_offering():
    complete=news('complete','Beacon completed its $3 billion five-tranche notes offering.',minute=1)
    old=launch().model_copy(update={'published_at_utc':NOW+timedelta(minutes=2)})
    assert assess(old,[complete]).status=='duplicate'


def test_same_issuer_different_instrument_is_not_the_same_event():
    debt=priced()
    equity=news('equity','Beacon completed a $3 billion common stock offering.',minute=2)
    assert not same_event(debt,equity,CONTEXT)


def test_official_denial_is_reverse_branch_and_old_rumour_does_not_reappear():
    talks=news('talks','AlphaCompute is in advanced talks to acquire Beacon.',minute=0,official=False)
    denial=news('denial','AlphaCompute denied plans to acquire Beacon.',minute=1)
    assert assess(denial,[talks],[talks.id]).status=='material_update'
    assert assess(talks,[denial]).reason=='superseded_by_known_reversal'


def test_conflicting_same_stage_amount_is_not_silently_merged():
    old=priced()
    later=news('other','Beacon priced $4 billion of five-tranche senior notes due 2030.',minute=2)
    assert assess(old,[later]).status=='review_pending'
    assert assess(old,[later]).evidence_state['relations'][0]['relation']=='conflicts'


def test_commentary_does_not_override_earlier_official_terms():
    official=priced()
    later=news('comment','Beacon priced $4 billion of five-tranche senior notes due 2030.',minute=2,official=False)
    assert assess(official,[later]).status=='new_fact'


def test_offline_multiple_stages_only_latest_enters_original_outbox(tmp_path):
    worker,store,sender,_=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.market_daily_limit=None
    worker.clock=lambda:NOW+timedelta(hours=1);store.clock=worker.clock
    store.establish_baseline([])
    first=launch();second=priced();complete=news('complete','Beacon completed its $3 billion five-tranche notes offering.',minute=2)
    upsert_news_items(worker.news_db_path,[first,second,complete])
    for item in [first,second,complete]:
        asyncio.run(worker.process_item(item))
    with store.connect() as db:
        rows=db.execute('SELECT decision_json FROM outbox').fetchall()
        assert len(rows)==1 and 'complete' in rows[0][0]
        assert db.execute('SELECT count(*) FROM event_fact_observations').fetchone()[0]==3
    assert sender.calls==[]  # No real sender, no historical resend.


def test_pending_recheck_is_bounded_and_new_items_run_first(tmp_path):
    worker,store,sender,base=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.market_daily_limit=None
    worker.clock=lambda:NOW+timedelta(hours=1);store.clock=worker.clock
    store.establish_baseline([base])
    old=launch()
    from app.alerts.decision import AlertDecision
    store.record_decision(item=old,decision=AlertDecision(action='REVIEW_PENDING',evidence_ids=[old.id]),
                          event_id=None,message_text=None,destination='fixture-local',enqueue=False,
                          ai_started_at=None,ai_finished_at=None)
    new=priced()
    upsert_news_items(worker.news_db_path,[old,new])
    result=asyncio.run(worker.scan_once())
    assert result['pending_reviewed']==1
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM outbox').fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM pending_review_attempts').fetchone()[0]==1
    assert asyncio.run(worker.scan_once())['pending_reviewed']==0
    assert sender.calls==[]


def test_pending_review_budget_never_promotes_on_timeout(tmp_path):
    worker,store,_,_=setup_worker(tmp_path);item=launch()
    for index in range(3):
        assert store.claim_pending_review(item,str(index))
    assert not store.claim_pending_review(item,'fourth')
    assert not store.claim_pending_review(item,'1')
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM outbox').fetchone()[0]==0


def test_unknown_receipt_is_not_changed_by_new_event_stage(tmp_path):
    worker,store,_,_=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(hours=1)
    old=priced();upsert_news_items(worker.news_db_path,[old])
    queued=asyncio.run(worker.process_item(old))
    with store.connect() as db:
        db.execute("UPDATE outbox SET status='delivery_unknown',attempts=1 WHERE id=?",(queued,))
    complete=news('complete','Beacon completed its $3 billion five-tranche notes offering.',minute=2)
    upsert_news_items(worker.news_db_path,[complete]);assert asyncio.run(worker.process_item(complete))
    assert store.outbox_status(queued)=='delivery_unknown'


def test_ordinary_analyst_target_is_not_a_company_offering(tmp_path):
    worker,_,sender,_=setup_worker(tmp_path);worker.event_evidence_enabled=True
    item=news('noise','Analysts raised the price target for Beacon to $300.',title='Beacon price target raised')
    assert asyncio.run(worker.process_item(item)) is None
    assert sender.calls==[]


def test_termination_branch_supersedes_old_talks_before_outbox(tmp_path):
    worker,store,sender,_=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(hours=1)
    talks=news('talks','AlphaCompute is in advanced talks to acquire Beacon.',official=False)
    ended=news('ended','AlphaCompute terminated talks to acquire Beacon.',minute=2)
    upsert_news_items(worker.news_db_path,[talks,ended])
    assert extract_event(ended).stage=='terminated'
    assert asyncio.run(worker.process_item(talks)) is None
    assert assess(talks,[ended]).reason=='superseded_by_known_reversal'
    assert sender.calls==[]


def test_newer_media_cannot_replace_official_amount_with_conflicting_terms(tmp_path):
    worker,store,_,_=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(hours=1)
    official=priced();upsert_news_items(worker.news_db_path,[official])
    assert asyncio.run(worker.process_item(official))
    media=news('media','Beacon priced $4 billion of five-tranche senior notes due 2030.',minute=2,official=False)
    upsert_news_items(worker.news_db_path,[media])
    checked=asyncio.run(worker.evaluate_item(media))
    assert checked.decision.action=='REVIEW_PENDING'
    assert checked.novelty.reason=='conflicting_event_terms'
    assert worker.persist_outcome(media,checked) is None


def test_distinct_maturity_structure_is_not_same_offering():
    another=news('different','Beacon priced $3 billion of five-tranche senior notes due 2035.',minute=2)
    assert not same_event(priced(),another,CONTEXT)


def test_evidence_order_cannot_change_the_latest_state():
    candidate=priced()
    complete=news('complete','Beacon completed its $3 billion five-tranche notes offering.',minute=2)
    conflicting=news('conflict','Beacon priced $4 billion of five-tranche senior notes due 2030.',minute=3)
    a=assess(candidate,[complete,conflicting]);b=assess(candidate,[conflicting,complete])
    assert a==b and a.status=='duplicate'
    assert a.evidence_state['unresolved_conflicts']==['conflict']


def test_less_detailed_reprint_is_not_a_material_update():
    first=priced()
    recap=news('recap','Beacon priced $3 billion of senior notes.',minute=2,official=False)
    assert assess(recap,[first],[first.id]).status=='duplicate'


def test_reopened_talks_are_not_suppressed_by_an_old_completion():
    old=news('closed','AlphaCompute has completed acquisition of Beacon.',minute=0)
    reopened=news('reopen','AlphaCompute is in advanced talks to acquire Beacon, reopening discussions after the earlier transaction was unwound.',minute=3,official=False)
    assert extract_event(old) is not None
    result=assess(reopened,[old],[old.id])
    assert result.status=='material_update'
    assert result.evidence_state['event_branch']=='reopened_talks'


def test_automatic_review_does_not_enqueue_old_material_news(tmp_path):
    from app.alerts.decision import AlertDecision
    worker,store,sender,base=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(days=12)
    store.clock=worker.clock;store.establish_baseline([base])
    old=priced();upsert_news_items(worker.news_db_path,[old])
    store.record_decision(item=old,decision=AlertDecision(action='REVIEW_PENDING',evidence_ids=[old.id]),
                          event_id=None,message_text=None,destination='fixture-local',enqueue=False,
                          ai_started_at=None,ai_finished_at=None)
    assert asyncio.run(worker.scan_once())['pending_reviewed']==1
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM outbox').fetchone()[0]==0
        assert db.execute('SELECT result FROM pending_review_attempts').fetchone()[0]=='awaiting_explicit_history_review'
    assert sender.calls==[]


def test_reprints_do_not_use_all_review_attempts(tmp_path):
    from app.alerts.decision import AlertDecision
    worker,store,_,base=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(hours=1)
    store.clock=worker.clock;store.establish_baseline([base])
    old=priced();upsert_news_items(worker.news_db_path,[old])
    store.record_decision(item=old,decision=AlertDecision(action='REVIEW_PENDING',evidence_ids=[old.id]),
                          event_id=None,message_text=None,destination='fixture-local',enqueue=False,
                          ai_started_at=None,ai_finished_at=None)
    for index in range(4):
        reprint=old.model_copy(update={'id':'copy-'+str(index)})
        upsert_news_items(worker.news_db_path,[reprint])
        asyncio.run(worker._review_new_local_evidence([old,reprint]))
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM pending_review_attempts').fetchone()[0]==1


def test_review_failure_is_recorded_and_does_not_abort_next_new_scan(tmp_path,monkeypatch):
    from app.alerts.decision import AlertDecision
    worker,store,_,base=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(hours=1)
    store.establish_baseline([base]);old=priced();upsert_news_items(worker.news_db_path,[old])
    store.record_decision(item=old,decision=AlertDecision(action='REVIEW_PENDING',evidence_ids=[old.id]),
                          event_id=None,message_text=None,destination='fixture-local',enqueue=False,
                          ai_started_at=None,ai_finished_at=None)
    async def unavailable(_):raise ValueError('isolated review failure')
    monkeypatch.setattr(worker,'evaluate_item',unavailable)
    assert asyncio.run(worker._review_new_local_evidence([old]))==1
    with store.connect() as db:
        assert db.execute('SELECT result FROM pending_review_attempts').fetchone()[0]=='waiting_for_new_evidence'


def test_joint_termination_preserves_party_uncertainty_and_obsoletes_old_talks(tmp_path):
    worker,store,sender,_=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(hours=1)
    talks=news('talks','AlphaCompute is in advanced talks to acquire Beacon.',official=False)
    end=news('end','AlphaCompute and Beacon agreed to terminate their acquisition agreement.',minute=2,official=False,
             title='AlphaCompute and Beacon Terminate Acquisition Agreement')
    fact=extract_event(end)
    assert fact.actors==(('party_a','AlphaCompute'),('party_b','Beacon'))
    assert fact.stage=='termination_agreed' and '同意终止' in fact.headline
    upsert_news_items(worker.news_db_path,[talks,end])
    assert asyncio.run(worker.process_item(talks)) is None
    queue=asyncio.run(worker.process_item(end));assert queue
    with store.connect() as db:
        text=db.execute('SELECT message_text FROM outbox WHERE id=?',(queue,)).fetchone()[0]
        assert '同意终止' in text and '规则只识别到' not in text
    assert sender.calls==[]


def test_old_outage_requires_current_status_even_with_new_comparison_enabled(tmp_path):
    worker,store,sender,_=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(hours=1)
    worker.recovery_started_at=worker.clock()
    item=news('outage','Beacon experienced a service outage in the London region, causing disruptions for major UK banks and public institutions.')
    assert extract_event(item).kind=='service_outage'
    outcome=asyncio.run(worker.evaluate_item(item))
    assert outcome.decision.action=='REVIEW_PENDING'
    assert outcome.novelty.reason=='recovered_outage_current_status_unknown'
    assert worker.persist_outcome(item,outcome) is None and sender.calls==[]


def test_refund_reprint_does_not_repeat_a_sent_plan_with_the_same_refund_fact():
    first=news('plan',title='Beacon Plans to End Pickup Production by Mid-2027 and Refund Outstanding Customer Deposits',official=False)
    refund=news('refund','Key TakeawaysLeader says Beacon will refund many Pickup deposits because it cannot fill every order.',
                title='Leader Says Beacon Will Refund a Lot of Pickup Deposits',minute=2,official=False)
    assert extract_event(refund).kind=='product_deposits_refund'
    assert same_event(first,refund,CONTEXT)
    assert assess(refund,[first],[first.id]).status=='duplicate'
    without_refund=first.model_copy(update={'title':'Beacon Plans to End Pickup Production by Mid-2027'})
    assert assess(refund,[without_refund],[without_refund.id]).status=='material_update'


def test_conflicting_media_coupon_requires_review_like_conflicting_amount():
    official=news('official','Beacon priced $3 billion of five-tranche senior notes with fixed coupon 4%.',minute=0)
    media=news('media','Beacon priced $3 billion of five-tranche senior notes with fixed coupon 5%.',minute=1,official=False)
    assert assess(media,[official],[official.id]).status=='review_pending'


def test_same_stage_exchange_ratio_change_survives_dedup():
    first=news('first','AlphaCompute announced a definitive agreement to acquire Beacon. Each Beacon share will be exchanged for 4.5 AlphaCompute shares.',minute=0)
    later=news('amended','AlphaCompute announced a definitive agreement to acquire Beacon. Each Beacon share will be exchanged for 5.0 AlphaCompute shares.',minute=1)
    result=assess(later,[first],[first.id])
    assert result.status=='material_update'
    assert '换5股' in extract_event(later).headline


def test_review_budget_has_explicit_terminal_and_next_trigger(tmp_path):
    _,store,_,_=setup_worker(tmp_path);item=priced()
    for index in range(3):
        assert store.claim_pending_review(item,str(index))
        store.finish_pending_review(item,str(index),result='waiting_new_evidence',reason='specific_fact_gap')
    with store.connect() as db:
        row=db.execute("SELECT result,reason FROM pending_review_attempts WHERE evidence_fingerprint='2'").fetchone()
        assert row['result']=='review_budget_exhausted'
        assert 'new_article_version_or_manual_review' in row['reason']


def test_slow_material_review_does_not_permanently_starve_other_candidates(tmp_path,monkeypatch):
    import time
    from app.alerts.decision import AlertDecision
    worker,store,_,base=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(hours=1)
    store.establish_baseline([base])
    candidates=[priced().model_copy(update={'id':key}) for key in ['a-heavy','z-light']]
    upsert_news_items(worker.news_db_path,candidates)
    for item in candidates:
        store.record_decision(item=item,decision=AlertDecision(action='REVIEW_PENDING',evidence_ids=[item.id]),
                              event_id=None,message_text=None,destination='fixture-local',enqueue=False,
                              ai_started_at=None,ai_finished_at=None)
    original=worker._local_evidence
    def slow(item):
        if item.id=='a-heavy':time.sleep(.27)
        return original(item)
    monkeypatch.setattr(worker,'_local_evidence',slow)
    assert asyncio.run(worker._review_new_local_evidence(candidates))==2
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM pending_review_attempts').fetchone()[0]==2
        assert db.execute('SELECT count(*) FROM outbox').fetchone()[0]==0


def test_price_reaction_title_without_new_disclosure_is_not_a_notice(tmp_path):
    worker,store,sender,_=setup_worker(tmp_path);worker.event_evidence_enabled=True
    item=news('reaction',title='Beacon Rallies as Strong Earnings, Higher Guidance, and Momentum Lift Shares',official=False)
    assert extract_event(item) is None
    outcome=asyncio.run(worker.evaluate_item(item))
    assert outcome.decision.action=='SILENT'
    assert worker.persist_outcome(item,outcome) is None and sender.calls==[]


def test_amountless_bond_launch_and_pricing_keep_one_story_across_rule_families(tmp_path):
    worker,store,_,_=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(hours=1)
    first=launch();upsert_news_items(worker.news_db_path,[first])
    assert asyncio.run(worker.process_item(first))
    second=priced();upsert_news_items(worker.news_db_path,[second])
    outcome=asyncio.run(worker.evaluate_item(second))
    assert outcome.decision.action=='MATERIAL_UPDATE'
    assert worker.persist_outcome(second,outcome)
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM event_state').fetchone()[0]==1


def test_final_sec_cover_terms_bind_issuer_amount_and_pricing_not_completion():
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
99.846%'''
    item=news('sec',body,title='Beacon | 424B5')
    item=item.model_copy(update={'url':'https://www.sec.gov/Archives/edgar/data/1234/filing.htm',
                                'filing_type':'424B5','company_name_evidence':'Beacon'})
    fact=extract_event(item)
    assert fact.stage=='priced' and fact.money==('$1 billion',)
    assert '10亿美元' in fact.headline and '定价不等于完成交割' in fact.headline
    blank_prices=item.model_copy(update={'raw_text':body.split('Per 2028')[0]})
    assert not (extract_event(blank_prices) and extract_event(blank_prices).eligible)
    mismatched=item.model_copy(update={'raw_text':body.replace('$1,000,000,000','$2,000,000,000')})
    assert not (extract_event(mismatched) and extract_event(mismatched).eligible)
    spoof=item.model_copy(update={'url':'https://www.moomoo.com/news/notice/1234'})
    assert not (extract_event(spoof) and extract_event(spoof).eligible)


def test_exact_official_original_resolves_noncritical_index_without_history_outbox(tmp_path):
    worker,store,sender,base=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(hours=1)
    accession='0000000123-26-000456'
    index=news('index',title='Beacon | 424B5: Prospectus').model_copy(update={'accession_number':accession})
    upsert_news_items(worker.news_db_path,[index]);store.establish_baseline([base])
    assert not worker._assess_rules(index).is_critical
    assert asyncio.run(worker.process_item(index)) is None
    original=priced().model_copy(update={'accession_number':accession,'filing_type':'424B5',
        'url':'https://www.sec.gov/Archives/edgar/data/123/000000012326000456/final.htm'})
    upsert_news_items(worker.news_db_path,[original])
    stats=asyncio.run(worker.scan_once())
    assert stats['pending_reviewed']==1 and stats['would_send']==1
    with store.connect() as db:
        row=db.execute("SELECT decision_action FROM article_state WHERE article_id='index'").fetchone()
        assert row[0]=='SILENT'
        audit=db.execute('SELECT result,reason FROM pending_review_attempts').fetchone()
        import json
        reason=json.loads(audit['reason'])
        assert audit['result']=='resolved_by_evidence'
        assert reason['original_decision']['action']=='REVIEW_PENDING'
        assert reason['evidence_id']==original.id
        assert db.execute('SELECT count(*) FROM outbox').fetchone()[0]==1
    assert asyncio.run(worker.scan_once())['pending_reviewed']==0
    assert sender.calls==[]


def test_same_issuer_form_and_date_without_accession_does_not_resolve_index(tmp_path):
    worker,store,_,_=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(hours=1)
    index=news('index',title='Beacon | 424B5: Prospectus')
    upsert_news_items(worker.news_db_path,[index]);store.establish_baseline([])
    asyncio.run(worker.process_item(index))
    source=priced().model_copy(update={'accession_number':'0000000123-26-000456','filing_type':'424B5',
        'url':'https://www.sec.gov/Archives/edgar/data/123/000000012326000456/final.htm'})
    upsert_news_items(worker.news_db_path,[source]);asyncio.run(worker.scan_once())
    with store.connect() as db:
        assert db.execute("SELECT decision_action FROM article_state WHERE article_id='index'").fetchone()[0]=='REVIEW_PENDING'
        assert db.execute('SELECT count(*) FROM pending_review_attempts').fetchone()[0]==0


def test_wrong_subject_or_unprocessed_official_document_cannot_resolve(tmp_path):
    worker,store,_,_=setup_worker(tmp_path)
    worker.event_evidence_enabled=True;worker.clock=lambda:NOW+timedelta(hours=1)
    accession='0000000123-26-000456'
    index=news('index',title='AlphaCompute | 424B5: Prospectus').model_copy(update={'accession_number':accession})
    source=priced().model_copy(update={'accession_number':accession,'filing_type':'424B5',
        'url':'https://www.sec.gov/Archives/edgar/data/123/000000012326000456/final.htm'})
    upsert_news_items(worker.news_db_path,[index,source]);asyncio.run(worker.process_item(source))
    assert worker._exact_official_evidence(index,worker._assess_rules(index)) is None
    matching=index.model_copy(update={'title':'Beacon | 424B5: Prospectus'})
    unseen=source.model_copy(update={'id':'not-processed'})
    upsert_news_items(worker.news_db_path,[unseen])
    # A matching original must have its own processed version, not just exist.
    with store.connect() as db:db.execute('DELETE FROM article_state WHERE article_id=?',(source.id,))
    assert worker._exact_official_evidence(matching,worker._assess_rules(matching)) is None


def test_source_content_failure_is_a_specific_pending_gap_not_a_fact(tmp_path):
    worker,_,sender,_=setup_worker(tmp_path);worker.event_evidence_enabled=True
    item=news('gated',title='Beacon | 424B5: Prospectus')
    item=item.model_copy(update={'provider_metadata':{'mnr_content_probe':{
        'url':item.url,'content_status':'javascript_gate'}}})
    outcome=asyncio.run(worker.evaluate_item(item))
    assert outcome.decision.action=='REVIEW_PENDING'
    assert outcome.decision.reason_if_not_pushed=='fact_gap:filing_identity_and_content_unverified:javascript_gate'
    assert worker.persist_outcome(item,outcome) is None and sender.calls==[]


def test_resolution_rechecks_evidence_version_atomically_before_closing_index(tmp_path):
    import json
    worker,store,_,_=setup_worker(tmp_path)
    worker.event_evidence_enabled=True
    index=news('index',title='Beacon | 424B5: Prospectus')
    asyncio.run(worker.process_item(index))
    source=priced();asyncio.run(worker.process_item(source))
    assert store.claim_pending_review(index,'exact-document')
    with store.connect() as db:
        db.execute('UPDATE article_state SET content_version=? WHERE article_id=?',('changed',source.id))
    store.finish_pending_review(index,'exact-document',result='resolved_by_evidence',reason=json.dumps({
        'evidence_id':source.id,'evidence_content_version':source.content_version()}))
    with store.connect() as db:
        assert db.execute("SELECT decision_action FROM article_state WHERE article_id='index'").fetchone()[0]=='REVIEW_PENDING'
        assert db.execute('SELECT result FROM pending_review_attempts').fetchone()[0]=='waiting_new_evidence'


def official_guidance(key,*,low='3',high='4',year=2026,capex_low='37',minute=0):
    body=(f'Beacon\nBusiness Outlook\nWe are raising our full year {year} revenue guidance to a range of ${low} billion to ${high} billion.\n'
          f'We now expect full year {year} capital expenditures of ${capex_low} billion to $39 billion, '
          'raising the low end of our prior guidance range of $35 billion to $39 billion.')
    return news(key,body,title='Beacon reports financial results',minute=minute).model_copy(update={
        'filing_type':'EX-99.1','company_name_evidence':'Beacon',
        'url':f'https://www.sec.gov/Archives/edgar/data/123/000000012326000456/{key}.htm'})


def test_official_first_person_guidance_binds_issuer_period_and_capex_change():
    item=official_guidance('outlook')
    fact=extract_event(item)
    assert fact.eligible and fact.kind=='guidance_revision'
    assert fact.actors==( ('issuer','Beacon'), ) and fact.stage=='company_guidance'
    assert '30亿美元—40亿美元' in fact.headline
    assert '下限提高20亿美元，上限不变' in fact.headline
    assert '不是已经实现' in fact.headline
    for changed in ({'official_source':False},{'url':'https://example.test/copy'},
                    {'company_name_evidence':'OtherCo'},{'raw_text':item.raw_text.replace('We are raising','We may be raising')}):
        result=extract_event(item.model_copy(update=changed))
        assert not (result and result.eligible)
    invalid=extract_event(official_guidance('invalid',low='5',high='4'))
    assert invalid and not invalid.eligible


def test_later_official_guidance_replaces_old_numbers_and_reprints_stay_silent(tmp_path):
    worker,store,sender,base=setup_worker(tmp_path);worker.event_evidence_enabled=True
    worker.clock=lambda:NOW+timedelta(hours=1);worker.market_daily_limit=None
    store.establish_baseline([base])
    first=official_guidance('first');upsert_news_items(worker.news_db_path,[first])
    assert asyncio.run(worker.process_item(first))
    later=official_guidance('later',low='4',high='5',minute=1)
    upsert_news_items(worker.news_db_path,[later])
    outcome=asyncio.run(worker.evaluate_item(later))
    assert outcome.decision.action=='MATERIAL_UPDATE'
    assert worker.persist_outcome(later,outcome)
    reprint=later.model_copy(update={'id':'another-source','url':later.url+'?reprint=1'})
    assert assess(reprint,[later],[later.id]).status=='duplicate'
    assert assess(first,[later]).reason=='superseded_by_later_known_guidance'
    with store.connect() as db:assert db.execute('SELECT count(*) FROM event_state').fetchone()[0]==1
    assert sender.calls==[]


def test_capex_only_increment_is_new_but_other_year_or_metric_is_not_same_event():
    first=official_guidance('first');later=official_guidance('later',capex_low='38',minute=1)
    assert assess(later,[first],[first.id]).status=='material_update'
    assert not same_event(first,official_guidance('other-year',year=2027),CONTEXT)
    capex=news('capex','Beacon raised its 2026 capital expenditure projection to $38 billion from $37 billion.')
    assert not same_event(first,capex,CONTEXT)


def test_official_revision_verb_cannot_contradict_known_company_range():
    old=official_guidance('old')
    inconsistent=official_guidance('new',low='4',high='5',minute=1)
    inconsistent=inconsistent.model_copy(update={'raw_text':inconsistent.raw_text.replace('We are raising','We are lowering')})
    assert assess(inconsistent,[old],[old.id]).reason=='guidance_direction_conflicts_with_prior_range'
    assert assess(old,[inconsistent]).status=='review_pending'
    actual_cut=official_guidance('cut',low='2',high='3',minute=1)
    actual_cut=actual_cut.model_copy(update={'raw_text':actual_cut.raw_text.replace('We are raising','We are lowering')})
    assert assess(actual_cut,[old],[old.id]).status=='material_update'
