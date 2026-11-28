"""Synthetic role/stage counterexamples; real source replays are kept separately."""
import asyncio
from datetime import timedelta

from app.alerts.breaking_evidence import extract_event, actor_symbols
from app.alerts.novelty import compare_evidence
from app.providers.moomoo_news import MoomooSymbolNewsProvider
from test_breaking_evidence import article, CONTEXT, NOW, setup_worker
from app.db.database import upsert_news_items


def item(title,key='gov',minute=0):
    t=NOW+timedelta(minutes=minute)
    return article('',key=key,title=title).model_copy(update={'source':'Dow Jones','official_source':False,
        'url':'https://www.moomoo.com/news/post/1234567/example','published_at_utc':t,'fetched_at_utc':t,'persisted_at_utc':t})


def test_planned_removal_binds_company_and_ceo_without_claiming_actual_departure():
    i=item('Beacon Is Preparing to Oust CEO Morgan Lee')
    f=extract_event(i)
    assert f and f.kind=='executive_governance' and f.stage=='reported_removal_considered'
    assert f.actors==( ('issuer','Beacon'),('executive','Morgan Lee') )
    assert actor_symbols(f,CONTEXT)==['BETA']
    assert f.evidence_field=='title' and f.quote in i.title and '已经罢免' in f.headline


def test_same_governance_reprint_not_new_but_actual_removal_is_update():
    first=item('Beacon Is Preparing to Oust CEO Morgan Lee','first')
    second=item('Beacon board meeting wednesday to decide whether to oust CEO Morgan Lee - Source','second',1)
    r=compare_evidence(second,[first],context=CONTEXT,now=NOW+timedelta(hours=1),notified_ids={first.id})
    assert r.status=='duplicate'
    completed=item('Beacon has removed CEO Morgan Lee','done',2).model_copy(update={'official_source':True})
    assert extract_event(completed).stage=='removed'
    assert compare_evidence(completed,[first],context=CONTEXT,now=NOW+timedelta(hours=1),notified_ids={first.id}).status=='material_update'


def test_official_letter_binds_named_ceo_to_same_company_board_investigation():
    body=('Beacon founder and CEO Morgan Lee sent the following email to employees.\n'
          'Beacon\'s Board of Directors has initiated an independent investigation into CEO Morgan Lee.')
    i=article(body,title='A Message to Our Company').model_copy(update={'official_source':True})
    f=extract_event(i)
    assert f and f.stage=='board_investigation' and '不等于指控成立' in f.headline
    wrong=i.model_copy(update={'raw_text':body.replace("Beacon's Board","OtherCo's Board")})
    assert not (extract_event(wrong) and extract_event(wrong).kind=='executive_governance')
    supplier=i.model_copy(update={'raw_text':body.replace('into CEO Morgan Lee','into a supplier accounting error')})
    assert not (extract_event(supplier) and extract_event(supplier).kind=='executive_governance')


def test_personal_gossip_hypotheticals_reactions_and_quotes_not_board_actions():
    for title in ['Morgan Lee had an affair','Beacon CEO Morgan Lee celebrates a birthday',
                  'Should Beacon Oust CEO Morgan Lee?',
                  'If Beacon Is Preparing to Oust CEO Morgan Lee, shares could fall',
                  'OtherCo Shares Fall on News of Possible Beacon CEO Ouster',
                  'Beacon Is Preparing to Oust OtherCo CEO Morgan Lee',
                  'Beacon denied reports it is preparing to oust CEO Morgan Lee']:
        f=extract_event(item(title))
        assert not (f and f.eligible and f.kind=='executive_governance'),title


def test_governance_enters_original_outbox_with_ai_off_and_no_real_send(tmp_path):
    worker,store,sender,base=setup_worker(tmp_path);worker.event_evidence_enabled=True;worker.market_daily_limit=None
    worker.clock=lambda:NOW+timedelta(hours=1);store.establish_baseline([base])
    i=item('Beacon Is Preparing to Oust CEO Morgan Lee');upsert_news_items(worker.news_db_path,[i])
    assert asyncio.run(worker.process_item(i))
    with store.connect() as db:
        row=db.execute('select message_text from outbox').fetchone()
        assert '大白话' in row[0] and '潜在影响' in row[0] and 'Morgan Lee' in row[0]
    assert not sender.calls


def test_existing_person_mapping_extends_queries_but_never_supplies_subject_evidence():
    class Limiter:
        async def acquire(self):pass
    class Search:
        _ctx=object();last_search_raw_count=0
        def __init__(self):self.queries=[]
        async def search(self,q,limit):self.queries.append(q);return []
    p=MoomooSymbolNewsProvider(host='127.0.0.1',port=11111,companies={'BETA':'Beacon'},limiter=Limiter(),person_aliases={'BETA':['Morgan Lee']})
    s=Search();p.search_provider=s
    result=asyncio.run(p.fetch_symbols(['BETA'],since=NOW,until=NOW,max_items=20))
    assert s.queries==['BETA','Beacon','Morgan Lee','Beacon CEO'] and result==[]
