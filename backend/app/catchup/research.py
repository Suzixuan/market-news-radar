"""Read-only research leads. These excerpts never become formal Theme votes."""
from __future__ import annotations

import re
from app.models.news import NewsItem

_PRODUCT=re.compile(r'\b(?:memory|DRAM|NAND|HBM|SSD|storage)\b',re.I)
_SIGNAL=re.compile(r'\b(?:supply|demand|inventory|pricing|contract|cost|shipments?|sold out|commitments?)\b',re.I)
_VIEW=re.compile(r'\b(?:says?|said|CEO|expects?|believes?|forecasts?|could|may|might|if|would)\b',re.I)
_NOISE=re.compile(r'\b(?:partner\s+(?:of the year|awards?)|awards?|price[- ]target|target price|stock price|valuation|stocks? to buy)\b',re.I)
_ACTION=re.compile(r'\b(?:signed|completed|launched|deployed|raised|cut|reported)\b[^.;\n]{0,60}\b(?:agreement|acquisition|production|capacity|revenue|guidance|shipments?|inventory)\b',re.I)


def display_caveat(item: NewsItem) -> str | None:
    text=item.title+'\n'+(item.raw_text or '')
    if _NOISE.search(text) and not _ACTION.search(text):
        return 'award_valuation_or_rating_commentary_not_confirmed_operating_event'
    return None


def research_leads(item: NewsItem, *, story_id: str, known_at) -> list[dict]:
    text=item.title+'\n'+(item.raw_text or '')
    if not _PRODUCT.search(text):
        return []
    out=[]
    for quote in (item.raw_text or '').splitlines():
        quote=quote.strip()
        if not quote or not _SIGNAL.search(quote):
            continue
        # An ETF share-price move is not operating demand or a counter-evidence.
        if not (_PRODUCT.search(quote) or _PRODUCT.search(item.title)):
            continue
        substantive=re.search(r'\b(?:demand|supply|inventory|cost|commitments?|minimum contract revenue|shipments?)\b',quote,re.I)
        if not substantive:
            continue
        viewpoint=bool(_VIEW.search(quote))
        if re.search(r'\b(?:contract book|minimum contract revenue)\b',text,re.I):
            mechanism='存量合约若兑现，可能增加收入可见性；不是本轮新订单、现金或保证利润。'
        elif re.search(r'\b(?:supply commitments?|sold out)\b',quote,re.I):
            mechanism='被引述的供给承诺若兑现，可能支持需求持续性；仍缺客户提货和产品拆分。'
        elif re.search(r'\b(?:cost|prices?|pricing)\b',quote,re.I):
            mechanism='成本变化可能影响上下游不同环节；需核价格方向、供应商ASP与终端需求，不能同向外推。'
        else:
            mechanism='该供需/库存原句提供待核研究线索；尚不足以推出个股经营或价格方向。'
        out.append({'article_id':item.id,'story_id':story_id,'quote':quote,
                    'source':item.source,'url':item.url,'published_at':item.published_at_utc.isoformat(),
                    'known_at':known_at.isoformat(),'known_at_quality':'upper_bound',
                    'kind':'attributed_viewpoint_or_condition' if viewpoint else 'reported_research_fact',
                    'product_scope':','.join(sorted({m.group(0).upper() for m in _PRODUCT.finditer(text)})),
                    'independence':'UNKNOWN','formal_votes':0,'research_only':True,
                    'supporting_mechanism':mechanism,
                    'opposing_mechanism':'未取得已核实的相反证据；仍需核履约、实际提货、库存、ASP和产品口径，不把ETF跌价当经营反证。',
                    'uncertainty':'原文观点/条件与事实分开；未取得客户/厂商原始披露，不确认为综合催化。'})
    return out


# Isolated E1 recall over existing Story results. These records cannot enqueue.
ENGINE_POLICY = 'MNR_V11_R2_LOCAL_1'
DESTINATIONS = ('urgent_major', 'verify_change', 'theme_evidence', 'read_low_increment', 'unavailable')
_RECALL = (
    ('project_exit', r'\b(?:pulled out|pulls out|exits?|walks? away|abandons?|withdraw\w*)\b.{0,150}\b(?:deal|project|data.cent(?:er|re))',
     'verify_change', 'AI_INFRA_DELIVERY', 'project_delivery', 'reported_action', 'conditional_pressure',
     '项目退出范围、原始回应、并网和采购安排是否改变'),
    ('grid_constraint', r'\b(?:grid|power|electricity|permit)\b.{0,100}\b(?:delay\w*|constraint|shortage)|\b(?:delay\w*|constraint)\b.{0,70}\b(?:grid|power)',
     'theme_evidence', 'AI_INFRA_DELIVERY', 'power_access', 'reported_risk', 'conditional_pressure',
     '可靠的接电容量、并网与投产日期，而非仅看是否找到新承租方'),
    ('assessment_agreement', r'\b(?:sign(?:s|ed|ing)?|agreement)\b.{0,110}\b(?:assess|evaluat\w*|feasibility|proposed)\b.{0,110}\b(?:reactor|project|capacity)',
     'verify_change', 'AI_INFRA_DELIVERY', 'future_power_capacity', 'preliminary_assessment', 'conditional_support',
     '是否有最终投资、许可和建设安排；评估协议不等于已投产'),
    ('financing_tension', r'\b(?:debt|bond|borrowing|financing|financial)\b.{0,100}\b(?:yields?|cost|available|obligations?|pressure)|\b(?:project financing)\b',
     'theme_evidence', 'AI_INFRA_DELIVERY', 'funding_availability', 'attributed_financial_context', 'mixed',
     '新融资条款、现金流、建设和采购；债券收益率不等于新借款票息'),
    ('equipment_expectation', r'\bsold[- ]out\b.{0,70}\b(?:chip|equipment)|\b(?:chip|semiconductor)\b.{0,80}\b(?:orders?|equipment)\b.{0,100}\b(?:capex|sold[- ]out)',
     'theme_evidence', 'AI_INFRA_DELIVERY', 'equipment_demand_expectation', 'attributed_viewpoint', 'conditional_support',
     '厂商订单与交付是否验证分析师预期；设备紧张不等于存储产品利润已提高'),
    ('memory_process', r'\b(?:process|base die)\b.{0,110}\b(?:high.bandwidth|memory|manufactur\w*)|\b(?:high.bandwidth|HBM)\b.{0,110}\b(?:process|base die)',
     'theme_evidence', 'MEMORY_STORAGE', 'product_manufacturing', 'reported_product_path', 'unknown',
     '公司是否确认产品分工、量产、成本和供货；不要将HBM外推为SNDK闪存订单'),
    ('industry_price', r'\b(?:fiber|memory|DRAM|NAND|HBM|flash|storage)\b.{0,90}\b(?:prices?|costs?)\b.{0,100}\b(?:forecast|rise|rising|increas\w*|pressure|fivefold)|\b(?:prices?|costs?)\b.{0,80}\b(?:memory|fiber)',
     'theme_evidence', 'PRODUCT_PRICING', 'product_price_expectation', 'attributed_forecast', 'unknown',
     '实际成交价格、供货和利润是否验证预测；不能把预测当已实现价格'),
    ('customer_cost_demand', r'\b(?:smartphone|handset|phone)\b.{0,200}\b(?:shipments?|demand)\b.{0,180}\b(?:fell|fall|declin\w*|cost|pressure)|\b(?:memory|storage) costs?\b.{0,180}\b(?:shipments?|demand)',
     'theme_evidence', 'MEMORY_STORAGE', 'downstream_demand', 'reported_estimate', 'conditional_counter',
     '终端出货、成本归因及产品口径；终端缩量不等于HBM订单已下降'),
    ('supply_commitment', r'\b(?:supply commitments?|minimum contract revenue|contract book|supply constraints|shortage)\b|\boutput\b.{0,100}\bcommitted\b',
     'theme_evidence', 'MEMORY_STORAGE', 'supply_or_commitment', 'attributed_supply_context', 'conditional_support',
     '产品、期限、客户提货和合同兑现；存量合同不是新订单或保证收入'),
    ('competition_supply_risk', r'\b(?:Samsung|China|Chinese rivals|competitors?)\b.{0,120}\b(?:capacity|threat|production|supply)|\b(?:capacity|production)\b.{0,90}\b(?:Samsung|China|Chinese)',
     'theme_evidence', 'MEMORY_STORAGE', 'competition_supply_risk', 'attributed_competition_risk', 'conditional_counter',
     '竞争产能是否实际投放及对应产品；受访观点不是供给已宽松的证明'),
    ('quantified_operations', r'\b(?:revenue|shipments?|production|capacity|inventory|guidance)\b.{0,100}\b(?:raised|cut|increas\w*|fell|grew|declin\w*|forecast)\b|\b(?:raises?|raised|cuts?|cut|reports?|reported)\b.{0,90}\b(?:guidance|revenue|shipments?|production)\b',
     'verify_change', 'COMPANY_OPERATIONS', 'operating_outlook', 'reported_operating_context', 'unknown',
     '首次披露、期间、单位和公司口径；预测与已实现数字分开'),
    ('business_agreement', r'\b(?:sign\w*|announc\w*|agree\w*)\b.{0,130}\b(?:agreement|collaborat\w*|partnership|licen[cs]\w*|contract)\b',
     'verify_change', 'COMPANY_OPERATIONS', 'commercial_arrangement', 'reported_agreement', 'unknown',
     '当事方、签署或评估阶段、商业范围和规模'),
)


def recall_signals(source: dict) -> list[dict]:
    """Recall precise excerpts, including useful evidence beneath price headlines."""
    text = source.get('title', '')+'\n'+source.get('quote', '')
    result = []
    for key, pattern, route, theme, variable, kind, direction, check in _RECALL:
        match = re.search(pattern, text, re.I)
        if not match:
            continue
        # Generic company guidance is useful only with concrete operating detail.
        if key == 'quantified_operations' and not re.search(r'\d|\b(?:company|management|reported|guidance)\b', text, re.I):
            continue
        if key == 'quantified_operations' and re.search(r'\b(?:likely to report|ahead of earnings|will report|analysts? (?:expect|estimat|forecast)|estimates? of)\b', text, re.I):
            if not re.search(r'\b(?:company|management)\b.{0,60}\b(?:raises?|raised|cuts?|cut|revises?|revised)\b.{0,40}\bguidance\b', text, re.I):
                continue
        quote = source.get('quote') if re.search(pattern, source.get('quote') or '', re.I) else source['title']
        products = [p for p,pat in (('HBM',r'\bHBM\b|high.bandwidth'), ('DRAM',r'\bDRAM\b'),
                    ('NAND',r'\bNAND\b|\bflash\b'), ('FIBER',r'\bfiber\b')) if re.search(pat,text,re.I)]
        if theme == 'PRODUCT_PRICING':
            theme = 'MEMORY_STORAGE' if any(p in products for p in ('HBM','DRAM','NAND')) or re.search(r'\bmemory\b',text,re.I) else 'AI_INFRA_DELIVERY'
        if key == 'financing_tension' and not re.search(r'CoreWeave|neocloud|\bAI\b|data.cent(?:er|re)',text,re.I):
            theme = 'COMPANY_OPERATIONS'
        if key == 'supply_commitment' and not (_PRODUCT.search(text) or re.search(r'Micron|SanDisk',text,re.I)):
            theme = 'COMPANY_OPERATIONS'
        if key == 'competition_supply_risk' and not (_PRODUCT.search(text) or re.search(r'Micron|SanDisk|Hynix',text,re.I)):
            continue
        if key == 'quantified_operations' and re.search(r'\b(?:smartphone|handset|phone)\b',text,re.I):
            route,theme = 'theme_evidence','MEMORY_STORAGE'
        result.append({'kind':key,'destination':route,'theme':theme,'economic_variable':variable,
            'classification':kind,'direction':direction,'fact_quote':quote,
            'product_scope':products or ['UNSPECIFIED'], 'next_verification':check})
    return result


def normalize_ai_groups(raw: dict, *, allowed_sources: dict, input_titles: dict) -> dict:
    """An overlong list is not a negative value judgment. Validate per group."""
    accepted, rejected = [], []
    groups = raw.get('groups') if isinstance(raw,dict) else None
    if not isinstance(groups,list):
        return {'status':'UNAVAILABLE','groups':[],'rejected':[{'reason':'groups_not_list'}]}
    for index, group in enumerate(groups):
        if not isinstance(group,dict) or not isinstance(group.get('source_ids'),list):
            rejected.append({'index':index,'reason':'invalid_group'});continue
        ids = []
        for aid in group['source_ids']:
            if (isinstance(aid,str) and aid in allowed_sources and aid in input_titles
                    and input_titles[aid] == allowed_sources[aid].get('title')):
                ids.append(aid)
            else:
                rejected.append({'index':index,'article_id':str(aid)[:100],'reason':'not_bound_to_original_model_input'})
        if ids:
            accepted.append({**group,'source_ids':list(dict.fromkeys(ids)),
                'origin':'old_cached_ai_headline_nomination','not_fact_confirmation':True})
    return {'status':'OLD_CACHE_VALIDATED' if accepted else 'UNAVAILABLE','groups':accepted,'rejected':rejected,
            'excess_groups_preserved':len(groups)>4,'new_ai_calls':0}


def review_ai_prose(text: str) -> list[dict]:
    """Adopted local review guards; no changes to live decisions or model weights."""
    checks = (
        ('product_scope',r'(?:SanDisk|SNDK)[^。.!?]{0,100}(?:HBM|高带宽)|(?:HBM|高带宽)[^。.!?]{0,100}(?:SanDisk|SNDK)',
         'SNDK的NAND不能用HBM订单验证；保留原文并要求人工纠错'),
        ('yield_coupon',r'(?:15%|15％)[^。.!?]{0,80}(?:新借款|借款票息|全部债务成本)|(?:新借款|借款票息)[^。.!?]{0,80}(?:15%|15％)',
         '区分二级市场收益率与发行票息/实际新增融资成本'),
        ('grid_falsifier',r'(?:新承租方|替代投资方)[^。.!?]{0,100}(?:解释被削弱|电力.{0,10}解决|属个案)',
         '新租户不证明并网障碍消失；须看接电和投产信息'),
        ('price_causality',r'反弹会迅速回吐|没有订单下修.{0,40}需求.{0,10}确认',
         '股价不是经营因果验收，也不能由缺少反证推出需求确认'),
    )
    findings=[]
    for code,pattern,reason in checks:
        for match in re.finditer(pattern,text,re.I):
            span=match.group()
            if code=='product_scope' and re.search(r'不能|不应|不是|不等于|不可|单独|另看',span):
                continue
            if code=='yield_coupon' and re.search(r'不是|不等于|不能当',span):
                continue
            findings.append({'error_type':code,'quote':span,'reason':reason,'policy_version':ENGINE_POLICY})
    return findings


def intelligence_candidates(analysis: dict, *, cached_groups: dict | None = None) -> list[dict]:
    """One derived record per original Story. Every rejection remains inspectable."""
    selection = {r['article_id']:r for r in analysis.get('selection',[])}
    nominated = {aid for g in (cached_groups or {}).get('groups',[]) for aid in g['source_ids']}
    output=[]
    rank={name:index for index,name in enumerate(DESTINATIONS)}
    for story in analysis['stories']:
        sources=story['sources'];review=story['review'];decision=story['decision']
        signals=[{**x,'article_id':s['article_id']} for s in sources for x in recall_signals(s)]
        old_reason=review.get('reason','unknown')
        unavailable = not sources or any(not s.get('known_at') or not s.get('content_version') or not s.get('quote') for s in sources)
        old = old_reason == 'explicit_old_fact_recap'
        if unavailable: route,reason='unavailable','missing_bound_version_time_or_excerpt'
        elif old: route,reason='read_low_increment','explicit_old_fact_kept_as_background'
        elif review.get('tier')=='MAJOR':route,reason='urgent_major','existing_major_rule_preserved'
        elif signals:
            route=min((s['destination'] for s in signals),key=rank.get);reason='concrete_recall:'+','.join(dict.fromkeys(s['kind'] for s in signals))
        elif review.get('tier')=='WORTH_VERIFY':route,reason='verify_change','existing_verification_candidate_preserved'
        elif any(s['article_id'] in nominated for s in sources):route,reason='read_low_increment','headline_nomination_without_grounded_operating_detail'
        else:route,reason='read_low_increment','no_concrete_operating_increment_in_saved_excerpt'
        # Weak nominations are retained as disagreements, not granted a push route.
        if not signals and re.search(r'\b(?:stocks? to buy|target price|price target|net worth|millionaire|best stocks|could.{0,30}merg|potential merger|pledges?|will give)\b',story['title'],re.I):
            route,reason='read_low_increment','rating_marketing_pledge_or_speculation_without_operating_increment'
        headline_visible = not unavailable
        prior_selected=any(selection.get(s['article_id'],{}).get('selected') for s in sources)
        output.append({'story_id':story['story_id'],'representative_article_id':story['representative_article_id'],
            'title':story['title'],'destination':route,'reason':reason,'source_records':sources,
            'signals':signals,'previous_review':{'tier':review.get('tier'),'reason':old_reason,'action':decision['action']},
            'existing_research_explanation':review.get('fact_summary') or review.get('impact') or '',
            'existing_verification_gap':review.get('unknown') or '',
            'previous_ai_selected':prior_selected,'ai_headline_visible':headline_visible,
            'ai_status':'old_cached_nomination' if any(s['article_id'] in nominated for s in sources) else 'NOT_RUN',
            'ai_nomination_not_fact_confirmation':True,
            'company_roles':review.get('company_roles',{}),'event_phases':review.get('phases',[]),
            'economic_variables':list(dict.fromkeys(x['economic_variable'] for x in signals)),
            'themes':list(dict.fromkeys(x['theme'] for x in signals)),
            'direct_indirect_status':'use_existing_roles_or_unknown_no_inferred_orders',
            'novelty':'old_background' if old else 'not_established_as_first_disclosure',
            'source_independence':'UNKNOWN','policy_version':ENGINE_POLICY,
            'notification_status':'not_enqueued_by_engine','origin':'free_local_recall'+('+old_cached_ai' if any(s['article_id'] in nominated for s in sources) else ''),
            'new_model_calls':0,'added_recall':not prior_selected and route in {'urgent_major','verify_change','theme_evidence'},
            'retained_for_tte_research':bool(signals) and route!='unavailable',
            'formal_votes_added':0})
    return sorted(output,key=lambda r:(rank[r['destination']],not r['added_recall'],r['story_id']))
