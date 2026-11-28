"""Source-bound editorial review. Pure functions; no sender, database or network."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from app.catchup.research import review_ai_prose

VERSION = 'telegram-editorial-1'
INTERNAL = re.compile(r'ai_disabled|Story ID|known_at|provider_error|formal vote|TTE inactive|Provider\s*时间未知|新闻标题或摘要明确提及|可能改变经营预期|规则层不补造金额|请核对原文|阶段待核', re.I)


def normalized(text):
    return re.sub(r'\s+', ' ', str(text)).strip().casefold()


def semantic_hash(text):
    return hashlib.sha256(normalized(text).encode()).hexdigest()


def numeric_claims(text):
    claims = set()
    factors = {'million':Decimal(10)**6,'m':Decimal(10)**6,'billion':Decimal(10)**9,'b':Decimal(10)**9,
               'bn':Decimal(10)**9,'k':Decimal(10)**3,'trillion':Decimal(10)**12,
               '万':Decimal(10)**4,'亿':Decimal(10)**8,'万亿':Decimal(10)**12}
    for m in re.finditer(r'(?:(?:(?:US)?\$|USD)\s*)?(\d[\d,]*(?:\.\d+)?)\s*(万亿|亿|万|million|billion|trillion|bn\b|[bmk]\b)?\s*(美元|dollars?|%|％|MW|GW|兆瓦|吉瓦)?', text, re.I):
        literal=m.group(); unit=(m.group(3) or '').lower(); scale=(m.group(2) or '').lower()
        category = 'money' if '$' in literal or 'usd' in literal.lower() or unit in ('美元','dollar','dollars') else 'percent' if unit in ('%','％') else 'power' if unit in ('mw','gw','兆瓦','吉瓦') else None
        if category is None:continue
        number=Decimal(m.group(1).replace(',',''))*factors.get(scale,1)
        if unit in ('gw','吉瓦'):number*=1000
        claims.add((category,number))
    return claims


def check_numeric_claims(prose, evidence_text):
    if numeric_claims(prose) - numeric_claims(evidence_text):
        raise ValueError('unsupported_amount_percent_or_capacity')


def check_notice_grade(grade, text):
    prefix={'RED':'🔴','ORANGE':'🟠','BACKGROUND':'不发布'}.get(grade)
    if prefix is None or not text.lstrip().startswith(prefix):
        raise ValueError('notice_icon_does_not_match_validated_grade')


def has_new_evidence(record, previous):
    """Compare cited facts to prior readable text, never the HTML shell hash."""
    old = {}
    for prior in previous:
        for source in prior.get('sources', []):
            key = source.get('url') or source['id']
            old.setdefault(key, []).append(normalized(source['text']))
    current = {s['id']: s for s in record['sources']}
    for fact in record['result']['facts']:
        source = current[fact['source_id']]
        prior = old.get(source.get('url') or source['id'], [])
        if not any(normalized(fact['quote']) in text for text in prior):
            return True
    return False


def operating_anchor(text):
    """A specificity brake for legacy fallback, not a replacement for AI selection."""
    concrete_action = re.search(r'\b(?:cancel(?:led|s)?|dropped plans|terminated|signed|entered into|completed|issued|raised|launched|deploy\w*|expan\w*|cut.{0,50}development)\b', text, re.I)
    specific_object = re.search(r'\$[\d.,]+|\b\d+(?:\.\d+)?\s*(?:MW|GW|million|billion|%)|\b[A-Z][\w-]+\s+(?:County|Campus|Plant)|\b(?:multi.year|cross.licens\w*|agreement|SSD|development time)\b', text)
    return bool(concrete_action and specific_object)


def source_facts(record):
    sources = {s['id']: s for s in record['sources']}
    return [{**f, 'source': sources[f['source_id']]} for f in record['result']['facts']]


def cached_candidate_review(record, previous, importance=0):
    """Free legacy replay, explicitly NOT a new editorial-model decision."""
    result = record['result']
    reasons = []
    if not has_new_evidence(record, previous):
        reasons.append('no_new_cited_fact_against_prior_readable_sources')
    if result['value'] == 'background':
        reasons.append('stored_AI_classified_background')
    if re.search(r'无经营或财务实质影响|无实质经营.{0,4}影响|仅.{0,8}(?:ESG|声誉)|仅有.{0,8}(?:标题|导语)', result['judgment_zh']):
        reasons.append('stored_AI_says_no_material_operating_change')
    facts = source_facts(record)
    operating = [f for f in facts if f['kind'] != 'opinion' and operating_anchor(f['quote'])]
    if not operating:
        reasons.append('no_specific_operating_action_in_bound_quotes')
    return {'id': record['id'], 'keep': not reasons, 'reason': reasons or ['specific_operating_lead_worth_reading'],
            'importance_from_saved_AI': importance, 'new_evidence': has_new_evidence(record, previous),
            'origin': 'existing_paid_research_replay_no_new_editorial_call',
            'bound_operating_source_ids': sorted({f['source_id'] for f in operating})}


def short_clause(text, max_chars=150):
    """Drop complete secondary clauses; never synthesize a missing fact or number."""
    parts = re.split(r'[；;。]', text)
    picked = ''
    for part in parts:
        if not part.strip():
            continue
        if len(picked + part) > max_chars:
            break
        picked += ('；' if picked else '') + part.strip()
    return picked or text


def primary_clause(text):
    return re.split(r'[；;。]', text, maxsplit=1)[0].strip()


def reader_direction(direction):
    return direction if direction in ('偏正面','偏负面','影响有限') else '方向不明'


def cached_notice(record, *, published_label=''):
    """Extract saved AI clauses for a readable, honestly labelled local preview."""
    result = record['result']
    subject = result['subjects'][0]
    event = primary_clause(result['event_zh'])
    impact = primary_clause(subject['mechanism'])
    question = re.split(r'，(?:并|同时)', primary_clause(result['next_evidence_zh']), maxsplit=1)[0]
    facts = source_facts(record)
    source = next((f['source'] for f in facts if f['kind'] != 'opinion'), facts[0]['source'])
    url = source.get('url', '')
    readable = bool(url) and urlsplit(url).hostname not in {'finnhub.io', 'api.finnhub.io'}
    reference = f"来源：{source.get('source') or urlsplit(url).hostname or '已存报道摘录'}"
    reference += f"｜发表 {published_label}" if published_label else ''
    if readable:
        reference += '\n' + url
    else:
        reference += '（仅包装链接，尚无已验证阅读入口）'
    condition = subject.get('condition', '')
    qualifier = ('（条件：' + condition + '）') if condition and '若' not in impact else ''
    text = f"🟠 {subject['ticker']}｜{event}\n判断：{reader_direction(subject['direction'])}。{impact}{qualifier}。\n最值得核实：{question}。\n{reference}"
    if INTERNAL.search(text):
        raise ValueError('internal_or_empty_template_prose')
    return text


def theme_review(theme, records):
    """Do not turn correlated commentary into verified cross-company causation."""
    by_id = {r['id']: r for r in records}
    referenced = list(dict.fromkeys(theme.get('support_ids', []) + theme.get('counter_ids', [])))
    if not referenced or any(rid not in by_id for rid in referenced):
        return {'accepted': False, 'reason': 'unbound_theme_reference'}
    events = set()
    operational = []
    roots = set()
    for rid in referenced:
        record = by_id[rid]
        substantive = [f for f in source_facts(record) if f['kind'] != 'opinion' and operating_anchor(f['quote'])]
        if substantive:
            events.update(record['story_ids'])
            operational += substantive
            roots.update(f['source'].get('root_source_identity') for f in substantive if f['source'].get('independence_status') == 'CONFIRMED_INDEPENDENT')
    if len(events) < 2 or len(operational) < 2:
        return {'accepted': False, 'reason': 'fewer_than_two_operating_events'}
    if len(roots - {None}) < 2:
        return {'accepted': False, 'reason': 'independence_not_established_keep_hypothesis_off_main_screen'}
    return {'accepted': True, 'reason': 'independent_operating_evidence_available_not_proof_of_causality'}


def replay_editorial(feed, previous, discovery, *, notified_source_ids=()):
    groups = discovery.get('groups', [])
    reviews = []
    for record in feed['research']:
        importance = max((g['importance'] for g in groups if set(g['source_ids']) & set(record['source_ids'])), default=0)
        reviews.append(cached_candidate_review(record, previous, importance))
    ordered = sorted(zip(feed['research'], reviews), key=lambda pair: -pair[1]['importance_from_saved_AI'])
    kept, seen = [], set()
    for record, review in ordered:
        if not review['keep']:
            continue
        if set(review['bound_operating_source_ids']) <= seen:
            review.update({'keep': False, 'reason': ['same_bound_operating_fact_already_selected']})
            continue
        seen.update(review['bound_operating_source_ids'])
        kept.append(record)
    themes = [theme_review(t, feed['research']) for t in (feed.get('tte') or {}).get('themes', [])]
    day = feed['day']
    delivered = set(notified_source_ids)
    repeated = [r for r in kept if set(next(v for v in reviews if v['id']==r['id'])['bound_operating_source_ids']) <= delivered]
    daily_kept = [r for r in kept if r not in repeated]
    sections = [f"📰 {day[:4]}-{day[4:6]}-{day[6:]}｜自选股情报（本地预览）"]
    if daily_kept:
        subject = daily_kept[0]['result']['subjects'][0]
        sections.append('本批可读线索：' + subject['ticker'] + ' ' + subject['phase'] + '。')
    else:
        sections.append('本批尚无足够具体的新经营变化可作重点。')
    for index, record in enumerate(daily_kept[:5], 1):
        result = record['result']; subject = result['subjects'][0]
        sections.append(f"{index}. {subject['ticker']}：{primary_clause(result['event_zh'])}。\n{reader_direction(subject['direction'])}：{primary_clause(subject['mechanism'])}。")
    for record in repeated:
        subject = record['result']['subjects'][0]
        identity = primary_clause(record['result']['event_zh']).split('，', 1)[0]
        sections.append(f"已提醒补充｜{identity}；本批暂无后续变化。")
    if not any(t['accepted'] for t in themes):
        sections.append('产业关联：尚无可确认的新综合催化；分散的媒体观点不足以证明同一条产业传导。')
    if kept:
        sections.append('下一步最值得盯：' + re.split(r'，(?:并|同时)', primary_clause(kept[0]['result']['next_evidence_zh']), maxsplit=1)[0] + '。')
    sections.append('范围：复用已保存AI研究与原文的压缩回放，未经过本期新AI主编综合；不作交易指令。')
    return {'version': VERSION, 'new_AI_calls': 0, 'fresh_editorial_model_used': False,
            'reviews': reviews, 'selected_ids': [r['id'] for r in kept],
            'daily_selected_ids':[r['id'] for r in daily_kept], 'already_notified_compressed_ids':[r['id'] for r in repeated], 'theme_reviews': themes,
            'daily_text': '\n\n'.join(sections), 'notices': {r['id']: cached_notice(r) for r in kept}}


def _validate_selection_strict(raw, packets):
    """Validate the model's KEEP/MERGE/BACKGROUND choice without reranking it."""
    allowed = {p['story_id']: p for p in packets}
    if not isinstance(raw, dict) or not isinstance(raw.get('decisions'), list):
        raise ValueError('missing_editorial_decisions')
    decisions = raw['decisions']
    if {d.get('story_id') for d in decisions} != set(allowed) or len(decisions) != len(allowed):
        raise ValueError('every_story_requires_one_editorial_decision')
    bindings = []
    for decision in decisions:
        packet = allowed[decision['story_id']]
        sources = {s['id']: s for s in packet['sources']}
        if decision.get('choice') not in {'KEEP', 'MERGE', 'BACKGROUND'}:
            raise ValueError('invalid_editorial_choice')
        if decision.get('choice') == 'MERGE':
            target = next((d for d in decisions if d.get('story_id') == decision.get('merge_into')), None)
            if target is None or target['story_id'] == decision['story_id'] or target.get('choice') != 'KEEP':
                raise ValueError('unbound_or_nonretained_merge_target')
        for field in ('fact_zh', 'reason_zh', 'impact_zh', 'next_check_zh'):
            if not isinstance(decision.get(field), str) or not decision[field].strip():
                raise ValueError('missing_editorial_' + field)
        if decision.get('direction') not in {'偏正面', '偏负面', '影响有限', '方向不明'}:
            raise ValueError('missing_editorial_direction')
        if decision.get('urgency') not in {'RED', 'ORANGE', 'NONE'}:
            raise ValueError('invalid_editorial_urgency')
        if type(decision.get('importance')) is not int or not 0 <= decision['importance'] <= 5:
            raise ValueError('invalid_editorial_importance')
        quotes = decision.get('evidence', [])
        if not quotes:
            raise ValueError('missing_editorial_evidence')
        for fact in quotes:
            source = sources.get(fact.get('source_id'))
            if not source or not fact.get('quote') or fact['quote'] not in source['text']:
                raise ValueError('unbound_editorial_quote')
        check_numeric_claims(decision['fact_zh']+' '+decision['impact_zh'], '\n'.join(sources[f['source_id']]['text'] for f in quotes))
        if INTERNAL.search(json.dumps(decision, ensure_ascii=False)):
            raise ValueError('internal_template_in_editorial_output')
        if review_ai_prose(decision['impact_zh']):
            raise ValueError('unsupported_editorial_product_or_causality')
        subjects = decision.get('subjects', [])
        if decision['choice'] == 'KEEP' and not subjects:
            raise ValueError('kept_story_requires_supported_subject')
        for subject in subjects:
            if subject.get('role') not in {'actor', 'counterparty', 'indirect', 'mentioned'}:
                raise ValueError('invalid_subject_role')
            evidence = next((f for f in quotes if f['source_id'] == subject.get('source_id')
                             and subject.get('entity_text') and subject['entity_text'] in f['quote']), None)
            if evidence is None:
                source = sources.get(subject.get('source_id'))
                entity = subject.get('entity_text')
                matched_context = None
                if source and entity and entity in source['text']:
                    entity_at = source['text'].find(entity)
                    for fact in quotes:
                        if fact['source_id'] != source['id']:continue
                        quote_at = source['text'].find(fact['quote'])
                        lo,hi = min(entity_at,quote_at),max(entity_at+len(entity),quote_at+len(fact['quote']))
                        if hi-lo<=600:matched_context=source['text'][lo:hi];break
                if matched_context is None:raise ValueError('subject_not_in_quoted_evidence')
                bindings.append({'story_id':decision['story_id'],'source_id':source['id'],
                                 'entity_text':entity,'source_quote':matched_context})
        if decision['urgency'] == 'RED':
            joined = '\n'.join(f['quote'] for f in quotes)
            if not operating_anchor(joined):
                raise ValueError('red_requires_specific_operating_fact')
            for field in ('actor_text', 'action_text', 'object_text'):
                if not decision.get(field) or decision[field] not in joined:
                    raise ValueError('red_requires_bound_actor_action_object')
        if decision.get('stage') == 'completed' and any(re.search(r'non.binding|plan to explore|potential|propos', f['quote'], re.I) for f in quotes):
            raise ValueError('exploration_is_not_completed_business')
    return {**raw,'source_context_bindings':bindings}


def validate_selection(raw, packets, *, partial=False):
    if not partial:
        return _validate_selection_strict(raw,packets)
    if not isinstance(raw,dict) or not isinstance(raw.get('decisions'),list):
        raise ValueError('missing_editorial_decisions')
    allowed={p['story_id']:p for p in packets}
    ids=[d.get('story_id') for d in raw['decisions'] if isinstance(d,dict)]
    if len(ids)!=len(raw['decisions']) or len(set(ids))!=len(ids) or not set(ids)<=set(allowed):
        raise ValueError('invalid_partial_selection_identity')
    supplied={d.get('story_id'):d for d in raw['decisions'] if isinstance(d,dict)}
    accepted,rejected,bindings=[],[],[]
    for sid,packet in allowed.items():
        decision=supplied.get(sid)
        if decision is None:
            rejected.append({'story_id':sid,'reason':'missing_model_decision'});continue
        group=[decision];inputs=[packet]
        if decision.get('choice')=='MERGE' and decision.get('merge_into') in supplied and decision.get('merge_into') in allowed:
            target=decision['merge_into'];group.append(supplied[target]);inputs.append(allowed[target])
        try:
            result=_validate_selection_strict({'decisions':group},inputs)
            accepted.append(decision);bindings.extend(result.get('source_context_bindings',[]))
        except (ValueError,TypeError,KeyError) as error:
            rejected.append({'story_id':sid,'reason':str(error),'original_decision':decision})
    return {'decisions':accepted,'rejected_decisions':rejected,'source_context_bindings':bindings,
            'validation_status':'PARTIAL' if rejected else 'VALIDATED',
            'requested_story_ids':list(allowed)}


def check_funding_stage(text, source_text):
    """A proposed funding role cannot become an asserted funding commitment."""
    if not re.search(r'plans? to support[^.]{0,160}funding', source_text, re.I):
        return
    for clause in re.split(r'[。；，]',text):
        if re.search(r'出资|提供资金|长期购电',clause) and not re.search(r'计划|拟|将|可能|尚待|是否|待确认|核实|未显示|不能|未证实|未确认|未见|尚未|并非|不等于|没有',clause):
            raise ValueError('planned_funding_is_not_committed_funding')


def check_claim_scope(text, sources):
    evidence='\n'.join(s['text'] for s in sources)
    check_numeric_claims(text,evidence)
    check_funding_stage(text,evidence)
    def asserted(pattern):
        for match in re.finditer(pattern,text):
            prefix=re.split(r'[。；，]',text[:match.start()])[-1]
            if not re.search(r'不等于|不能|不代表|未证实|尚未|未能|并非|并不|不是|没有证据|不能确认',prefix):
                return True
        return False
    if re.search(r'collaborating to deploy|partnered to deploy|going to run',evidence,re.I) and asserted(r'已投运|已投产|已交付|装机完成|新增订单|新增部署规模|净增.{0,12}(?:MW|兆瓦)'):
        raise ValueError('deployment_plan_is_not_delivery_or_incremental_order')
    if re.search(r'announced the expansion',evidence,re.I) and asserted(r'实际扩张|实际扩城|已投入运营|已运营|已覆盖|证明覆盖范围正在扩大'):
        raise ValueError('expansion_announcement_is_not_operational_launch')
    if re.search(r'issuance|debt',evidence,re.I) and not re.search(r'financing mix|equity|share of financing|shift.{0,40}(?:financ|debt)',evidence,re.I) and asserted(r'转向债务市场|融资结构.{0,12}转向|由股权转向债务|越来越多依赖债务融资|杠杆(?:正在|已经|已)?(?:抬升|上升)'):
        raise ValueError('debt_growth_does_not_prove_financing_mix_shift')
    if re.search(r'power purchase',evidence,re.I) and not re.search(r'own(?:ed)? (?:power|plant)|captive power',evidence,re.I) and asserted(r'自备电力|自有电站|自建电站'):
        raise ValueError('power_purchase_is_not_plant_ownership')
    if asserted(r'不在已确认.{0,12}合作关系|不存在任何合作'):
        raise ValueError('missing_evidence_does_not_prove_absent_relationship')
    if sources and all(s.get('source_kind')=='media' for s in sources):
        first=re.split(r'[。！？]',text,maxsplit=1)[0]
        if not re.search(r'媒体|报道|据.{0,30}(?:引述|转述|称)|据媒体',first):
            raise ValueError('media_claim_requires_explicit_attribution')


def validate_composition(raw, packets, selected, *, partial=False):
    if partial:
        return _validate_partial_composition(raw,packets,selected)
    sources = {s['id']: s for p in packets for s in p['sources']}
    selected_ids = {d['story_id'] for d in selected if d['choice'] == 'KEEP'}
    if not isinstance(raw, dict) or not isinstance(raw.get('items'), list) or len(raw['items']) > 5:
        raise ValueError('missing_editorial_items')
    if not all(isinstance(raw.get(k), str) and raw[k].strip() for k in ('lead', 'next_watch', 'scope')):
        raise ValueError('missing_natural_editorial_prose')
    refs = [item.get('story_id') for item in raw['items']]
    if len(set(refs)) != len(refs) or not set(refs) <= selected_ids:
        raise ValueError('composition_reintroduced_skipped_or_duplicate_story')
    for item in raw['items']:
        if not isinstance(item.get('text'), str) or not item['text'].strip() or not item.get('evidence'):
            raise ValueError('composition_missing_item_fact')
        for fact in item['evidence']:
            source = sources.get(fact.get('source_id'))
            if not source or not fact.get('quote') or fact['quote'] not in source['text']:
                raise ValueError('composition_unbound_fact')
            if source['story_id'] != item['story_id']:
                raise ValueError('composition_evidence_from_other_story')
        check_claim_scope(item['text'],[sources[f['source_id']] for f in item['evidence']])
    theme = raw.get('theme')
    if theme is not None:
        if theme.get('kind') not in {'hypothesis','corroborated'}:
            raise ValueError('invalid_theme_relationship_kind')
        linked = theme.get('story_ids', [])
        if len(set(linked)) < 2 or not set(linked) <= set(refs):
            raise ValueError('theme_requires_distinct_selected_events')
        bridges = theme.get('bridges', [])
        if not bridges:
            raise ValueError('theme_requires_explicit_relationship_evidence')
        operating_bridge_stories = set()
        for bridge in bridges:
            source = sources.get(bridge.get('source_id'))
            if not source or not bridge.get('quote') or bridge['quote'] not in source['text']:
                raise ValueError('theme_unbound_bridge')
            entities = bridge.get('entity_texts', [])
            if any(entity not in bridge['quote'] for entity in entities):
                raise ValueError('theme_bridge_does_not_name_connected_entities')
            if theme['kind'] == 'corroborated' and len(set(entities)) < 2:
                raise ValueError('corroborated_theme_requires_explicit_relationship')
            if source['story_id'] in linked and operating_anchor(bridge['quote']):
                operating_bridge_stories.add(source['story_id'])
        if len(operating_bridge_stories) < 2:
            raise ValueError('theme_requires_two_bound_operating_events_not_commentary')
        if theme.get('kind') != 'hypothesis':
            roots = {s.get('root_source_identity') for s in sources.values()
                     if s['story_id'] in linked and s.get('independence_status') == 'CONFIRMED_INDEPENDENT'}
            if len(roots - {None}) < 2:
                raise ValueError('theme_not_independently_corroborated')
        elif not re.search('假设|推测|尚未证实', theme.get('text', '')):
            raise ValueError('hypothesis_requires_reader_label')
    text = '\n\n'.join([raw['lead'], *(i['text'] for i in raw['items']),
                         *([theme['text']] if theme else ['尚无可确认的新综合催化。']), raw['next_watch'], raw['scope']])
    if INTERNAL.search(text) or len(text) > 1600:
        raise ValueError('invalid_editorial_reader_text')
    if review_ai_prose(text):
        raise ValueError('composition_requires_factual_review')
    check_numeric_claims(text, '\n'.join(sources[f['source_id']]['text'] for item in raw['items'] for f in item['evidence']))
    return {**raw, 'text': text}


def _validate_partial_composition(raw, packets, selected):
    """Keep source-bound model paragraphs without orphaned lead/watch claims."""
    if not isinstance(raw,dict) or not isinstance(raw.get('items'),list) or len(raw['items'])>5:
        raise ValueError('missing_editorial_items')
    ids=[i.get('story_id') for i in raw['items'] if isinstance(i,dict)]
    allowed={d['story_id'] for d in selected if d['choice']=='KEEP'}
    if len(ids)!=len(raw['items']) or len(set(ids))!=len(ids) or not set(ids)<=allowed:
        raise ValueError('composition_reintroduced_skipped_or_duplicate_story')
    accepted,rejected=[],[]
    for item in raw['items']:
        try:
            validate_composition({'lead':'本地校验','items':[item],'theme':None,'next_watch':'本地校验','scope':'本地校验'},packets,selected)
            accepted.append(item)
        except (ValueError,KeyError,TypeError) as error:
            rejected.append({'story_id':item['story_id'],'reason':str(error),'original_item':item})
    kept={i['story_id'] for i in accepted}
    sources={s['id']:s for p in packets for s in p['sources']}
    removed_sections=[];prose=[]
    for field in ('lead',):
        refs=raw.get(field+'_story_ids',[])
        if refs and set(refs)<=kept:
            bound=[sources[f['source_id']] for i in accepted if i['story_id'] in refs for f in i['evidence']]
            try:
                check_claim_scope(raw.get(field,''),bound)
                if raw.get(field):prose.append(raw[field])
            except ValueError:removed_sections.append(field)
        else:removed_sections.append(field)
    prose.extend(i['text'] for i in accepted)
    theme=raw.get('theme')
    if theme:
        try:
            validate_composition({'lead':'本地校验','items':accepted,'theme':theme,'next_watch':'本地校验','scope':'本地校验'},packets,selected)
            prose.append(theme['text'])
        except ValueError:removed_sections.append('theme')
    for field in ('next_watch',):
        refs=raw.get(field+'_story_ids',[])
        if refs and set(refs)<=kept:
            bound=[sources[f['source_id']] for i in accepted if i['story_id'] in refs for f in i['evidence']]
            try:
                check_claim_scope(raw.get(field,''),bound)
                if raw.get(field):prose.append(raw[field])
            except ValueError:removed_sections.append(field)
        else:removed_sections.append(field)
    # Scope is a coverage statement, not an event summary: preserve only a standalone one.
    if raw.get('scope') and not re.search(r'融资|研发|部署|谈判|出资|运营|订单|收入',raw['scope']):
        prose.append(raw['scope'])
    elif raw.get('scope'):removed_sections.append('scope')
    text='\n\n'.join(prose)
    if INTERNAL.search(text) or len(text)>1600 or review_ai_prose(text):
        raise ValueError('invalid_editorial_reader_text')
    return {**raw,'items':accepted,'text':text,'rejected_items':rejected,'removed_sections':removed_sections,
            'validation_status':'PARTIAL' if rejected or removed_sections else 'VALIDATED',
            'model_prose_unchanged':True,'renderable':bool(accepted)}


def format_validated_notice(item, output, observed_at):
    """Optional existing-formatter seam; the AI prose is not rewritten by rules."""
    text = output.get('text', '')
    if not text or INTERNAL.search(text) or len(text) > 650:
        raise ValueError('invalid_editorial_notice_text')
    check_notice_grade(output.get('grade'),text)
    quotes = output.get('evidence', [])
    if not quotes or any(f.get('source_id') != item.id or not f.get('quote') or
                          f['quote'] not in item.title + '\n' + (item.raw_text or '') for f in quotes):
        raise ValueError('notice_not_bound_to_current_article')
    check_claim_scope(text,[{'text':item.title+'\n'+(item.raw_text or '')}])
    if output.get('grade') == 'RED':
        joined = '\n'.join(f['quote'] for f in quotes)
        if not operating_anchor(joined) or any(not output.get(k) or output[k] not in joined
                                               for k in ('actor_text','action_text','object_text')):
            raise ValueError('red_notice_requires_concrete_actor_action_object')
        if observed_at - item.published_at_utc > timedelta(hours=2) and re.search('刚刚|突发|实时获悉', text):
            raise ValueError('late_known_report_requires_explicit_non_breaking_grade')
    if output.get('grade') not in {'RED','ORANGE','BACKGROUND'}:
        raise ValueError('invalid_notice_grade')
    if output['grade'] == 'BACKGROUND':
        return text
    local = item.published_at_utc.astimezone(ZoneInfo('America/Los_Angeles'))
    footer = f"来源：{item.source}｜发表 {local:%m-%d %H:%M} 洛杉矶"
    if item.url and urlsplit(item.url).hostname not in {'finnhub.io','api.finnhub.io'}:
        footer += '\n' + item.url
    else:
        footer += '（阅读链接未核验）'
    return text + '\n' + footer
