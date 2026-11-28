"""Synthetic fixtures for the explicitly approved one-time ledger-loss cutoff."""
import asyncio
from datetime import timedelta

from app.db.database import upsert_news_items
from test_breaking_evidence import setup_worker, article, NOW


def configure(worker):
    worker.notification_recovery_cutoff_utc=NOW+timedelta(minutes=1)
    worker.clock=lambda:NOW+timedelta(days=7)
    worker.market_daily_limit=None
    worker.event_evidence_enabled=True


def fresh(key='new',days=0):
    t=NOW+timedelta(days=days,minutes=2)
    return article('Beacon completed a $600 million at-the-market offering.',key=key).model_copy(update={
        'published_at_utc':t,'fetched_at_utc':t,'persisted_at_utc':t})


def test_initial_recovery_holds_history_but_does_not_baseline_new_news(tmp_path):
    worker,store,sender,old=setup_worker(tmp_path);configure(worker)
    new=fresh();upsert_news_items(worker.news_db_path,[new])
    result=asyncio.run(worker.scan_once())
    assert result['queued']==1
    with store.connect() as db:
        assert db.execute('select decision_action from article_state where article_id=?',(old.id,)).fetchone()[0]=='BASELINE'
        assert db.execute('select count(*) from outbox').fetchone()[0]==1
    assert asyncio.run(worker.scan_once())['queued']==0 and sender.calls==[]


def test_direct_persist_cannot_bypass_approved_history_boundary(tmp_path):
    worker,store,sender,old=setup_worker(tmp_path);configure(worker)
    assert asyncio.run(worker.process_item(old)) is None
    with store.connect() as db:assert db.execute('select count(*) from outbox').fetchone()[0]==0


def test_later_offline_news_not_rejected_by_a_rolling_age_rule(tmp_path):
    worker,store,sender,old=setup_worker(tmp_path);configure(worker)
    new=fresh(days=1);upsert_news_items(worker.news_db_path,[new])
    assert asyncio.run(worker.scan_once())['queued']==1
    assert worker.notification_recovery_cutoff_utc==NOW+timedelta(minutes=1)


def test_real_source_update_after_cutoff_is_eligible_despite_old_publication(tmp_path):
    worker,store,sender,old=setup_worker(tmp_path);configure(worker)
    new=fresh().model_copy(update={'published_at_utc':NOW,'source_updated_at_utc':NOW+timedelta(minutes=2)})
    upsert_news_items(worker.news_db_path,[new])
    assert asyncio.run(worker.scan_once())['queued']==1


def test_date_sort_anchor_is_not_proof_of_history_or_newness(tmp_path):
    worker,store,sender,old=setup_worker(tmp_path);configure(worker)
    new=fresh().model_copy(update={'published_at_utc':NOW.replace(hour=0,minute=0,second=0,microsecond=0),
        'provider_metadata':{'published_time_precision':'date','published_time_basis':'date_sort_anchor_not_publication_instant','source_timezone':'unknown'}})
    assert worker._recovery_time_state(new)=='unknown'
    upsert_news_items(worker.news_db_path,[new])
    assert asyncio.run(worker.scan_once())['queued']==0
    with store.connect() as db:
        row=db.execute('SELECT decision_action,decision_json FROM article_state WHERE article_id=?',(new.id,)).fetchone()
        assert row['decision_action']=='REVIEW_PENDING'
        assert 'recovery_cutoff_time_unknown' in row['decision_json']
    assert sender.calls==[]


def test_date_interval_definitely_before_or_after_fixed_boundary(tmp_path):
    worker,store,sender,old=setup_worker(tmp_path);configure(worker)
    for offset,expected in [(-3,'history'),(3,'eligible')]:
        news=fresh(days=offset).model_copy(update={'provider_metadata':{'published_time_precision':'date'}})
        assert worker._recovery_time_state(news)==expected


def test_precise_update_resolves_date_ambiguity_without_disabling_cutoff(tmp_path):
    worker,store,sender,old=setup_worker(tmp_path);configure(worker)
    new=fresh().model_copy(update={'provider_metadata':{'published_time_precision':'date'},'source_updated_at_utc':NOW+timedelta(minutes=2)})
    upsert_news_items(worker.news_db_path,[new])
    assert asyncio.run(worker.scan_once())['queued']==1


def test_existing_date_only_baseline_is_not_reset_for_replay(tmp_path):
    worker,store,sender,old=setup_worker(tmp_path);configure(worker)
    new=fresh().model_copy(update={'provider_metadata':{'published_time_precision':'date'}})
    upsert_news_items(worker.news_db_path,[new]);store.establish_baseline([new])
    assert asyncio.run(worker.scan_once())['queued']==0
    with store.connect() as db:
        assert db.execute('SELECT decision_action FROM article_state WHERE article_id=?',(new.id,)).fetchone()[0]=='BASELINE'


def test_exact_time_update_reopens_only_this_gap_once(tmp_path):
    worker,store,sender,old=setup_worker(tmp_path);configure(worker)
    new=fresh().model_copy(update={'provider_metadata':{'published_time_precision':'date'}})
    upsert_news_items(worker.news_db_path,[new])
    assert asyncio.run(worker.scan_once())['queued']==0
    updated=new.model_copy(update={'source_updated_at_utc':NOW+timedelta(minutes=2)})
    assert updated.content_version()==new.content_version()
    upsert_news_items(worker.news_db_path,[updated])
    assert asyncio.run(worker.scan_once())['queued']==1
    assert asyncio.run(worker.scan_once())['queued']==0


def test_exact_time_update_can_confirm_history_without_sending(tmp_path):
    worker,store,sender,old=setup_worker(tmp_path);configure(worker)
    new=fresh().model_copy(update={'provider_metadata':{'published_time_precision':'date'}})
    upsert_news_items(worker.news_db_path,[new])
    assert asyncio.run(worker.scan_once())['queued']==0
    upsert_news_items(worker.news_db_path,[new.model_copy(update={'source_updated_at_utc':NOW})])
    assert asyncio.run(worker.scan_once())['queued']==0
    with store.connect() as db:
        row=db.execute('SELECT decision_action,decision_json FROM article_state WHERE article_id=?',(new.id,)).fetchone()
        assert row['decision_action']=='SILENT' and 'before_fixed_recovery_start' in row['decision_json']
    assert asyncio.run(worker.scan_once())['queued']==0
