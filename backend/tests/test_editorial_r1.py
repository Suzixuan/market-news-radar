"""Synthetic fixtures below exercise rules only; they are not real-news acceptance evidence."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from app.core.config import Settings, load_watchlist, load_relations
from app.models.news import NewsItem, normalized_title, merge_news_relations
from app.db.database import init_db, upsert_news_items
from app.services.editorial import EditorialService, evidence, validate_story
from app.services.ticker_news_relevance import TickerNewsRelevanceService

NOW=datetime(2026,9,18,20,tzinfo=timezone.utc)

def news(title, summary=None, symbols=None, id='synthetic-1', **kw):
    return NewsItem(id=id,provider='fixture',source='SYNTHETIC TEST ONLY',title=title,
        normalized_title=normalized_title(title),raw_text=summary,related_symbols=symbols or ['TSLA'],
        url='https://example.invalid/'+id,published_at_utc=kw.get('at',NOW),fetched_at_utc=NOW)

@pytest.fixture
def service():
    cfg=Settings(_env_file=None)
    return EditorialService(load_watchlist(cfg.config_dir),load_relations(cfg.config_dir))

def test_a_performance_comparison_not_target_subject(service):
    item=news('NIO falls in a month: is it time to sell?',
        'Nio shares fell 20% while Tesla climbed and an EV fund was flat.')
    assert service.relevance.classify(item,'TSLA').classification=='IRRELEVANT'
    result=service.build([item],NOW)
    assert not result['stories'] and result['articles'][item.id]['related_symbols']==['TSLA']

def test_b_target_own_new_development(service):
    item=news('A new vehicle production update','Tesla announced a new factory with annual capacity of 200,000 cars.')
    assert service.relevance.classify(item,'TSLA').classification=='DIRECT'
    assert service.build([item],NOW)['stories'][0]['relations'][0]['symbol']=='TSLA'

def test_c_specific_competition_not_nio_blacklist(service):
    item=news('NIO cuts sedan prices to compete with Tesla in China',
              'NIO cut sedan prices by 10% to compete with Tesla Model 3 in China.')
    result=service.build([item],NOW)
    assert any(r['symbol']=='TSLA' for r in result['stories'][0]['relations'])

@pytest.mark.parametrize('name',['NIO','Rivian','Unlisted Motors'])
def test_no_company_specific_blacklist(service,name):
    item=news(f'{name} shares fall 20%',f'{name} fell while Tesla climbed.')
    assert service.relevance.classify(item,'TSLA').classification!='DIRECT'

def test_raw_union_is_not_content_relation(service):
    a=news('Nvidia launches Blackwell',symbols=['NVDA'])
    b=a.model_copy(update={'related_symbols':['INTC']})
    merged=merge_news_relations(a,b)
    assert merged.related_symbols==['INTC','NVDA']
    assert [r['symbol'] for r in service.build([merged],NOW)['stories'][0]['relations']]==['NVDA']

def test_same_copy_channels_do_not_count_as_independent(service):
    a=news('Nvidia launches Blackwell',symbols=['NVDA'])
    b=a.model_copy(update={'id':'synthetic-2','provider':'another','url':'https://example.invalid/other','published_at_utc':NOW+timedelta(minutes=1)})
    result=service.build([a,b],NOW+timedelta(minutes=2))
    assert result['counts']['folded']==1
    story=result['stories'][0]
    assert story['article_groups'][0]['independent_confirmation_count'] is None
    assert story['published_at']==NOW.isoformat()
    assert story['story_id']==service.build([a],NOW)['stories'][0]['story_id']
    assert len(story['claims'])==1

def test_independent_events_same_ticker_kept(service):
    a=news('Tesla reports quarterly earnings')
    b=news('Tesla recalls vehicles after regulatory review',id='synthetic-2')
    assert len(service.build([a,b],NOW)['stories'])==2

@pytest.mark.parametrize('other',[
    'SpaceX signs $900M NASA crew contract',
    'SpaceX signs $946M ESA crew contract',
    'SpaceX signs $946M NASA satellite contract',
    'SpaceX denies $946M NASA crew contract',
    'SpaceX announces equity financing',
])
def test_distinct_contract_facts_not_merged(service,other):
    a=news('SpaceX signs $946M NASA crew contract',symbols=['SPCX'])
    b=news(other,symbols=['SPCX'],id='synthetic-2')
    assert len(service.build([a,b],NOW)['stories'])==2

def test_strong_contract_anchor_and_order_stability(service):
    a=news('SpaceX adds $946M NASA crew deal',symbols=['SPCX'])
    b=news('SpaceX lands NASA crew contract worth $946 million',symbols=['SPCX'],id='synthetic-2')
    c=news('SpaceX lands NASA crew contract worth $947 million',symbols=['SPCX'],id='synthetic-3')
    x=service.build([a,b,c],NOW);y=service.build([c,b,a],NOW)
    assert len(x['stories'])==2 and x==y
    assert sorted(len(s['article_ids']) for s in x['stories'])==[1,2]

def test_provider_only_netflix_excluded_without_deleting_raw(service):
    a=news('Netflix announces new series',symbols=['NVDA'])
    result=service.build([a],NOW)
    assert all(not any(r['symbol']=='NVDA' for r in s['relations']) for s in result['stories'])
    assert a.id in result['articles']

def test_peer_fall_not_causal_inference(service):
    a=news('Corning Tumbles on Equity Offering; Coherent Sinks, Lumentum Drops',symbols=['GLW','COHR','LITE'])
    s=service.build([a],NOW)['stories'][0]
    assert {r['symbol']:r['type'] for r in s['relations']}=={'GLW':'DIRECT','COHR':'RELATED','LITE':'RELATED'}
    assert s['quote_context'] is None and s['why_read'] is None

def test_no_incident_needed_and_no_causal_rewrite(service):
    s=service.build([news('Why Tesla shares fell despite new vehicle launches')],NOW)['stories'][0]
    assert s['kind']=='媒体解读' and s['updated_at'] is None
    assert s['headline']==s['claims'][0]['quote']

def test_cross_story_and_wrong_field_evidence_rejected(service):
    a=news('Tesla launches factory');b=news('Nvidia launches chip',id='synthetic-2')
    s=service.build([a],NOW)['stories'][0]
    s['claims'].append({'news_id':b.id,'field':'title','quote':b.title})
    with pytest.raises(ValueError):validate_story(s,{a.id:a,b.id:b})
    with pytest.raises(ValueError):evidence(a,'raw_text',a.title)

def test_late_old_article_not_new_event(service):
    a=news('Tesla launches factory',at=NOW-timedelta(days=2))
    assert not service.build([a],NOW)['stories']

def test_roundups_do_not_fill_eight(service):
    assert not service.build([news('10 stocks to buy now')],NOW)['stories']

def test_summary_selection_and_title_fallback(service):
    a=news('Tesla launches factory')
    b=news(a.title,'Tesla launched a factory with new production capacity.',id='synthetic-2')
    s=service.build([a,b],NOW)['stories'][0]
    assert s['representative_article_id']==b.id and s['claims'][1]['news_id']==b.id
    assert service.build([a],NOW)['stories'][0]['what_happened'] is None

def test_representative_prefers_subject_aligned_summary_over_longer_mismatch(service):
    title='Tesla launches a new vehicle production line'
    aligned=news(title,'Tesla launched a vehicle line with annual capacity of 200,000 cars.',id='aligned')
    mismatch=news(title,'NIO expanded battery swapping and discussed several unrelated market developments in a much longer provider summary.',id='mismatch')
    story=service.build([mismatch,aligned],NOW)['stories'][0]
    assert story['representative_article_id']=='aligned'
    assert story['what_happened']==aligned.raw_text

def test_title_summary_topic_mismatch_does_not_become_claim(service):
    item=news(
        "The ARK Trade Watch: Cathie Wood Cuts Crypto Exposure, Then Reverses Course On CoreWeave",
        "ARK sold more than 1.5 million shares of a Bitcoin ETF.",
        symbols=['CRWV'],id='ark-crwv-mismatch',
    )
    story=service.build([item],NOW)['stories'][0]
    assert story['representative_article_id']==item.id
    assert story['what_happened'] is None
    assert all(claim['field']=='title' for claim in story['claims'])

def test_content_revision_ignores_fetch_time_but_changes_with_content(service):
    item=news('Tesla launches factory','Tesla launched a new factory.',id='stable')
    initial=service.build([item],NOW)['version']
    later_fetch=item.model_copy(update={'fetched_at_utc':NOW+timedelta(minutes=3)})
    assert service.build([later_fetch],NOW+timedelta(seconds=10))['version']==initial
    changed=item.model_copy(update={'raw_text':'Tesla launched a revised factory plan.'})
    assert service.build([changed],NOW)['version']!=initial

def test_initial_selection_limit_is_six(service):
    rows=[news(f'Tesla launches factory {index}',id=f'limit-{index}') for index in range(8)]
    payload=service.build(rows,NOW)
    assert payload['initial_limit']==6
    assert payload['counts']['selected']==6

def test_fair_bounded_read_and_default_all_symbols(service,monkeypatch):
    calls=[]
    def read(path,*,symbol,since,until,limit):
        calls.append((symbol,limit))
        n=101 if symbol=='NVDA' else 3 if symbol=='INTC' else 0
        return [news(f'{symbol} launches chip {i}',symbols=[symbol],id=f'{symbol}-{i}') for i in range(min(n,limit))]
    monkeypatch.setattr('app.services.editorial.list_news_items_for_symbol_window',read)
    r=service.read(Path('unused'),NOW,100)
    assert r['truncated'] and r['per_symbol']['INTC']['processed']==3
    assert len(calls)==len(service.symbols) and 'INTC' in r['symbols']
    assert r['counts']['raw']==103

def test_preview_disabled_by_default():
    settings=Settings(_env_file=None)
    assert settings.editorial_preview_enabled is False
    assert settings.editorial_cache_ttl_seconds==30
    assert settings.jev_mode=='off'
    assert settings.jev_external_eval_allowed is False

def test_conflicting_same_headline_summary_not_collapsed(service):
    a=news('Tesla signs supply contract','Tesla signed a $900 million contract.')
    b=news(a.title,'Tesla signed a $950 million contract.',id='synthetic-2')
    assert service.build([a,b],NOW)['counts']['article_groups']==2

def test_missing_date_does_not_transitively_bridge_conflicting_years(service):
    a=news('SpaceX adds $946M NASA crew deal through 2030',symbols=['SPCX'])
    b=news('SpaceX wins $946M NASA crew contract',symbols=['SPCX'],id='synthetic-2')
    c=news('SpaceX signs $946M NASA crew contract through 2035',symbols=['SPCX'],id='synthetic-3')
    assert len(service.build([a,b,c],NOW)['stories'])==2

def test_short_ticker_word_is_not_editorial_evidence(service):
    assert service.relevance.content_evidence(news('Tesla stock could be higher now'),'BE') is None
    assert service.relevance.content_evidence(news('Tesla stock could be higher now'),'NOW') is None

def test_api_and_preview_share_frozen_projection(service):
    from app.api.editorial import create_preview_app
    app=create_preview_app(Path('unused'),NOW.isoformat())
    payload=service.build([news('Tesla launches factory')],NOW)
    payload.update(truncated=False,coverage_note='synthetic test only')
    app.state.editorial_payload=payload
    with TestClient(app) as client:
        response=client.get('/api/editorial')
        assert response.json()==payload
        assert payload['stories'][0]['headline'] in client.get('/dev/editorial').text
        app.state.settings.editorial_preview_enabled=False
        assert client.get('/api/editorial').status_code==404
        assert client.get('/dev/editorial').status_code==404

def test_untrusted_article_cannot_close_inline_script(service):
    from app.api.editorial import render_preview
    payload=service.build([news('Tesla launches </script><script>alert(1)</script>')],NOW)
    html=render_preview(payload)
    assert '</script><script>alert' not in html
    assert '\\u003c/script' in html

def test_contract_object_acronym_not_a_second_counterparty(service):
    a=news('SpaceX adds $946M NASA crew deal through 2030',symbols=['SPCX'])
    b=news('NASA awards SpaceX $946 million for 3 more crewed ISS flights',symbols=['SPCX'],id='synthetic-2')
    assert len(service.build([a,b],NOW)['stories'])==1

def test_market_wrap_ticker_roll_call_not_selection(service):
    a=news('Dow Drops Amid Elevated Yields — NVDA, TSLA, SPCX In Focus',
           'Major indexes declined as bond yields rose.',symbols=['NVDA','TSLA','SPCX'])
    assert not service.build([a],NOW)['stories']

def test_extracted_date_not_cut_at_month_abbreviation(service):
    a=news('SpaceX delays orbital flight', 'SpaceX had originally targeted Sept. 28 for the flight. Another update follows.',symbols=['SPCX'])
    assert service.build([a],NOW)['stories'][0]['what_happened']=='SpaceX had originally targeted Sept. 28 for the flight.'

def test_financing_groups_same_instrument_but_not_different_amount(service):
    a=news('CoreWeave prices $3.7 billion convertible notes offering','The notes mature in 2033.',symbols=['CRWV'])
    b=news('CoreWeave secures $3.7B with convertible debt deal','The notes carry interest and mature in 2033.',symbols=['CRWV'],id='synthetic-2')
    c=news('CoreWeave prices $3 billion convertible notes offering','The notes mature in 2033.',symbols=['CRWV'],id='synthetic-3')
    r=service.build([a,b,c],NOW)
    assert sorted(len(s['article_ids']) for s in r['stories'])==[1,2]

def test_excluded_mock_rows_cannot_hide_read_truncation(service,monkeypatch):
    def read(path,*,symbol,since,until,limit):
        return [news('Tesla launches factory',id=str(i)).model_copy(update={'provider':'mock'}) for i in range(limit)]
    monkeypatch.setattr('app.services.editorial.list_news_items_for_symbol_window',read)
    r=service.read(Path('unused'),NOW,1)
    assert r['truncated'] and not r['stories'] and r['counts']['raw']==0

def test_dynamic_api_invalidates_on_same_id_content_update(tmp_path):
    from app.api.editorial import create_preview_app
    db=tmp_path/'market.db'
    init_db(db)
    original=news(
        'Tesla launches factory','Tesla launched a new factory.',id='live-1',
        at=datetime.now(timezone.utc)-timedelta(minutes=1),
    )
    upsert_news_items(db,[original])
    app=create_preview_app(db)
    with TestClient(app) as client:
        first=client.get('/api/editorial')
        assert first.status_code==200
        first_body=first.json()
        assert first_body['refresh']['mode']=='dynamic_repository'
        assert first_body['initial_limit']==6
        changed=original.model_copy(update={
            'raw_text':'Tesla launched a revised factory plan with added capacity.',
            'fetched_at_utc':datetime.now(timezone.utc)+timedelta(seconds=1),
        })
        upsert_news_items(db,[changed])
        second_body=client.get('/api/editorial').json()
    assert second_body['articles']['live-1']['raw_text']==changed.raw_text
    assert second_body['editorial_revision']!=first_body['editorial_revision']

def test_dynamic_api_reuses_translation_overlay_for_same_content(tmp_path,monkeypatch):
    from app.api.editorial import create_preview_app
    calls=[]
    async def translate(payload,settings,cache_path):
        calls.append((payload['version'],cache_path))
        return {**payload,'translation':{'status':'ok','texts':{}}}
    monkeypatch.setattr('app.api.editorial.translate_editorial',translate)
    db=tmp_path/'market.db';init_db(db)
    upsert_news_items(db,[news(
        'Tesla launches factory','Tesla launched a new factory.',id='translation-1',
        at=datetime.now(timezone.utc)-timedelta(minutes=1),
    )])
    app=create_preview_app(db)
    with TestClient(app) as client:
        first=client.get('/api/editorial').json()
        second=client.get('/api/editorial').json()
    assert first['editorial_revision']==second['editorial_revision']
    assert len(calls)==1
    assert calls[0][1].name=='translation-cache.json'
