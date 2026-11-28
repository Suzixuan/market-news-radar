"""Offline synthetic identity/entry regressions; no real SEC or Telegram calls."""
import asyncio
from datetime import datetime,timedelta,timezone
from pathlib import Path

import httpx
import pytest

from app.alerts.decision import DecisionService
from app.alerts.policy import NotificationPolicy
from app.alerts.rules import UrgentRuleEngine
from app.core.config import WatchlistConfig,RelationsConfig,Settings
from app.providers.news_base import NewsProviderError
from app.providers.sec_edgar import SecEdgarNewsProvider
from app.services.provider_status import ROLE_NEWS_SEC

NOW=datetime(2026,11,11,12,tzinfo=timezone.utc)

def payload(*,cik=123,tickers=None,form='424B5',accession='0000000999-26-000001'):
    return dict(cik=cik,name='Beacon',tickers=['BETA'] if tickers is None else tickers,
        filings={'recent':dict(accessionNumber=[accession],form=[form],
            filingDate=['2026-11-10'],acceptanceDateTime=['2026-11-10T21:00:00Z'],
            primaryDocument=['original.htm'],items=[''])})

async def fetch(data):
    calls=[]
    def respond(request):
        calls.append(str(request.url))
        assert request.url.host=='data.sec.gov' and request.url.path=='/submissions/CIK0000000123.json'
        return httpx.Response(200,json=data)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider=SecEdgarNewsProvider(user_agent='Offline validation',ticker_cache={'BETA':123},
            client=client,max_retries=0,min_request_interval_seconds=0,clock=lambda:NOW)
        try:return await provider.fetch_symbols(['BETA'],since=NOW-timedelta(days=2),until=NOW,max_items=5),calls
        finally:await provider.close()

@pytest.mark.parametrize('form',['424B5','425','FWP'])
def test_agent_accession_is_accepted_under_verified_company_identity_and_stays_metadata(form):
    items,calls=asyncio.run(fetch(payload(form=form)))
    assert len(calls)==1 and len(items)==1
    item=items[0]
    assert '/data/123/000000099926000001/' in item.url
    assert item.provider_metadata['cik']=='0000000123'
    assert item.provider_metadata['accession_submitter_cik']=='0000000999'
    assert item.raw_text is None and item.provider_metadata['evidence_level']=='metadata_only'
    rules=UrgentRuleEngine(WatchlistConfig(groups={'test':['BETA']},symbol_details={'BETA':{'company':'Beacon'}}),RelationsConfig())
    assessment=rules.assess(item)
    assert assessment.is_candidate and not assessment.is_critical
    ai=DecisionService(adapter=None,enabled=False)
    assert asyncio.run(NotificationPolicy(rules=rules,ai=ai).evaluate(item)).decision.action=='REVIEW_PENDING'

@pytest.mark.parametrize('changes',[{'cik':999},{'tickers':['OTHER']},{'tickers':123}])
def test_wrong_submissions_issuer_or_ticker_is_still_rejected(changes):
    data=payload(**changes)
    with pytest.raises(NewsProviderError):asyncio.run(fetch(data))

def test_ordinary_ownership_form_does_not_become_material_event():
    items,calls=asyncio.run(fetch(payload(form='4')))
    assert items==[] and len(calls)==1

def test_headless_preserves_configured_cursor_and_default_source_switch(tmp_path):
    from app.alerts.headless import build_headless_sync
    settings=Settings(_env_file=None,database_path=tmp_path/'news.db',collector_state_path=tmp_path/'cursor.sqlite')
    service,_=build_headless_sync(settings)
    assert service.cursor_store.path==settings.collector_state_path
    assert ROLE_NEWS_SEC not in service.extra_providers
    enabled=settings.model_copy(update={'sec_edgar_enabled':True,'sec_contact_email':'offline@example.invalid'})
    service,_=build_headless_sync(enabled)
    assert isinstance(service.extra_providers[ROLE_NEWS_SEC],SecEdgarNewsProvider)
    successful=NOW-timedelta(hours=2)
    service.cursor_store.record(ROLE_NEWS_SEC,'QCOM',attempted_at=successful,successful_until=successful)
    service.cursor_store.record(ROLE_NEWS_SEC,'QCOM',attempted_at=NOW,successful_until=None)
    restarted,_=build_headless_sync(enabled)
    assert restarted._cursor_success[(ROLE_NEWS_SEC,'QCOM')]==successful
    assert restarted._cursor_attempt[(ROLE_NEWS_SEC,'QCOM')]==NOW
    assert restarted._primary_synced_until is None  # SEC success cannot advance another source.

def test_cloud_entry_wires_existing_sec_only_when_enabled(tmp_path,monkeypatch):
    import app.main as main
    captured=[]
    class StopBeforeStarting(Exception):pass
    class CaptureSync:
        def __init__(self,**kwargs):captured.append(kwargs);raise StopBeforeStarting
    monkeypatch.setattr(main,'WatchlistNewsSyncService',CaptureSync)
    for enabled in (False,True):
        settings=Settings(_env_file=None,database_path=tmp_path/f'news-{enabled}.db',log_dir=tmp_path/'logs',
            collector_state_path=tmp_path/'cursor.sqlite',sec_edgar_enabled=enabled,sec_contact_email='offline@example.invalid')
        app=main.create_app(settings)
        async def assemble():
            async with app.router.lifespan_context(app):pass
        with pytest.raises(StopBeforeStarting):asyncio.run(assemble())
        extras=captured[-1]['extra_providers']
        assert (ROLE_NEWS_SEC in extras)==enabled
        assert captured[-1]['cursor_store'].path==settings.collector_state_path


def test_sec_restart_latest_items_do_not_wait_for_old_cursor_backfill(tmp_path):
    from app.core.config import NewsConfig
    from app.db.database import init_db,list_news_items
    from app.providers.news_base import SymbolNewsProvider
    from app.services.news_cursor_store import NewsCursorStore
    from app.services.provider_status import ProviderStatusRegistry
    from app.services.watchlist_sync import WatchlistNewsSyncService
    items,_=asyncio.run(fetch(payload()))
    latest=items[0]
    async def scenario():
        release=asyncio.Event();history_started=asyncio.Event();clock=[NOW];calls=[]
        class CachedProvider(SymbolNewsProvider):
            name='sec_edgar';configured=True
            async def connect(self):pass
            async def close(self):pass
            async def fetch_symbols(self,symbols,*,since,until,max_items):
                calls.append((since,until))
                if until<NOW-timedelta(days=1):
                    history_started.set();await release.wait()
                    raise NewsProviderError('offline history failure')
                return [item for item in (latest,new) if since<=item.published_at_utc<=until]
        new=latest.model_copy(update={'id':'new-after-restart','published_at_utc':NOW+timedelta(minutes=1),
                                     'fetched_at_utc':NOW+timedelta(minutes=1),
                                     'url':'https://www.sec.gov/Archives/edgar/data/123/000000099926000002/new.htm',
                                     'title':'SEC 8-K filing (items 5.02)', 'normalized_title':'sec 8k filing items502'})
        db=tmp_path/'news.db';init_db(db)
        cursor=NewsCursorStore(tmp_path/'cursor.sqlite');cursor.initialize()
        old=NOW-timedelta(days=5)
        cursor.record(ROLE_NEWS_SEC,'BETA',attempted_at=old,successful_until=old)
        registry=ProviderStatusRegistry();registry.register(ROLE_NEWS_SEC,'sec_edgar',selected=True,configured=True,stale_after_seconds=120)
        service=WatchlistNewsSyncService(config=NewsConfig(watchlist_sync_enabled=True),mode='cloud',
            primary=None,supplement=None,extra_providers={ROLE_NEWS_SEC:CachedProvider()},watchlist_symbols=['BETA'],
            db_path=db,registry=registry,cursor_store=cursor,clock=lambda:clock[0],sleeper=lambda _:asyncio.sleep(0))
        try:
            await service.sync_once(force_symbols=['BETA'])
            await asyncio.wait_for(history_started.wait(),timeout=1)
            assert calls[0][1]==NOW and history_started.is_set()
            assert any(x.id==latest.id for x in list_news_items(db,limit=10))
            assert service._cursor_success[(ROLE_NEWS_SEC,'BETA')]==old
            clock[0]=NOW+timedelta(minutes=3)
            await service.sync_once(force_symbols=['BETA'])
            assert any(x.id==new.id for x in list_news_items(db,limit=10))
            assert service._cursor_success[(ROLE_NEWS_SEC,'BETA')]==old
        finally:
            release.set();await service.stop()
    asyncio.run(scenario())
