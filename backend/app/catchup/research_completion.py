"""Targeted research completion; derived records only, never a live delivery path."""
from __future__ import annotations

from copy import deepcopy
import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

from app.catchup.pilot import ResearchAdapter
from app.catchup.pilot_sources import SourceClient
from app.alerts.shadow_budget import Budget
from app.catchup.editorial import check_claim_scope, INTERNAL


def aware(value):
    result=datetime.fromisoformat(str(value).replace('Z','+00:00'))
    if result.tzinfo is None:raise ValueError('timestamp_requires_timezone')
    return result.astimezone(timezone.utc)


def identity(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def plan_research(story, first_assessment, gaps, *, event_type, lessons=()):
    """First judgment: value, at most two gaps, bounded source suggestions."""
    if not 1<=len(gaps)<=2 or len({g['id'] for g in gaps})!=len(gaps):
        raise ValueError('one_or_two_distinct_key_gaps_required')
    applied=[x for x in lessons if event_type in x.get('match_event_types',[])]
    return {'story_id':story['story_id'],'research_id':'completion:'+identity([story,first_assessment,gaps])[:24],
        'event_type':event_type,'initial_value':first_assessment,'gaps':deepcopy(gaps),
        'source_urls':list(dict.fromkeys(url for g in gaps for url in g.get('source_urls',[])))[:2],
        'applied_experience_ids':[x['experience_id'] for x in applied],
        'next_time_checks':[x['next_time_check'] for x in applied],
        'history_input_sha256':identity(story),'historical_sources':deepcopy(story.get('sources',[]))}


def source_as_of(source, cutoff):
    """Publication is never a substitute for the machine's knowledge time."""
    stamp=source.get('known_at') or source.get('retrieved_at') or source.get('fetched_at')
    return bool(stamp and aware(stamp)<=aware(cutoff))


def question_passages(source, gaps, *, max_chars=6000):
    """Model projection only: preserve full originals and exact character offsets."""
    text=source['text']
    if len(text)<=max_chars:return {**source,'passage_ranges':[[0,len(text)]],'text':text}
    terms=[]
    for gap in gaps:
        terms.extend(gap.get('search_terms',[]))
        for field in gap['required_fields']:
            terms.append(field.replace('_',' '))
            terms.extend(w for w in field.split('_') if len(w)>3)
    terms=list(dict.fromkeys(terms+['three months ended','net income','publication date']))
    spans=[]
    def add(lo,hi):
        if any(a<=lo and hi<=b for a,b in spans):return
        if sum(b-a for a,b in spans)+(hi-lo)<=max_chars:spans.append((lo,hi))
    # Each question gets a chance before generic page headers take the allowance.
    for term in terms:
        match=re.search(re.escape(term),text,re.I)
        if match:add(max(0,match.start()-350),min(len(text),match.end()+550))
    add(0,min(700,len(text)))
    if not spans:spans=[(0,max_chars)]
    spans=sorted(spans)
    return {**source,'text':'\n[...source gap...]\n'.join(text[a:b] for a,b in spans),
            'passage_ranges':[list(s) for s in spans],'full_text_sha256':hashlib.sha256(text.encode()).hexdigest(),
            'selection_basis':'completion_questions_not_proof_of_absence'}


def completeness(plan, sources, answers, *, reviewed_at, origin='cache'):
    by_id={s['id']:s for s in sources};accepted={};rejected=[]
    requirements={g['id']:g for g in plan['gaps']}
    for answer in answers:
        gap=requirements.get(answer.get('gap_id'));source=by_id.get(answer.get('source_id'))
        reason=None
        if not gap or not source:reason='unbound_gap_or_source'
        elif (source.get('origin')=='mock') != (origin=='mock'):reason='mock_and_real_source_origin_mismatch'
        elif not answer.get('quote') or answer['quote'] not in source.get('text',''):reason='non_contiguous_source_quote'
        elif source.get('source_kind') not in gap.get('allowed_source_types',['official','regulator']):reason='required_source_type_missing'
        elif source.get('origin')=='task_brief' or source.get('status')!=200 or source.get('error'):reason='not_obtained_primary_original'
        elif not source.get('retrieved_at') and not source.get('fetched_at'):reason='missing_actual_retrieval_time'
        elif not source_as_of(source,reviewed_at):reason='future_source_for_review_cutoff'
        elif source.get('known_at') and aware(source['known_at'])<aware(source.get('retrieved_at') or source['fetched_at']):reason='backdated_source_knowledge'
        elif not isinstance(answer.get('fields'),dict) or not answer['fields'] or not set(answer['fields'])<=set(gap['required_fields']):reason='invalid_answer_fields'
        elif any(not value for value in answer['fields'].values()):reason='empty_answer_field'
        if reason:rejected.append({'answer':answer,'reason':reason});continue
        # Field values must themselves appear in the cited span, not just nearby prose.
        values=[v for value in answer['fields'].values() for v in (value if isinstance(value,list) else [value])]
        if any(str(v) not in answer['quote'] for v in values):
            rejected.append({'answer':answer,'reason':'answer_value_not_in_quote'});continue
        accepted.setdefault(answer['gap_id'],[]).append(answer)
    conflicts=[]
    for gid,group in accepted.items():
        for field in requirements[gid]['required_fields']:
            values={identity(a['fields'][field]) for a in group if field in a['fields']}
            if len(values)>1:conflicts.append({'gap_id':gid,'field':field,'reason':'conflicting_bound_primary_answers'})
    disputed={c['gap_id'] for c in conflicts}
    resolved=[g['id'] for g in plan['gaps'] if g['id'] not in disputed and set(g['required_fields'])<=
              {key for a in accepted.get(g['id'],[]) for key in a['fields']}]
    unresolved=[g for g in plan['gaps'] if g['id'] not in resolved]
    return {'status':'COMPLETE' if not unresolved else 'NEEDS_PRIMARY_RESEARCH',
        'resolved_gap_ids':resolved,'answers':[a for group in accepted.values() for a in group],'rejected_answers':rejected,'conflicts':conflicts,
        'remaining_gaps':unresolved,'decisive_question':unresolved[0]['question'] if unresolved else None,
        'origin':origin,'eligible_for_live_send':False}


class CompletionAdapter(ResearchAdapter):
    """Reuse the existing research endpoint/schema; add source-bound gap answers."""
    def __init__(self,**kwargs):
        super().__init__(task='research',**kwargs)

    def body(self,payload):
        body=super().body(payload)
        body['messages'][0]['content']+='\n这是补查后的第二次判断。逐个回答completion_gaps，额外返回gap_answers:[{gap_id,source_id,quote,fields:{要求的字段:原文值}}]、event_stage、phone_text（90至180个汉字，事实→影响及判断→最多一个决定性观察点）。字段值必须逐字出现在连续quote中。资料未含城市不等于官方未列城市。旧公告今日读到不等于今日发生。最多一个decisive_question；不得编造答案。'
        return body


class BudgetedSecondPass:
    """A new E3 ledger, using existing settlement including failed/unknown usage."""
    def __init__(self,root,api_key,budget,authority):
        self.root,self.key,self.budget,self.authority=Path(root),api_key,budget,authority
        self.attempted=False;self.last_receipt=None
        if not isinstance(budget,Budget) or budget.path.parent.resolve()!=self.root.resolve():
            raise ValueError('new_E3_budget_root_required')
        if not authority.get('research_root') or Path(authority['research_root']).resolve()!=self.root.resolve():
            raise ValueError('E3_authorization_root_mismatch')
        if not (budget.config.enabled and budget.config.authorized):raise PermissionError('E3_budget_not_active')
        if budget.config.max_calls>12 or budget.config.max_budget_cny>Decimal('1'):
            raise ValueError('E3_budget_limit_exceeded')

    def check_remaining(self):
        if self.budget.frozen_reason:raise PermissionError('billing_frozen_stop_all')
        source_ledger=self.root/'source_http_ledger.sqlite'
        if source_ledger.exists():
            with sqlite3.connect(source_ledger.resolve().as_uri()+'?mode=ro',uri=True) as db:
                source_calls=db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0]
            if source_calls>=min(20,self.authority.get('new_source_request_total_cap',20)):
                raise PermissionError('source_cap_stop_all')
        with self.budget._connect() as db:
            calls,spent=db.execute('SELECT COUNT(*),COALESCE(SUM(COALESCE(settled_microcny,0)+COALESCE(reserved_microcny,0)),0) FROM requests').fetchone()
        if calls>=self.budget.config.max_calls or Decimal(spent)/1000000>=self.budget.config.max_budget_cny:
            raise PermissionError('AI_or_cost_cap_stop_all')

    async def __call__(self,payload):
        self.attempted=False;self.last_receipt=None
        current=datetime.now(timezone.utc)
        if not _active(self.authority,current.isoformat()) or not self.authority.get('paid_AI_authorized'):
            raise PermissionError('new_F2_AI_authorization_required')
        self.check_remaining()
        adapter=CompletionAdapter(api_key=self.key,model='deepseek-flash',raw_path=self.root/'model_raw'/'not_written.json')
        model_payload=deepcopy(payload)
        keys=('id','story_id','url','source_kind','status','error','published_at','published_candidates','known_at','retrieved_at','origin','text')
        for limit in (6500,4500,3000,1500):
            model_payload['sources']=[question_passages({k:s[k] for k in keys if k in s},payload['completion_gaps'],max_chars=limit) for s in payload['sources']]
            encoded=json.dumps(adapter.body(model_payload),ensure_ascii=False).encode()
            if len(encoded)<=24000:break
        else:raise ValueError('bound_primary_passages_exceed_input_cap')
        key=hashlib.sha256(encoded).hexdigest();reserved=False;result=None
        raw_path=self.root/'model_raw'/f'{key}.json'
        if self.budget.audit(key) or raw_path.exists():raise ValueError('already_attempted_no_automatic_retry')
        adapter.raw_path=raw_path
        input_path=self.root/'model_inputs'/f'{key}.json';input_path.parent.mkdir(parents=True,exist_ok=True)
        if input_path.exists():raise ValueError('saved_request_input_exists_no_automatic_retry')
        input_path.write_bytes(encoded)
        def before(request_id,article,_):
            nonlocal reserved
            if not _active(self.authority,datetime.now(timezone.utc).isoformat()):raise PermissionError('F2_expired')
            self.budget.reserve(request_id,article,'research_completion','E3',math.ceil((len(encoded)+2048)*1.25),1500,datetime.now(timezone.utc))
            reserved=True;self.attempted=True
        adapter.before_request=before
        try:
            result=dict(await asyncio.wait_for(adapter.evaluate_news(model_payload),timeout=48))
        finally:
            if reserved:
                usage=adapter.last_audit.get('usage')
                if usage:self.budget.settle(key,usage,'success' if result else 'failed',adapter.last_audit.get('provider_request_id'),datetime.now(timezone.utc))
                else:self.budget.fail(key,'unknown_billing_stop')
                self.last_receipt=self.budget.audit(key)
        if self.budget.frozen_reason:raise RuntimeError('unknown_or_exceeded_billing_stop')
        return {**result,'usage_receipt':self.budget.audit(key)}


def _active(auth, now):
    if not (auth.get('scope')=='MNR_E3_F2' and auth.get('authorized') is True and auth.get('enabled') is True):return False
    return aware(auth['start_utc'])<=aware(now)<aware(auth['end_utc'])


async def complete_research(plan, cached_sources, *, reviewed_at, authority=None,
                            source_client=None, second_judge=None, mock=False):
    """Only cache is used by default; F2 callers own a NEW Budget and authorization."""
    auth=authority or {};attempts=[];sources=[]
    allowed=plan['source_urls']
    for url in allowed:
        matches=[s for s in cached_sources if s.get('url')==url and s.get('status')==200 and s.get('text') and not s.get('error')]
        if matches:
            sources.extend(deepcopy(matches));attempts.append({'url':url,'action':'cache_read','new_HTTP':0});continue
        if mock:
            if not getattr(source_client,'mock_only',False):raise ValueError('mock_requires_local_fake_source')
            try:row=source_client.fetch(url)
            except PermissionError:raise
            except (ValueError,OSError) as error:row={'url':url,'status':None,'text':'','error':type(error).__name__}
            request_delta=0
        elif not _active(auth,reviewed_at):
            attempts.append({'url':url,'action':'NOT_ATTEMPTED_AUTHORIZATION_REQUIRED','new_HTTP':0});continue
        else:
            if not isinstance(source_client,SourceClient) or source_client.cap>20:
                raise ValueError('reuse_bounded_SourceClient_required')
            if (not auth.get('research_root') or source_client.root!=Path(auth['research_root']).resolve()
                or any(source_client.authorization.get(k)!=auth.get(k) for k in ('scope','start_utc','end_utc','new_source_request_total_cap'))):
                raise ValueError('new_E3_source_root_and_authorization_required')
            if url not in auth.get('allowed_urls',[]):raise ValueError('source_URL_not_explicitly_approved')
            if isinstance(second_judge,BudgetedSecondPass):second_judge.check_remaining()
            if 'sec.gov/' in url and '@' not in auth.get('sec_user_agent',''):
                attempts.append({'url':url,'action':'SEC_CONTACT_UA_REQUIRED','new_HTTP':0});continue
            # Redirects are not followed here. A next URL consumes a separate approved slot.
            before_requests=source_client.stats()['http_attempts']
            try:row=source_client.fetch(url,user_agent=auth.get('sec_user_agent') if 'sec.gov/' in url else None)
            except PermissionError:raise
            except (ValueError,OSError) as error:row={'url':url,'status':None,'text':'','error':type(error).__name__}
            request_delta=source_client.stats()['http_attempts']-before_requests
        acquired={**row,'id':identity([url,row.get('fetched_at')])[:24],
                  'source_kind':'official' if mock or urlsplit(url).hostname in auth.get('primary_hosts',[]) else 'media','retrieved_at':row.get('fetched_at'),
                  'known_at':row.get('fetched_at'),'known_at_quality':'actual_local_retrieval',
                  'origin':'mock' if mock else 'new_primary_request'}
        attempts.append({'url':url,'action':'mock_fetch' if mock else 'bounded_primary_request',
                         'status':row.get('status'),'error':row.get('error'),'new_HTTP':request_delta})
        sources.append(acquired)
    payload={'article':{'id':plan['research_id']},'sources':sources,'prior_context':plan['initial_value'],
             'completion_gaps':plan['gaps'],'retrieval_experience':plan['next_time_checks'],
             'reviewed_at':reviewed_at,'historical_input_sha256':plan['history_input_sha256']}
    model_result=None;model_failure=None;judge_invoked=False
    usable=[s for s in sources if s.get('status')==200 and s.get('text') and not s.get('error')]
    if usable and second_judge is not None:
        if mock:
            if not getattr(second_judge,'mock_only',False):raise ValueError('mock_requires_local_fake_AI')
        elif not _active(auth,reviewed_at) or not auth.get('paid_AI_authorized'):
            raise PermissionError('new_F2_AI_authorization_required')
        elif not isinstance(second_judge,BudgetedSecondPass):
            raise ValueError('new_E3_budgeted_second_pass_required')
        elif source_client and source_client.stats()['http_attempts']>=source_client.cap:
            raise PermissionError('source_cap_stop_before_AI')
        judge_invoked=True
        try:model_result=await second_judge(payload)
        except (ValueError,RuntimeError,TimeoutError) as error:
            model_failure=type(error).__name__+':'+str(error)[:120]
    phone_error=None
    if model_result and model_result.get('phone_text'):
        try:
            text=model_result['phone_text']
            if not isinstance(text,str) or INTERNAL.search(text) or len(text)>650:raise ValueError('invalid_phone_prose')
            check_claim_scope(text,usable)
        except ValueError as error:phone_error=str(error)
    gate=completeness(plan,sources,(model_result or {}).get('gap_answers',[]),reviewed_at=reviewed_at,
                      origin='mock' if mock else 'saved_or_new_primary')
    claims=[]
    for answer in gate['answers']:
        source=next(s for s in sources if s['id']==answer['source_id'])
        already_read=any(s.get('url')==source['url'] and s.get('source_kind') in {'official','regulator'}
                         and answer['quote'] in s.get('text','') for s in plan['historical_sources'])
        claims.append({'story_id':plan['story_id'],'research_id':plan['research_id'],
            'fact_claim':answer['fields'],'quote':answer['quote'],'source_url':source['url'],
            'source_type':source['source_kind'],'source_published_at':source.get('published_at') or answer['fields'].get('original_publication_date') or answer['fields'].get('published_date'),
            'retrieved_at':source.get('retrieved_at') or source.get('fetched_at'),
            'known_at':source.get('known_at') or source.get('fetched_at'),
            'known_at_quality':source.get('known_at_quality','actual_local_retrieval'),
            'claim_status':'disputed' if any(c['gap_id']==answer['gap_id'] for c in gate['conflicts']) else 'confirmed' if source['source_kind'] in {'official','regulator'} else 'reported','event_stage':(model_result or {}).get('event_stage','unknown'),
            'novelty_delta':'already_read_primary_fact' if already_read else 'newly_read_not_proof_of_new_event','related_entities_with_roles':(model_result or {}).get('subjects',[]),
            'cost_or_budget_usage':(model_result or {}).get('usage_receipt'),
            'reason_unresolved':None,'origin':'mock' if mock else 'source_bound_second_pass'})
    paid_attempted=bool(judge_invoked and not mock and getattr(second_judge,'attempted',False))
    for gap in gate['remaining_gaps']:
        claims.append({'story_id':plan['story_id'],'research_id':plan['research_id'],
            'fact_claim':gap['question'],'source_url':next(iter(gap.get('source_urls',[])),None),
            'source_type':'suggested_primary_not_obtained','source_published_at':None,'retrieved_at':None,
            'known_at':None,'known_at_quality':'not_retrieved','claim_status':'unknown','event_stage':'unknown',
            'novelty_delta':'not_verified','related_entities_with_roles':[],
            'cost_or_budget_usage':{'new_HTTP':sum(a['new_HTTP'] for a in attempts),'new_paid_AI':int(paid_attempted),
                                   'model_receipt':getattr(second_judge,'last_receipt',None)},
            'reason_unresolved':gap['question'],'origin':'mock' if mock else 'completion_gap'})
    return {'story_id':plan['story_id'],'research_id':plan['research_id'],'reviewed_at':reviewed_at,
        'plan':plan,'attempts':attempts,'sources':sources,'second_assessment':model_result,
        'completion':gate,'claims':claims,'new_HTTP':sum(a['new_HTTP'] for a in attempts),
        'new_AI_calls':int(paid_attempted),'mock':mock,
        'model_failure':model_failure,'phone_error':phone_error,
        'research_delta_status':'NO_PRIMARY_DELTA' if gate['answers'] and all(c['novelty_delta']=='already_read_primary_fact' for c in claims if c['claim_status']!='unknown') else 'REVIEW_NEW_INFORMATION',
        'stop_required':bool(not mock and (model_failure or isinstance(second_judge,BudgetedSecondPass) and second_judge.budget.frozen_reason)),
        'production_eligible':False,'reason_unresolved':gate['decisive_question']}


def save_derived(root,record):
    """Append-only by content identity; never update Story/news or original responses."""
    path=Path(root)/'derived'/f"{identity(record)}.json";path.parent.mkdir(parents=True,exist_ok=True)
    if not path.exists():path.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf8')
    return path


def correction_records(record,lessons):
    """Append a pending or verified update, keeping the original assessment intact."""
    output=[]
    for lesson in lessons:
        if lesson['experience_id'] not in record['plan']['applied_experience_ids']:continue
        primary=[{'url':c['source_url'],'quote':c['quote'],'retrieved_at':c['retrieved_at'],'origin':c['origin']}
                 for c in record['claims'] if c['claim_status']=='confirmed']
        output.append({'story_id':record['story_id'],'research_id':record['research_id'],
            'experience_id':lesson['experience_id'],'before_assessment':record['plan']['initial_value'],
            'missing_or_wrong_fact':lesson['missing_or_wrong_fact'],'newly_verified_source':primary or None,
            'after_assessment':record['second_assessment'] or record['completion'],
            'error_category':lesson['error_category'],'next_time_check':lesson['next_time_check'],
            'recorded_at':record['reviewed_at'],'state':'MOCK_VALIDATED' if record['mock'] else 'VERIFIED_UPDATE' if primary and record['completion']['status']=='COMPLETE' else 'PENDING_PRIMARY',
            'production_strategy_changed':False})
    return output


def render_completed_phone(records):
    accepted=[r for r in records if r['completion']['status']=='COMPLETE' and not r.get('phone_error')
              and r.get('research_delta_status')!='NO_PRIMARY_DELTA'
              and r.get('second_assessment',{}).get('value') in {'new_fact','new_confirmation'}
              and r.get('second_assessment',{}).get('phone_text')]
    if not accepted:return '本轮没有已完成定向查证的研究消息；不生成可发送正文。'
    origins={r['mock'] for r in accepted}
    if len(origins)!=1:raise ValueError('mock_and_real_must_not_share_phone_preview')
    heading='【Mock流程模拟，不是真实新闻】' if True in origins else '【研究预览，未发送】'
    messages=[]
    for record in accepted:
        message=record['second_assessment']['phone_text']
        if not record['mock']:
            links=[c['source_url'] for c in record['claims'] if c['claim_status'] in {'confirmed','reported'}
                   and urlsplit(c['source_url']).hostname not in {'finnhub.io','api.finnhub.io'}]
            if links:message+='\n来源：'+links[0]
        messages.append(message)
    return heading+'\n\n'+'\n\n'.join(messages)
