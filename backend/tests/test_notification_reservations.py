import asyncio

import pytest

from app.alerts.decision import AlertDecision
from app.db.database import upsert_news_items
from test_breaking_evidence import article, setup_worker


def seed_pending(store, n, event_id):
    store.record_decision(item=n, decision=AlertDecision(action='REVIEW_PENDING',evidence_ids=[n.id]),
                          event_id=event_id, message_text=None, destination='fixture-local',enqueue=False,
                          ai_started_at=None,ai_finished_at=None)


def test_pending_reprints_cannot_silence_first_notification(tmp_path):
    worker, store, sender, n = setup_worker(tmp_path)
    first=n.model_copy(update={'id':'pending-a'})
    second=n.model_copy(update={'id':'pending-b'})
    third=n.model_copy(update={'id':'pending-c'})
    upsert_news_items(worker.news_db_path,[first,second,third])
    seed_pending(store, first, 'evt:pending')
    seed_pending(store, second, 'evt:pending')
    assert store.novelty_context('evt:pending') == []
    queue = asyncio.run(worker.process_item(third))
    assert queue
    assert asyncio.run(worker.deliver_due_once())['status'] == 'sent'
    assert asyncio.run(worker.process_item(n.model_copy(update={'id':'pending-d'}))) is None
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM outbox').fetchone()[0] == 1
    assert len(sender.calls) == 1


@pytest.mark.parametrize('status,attempts', [('pending',0),('sending',1),('retry_wait',1),('accepted',1),('delivery_unknown',1),('expired_or_suppressed',1)])
def test_reserved_or_attempted_notification_is_not_sent_again(tmp_path,status,attempts):
    worker, store, sender, n = setup_worker(tmp_path)
    queue = asyncio.run(worker.process_item(n))
    assert queue
    with store.connect() as db:
        db.execute('UPDATE outbox SET status=?,attempts=? WHERE id=?',(status,attempts,queue))
    assert asyncio.run(worker.process_item(n.model_copy(update={'id':'another-source'}))) is None
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM outbox').fetchone()[0] == 1
        assert db.execute('SELECT attempts,unknown_retry_count FROM outbox').fetchone()[:] == (attempts,0)
    assert sender.calls == []


def test_pending_new_facts_do_not_pollute_sent_story(tmp_path):
    worker, store, _, n = setup_worker(tmp_path)
    queue = asyncio.run(worker.process_item(n))
    with store.connect() as db:
        event_id = db.execute('SELECT event_id FROM outbox WHERE id=?',(queue,)).fetchone()[0]
    future = n.model_copy(update={'id':'held-new-stage','raw_text':n.raw_text.replace('$3 billion','$4 billion')})
    seed_pending(store,future,event_id)
    ids = {v.article_id for v in store.novelty_context(event_id)}
    assert n.id in ids and future.id not in ids


def test_notification_snapshot_still_protects_article_after_reassessment(tmp_path):
    worker,store,_,n = setup_worker(tmp_path)
    queue = asyncio.run(worker.process_item(n))
    with store.connect() as db:
        event_id=db.execute('SELECT event_id FROM outbox WHERE id=?',(queue,)).fetchone()[0]
    seed_pending(store,n,event_id)
    assert n.id in {v.article_id for v in store.novelty_context(event_id)}
    assert asyncio.run(worker.process_item(n.model_copy(update={'id':'reprint-after-reassessment'}))) is None


def test_legacy_unknown_without_decision_payload_remains_reserved(tmp_path):
    worker,store,sender,n = setup_worker(tmp_path)
    queue=asyncio.run(worker.process_item(n))
    with store.connect() as db:
        db.execute("UPDATE outbox SET status='delivery_unknown',attempts=1,decision_json=NULL WHERE id=?",(queue,))
    assert asyncio.run(worker.process_item(n.model_copy(update={'id':'legacy-unknown-reprint'}))) is None
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM outbox').fetchone()[0] == 1
        assert db.execute('SELECT attempts,unknown_retry_count FROM outbox').fetchone()[:] == (1,0)
    assert sender.calls == []
