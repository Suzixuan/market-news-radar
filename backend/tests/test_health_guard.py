from datetime import datetime,timedelta,timezone
from app.alerts.health_guard import plan

NOW=datetime(2026,11,10,tzinfo=timezone.utc)
def problem(key='worker',since=None):
    return dict(issues=[dict(key=key,detail='新闻判断进程心跳超时。',timeout=180,since=since)],sources=[])
def healthy():return dict(issues=[],sources=[])
def ready():return dict(last_check=(NOW-timedelta(seconds=60)).isoformat(),grace_until=(NOW-timedelta(seconds=1)).isoformat())

def test_fault_timeout_dedup_reminder_and_one_recovery():
    state=ready();snapshot=problem(since=(NOW-timedelta(seconds=240)).isoformat())
    text=plan(state,snapshot,NOW)
    assert '故障提醒' in text and '判断进程最后心跳' in text and '最后正常时点' not in text
    state['delivery']='sent'
    assert plan(state,snapshot,NOW+timedelta(seconds=60)) is None
    assert plan(state,healthy(),NOW+timedelta(seconds=120)) is None
    for second in [180,240,300]:
        assert plan(state,healthy(),NOW+timedelta(seconds=second)) is None
    assert '处理恢复' in plan(state,healthy(),NOW+timedelta(seconds=360))
    assert plan(state,healthy(),NOW+timedelta(seconds=420)) is None

def test_startup_and_sleep_resume_do_not_report_old_heartbeat_immediately():
    state={};snapshot=problem(since=(NOW-timedelta(hours=4)).isoformat())
    assert plan(state,snapshot,NOW) is None
    assert plan(state,snapshot,NOW+timedelta(seconds=60)) is None
    assert plan(state,snapshot,NOW+timedelta(seconds=120)) is None
    assert plan(state,snapshot,NOW+timedelta(seconds=180))
    assert plan(state,snapshot,NOW+timedelta(hours=4)) is None

def test_unknown_is_not_automatically_retried():
    state=ready();snapshot=problem(since=(NOW-timedelta(seconds=240)).isoformat())
    assert plan(state,snapshot,NOW)
    assert state['delivery']=='delivery_unknown'
    for minute in range(1,40):
        assert plan(state,snapshot,NOW+timedelta(minutes=minute)) is None

def test_quiet_successful_sources_are_not_faults():
    state=ready()
    for minute in range(30):
        # A fresh successful source query may return zero articles.
        snapshot=dict(issues=[dict(key='all_sources',detail='来源',timeout=600,since=(NOW+timedelta(minutes=minute)).isoformat())],sources=[])
        assert plan(state,snapshot,NOW+timedelta(minutes=minute)) is None

def test_api_failure_has_to_persist_before_notification():
    state=ready()
    for second in [0,60,120]:
        assert plan(state,problem('collector'),NOW+timedelta(seconds=second)) is None
    assert plan(state,problem('collector'),NOW+timedelta(seconds=180))

def test_new_delivery_unknown_alert_is_one_event_and_never_fake_recovery():
    state=ready();sample=healthy()
    sample['delivery_failures']=[dict(id='new-unknown',status='delivery_unknown')]
    text=plan(state,sample,NOW)
    assert '投递异常' in text and '不能认定手机一定未收到' in text
    state['delivery']='sent'
    for minute in range(1,35):
        assert plan(state,sample,NOW+timedelta(minutes=minute)) is None

def test_collector_distinguishes_new_versions_pending_review_and_old_unknown(tmp_path,monkeypatch):
    import json,sqlite3,io
    from app.alerts.health_guard import collect
    market=tmp_path/'market.db';state=tmp_path/'state.db'
    with sqlite3.connect(market) as db:
        db.execute('CREATE TABLE news_items(id TEXT,persisted_at_utc TEXT,content_version TEXT,fetched_at_utc TEXT)')
        db.execute('INSERT INTO news_items VALUES(?,?,?,?)',('updated',(NOW-timedelta(days=2)).isoformat(),'new',NOW.isoformat()))
        db.execute('INSERT INTO news_items VALUES(?,?,?,?)',('reviewed',NOW.isoformat(),'v1',NOW.isoformat()))
    with sqlite3.connect(state) as db:
        db.execute('CREATE TABLE worker_meta(key TEXT,value TEXT)')
        db.execute('INSERT INTO worker_meta VALUES(?,?)',('last_heartbeat_at_utc',NOW.isoformat()))
        db.execute('CREATE TABLE article_state(article_id TEXT,content_version TEXT)')
        db.executemany('INSERT INTO article_state VALUES(?,?)',[('updated','old'),('reviewed','v1')])
        db.execute('CREATE TABLE outbox(id TEXT,channel TEXT,status TEXT,created_at_utc TEXT,attempted_at_utc TEXT)')
        db.execute('INSERT INTO outbox VALUES(?,?,?,?,?)',('old','telegram','delivery_unknown',(NOW-timedelta(days=1)).isoformat(),(NOW-timedelta(days=1)).isoformat()))
    def response(url,**kwargs):
        value={'version':'fixture'} if url.endswith('/health') else {'providers':[dict(role='flash',provider='wallstreetcn',selected=True,configured=True,status='degraded',last_success_at_utc=NOW.isoformat(),counters={'fetched':0})]}
        return io.BytesIO(json.dumps(value).encode())
    monkeypatch.setattr('urllib.request.urlopen',response)
    snapshot=collect(dict(market_db=str(market),state_db=str(state),guard_enabled_since=(NOW-timedelta(minutes=1)).isoformat()))
    assert snapshot['pending_news']==[dict(id='updated',version='new')]
    assert snapshot['confirmed_news']==['reviewed']
    assert not snapshot['delivery_failures']
    assert plan(ready(),snapshot,NOW) is None
    # The affected item must remain observable after leaving the latest-500 window.
    with sqlite3.connect(market) as db, sqlite3.connect(state) as alerts:
        for index in range(501):
            key='later-'+str(index)
            db.execute('INSERT INTO news_items VALUES(?,?,?,?)',(key,NOW.isoformat(),'v1',(NOW+timedelta(seconds=1)).isoformat()))
            alerts.execute('INSERT INTO article_state VALUES(?,?)',(key,'v1'))
    tracked=collect(dict(market_db=str(market),state_db=str(state),guard_tracked_versions={'updated':'new'}))
    assert dict(id='updated',version='new') in tracked['pending_news']
    assert 'updated' not in tracked['confirmed_news']

def test_fault_and_recovery_use_original_sender_once_without_real_network(tmp_path,monkeypatch):
    import asyncio,importlib.util,json
    from pathlib import Path
    from types import SimpleNamespace
    import httpx
    from pydantic import SecretStr
    import app.alerts.health_guard as guard
    import app.alerts.telegram as telegram
    import app.core.config as configuration
    root=Path(__file__).resolve().parents[2]
    spec=importlib.util.spec_from_file_location('guard_runner',root/'scripts/run-news-health-guard.py')
    runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)
    now=datetime.now(timezone.utc)
    cfg=tmp_path/'guard.json';deployment=tmp_path/'deployment.json';env=tmp_path/'private.env'
    env.write_text('',encoding='utf-8')
    deployment.write_text(json.dumps(dict(environment_file=str(env))),encoding='utf-8')
    cfg.write_text(json.dumps(dict(enabled=True,enabled_since=now.isoformat(),backend_path=str(root/'backend'),deployment_config=str(deployment))),encoding='utf-8')
    (tmp_path/'state.json').write_text(json.dumps(dict(last_check=(now-timedelta(seconds=60)).isoformat(),grace_until=(now-timedelta(seconds=1)).isoformat())),encoding='utf-8')
    current=[problem(since=(now-timedelta(minutes=5)).isoformat())]
    monkeypatch.setattr(guard,'collect',lambda _:current[0])
    monkeypatch.setattr(configuration,'Settings',lambda:SimpleNamespace(telegram_bot_token=SecretStr('123456:OFFLINE_TEST'),telegram_chat_id='1'))
    requests=[]
    def receive(request):
        text=json.loads(request.content)['text'];requests.append(text)
        return httpx.Response(200,json={'ok':True,'result':{'message_id':len(requests),'chat':{'id':1}}})
    original=telegram.TelegramSender
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
            monkeypatch.setattr(telegram,'TelegramSender',lambda token,chat,**kwargs:original(token,chat,client=client))
            args=SimpleNamespace(config=cfg,send=True)
            await runner.run(args);await runner.run(args)
            current[0]=healthy()
            for _ in range(6):
                await runner.run(args)
    asyncio.run(run())
    assert len(requests)==2 and '故障提醒' in requests[0] and '处理恢复' in requests[1]
    assert all(len(text)<3800 for text in requests)


def test_same_version_must_actually_stall_not_inherit_old_transport_time():
    state=ready()
    for minute in range(12):
        snapshot=dict(issues=[],pending_news=[dict(id='wire',version=str(minute//2))],confirmed_news=[])
        assert plan(state,snapshot,NOW+timedelta(minutes=minute)) is None


def test_recovery_tracks_the_actual_incident_items_and_cooldown_survives_recovery():
    state=ready()
    pending=dict(issues=[],pending_news=[dict(id='wire',version='v1')],confirmed_news=[])
    for second in [0,60,120]:
        assert plan(state,pending,NOW+timedelta(seconds=second)) is None
    alert=plan(state,pending,NOW+timedelta(seconds=180))
    assert '新闻处理延迟' in alert and '最后正常时点' not in alert
    state['delivery']='sent'
    # A new content revision is not evidence that the affected article recovered.
    revised=dict(issues=[],pending_news=[dict(id='wire',version='v2')],confirmed_news=[])
    for second in [240,300]:
        assert plan(state,revised,NOW+timedelta(seconds=second)) is None
    complete=dict(issues=[],pending_news=[],confirmed_news=['wire'])
    for second in [360,420,480,540]:
        assert plan(state,complete,NOW+timedelta(seconds=second)) is None
    assert '1条新闻已确认完成' in plan(state,complete,NOW+timedelta(seconds=600))
    state['delivery']='sent'
    # A brief new episode does not restart the same alarm stream every few minutes.
    for second in [660,720,780,840]:
        assert plan(state,pending,NOW+timedelta(seconds=second)) is None


def test_intermittent_api_errors_cannot_count_as_consecutive_healthy_recovery():
    state=ready()
    for second in [0,60,120]:
        assert plan(state,problem('collector'),NOW+timedelta(seconds=second)) is None
    assert plan(state,problem('collector'),NOW+timedelta(seconds=180))
    state['delivery']='sent'
    for minute in range(4,16):
        snapshot=healthy() if minute%2==0 else problem('collector')
        assert plan(state,snapshot,NOW+timedelta(minutes=minute)) is None
