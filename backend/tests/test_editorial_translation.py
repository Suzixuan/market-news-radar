"""Synthetic display-translation tests; no external translation calls."""
import asyncio
import copy
import json
from app.api.translate import TranslateTitlesOut
from app.core.config import Settings
from app.services import editorial_translation as module
from app.api.editorial import render_preview


def payload():
    return {'articles':{'a':{'title':'Tesla launches a factory'}},
            'stories':[{'headline':'Tesla launches a factory','what_happened':'Tesla announced new production capacity.',
                        'story_id':'s1','claims':[{'news_id':'a','field':'title','quote':'Tesla launches a factory'}]}]}


def test_chinese_overlay_retains_original_evidence_and_caches(monkeypatch,tmp_path):
    calls=[]
    async def fake(batch,settings):
        calls.append(batch.texts)
        return TranslateTitlesOut(status='ok',translations=['中文译文 '+s for s in batch.texts])
    monkeypatch.setattr(module,'translate_texts',fake)
    original=payload();before=copy.deepcopy(original)
    cache=tmp_path/'cache.json'
    output=asyncio.run(module.translate_editorial(original,Settings(_env_file=None),cache))
    assert original==before and output['stories']==before['stories']
    assert output['translation']['status']=='ok' and output['translation']['total']==2
    assert len(calls)==1 and len(calls[0])==2
    asyncio.run(module.translate_editorial(original,Settings(_env_file=None),cache))
    assert len(calls)==1
    assert '中文译文' in render_preview(output)


def test_long_excerpts_respect_existing_request_bounds(monkeypatch):
    sizes=[]
    async def fake(batch,settings):
        sizes.append([len(t) for t in batch.texts])
        return TranslateTitlesOut(status='ok',translations=['中文译文' for t in batch.texts])
    monkeypatch.setattr(module,'translate_texts',fake)
    p=payload();p['stories'][0]['what_happened']='capacity expansion ' * 110
    result=asyncio.run(module.translate_editorial(p,Settings(_env_file=None)))
    assert result['translation']['status']=='ok'
    assert all(max(s)<=500 and sum(s)<=20000 and len(s)<=40 for s in sizes)


def test_unconfigured_translation_is_explicit_not_fake_chinese(monkeypatch):
    calls=[]
    async def fake(batch,settings):
        calls.append(1)
        return TranslateTitlesOut(status='unconfigured',translations=[None]*len(batch.texts))
    monkeypatch.setattr(module,'translate_texts',fake)
    p=payload()
    out=asyncio.run(module.translate_editorial(p,Settings(_env_file=None)))
    assert out['translation']['status']=='unconfigured' and out['translation']['translated']==0
    assert out['stories']==p['stories'] and len(calls)==1


def test_frozen_translations_need_no_credentials_or_network(monkeypatch):
    async def fail(*args):raise AssertionError('Frozen page must remain offline')
    monkeypatch.setattr(module,'translate_texts',fail)
    p=payload();p['translation']={'status':'ok','texts':{'Tesla launches a factory':'特斯拉新工厂投产'}}
    assert asyncio.run(module.translate_editorial(p,Settings(_env_file=None))) is p


def test_provider_returning_english_not_marked_translated(monkeypatch):
    async def fake(batch,settings):return TranslateTitlesOut(status='ok',translations=batch.texts)
    monkeypatch.setattr(module,'translate_texts',fake)
    result=asyncio.run(module.translate_editorial(payload(),Settings(_env_file=None)))
    assert result['translation']['status']=='degraded' and not result['translation']['texts']
