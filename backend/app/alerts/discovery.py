"""Opt-in discovery review over existing decisions; no production registration."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import json
import re
from typing import Mapping
from urllib.parse import urlsplit

from app.alerts.decision import AlertDecision, explicitly_mentioned_symbols
from app.models.news import NewsItem


@dataclass(frozen=True)
class DiscoveryReview:
    tier: str
    reason: str
    article_id: str
    story_id: str
    symbols: tuple[str, ...]
    fact_quote: str
    impact: str
    unknown: str
    source_url: str | None
    known_at: str
    disagreement: dict | None
    fingerprint: str
    indirect: bool = False
    company_roles: dict = field(default_factory=dict)
    phases: tuple[dict, ...] = ()
    published_at: str | None = None
    known_at_quality: str = "upper_bound"
    update_relation: dict = field(default_factory=dict)
    fact_summary: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _names(symbol: str, context: Mapping) -> list[str]:
    row = context.get(symbol, {})
    aliases = row.get("aliases", [])
    if isinstance(aliases, str):
        aliases = [aliases]
    return [symbol, str(row.get("company", "")), *aliases]


def _has(text: str, name: str) -> bool:
    return bool(name and re.search(r"(?<![\w])" + re.escape(name) + r"(?![\w])", text, re.I))


def _entity_name(prefix: str, context: Mapping) -> str:
    prefix=re.split(r'\b(?:is in talks|in talks|plans? to|seeks? to|is considering|has agreed to|agrees? to)\b',
                    prefix,flags=re.I)[0].strip(' ,:-')
    matches=[]
    for symbol in context:
        for name in _names(symbol,context):
            if name and re.match(re.escape(name)+r'(?!\w)',prefix,re.I):
                matches.append(name)
    if matches:
        return max(matches,key=len)
    return re.sub(r'\s*\([^)]*\)','',prefix).strip(' ,:-')


def company_roles(item: NewsItem, context: Mapping) -> dict:
    text = item.title + '\n' + (item.raw_text or '')
    action = re.search(r'\b(?:joins?|signs?|signed|struck|announces?|acquires?|buys?|purchases?|agree[sd]?)\b', item.title, re.I)
    roles = {}
    joint=[]
    if action:
        prefix=item.title[:action.start()].strip()
        if re.search(r'\bagree[sd]?\b',action.group(),re.I) and re.search(r'\b(?:contract|licen[cs]e|settlement|agreement|deal)\b',text,re.I):
            joint=[_entity_name(p,context) for p in re.split(r'\s+and\s+|\s+&\s+',prefix,flags=re.I)]
            joint=[p for p in joint if p]
        actor = _entity_name(prefix,context) if not joint else joint[0]
        if actor and len(actor) <= 90:
            roles['source_actor'] = {'role':'co_party' if len(joint)>1 else 'actor','name':actor,'quote':item.title,'basis':'headline'}
        for index,party in enumerate(joint[1:],1):
            roles['source_co_party_'+str(index)]={'role':'co_party','name':party,'quote':item.title,'basis':'explicit joint agreement headline'}
    comparison = re.search(r'\b(?:compared (?:with|to)|versus|vs\.?|like|joins?.{0,90}in holding)\b', item.title,re.I)
    for symbol in item.related_symbols:
        names = _names(symbol,context)
        title_matches = [n for n in names if _has(item.title,n)]
        body_matches = [n for n in names if _has(item.raw_text or '',n)]
        role, basis = 'unknown', 'provider tagging alone does not prove a role'
        if title_matches or body_matches:
            role,basis='mentioned','named in supplied article; action role not established'
            if comparison and not any(_has(item.title[:comparison.start()],n) for n in names):
                basis='comparison is not the action subject'
            elif action and any(_has(item.title[:action.start()],n) for n in names):
                role,basis=('co_party','explicit joint agreement headline') if len(joint)>1 else ('actor','explicit headline action subject')
            elif action and re.search(r'\b(?:deal|agreement|contract|licen[cs]e)\b',text,re.I):
                for n in names:
                    party=re.search(r'\b(?:with|to|from|and)\s+'+re.escape(n)+r'(?!\w)',item.raw_text or '',re.I)
                    if party:
                        role,basis='counterparty','explicit named transaction counterparty in body'
                        break
                if role=='mentioned' and re.search(r'\b(?:with|to|from)\b',item.title[action.end():],re.I):
                    role,basis='unknown','headline names possible counterparty; full body party identity is unconfirmed'
            elif re.search(r'\bbenefit\w*.{0,60}\b'+re.escape(symbol)+r'\b',text,re.I):
                role,basis='beneficiary','beneficiary wording; not proof of a contract party'
            if role in {'unknown','mentioned'} and not comparison:
                if any(re.search(re.escape(n)+r'(?!\w)[^.!?]{0,55}\b(?:announced|signed|completed|struck|raised|expects)\b',item.raw_text or '',re.I) for n in names if n):
                    role,basis='actor','explicit named body action subject'
        roles[symbol]={'role':role,'quote':item.title if title_matches else (item.raw_text or '')[:400], 'basis':basis}
        if role=='unknown' and title_matches and action and re.search(r'\b(?:with|to|from)\b',item.title[action.end():],re.I):
            roles[symbol]['headline_supported_counterparty_candidate']=True
            roles[symbol]['confirmation_status']='body_identity_incomplete_or_unconfirmed'
    return roles


def event_phases(item: NewsItem) -> tuple[dict, ...]:
    text=item.title+'\n'+(item.raw_text or '')
    phases=[]
    rules=(
        ('completed_or_closed',r'\b(?:announces? completion|has completed|completed its|has closed|closed the)\b'),
        ('signed_definitive_agreement',r'\b(?:definitive agreement|sign(?:s|ed)?|struck)\b'),
        ('agreement_reached',r'\bagree[sd]?\b[^.!?]{0,100}\b(?:licen[cs]e|contract|settlement)\b'),
        ('regulatory_approval_pending',r'\b(?:pending|subject to|awaiting|requires?).{0,90}\b(?:approv\w*|regulat\w*)'),
        ('rumor_or_reported_talks',r'\b(?:in talks|negotiations|early talks|could be valued)\b'),
        ('intention_or_proposal',r'\b(?:proposes?|proposal|intends? to)\b'),
        ('new_material_revision',r'\b(?:denies|denied|correction|revised terms)\b'),
    )
    for phase,pattern in rules:
        m=re.search(pattern,text,re.I)
        if m:
            start=text.rfind('\n',0,m.start())+1
            end=text.find('\n',m.end())
            phases.append({'phase':phase,'quote':text[start:end if end>=0 else len(text)][:700]})
    if not phases:
        phases.append({'phase':'recap_without_new_fact' if recap_evidence(item) else 'unknown_stage',
                       'quote':recap_evidence(item) or ''})
    return tuple(phases)


def recap_evidence(item: NewsItem) -> str | None:
    """A dated old disclosure alone is insufficient when another new stage is explicit."""
    body=item.raw_text or ''
    headline=item.title
    historical_headline=re.search(r'\b(?:recap|looking back|previously|last (?:year|month)|what .{0,50}(?:raised|announced|signed))\b',headline,re.I)
    new_headline_stage=re.search(
        r'\b(?:announces? completion|has completed|completed its|completes (?:its|the)|has closed|closes? (?:its|the)|'
        r'signs?|signed|denies|denied|revises|revised (?:guidance|terms)|corrects|updates? (?:guidance|terms)|'
        r'(?:raises|increases|amends|cuts)\s+(?:(?:its|the)\s+)?(?:offer|purchase price|deal value|merger consideration|contract value)|'
        r'raises\s+(?:FY\s*\d+\s+)?(?:revenue\s+)?(?:guidance|forecast|outlook))\b',headline,re.I)
    months='January February March April May June July August September October November December'.split()
    dated_headline=re.search(r'\b(?:signed|completed|announced|raised|revised|cut)\b[^.!?]{0,130}\bon ('+'|'.join(months)+r') (\d{1,2}), (20\d{2})',headline,re.I)
    if dated_headline and new_headline_stage and dated_headline.start() <= new_headline_stage.start():
        try:
            event_date=datetime(int(dated_headline[3]),months.index(dated_headline[1].title())+1,int(dated_headline[2]),tzinfo=item.published_at_utc.tzinfo)
            historical_headline=historical_headline or item.published_at_utc-event_date>timedelta(hours=72)
        except ValueError:
            pass
    if new_headline_stage and not historical_headline:
        return None
    if re.search(r'\b(?:today|now|newly|has completed|completion|definitive agreement|denies|denied|correction|revised again)\b',body,re.I):
        return None
    dated=re.search(r'\b(?:raised|cut|announced|released|reported)\b[^.!?]{0,130}\bon ('+'|'.join(months)+r') (\d{1,2}), (20\d{2})',body,re.I)
    recap=re.search(r'\b(?:since (?:the close|that|then)|looking back|what management raised|previously reported results)\b',body,re.I)
    if not dated or not recap:
        return None
    try:
        at=datetime(int(dated[3]),months.index(dated[1].title())+1,int(dated[2]),tzinfo=item.published_at_utc.tzinfo)
        if item.published_at_utc-at>timedelta(hours=72):return dated.group(0)
    except ValueError:
        pass
    return None


def apply_recap_guard(item: NewsItem, decision: AlertDecision, *, enabled: bool = False) -> AlertDecision:
    if not enabled or decision.action not in {'BREAKING','MATERIAL_UPDATE'}:
        return decision
    try:
        quote=recap_evidence(item)
        if quote:
            return decision.model_copy(update={'action':'SILENT','reason_if_not_pushed':'explicit_dated_recap_without_new_fact',
                'uncertainty_zh':'已明确为旧披露回顾；未发现新阶段。原文依据：'+quote[:180]})
    except Exception:
        pass
    return decision


def _stale_fact(item: NewsItem) -> bool:
    text = item.title + " " + (item.raw_text or "")
    # An explicit new event stage can coexist with an old background disclosure.
    if re.search(r"\b(?:announces? completion|has completed|completed its)\b", text, re.I):
        return False
    if re.search(r"\b(?:signs|denies|revises|corrects|completes)\b", item.title, re.I):
        return False
    if re.search(r"\b(?:today|newly|now)\b[^.!?]{0,100}\b(?:signed|completed|denied|denies|revised|corrected)\b", text, re.I):
        return False
    raw = item.raw_text or ""
    months = "January February March April May June July August September October November December".split()
    names = {name.casefold(): n for n, name in enumerate(months, 1)}
    names.update({name[:3].casefold(): n for n, name in enumerate(months, 1)})
    date_pattern = r"\bon (" + "|".join(sorted(names, key=len, reverse=True)) + r")\.?\s+(\d{1,2})(?:,\s*(20\d{2})|\s+(20\d{2}))?\b"
    old_disclosure, recent_disclosure = False, False
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", raw):
        match = re.search(date_pattern, sentence, re.I)
        if not match or not re.search(r"\b(?:set|raised|cut|announced|signed|released|reported|disclosed|issued|gave)\b", sentence, re.I):
            continue
        if re.search(r"\b(?:will|may|might|could|plans? to)\s+(?:\w+\s+){0,3}(?:set|raise|cut|announce|sign|release|report|disclose|issue|give)\b", sentence, re.I):
            continue
        try:
            published = item.published_at_utc
            explicit_year = match[3] or match[4]
            month = names[match[1].casefold()]
            year = int(explicit_year) if explicit_year else published.year
            if not explicit_year and month > published.month:
                # A recent December disclosure in January is clear; other
                # future-looking month/day expressions remain unresolved.
                if published.month <= 3 and month >= 10:
                    year -= 1
                else:
                    continue
            event_date = datetime(year, month, int(match[2]), tzinfo=published.tzinfo)
            if published - event_date > timedelta(hours=72):
                old_disclosure = True
            elif timedelta(0) <= published - event_date:
                recent_disclosure = True
        except ValueError:
            continue
    return not recent_disclosure and (old_disclosure or bool(re.search(r"\b(?:a while ago|looking back|previously reported results)\b", raw, re.I)))


def _verification_lead(item: NewsItem) -> tuple[str, str, str, str] | None:
    body = item.raw_text or ""
    if (re.search(r"\bexpand(?:ed|s|ing)?\b[^.!?\n]{0,90}\b(?:deal|agreement|partnership)\b", body, re.I)
            and not re.search(r"\b(?:could|may|might|would|plans? to)\b[^.!?]{0,45}\bexpand\b", body, re.I)):
        quote = next(part.strip() for part in re.split(r"(?<=[.!?])\s+", body)
                     if re.search(r"\bexpand(?:ed|s|ing)?\b.{0,90}\b(?:deal|agreement|partnership)\b", part, re.I))
        return ("合作范围变化可能影响产品触达；商业规模尚未证实",
                "条款、生效日期、首次披露和收入贡献待核", "cooperation_expansion", quote)
    if (re.search(r"\b(?:Q[1-4]|FY\s?20\d{2}|fiscal\s+20\d{2})\b", body, re.I)
            and re.search(r"\brevenue\b[^.!?\n]{0,70}\b(?:will|expects?|forecast|guidance|target)\b", body, re.I)
            and re.search(r"\d+(?:\.\d+)?\s*%", body)):
        return ("原文给出带期间和数值的经营展望，口径仍待核",
                "币种、同比或环比基期、首次披露与官方原文待核", "quantified_outlook", body)
    if (re.search(r"\b(?:launch(?:es|ed)|introduc(?:es|ed)|rolls? out|deploy(?:s|ed))\b", item.title, re.I)
            and re.search(r"\b(?:fleet|deployment|rollout|operations?|service|availability|units)\b", body, re.I)
            and re.search(r"\b(?:increasing|increased|available|operating|deployed|entered|began)\b", body, re.I)
            and not re.search(r"\bconcept\b|\bno\s+(?:units?|vehicles?)\b[^.!?]{0,50}\b(?:entered|deployed|operating)\b|\bnot\s+(?:yet\s+)?(?:available|deployed|operating)\b", body, re.I)):
        return ("原文出现产品部署变化线索；规模与正式商业运营状态未证",
                "投放数量、许可、可用范围、实际运营阶段和商业影响待核", "deployment_change", body)
    return None


def _impact(text: str) -> tuple[str, str] | None:
    # Describes a concrete exposure, not a price target or trading judgment.
    rules = (
        (r"\b(?:denies|denied).{0,110}\b(?:talks|acquisition|deal)", "否认交易谈判会改变此前线索的可信度；不等于新的收购", "需核对公司原始回应与否认范围"),
        (r"\b(?:signed|definitive agreement).{0,120}\b(?:acquire|buy|acquisition)", "确定收购协议可能改变经营边界及资本义务；不等于已交割", "监管、交割条件与最终完成时间需核实"),
        (r"\b(?:in talks|negotiat\w*).{0,100}\b(?:acquire|buy|acquisition)|\b(?:acquire|buy|acquisition).{0,100}\b(?:talks|negotiat\w*)", "并购谈判可能改变业务边界与资金安排", "尚未签约；交易估值、条款和交割条件需核实"),
        (r"\b(?:sign\w*|struck|enter\w*).{0,100}\b(?:supply (?:deal|agreement)|deal to supply)|\bsupply (?:deal|agreement).{0,100}\b(?:sign\w*|struck|enter\w*)", "供应协议可能改变客户或供应链安排；目标公司可能是交易对方", "完整条款、目标公司角色与实际经营影响需核实"),
        (r"\b(?:strike authorization|authoriz\w*.{0,100}strike|strike.{0,60}authoriz\w*)\b", "劳资进展可能影响生产安排；授权本身不等于停工", "是否实际停工及产量影响未知"),
        (r"\b(?:flood|flooding|delay|force majeure|permit).{0,200}\b(?:project|data.center)|\b(?:project|data.center).{0,200}\b(?:flood|flooding|delay|force majeure|permit)", "大型项目执行线索可能影响建设、履约和资本开支预期", "实际延期、成本及合同影响仍需核实"),
        (r"\b(?:financing|funding).{0,80}\b(?:talks|negotiat)|\b(?:talks|negotiat).{0,80}\b(?:financing|funding)", "融资谈判可能改变资本结构与资金安排", "最终签约、规模和稀释条款未知"),
        (r"\b(?:sign|agree|enter|commit)\w*.{0,180}\b(?:power|energy|license|licence|settlement|contract)|\b(?:power|license|licence|settlement).{0,180}\b(?:sign|agree|enter|commit)\w*", "协议进展可能改变长期经营义务、成本或关键权利", "经济重要性、履约和完整条款需核实"),
        (r"\b(?:customer|orders?|supply|production|inventory|pricing|demand).{0,90}\b(?:major|new|cut|rise|strong|tight|cancel|shortage|increase)|\b(?:major|new|strong|tight).{0,90}\b(?:customer|orders?|supply|demand)", "供需或客户进展可能改变经营预期", "持续性、规模和实际经营影响未知"),
        (r"\b(?:outlook|forecast|expects).{0,100}\b(?:billion|million)|\b(?:billion|million).{0,100}\b(?:outlook|forecast)", "经营展望提供了新的预期依据；不是已实现收入", "实现时间、前提与实际兑现未知"),
        (r"\b(?:breach|cyberattack|bankruptcy|recall|investigation)\b", "风险披露可能影响客户、合规或持续经营", "新披露范围与既有通知相比是否新增仍需核实"),
    )
    for pattern, impact, unknown in rules:
        if re.search(pattern, text, re.I):
            return impact, unknown
    return None


def assess_discovery(
    item: NewsItem, legacy: AlertDecision, *, story_id: str, known_at: datetime | None,
    raw_ai: AlertDecision | None = None, symbol_context: Mapping | None = None,
    enabled: bool = False, novelty_allows: bool = True,
    indirect_basis: str | None = None,
) -> DiscoveryReview:
    """Review cached outcomes. Unexpected failure returns original decision tier.

    indirect_basis must be a verbatim article relationship, not provider tagging.
    New candidates require caller-supplied original Story and version-bound known_at.
    """
    context = symbol_context or {}
    text = item.title + "\n" + (item.raw_text or "")
    symbols = tuple(legacy.primary_symbols or (raw_ai.primary_symbols if raw_ai else []))
    quote = text[:800]
    major = legacy.action in {"BREAKING", "MATERIAL_UPDATE"}
    tier, reason = ("MAJOR" if major else "NO_NOTIFY"), "legacy_passthrough"
    impact, unknown = legacy.why_it_matters_zh, legacy.uncertainty_zh or "完整来源及重要性仍需核实"
    disagreement = None
    indirect = False
    stamp=known_at.isoformat() if isinstance(known_at,datetime) else 'UNKNOWN'
    timing_quality='upper_bound' if known_at is not None else 'unknown'
    summary = ""
    try:
        if enabled:
            if not story_id or (known_at is not None and known_at.tzinfo is None):
                raise ValueError("original Story and aware version-bound known_at required")
            ai = raw_ai or legacy
            if raw_ai and (raw_ai.action != legacy.action or legacy.rule_id):
                disagreement = {"rule_or_policy": legacy.action, "rule_id": legacy.rule_id,
                                "model": raw_ai.action, "reason": raw_ai.reason_if_not_pushed}
            symbols = tuple(ai.primary_symbols or legacy.primary_symbols)
            if not symbols:
                symbols = tuple(sorted(explicitly_mentioned_symbols(item, item.related_symbols, symbol_context=context)))
            mentioned = explicitly_mentioned_symbols(item, list(symbols), symbol_context=context)
            # A comparison boundary may have no watchlist actor before it.
            marker = re.search(r"\b(?:joins?(?=.{0,100}\bin holding\b)|compared (?:with|to)|versus|vs\.?|like)\b", item.title, re.I)
            comparison_wrong = bool(marker and any(not any(_has(item.title[:marker.start()], name) for name in _names(s, context)) for s in symbols))
            indirect = bool(indirect_basis and indirect_basis in text and len(indirect_basis) >= 12)
            if indirect and not mentioned:
                symbols = tuple(s for s in item.related_symbols if _has(indirect_basis, s) or any(_has(indirect_basis, n) for n in _names(s, context)))
            ungrounded = not symbols or set(symbols) - set(item.related_symbols) or (set(symbols) - mentioned and not indirect)
            prose = ai.new_fact_zh + " " + ai.fact_detail_zh
            stage_error = (
                (re.search(r"\b(?:strike authorization|no walkout|no shutdown)\b", text, re.I) and re.search(r"已(?:经)?(?:停工|停产|中断生产)", prose))
                or (re.search(r"\b(?:talks|negotiations|considering)\b", text, re.I) and re.search(r"已(?:经)?(?:正式)?(?:签约|签署|达成协议)", prose) and not re.search(r"\b(?:signed|definitive agreement)\b", text, re.I))
                or (re.search(r"\b(?:expects|forecast|outlook)\b", text, re.I) and re.search(r"已(?:经)?(?:实现|录得).{0,15}(?:营收|收入)", prose))
            )
            url = urlsplit(item.url or "")
            traceable = url.scheme in {"https", "http"} and bool(url.netloc) and item.source.lower() != "unknown"
            property_only = bool(re.search(r"\b(?:campus|property|headquarters)\b", text, re.I) and re.search(r"\b(?:acquired|bought|purchase)\b", text, re.I) and not re.search(r"\b(?:billion|megawatt|gigawatt|MW|GW|material capacity|major expansion)\b", text))
            significance = _impact(text)
            verification = (_verification_lead(item) if raw_ai and raw_ai.action == "REVIEW_PENDING"
                            and item.id in raw_ai.evidence_ids and raw_ai.new_fact_zh else None)
            # Price scenarios and portfolio commentary do not establish a new
            # company event; underlying industry facts are still available to TTE.
            commentary = bool(re.search(r"\b(?:buy(?:ing)? opportunity|buy .{0,30}stock|invested|worth in|history says|once said|earnings caution|what does .{0,50}offer)\b", item.title, re.I))
            conditional_price = bool(re.search(r"\bshares? could (?:decline|rise|fall)|\bscenarios?\b", item.raw_text or "", re.I))
            if commentary or conditional_price:
                significance = None
            if significance and significance[0].startswith("供需") and not re.search(r"\b(?:announc|report|disclos|sign|back|authoriz|cut|cancel|rais|increas|expand)\w*\b", text, re.I):
                significance = None
            commentary_guidance = (legacy.rule_id == 'guidance_change'
                and re.search(r"\b(?:how to play|stock is surging|buying opportunity)\b", item.title, re.I)
                and not (re.search(r"\b(?:guidance|forecast|outlook|revenue targets?).{0,60}[$\d]|[$\d].{0,60}\b(?:guidance|forecast|outlook|revenue targets?)", item.raw_text or '', re.I)
                         and re.search(r'\b(?:FY\s?20\d{2}|fiscal\s+20\d{2}|Q[1-4]\s?20\d{2}|20\d{2})\b',item.raw_text or '',re.I)))
            if comparison_wrong or ungrounded:
                tier, reason = "NO_NOTIFY", "subject_action_not_supported"
            elif stage_error:
                tier, reason = ("WORTH_VERIFY" if traceable and significance else "NO_NOTIFY"), "model_stage_not_supported"
                if significance:
                    impact,unknown=significance
            elif _stale_fact(item):
                tier, reason = "NO_NOTIFY", "explicit_old_fact_recap"
            elif not novelty_allows:
                tier, reason = "NO_NOTIFY", "original_novelty_blocked"
            elif property_only:
                tier, reason = "NO_NOTIFY", "property_materiality_not_evidenced"
            elif commentary_guidance and traceable:
                tier, reason = "WORTH_VERIFY", "guidance_commentary_delta_unverified"
                impact, unknown = "标题提到指引变化，可能影响经营预期；片段未给出具体增量", "实际数值、期间与事实日期尚未核实；不能当作刚发生的指引上调"
            elif major and re.search(r"\b(?:in talks|early talks|financing talks|negotiations)\b", text, re.I) and significance:
                tier, reason = "WORTH_VERIFY", "negotiation_stage_not_signed"
                impact, unknown = significance
            elif major and not indirect:
                tier, reason = "MAJOR", "existing_major_protected"
            elif traceable and item.raw_text and significance:
                tier, reason = "WORTH_VERIFY", "concrete_traceable_candidate"
                impact, unknown = significance
            elif traceable and verification:
                tier, reason = "WORTH_VERIFY", "grounded_pending_verification"
                impact, unknown, kind, quote = verification
                actor = "/".join(symbols)
                if kind == "cooperation_expansion":
                    summary = f"报道提到{actor}的合作安排有所扩展；条款与商业规模尚待核实。"
                elif kind == "quantified_outlook":
                    summary = f"原文给出{actor}带期间和百分比的营收展望；币种、基期及首次披露仍待核。"
                else:
                    summary = f"标题报道{actor}推出产品，摘要提到部署变化；规模与是否正式商业运营仍待核。"
            else:
                tier, reason = "NO_NOTIFY", "candidate_lacks_concrete_increment_or_impact"
            if disagreement:
                disagreement["review_resolution"] = reason
            if known_at is None:
                if tier=='MAJOR':tier='WORTH_VERIFY'
                unknown+='；历史首次获知时点UNKNOWN，不能证明当时立即通知或提前发现'
        key = f"{story_id}|{tier}|{quote}|{impact}" if enabled else f"{story_id}|legacy"
        fingerprint = hashlib.sha256(key.encode()).hexdigest()[:24]
        review = DiscoveryReview(tier, reason, item.id, story_id, symbols, quote, impact, unknown,
                               item.url, stamp, disagreement, fingerprint, indirect,known_at_quality=timing_quality)
        if enabled:
            from dataclasses import replace
            roles=company_roles(item,context)
            if indirect_basis and indirect:
                for s in symbols:
                    if roles.get(s,{}).get('role') in {'unknown','mentioned'}:
                        roles[s]={'role':'indirect','quote':indirect_basis,'basis':'caller supplied exact relationship; causality unverified'}
            review=replace(review,company_roles=roles,phases=event_phases(item),published_at=item.published_at_utc.isoformat(),
                update_relation=candidate_update_relation(review,item),fact_summary=summary)
        return review
    except Exception as error:
        return DiscoveryReview("MAJOR" if major else "NO_NOTIFY", "discovery_unavailable:" + type(error).__name__,
                               item.id, story_id, tuple(legacy.primary_symbols), quote, legacy.why_it_matters_zh,
                               unknown, item.url, stamp, disagreement, "", False,known_at_quality=timing_quality)


def format_discovery(review: DiscoveryReview, *, source: str) -> str:
    label = "值得核实" if review.tier == "WORTH_VERIFY" else "重大事件候选"
    role_labels={'actor':'动作主体','co_party':'共同当事方','counterparty':'交易对方','beneficiary':'受益方','indirect':'间接关联','mentioned':'仅提及','unknown':'角色待核'}
    phase_labels={'completed_or_closed':'已完成阶段','signed_definitive_agreement':'已签确定协议（非已交割）',
        'regulatory_approval_pending':'部分交易待审批','rumor_or_reported_talks':'报道中的谈判（未签约）',
        'intention_or_proposal':'意向或提案','recap_without_new_fact':'旧闻回顾无新事实','unknown_stage':'阶段待核'}
    phase_labels['new_material_revision']='报道中的修正/否认（需核原始回应）'
    phase_labels['agreement_reached']='协议已达成（签署/生效范围待核）'
    roles = '; '.join(f"{v.get('name',k)}：{role_labels.get(v.get('role'),'待核')}"
                      for k,v in review.company_roles.items()
                      if k in review.symbols or k.startswith('source_') or v.get('role') in {'co_party','counterparty'}) or '未复核'
    actor=review.company_roles.get('source_actor',{}).get('name') or '/'.join(review.symbols) or '报道所指公司'
    stages={p['phase'] for p in review.phases}
    sentence='原文出现具体经营或交易线索；主体、规模及新事实仍需核实。'
    if review.fact_summary:
        sentence = review.fact_summary
    if 'rumor_or_reported_talks' in stages:
        target=re.search(r'\b(?:acquire|buy)\s+(?:(?:artificial intelligence|AI|software)\s+(?:startup|start-up)\s+)?([A-Z][\w-]+)',review.fact_quote,re.I)
        sentence=f'媒体报道{actor}正在洽谈'+(f'收购{target[1]}' if target else '交易安排')+'；尚未签约。'
    elif 'completed_or_closed' in stages:
        sentence=f'原文宣布{actor}的此前安排已进入完成阶段；不能再仅按旧计划回顾处理。'
    elif 'regulatory_approval_pending' in stages:
        sentence=f'原文称{actor}已签协议，但其中部分交易仍待监管批准，不等于全部完成。'
    elif any(v.get('role')=='co_party' for v in review.company_roles.values()):
        parties=[v['name'] for k,v in review.company_roles.items() if k.startswith('source_') and v.get('name')]
        sentence='与'.join(parties)+'共同达成原文所述协议安排；范围与履行条件仍需核实。'
    elif 'signed_definitive_agreement' in stages:
        sentence=f'原文称{actor}达成协议安排；签约不代表已经交割或履约。'
    if any(v.get('headline_supported_counterparty_candidate') for v in review.company_roles.values()):
        sentence+=' 标题指向交易对方，正文身份信息仍不完整。'
    evidence=next((p['quote'] for p in review.phases if p.get('quote')),review.fact_quote).replace('\n',' ')[:180]
    return (f"🟠 {'/'.join(review.symbols)}｜{label}｜截至{review.known_at}"
            f"\n事件：{sentence}"
            f"\n为什么关注（推断）：{review.impact[:220]}"
            f"\n证据：{source}｜{evidence}\n{review.source_url or '链接缺失'}"
            f"\n确定性：媒体/原文报道；经营影响为推断{'；目标公司仅间接关联' if review.indirect else ''}"
            f"\n仍缺/主要未知：{review.unknown[:220]}"
            f"\n角色：{roles}"
            f"\n阶段：{', '.join(phase_labels.get(p['phase'],'阶段待核') for p in review.phases) or '未知'}"
            f"\n原始发布时间：{review.published_at or '未知'}\n系统known_at：{review.known_at}（{review.known_at_quality}，非最早到达证明）"
            f"\n关联主题：暂无（候选展示不自动归主题）"
            f"\nStory ID：{review.story_id}")


def candidate_notification_key(review: DiscoveryReview, item: NewsItem) -> str:
    """Bound repeat research reminders, without altering or merging Story records.

    Labor authorization is a candidate topic digest, max one per company/day.
    A later actual shutdown belongs to a different stage and original major path.
    This is a notification quota, not proof that two source events are identical.
    """
    if review.tier == "WORTH_VERIFY" and "授权本身不等于停工" in review.impact:
        topic = f"labor-authorization|{'/'.join(sorted(review.symbols))}|{item.published_at_utc.date()}"
        return "research-topic:" + hashlib.sha256(topic.encode()).hexdigest()[:24]
    if '并购谈判' in review.impact or (review.company_roles and re.search(r'\b(?:acquire|buy)\b',item.title,re.I)):
        target = re.search(r"\b(?:acquire|buy)\s+(?:(?:artificial intelligence|AI|software)\s+(?:startup|start-up)\s+)?([A-Z][\w-]+)", item.title, re.I)
        if target:
            topic = f"acquisition-candidate|{'/'.join(sorted(review.symbols))}|{target[1].lower()}"
            return 'research-topic:' + hashlib.sha256(topic.encode()).hexdigest()[:24]
    return review.story_id


def candidate_update_relation(review: DiscoveryReview, item: NewsItem) -> dict:
    amounts=set()
    text=review.fact_quote if review.fact_summary else item.title+'\n'+(item.raw_text or '')
    for m in re.finditer(r'(?P<currency>US\$|\$|USD|EUR|KRW|CNY)\s*(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>billion|million|bln|bn|B\b|m\b)?',text,re.I):
        currency='USD' if m['currency'].upper() in {'$','US$','USD'} else m['currency'].upper()
        scale={'billion':10**9,'bln':10**9,'bn':10**9,'b':10**9,'million':10**6,'m':10**6}.get((m['unit'] or '').lower(),1)
        number=(Decimal(m['number'])*scale).normalize()
        amounts.add(f'{currency}:{number:f}')
    phases=[p['phase'] for p in event_phases(item)]
    facts={'amounts':sorted(amounts),'phases':phases}
    revision=hashlib.sha256(repr(facts).encode()).hexdigest()[:24]
    return {'derived_event_id':candidate_notification_key(review,item),'material_update_id':revision,
            'amounts':sorted(amounts),'phase':phases,'original_story_id':review.story_id,
            'relation_status':'candidate_relation_not_formal_story_merge'}


def candidate_carrier(review: DiscoveryReview, item: NewsItem, *, previous_summary: str | None = None) -> AlertDecision | None:
    """Use existing event revisions, with explicit caller-supplied prior state; no new store."""
    if review.tier not in {'MAJOR','WORTH_VERIFY'} or review.known_at_quality=='unknown':
        return None
    relation=candidate_update_relation(review,item)
    fields={'amounts':relation['amounts'],'phase':relation['phase']}
    summary='candidate-v1:'+json.dumps(fields,sort_keys=True,separators=(',',':'))
    action='BREAKING'
    if previous_summary:
        if previous_summary==summary:return None
        if not previous_summary.startswith('candidate-v1:'):return None
        try:prior=json.loads(previous_summary.removeprefix('candidate-v1:'))
        except (ValueError,TypeError):return None
        prior_amounts=set(prior.get('amounts') or [])
        current_amounts=set(fields['amounts'])
        comparable=(not prior_amounts or {v.split(':')[0] for v in prior_amounts}=={v.split(':')[0] for v in current_amounts})
        amount_change=bool(current_amounts and current_amounts!=prior_amounts and comparable)
        phase_change=fields['phase']!=prior.get('phase') and fields['phase']!=['unknown_stage']
        if not amount_change and not phase_change:return None
        action='MATERIAL_UPDATE'
    return AlertDecision(action=action,primary_symbols=list(review.symbols),event_type='候选审查',
        new_fact_zh=summary,fact_detail_zh=review.fact_quote[:500],why_it_matters_zh=review.impact,
        uncertainty_zh=review.unknown,evidence_ids=[item.id],analysis_mode='ai',status_label='待公司确认',
        material_change_from_previous='同一派生研究候选的新金额/阶段；非独立事件' if action=='MATERIAL_UPDATE' else None)
