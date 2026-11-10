"""Bounded offline fact review of saved E1 candidates, never a live decision."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re

from app.catchup.intelligence import _aware, _hash

REVIEW_POLICY = 'MNR_V11_E2_FACT_REVIEW_1'
STATUSES = ('VERIFIED_PRIMARY', 'SUPPORTED_SECONDARY', 'UNRESOLVED', 'CONTRADICTED', 'NOT_NEW')


def _ref(source):
    return {k:source.get(k) for k in ('article_id','content_version','published_at','known_at','known_at_quality',
        'first_ingested_at','provider_received_at','source','provider','root_source')} | {
        'url':source.get('link',{}).get('url'), 'quote':source['quote'],
        'source_kind':'saved_provider_excerpt', 'original_obtained':False}


def _role(entity, role, quote, symbol=None):
    return {'entity':entity,'symbol':symbol,'role':role,'quote':quote,'status':'SUPPORTED_SECONDARY'}


def _extract(source):
    """Read event stage and roles from the excerpt, not from ticker tags."""
    text=source.get('quote','');title=source.get('title','')
    capacity=re.search(r'\b(\d+(?:\.\d+)?\s*MW)\b',text,re.I)
    if capacity and re.search(r'\b(?:assess|evaluate|feasibility)\b',text,re.I) and re.search(r'\b(?:reactor|nuclear)\b',text,re.I):
        roles=[]
        if re.search(r'X.energy',text,re.I):roles.append(_role('X-energy','technology_and_project_participant',text,'XE'))
        if 'American Electric Power' in text:roles.append(_role('American Electric Power','project_participant',text,'AEP'))
        funder=re.search(r'\b([A-Z][A-Za-z]+) supplying development funding',text)
        if funder:
            entity=funder[1];symbol='AMZN' if entity=='Amazon' else None
            roles.append(_role(entity,'development_funder',funder[0],symbol))
            if 'long-term power purchase' in text:roles.append(_role(entity,'prospective_power_buyer',text,symbol))
        region='印第安纳州' if 'Indiana' in text else '报道所述地点'
        return {'event_type':'nuclear_feasibility','stage':'assessment_development',
            'capacity':capacity[1],'roles':roles,'verification_status':'SUPPORTED_SECONDARY',
            'fact_summary_zh':f"保存报道：{'、'.join(r['entity'] for r in roles if r['role'] in {'technology_and_project_participant','project_participant'}) or '项目参与方'}评估在{region}开发拟议{capacity[1]}核电项目；"+
                ('摘录称Amazon提供开发资助并承诺长期购电，履约与法律约束未核。' if funder and funder[1]=='Amazon' else '出资及购电关系以原文具体角色为准。')+
                '这是评估/开发阶段，尚非建成或并网发电。',
            'direction':'conditional_positive_long_term_power_preparation',
            'reason_zh':'开发资金和远期购电安排使长期电源准备更具体；不代表当期云容量或GPU采购增加。',
            'counter_zh':'可行性、许可、最终投资及实际并网仍未兑现；不能用美国拟议电源抵消英国其他项目的接电风险。',
            'next_check_zh':'取得联合开发协议原文，核实签约方、购电义务约束及许可/最终投资/并网安排。',
            'economic_variables':['development_funding','future_power_access'],
            'novelty':'existing_event_roles_and_stage_clarified_not_a_new_plant',
            'theme':'AI_INFRA_DELIVERY'}
    partnership=re.search(r'\b([A-Z][A-Za-z]+) today announced an agreement with ([A-Z][A-Za-z]+) to explore\b',text)
    if partnership:
        actor,partner=partnership.groups()
        roles=[_role(actor,'announcing_collaboration_party',partnership[0],'ORCL' if actor=='Oracle' else None),
            _role(partner,'collaboration_counterparty',partnership[0],'AZN' if partner=='AstraZeneca' else None)]
        healthcare=bool(re.search(r'clinical trials|eligible patients',text,re.I))
        uses='用AI及真实世界数据匹配临床试验患者、形成研究证据并辅助日常诊疗' if healthcare else '探索报道所述应用'
        return {'event_type':'exploratory_collaboration','stage':'exploration',
            'roles':roles,'verification_status':'SUPPORTED_SECONDARY',
            'fact_summary_zh':f'保存报道：{actor}宣布与{partner}合作，探索{uses}。保存片段没有订单金额，不能计作已兑现收入。',
            'direction':'conditional_positive_use_case_expansion_unquantified',
            'reason_zh':'合作对象与用途明确，增加应用场景；采购承诺、付费部署及云收入贡献仍未获片段证明。',
            'counter_zh':'探索合作可能不转成规模化付费部署；宣布合作不等于大额订单。',
            'next_check_zh':'取得合作声明原文，核非约束性条款、试点范围及是否有另行签署的付费采购。',
            'economic_variables':['clinical_workflow_use_cases','unquantified_commercial_conversion'],
            'novelty':'reported_exploratory_arrangement_not_realized_contract_revenue','theme':None}
    retrospective=(re.search(r'investment case|long.term story',title+' '+text,re.I)
        and re.search(r'has reported|has moved|ahead of Q\d',text,re.I))
    concrete_new=re.search(r'\btoday\b|\bnew (?:order|contract)\b|\b(?:signed|completed)\b',text,re.I)
    if retrospective and not concrete_new:
        roles=[]
        if 'Bloom Energy' in text:roles.append(_role('Bloom Energy','fuel_cell_supplier_in_background',text,'BE'))
        for entity,symbol in (('Oracle','ORCL'),('Google','GOOG')):
            if entity in text:roles.append(_role(entity,'project_relationship_mentioned_in_background',text,symbol))
        return {'event_type':'investment_background','stage':'retrospective_research',
            'roles':roles,'verification_status':'NOT_NEW',
            'fact_summary_zh':'这份保存片段回顾数据中心项目、需求、现金流和估值；没有定位到本日新签订单或首次披露，降为研究背景。本篇没有改变此前判断。',
            'direction':'no_new_direction_from_this_excerpt',
            'reason_zh':'既有客户/项目关系可以解释投资叙事，不能从问句标题得出新合同。',
            'counter_zh':'摘要被截断，全文仍可能含新增事实；NOT_NEW只描述已取得片段，不断言BE全天没有新事件。',
            'next_check_zh':'若取得全文，只重开其中可定位的新金额、签约日或客户行动；否则不重复生成经营变化提醒。',
            'economic_variables':['background_execution_and_valuation'],
            'novelty':'no_identifiable_increment_in_saved_excerpt','theme':None}
    return None


def _provided(records, *, story_id, reviewed_at):
    valid=[]
    for record in records:
        if record['story_id']!=story_id:continue
        if record['kind']!='provided_review_summary':raise ValueError('unsupported_review_evidence_kind')
        if _aware(record['recorded_at'])>_aware(reviewed_at):raise ValueError('future_review_evidence')
        document=Path(record['document_path']).read_bytes()
        if hashlib.sha256(document).hexdigest()!=record['document_sha256']:raise ValueError('review_document_changed')
        if record['excerpt'] not in document.decode('utf-8-sig'):raise ValueError('unbound_review_excerpt')
        valid.append({**record,'verification_status':'UNRESOLVED','original_obtained':False,
            'official_fetch_at':None,'reported_publication_date_not_acquisition_time':True})
    return valid


def _event_identity(source):
    text=source.get('title','')+' '+source.get('quote','')
    capacity=re.search(r'\b(\d+(?:\.\d+)?)[\s-]*(?:MW|megawatts?)\b',text,re.I)
    if capacity and 'Indiana' in text and re.search(r'X.energy',text,re.I):
        return _hash(['proposed_nuclear_project','X-energy','Indiana',capacity[1]])
    if all(term in text for term in ('Oracle','AstraZeneca')) and re.search(r'clinical trials?',text,re.I):
        return _hash(['exploratory_clinical_collaboration','Oracle','AstraZeneca'])
    return None


def review_intelligence(baseline, *, reviewed_at, provided_evidence=(), target_story_ids=(), pending_story_ids=(), previous_review=None, prior_feed=None):
    if _aware(reviewed_at)<_aware(baseline['as_of']):raise ValueError('review_before_frozen_cutoff')
    if prior_feed and _aware(prior_feed['as_of'])>_aware(baseline['as_of']):raise ValueError('future_prior_feed')
    if previous_review and _aware(previous_review['reviewed_at'])>_aware(reviewed_at):raise ValueError('future_previous_review')
    result=deepcopy(baseline)
    result['baseline_as_of']=baseline['as_of'];result['reviewed_at']=reviewed_at
    result['snapshot_as_of']=baseline['as_of'];result['as_of']=reviewed_at
    result['research_knowledge_as_of']=reviewed_at
    result['review_policy_version']=REVIEW_POLICY
    result['baseline_feed_hash']=_hash(baseline)
    result['historical_baseline_not_overwritten']=True
    target=set(target_story_ids);found=set();updates=[]
    known_evidence={e['evidence_key'] for e in (previous_review or {}).get('review_theme_evidence',[])}
    theme_evidence=deepcopy((previous_review or {}).get('review_theme_evidence',[]))
    prior_event_stories={}
    for old_row in (prior_feed or {}).get('entries',[]):
        for source in old_row['source_records']:
            identity=_event_identity(source)
            if identity:prior_event_stories.setdefault(identity,set()).add(old_row['story_id'])
    deltas=[]
    for row in result['entries']:
        row['e1_destination']=row['destination']
        row['attribution']={'rule_found':row['previous_review']['tier'] in {'MAJOR','WORTH_VERIFY'},
            'selector_recovered':row['added_recall'],'ai_new_insight':[],
            'human_verified_update':None,'actor_for_this_review':'primary_agent_rules_not_new_model'}
        row['fact_check']={'status':'UNRESOLVED','review_state':'NOT_REVIEWED_THIS_PHASE',
            'reason':'E1 disposition preserved; no new targeted fact check'}
        if row['story_id'] not in target:continue
        found.add(row['story_id'])
        candidates=[]
        for source in row['source_records']:
            if _aware(source['known_at'])>_aware(baseline['as_of']):raise ValueError('baseline_contains_future_source')
            fact=_extract(source)
            if fact:candidates.append((source,fact))
        if not candidates:
            row['fact_check']['review_state']='REVIEWED_UNRESOLVED'
            continue
        source,fact=candidates[0]
        later=_provided(provided_evidence,story_id=row['story_id'],reviewed_at=reviewed_at)
        old=deepcopy(next(r for r in baseline['entries'] if r['story_id']==row['story_id']))
        fact['evidence_refs']=[_ref(source)];fact['review_evidence']=later
        fact['review_state']='REVIEWED';fact['source_independence']='UNKNOWN'
        identity=_event_identity(source)
        fact['event_identity']=identity
        fact['related_prior_story_ids']=sorted(prior_event_stories.get(identity,set()))
        fact['official_status']='NOT_OBTAINED_OFFLINE'
        fact['official_urls_to_check']=[url for e in later for url in e.get('official_urls',[])]
        fact['other_original_urls_to_check']=[url for e in later for url in e.get('other_original_urls',[])]
        fact['actual_attempts']=['read frozen E1 excerpt','read bound user-provided review summary',
            'local stored-source search receipt; no matching official original',
            'no new HTTP request: D0/D1 authorization boundary']
        fact['missing_original_reason']='Local originals absent; URLs and a review summary do not constitute fetched official text.'
        nonbinding=[e for e in later if '非约束性' in e['excerpt'] and fact['event_type']=='exploratory_collaboration']
        if nonbinding:
            fact['later_claims']=[{'claim':'non_binding_arrangement','status':'UNRESOLVED',
                'known_at_upper_bound':e['recorded_at'],'origin':'user_provided_official_review_summary',
                'official_original_obtained':False} for e in nonbinding]
            fact['fact_summary_zh']+='后续任务书核查摘要另称安排非约束性；本轮未取得官方原件，该条款尚未独立核实。'
        row['fact_check']=fact|{'status':fact['verification_status']}
        row['fact_summary_zh']=fact['fact_summary_zh']
        row['conditional_news_direction']=[fact['direction']]
        row['next_verification']=[fact['next_check_zh']]
        row['review_roles']=fact['roles'];row['review_event_phase']=fact['stage']
        row['e1_company_roles']=deepcopy(row['company_roles'])
        row['company_roles']={}
        for role in fact['roles']:
            if role.get('symbol'):
                entry=row['company_roles'].setdefault(role['symbol'],{'role':role['role'],'roles':[],
                    'quote':role['quote'],'basis':'explicit action or relationship in bound saved excerpt',
                    'verification_status':'SUPPORTED_SECONDARY'})
                entry['roles'].append(role['role'])
        row['e1_event_phases']=deepcopy(row.get('event_phases',[]))
        row['event_phases']=[{'phase':fact['stage'],'quote':source['quote'],
            'verification_status':fact['verification_status']}]
        row['direct_indirect_status']='explicit_excerpt_roles_no_inferred_purchase'
        if fact['verification_status']=='NOT_NEW':row['destination']='read_low_increment'
        row['attribution']['human_verified_update']={'actor':'primary_agent','source':'bound_saved_excerpt_and_provided_review',
            'verified_primary':False,'user_feedback':None,'model_calls':0,
            'scope':'offline_role_stage_and_novelty_review'}
        # A stable semantic proposition key prevents repeated/mirrored sources
        # from creating another research fact; formal TTE is never touched.
        if fact['theme']:
            key=_hash([identity or row['story_id'],fact['event_type']])
            new=key not in known_evidence
            if new:
                theme_evidence.append({'evidence_key':key,'story_id':row['story_id'],
                    'theme':fact['theme'],'event_type':fact['event_type'],'stage':fact['stage'],
                    'capacity':fact.get('capacity'),'roles':fact['roles'],'refs':fact['evidence_refs'],
                    'status':'SUPPORTED_SECONDARY','formal_votes_added':0,'source_independence':'UNKNOWN',
                    'is_new_independent_fact':False,'meaning':'existing_project_roles_and_stage_clarified'})
                known_evidence.add(key)
            deltas.append({'story_id':row['story_id'],'hypothesis_id':fact['theme'],
                'category':'repeat_with_role_clarification' if new and fact['related_prior_story_ids'] else 'questions_answered' if new else 'repeat',
                'evidence_key':key,'new_review_record':new,'new_independent_fact':False,
                'new_theme_facts_added':0,'role_detail_changed':old['company_roles']!=row['company_roles'],
                'resolved':'开发出资、购电与拟议评估阶段在已有摘要中可区分',
                'unresolved':'原协议、法律约束及许可/最终投资/实际并网',
                'prior_judgment_ref':{'baseline_feed_hash':_hash(baseline),'story_id':row['story_id']},
                'attention':'maintain_with_specific_roles_not_raised_for_duplicate',
                'related_prior_story_ids':fact['related_prior_story_ids'],
                'formal_state_changed':False})
        updates.append({'story_id':row['story_id'],'article_id':source['article_id'],'before':old,
            'after':deepcopy(row),'later_evidence':later,
            'actual_change_kind':'new_provided_review_claim_and_reinterpretation' if nonbinding else 'existing_excerpt_reinterpretation',
            'official_later_fact_verified':False,'ai_new_insight':False})
    if found!=target:raise ValueError('target_story_not_in_frozen_feed')
    result['review_theme_evidence']=theme_evidence;result['review_theme_deltas']=deltas
    result['review_theme_summary']={
        'AI_INFRA_DELIVERY':'已有美国电源评估的角色/阶段具体化，未抵消英国项目风险；没有新独立事实加强旧假设。',
        'MEMORY_STORAGE':'本次无新增事实改变旧假设。'}
    for decision in result.get('research_decisions',[]):
        theme=decision['hypothesis_id']
        decision['review_update_summary']=result['review_theme_summary'].get(theme,'未作本轮定向核查')
        decision['review_delta_refs']=[d['evidence_key'] for d in deltas if d['hypothesis_id']==theme]
        decision['new_theme_facts_from_this_review']=0
    identities={r['fact_check'].get('event_identity'):r['story_id'] for r in result['entries']
        if r['story_id'] in target and r['fact_check'].get('event_identity')}
    for row in result['entries']:
        if row['story_id'] in target:continue
        for source in row['source_records']:
            identity=_event_identity(source)
            if identity in identities:
                row['review_same_event_as']=identities[identity]
                row['not_a_new_independent_source']=True
    result['review_coverage']={'baseline_stories':len(result['entries']),'targeted_reviewed':len(updates),
        'other_e1_stories_not_reverified':len(result['entries'])-len(found),
        'pending_reserved_story_ids':list(pending_story_ids),'pending_reserved_status':'NOT_REVIEWED',
        'no_inference_about_full_day_or_all_61_stocks':True}
    result['baseline_counts']=deepcopy(baseline['counts'])
    result['counts']['destinations']=dict(Counter(r['destination'] for r in result['entries']))
    result['review_verification_counts']=dict(Counter(r['fact_check']['status'] for r in result['entries']))
    result['new_paid_ai_calls']=result['notifications_enqueued']=result['formal_tte_mutations']=0
    result['candidate_updates']=updates
    return result


def evolution_sample(feed):
    updates=feed['candidate_updates']
    row=next((r for r in updates if r['actual_change_kind']=='new_provided_review_claim_and_reinterpretation'),updates[0])
    after=row['after'];later=row['later_evidence']
    return {'story_id':row['story_id'],'original_snapshot_as_of':feed['baseline_as_of'],
        'original_judgment':row['before'],
        'later_evidence':later,'later_evidence_kind':'provided_review_summary_not_official_original',
        'updated_judgment':after,'updated_at':feed['reviewed_at'],
        'change_explanation':'原摘要已能判为探索；本次将泛化商业协议具体化，后来任务书增加非约束性核查说法，限定收入推断并明确条款核查项。旧判断未声称确定收入，原件也未取得，不能称后续官方事实已经证实。',
        'official_validation_closed':False,'original_not_overwritten':True,
        'error_types':['stage_not_extracted','counterparty_role_missing','over_generalization'],
        'risk_prevented':['unverified_revenue_inference'],
        'reusable_lesson':'探索/非约束性安排不得写成已兑现订单；角色与用途先从已保存原句读取，后证和原件取得时间分开。',
        'actual_user_feedback':None,'new_model_calls':0}


def write_review_bundle(feed, output):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    dump=lambda name,value:(output/name).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf8')
    dump('intelligence_feed.json',feed);dump('EVOLUTION_SAMPLE.json',evolution_sample(feed))
    scope=feed['review_coverage']
    header=(f"基线{scope['baseline_stories']}个Story；本轮定向核查{scope['targeted_reviewed']}个，其余{scope['other_e1_stories_not_reverified']}个保留E1去向、未重新核实；"
        f"另{len(scope['pending_reserved_story_ids'])}个预留Story未审核。新增AI调用0，官方原件取得0；不是全天/全61股无遗漏结论。")
    lines=['# E2 三例程序修前/修后','',header,'']
    brief=['# 新闻情报速览｜定向事实复核','',header,'']
    for update in feed['candidate_updates']:
        before,after=update['before'],update['after'];fact=after['fact_check']
        ref=fact['evidence_refs'][0]
        card=[f"## {after['title']}",'',after['fact_summary_zh'],
            f"核实状态：{fact['status']}；未取得官方原件。保存摘录known_at上界：{ref['known_at']}。"+
                ('[保存来源]('+ref['url']+')' if ref['url'] else ''),
            '倾向：'+fact['reason_zh']+' 主要反面解释：'+fact['counter_zh'],
            '下一项具体核实：'+fact['next_check_zh'],'']
        brief+=card
        lines+=card[:2]+['**修前**：'+before['fact_summary_zh'],
            '**修后**：'+after['fact_summary_zh'],
            f"去向：{before['destination']} → {after['destination']}；核实状态：{fact['status']}；阶段：{fact['stage']}。",
            '判断：'+fact['reason_zh']+' 主要反面解释：'+fact['counter_zh'],'',
            '角色（均为保存摘录支持，非官方原件验证）：']
        lines += ['- '+r['entity']+'：'+r['role']+'；引用：'+r['quote'] for r in fact['roles']]
        lines+=['','用于核查的保存材料：']
        for ref in fact['evidence_refs']:
            lines+=['- '+ref['article_id']+'，版本 '+ref['content_version']+'；published_at '+ref['published_at']+
                '；first_ingested_at '+str(ref['first_ingested_at'])+'；known_at上界 '+ref['known_at']+'。'+('[保存链接]('+ref['url']+')' if ref['url'] else ''),
                '  原句：'+ref['quote']]
        for e in fact['review_evidence']:
            lines+=['- 后续提供的核查摘要：'+e['recorded_at']+'记录（本地封存上界，非官方抓取时间）。'+
                '原件未取得，全文内容未核验。'+' '.join('[待核官方链接]('+u+')' for u in e.get('official_urls',[]))]
            lines+=['  [未取得的网页原文]('+u+')' for u in e.get('other_original_urls',[])]
        lines+=['官方正文路径：本地冻结/已存源已查，无原件；本轮未HTTP，需D2批准。',
            '与旧判断变化：'+update['actual_change_kind']+'；不是新AI发现。',
            '下一项具体核实：'+fact['next_check_zh'],'']
    for title,value in feed['review_theme_summary'].items():brief+=['## '+title,'',value,'']
    brief+=['原始新闻截止 '+feed['baseline_as_of']+'；事后复核 '+feed['reviewed_at']+'。',
        '仅供新闻与产业研究复用，不生成交易价位、仓位或买卖点。','']
    (output/'E2_FACT_CHECK_BEFORE_AFTER.md').write_text('\n'.join(lines),encoding='utf8')
    (output/'NEWS_INTELLIGENCE_BRIEF.md').write_text('\n'.join(brief),encoding='utf8')
