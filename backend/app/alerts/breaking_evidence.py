"""Evidence contract shared by market candidates and the last delivery exit.

Pure, bounded extraction from the NewsItem already acquired by the collector.
Unrecognised/ambiguous events remain review candidates; no network or state.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from app.alerts.decision import AlertDecision
from app.models.news import NewsItem

VERSION = "breaking-evidence-1"
NOTIFY = {"BREAKING", "MATERIAL_UPDATE"}
INTERNAL = re.compile(r"报道涉及|新闻标题或摘要|ai_disabled|AI 状态|Provider\s*时间未知|可能改变经营预期|股权或债务融资", re.I)
MONEY = r"(?:US)?\$\s*\d[\d,]*(?:\.\d+)?\s*(?:billion|million|bn\b|[bm]\b)"


@dataclass(frozen=True)
class EventFact:
    kind: str
    actors: tuple[tuple[str, str], ...]
    action: str
    stage: str
    money: tuple[str, ...]
    share_counts: tuple[str, ...]
    par_values: tuple[str, ...]
    quote: str
    evidence_field: str
    source_id: str
    url: str
    content_version: str
    published_at: str
    acquired_at: str
    importance: str
    headline: str
    impact: str
    watch: str
    eligible: bool = True
    reason: str = ""
    provider_received_at: str | None = None
    source_updated_at: str | None = None
    details: tuple[dict, ...] = ()

    def audit(self) -> dict:
        return {"contract": VERSION, **asdict(self)}


def money_zh(literal: str) -> str:
    m = re.search(r"([\d,]+(?:\.\d+)?)\s*(billion|million|bn|b|m)\b", literal, re.I)
    if not m:
        raise ValueError("scaled_usd_required")
    value = Decimal(m[1].replace(",", "")) * (Decimal(10) if m[2].lower() in {"billion", "bn", "b"} else Decimal("0.01"))
    return f"{value.normalize():f}亿美元"


def _money_claims(text: str) -> set[Decimal]:
    values = set()
    for match in re.finditer(r"(?:(?:US)?\$\s*)(\d[\d,]*(?:\.\d+)?)\s*(billion|million|bn\b|[bm]\b)?|(\d+(?:\.\d+)?)\s*(万亿|亿|万)?美[元金]", text, re.I):
        number = Decimal((match[1] or match[3]).replace(",", ""))
        scale = (match[2] or match[4] or "").lower()
        values.add(number * {"billion": 10**9, "bn": 10**9, "b": 10**9,
                            "million": 10**6, "m": 10**6, "万亿": 10**12, "亿": 10**8, "万": 10**4}.get(scale, 1))
    return values


def _clean_actor(value: str) -> str:
    value = re.sub(r"\s*\([^)]*\)", "", value)
    value = re.split(r",\s+a leading\b", value, flags=re.I)[0]
    return re.sub(r"\s+(?:today )?announced that it$", "", value, flags=re.I).strip(" ,\n")


def _has_actor(text: str, name: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I))


def actor_symbols(fact: EventFact, context: dict) -> list[str]:
    names = "\n".join(name for _, name in fact.actors)
    exact_issuer = (fact.evidence_field == 'title' and fact.kind in {'financing_plan','bond_orderbook'}) or fact.kind in {'company_acquisition','issuer_offering','guidance_revision','project_execution','contract_nonrenewal','contract_agreement','guidance_outlook','executive_governance'}
    if fact.kind=='cybersecurity_breach' and any(d['key']=='data_scope' and d['value']=='employee_personal_data' for d in fact.details):
        exact_issuer=True
    def entity(value):
        value = re.sub(r'(?:,?\s+(?:Inc\.?|Incorporated|Corp\.?|Corporation|Ltd\.?|Limited|PLC))+$','',value,flags=re.I)
        return re.sub(r'[^a-z0-9\u4e00-\u9fff]','',value.casefold())
    result = []
    for symbol, detail in context.items():
        aliases = detail.get("aliases", [])
        if isinstance(aliases, str):
            aliases = [aliases]
        if any((any(entity(actor)==entity(str(name)) for _,actor in fact.actors) if exact_issuer else _has_actor(names,str(name)))
               for name in [symbol, detail.get("company", ""), *aliases] if name):
            result.append(symbol)
    return result


def fact_identity(fact: EventFact) -> tuple:
    """Typed comparison inside an existing Story; never a replacement Story ID."""
    if fact.kind == 'partner_business_restriction':
        # Reprints can vary company suffixes and "reduce exposure" wording.
        # Keep the same issuer, reported stage and affected customer market.
        def entity(name):
            name = re.sub(r'(?:,?\s+(?:Inc\.?|Incorporated|Corp\.?|Corporation|Ltd\.?|Limited|PLC))+$', '', name, flags=re.I)
            return re.sub(r'[^a-z0-9]', '', name.casefold())
        markets = tuple(m.casefold() for m in re.findall(r'\b([A-Z][a-z]+) customers\b', fact.quote))
        action_quote = re.split(r',?\s+(?:the )?(?:Financial Times|Reuters|Bloomberg|Wall Street Journal) reported\b', fact.quote, maxsplit=1)[0]
        quantities = tuple(re.findall(r'\b\d[\d,.]*(?:\s*(?:billion|million|%))?', action_quote))
        return fact.kind, tuple((role, entity(name)) for role,name in fact.actors), fact.stage, markets, fact.money, quantities
    if fact.kind.startswith("company_acquisition") or fact.kind == "acquisition_talks":
        return fact.kind, tuple((r, n.casefold()) for r, n in fact.actors), fact.stage, fact.money
    if fact.kind == 'contract_cancelled':
        return fact.kind, tuple((r, n.casefold()) for r, n in fact.actors), fact.stage, tuple(money_zh(v) for v in fact.money)
    if fact.kind != "issuer_offering":
        return fact.kind, re.sub(r"\s+", " ", fact.quote).strip().casefold()
    roles = tuple(sorted((role, re.sub(r"[^a-z0-9]", "", name.lower())) for role, name in fact.actors))
    shares = []
    for literal in fact.share_counts:
        count = Decimal(re.search(r"[\d,.]+", literal)[0].replace(",", ""))
        shares.append(count * (1_000_000 if "million" in literal.lower() else 1))
    return fact.kind, roles, fact.stage, tuple(sorted(money_zh(v) for v in fact.money)), tuple(sorted(set(shares))), fact.headline


def extract_event(item: NewsItem) -> EventFact | None:
    body = item.raw_text or ""
    text = item.title + "\n" + body
    url = item.url or ""
    try:
        parsed_url = urlsplit(url)
    except ValueError:
        return None
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        return None
    base = dict(source_id=item.id, url=url, content_version=item.content_version(),
                published_at=item.published_at_utc.isoformat(),
                acquired_at=(item.persisted_at_utc or item.fetched_at_utc).isoformat(),
                provider_received_at=item.provider_received_at_utc.isoformat() if item.provider_received_at_utc else None,
                source_updated_at=item.source_updated_at_utc.isoformat() if item.source_updated_at_utc else None)

    def fact(kind, actors, action, stage, quote, headline, impact, watch, *, amount=(), importance="", eligible=True, reason="", field="raw_text", details=()):
        return EventFact(kind=kind, actors=tuple(actors), action=action, stage=stage,
                         money=tuple(amount), quote=quote, evidence_field=field,
                         share_counts=tuple(re.findall(r"\b[\d,.]+\s*(?:million\s+)?(?:series A\s+)?depositary shares", quote, re.I)),
                         par_values=tuple(re.findall(r"par value\s+\$[\d.]+\s+per share", quote, re.I)),
                         importance=importance, headline=headline, impact=impact, watch=watch,
                         eligible=eligible, reason=reason, details=tuple(details), **base)

    # Specific translated wire headlines can contain a complete reported fact.
    wire_headline = (item.provider == 'moomoo' and item.source in {'MT Newswires', 'Benzinga', '道琼斯'}
                     and urlsplit(url).hostname == 'www.moomoo.com'
                     and re.fullmatch(r'/hans/news/post/\d+', urlsplit(url).path))
    if wire_headline:
        issuer = r'(?P<issuer>[A-Za-z][A-Za-z .&-]{0,60}?)'
        amount = r'\$(?P<amount>\d+(?:\.\d+)?)亿'
        planned = re.fullmatch(r'据(?P<agency>彭博社|路透社)报道[，,:：]\s*' + issuer
            + r'计划通过发行(?P<currency>欧元|美元)债券筹集(?:高达|最多)' + amount + r'(?:的)?资金[。.]?', item.title)
        bids = re.fullmatch(r'(?P<agency>彭博社|路透社)报道[:：]\s*' + issuer + r'获得' + amount
            + r'的(?P<currency>欧元|美元)债券投资者投标[。.]?', item.title)
        matched = planned or bids
        if matched:
            name, number, currency = matched['issuer'].strip(), matched['amount'], matched['currency']
            normalized_amount = f"${Decimal(number)/10:f} billion"
            if planned:
                return fact('financing_plan', (('issuer', name),), '披露债券融资计划', 'announced_planned', item.title,
                    f"{item.source}转述{matched['agency']}：{name}计划发行{currency}债券，拟筹资上限为{number}亿美元；尚非定价或资金到账。",
                    f'{currency}债券部分的筹资上限提供了融资结构的新信息；不能与同一融资计划的总额再次相加。',
                    '发行公告、币种原额及折算口径、实际定价和最终募集金额。',
                    amount=(normalized_amount,), importance='明确发行主体、币种、计划上限及报道归因', field='title')
            return fact('bond_orderbook', (('issuer', name),), '披露债券投标规模', 'reported_bids', item.title,
                f"{item.source}转述{matched['agency']}：{name}的{currency}债券获得{number}亿美元口径的投资者投标；这是认购需求，不是实际募集到账。",
                '投标规模反映市场认购意向；在最终发行额和定价公布前，不能据此计算到账资金或超额认购倍数。',
                '最终发行规模、收益率及投标金额的原币种口径。',
                amount=(normalized_amount,), importance='明确发行主体、债券币种及投标规模', field='title')

    trusted = (item.source.casefold() in {"benzinga", "reuters", "bloomberg", "dow jones", "financial times", "wall street journal"}
               or urlsplit(url).hostname in {"www.benzinga.com", "www.reuters.com", "www.bloomberg.com", "www.morningstar.com", "www.wsj.com", "www.ft.com"})
    # Syndicated articles retain their named publisher in the URL; a generic
    # aggregator hostname alone is not a credibility signal.
    parsed = urlsplit(url)
    syndicated = parsed.hostname in {"www.tradingview.com", "in.tradingview.com"} and bool(
        re.match(r"/news/(?:reuters|zacks|gurufocus):", parsed.path))
    support = re.search(rf"^(?P<issuer>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*) has provided further clarity on its (?P<amount>{MONEY}) (?:AI )?financing arrangement with (?P<partner>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*), detailing its role in providing residual-value support for the equipment-leasing structure\.", body)
    if support and (trusted or syndicated or item.official_source is True):
        issuer, partner = support['issuer'], support['partner']
        return fact("financing_support", (("support_provider", issuer), ("counterparty", partner)), "披露融资风险承担角色", "reported_risk_support", support[0],
                    f"{issuer}披露与{partner}的{money_zh(support['amount'])}融资安排中，为设备租赁结构提供残值支持的角色。",
                    "残值支持可能带来设备价值相关风险；融资总规模不等于该公司的保证金额、已投入资金或最大损失。",
                    "支持上限、触发条件与损失承担顺序。", amount=(support['amount'],), importance="大额融资结构中新增的具体风险承担角色")
    supply = re.search(r"^(?P<issuer>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*) has begun shipping its new (?P<product>[^,.]+?) for [^,.]+? and finalized long-term supply agreements with (?P<count>\d+|two|three|four|five|six|seven|eight|nine|ten) (?P<customers>[^.]+?) customers\.", body)
    if supply and (trusted or syndicated or item.official_source is True):
        issuer = supply['issuer']
        counts = dict(zip(['two','three','four','five','six','seven','eight','nine','ten'], range(2,11)))
        count = int(supply['count']) if supply['count'].isdigit() else counts[supply['count']]
        if count >= 2:
            return fact("commercial_supply", (("supplier", issuer),), "开始出货并落实客户长约", "reported_shipments_contracts", supply[0],
                        f"{issuer}已开始出货{ supply['product']}，并与{count}家客户落实长期供应协议。",
                        "进展从产品计划推进到出货与客户协议；客户数不是订单金额，也不证明收入已确认。",
                        "供货规模、协议期限、收入贡献及履约进度。", importance="新产品实际出货及多客户长期供应安排")

    asset = re.search(r"^(?P<buyer>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*) has announced an agreement to purchase (?P<asset>property|assets|a factory|a facility) from (?P<seller>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*) for (?:a total value of )?(?P<amount>NT\$[\d.]+ billion|US\$[\d.]+ billion|\$[\d.]+ billion)\.", body)
    if asset and (trusted or urlsplit(url).hostname == "www.marketscreener.com" or item.official_source is True):
        amount = asset['amount']
        value = Decimal(re.search(r"[\d.]+", amount)[0]) * 10
        currency = "新台币" if amount.startswith("NT$") else "美元"
        buyer, seller = asset['buyer'], asset['seller']
        return fact("asset_purchase", (("buyer", buyer), ("seller", seller)), "签订资产购买协议", "asset_agreement", asset[0],
                    f"{buyer}宣布与{seller}签订资产购买协议，标的为不动产或实体资产，金额{value.normalize():f}亿{currency}。",
                    "这是资产与资本开支安排，不能解读为收购卖方公司；协议不等于交割完成。",
                    "交割条件、用途及后续资本支出。", amount=(amount,), importance="具体大额资产购买协议")

    early = re.search(r"^(?P<target>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*) shares .{0,80}?on reports (?P<buyer>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*) may acquire the (?:[a-z -]+?)(?:maker|supplier|company)(?:,|\.)", body)
    if early and trusted and re.search(r"takeover|buyout|acquisition", item.title, re.I) and all(_has_actor(item.title, early[role]) for role in ("buyer", "target")):
        buyer, target = early['buyer'], early['target']
        return fact("company_acquisition", (("buyer", buyer), ("target", target)), "媒体报道潜在收购", "reported_talks", body,
                    f"媒体报道：{buyer}可能收购{target}；本条未提供签约或公司确认信息。",
                    "潜在交易涉及控制权和买方资金安排；媒体线索仍可能变化或被否认。",
                    "双方确认或否认、谈判进展与交易条件。", importance="标题与正文共同绑定潜在收购双方")

    denial = re.search(r"^(?P<buyer>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*) denied acquisition talks with (?P<target>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*)(?: as |[.])", body)
    if denial and (trusted or item.source.casefold() == "yahoo" or item.official_source is True):
        buyer, target = denial['buyer'], denial['target']
        return fact("company_acquisition", (("buyer", buyer), ("target", target)), "否认收购谈判", "denied", body,
                    f"{buyer}否认与{target}进行收购谈判。",
                    "这是对交易线索的否认，不能继续按已签约或即将完成收购解读。",
                    "双方后续正式说明。", importance="明确双方的收购否认")

    transaction = re.search(r"^(?P<buyer>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*) (?P<action>denied reports of plans to acquire|denied plans to acquire|terminated talks to acquire|ended talks to acquire|announced a definitive agreement to acquire) (?P<target>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*)[.]?$", body.strip())
    if transaction and (trusted or item.official_source is True):
        buyer, target, verb = transaction['buyer'], transaction['target'], transaction['action']
        stage = "denied" if verb.startswith("denied") else "terminated" if verb.startswith(("terminated", "ended")) else "definitive_agreement"
        action = {"denied": "否认收购计划", "terminated": "终止收购谈判", "definitive_agreement": "宣布签署收购确定性协议"}[stage]
        return fact("company_acquisition", (("buyer", buyer), ("target", target)), action, stage, body,
                    f"{buyer}{action}，交易对方为{target}。",
                    "收购事件阶段发生变化；签约不等于交割，否认或终止意味着不能继续按交易将落地解读。",
                    "双方正式说明及后续交易条件。", importance="明确双方与并购阶段")

    # Negation/intent/forecast are facts about a claim, not a completed company action.
    normal = text.replace("’", "'").replace("â€™", "'").replace("â\x80\x99", "'")
    if re.search(r"wouldn.t acquire|would not acquire|den(?:y|ies|ied|ying|ial).{0,65}(?:acqui|interest)", normal, re.I):
        return fact("acquisition_denial", (), "否认收购", "denied", body or item.title,
                    "报道为否认收购意向，不是达成或完成收购。", "不能据此认定控制权或收购支出发生变化。",
                    "是否出现新的正式交易公告。", eligible=False, reason="acquisition_negated", field="raw_text" if body else "title")
    if re.search(r"den(?:y|ies|ied|ying|ial).{0,100}(?:investment|offering)|(?:will not|won't|would not|wouldn't) invest|no (?:investment|offering).{0,35}(?:announced|approved|completed)", normal, re.I):
        return fact("investment_denial", (), "否认投资或发行", "denied", body or item.title,
                    "现有材料否认投资或发行，不能写成已宣布投资。", "未形成新的资金承诺。",
                    "是否出现新的正式投资公告。", eligible=False, reason="investment_or_offering_negated", field="raw_text" if body else "title")
    # An already announced corporate action is not negated by a later outlook.
    # Reuse the same clause-bound fact contract before the broad forecast veto.
    from app.alerts.material_actions import extract_material_action
    concrete = extract_material_action(item, fact, money_zh)
    if concrete is not None:
        return concrete
    if re.search(r"expressed interest in purchasing|\b(?:could|may)\b.{0,65}\bdelay|earnings risk|\b(?:expects?|targets?)\b.{0,45}(?:FY\s*2[78]|revenue)|FY\s*2[78].{0,45}(?:revenue|target)", normal, re.I):
        title_forecast = bool(re.search(r"\bexpects?\b|FY\s*2[78]|earnings risk|interest in purchasing", item.title, re.I))
        return fact("outlook_or_interest", (), "观点、目标或意向", "not_committed", item.title if title_forecast else body or item.title,
                    "现有材料是预测、目标或购买意向，尚不构成已落实的经营或交易结果。",
                    "保留为研究线索，不能按已实现收入、已出资或已取消项目提醒。", "实际公司公告与兑现进度。",
                    eligible=False, reason="forecast_or_interest_not_company_execution", field="title" if title_forecast or not body else "raw_text")

    # A named financial publisher and explicit advanced negotiations suffice
    # for an orange lead; numeric deal terms are deliberately not inferred.
    talks = re.search(r"^(?P<buyer>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*) is (?:reportedly )?in (?:advanced|late-stage) (?:negotiations|discussions|talks) to (?:acquire|buy|purchase) (?:(?:optical networking company|optical equipment supplier|optical parts maker) )?(?P<target>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*)[.]?$", body.strip())
    if talks and trusted:
        buyer, target = talks['buyer'], talks['target']
        return fact("company_acquisition", (("buyer", buyer), ("target", target)), "就收购深入谈判", "reported_talks", body,
                    f"媒体报道：{buyer}正就收购{target}进行深入谈判；报道阶段为谈判，本条未提供签约或公司确认信息。",
                    "潜在交易涉及目标公司的控制权与买方资金安排；现阶段仍可能变更或终止。",
                    "公司确认或否认、正式协议与交易条件。", importance="明确双方及高级阶段收购谈判")

    # Investment and issuer offering are different actions. Never add their amounts.
    investment = re.search(rf"(?P<amount>{MONEY})\s+investment by (?P<investor>[^,;.\n]+?) in (?P<recipient>[^,;.\n]+?)[’']s equity offering", body, re.I)
    if not investment:
        investment = re.search(rf"(?P<investor>[A-Z][\w .&-]+?)\s+(?:will invest|plans? to invest)\s+(?P<amount>{MONEY})\s+in (?P<recipient>[^,;.\n]+?)[’']s equity offering", body, re.I)
    if investment and re.search(r"announc|will invest|plans? to invest", body, re.I):
        investor, recipient = _clean_actor(investment["investor"]), _clean_actor(investment["recipient"])
        amount = investment["amount"]
        collaboration = bool(re.search(r"expanded partnership|expand.{0,25}(?:collaboration|partnership)", body, re.I))
        extra = "；同时宣布扩大AI基础设施合作" if collaboration else ""
        if collaboration and "Muse" in body:
            extra = "；同时扩大围绕Muse模型家族的AI基础设施合作"
        planned = bool(re.search(r"will invest|plans? to invest", investment[0], re.I))
        headline = f"{investor}宣布拟向{recipient}股权发行投资{money_zh(amount)}" if planned else f"{investor}宣布{money_zh(amount)}的{recipient}股权投资安排"
        return fact("equity_investment", (("investor", investor), ("recipient", recipient)), "宣布股权投资", "announced_planned" if planned else "announced", body,
                    f"{headline}{extra}。",
                    f"对{recipient}，股权发行可能稀释股本；对{investor}，这是合作与投资安排，摘要未证明设备交付。认购额不能直接与发行总额相加。",
                    "投资交割及股权发行条件。", amount=(amount,), importance="明确大额股权投资与交易双方")

    issuer = re.search(r"^(?:(?:Triple-A|AAA|Aaa)[ -]rated\s+)?(?P<issuer>.+?)\s+(?:on\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\s+)?(?P<verb>(?:has )?(?:completed|launched|priced|raised)|announced the pricing|announced today the launch|announced the launch|announces pricing)\b", body, re.I)
    if issuer and re.search(r"offering|at-the-market|senior (?:unsecured )?notes", body, re.I):
        if re.search(r"(?:has not|hasn't|not yet|never|not)\s+(?:yet\s+)?(?:completed|launched|priced|raised)", normal, re.I):
            return None
        name = _clean_actor(issuer["issuer"])
        # The subject cannot swallow a planning clause and borrow a later
        # subsidiary transaction's completion verb.
        entity = r"(?:[A-Z][\w&.,'’()-]*|and|of|the|&)(?:\s+(?:[A-Z][\w&.,'’()-]*|and|of|the|&))*"
        if len(name) > 150 or not re.fullmatch(entity, name):
            return fact("ambiguous_issuer_action", (), "主体动作边界待核", "unresolved", body,
                        "发行主体与动作边界未通过校验，不能认定融资已经完成。",
                        "整体计划与其中已完成交易必须分开，金额不能跨动作移用。", "主体动作及对应交易金额。",
                        eligible=False, reason="issuer_subject_not_entity")
        action_scope = re.split(r";|\.(?=\s+[A-Z])|\n|,\s*(?:while|whereas|but|after|before|although)\b", body[issuer.end("verb"):], maxsplit=1, flags=re.I)[0]
        if 'raised' in issuer['verb'].lower() and not re.match(rf'\s+{MONEY}\s+(?:in|through|via)\s+(?:an?\s+)?(?:[a-z-]+\s+){{0,3}}(?:bond|debt|notes?)\s+offering\b', action_scope, re.I):
            return None
        offering_match = re.search(r"\bofferings?\b|at-the-market|\bsenior (?:unsecured )?notes\b", action_scope, re.I)
        object_head = action_scope[:offering_match.end()] if offering_match else action_scope
        crossed_action = re.search(r'\band\s+(?:(?:has|then|later)\s+)?(?:announced|completed|launched|priced|plans)\b', object_head, re.I)
        if offering_match is None or crossed_action:
            return fact("ambiguous_issuer_action", (), "发行动作宾语待核", "unresolved", body,
                        "主动作并非发行，不能借用另一子句的融资类型或金额。",
                        "完成收购或启动设施不等于完成融资发行。", "各子句自己的主体、动作及宾语。",
                        eligible=False, reason="issuer_action_object_not_offering")
        offering_at = offering_match.start()
        first_amount = re.search(MONEY, action_scope, re.I)
        amount_bound = True
        if first_amount and first_amount.start() > offering_match.end():
            bridge = action_scope[offering_match.end():first_amount.start()].strip(" ,")
            # Bind a post-object amount through an explicit size relation.
            # Money mentioned only in a purpose is not an offering amount.
            size_relation = r"(?:of|up to|of up to|totaling|totalling|raising|including(?: an?)?(?: upsized)?|with (?:aggregate )?gross proceeds of|for (?:aggregate )?gross proceeds of)"
            companion_shares = r"of \d[\d,.]* (?:million |billion )?(?:series [A-Z] )?depositary shares and"
            sized_instrument = re.match(r"\s+(?:of\s+)?(?:shares of [A-Za-z][A-Za-z'’ .-]{0,80}?\s+)?(?:Class [A-Z] )?common stock\b", action_scope[first_amount.end():], re.I)
            amount_bound = bool(sized_instrument or re.fullmatch(rf"(?:{size_relation}|{companion_shares})", bridge, re.I))
        other_object = re.search(r"\b(?:acquisition|facility|factory|plant|project|merger|buyout)\b", action_scope[:offering_at], re.I)
        purpose = re.search(r"\b(?:to fund|to finance|in order to|following)\b", action_scope, re.I)
        if not amount_bound or other_object or (first_amount and purpose and purpose.start() < first_amount.start()):
            return fact("ambiguous_issuer_action", (), "融资金额归属待核", "unresolved", body,
                        "原文金额可能属于收购、项目或用途，不能认定为本次发行规模。",
                        "发行金额与资金用途金额必须区分。", "发行本身的明确规模。",
                        eligible=False, reason="offering_amount_belongs_to_other_object")
        amounts = re.findall(MONEY, action_scope, re.I)
        if amounts:
            verb = issuer["verb"].lower()
            completed = "completed" in verb or "raised" in verb
            priced = "pric" in verb
            stage = "completed" if completed else "priced" if priced else "launched"
            action = "完成" if completed else "公布定价" if priced else "启动"
            amount_end = re.search(MONEY, action_scope, re.I).end()
            amount_terms = re.split(r",(?!\d)|;", action_scope[amount_end:], maxsplit=1)[0][:180]
            instrument = "ATM股权发行计划" if re.search(r"at-the-market|\bATM\b", object_head, re.I) else "普通股发行" if re.search(r"common stock|Class A", amount_terms, re.I) else "债券发行" if re.search(r'\bbonds?|notes?|debt\b', object_head, re.I) else "融资发行"
            event_quote = body[:issuer.end("verb")] + action_scope
            local_shares = tuple(re.findall(r"\b[\d,.]+\s*(?:million\s+)?(?:series A\s+)?depositary shares", action_scope, re.I))
            shares = ""
            if local_shares:
                count = local_shares[0]
                number = Decimal(re.search(r"[\d,.]+", count)[0].replace(",", ""))
                if "million" in count.lower():
                    number *= 1_000_000
                shares = f"；另涉及{number / Decimal(100_000_000):g}亿份存托股份，份数不是美元金额"
            # Only an explicitly scaled dollar amount can become proceeds; par values cannot.
            headline = f"{name}{action}{money_zh(amounts[0])}{instrument}{shares}。"
            if priced:
                headline = f"{name}公布{money_zh(amounts[0])}{instrument}的定价{shares}。"
                from app.alerts.material_actions import NUMBERS
                tranches = re.search(r'\b(\d+|two|three|four|five|six|seven|eight|nine|ten)-tranche\b', action_scope, re.I)
                maturity = re.search(r'maturities ranging from (20\d{2}) to (20\d{2})', action_scope, re.I)
                if tranches:
                    count = int(tranches[1]) if tranches[1].isdigit() else NUMBERS[tranches[1].lower()]
                    headline += f'分{count}批发行。'
                else:
                    parts = re.search(r'\bin (\d+) parts\b', action_scope, re.I)
                    if parts:
                        headline += f'分{parts[1]}部分发行。'
                if maturity:
                    headline += f'所列到期年份为{maturity[1]}—{maturity[2]}年。'
            return fact("issuer_offering", (("issuer", name),), action, stage, event_quote,
                        headline,
                        "本次是既有发行计划的完成进展，不能再算一次新融资，也不是新增客户订单。" if completed else "发行涉及股本及资金安排；目前阶段不能写成全部募资已到账。",
                        "最终募集净额及用途。" if completed else "发行交割与最终募集净额。", amount=(amounts[0],), importance="明确金额、工具与发行阶段")

    cancelled = re.search(rf"^(?P<actor>.+?)\s+(?:dropped plans for|cancelled|canceled)\s+(?:an?\s+)?(?P<amount>{MONEY})\s+(?P<object>data center[^.]+)", body, re.I)
    if cancelled:
        actor, obj = _clean_actor(cancelled["actor"]), cancelled["object"].strip()
        # A named site makes this one project's cancellation, not an industry forecast.
        location = re.search(r"\bin\s+([A-Z][\w -]+?(?:County|City))", obj)
        if location:
            return fact("project_cancelled", (("operator", actor),), "取消具名项目", "cancelled", cancelled[0],
                        f"{actor}取消位于{location[1]}的数据中心项目，报道提及{money_zh(cancelled['amount'])}。",
                        "直接影响该项目的建设节奏；单个选址取消不足以证明整体云需求下降或全公司资本开支削减。",
                        "项目是否转移至其他选址。", amount=(cancelled["amount"],), importance="具名项目、金额与明确取消动作")

    signed = re.search(r"(?P<actor>[A-Z][\w&-]+(?: [A-Z][\w&-]+)*) announced a definitive agreement to acquire (?P<object>.+?) from (?P<seller>[^.]+)\.", body)
    if signed and re.search(r"nationwide|\d+\s*MHz", signed["object"], re.I):
        actor, seller = _clean_actor(signed["actor"]), _clean_actor(signed["seller"])
        spectrum = re.search(r"(\d+)\s*MHz", signed["object"], re.I)
        obj = f"全国性{spectrum[1]} MHz频谱组合" if spectrum else "全国性频谱组合"
        return fact("acquisition_agreement", (("buyer", actor), ("seller", seller)), "宣布确定性收购协议", "definitive_agreement", signed[0],
                    f"{actor}宣布达成从{seller}收购{obj}的确定性协议。",
                    "交易标的是频谱资产；签署确定性协议不等于已交割，也不能据此认定卖方是被收购公司。",
                    "监管批准与交割条件。", importance="全国性频谱资产及确定性协议；金额未披露")

    buyback = re.search(rf"^(?P<actor>.+?) has announced an expansion of its (?P<instrument>preferred stock|share|stock) buyback program, increasing the total authorization to (?P<amount>{MONEY})", body, re.I)
    if buyback:
        name = _clean_actor(buyback["actor"])
        instrument = "优先股" if "preferred" in buyback["instrument"].lower() else "股份"
        return fact("buyback_authorization", (("issuer", name),), "扩大回购授权", "authorized", buyback[0],
                    f"{name}将{instrument}回购计划的总授权扩大至{money_zh(buyback['amount'])}。",
                    "这是回购授权额度的变化，不等于已买回同额股份或已支付现金。",
                    "实际回购进度与资金支出。", amount=(buyback["amount"],), importance="明确大额授权及股份类别")

    outage = re.search(r"^(?P<actor>.+?) experienced a service outage in the (?P<region>[A-Za-z -]+) region, causing disruptions for (?P<affected>[^.]+)\.", body)
    if outage and re.search(r"banks|public institutions|hospitals|nationwide", outage["affected"], re.I):
        name = _clean_actor(outage["actor"])
        affected = "英国主要银行和公共机构" if re.search(r"major UK banks and public institutions", outage["affected"], re.I) else outage["affected"]
        return fact("service_outage", (("operator", name),), "发生区域服务故障", "reported_outage", outage[0],
                    f"{name}在{outage['region'].strip()}区域发生服务故障，影响{affected}。",
                    "已有具体区域和受影响客户范围；现有摘要没有恢复时间、损失金额或持续中断的确认。",
                    "服务恢复及公司事故说明。", importance="关键机构受影响的区域故障")

    breach = re.search(r"^(?P<actor>.+?) reported a major cybersecurity breach in its (?P<unit>healthcare) unit affecting (?P<qualifier>nearly|more than|about)?\s*(?P<number>\d+(?:\.\d+)?) million people[^.]*\.", body, re.I)
    if breach:
        name = _clean_actor(breach["actor"])
        count = Decimal(breach["number"]) * 100
        qualifier = {"nearly": "近", "more than": "超过", "about": "约"}.get((breach["qualifier"] or "").lower(), "")
        return fact("cybersecurity_breach", (("operator", name),), "披露大规模数据泄露", "reported_breach", breach[0],
                    f"{name}披露医疗业务遭遇重大网络安全泄露，影响{qualifier}{count:g}万人。",
                    "受影响人群规模明确，后续通知与补救可能带来成本；现有材料没有罚款或赔偿结论。",
                    "公司核实的影响范围及补救措施。", importance="明确受影响人数与业务范围")

    guidance = re.search(r"^(?P<actor>.+?) announced .{0,150}financial results.{0,180}(?:upward revision|downward revision) of its full-year outlook", body, re.I)
    if guidance:
        name = _clean_actor(guidance["actor"])
        direction = "上调" if "upward revision" in guidance[0].lower() else "下调"
        return fact("guidance_revision", (("issuer", name),), direction + "全年指引", "company_guidance", guidance[0],
                    f"{name}公布季度业绩，并{direction}全年业绩指引。",
                    "公司经营预期发生正式调整；摘要未给出新旧指引区间，不能量化调整幅度或声称超预期。",
                    "公司公告中的新旧指引区间。", importance="正式公司指引变化，具体区间尚缺")

    if re.search(r"licen[cs]e|settlement", item.title, re.I) and re.search(MONEY, item.title, re.I):
        amount = re.search(MONEY, item.title, re.I)[0]
        return fact("licence_settlement", (), "许可及和解协议", "reported_agreement", item.title,
                    f"标题报道{money_zh(amount)}专利许可及和解协议；已保存正文不足以确认付款方、付款节奏或完整条款。",
                    "不能写成一次性赔偿；现有输入也没有20季付款的证据。", "协议原件中的付款方、分期与生效条件。",
                    amount=(amount,), eligible=False, reason="title_only_material_terms", field="title")
    from app.alerts.material_actions import extract_material_action
    return extract_material_action(item, fact, money_zh)


def evidence_analysis(fact: EventFact, *, item: NewsItem | None = None) -> str:
    if fact.kind=='cybersecurity_breach' and fact.stage=='reported_employee_data_disclosure':
        detail={d['key']:d['value'] for d in fact.details}
        plain='大白话：公司承认的是部分员工个人资料被公开，不等于芯片设计资料泄露或产线停工。'
        if detail.get('supplier_context')=='records_match_cloud_supplier':
            plain+='现有说法把排查范围指向存有相符资料的云端服务商，但尚未证明该服务商如何失守。'
        return (plain+'\n\n潜在影响（推断）：员工隐私保护、资料处置和供应商管理可能增加处理成本；现有材料不能推算罚款、赔偿或营收损失。'
                '\n\n后续推演：若进一步披露生产系统或客户资料受影响，才需要上调经营风险；若范围限于员工资料，不能据此断言客户订单或产能受损。')
    if fact.kind=='financing_plan' and fact.evidence_field=='title' and any(d['key']=='amount_bound' for d in fact.details):
        bound=next(d['value'] for d in fact.details if d['key']=='amount_bound')
        tool=next((d['value'] for d in fact.details if d['key']=='financing_tool'),'')
        tool_context=('标题指向债务融资，但利率、期限及资金用途仍需原件确认，不能把计划金额直接算作净增负债。' if re.search(r'debt|notes|bonds',tool) else
                      '标题指向股权融资，潜在稀释取决于发行数量、价格及条款，不能把计划金额当作已完成发行。' if tool else
                      '标题没有交代股权、债券或其他融资工具，不能直接断言会稀释股东，也不能把计划金额算作净增负债。')
        constraint='“至少”是下限，不是已经募集的金额。' if bound=='at least' else '“最多”是上限，不是已经募集的金额。' if bound=='up to' else ''
        return ('大白话：这条报道说的是准备筹钱，还没有证明钱已到账。'+constraint+
                tool_context+
                '\n\n潜在影响（条件）：若融资落实，可增加可用资金；实际成本和股东影响取决于工具、条款及用途。'
                '后续定价、签约或完成发行才是新的阶段，转载这项计划不应再算一笔新融资。')
    if fact.kind == 'executive_governance':
        considered=fact.stage in {'removal_considered','reported_removal_considered'}
        plain=('大白话：这条消息的重点是CEO能否继续履职和公司如何交接。报道中的考虑免职还不是正式决定。' if considered else
               '大白话：董事会已启动调查，说明事件进入公司治理程序；调查结论和CEO是否继续履职仍需分开判断。' if fact.stage in {'board_investigation','reported_investigation'} else
               '大白话：这一条已经报告免职进展；具体生效时间和交接安排仍以原文为准。' if fact.stage in {'removed','reported_removed'} else
               '大白话：公司披露保留职务或否认免职计划，必须更新此前的免职预期。')
        return (plain+
                '\n\n潜在影响（推断）：若调查或人事决定影响CEO履职，战略执行、客户沟通和接班安排可能承压。'
                '原文没有证明订单取消、交付中断或收入损失，不能把治理风险直接换算成业绩损失。'
                '\n\n后续推演：董事会正式决定、调查结论及继任安排才是下一步关键变化；'
                '如公司保留其职务或否认免职报道，应据新事实更新，不能继续重复旧的免职预期。'
                '\n\n关联性：客户和AI供应链可能关注业务连续性，但只有新的交付、采购或合作证据，才能确认经营影响已向其他公司传导。')
    """Optional, evidence-triggered interpretation; never use parser cautions as prose.

    The fact has already bound issuer, period, money and stage to one source.
    Missing comparison data does not authorize a generic influence paragraph.
    """
    if fact.kind == 'contract_agreement' and '云计算基础设施合作' in fact.headline:
        roles = dict(fact.actors)
        supplier, customer = roles['issuer'], roles['customer']
        return (f'大白话：{supplier}提供云算力，{customer}是使用服务的客户；这是一项跨多年的服务合作，'
                '不是买下对方公司，也不等于合同收入已经到账。'
                f'\n\n潜在影响（推断）：若客户按约使用并付费，这笔合作可能增加{supplier}未来的算力需求和收入来源。'
                '现有摘要没有合同金额、用量和付款安排，不能推算订单总额、收入增量或利润。'
                '\n\n后续推演（条件）：若新增使用能提高已有算力资源的利用率，收入增长可能更容易覆盖固定成本；'
                '若需要先大额投入、客户使用爬坡又慢，现金回收可能滞后。两种情景都需要后续用量与投入数据验证。'
                + (f'\n\n关联性：摘要将{customer}描述为自动驾驶初创公司，说明云算力需求还延伸到自动驾驶场景；'
                   '这条没有披露芯片供应商，不能据此认定某家芯片公司获得新增订单。'
                   if '自动驾驶初创公司' in fact.headline else ''))
    if fact.kind == 'buyback_authorization' and fact.money:
        return (f'大白话：董事会给了{money_zh(fact.money[0])}的股份回购额度，公司可以据此买回自己的股票；'
                '这不等于已经花掉这笔钱，也不等于每天都会在市场上买入。'
                '\n\n潜在影响（条件）：若回购实际执行、股数减少且总利润不变，每股收益可能提高；'
                '但效果取决于执行金额和买入价格。若举债回购，新增利息也可能抵消部分好处。'
                '\n\n后续推演：后续披露的实际回购金额、股数和资金来源，比授权额度本身更能说明兑现程度；'
                '没有市值、股价和执行数据，不能计算回购收益率或推断股价必涨。')
    if fact.kind == 'stock_split' and fact.stage == 'reported_split_announced':
        split = re.search(r'每(\d+)股拆为(\d+)股', fact.headline)
        if split:
            from fractions import Fraction
            old, new = int(split[1]), int(split[2])
            if new > old > 0:
                price = Fraction(old, new)
                return (f'按这项安排实施时，原来的{old}股变成{new}股。只看拆股本身、忽略市场波动，'
                        f'每股理论价格相应变为原来的{price}，持仓总值不会因此增加；不能把股数变多理解为赚了同样倍数。'
                        '\n\n潜在影响：单股名义价格降低，可能降低按整股下单的金额门槛；'
                        '拆股本身没有提供订单、收入或利润增长的新证据，也不保证股价上涨。'
                        '当前证据是宣布安排，不能把股数调整写成已经生效。')
    if fact.kind == 'product_production_exit':
        product = re.search(r'停止(.+?)生产', fact.headline)
        if product:
            name = product[1]
            parts = [f'大白话：这条报道说的是退出{name}这条产品线，不能扩大成整家公司停产。' +
                     ('当前是停止生产的计划，现有生产和交付仍可能继续。' if fact.stage == 'planned' else '')]
            if '退还尚未交付订单的客户订金' in fact.headline:
                parts.append(f'潜在影响（推断）：如果执行，{name}后续新增生产和交付会受限；退还未交付订单的订金会减少这部分预收现金，'
                             '但退款额不是同等金额的经营亏损。原文没有给退款总额或该产品利润，不能计算损失。')
            issuer = dict(fact.actors).get('issuer', '')
            transfer = re.search(re.escape(issuer) + r'.{0,160}?\b' + re.escape(name) + r'\b(?P<context>.{0,240}?)'
                                 r'\b(?:will|plans to|intends to) redirect manufacturing resources toward its (?P<next>[A-Z][\w-]*)\b',
                                 item.raw_text or '', re.S) if item else None
            if transfer and re.search(r'\b(?:not|no|never|denied|denies|could|may|might|analysts?)\b', transfer['context'], re.I):
                transfer = None
            if transfer:
                target = transfer['next']
                parts.append(f'关联变化：同一摘要还称，制造资源将转向{target}。这让事件从单一产品退出，延伸到公司内部资源重新分配；'
                             '不能据此认定上游供应商已经丢单。')
                parts.append(f'后续推演（条件）：若{target}按计划投产并形成利润，退出旧产品可能释放资源；'
                             '若新项目迟迟不能接上，相关产能和现金回收可能出现空档。这些是情景判断，不是已发生的结果或股价预测。')
            return '\n\n'.join(parts)
    if fact.kind == 'bond_offering_launch' and fact.stage in {'launched', 'announced'}:
        parts = re.search(r'分为(\d+)部分', fact.headline)
        if parts:
            return (f'大白话：这是同一轮发债分成{parts[1]}个部分，不是{parts[1]}次独立新增融资；'
                    '这里的债券是借钱，不是直接增发普通股。部分数量也不能用来推算募集总额；宣布发行或启动尚不等于定价、交割或资金到账。'
                    '\n\n潜在影响（条件）：若最终完成，现金和债务结构可能改变；'
                    '若用于偿还旧债，发行规模不能直接当成净增负债。'
                    '实际利息负担还要结合最终票息和用途，不能仅凭启动发债就推断股价方向或某项投资已经获资。'
                    '\n\n后续推演：若用新债替换成本更高的旧债，融资成本可能下降；若是额外借款且利息高，'
                    '则可能增加后续利润负担。现有标题不足以选定哪种情景，更不能把它解释成股票必涨或必跌。')
    if fact.kind == 'contract_cancelled' and fact.money:
        actors = dict(fact.actors)
        if ('AI芯片租赁协议' in fact.headline and actors.get('issuer') and actors.get('counterparty')
                and re.search(r'\bto lease\b.+?\bto\b', fact.quote, re.I)):
            issuer, customer = actors['issuer'], actors['counterparty']
            parts = [
                f'大白话：{issuer}原本要把AI芯片算力租给{customer}，现在这笔{money_zh(fact.money[0])}的合作据报道取消了。'
                '原合同预期如何兑现需要重新评估；合同总额不能直接当作当季收入损失或已确认收入冲回。',
                f'潜在影响（推断）：若{issuer}已为该客户采购设备或建设机房，且短期找不到替代客户，'
                '可能面临算力闲置、成本支出与收入回收错配的压力。原文没有说明已投入多少、合同已履行多少，不能据此计算损失。',
                '后续推演：若后续披露替代客户接手、设备转作其他订单或相关采购能够调整，上述压力可能缓和；'
                '若出现项目停建、减值或公司下调指引，才会进一步支持经营受损的判断。这些是待观察的情景，不是已经发生的新事实。',
                f'关联性：直接涉及{issuer}与{customer}之间的算力合作。租赁协议取消并不自动等于上游芯片采购订单取消，'
                '具体供应商的订单是否受影响，还要核对采购安排；不能仅凭这一单推断整个AI行业需求转弱。',
            ]
            if re.search(r'concerns raised by US officials over China.{0,80}(?:semiconductor|chip)', fact.quote, re.I):
                parts.append('报道给出的触发因素涉及美国方面对中国获得先进芯片技术的担忧。'
                             '同类跨境算力合作存在值得跟踪的政策传导风险；本条不足以证明其他客户或合同已受限制。')
            return '\n\n'.join(parts)
        return (f'{money_zh(fact.money[0])}是被取消的合同规模，取消改变了原合作安排的可执行性；'
                '合同总额不能直接当作当季收入损失或已确认收入冲回。')
    if fact.kind == 'issuer_offering' and fact.stage == 'priced' and '债券发行' in fact.headline:
        disclosed={d['key']:d['value'] for d in fact.details}
        if 'planned_debt_repayment' in disclosed:
            net=f'预计净募集资金约{disclosed["net_proceeds"]}；' if 'net_proceeds' in disclosed else ''
            return (f'大白话：这次是债券定价更新，还没证明资金到账。{net}'
                    f'其中{disclosed["planned_debt_repayment"]}拟用于置换已披露的到期旧债，其余用于一般公司用途，不能把全部发行额算成净增负债。'
                    f'\n\n潜在影响（推断）：旧债票息{disclosed["old_debt_coupon_pct"]}%，新债票息区间见上文；'
                    '若新债替换成本更低的旧债，相应部分的利息负担可能提高。实际利息增量仍取决于偿债时间、各期规模和资金使用。')
        coupon=re.search(r'fixed coupons from (\d+(?:\.\d+)?)% to (\d+(?:\.\d+)?)%',item.raw_text or '',re.I) if item else None
        terms=f'正文列示固定票息{coupon[1]}%—{coupon[2]}%；不能把该区间当作所有部分的统一融资成本。' if coupon else ''
        return ('发行从计划推进到定价阶段，但定价不等于资金到账。'+terms+
                '净负债和实际利息增量还取决于各部分规模、条款及资金用途，发行额不能直接当作净增负债。')
    if fact.kind == 'issuer_offering' and fact.stage == 'completed' and '债券发行' in fact.headline:
        return (f'大白话：报道已推进到{money_zh(fact.money[0])}债券融资完成，已不只是拟融资或公布定价。'
                '债券融资不同于增发股票，不能据此认定普通股被直接稀释。'
                '\n\n潜在影响（推断）：融资可增加可用资金，同时带来相应债务义务；'
                '若用于置换旧债，净负债变化还取决于偿还金额，不能把发行额直接当作净增负债。'
                '\n\n后续推演：若票息较高且未能替换更贵的旧债，利息负担可能增加；'
                '若用于置换到期债务，则需要比较新旧融资成本。仍需结合各期债券条款和资金用途，不能据此预测股价方向。')
    if fact.kind == 'quarterly_results':
        text = fact.headline
        revenue = re.search(r'营收(\d+(?:\.\d+)?)亿美元', text)
        income = re.search(r'净利润(\d+(?:\.\d+)?)亿美元', text)
        guidance = re.search(r'([^，；。]*季度)营收指引约(\d+(?:\.\d+)?)亿美元', text)
        parts = []
        if revenue and Decimal(revenue[1]) > 0:
            base = Decimal(revenue[1])
            if income:
                margin = (Decimal(income[1])/base*100).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
                parts.append(f'按摘要所列同季营收与净利润计算，净利率约{margin}%。')
            if guidance:
                difference = (Decimal(guidance[2])/base-1)*100
                shown = abs(difference).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)
                direction = '高' if difference >= 0 else '低'
                parts.append(f'{guidance[1]}的营收指引比本次披露实绩{direction}约{shown}%；这是指引目标与所披露季度实绩的比较，不是同比增速或相对旧指引的调整。')
        if '高于分析师预期' in text and '偏弱展望' in text:
            parts.append('本季收入兑现好于预期，但偏弱展望指向后续收入压力，本季超预期不宜直接外推到后续期间。')
            if '手机需求下滑' in text:
                parts.append('手机需求下滑是报道给出的压力来源；若疲弱延续，后续收入持续性可能弱于本季超预期所传递的乐观信号。')
                parts.append('\n\n大白话：这一季卖得比市场预想好，但公司对后面的生意给出了偏弱信号。'
                             '判断后续表现时，需要分别看已经兑现的收入和未来需求。')
                parts.append('\n\n后续推演（判断）：若后续公司指引仍弱、手机业务收入下滑，需求压力延续的判断会增强；'
                             '若下一次披露显示手机业务恢复、指引改善，这一偏弱判断就需要更新。'
                             '缺少具体预期差与估值信息，本条不能推出股价必涨或必跌。')
                parts.append('\n\n关联性：本条给出的经营线索是手机需求，不能直接外推汽车、数据中心或其他未披露业务同步转弱；'
                             '其他手机产业链公司是否受影响，还需要各自的订单或业绩证据。')
        return ''.join(parts)
    if fact.kind == 'commercial_supply':
        product = re.search(r'已开始出货(.+?)，并与(\d+)家客户落实长期供应协议', fact.headline)
        if product:
            return (f'{product[1]}同时具备出货和{product[2]}家客户协议两层证据，支持商业化已启动的判断。'
                    f'但客户数不能换算成采购量，现有材料不足以估计当季收入增量。'
                    '\n\n大白话：产品已经开始交货，也有客户签了长期协议，商业化有了实际进展；收入能做多大仍取决于真实采购和交付。'
                    '\n\n后续推演（判断）：若交付量、该产品收入和复购随后增长，才能进一步支持商业化放量的判断；'
                    '若协议未转成实际采购或交付停滞，就需要下调这一判断。'
                    '\n\n关联性：这些协议说明供需双方建立了合作，不代表客户会独家采购，也不能由客户数量反推出竞争对手已丢失订单。')
    if fact.kind == 'acquisition_agreement':
        spectrum = re.search(r'全国性(\d+) MHz频谱组合', fact.headline)
        if spectrum and fact.stage == 'definitive_agreement':
            return (f'若完成交割，买方取得的是{spectrum[1]} MHz频谱组合，而非卖方整体业务。'
                    '签约使资产获取路径更明确；形成实际可用资源仍取决于批准和交割。')
    if fact.kind == 'financing_plan' and '欧元债券' in fact.headline:
        ceiling = re.search(r'上限为(\d+(?:\.\d+)?)亿美元', fact.headline)
        if ceiling:
            return (f'{ceiling[1]}亿美元是本次计划的筹资上限，不能直接视为净增负债。'
                    '资本结构的实际变化取决于发行是否完成及资金是补充现金还是置换既有债务；现有材料不足以判断融资成本。')
    if fact.kind == 'service_outage' and '英国主要银行和公共机构' in fact.headline:
        return ('受影响对象包含主要银行和公共机构，业务影响已超出个别终端故障。'
                '经营影响取决于中断时长和恢复范围，现有材料没有支持量化收入损失。')
    if fact.kind == 'cybersecurity_breach' and '医疗业务' in fact.headline:
        count = re.search(r'影响([^。]+)', fact.headline)
        if count:
            return (f'医疗业务披露的影响规模为{count[1]}，评估重点还包括受影响人员的信息处置和补救，不只技术恢复。'
                    '这份材料不足以推算罚款、赔偿或收入损失。')
    if fact.kind == 'guidance_range':
        return ('这是面向未来期间的经营指引区间，不是已实现的季度利润；区间越宽，公司自身对结果的不确定性越大。'
                '没有旧指引对照时不能称为上调或下调，也不能据此推算股价方向。')
    if fact.kind == 'guidance_revision':
        disclosed={d['key']:d['value'] for d in fact.details}
        if ({'adjusted_operating_income_low','adjusted_operating_income_midpoint_increase_pct','interest_expense_low','customer_prepayments_deposits'} <= disclosed.keys()
                and '上调' in fact.action and '下限提高' in fact.headline):
            return ('大白话：公司提高了收入和调整后营业利润预期，也把资本开支下限往上抬；增长预期增强，同时需要更多前期投入。'
                    '调整后营业利润不等于净利润，季度利息预期与全年营业利润指引的期间、口径不同，不能直接相减。'
                    '\n\n潜在影响（推断）：预计的客户预付款和押金若按期收到，有助于支撑资金安排；这不是已经到账的现金，也不能直接当作收入。'
                    '较高的利息费用预期说明融资负担仍需跟踪，不能只凭收入上修就判断财务压力减轻。')
        direction = '上修' if '上调' in fact.headline else '下修' if '下调' in fact.headline else None
        if direction:
            return (f'本条增量是管理层{direction}对未来期间的经营预期，区别于只披露已经实现的季度收入。'
                    '修订幅度需要用新旧公司指引对照，本季实绩不能代替旧指引。')
    return ''


def review_breaking(item: NewsItem, decision: AlertDecision, *, symbol_context: dict | None = None) -> tuple[AlertDecision, EventFact | None]:
    fact = extract_event(item)
    if decision.action not in NOTIFY:
        if decision.action == "REVIEW_PENDING" and fact:
            decision = decision.model_copy(update={"new_fact_zh": fact.headline, "fact_detail_zh": fact.headline,
                                                   "why_it_matters_zh": evidence_analysis(fact,item=item), "uncertainty_zh": "",
                                                   **({"reason_if_not_pushed": VERSION + ":" + fact.reason} if not fact.eligible else {})})
        if decision.action == 'REVIEW_PENDING' and decision.reason_if_not_pushed in {None, '', 'ai_disabled', 'cloud_ai_not_authorized_or_configured'}:
            gap = fact.reason if fact and not fact.eligible else 'materiality_or_subject_unresolved' if fact else 'subject_action_object_or_stage_unresolved'
            decision = decision.model_copy(update={'reason_if_not_pushed': 'fact_gap:' + gap,
                'uncertainty_zh': '需复核具体主体、动作、宾语、阶段及对应原句；AI不可用不代表新闻不重要。'})
        return decision, fact
    reason = None
    # A rule-level headline signal may ship as a lead even when no canonical
    # fact could be extracted: it is explicitly labelled as a preliminary lead
    # and its uncertainty text is required. Story de-duplication still applies.
    lead_bypass = (
        decision.action in NOTIFY
        and decision.analysis_mode in {"rule_fallback", "ai"}
        and bool(decision.rule_id or decision.analysis_mode == "ai")
        and bool(decision.uncertainty_zh)
        and bool(decision.new_fact_zh)
    )
    if fact is None or not fact.eligible:
        if not (item.raw_text or "").strip():
            reason = fact.reason if fact else "headline_only_missing_verifiable_fact"
            probe = item.provider_metadata.get("mnr_content_probe")
            if isinstance(probe, dict) and probe.get("url") == item.url:
                status = probe.get("content_status")
                if isinstance(status, str) and re.fullmatch(r"[a-z0-9_]{1,60}", status):
                    reason += ":" + status
        elif not lead_bypass:
            reason = fact.reason if fact else "specific_source_bound_event_required"
        elif decision.evidence_ids != [item.id]:
            reason = "current_article_evidence_required"
    elif decision.evidence_ids != [item.id]:
        reason = "current_article_evidence_required"
    elif fact.quote not in getattr(item, fact.evidence_field):
        reason = "quote_not_in_current_source"
    elif symbol_context is not None:
        supported = set(actor_symbols(fact, symbol_context))
        if not decision.primary_symbols or not set(decision.primary_symbols).issubset(supported):
            reason = "primary_symbol_not_an_event_actor"
        elif set(decision.related_symbols) - supported:
            if decision.analysis_mode == "ai":
                reason = "related_symbol_not_an_event_actor"
            else:
                decision = decision.model_copy(update={"related_symbols": [s for s in decision.related_symbols if s in supported]})
    # AI chooses priority, but may not upgrade a plan/contract to closing or swap roles.
    if not reason and fact is not None and decision.analysis_mode == "ai":
        prose = decision.new_fact_zh + "\n" + decision.fact_detail_zh
        if _money_claims(prose) - _money_claims(fact.quote):
            reason = "ai_unsupported_numeric_fact"
        if fact.stage != "completed" and re.search(r"已(?:经)?(?:完成|交割|到账|交付|收购)|完成(?:投资|融资|收购)|募资到账", prose):
            reason = "ai_stage_upgraded_without_evidence"
        if fact.kind == "equity_investment" and re.search(r"债务|发债|债券|\bdebt\b", prose, re.I):
            reason = "ai_equity_misclassified_as_debt"
        if fact.kind == "equity_investment":
            investor, recipient = (name for _, name in fact.actors)
            if re.search(re.escape(recipient) + r".{0,12}(?:向|对)" + re.escape(investor) + r".{0,12}投资", prose, re.I):
                reason = "ai_investment_roles_reversed"
    if reason:
        return decision.model_copy(update={"action": "REVIEW_PENDING", "reason_if_not_pushed": VERSION + ":" + reason,
                                          "new_fact_zh": fact.headline if fact else "", "fact_detail_zh": fact.headline if fact else "",
                                          "why_it_matters_zh": evidence_analysis(fact,item=item) if fact else "", "uncertainty_zh": "",
                                          "material_change_from_previous": None}), fact
    # Canonical facts also remove fabricated optional details/impact from an AI draft.
    # AI's accepted action, priority, symbols and material increment remain authoritative.
    if lead_bypass and (fact is None or not fact.eligible):
        return decision, fact
    if decision.analysis_mode == 'ai' and decision.new_fact_zh and decision.why_it_matters_zh:
        # Keep the AI's own trader-facing wording; the canonical fact only rebinds evidence.
        return decision, fact
    return decision.model_copy(update={"new_fact_zh": fact.headline, "fact_detail_zh": fact.headline,
                                      "why_it_matters_zh": evidence_analysis(fact,item=item), "uncertainty_zh": ""}), fact


def _acquisition_context(item: NewsItem) -> tuple[str, bool]:
    observed = item.persisted_at_utc or item.fetched_at_utc
    label = '首次入库' if item.persisted_at_utc is not None else '本次取得'
    line = f"\n{label}：{observed.astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d %H:%M')}（北京时间）"
    offline = False
    if item.provider_metadata.get('published_time_precision') != 'date':
        try:
            start = datetime.fromisoformat(item.provider_metadata['mnr_offline_since'].replace('Z', '+00:00'))
            recovered = datetime.fromisoformat(item.provider_metadata['mnr_recovery_started_at'].replace('Z', '+00:00'))
            offline = (start.tzinfo is not None and recovered.tzinfo is not None
                       and start <= item.published_at_utc < recovered)
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
    return line, offline


def _render_lead_notice(item: NewsItem, decision: AlertDecision) -> str:
    """Preliminary rule-level lead: no canonical fact, so say so explicitly."""
    symbols = "/".join(dict.fromkeys([*decision.primary_symbols, *decision.related_symbols]))
    day = item.published_at_utc.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d %H:%M %Z")
    lag = ((item.persisted_at_utc or item.fetched_at_utc) - item.published_at_utc).total_seconds()
    label = "重大事件线索（初步）"
    age = f"{round(lag / 3600, 1)} 小时前" if lag >= 3600 else f"{max(1, int(lag / 60))} 分钟前"
    timing = f"\n来源发布时间：{age}" + ("（补采，不是刚刚发生）" if lag > 900 else "")
    time_label, zone_label = '原报道', '（美西）'
    if lag < 0:
        timing = "\n来源时间晚于系统时钟，需核对时间。"
    catchup = item.provider_metadata.get('mnr_collection_mode') in {'startup_catchup','historical_backfill'}
    if catchup:
        timing='\n补采取得：保留原始披露时间，此消息并非刚刚发生。'
    if item.provider_metadata.get('published_time_precision') == 'date':
        day=item.source_time_raw or item.published_at_utc.date().isoformat()
        time_label,zone_label='来源日期（具体时刻未知）',''
        label='重大事件线索（初步·补采）' if catchup else '重大事件线索（初步）'
        timing='\n补采取得：保留来源日期，具体披露时刻未知。' if catchup else ''
    lead_text = decision.fact_detail_zh or decision.new_fact_zh or item.title
    from app.alerts.lead_prose import lead_prose
    plain, impact, outlook = lead_prose(decision.rule_id)
    boundary = "初步提示：本条由规则自动识别，可能误判；金额、条款与阶段以原文为准。"
    if item.provider_metadata.get('published_time_precision') == 'date':
        boundary += " 来源只给出日期、未给出具体发布时间。"
    first_seen = ''
    if item.persisted_at_utc is not None:
        first_seen = item.persisted_at_utc.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M（北京时间）")
    body = (f"据{item.source}报道：{item.title}\n\n"
            f"大白话：{plain}\n\n"
            f"潜在影响（推断）：{impact}\n\n"
            f"后续推演：{outlook}\n\n"
            f"{boundary}")
    acquisition, offline = _acquisition_context(item)
    if offline:
        timing = '\n关机期间的重要更新：恢复采集后补获，并非刚刚发生。'
    return (f"🟠 {symbols}｜{label}\n\n{body}\n\n"
            f"{time_label}：{day}{zone_label}{acquisition}{timing}\n来源：{item.url}")


def _render_ai_notice(item: NewsItem, decision: AlertDecision) -> str:
    """Trader-facing four-part message written by the model, rebinding only evidence."""
    symbols = "/".join(dict.fromkeys([*decision.primary_symbols, *decision.related_symbols]))
    label = "已确认" if decision.status_label == "已确认" else "重大线索"
    if item.provider_metadata.get("published_time_precision") == "date":
        day = item.source_time_raw or item.published_at_utc.date().isoformat()
        publication = f"来源日期：{day}（具体时刻未知）"
        timing = ""
    else:
        day = item.published_at_utc.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d %H:%M %Z")
        publication = f"原报道：{day}（美西）"
        lag = ((item.persisted_at_utc or item.fetched_at_utc) - item.published_at_utc).total_seconds()
        timing = ""
        if lag >= 0:
            age = f"{round(lag / 3600, 1)} 小时前" if lag >= 3600 else f"{max(1, int(lag / 60))} 分钟前"
            timing = f"\n来源发布时间：{age}"
            if lag > 900:
                timing += "（补采，不是刚刚发生）"
    sections = [f"【发生了什么】\n{decision.new_fact_zh}"]
    if decision.why_it_matters_zh:
        sections.append(f"【为什么重要】\n{decision.why_it_matters_zh}")
    if decision.fact_detail_zh:
        outlook = "\n\n".join(part.strip() for part in decision.fact_detail_zh.split("\n") if part.strip())
        sections.append(f"【几种可能】\n\n{outlook}")
    if decision.uncertainty_zh:
        sections.append(f"【注意】\n{decision.uncertainty_zh}")
    body = "\n\n".join(sections)
    return (f"🟠 {symbols}｜{label}\n\n{body}\n\n{publication}{timing}\n来源：{item.url}")


def render_notice(item: NewsItem, decision: AlertDecision) -> str:
    checked, fact = review_breaking(item, decision)
    if checked.action not in NOTIFY:
        raise ValueError(checked.reason_if_not_pushed or "evidence_contract_required")
    if checked.analysis_mode == 'ai' and checked.why_it_matters_zh:
        return _render_ai_notice(item, checked)
    if fact is None or not fact.eligible:
        return _render_lead_notice(item, checked)
    icon, label = ("🔴", "重大突发") if checked.action == "BREAKING" else ("🟠", "重大更新")
    if fact.stage in {"reported_talks", "reported_risk_support", "reported_shipments_contracts"} or fact.kind in {"investment_approval", "court_order", "capital_disclosure", "stock_split", "customer_concentration"}:
        icon, label = "🟠", "重大媒体线索" if checked.action == "BREAKING" else "重大线索更新"
    if fact.kind == "company_acquisition" and fact.stage in {"denied", "terminated"} and item.official_source is not True:
        icon, label = "🟠", "重大媒体进展"
    elif fact.kind == "company_acquisition" and item.official_source is not True:
        icon, label = "🟠", "重大媒体线索" if checked.action == "BREAKING" else "重大线索更新"
    if fact.kind == "guidance_revision" and fact.stage == "reported_guidance":
        icon, label = "🟠", "重大媒体线索" if checked.action == "BREAKING" else "重大线索更新"
    if fact.kind in {"financing_plan", "bond_orderbook", "contract_cancelled", "project_execution", "contract_nonrenewal", "contract_agreement", "guidance_outlook"}:
        icon, label = "🟠", "重大媒体线索" if checked.action == "BREAKING" else "重大线索更新"
    if fact.kind == "partner_business_restriction":
        icon, label = "🟠", "重大媒体线索" if checked.action == "BREAKING" else "重大线索更新"
    if fact.kind in {"quarterly_results", "executive_departure"} and item.official_source is not True:
        icon, label = "🟠", "重大媒体线索" if checked.action == "BREAKING" else "重大线索更新"
    if fact.kind == "bond_offering_launch" and item.official_source is not True:
        icon, label = "🟠", "重大媒体线索"
    if fact.kind == 'issuer_offering' and item.official_source is not True:
        icon, label = '🟠', '重大媒体线索'
    if fact.kind == 'executive_governance' and item.official_source is not True:
        icon, label = '🟠', '重大治理线索'
    if fact.kind=='cybersecurity_breach' and fact.stage=='reported_employee_data_disclosure' and item.official_source is not True:
        icon, label = '🟠', '重大媒体线索'
    if fact.kind == 'product_production_exit' and item.official_source is not True:
        icon, label = '🟠', '重大媒体线索'
    if fact.kind == 'buyback_authorization' and item.official_source is not True:
        icon, label = '🟠', '重大媒体线索'
    symbols = "/".join(dict.fromkeys([*checked.primary_symbols, *checked.related_symbols]))
    day = item.published_at_utc.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d %H:%M %Z")
    lag = ((item.persisted_at_utc or item.fetched_at_utc) - item.published_at_utc).total_seconds()
    timing = "\n延迟发现／补采：此为较早发布的消息。" if lag > 900 else "\n来源时间晚于系统时钟，需核对时间。" if lag < 0 else ""
    if lag > 900:
        if fact.kind == 'guidance_revision' and fact.details:
            label = '重要更新'
        icon, label = '🟠', label + '（延迟发现）'
    if item.provider_metadata.get("mnr_collection_mode") in {"startup_catchup", "historical_backfill"}:
        icon = "🟠"
        timing = "\n补采取得：保留原始披露时间，此消息并非刚刚发生。"
    time_label = "SEC受理时间（公告具体时刻未知）" if item.provider_metadata.get("published_time_basis") == "sec_acceptance" else "原报道"
    zone_label='（美西）'
    if item.provider_metadata.get('published_time_precision')=='date':
        day=item.source_time_raw or item.published_at_utc.date().isoformat()
        time_label='来源日期（具体时刻未知）';zone_label=''
        # Midnight is only a storage anchor, so it cannot prove minute latency.
        icon = '🟠'
        label = '重大媒体线索' if item.official_source is not True else '重大事件'
        if item.provider_metadata.get('mnr_collection_mode') not in {'startup_catchup','historical_backfill'}:
            timing = ''
    lead = fact.headline if fact.headline.startswith(item.source+'转述') else f"据{item.source}报道，{fact.headline.removeprefix('媒体报道：')}"
    if item.official_source is True and urlsplit(item.url or '').hostname == 'www.sec.gov':
        lead = '根据公司向SEC提交的文件，' + fact.headline.removeprefix('媒体报道：')
    elif fact.kind == 'executive_governance' and item.official_source is True:
        lead = '根据公司公开材料，' + fact.headline
    elif fact.kind == 'executive_governance' and re.search(r'\bWSJ\s*$',item.title):
        lead = f'据{item.source}转述《华尔街日报》，' + fact.headline
    elif (fact.kind == 'buyback_authorization' and item.official_source is not True
          and item.source.casefold() == 'fiscal.ai'
          and urlsplit(item.url or '').hostname == 'www.prnewswire.com'):
        # The recovered feed label is not the linked release's publisher.
        lead = '原摘要披露：' + fact.headline.removeprefix('媒体报道：')
    # Parser cautions (impact/watch) are internal rationale, not researched
    # company-specific analysis. Do not turn them into mandatory phone prose.
    prefix = '' if checked.why_it_matters_zh.startswith('大白话：') else '简析：'
    analysis = f"\n\n{prefix}{checked.why_it_matters_zh}" if checked.why_it_matters_zh else ''
    acquisition, offline = _acquisition_context(item)
    if offline:
        timing = '\n关机期间的重要更新：恢复采集后补获，并非刚刚发生。'
    dated = next((d['value'] for d in fact.details if d['key']=='document_date'),None)
    document_time = f'文件落款日期：{dated}（具体定价时刻未知）\n' if dated else ''
    return f"{icon} {symbols}｜{label}\n\n{lead}{analysis}\n\n{document_time}{time_label}：{day}{zone_label}{acquisition}{timing}\n来源：{item.url}"


def queued_message_error(item: NewsItem, decision: AlertDecision, message: str) -> str | None:
    checked, fact = review_breaking(item, decision)
    if checked.action not in NOTIFY:
        return checked.reason_if_not_pushed or "evidence_contract_required"
    if checked.analysis_mode == "ai" and checked.why_it_matters_zh:
        if message != _render_ai_notice(item, checked):
            return "queued_text_not_current_evidence_render"
        return None
    if fact is None or not fact.eligible:
        # Preliminary rule-level lead: there is no canonical fact, so the queued
        # text must match the lead template exactly instead of a fact render.
        if message != _render_lead_notice(item, checked):
            return "queued_text_not_current_evidence_render"
        return None
    # An old queued template must not pass merely because the article has strong facts.
    if INTERNAL.search(message):
        return "generic_or_internal_template"
    if message != render_notice(item, checked):
        return "queued_text_not_current_evidence_render"
    return None
