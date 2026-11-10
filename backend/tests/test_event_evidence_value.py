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
