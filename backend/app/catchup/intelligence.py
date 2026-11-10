"""Local research projections of existing Story audits; no DB, network or sender."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from app.catchup.research import ENGINE_POLICY, intelligence_candidates, normalize_ai_groups, review_ai_prose


def _hash(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def _aware(value):
    at=datetime.fromisoformat(value.replace('Z','+00:00'))
    if at.tzinfo is None:raise ValueError('aware_timestamp_required')
    return at


_SUMMARY = {
    'project_exit':'报道出现数据中心/项目退出动作；重点核范围、采购与交付调整',
    'grid_constraint':'接电/许可延误可能约束项目交付；替代租户本身不能消除并网障碍',
    'assessment_agreement':'报道提到为拟建项目签署评估协议；尚非最终投资、开工或投产',
    'financing_tension':'融资可得性与财务压力存在待核线索；债券收益率不是新借款票息',
    'equipment_expectation':'设备订单/资本投入的乐观说法先作归属观点，等待厂商交付数据',
    'memory_process':'报道涉及内存制造工艺/分工变化；不是新增订单，不能外推到闪存',
    'industry_price':'产品价格/成本的预测值得跟踪；不能等同实际成交或已实现利润',
    'customer_cost_demand':'终端出货与存储成本可能产生反向作用；须区分产品与估计口径',
    'supply_commitment':'供给与合同提供兑现线索；存量金额、承诺和实际提货分开',
    'competition_supply_risk':'竞争供给可能削弱紧张预期；观点或计划不等于有效产能已经增加',
    'quantified_operations':'保存材料含具体经营展望/变化线索；先核期间、单位和首次披露',
    'business_agreement':'报道出现商业协议/合作线索；先核当事方、阶段与商业范围',
}


def _facts(candidates):
    result={}
    for row in candidates:
        if not row['retained_for_tte_research']:continue
        source_map={s['article_id']:s for s in row['source_records']}
        for signal in row['signals']:
            s=source_map[signal['article_id']]
            if signal['fact_quote'] not in s['title']+'\n'+s['quote']:
                raise ValueError('research_fact_not_bound_to_saved_excerpt')
            key=_hash([row['story_id'],s['content_version'],signal['kind']])
            result[key]={'fact_key':key,'story_id':row['story_id'],'article_id':s['article_id'],
                'content_version':s['content_version'],'source_url':s.get('link',{}).get('url'),
                'published_at':s['published_at'],'known_at':s['known_at'],'known_at_quality':s['known_at_quality'],
                'source_identity':s.get('root_source'), 'source_independence':'UNKNOWN',
                'theme':signal['theme'],'economic_variable':signal['economic_variable'],
                'classification':signal['classification'],'direction':signal['direction'],
                'product_scope':signal['product_scope'],'fact_quote':signal['fact_quote'],
                'next_verification':signal['next_verification'],'origin':row['origin'],
                'formal_vote':False,'not_verified_causal_evidence':True}
    return result


def research_memory(candidates, *, previous, as_of):
    """Absence from a daily window never becomes refutation or new evidence."""
    current=_facts(candidates)
    prior={x['fact_key']:x for x in (previous or {}).get('research_facts',[])}
    accumulated={**prior,**current}
    old_decisions={x['hypothesis_id']:x for x in (previous or {}).get('research_decisions',[])}
    decisions=[]
    for theme in ('AI_INFRA_DELIVERY','MEMORY_STORAGE'):
        facts=[f for f in accumulated.values() if f['theme']==theme]
        if not facts:continue
        support=[f['fact_key'] for f in facts if f['direction']=='conditional_support']
        counter=[f['fact_key'] for f in facts if f['direction'] in {'conditional_counter','conditional_pressure'}]
        context=[f['fact_key'] for f in facts if f['direction'] in {'unknown','mixed'}]
        former=old_decisions.get(theme,{})
        old_keys=set(former.get('evidence_keys',[]))
        new_keys=set(f['fact_key'] for f in facts)-old_keys
        new_counter=set(counter)&new_keys
        stage=('new_counter_context' if new_counter else 'new_evidence_dimension' if new_keys else 'no_substantive_new_evidence')
        if theme=='AI_INFRA_DELIVERY':
            hypothesis='数据中心投入需同时满足供电、融资与交付条件；客户与供应商的经营影响不能混为新增订单。'
            mechanism='项目退出/并网风险和融资分歧可共同影响交付节奏；未来电源评估是长期准备，不能抵消当前接电延误，也不证明任何GPU订单取消。'
            check='核原始项目安排、最终投资与并网日期、实际融资条款及采购交付；预测、评级和评估协议不能代替兑现。'
        else:
            hypothesis='上游供给与合同预期只有转为产品提货、价格和利润才支持兑现；终端成本压力可能反向限制需求。'
            mechanism='供给/合同线索与终端出货成本线索形成条件性拉扯，制造工艺/基础芯片分工是新的产品维度；DRAM/HBM、NAND必须分开，不能用单源推测凑正式趋势。'
            check='分别核内存与闪存的供货、客户提货、价格/毛利；公司公告或可独立核验的产业数据才可能加强证据。'
        evidence_keys=[f['fact_key'] for f in facts]
        decisions.append({'hypothesis_id':theme,'hypothesis':hypothesis,'mechanism_inference':mechanism,
            'research_direction':'mixed' if support and counter else 'conditional_watch',
            'support_keys':support,'counter_context_keys':counter,'neutral_context_keys':context,
            'evidence_keys':evidence_keys,'new_evidence_keys':sorted(new_keys),
            'new_counter_context_keys':sorted(new_counter),'change_from_previous':stage,
            'not_seen_in_current_window':[k for k in evidence_keys if k not in current],
            'needs_refresh_not_invalid':[f['fact_key'] for f in facts if (_aware(as_of)-_aware(f['known_at'])).days>=7],
            'next_verification':check,'source_independence':'UNKNOWN','independent_source_count_proven':0,
            'formal_state_changed':False,'formal_votes_added':0,'as_of':as_of,
            'origin':'local_relation_rules_over_saved_evidence','ai_unique_relation':False,
            'policy_version':ENGINE_POLICY})
    return list(accumulated.values()),decisions


def build_intelligence(audit, *, evaluated_at, previous=None, cached_triage=None, model_input=None,cached_research=None,
                       excluded_story_ids=(),feedback_events=()):
    evaluated=_aware(evaluated_at)
    analysis=audit.get('analysis',audit)
    cutoff=_aware(analysis['as_of'])
    if cutoff>evaluated:raise ValueError('analysis_cutoff_after_evaluation')
    if previous and _aware(previous['as_of'])>cutoff:raise ValueError('future_previous_feed')
    excluded=set(excluded_story_ids)
    stories=[s for s in analysis['stories'] if s['story_id'] not in excluded]
    for archive in audit.get('archived_context',[]):
        article=archive['article'];aid=article.get('article_id') or article.get('id')
        if not archive.get('story_id') or any(s['story_id']==archive['story_id'] for s in stories):continue
        source={**audit.get('source_records',{}).get(aid,{}),'article_id':aid,'title':article['title'],
            'quote':article.get('raw_text',''),'content_version':article.get('content_version'),
            'published_at':article.get('published_at'),'known_at':archive['known_at'],
            'known_at_quality':'archived_version_bound_upper_bound','provider':article['provider'],
            'source':article['source'],'root_source':{'kind':'unknown'},'archived':True,
            'link':{'url':article.get('url')}}
        if not source['content_version']:continue
        stories.append({'story_id':archive['story_id'],'representative_article_id':aid,'title':article['title'],
            'sources':[source],'decision':{'action':'REVIEW_PENDING'},
            'review':{'tier':'NO_NOTIFY','reason':'explicit_old_fact_recap','company_roles':{},'phases':[]}})
    selected={**analysis,'stories':stories}
    all_sources={s['article_id']:s for r in selected['stories'] for s in r['sources']}
    for source in all_sources.values():
        if _aware(source['known_at'])>cutoff or _aware(source['published_at'])>cutoff:
            raise ValueError('source_after_frozen_cutoff')
    cache={'status':'NOT_RUN','groups':[],'new_ai_calls':0}
    if cached_triage is not None:
        # This is a present-day review of a historical cache, never a backfill
        # into the original source-cutoff judgment.
        if not model_input:raise ValueError('original_model_input_required_for_cached_groups')
        titles={s['id']:s['title'] for s in model_input['sources']}
        cache=normalize_ai_groups(cached_triage,allowed_sources=all_sources,input_titles=titles)
    candidates=intelligence_candidates(selected,cached_groups=cache)
    articles={x['article_id']:x['article'] for x in audit.get('input_manifest',[])}
    for row in candidates:
        related=set()
        queried=set()
        for s in row['source_records']:
            related.update(articles.get(s['article_id'],{}).get('related_symbols',[]))
            queried.update(articles.get(s['article_id'],{}).get('query_symbols',[]))
        row['provider_related_symbols']=sorted(related)
        row['query_symbols']=sorted(queried)
        row['actual_holdings']='UNKNOWN_NOT_SUPPLIED'
        row['fact_summary_zh']='；'.join(dict.fromkeys(_SUMMARY[x['kind']] for x in row['signals'])) or row['existing_research_explanation'] or '保存摘要尚无可确认的具体经营增量'
        row['conditional_news_direction']=list(dict.fromkeys(x['direction'] for x in row['signals'])) or ['unknown']
        row['support_or_counter_context']=[{'classification':x['classification'],'direction':x['direction'],
            'quote':x['fact_quote'],'article_id':x['article_id']} for x in row['signals']]
        row['next_verification']=list(dict.fromkeys(x['next_verification'] for x in row['signals']))
        feedback=[e for e in feedback_events if e['type']=='user_feedback' and e['decision_id']==row['story_id']
            and e['payload'].get('actor')=='user' and _aware(e['recorded_at'])<=evaluated]
        row['user_feedback']=feedback
        row['priority_adjustment']='important_user_feedback' if feedback and feedback[-1]['payload'].get('label') in {'important','missed','follow'} else 'lower_user_feedback' if feedback and feedback[-1]['payload'].get('label')=='useless' else 'none'
    ai_review=[]
    def inspect(value,path):
        if isinstance(value,str):
            ai_review.extend({**issue,'field':path,'origin':'old_cached_ai_not_new_call',
                'resolution':'unsafe_prose_not_imported_as_fact'} for issue in review_ai_prose(value))
        elif isinstance(value,dict):
            for key,v in value.items():inspect(v,path+'.'+key)
        elif isinstance(value,list):
            for index,v in enumerate(value):inspect(v,path+f'[{index}]')
    inspect(cached_research or [],'cached_research')
    facts,decisions=research_memory(candidates,previous=previous,as_of=analysis['as_of'])
    for decision in decisions:
        decision['review_events']=[e for e in feedback_events if e['decision_id']==decision['hypothesis_id'] and _aware(e['recorded_at'])<=evaluated]
        decision['later_fact_validation']='not_automatically_validated'
    headline_sources=[]
    for candidate in candidates:
        if candidate['ai_headline_visible']:
            representative=next((s for s in candidate['source_records'] if s['article_id']==candidate['representative_article_id']),candidate['source_records'][0])
            headline_sources.append({'story_id':candidate['story_id'],'article_id':representative['article_id'],
                'content_version':representative['content_version'],'title':representative['title'],
                'known_at':representative['known_at'],'destination':candidate['destination']})
    deep=[c for c in candidates if c['destination'] in {'urgent_major','verify_change','theme_evidence'}]
    order={'urgent_major':0,'verify_change':1,'theme_evidence':2}
    deep.sort(key=lambda c:(order[c['destination']],{'important_user_feedback':0,'none':1,'lower_user_feedback':2}[c['priority_adjustment']]))
    previous_entries={x['story_id']:x for x in (previous or {}).get('entries',[])}
    for row in candidates:
        row['change_from_previous']='same_story_new_version_or_context' if row['story_id'] in previous_entries else 'new_to_compared_feed_not_proven_new_disclosure'
    sources=[s for c in candidates for s in c['source_records']]
    return {'schema_version':'mnr-intelligence-feed/1','policy_version':ENGINE_POLICY,
        'as_of':analysis['as_of'],'reviewed_at':evaluated_at,
        'historical_review_not_a_backdated_original_judgment':True,
        'coverage':analysis.get('coverage',{}),'original_counts':audit.get('counts',analysis.get('counts',{})),
        'counts':{'stories_evaluated':len(candidates),'articles_evaluated':len(sources),
            'reserved_stories_not_evaluated':len(excluded),'destinations':dict(Counter(c['destination'] for c in candidates)),
            'archived_background_articles':sum(bool(s.get('archived')) for s in sources),
            'providers':dict(Counter(s['provider'] for s in sources)),
            'published_before_window':sum(_aware(s['published_at'])<_aware(analysis['coverage']['start']) for s in sources),
            'same_story_additional_members':sum(max(0,len(c['source_records'])-1) for c in candidates),
            'source_independence_unknown':len(sources),'proven_independent_sources':0,
            'new_recall_stories':sum(c['added_recall'] for c in candidates)},
        'entries':candidates,'research_facts':facts,'research_decisions':decisions,
        'cached_ai':cache,'cached_ai_prose_review':ai_review,'new_paid_ai_calls':0,
        'ai_discovery_manifest':{'status':'E3_AUTHORIZATION_REQUIRED','executed':False,
            'headline_scope':headline_sources,'deep_review_priority':[c['story_id'] for c in deep],
            'budget_deferred_is_not_low_value':True,'rules_are_not_the_only_visible_headline_path':True},
        'formal_tte_mutations':0,'notifications_enqueued':0,
        'consumer_contract':'news_and_industry_evidence_only_no_positions_prices_or_trade_plans'}


def append_research_event(path: Path, event: dict) -> bool:
    """Serial, idempotent local feedback log; originals are never overwritten."""
    required={'event_id','decision_id','type','recorded_at','payload'}
    if not required<=event.keys():raise ValueError('feedback_fields_missing')
    if event['type'] not in {'original_ai','human_correction','user_feedback','later_evidence','adopted_policy','holdout_evaluation','regression_evaluation'}:
        raise ValueError('invalid_feedback_type')
    _aware(event['recorded_at'])
    if event['type']=='user_feedback' and event['payload'].get('actor')!='user':
        raise ValueError('human_review_is_not_user_feedback')
    if event['type']=='later_evidence' and not event['payload'].get('evidence_refs'):
        raise ValueError('later_evidence_requires_source_reference')
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    lock=path.with_suffix('.lock')
    with lock.open('x') as marker:
        marker.write('serial local feedback writer')
    try:
        previous='';found=None
        for line in path.read_text(encoding='utf8').splitlines() if path.exists() else []:
            row=json.loads(line);stored=row.pop('hash')
            if row['previous_hash']!=previous or _hash(row)!=stored:raise ValueError('feedback_chain_corrupt')
            if row['event']['event_id']==event['event_id']:found=row['event']
            previous=stored
        if found is not None:
            if found!=event:raise ValueError('feedback_id_conflict')
            return False
        row={'event':event,'previous_hash':previous};row['hash']=_hash(row)
        with path.open('a',encoding='utf8') as stream:
            stream.write(json.dumps(row,ensure_ascii=False,sort_keys=True)+'\n');stream.flush()
        return True
    finally:
        lock.unlink()


def read_research_events(path: Path) -> list[dict]:
    previous='';events=[]
    for line in Path(path).read_text(encoding='utf8').splitlines():
        row=json.loads(line);stored=row.pop('hash')
        if row['previous_hash']!=previous or _hash(row)!=stored:raise ValueError('feedback_chain_corrupt')
        events.append(row['event']);previous=stored
    return events


def write_intelligence(feed, output):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    (output/'intelligence_feed.json').write_text(json.dumps(feed,ensure_ascii=False,indent=2),encoding='utf8')
    added=feed['counts']['new_recall_stories']
    lead=(f'本批补回{added}个此前未进AI候选入口的研究候选，项目、供货与价格线索与此前支持/反面材料关联。' if added else
          '本批没有新增补回的AI候选；保留原有值得核实的经营变化，跨日产业证据未因重复报道而自动增强。')
    lines=['# 新闻情报速览','',lead+'这些材料进入核查或研究，不自动成为重大通知。','',
        '## 本批值得核实与新增召回','']
    visible=[r for r in feed['entries'] if r['added_recall'] or r['destination'] in {'urgent_major','verify_change'}]
    for row in visible:
        signal=next(iter(row['signals']),None)
        source=row['source_records'][0]
        symbols=[k for k in row['company_roles'] if not k.startswith('source_') and row['company_roles'][k].get('role')!='unknown']
        lines += ['- **'+('/'.join(symbols) or '产业线索')+'（相关，角色见证据）**：'+row['title']+'。判断：'+row['fact_summary_zh']+'。下一项核实：'+
            (signal['next_verification'] if signal else row['existing_verification_gap'] or '核原始披露、事件阶段和实际范围')+'。'+
            ('[来源]('+source['link']['url']+')' if source.get('link',{}).get('url') else '来源URL未提供')]
    lines += ['## 跨篇与跨日变化','']
    for decision in feed['research_decisions']:
        labels={'new_counter_context':'新增反向或执行风险材料','new_evidence_dimension':'增加新的观察维度','no_substantive_new_evidence':'未出现实质新证据'}
        lines += ['**'+decision['hypothesis']+'**',decision['mechanism_inference'],
            '本次变化：'+labels[decision['change_from_previous']]+'；下一项核实：'+decision['next_verification'],'']
    counts=feed['counts']
    lines += ['## 覆盖与排除','',
        f"本批复核{counts['articles_evaluated']}条保存材料、{counts['stories_evaluated']}个原有事件分组，补回{counts['new_recall_stories']}个此前未进AI候选入口的研究候选。另有{counts['reserved_stories_not_evaluated']}个事件预留后续验收。本轮新AI调用0，旧缓存、规则和Agent审阅的来源在数据文件中单列。",
        '评级、价格复述及重复背景保留筛选理由；未通知不等于未保存。原源独立性仍未知，跨篇关系是研究假设，没有提升正式产业趋势状态。',
        '本输出供投资复盘项目复用新闻与证据，不含技术分析、仓位或买卖点。',
        '资料截止 '+feed['as_of']+'；复核时间 '+feed['reviewed_at']+'。正文原句、版本、时间、角色和费用见 intelligence_feed.json。','']
    (output/'NEWS_INTELLIGENCE_BRIEF.md').write_text('\n'.join(lines),encoding='utf8')
