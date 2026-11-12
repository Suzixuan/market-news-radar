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
