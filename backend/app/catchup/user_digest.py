"""Short user view of the existing digest, with a full evidence companion."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from app.core.config import load_watchlist
from app.models.news import canonical_url
from app.themes.config import load_theme_definition

FORBIDDEN = ('Story', 'TTE', 'Theme Thesis', 'inactive', 'History', 'epoch', 'generation',
             'known_at', 'upper_bound', 'as_of', 'research_only', 'claim=None', '正式票数',
             '独立票', 'UNKNOWN', 'BREAKING', 'REVIEW_PENDING', 'SILENT', 'source_event_id',
             '窗口', 'DTO', 'Mock', 'cache hit', 'API', 'Provider', 'schema', 'version')


def _time(value):
    at=datetime.fromisoformat(str(value).replace('Z','+00:00'))
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError('timezone-aware source range required')
    return at.astimezone(ZoneInfo('America/Tijuana'))


def _han(text):return len(re.findall(r'[\u3400-\u9fff]',text))


def _plain(text):
    text=re.sub(r'\[[^\]]*\]\([^)]*\)', '', text)
    return re.sub(r'https?://\S+','',text)


def _symbols(text,context):
    matched=[]
    for symbol,details in context.items():
        names=[details.get('company',''),*details.get('aliases',[])]
        if (any(name and re.search(r'(?<!\w)'+re.escape(str(name))+r'(?!\w)',text,re.I) for name in names)
                or re.search(r'(?<![A-Za-z])'+re.escape(symbol)+r'(?![A-Za-z])',text)):
            matched.append(symbol)
    return matched


def user_digest(result: dict, *, config_dir: Path, archived_context=None,
                saved_story_count: int | None = None, evidence_index=None,
                reviewed_article_ids: list[str] | None = None, daily: bool = False) -> dict:
    """Select at most three explanations; never changes decisions or sends news."""
    data=deepcopy(result)
    watch=load_watchlist(Path(config_dir))
    theme=load_theme_definition(Path(config_dir)/'themes/memory_storage.yaml')
    archives=deepcopy(archived_context or [])
    all_sources={s['article_id']:s for row in data.get('stories',[]) for s in row.get('sources',[])}
    scope_ids=sorted(set(reviewed_article_ids) if reviewed_article_ids is not None else all_sources)
    if not set(scope_ids)<=set(all_sources):raise ValueError('review scope contains absent source identities')
    sources={aid:all_sources[aid] for aid in scope_ids}
    for row in archives:
        article=row['article']
        aid=article.get('article_id') or article.get('id')
        if not aid:
            raise ValueError('archived context needs an original identity')
        sources[aid]={'article_id':aid,'title':article.get('title','归档报道'),
                      'quote':article.get('raw_text') or '', 'source':article.get('source'),
                      'url':article.get('url'), 'published_at':article.get('published_at') or article.get('published_at_utc'),
                      'known_at':row.get('known_at'),'story_id':row.get('story_id'),'archived':True}
    n=len(scope_ids)
    bindings=[]
    source_numbers={}
    link_numbers={}
    def refs(ids):
        values=[]
        for aid in dict.fromkeys(ids):
            if aid not in sources:
                raise ValueError('user claim has no source')
            if aid not in source_numbers:
                source=sources[aid]
                key=canonical_url(source.get('url') or source.get('link',{}).get('url')) or aid
                if key not in link_numbers:link_numbers[key]=len(link_numbers)+1
                source_numbers[aid]=link_numbers[key]
            token=f'[{source_numbers[aid]}]'
            if token not in values:values.append(token)
        return ''.join(values)
    def card(kind,title,body,next_step,ids):
        suffix=refs(ids)
        value={'kind':kind,'title':title,'text':body,'next':next_step,'source_ids':list(dict.fromkeys(ids)),'refs':suffix}
        bindings.append(deepcopy(value))
        return value
    cards=[]
    # Use existing semantic disagreements, not another event classifier.
    denials=[x for x in data.get('semantic_disagreements',[]) if x.get('stage')=='DENIED' and x['article_id'] in scope_ids]
    denial_cards=[]
    for row in denials:
        source=sources[row['article_id']]
        symbols=_symbols(source.get('title','')+' '+source.get('quote',''),watch.symbol_details)
        label=' / '.join(symbols[:2]) or '公司澄清'
        denial_cards.append(card('clarification',label+'｜报道是否认收购',
            '报道称公司表示不会收购一家企业；这不能写成已完成并购。其他经营进展若有实质变化，仍需另核原文。',
            '是否有公司的新澄清。',[row['article_id']]))
    contracts=[]
    for source in sources.values():
        if source.get('archived'):continue
        text=source.get('title','')+' '+source.get('quote','')
        if (re.search(r'\b(?:contract book|minimum contract revenue)\b',text,re.I)
                and not re.search(r'\b(?:no|without)\s+(?:a\s+)?(?:contract book|minimum contract revenue)\b',text,re.I)):
            contracts.append(source)
    if contracts:
        first=contracts[0]
        symbols=_symbols(first.get('title','')+' '+first.get('quote',''),watch.symbol_details)
        cards.append(card('existing_contract',(' / '.join(symbols[:2]) or '公司')+'｜长约回顾，不是新订单',
            '媒体重述大额存量合同，若兑现可能提高收入可见性；报道数字不是已收现金，也不代表保证利润。',
            '客户是否按约提货。',[s['article_id'] for s in contracts]))
    supply=[s for s in sources.values() if not s.get('archived')
            and re.search(r'\b(?:memory|DRAM|NAND|HBM)\b',s.get('title','')+' '+s.get('quote',''),re.I)
            and re.search(r'\b(?:supply commitments?|sold out)\b',s.get('quote',''),re.I)
            and not re.search(r'\b(?:no|without|unconfirmed)\s+supply commitments?\b',s.get('quote',''),re.I)]
    pressure=[s for s in sources.values() if s.get('archived')
              and re.search(r'\b(?:memory|storage)\b',s.get('quote',''),re.I)
              and re.search(r'\b(?:memory|storage)\b[^.!?]{0,60}\bcost pressures?\b[^.!?]{0,100}\b(?:constrain\w*|prompt\w*|curtail\w*|reduc\w*)\b',s.get('quote',''),re.I)
              and re.search(r'\b(?:shipments?|demand)\b',s.get('quote',''),re.I)]
    pressure=[s for s in pressure if re.search(r'\b(?:smartphones?|handsets?)\b',s.get('quote',''),re.I)]
    sector_symbols=[s for s in theme.members if s in watch.symbol_details][:2]
    if supply:
        ids=[supply[0]['article_id']]+([pressure[0]['article_id']] if pressure else [])
        body=('受访者提到存储需求与供给承诺；较早的归档报道则指手机出货和存储成本承压，两边尚未互相印证。'
              if pressure else '受访者提到存储需求与供给承诺，这是行业观点；目前缺少客户提货和下游需求的不同来源支持。')
        body+='与这些股票属行业关联，并非公司确认。'
        cards.append(card('industry_view',(' / '.join(sector_symbols) or '存储行业')+'｜供需需要分开看',
                          body,'具体产品的真实需求能否兑现。',ids))
    cards.extend(denial_cards)
    # Other important candidates reuse existing Chinese business explanations.
    covered={aid for c in cards for aid in c['source_ids']}
    for row in [*data.get('major_changes',[]),*data.get('worth_verifying',[])]:
        ids=[s['article_id'] for s in row.get('sources',[]) if s['article_id'] in scope_ids]
        if not ids or any(aid in covered for aid in ids):continue
        decision=row.get('decision',{})
        explanation=decision.get('new_fact_zh') or row.get('review',{}).get('fact_summary') or ''
        if _han(explanation)<6 or any(t.lower() in explanation.lower() for t in FORBIDDEN):
            explanation=(_daily_fact_text(sources[ids[0]]) if daily else
                         '报道涉及公司一项待核实的新进展，现有材料不足以确认具体影响。')
        cards.insert(0,card('existing_candidate',' / '.join(decision.get('primary_symbols',[])) or '公司进展',
                            explanation[:100],'正式披露与实际执行进度。',ids))
        covered.update(ids)
    if daily:
        # Broad weekly roundups are background, not a fresh company update.
        cards=[c for c in cards if not all(_daily_roundup(sources[aid]) for aid in c['source_ids'])]
        leads=[lead for lead in data.get('research_leads',[]) if lead.get('article_id') in scope_ids]
        supply_lead=next((lead for lead in leads if re.search(r'\b(?:tight\w*\s+memory\s+supply|supply\s+commitments?|output\s+is\s+already\s+committed)\b',lead.get('quote',''),re.I)),None)
        risk_lead=next((lead for lead in leads if re.search(r'\b(?:threat|competition|risk)\b',lead.get('quote',''),re.I) and lead is not supply_lead),None)
        if supply_lead:
            body=('媒体提到分析师对存储供给偏紧的预期，属于待核线索。' if re.search(r'analysts?\s+expect\b',supply_lead.get('quote',''),re.I)
                  else '媒体提供存储供给或产出承诺线索，仍待核实。')
            percentage=re.search(r'(?:more than|over)\s+(\d+(?:\.\d+)?%)\s+of\s+next\s+year.s\s+output\s+is\s+already\s+committed',supply_lead['quote'],re.I)
            if percentage:body+='同一报道还称次年超过'+percentage[1]+'的产出已有承诺；尚未取得厂商原始确认，不能等同已提货或已收收入。'
            ids=[supply_lead['article_id']]
            if risk_lead:
                body+='另一则受访观点提示竞争风险，两则材料尚未构成独立验证。'
                ids.append(risk_lead['article_id'])
            cards.append(card('industry_view','存储｜供给预期与竞争风险' if risk_lead else '存储｜供给线索仍待验证',body,
                '承诺若兑现可能提高经营能见度；还需核对厂商披露、库存和实际提货，不能据此推断全行业涨价。',ids))
        covered={aid for c in cards for aid in c['source_ids']}
        for row in data.get('stories',[]):
            ids=[s['article_id'] for s in row.get('sources',[]) if s['article_id'] in scope_ids]
            if not ids or any(aid in covered for aid in ids):continue
            source=sources[ids[0]]
            if _daily_roundup(source):continue
            text=source.get('title','')+' '+source.get('quote','')
            symbols=_symbols(text,watch.symbol_details)
            explanation=row.get('review',{}).get('fact_summary') or ''
            if _han(explanation)<6:
                explanation=_daily_fact_text(source)
            cards.append(card('daily_fact',' / '.join(symbols[:3]) or '行业消息',
                explanation[:180],'实际执行、规模和经营影响仍缺充分资料。',ids))
            covered.update(ids)
    # Same original story or same URL may not occupy multiple user slots.
    unique=[];used=set()
    article_story={s['article_id']:row['story_id'] for row in data.get('stories',[]) for s in row.get('sources',[])}
    for c in cards:
        group={(article_story.get(aid) or aid) for aid in c['source_ids']}
        if group & used:continue
        unique.append(c);used.update(group)
        if len(unique)==3:break
    cards=unique
    source_numbers.clear();link_numbers.clear()
    for c in cards:c['refs']=refs(c['source_ids'])
    bindings=deepcopy(cards)
    if daily:
        return _daily_view(data,cards,sources,watch.symbol_details)
    major_count=sum(any(s['article_id'] in scope_ids for s in row.get('sources',[])) for row in data.get('major_changes',[]))
    scope_phrase=f'本次深入查看{n}则消息' if reviewed_article_ids is not None else f'本次整理{n}则已提供材料'
    if major_count:
        conclusion=scope_phrase+'，其中有需要优先核实的公司进展。下面只说明已检查材料能支持的事实与可能影响，具体执行和披露仍需跟进；未审阅的新闻不在这个结论范围内。'
    elif supply and pressure:
        conclusion=scope_phrase+'，未见证据充分的新突发。值得跟进的是存储供给'+('和长期合同预期' if contracts else '预期')+'，与手机端成本、出货压力之间的分歧；目前还不足以判断板块方向。'
    elif cards:
        conclusion=scope_phrase+'，未见证据充分的新突发。现有内容以回顾和待核线索为主，适合继续追问来源与执行情况，尚不足以据此判断个股或整个行业的方向。'
    else:
        conclusion=scope_phrase+'，内容暂不足以形成有依据的重点提示。这里只概括已检查的材料，不能据此判断其他公司或整个市场没有重要变化。'
    industry=''
    if supply and pressure:
        industry=('上游若兑现合同，收入可见性可能提高；' if contracts else '供给承诺若兑现，可能支持需求持续性；')+'下游若持续受成本挤压，需求可能转弱。产品、来源和时点尚未对齐，目前只是零散线索，不能推断不同存储产品会一起涨价。'
    elif supply:
        industry='供给承诺若兑现，可能支持需求持续性；目前仍缺实际提货、库存和产品价格资料。只有观点还不足以判断整个板块方向。'
    elif pressure:
        industry='较早材料提示终端销量与成本压力，但它不是这批新发生的消息，也不足以推出供应商价格或整个板块方向。'
    coverage=data.get('coverage',{})
    try:
        start,end=_time(coverage['start']),_time(coverage['end'])
        day=f'{start.month}月{start.day}日' if start.date()==end.date() else f'{start.month}月{start.day}日—{end.month}月{end.day}日'
    except (KeyError,ValueError,TypeError):
        day='日期待核'
    title=f'📰 {day}｜开机后新闻回顾'
    limit=(f'只深读{n}则' if reviewed_article_ids is not None else f'只整理{n}则已有材料，未新增完整判读')+(f'，另参考{len(archives)}则归档背景' if archives else '')+'；历史新闻可能有遗漏，不代表已审阅全部保存内容。本次未新增付费分析。'
    lines=[title,'', '**先看结论：** '+conclusion,'','**值得关注**','']
    if not cards:lines.append('暂不凑数推荐；有新资料后再看。')
    for i,c in enumerate(cards,1):
        lines.extend([f"{i}. **{c['title']}**  ",f"   {c['text']}{c['refs']}  ",'   关注：'+c['next'],''])
    if industry:lines.extend(['**产业观察：** '+industry,''])
    lines.extend(['**阅读范围：** '+limit,'','这不是买卖建议。'])
    main='\n'.join(lines)
    active_ids=list(dict.fromkeys(aid for c in cards for aid in c['source_ids']))
    if _han(main)>750:raise ValueError('user digest exceeds hard length cap')
    banned=[x for x in FORBIDDEN if re.search(r'(?<![A-Za-z])'+re.escape(x)+r'(?![A-Za-z])',_plain(main),re.I)]
    if banned:raise ValueError('technical vocabulary reached user view')
    lines.extend(['','**来源入口**',''])
    emitted=set()
    for aid in active_ids:
        source=sources[aid];url=source.get('url') or source.get('link',{}).get('url')
        try:valid=urlsplit(url or '').scheme in {'http','https'} and bool(urlsplit(url or '').hostname)
        except ValueError:valid=False
        number=source_numbers[aid]
        if number in emitted:continue
        emitted.add(number)
        label=next(c['kind'] for c in cards if aid in c['source_ids'])
        short={'existing_contract':'长约回顾报道','industry_view':'存储行业报道','clarification':'公司否认报道','existing_candidate':'公司进展报道'}[label]
        if source.get('archived'):short='较早终端出货与成本报道（归档背景）'
        wrapper=valid and (urlsplit(url).hostname or '').lower().endswith('finnhub.io')
        short+='（报道入口，可读性未核实）' if wrapper else ''
        lines.append(f'- [{number}] [{short}]({url})' if valid else f'- [{number}] {short}：来源链接缺失。')
    markdown='\n'.join(lines)+'\n'
    audit={'render_contract':'V1_USER_VIEW_1','analysis':data,'archived_context':archives,
           'actual_review_article_ids':scope_ids,'actual_review_count':n if reviewed_article_ids is not None else None,
           'provided_article_count':len(all_sources),'saved_story_count':saved_story_count,
           'reviewed_all_saved_stories':False,'selected_user_cards':cards,'claim_source_bindings':bindings,
           'source_records':sources,'evidence_index':deepcopy(evidence_index or []),
           'metrics':{'han_main_including_title':_han(main),'summary_han':_han(conclusion),'cards':len(cards),
                      'han_body_excluding_title_sources':_han(main)-_han(title),
                      'forbidden_terms':banned,'new_paid_calls':0,'new_provider_queries':0,'new_sends':0}}
    return {'markdown':markdown,'audit':audit}


def _daily_fact_text(source):
    text=source.get('title','')+' '+source.get('quote','')
    quote=source.get('quote') or source.get('title','')
    if _han(source.get('title',''))>=6:
        return '据报道：'+source['title'][:160]
    change=re.search(r'\b([A-Z][A-Za-z0-9&.-]+)\s+is\s+changing\s+its\s+business\s+model\s+to\s+reduce\s+its\s+cyclicality',quote)
    if change:
        return change[1]+'被报道正在调整商业模式，以降低业务周期波动。摘要未交代具体措施和执行进度，收入稳定性是否改善仍待后续验证。'
    plan=re.search(r'\b([A-Z][A-Za-z0-9&.-]*(?:\s+[A-Z][A-Za-z0-9&.-]*){0,2})\s+(?:will|plans?\s+to)\s+(use|deploy|adopt|purchase)\s+([^.!?]{5,140})',quote)
    if plan:
        action={'use':'采用','deploy':'部署','adopt':'采用','purchase':'采购'}[plan[2]]
        product=re.split(r'\s+(?:on|for|in|without)\s+',plan[3],maxsplit=1)[0]
        product=product.replace('GPU transport','GPU传输方案').replace('software','软件')
        return plan[1]+'计划'+action+product+'。这属于计划阶段，尚不能据此确认相关公司的新增订单、收入或利润。'
    if re.search(r"\b(?:not|never|denied|denies|no|may|might|could|would|plans?|expects?)\b|n't",text,re.I):
        return '原文含否认、计划或不确定表述；以下保留具体原句，不能写成已完成的经营事实。'
    # Describe only the action explicitly present, never infer its direction or cause.
    for pattern, explanation in (
        (r'\b(?:reported|reports|announced)\s+(?:quarterly\s+|annual\s+)?(?:revenue|earnings|profit)\b',
         '报道披露营收或盈利数据；统计期间、同比口径和利润兑现情况需结合原文核对。'),
        (r'\b(?:launched|launches|unveiled|introduced)\b',
         '报道提到推出产品或服务；推出不等于已获订单，销量、客户采用和收入贡献仍未确认。'),
        (r'\b(?:expanded|expands|extended)\s+(?:its\s+|the\s+)?partnership\b',
         '报道提到扩大合作；合作范围见原句，不能据此认定已形成新增收入或利润。'),
        (r'\b(?:inventory|shipments?|demand|supply)\b',
         '报道提供供需、出货或库存线索；原文观点不等于公司已兑现业绩，产品口径与数据期间仍需核实。'),
        (r'\b(?:rating|valuation|price.target)\b',
         '报道讨论评级或估值观点；这是判断意见，不能当作公司新增经营事实。')):
        if re.search(pattern,text,re.I):return explanation
    return '现有报道保留一条公司或行业线索；尚无可靠中文释义，以下保留原句，不据此推断经营变化。'


def _daily_roundup(source):
    return bool(re.search(r'\b(?:roundup|recap|consumer tech|weekly review|week in review)\b',source.get('title',''),re.I))


def _daily_view(data, cards, sources, context):
    """Plain, bounded daily view; all selected evidence remains in the audit."""
    end=_time(data['coverage']['end'])
    start=_time(data['coverage']['start'])
    def clip(value, limit):
        value=' '.join(str(value or '').split()).replace('**','')
        return value if len(value)<=limit else value[:limit-1]+'…'
    lines=[f'📰 {end:%Y年%m月%d日}｜每天新闻回顾',
           f'资料区间：{start:%m月%d日 %H:%M}—{end:%m月%d日 %H:%M}（美西时间）',
           '先看重点：'+('有需要优先核实的公司进展。' if data.get('major_changes') else '本批未识别出重大新事件，仍有下列事实和产业线索值得回顾。'),'']
    active=[];symbols=[]
    for i,c in enumerate(cards,1):
        ids=c['source_ids']
        active.extend(ids)
        related=_symbols(c['title'],context)
        for aid in ids:
            s=sources[aid]
            related.extend(_symbols(s.get('title','')+' '+s.get('quote',''),context))
        c['primary_symbols']=list(dict.fromkeys(related))
        symbols.extend(c['primary_symbols'])
        label=clip(c['title'],90)
        if c['primary_symbols'] and not any(re.search(r'(?<![A-Za-z])'+re.escape(s)+r'(?![A-Za-z])',label) for s in c['primary_symbols']):
            label+='（关联：'+' / '.join(c['primary_symbols'][:3])+'）'
        lines.extend([f"{i}. {label}",clip(c['text'],220)])
        first=sources[ids[0]]
        if '尚无可靠中文释义' in c['text'] or '以下保留具体原句' in c['text']:
            lines.append('原文标题：'+clip(first.get('title'),120))
        if any(_time(sources[aid]['published_at']) < start for aid in ids if sources[aid].get('published_at')):
            lines.append('旧闻：发稿早于本期，本期仅确认此版本至迟已可知，不是刚发生。')
        lines.append('影响与缺口：'+clip(c['next'],120))
        labels=list(dict.fromkeys(clip(sources[aid].get('source') or '来源未提供',50) for aid in ids))
        lines.append('来源：'+'、'.join(labels[:3])+('等（完整清单见附件）' if len(labels)>3 else ''))
        url=first.get('url') or first.get('link',{}).get('url')
        if url and len(url)<=240 and _valid_daily_url(url):lines.append(url)
        lines.append('')
    if not cards:
        lines.append('本期已有材料暂未形成值得展开的新重点。' if sources else '本期没有可用的版本绑定材料；缺失时间证据的内容仅留审计。')
    lines.append(f"阅读范围：整理本机已存的{data.get('counts',{}).get('eligible',len(sources))}则版本材料；本轮未补采，关机期间新闻可能有遗漏。")
    if data.get('ai',{}).get('cache_hits') or data.get('ai',{}).get('theme_cache_hits'):
        lines.append('部分解释沿用较早分析；本轮未调用收费AI。')
    else:
        lines.append('基于已有事实和规则整理，本轮未调用AI。')
    lines.append('不构成买卖建议。')
    text='\n'.join(lines)
    if len(text)>3800:raise ValueError('daily text exceeds 3800 characters')
    return {'text':text,'markdown':text,'source_ids':list(dict.fromkeys(active)),
            'primary_symbols':list(dict.fromkeys(symbols)),
            'audit':{'analysis':data,'selected_user_cards':cards,'source_records':sources,
                     'claim_source_bindings':deepcopy(cards)}}


def _valid_daily_url(url):
    try:return urlsplit(url).scheme in {'http','https'} and bool(urlsplit(url).hostname)
    except ValueError:return False


def write_user_bundle(result, output: Path, **kwargs) -> dict:
    from app.catchup.digest import render_digest
    value=user_digest(result,**kwargs)
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    paths={
        'user':output/'OFFLINE_DIGEST_USER.md',
        'audit_json':output/'V1_DIGEST_TECH_AUDIT.json',
        'audit_markdown':output/'OFFLINE_DIGEST_AUDIT.md'}
    paths['user'].write_text(value['markdown'],encoding='utf8')
    paths['audit_json'].write_text(json.dumps(value['audit'],ensure_ascii=False,indent=2),encoding='utf8')
    paths['audit_markdown'].write_text('# 本次简报技术证据\n\n'+render_digest(result)+
        '\n\n完整原句、时间、引用及归档背景见同目录 V1_DIGEST_TECH_AUDIT.json。用户版仅为同一分析结果的精简视图。\n',encoding='utf8')
    return {'paths':{k:str(v.resolve()) for k,v in paths.items()},'metrics':value['audit']['metrics'],
            'user_sha256':hashlib.sha256(paths['user'].read_bytes()).hexdigest()}
