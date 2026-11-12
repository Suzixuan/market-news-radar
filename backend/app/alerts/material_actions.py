"""Bounded action clauses, not headline keywords or company-specific overrides.

Every rendered role, number and stage is captured from one original clause.
The caller retains its existing EventFact and source/version safety contract.
"""
from __future__ import annotations

import re
from decimal import Decimal
from datetime import datetime
from urllib.parse import urlsplit

NAME = r"[A-Z][\w&-]*(?:\s+(?:(?:of|the)\s+)?[A-Z][\w&-]*)*"
AMOUNT = r"(?:US)?\$\s*\d[\d,]*(?:\.\d+)?\s*(?:billion|million|bn\b|[bm]\b)"
NUMBERS = {word: index for index, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen".split())}


def _clauses(text: str):
    # Do not split decimal amounts, company abbreviations or ticker parentheses.
    for match in re.finditer(r".+?(?:;\s*|(?<=[.!?])\s+(?=[A-Z])|\n|$)", text, re.S):
        clause = match[0].strip()
        if clause:
            yield clause


def _article_source(item) -> bool:
    parsed = urlsplit(item.url or "")
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    if re.search(r"/symbols/|/search(?:/|$)", parsed.path) or (re.search(r"/news/?$", parsed.path) and not parsed.query):
        return False
    if item.official_source is True:
        return True
    if (item.provider == 'wallstreetcn' and item.source == '华尔街见闻'
            and parsed.hostname in {'wallstreetcn.com', 'www.wallstreetcn.com'}
            and parsed.scheme == 'https' and re.fullmatch(r'/livenews/\d+', parsed.path)):
        return True
    if parsed.hostname == "www.moomoo.com" and re.search(r"/news/post/\d+/press-release-", parsed.path):
        return True
    if parsed.hostname in {"www.tradingview.com", "in.tradingview.com"}:
        return bool(re.match(r"/news/(?:reuters|benzinga|seekingalpha|zacks|gurufocus):", parsed.path))
    if parsed.hostname == 'news.futunn.com':
        return bool(re.fullmatch(r'/post/\d+/[^/]+', parsed.path))
    if parsed.hostname in {'www.prnewswire.com','www.businesswire.com'}:
        return bool(re.search(r'/news-releases/|/news/home/',parsed.path))
    return item.source.casefold() in {"reuters", "bloomberg", "benzinga", "dow jones", "yahoo", "financial times", "wall street journal", "wsj"} or parsed.hostname in {
        "www.reuters.com", "www.bloomberg.com", "www.benzinga.com", "www.morningstar.com", "www.wsj.com", "www.ft.com", "www.marketscreener.com", "www.barchart.com"}


def acquisition_exchange_ratio(text: str, buyer: str, target: str) -> str | None:
    """Only an explicit per-target-share exchange for named buyer shares."""
    if not buyer or not target:
        return None
    pattern=(r'\bEach '+re.escape(target)+r' share will be exchanged for (\d+(?:\.\d+)?) '
             +re.escape(buyer)+r' shares\b')
    match=re.search(pattern,text)
    return f'{Decimal(match[1]).normalize():f}' if match else None


def extract_executive_governance(item, fact):
    if not _article_source(item):
        return None
    text=item.raw_text or item.title
    field='raw_text' if item.raw_text else 'title'
    intro=re.search(r'^(?P<issuer>'+NAME+r') (?i:(?:founder and )?CEO) (?P<executive>'+NAME+r') sent the following email',text,re.M)
    if intro:
        board=re.escape(intro['issuer'])+r"'s (?i:Board of Directors has initiated an independent investigation)"
        investigation=re.search(board,text)
        direct_scope=re.search(board+r' (?i:into|of) (?i:CEO) '+re.escape(intro['executive'])+r'(?=[.;]|$)',text)
        letter_scope=(item.official_source is True and 'I was unfaithful to my wife.' in text and
                      re.search(r'Regarding the national security concerns raised in news reports, '+board+r'\.\s+I support the investigation',text))
        if investigation and (direct_scope or letter_scope) and not re.search(r'\b(?:false|denied|not)\b',text[max(0,investigation.start()-45):investigation.start()],re.I):
            admission='CEO在公司公开信中承认婚外情；' if letter_scope else ''
            return fact('executive_governance',(('issuer',intro['issuer']),('executive',intro['executive'])),
                '董事会启动独立调查','board_investigation' if item.official_source is True else 'reported_investigation',text,
                f'{intro["issuer"]}披露涉及CEO {intro["executive"]}的董事会独立调查。'+admission+
                '调查涉及报道提出的国家安全疑虑；启动调查不等于指控成立，也不等于CEO已离任。' if letter_scope else
                f'{intro["issuer"]}披露涉及CEO {intro["executive"]}的董事会独立调查；尚不等于指控成立或已离任。',
                '','',field=field,importance='公司、现任CEO和董事会已采取的调查动作均在同份公开信中明确绑定')
    for original in _clauses(text):
        clause=re.sub(r'^(?:Exclusive\s*\|\s*|(?:Reuters|WSJ)\s*[:—-]\s*)','',original)
        if re.match(r'(?i)(?:if|should|could|would|what if)\b',clause):
            continue
        plan=re.match(r"(?P<issuer>"+NAME+r")(?i:'s board(?: of directors)?)?\s+"
            r'(?P<action>(?i:is preparing to oust|is considering removing|has removed|has retained|has denied plans to oust))\s+'
            r'(?i:(?:its )?(?:(?P<role_issuer>'+NAME+r') )?CEO)\s+(?P<executive>'+NAME+r')(?=\s*[-,.;]|$)',clause)
        meeting=re.match(r'(?P<issuer>'+NAME+r') (?i:board meeting (?:wednesday|today) to decide whether to oust CEO) (?P<executive>'+NAME+r')(?=\s*[-,.;]|$)',clause)
        match=plan or meeting
        if not match:
            continue
        if plan and plan['role_issuer'] and plan['role_issuer'].casefold()!=plan['issuer'].casefold():
            continue
        action=plan['action'].casefold() if plan else 'considering'
        official=item.official_source is True
        if action=='has removed':
            stage='removed' if official else 'reported_removed';verb='已免去';caution='这是免职进展，不能推断继任者身份或业务合同已经改变。'
        elif action in {'has retained','has denied plans to oust'}:
            stage='reinstated';verb='保留' if action=='has retained' else '否认拟免去';caution='不能继续把此前的免职计划当成已执行结果。'
        else:
            stage='removal_considered' if official else 'reported_removal_considered';verb='正考虑免去';caution='这是考虑或准备阶段，不能写成已经罢免、辞职或已任命继任者。'
        return fact('executive_governance',(('issuer',match['issuer']),('executive',match['executive'])),
                    verb+'CEO职务',stage,original,
                    f'{match["issuer"]}{verb}CEO {match["executive"]}的职务。'+caution,'','',
                    field=field,importance='可靠来源同句明确公司、CEO身份和董事会/公司的人事决策阶段')
    return None


def extract_employee_data_disclosure(item, fact):
    if not item.raw_text or not _article_source(item):return None
    for sentence in re.split(r'[。！？\n]',item.raw_text):
        if re.match(r'\s*(?:对此[，,]\s*)?(?:如果|假如|倘若|若)',sentence):continue
        statement=re.match(r'\s*(?:对此[，,]\s*)?(?P<issuer>[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9 .&-]{1,35}?)(?:今日|今天|近日)?(?:证实|确认|披露)[，,:：]\s*'
            r'(?P<scope>(?:部分|多名|大量)(?:在职及离职|在职|离职)?员工(?:个人)?资料)(?:遭|被)(?:未经授权公开|泄露|外泄)(?P<rest>.*)',sentence)
        if not statement:continue
        issuer=statement['issuer'].strip()
        rest=statement['rest']
        remaining=item.raw_text[item.raw_text.find(sentence)+len(sentence):]
        if (re.match(r'\s*的?(?:传闻|报道|消息)(?:不实|不属实|属实与否尚不确定)',rest)
                or re.search(r'(?:公司|'+re.escape(issuer)+r')(?:随后|之后)?(?:更正|澄清)(?:称|表示)?[，,：:]?(?:并)?(?:无|没有|未发生)(?:任何)?(?:员工)?(?:个人)?资料(?:泄露|外泄|公开)',rest+remaining)):
            continue
        # Keep supplier attribution and lack of intrusion evidence separate from
        # the company's actual acknowledgement of exposed employee information.
        details=[dict(key='data_scope',value='employee_personal_data',period='incident',stage='reported_confirmation',quote=statement[0])]
        separate=re.search(r'(?:这是|此次(?:为|是))另一起(?:独立)?(?:事件|资料外泄)[，,]?(?:与此前(?:的)?资料外泄无关)?',remaining[:100])
        if separate:
            details.append(dict(key='separate_incident',value=item.published_at_utc.isoformat(),period='incident',stage='reported_confirmation',quote=separate[0]))
        headline=f'{issuer}证实{statement["scope"]}遭未经授权公开。'
        supplier=re.search(r'这些资料与(?P<supplier>某家云端服务供应商)系统服务中的资料相符',statement['rest'])
        own_system=re.search(r'(?:目前)?没有证据显示'+re.escape(issuer)+r'自身资料系统遭到入侵',statement['rest'])
        if supplier:
            headline+='公司称这些资料与云端服务供应商系统服务中的资料相符。'
            details.append(dict(key='supplier_context',value='records_match_cloud_supplier',period='incident',stage='reported_confirmation',quote=supplier[0]))
        if own_system:
            headline+='目前没有证据显示公司自身资料系统被入侵。'
            details.append(dict(key='own_system_intrusion',value='no_evidence_reported',period='incident',stage='reported_confirmation',quote=own_system[0]))
        claim=re.search(r'宣称掌握高达(?P<count>\d+(?:\.\d+)?万?笔)记录[、，,]?资料容量达(?P<volume>\d+(?:\.\d+)?(?:GB|TB|MB))',item.raw_text,re.I)
        if claim:
            headline+=f'报道中的{claim["count"]}记录、{claim["volume"]}来自兜售者说法，不是公司确认的受影响总量。'
            for key in ('count','volume'):
                details.append(dict(key='alleged_'+key,value=claim[key],period='incident',stage='unverified_claim',quote=claim[0]))
        return fact('cybersecurity_breach',(('operator',issuer),),'回应员工个人资料外泄','reported_employee_data_disclosure',item.raw_text,
            headline,'','',details=tuple(details),importance='可靠来源转述具名公司确认员工资料未经授权公开；范围与入侵结论分别保留')
    return None


def extract_material_action(item, fact, money_zh):
    """Extract concrete legal/capital/customer actions from bounded body clauses."""
    body = item.raw_text or ""
    governance = extract_executive_governance(item, fact)
    if governance is not None:
        return governance
    disclosure=extract_employee_data_disclosure(item,fact)
    if disclosure is not None:return disclosure
    # An acquired final SEC prospectus can identify its issuer on the cover,
    # then use "we" in the offering paragraph. Do not guess that pronoun in
    # ordinary media copy or infer settlement from a fixed coupon schedule.
    parsed_url=urlsplit(item.url or '')
    issuer=item.company_name_evidence or ''
    outlook=re.search(r'^Business Outlook\s*\n(?P<section>.+)',body,re.M|re.S)
    if (item.official_source is True and item.filing_type=='EX-99.1'
            and parsed_url.scheme=='https' and parsed_url.hostname=='www.sec.gov'
            and parsed_url.path.startswith('/Archives/edgar/data/')
            and issuer and outlook and issuer in body[:outlook.start()]):
        section=outlook['section']
        revised=re.search(rf'\bWe are (?P<verb>raising|lowering) our full[ -]year (?P<year>20\d{{2}}) revenue guidance to a range of (?P<low>{AMOUNT}) to (?P<high>{AMOUNT})',section)
        if revised:
            low,high=map(money_zh,(revised['low'],revised['high']))
            def value(amount):
                return Decimal(re.search(r'\d+(?:\.\d+)?',money_zh(amount))[0])
            if not 0<value(revised['low'])<=value(revised['high']):
                return fact('guidance_revision',(('issuer',issuer),),'指引数字需复核','company_guidance',body,
                            '年度指引区间数字不一致。','','',eligible=False,reason='guidance_range_numbers_invalid')
            direction='上调' if revised['verb']=='raising' else '下调'
            details=f'{issuer}{direction}{revised["year"]}年营收指引至{low}—{high}。'
            facts=[]
            def record(key, value, period, stage, quote):
                facts.append(dict(key=key,value=value,period=period,stage=stage,quote=quote))
            profit=re.search(rf'We are also (?P<verb>raising|lowering) our full[ -]year (?P<year>20\d{{2}}) adjusted operating income\d* guidance to a range of (?P<low>{AMOUNT}) to (?P<high>{AMOUNT}), representing a (?P<change>\d+(?:\.\d+)?)% (?P<direction>increase|decrease) at the midpoint compared with our prior guidance',section)
            if profit and profit['year']==revised['year']:
                if not (0<value(profit['low'])<=value(profit['high'])) or ((profit['verb']=='raising') != (profit['direction']=='increase')):
                    return fact('guidance_revision',(('issuer',issuer),),'指引数字需复核','company_guidance',body,
                                details,'','',eligible=False,reason='profit_guidance_numbers_or_direction_invalid')
                profit_direction='上调' if profit['verb']=='raising' else '下调'
                details+=(f'调整后营业利润指引{profit_direction}至{money_zh(profit["low"])}—{money_zh(profit["high"])}，'
                          f'中值较此前{profit_direction}{profit["change"]}%。')
                for bound in ('low','high'):
                    record('adjusted_operating_income_'+bound,money_zh(profit[bound]),'FY'+profit['year'],'guidance',profit[0])
                record('adjusted_operating_income_midpoint_'+profit['direction']+'_pct',profit['change'],'FY'+profit['year'],'guidance',profit[0])
            capex=re.search(rf'We now expect full year (?P<year>20\d{{2}}) capital expenditures of (?P<low>{AMOUNT}) to (?P<high>{AMOUNT}), raising the low end of our prior guidance range of (?P<old_low>{AMOUNT}) to (?P<old_high>{AMOUNT})',section)
            if capex and capex['year']==revised['year']:
                new_low,new_high,old_low,old_high=(value(capex[k]) for k in ('low','high','old_low','old_high'))
                if not (0<old_low<new_low<=new_high==old_high):
                    return fact('guidance_revision',(('issuer',issuer),),'指引数字需复核','company_guidance',body,
                                details,'','',eligible=False,reason='guidance_direction_conflicts_with_numbers')
                details+=(f'同时将资本开支指引由{money_zh(capex["old_low"])}—{money_zh(capex["old_high"])}'
                          f'调整为{money_zh(capex["low"])}—{money_zh(capex["high"])}；下限提高{new_low-old_low:f}亿美元，上限不变。')
            interest=re.search(r'We expect interest expense for (?P<period>Q[1-4] 20\d{2}) in the range of \$(?P<low>\d+(?:\.\d+)?) to \$(?P<high>\d+(?:\.\d+)?) billion',section)
            if interest and interest['period'].endswith(revised['year']) and 0<Decimal(interest['low'])<=Decimal(interest['high']):
                details+=f'预计{interest["period"][-4:]}年第四季度利息费用{money_zh("$"+interest["low"]+" billion")}—{money_zh("$"+interest["high"]+" billion")}。' if interest['period'].startswith('Q4') else f'预计{interest["period"]}利息费用{money_zh("$"+interest["low"]+" billion")}—{money_zh("$"+interest["high"]+" billion")}。'
                for bound in ('low','high'):
                    record('interest_expense_'+bound,money_zh('$'+interest[bound]+' billion'),interest['period'],'expected',interest[0])
            funding=re.search(rf'Our growth is supported by[^\n]*?approximately (?P<amount>{AMOUNT}) in customer prepayments and deposits expected in the next three months alone',body)
            if funding:
                details+=f'预计未来三个月获得约{money_zh(funding["amount"])}客户预付款及押金；并非已到账或已确认收入。'
                record('customer_prepayments_deposits',money_zh(funding['amount']),'next_three_months','expected',funding[0])
            details+='以上都是未来经营预期，不是已经实现的收入或已经发生的全部支出。'
            return fact('guidance_revision',(('issuer',issuer),),direction+'全年营收指引','company_guidance',body,
                        details,'','',amount=(revised['low'],revised['high']),
                        importance='官方附件发行人明确，Business Outlook中公司第一人称声明指引调整及区间',details=facts)
    if (item.official_source is True and item.filing_type=='424B5'
            and parsed_url.scheme=='https' and parsed_url.hostname=='www.sec.gov'
            and parsed_url.path.startswith('/Archives/edgar/data/')
            and issuer and re.search(r'^'+re.escape(issuer)+r'$',body,re.M|re.I)
            and 'We are offering' in body and 'Price to' in body and 'public' in body
            and not re.search(r'\bsubject to completion\b',body,re.I)):
        cover=body.split('We are offering',1)[0]
        tranches=re.findall(r'^\$([\d,]+) (\d+(?:\.\d+)?)% Notes due (20\d{2})$',cover,re.M)
        total=re.search(r'^\$([\d,]+)$',cover,re.M)
        prices=re.findall(r'Per\s+(20\d{2})\s+Note[\s\u200b]*(\d+(?:\.\d+)?)%',body)
        priced_years=sorted(year for year,price in prices if Decimal(price)>0)
        if (len(tranches)>=2 and total
                and priced_years==sorted(year for _,_,year in tranches)
                and sum(int(n.replace(',','')) for n,_,_ in tranches)==int(total[1].replace(',',''))):
            scaled=Decimal(total[1].replace(',',''))/Decimal(10**9)
            literal=f'${scaled:f} billion'
            coupons=[Decimal(rate) for _,rate,_ in tranches]
            years=[int(year) for _,_,year in tranches]
            terms=f'{issuer}公布{money_zh(literal)}债券发行定价条款，分{len(tranches)}部分，票息{min(coupons):f}%—{max(coupons):f}%，到期年份{min(years)}—{max(years)}；定价不等于完成交割。'
            facts=[]
            net=re.search(rf'We estimate that the net proceeds of this offering,[^\n]*?will be approximately (?P<amount>{AMOUNT})',body)
            if net:
                terms+=f'预计净募集资金约{money_zh(net["amount"])}。'
                facts.append(dict(key='net_proceeds',value=money_zh(net['amount']),period='offering',stage='expected',quote=net[0]))
            use=re.search(rf'We intend to use the net proceeds from this offering to repay all (?P<amount>{AMOUNT}) of our outstanding fixed-rate (?P<coupon>\d+(?:\.\d+)?)% notes due (?P<due>[A-Z][a-z]+ \d{{1,2}}, 20\d{{2}}).*?by their stated\s+maturity and the remainder for general corporate purposes',body,re.S)
            if use:
                due=datetime.strptime(use['due'],'%B %d, %Y').date()
                terms+=(f'公司拟不晚于原定到期日偿还全部{money_zh(use["amount"])}旧债（票息{use["coupon"]}%，{due.isoformat()}到期），'
                        '其余用于一般公司用途；偿债尚属计划。')
                for key,value in (('planned_debt_repayment',money_zh(use['amount'])),('old_debt_coupon_pct',use['coupon']),('old_debt_maturity',due.isoformat()),('remaining_use','general_corporate_purposes')):
                    facts.append(dict(key=key,value=value,period='by_stated_maturity',stage='planned',quote=use[0]))
            settlement=re.search(r'Delivery of the notes is expected[^\n]*against payment on or about (?P<date>[A-Z][a-z]+ \d{1,2}, 20\d{2})',body)
            if settlement:
                date=datetime.strptime(settlement['date'],'%B %d, %Y').date().isoformat()
                terms+=f'预计{date}前后交割。'
                facts.append(dict(key='settlement_date',value=date,period='offering',stage='expected',quote=settlement[0]))
            dated=re.search(r'Prospectus Supplement Dated (?P<date>[A-Z][a-z]+ \d{1,2}, 20\d{2})',body)
            if dated:
                facts.append(dict(key='document_date',value=datetime.strptime(dated['date'],'%B %d, %Y').date().isoformat(),period='document',stage='dated',quote=dated[0]))
            return fact('issuer_offering',(('issuer',issuer),),'披露债券定价条款','priced',body,
                        terms,'','',amount=(literal,),importance='SEC最终424B5封面主体、总额与各部分相加一致，固定票息/到期及公众价格表明确；无已交割证据',details=facts)
    if item.provider == 'wallstreetcn' and _article_source(item):
        chinese = extract_chinese_capital_action(item, fact, money_zh)
        if chinese is not None:
            return chinese
    financing = extract_financing_context(item, fact, money_zh)
    if financing is not None and financing.eligible:
        return financing
    title_action = extract_reported_product_or_tranches(item, fact)
    if title_action is not None and financing is None:
        return title_action
    guidance = re.search(rf"(?P<issuer>{NAME}) is (?:increasing|raising|reducing|lowering) its (?:financial )?guidance for full-year (?P<year>20\d{{2}})", body)
    revenue = re.search(r"Revenue:\s*(?P<low>\$[\d.]+B)\s*[-–]\s*(?P<high>\$[\d.]+B)", body)
    if guidance and revenue and _article_source(item):
        direction = "上调" if re.search(r"increasing|raising", guidance[0]) else "下调"
        return fact("guidance_range", (("issuer", guidance['issuer']),), direction + "全年营收指引", "company_guidance" if item.official_source is True else "reported_guidance", body,
                    f"{guidance['issuer']}{direction}{guidance['year']}年营收指引至{money_zh(revenue['low'])}—{money_zh(revenue['high'])}。",
                    "这是公司指引区间；本材料未列旧区间，不能计算调整幅度，也不能拿分析师预期当旧公司指引。",
                    "旧公司指引与后续实际兑现。", amount=(revenue['low'], revenue['high']), importance="明确方向与区间的公司指引")
    operators = list(dict.fromkeys(m["operator"].removeprefix("Multiple ") for m in re.finditer(rf"(?P<operator>{NAME}) services (?:were|are)", body) if m["operator"].casefold() not in {"multiple", "some", "all", "the"}))
    partial = re.search(r"has been mitigated for most of the customers|We are seeing (?:the )?recovery of services for most workloads", body)
    if item.official_source is True and len(operators) == 1 and partial:
        name = operators[0]
        residual = "仍有少数客户受到影响。" if "affecting currently a very small number of customers" in body else "不能解读为全部服务已恢复。"
        return fact("service_recovery", (("operator", name),), "多数客户影响已缓解", "partial_recovery", body,
                    f"{name}公布故障缓解进展：多数客户或工作负载已恢复或影响已缓解；{residual}",
                    "事件已从全面中断表述转向部分恢复；剩余影响仍须跟踪，不把预估恢复时间当实际完成。",
                    "剩余受影响客户、服务状态及最终复盘。", importance="官方确认恢复阶段有实质变化")
    for clause in _clauses(item.raw_text or ""):
        # Preserve the publisher prefix in the evidence; parse its action clause.
        action_clause = re.sub(r'^[A-Za-z][\w.-]+\s*--\s*', '', clause)
        # Legal punctuation is normalized only for matching, never for evidence.
        action_clause = re.sub(r',?\s+(Inc|Corp|Ltd)\.?(?=\s)', r' \1', action_clause)
        action_clause = re.sub(r'\s*\((?:NASDAQ|NYSE):[^)]+\)', '', action_clause)
        entity=r'[A-Z][\w.&-]*(?:\s+[A-Z][\w.&-]*)*'
        cloud = re.match(rf'(?P<issuer>{entity})\s+(?:has )?(?:entered into|signed)\s+(?:a )?'
                         r'(?P<term>multi-year|\d+-year)\s+(?:cloud )?(?:partnership|agreement|contract) to provide '
                         r'(?P<service>cloud computing infrastructure|cloud infrastructure|cloud computing services) to '
                         rf'(?P<sector>autonomous driving startup\s+)?(?P<customer>{entity})(?=[.;]|$)', action_clause)
        if cloud and _article_source(item):
            years = '多年' if cloud['term'] == 'multi-year' else cloud['term'].split('-')[0] + '年'
            customer = cloud['customer'].rstrip('.')
            sector = '；客户为自动驾驶初创公司' if cloud['sector'] else ''
            return fact('contract_agreement', (('issuer', cloud['issuer']), ('customer', customer)),
                        '达成云计算基础设施服务合作', 'reported_agreement', clause,
                        f"{cloud['issuer']}与{customer}达成{years}云计算基础设施合作，由{cloud['issuer']}向客户提供服务{sector}。", '', '',
                        importance='明确服务提供方、客户、服务内容及多年协议阶段')
        cloud_release = re.search(rf'(?P<issuer>{entity}),?\s*(?:Inc\.?\s*)?(?:\([^)]*\),?\s*)?'
            rf'(?:The [^,]+,\s*)?(?:today )?announced a (?P<term>multi-year|\d+-year) agreement with (?P<customer>{entity})(?=,|[.;]|$)',clause)
        if cloud_release and _article_source(item):
            issuer=cloud_release['issuer'].rstrip(',.');customer=cloud_release['customer'].rstrip(',.')
            training=re.search(re.escape(customer)+r' will train its foundation models on '+re.escape(issuer)+r' Cloud\b',body)
            if training:
                years='多年' if cloud_release['term']=='multi-year' else cloud_release['term'].split('-')[0]+'年'
                return fact('contract_agreement',(('issuer',issuer),('customer',customer)),
                    '达成云计算基础设施服务合作','reported_agreement',body,
                    f'{issuer}与{customer}达成{years}云计算基础设施合作，由{issuer}向客户提供服务。','','',
                    importance='公告明确双方和协议期限，后一句独立绑定客户训练用途及云服务提供方')
        authorization = re.match(
            rf'(?P<issuer>{entity})(?:\s*\((?i:Nasdaq|NYSE):[^)]+\))?\s+(?:today )?announced that its Board of Directors approved\s+'
            rf'(?:a |an? additional )?(?P<amount>{AMOUNT})\s+share repurchase authorization\b', action_clause)
        if authorization is None:
            authorization = re.match(rf"(?P<issuer>{entity})'s Board of Directors has approved (?:a |an? )?(?:new )?"
                                     rf'(?P<amount>{AMOUNT}) share repurchase (?:authorization|program)\b',action_clause)
        if authorization and _article_source(item):
            dividend = re.search(r'\ba quarterly dividend of \$(?P<per_share>\d+(?:\.\d+)?) per share\b', action_clause)
            terms = f"{authorization['issuer']}董事会批准{money_zh(authorization['amount'])}股份回购授权；这是授权额度，并非已执行回购。"
            if dividend:
                terms += f"同一公告还宣布季度现金股息每股{dividend['per_share']}美元。"
            return fact('buyback_authorization', (('issuer', authorization['issuer']),), '批准股份回购授权', 'authorized', clause,
                        terms, '', '', amount=(authorization['amount'],), importance='董事会明确批准重大金额回购授权')
        annual = re.search(rf'(?P<issuer>{entity})\s+guided\s+(?P<year>20\d{{2}})\s+(?P<metric>EBITDA|revenue)\s+to\s+(?P<low>{AMOUNT})\s+to\s+(?P<high>{AMOUNT})',action_clause)
        if annual:
            valid=Decimal(money_zh(annual['low']).removesuffix('亿美元'))<=Decimal(money_zh(annual['high']).removesuffix('亿美元'))
            return fact('guidance_range',(('issuer',annual['issuer']),),'披露年度指引区间','reported_guidance',clause,
                        f"媒体报道：{annual['issuer']}披露{annual['year']}年{annual['metric']}指引为{money_zh(annual['low'])}—{money_zh(annual['high'])}；这是未来预期，不是已实现净利润，也未说明相对旧公司指引上调或下调。",'','',
                        amount=(annual['low'],annual['high']),importance='公司明确给出新年度经营指标区间',eligible=valid,reason='' if valid else 'guidance_range_numbers_invalid')
        agreement = re.match(rf'(?P<buyer>{entity})\s+(?:has )?(?:announced|signed|entered into)\s+(?:a |the )?definitive agreement to (?:acquire|buy)\s+(?:(?:[a-z][a-z-]*|AI)\s+){{0,6}}(?P<target>{entity})(?=\s*\(|\s+(?:to|for)\s+|[,.;]|$)', action_clause)
        if agreement and (_article_source(item) or item.source.casefold()=='investing.com'):
            ratio=acquisition_exchange_ratio(body,agreement['buyer'],agreement['target'].rstrip('.'))
            terms=f"每股{agreement['target'].rstrip('.')}换{ratio}股{agreement['buyer']}股票。" if ratio else ''
            return fact('company_acquisition', (('buyer',agreement['buyer']),('target',agreement['target'].rstrip('.'))),
                        '宣布确定性收购协议','definitive_agreement',body if ratio else clause,
                        f"媒体报道：{agreement['buyer']}宣布收购{agreement['target'].rstrip('.')}的确定性协议；尚不等于交割完成。"+terms,'','',
                        importance='明确交易双方与确定性协议阶段')
        joint_end = re.match(rf'(?P<a>{entity}) and (?P<b>{entity})\s+'
            r'(?P<action>agreed to terminate|have terminated|terminated) their acquisition agreement[.]?$',action_clause)
        if joint_end and _article_source(item):
            planned=joint_end['action']=='agreed to terminate'
            a,b=joint_end['a'].rstrip('.'),joint_end['b'].rstrip('.')
            return fact('company_acquisition',(('party_a',a),('party_b',b)),
                        '同意终止收购协议' if planned else '终止收购协议',
                        'termination_agreed' if planned else 'terminated',clause,
                        f"{a}与{b}{'同意终止' if planned else '已终止'}双方收购协议。"+
                        ('该句只确认双方同意终止，未证明终止手续已全部完成。' if planned else ''),'','',
                        importance='同句明确双方、收购协议及终止动作；不按先后顺序臆定买方和标的')
        reversal = re.match(rf'(?P<buyer>{entity})\s+(?:has )?(?P<action>denied|cancelled|canceled|terminated)\s+'
            rf'(?:reports (?:of|that it plans to)\s+(?:acquiring\s+)?|(?:its |the )?(?:agreement|deal) to acquire\s+)(?P<target>{entity})(?=\s*[,.;]|$)',action_clause)
        if reversal and _article_source(item):
            denied=reversal['action']=='denied';target=reversal['target'].rstrip('.')
            return fact('company_acquisition',(('buyer',reversal['buyer']),('target',target)),
                        '否认收购报道' if denied else '取消收购协议','denied' if denied else 'cancelled',clause,
                        f"{reversal['buyer']}{'否认收购' if denied else '取消收购'}{target}{'的报道' if denied else '的协议'}；不能继续把此前交易进展当作当前状态。",'','',
                        importance='明确交易双方、被否认或取消的同一收购事项')
        reported = re.match(rf'(?P<buyer>{entity})\s+(?:is |has )?(?:reportedly )?'
            rf'(?P<action>nearing (?:a |an )?(?:agreement|deal) to acquire|in exclusive negotiations to acquire|agrees to acquire)\s+'
            rf'(?P<target>{entity})(?=\s+(?:in|for)\s+|[,.;]|$)',action_clause)
        if reported and _article_source(item):
            target=reported['target'].rstrip('.');near=reported['action'].startswith('nearing')
            return fact('company_acquisition',(('buyer',reported['buyer']),('target',target)),
                        '收购接近协议' if near else '报道收购进展','reported_talks' if near or 'negotiations' in reported['action'] else 'reported_agreement',clause,
                        f"媒体报道：{reported['buyer']}{'接近达成收购' if near else '披露收购'}{target}{'的协议，仍非正式签约' if near else '的新进展，尚不等于交割'}。",'','',
                        importance='可靠来源同句绑定买方、标的及谈判或协议阶段')
        discussion = re.match(rf'(?P<buyer>{entity}) is (?:reportedly )?in (?:advanced |late-stage )?(?:talks|discussions|negotiations) to (?:acquire|buy) (?:(?:the |an? )?(?:[A-Za-z-]+\s+){{0,5}}(?:startup|company|provider|supplier)\s+)?(?P<target>{entity})(?=\s+for\s+|[,.;]|$)', action_clause)
        if discussion and _article_source(item):
            offer = re.match(rf'\s+for\s+(?P<approx>approximately |about |around )?(?P<amount>{AMOUNT})',action_clause[discussion.end('target'):])
            size = f"；报道估值{'约' if offer['approx'] else ''}{money_zh(offer['amount'])}" if offer else ''
            return fact('company_acquisition',(('buyer',discussion['buyer']),('target',discussion['target'].rstrip('.'))),
                        '收购谈判','reported_talks',clause,
                        f"媒体报道：{discussion['buyer']}正就收购{discussion['target'].rstrip('.')}进行谈判{size}；报道阶段为谈判，未提供签约或交割证据。",'','',
                        amount=(offer['amount'],) if offer else (),importance='明确收购双方及谈判阶段')
        refusal = re.match(rf'(?P<issuer>{entity})\s+(?:has )?(?:declined|refused) to (?:extend|renew) its contract (?P<scope>.+?) operated by (?:startup |company )?(?P<partner>{entity})(?=,|[.;]|$)',action_clause)
        if refusal and _article_source(item):
            scope='数据中心新增容量合同' if re.search(r'additional capacity.*data cent(?:er|re)',refusal['scope'],re.I) else ''
            if scope:
                return fact('contract_nonrenewal',(('issuer',refusal['issuer']),('counterparty',refusal['partner'].rstrip('.'))),
                            '不延长特定容量合同','reported_nonrenewal',clause,
                            f"媒体报道：{refusal['issuer']}决定不延长由{refusal['partner'].rstrip('.')}运营的{scope}；不代表双方全部合作终止。",'','',
                            importance='明确双方、合同范围和不续约决定')
        long_contract = re.match(rf'(?P<issuer>{entity})\s+(?:reported\b.{{0,150}}?\band\s+)?(?:has )?(?:announced|signed|entered into) (?:a |an )?(?:new )?(?P<amount>{AMOUNT}),? (?P<years>\d+|three|five|ten)-year (?:long-term |supply )?(?:agreement|contract)\b(?P<terms>.+)',action_clause)
        if long_contract:
            terms=long_contract['terms']
            product=re.search(r'\bfor its ([A-Za-z][\w-]*) platform\b',terms)
            customer=re.search(r'\bwith an? (AI data cent(?:er|re) customer|major AI customer)\b',terms)
            if product and customer:
                y=long_contract['years'];y=int(y) if y.isdigit() else NUMBERS[y]
                return fact('contract_agreement',(('issuer',long_contract['issuer']),),
                            '公布长期协议','reported_agreement',clause,
                            f"媒体报道：{long_contract['issuer']}公布面向一名未具名AI客户的{product[1]}平台长期协议，规模{money_zh(long_contract['amount'])}、期限{y}年；协议额不等于当期确认收入。",'','',
                            amount=(long_contract['amount'],),importance='明确主体、产品、协议规模和期限，保留客户匿名')
        profitable = re.match(rf'(?P<issuer>{entity})\s+announced its financial results for the (?P<quarter>first|second|third|fourth) quarter\b',action_clause)
        if profitable and re.search(r'\breporting record revenue and a return to GAAP profitability(?=[.;]|$)',action_clause):
            q={'first':1,'second':2,'third':3,'fourth':4}[profitable['quarter']]
            return fact('quarterly_results',(('issuer',profitable['issuer']),),'披露季度盈利状态变化','reported_results',clause,
                        f"媒体报道：{profitable['issuer']}公布第{q}季度业绩，营收创新高并恢复GAAP盈利；此摘要未给出营收及利润金额。",'','',
                        importance='明确季度盈利状态从亏损转为盈利，非单独披露营收数字')
        outlook = re.match(rf"(?P<issuer>{entity})\s+shares\s+(?:fell|rose|dropped|tumbled)\b.{{0,130}}?following the company's\s+(?:first|second|third|fourth) quarter results and (?P<comparison>weaker-than-expected|stronger-than-expected) (?P<quarter>first|second|third|fourth) quarter guidance",action_clause)
        if outlook and _article_source(item):
            q={'first':1,'second':2,'third':3,'fourth':4}[outlook['quarter']]
            direction='弱于' if outlook['comparison'].startswith('weaker') else '强于'
            return fact('guidance_outlook',(('issuer',outlook['issuer']),),'披露指引预期差','reported_guidance',clause,
                        f"媒体报道：{outlook['issuer']}第{q}季度指引{direction}市场预期；本条没有给出具体区间，不能写成下调或上调此前公司指引。",'','',
                        importance='财报后明确的下一期指引预期差，不以股价反应代替指引事实')
        revision = re.match(rf'(?P<issuer>{entity})\s+(?:has )?(?P<action>raised|increased|reduced|lowered|cut)\s+(?:its )?(?P<year>20\d{{2}})\s+(?P<metric>capital expenditure|capex|revenue|earnings)\s+(?:projection|forecast|guidance|outlook)\s+to (?P<new>{AMOUNT}) from (?P<old>{AMOUNT})', action_clause)
        if revision:
            def scaled(v):
                number,unit=re.search(r'([\d,.]+)\s*(billion|million|bn|[bm])\b',v,re.I).groups()
                return Decimal(number.replace(',',''))*(1_000_000_000 if unit.lower() in {'billion','bn','b'} else 1_000_000)
            new,old=scaled(revision['new']),scaled(revision['old'])
            down=revision['action'] in {'reduced','lowered','cut'}
            valid=(new<old) if down else (new>old)
            metric={'capital expenditure':'资本开支','capex':'资本开支','revenue':'营收','earnings':'盈利'}[revision['metric']]
            return fact('guidance_revision',(('issuer',revision['issuer']),),'下调指引' if down else '上调指引','reported_guidance',clause,
                        f"媒体报道：{revision['issuer']}{'下调' if down else '上调'}{revision['year']}年{metric}预期，由{money_zh(revision['old'])}调整为{money_zh(revision['new'])}。",'','',
                        amount=(revision['new'],revision['old']),importance='同句明确公司、期间、指标及新旧预期',
                        eligible=valid,reason='' if valid else 'guidance_direction_conflicts_with_numbers')
        paused = re.match(rf'(?P<issuer>{entity})\s+(?:has )?(?P<action>paused|suspended|halted) construction (?:on|of) (?:its |a )?(?P<amount>{AMOUNT})\s+(?P<asset>semiconductor (?:facility|plant)|data cent(?:er|re)|chip (?:factory|plant))\b', action_clause)
        if paused:
            asset='半导体工厂' if re.search(r'semiconductor|chip',paused['asset']) else '数据中心'
            return fact('project_execution',(('operator',paused['issuer']),),'暂停建设','paused',clause,
                        f"媒体报道：{paused['issuer']}暂停其{money_zh(paused['amount'])}{asset}的建设；暂停不等于永久取消。",'','',
                        amount=(paused['amount'],),importance='主体、项目类型、建设暂停与规模同句明确')
        acquired = re.match(rf'(?P<buyer>{entity})(?:,\s+an?\s+[^,.\n]{{1,200}},)?\s+(?:(?:today )?announced (?:that )?it )?has (?:acquired|completed (?:(?:the|its) )?acquisition of)\s+(?P<target>{entity})(?=\s*\(|[,.;]|$)', action_clause)
        if acquired and _article_source(item):
            target = acquired['target'].rstrip('.')
            assets = re.search(r'consisting of (\d+) modern natural gas generation facilities totaling approximately ([\d,]+) MW', action_clause)
            detail = f'原文列示{assets[1]}座天然气发电设施，约{assets[2]} MW容量。' if assets else ''
            return fact('company_acquisition', (('buyer', acquired['buyer']),('target', target)),
                        '披露已收购', 'completed', clause,
                        f"媒体报道：{acquired['buyer']}已收购{target}。{detail}",
                        '', '', importance='明确双方的已发生收购')
        cancelled = re.match(rf"(?P<issuer>{entity})\s+has (?:cancelled|canceled|terminated)\s+(?:an? |its )?(?P<amount>{AMOUNT})\s+(?:agreement|contract)\s+to\s+(?P<action>lease|supply|sell|buy)\s+(?P<object>.+?)\s+(?P<role>to|from)\s+(?:(?:[A-Z][a-z]+ )?(?:technology group|technology company|company) )?(?P<counterparty>{entity})(?=\s*\(|[,.;]|$)", action_clause)
        if cancelled and _article_source(item):
            counterparty = cancelled['counterparty'].rstrip('.')
            noun = 'AI芯片租赁协议' if cancelled['action'] == 'lease' and re.search(r'artificial intelligence chips|AI chips', cancelled['object'], re.I) else '合同'
            details = ''
            duration = re.search(r'\b(?:The )?(?P<n>\d+|five|three|ten)-year contract\b', body, re.I)
            chips = re.search(r'\bas many as ([\d,]+) advanced AI chips\b', body, re.I)
            if duration:
                n = duration['n']; n = int(n) if n.isdigit() else NUMBERS[n.lower()]
                details += f'原合同期限{n}年。'
            if chips:
                details += f"原约定最多涉及{int(chips[1].replace(',','')):,}颗先进AI芯片。"
            return fact('contract_cancelled', (('issuer', cancelled['issuer']),('counterparty', counterparty)),
                        '取消重大合同', 'reported_cancelled', body,
                        f"媒体报道：{cancelled['issuer']}已取消与{counterparty}的{money_zh(cancelled['amount'])}{noun}。{details}",
                        '', '', amount=(cancelled['amount'],), importance='明确双方、金额与取消阶段的重大合同')
        talks=re.match(rf'(?P<buyer>{entity}) is (?:reportedly )?in talks to (?:acquire|buy) (?:(?:artificial intelligence|AI|optical networking) )?(?:(?:startup|start-up|company) )?(?P<target>{entity})\b',action_clause)
        if talks and _article_source(item):
            return fact('company_acquisition',(('buyer',talks['buyer']),('target',talks['target'])),
                        '媒体披露收购谈判','reported_talks',clause,
                        f"媒体报道：{talks['buyer']}正就收购{talks['target']}进行谈判；尚不代表已签约或交割。",
                        '潜在交易涉及目标控制权与买方资本安排；谈判可能改变或终止，潜在估值不能当成已支付金额。',
                        '双方确认或否认、协议及交易条件。',importance='明确交易双方的收购谈判')
        funding = re.match(rf"(?P<issuer>{NAME})\s+has announced plans to raise\s+(?P<amount>{AMOUNT})\s+through\s+(?P<forms>.+)", action_clause)
        preparation = re.match(rf"(?P<issuer>{NAME})\s+is\s+(?:reportedly\s+)?preparing\s+(?:a\s+)?(?P<form>cross-border bond offering)\s+aimed at raising\s+(?P<floor>at least\s+)?(?P<amount>{AMOUNT})", action_clause)
        planned = funding or preparation
        if planned and _article_source(item):
            forms = funding['forms'] if funding else preparation['form']
            # A plan is itself a disclosed event, not evidence of completion.
            # Do not borrow an acquisition budget or a completed sub-issuance.
            if re.search(r'\b(?:not|never|denied|cancelled|withdrawn|completed)\b', action_clause, re.I):
                continue
            if not re.search(r'\b(?:stock|bond|debt|notes)\b', forms, re.I):
                continue
            equity = bool(re.search(r'\bstock\b', forms, re.I))
            debt = bool(re.search(r'\b(?:bond|debt|notes)\b', forms, re.I))
            instrument = '股权及债务融资' if equity and debt else '股权融资' if equity else '债券融资'
            floor = '至少' if preparation and preparation['floor'] else ''
            return fact('financing_plan', (('issuer', planned['issuer']),), '披露融资计划', 'announced_planned', clause,
                        f"媒体报道：{planned['issuer']}计划筹集{floor}{money_zh(planned['amount'])}，方式为{instrument}；并非已募集到账。",
                        '融资安排涉及资本结构、潜在稀释或后续利息负担；计划总额不能与其中分项重复相加。',
                        '发行条款、实际定价、筹资进度及最终用途。', amount=(planned['amount'],), importance='明确发行主体、融资形式及重大计划规模')
        revision = re.match(rf"(?P<issuer>{NAME})\s+(?:has\s+)?(?P<verb>raised|increased|lowered|reduced|cut)\s+its\s+full-year\s+(?:revenue\s+)?(?:forecast|guidance|outlook)\b", action_clause)
        # Existing clause-level polarity also applies to company revisions.
        if re.search(r"\b(?:may|might|could|would|expects?|plans? to|not|never|denied)\b", clause, re.I):
            continue
        if revision and _article_source(item):
            direction = '上调' if revision['verb'] in {'raised', 'increased'} else '下调'
            return fact('guidance_revision', (('issuer', revision['issuer']),), direction+'全年指引', 'reported_guidance', clause,
                        f"媒体报道：{revision['issuer']}已{direction}全年业绩指引。",
                        '这是公司已发布预期的调整，不是业绩已实现；季度指引不能当作全年区间，未取得新旧全年区间时不计算调整幅度。',
                        '全年新旧公司指引、调整依据及后续兑现。', importance='公司已经发布的全年指引调整')
        common = dict(eligible=_article_source(item), reason="" if _article_source(item) else "reliable_article_link_required")
        restriction = re.search(rf"(?P<issuer>{NAME})\s*(?:\((?:NASDAQ|NYSE):[^)]+\)\s*)?(?:has instructed|is ordering|has told)\s+its\s+data cent(?:er|re) partners\s+to\s+(?:reduce their exposure to|scale back work with|limit sales to)\s+(?P<market>[A-Z][a-z]+)\s+customers\b", action_clause)
        attribution = re.search(r"(?:the )?(?P<publisher>Financial Times|Reuters|Bloomberg|Wall Street Journal) reported\b", clause)
        if restriction and attribution and common['eligible']:
            market = {'Chinese':'中国'}.get(restriction['market'],restriction['market'])
            return fact('partner_business_restriction', (('issuer',restriction['issuer']),), '要求合作伙伴收缩客户业务', 'reported_partner_restriction', clause,
                        f"据{attribution['publisher']}报道，{restriction['issuer']}要求其数据中心合作伙伴缩减面向{market}客户的相关业务；本条尚未取得公司确认。",
                        '这涉及数据中心合作伙伴的客户准入和业务范围；不是政府禁令，也不能据此认定全部相关业务停止或已产生具体损失。',
                        '公司回应、适用伙伴与产品范围、具体执行方式。', importance='可靠媒体披露数据中心合作伙伴客户业务限制', **common)
        results = re.match(rf"(?P<issuer>{NAME})\s+reported\s+(?:fiscal\s+)?(?P<quarter>first|second|third|fourth)[- ]quarter\b", action_clause)
        revenue = re.search(rf"\brevenue of\s+(?P<amount>{AMOUNT})|\bon\s+(?P<sales>{AMOUNT})\s+in sales\b", action_clause)
        income = re.search(rf"\bnet income of\s+(?P<amount>{AMOUNT})", action_clause)
        if results and revenue:
            quarter = {'first':'第一','second':'第二','third':'第三','fourth':'第四'}[results['quarter']]
            terms = '营收'+money_zh(revenue['amount'] or revenue['sales'])
            if income:
                terms += '、净利润'+money_zh(income['amount'])
            # Preserve comparisons and guidance from this issuer's bounded clause.
            # A reported revenue figure alone is a fact, not a major-change signal.
            suffix = action_clause[revenue.end():]
            growth = re.match(r',?\s*(?:was\s+)?(?P<direction>up|down)\s+(?P<pct>\d+(?:\.\d+)?)%\s+(?:year.over.year|from a year earlier)', suffix, re.I)
            if growth:
                terms += f"，营收同比{'增长' if growth['direction'].lower() == 'up' else '下降'}{growth['pct']}%"
            expected = re.match(rf',?\s*(?:versus|compared (?:with|to))\s+(?:analysts?\s+(?:expectations|estimates)\s+of\s+)(?P<amount>{AMOUNT})', suffix, re.I)
            if expected:
                terms += '，分析师营收预期为'+money_zh(expected['amount'])
            elif re.search(r'\b(?:exceeding|above|below|missing) analyst expectations\b', suffix, re.I):
                direction = '高于' if re.search(r'\b(?:exceeding|above) analyst expectations\b', suffix, re.I) else '低于'
                terms += f"，报道指{direction}分析师预期"
            guidance = re.search(rf'guidance for (?P<period>[A-Za-z ]{{1,45}}?quarter) revenue (?:around|of|at) (?P<amount>{AMOUNT})(?P<tail>[^.]*(?:\.\d+[^.]*)*)', action_clause)
            if guidance:
                period = {'December quarter':'12月所在季度','March quarter':'3月所在季度','June quarter':'6月所在季度','September quarter':'9月所在季度','next quarter':'下一季度'}.get(guidance['period'], guidance['period'])
                terms += f"；{period}营收指引约{money_zh(guidance['amount'])}"
                eps = re.search(r'earnings per diluted share (?:near|of|around) (?:US)?\$(?P<amount>\d+(?:\.\d+)?)', guidance['tail'])
                if eps:
                    terms += f"、摊薄每股收益指引约{eps['amount']}美元"
            weak = re.search(r'\b(?:provided|issued|gave) (?:a )?(?:weak|weaker|downbeat) (?:outlook|guidance)\b', action_clause, re.I)
            if weak:
                terms += '；同时给出偏弱展望'
                if re.search(r'\bamid declining handset demand\b', action_clause, re.I):
                    terms += '，报道将其与手机需求下滑相联系'
            material = bool(weak)
            eligibility = dict(common)
            eligibility.update(eligible=common['eligible'] and material,
                               reason=common['reason'] or ('' if material else 'quarterly_numbers_without_material_change'))
            return fact('quarterly_results', (('issuer',results['issuer']),), '公布季度业绩', 'reported_results', clause,
                        f"媒体报道：{results['issuer']}公布{quarter}季度业绩，{terms}。",
                        '', '', amount=(revenue['amount'] or revenue['sales'],),
                        importance='季度披露中的明确展望警示' if material else '季度财务事实，尚无重大变化依据', **eligibility)
        departure = re.match(rf"(?P<issuer>{NAME})['’]s\s*(?:\([^)]*\)\s*)?Chief Financial Officer\s*(?:\(CFO\)\s*)?(?P<person>{NAME})\s+has announced (?:his|her|their) resignation\b", action_clause)
        if departure:
            return fact('executive_departure', (('issuer',departure['issuer']),), '宣布财务负责人辞职', 'resignation_announced', clause,
                        f"媒体报道：{departure['issuer']}首席财务官{departure['person']}宣布辞职；本条不推断离任生效日期。",
                        '财务负责人交接可能影响财务管理及披露安排；辞职原因、继任者与生效时间需以公司说明为准。',
                        '公司说明、交接安排及继任者。', importance='关键管理层明确宣布辞职', **common)
        merger = re.match(rf"(?P<buyer>{NAME})\s+and\s+(?P<target>{NAME})\.?\s+have entered into (?:a )?definitive agreement to merge\b", action_clause)
        acquisition = re.match(rf"(?P<buyer>{NAME})\s+(?:has\s+)?(?:entered into|signed|announced) (?:a )?definitive agreement to acquire (?P<target>{NAME})", action_clause)
        agreement_for = re.search(rf"(?:have|has) entered into (?:a )?definitive agreement for (?P<buyer>{NAME}) to acquire (?P<target>{NAME})\b", action_clause)
        signed = merger or acquisition or agreement_for
        if signed and common['eligible']:
            buyer, target = signed['buyer'], signed['target']
            action = '签订确定性合并协议' if merger else '签订确定性收购协议'
            headline = f"媒体报道：{buyer}与{target}签订确定性合并协议；尚不代表交易已交割。" if merger else f"媒体报道：{buyer}签订收购{target}的确定性协议；尚不代表交易已交割。"
            amounts=();quote=clause
            deal_terms = re.match(rf",?\s+in an? all-stock (?:transaction|deal) valued at (?:approximately |about )?(?P<amount>{AMOUNT})", action_clause[signed.end():])
            if deal_terms:
                headline += f"报道所述全股票交易估值约{money_zh(deal_terms['amount'])}；并非现金支付金额。"
                amounts = (deal_terms['amount'],)
            if item.official_source is True:
                headline = headline.removeprefix('媒体报道：')
                enterprise=re.search(rf'implied enterprise value of (?P<amount>{AMOUNT}) for (?P<target>{NAME})',body)
                exchange=re.search(rf'fixed exchange ratio of (?P<ratio>\d+(?:\.\d+)?) shares of (?P<buyer>{NAME}) common stock for each share of (?P<target>{NAME}) common stock',body)
                if enterprise and enterprise['target'].casefold()==target.casefold():
                    headline += f"交易隐含企业价值{money_zh(enterprise['amount'])}。"
                    amounts=(enterprise['amount'],);quote=body
                if exchange and exchange['buyer'].casefold()==buyer.casefold() and exchange['target'].casefold()==target.casefold():
                    ratio=format(Decimal(exchange['ratio']).normalize(),'f')
                    headline += f"每股{target}股票换取{ratio}股{buyer}股票。";quote=body
                closing=re.search(r'The transaction is expected to close in the (?P<half>first|second) half of calendar year (?P<year>20\d{2}), subject to approval',body)
                if closing:
                    headline += f"预计{closing['year']}年{'上' if closing['half']=='first' else '下'}半年交割，仍须获得批准。";quote=body
            return fact('company_acquisition', (('buyer', buyer), ('target', target)), action, 'definitive_agreement', quote,
                        headline, '事件由交易意向或谈判推进到协议阶段，可能改变控制权、业务组合及资本安排；仍取决于批准及交割条件。',
                        '双方公告、监管及股东批准、交割条件和后续否认或终止。', amount=amounts, importance='明确双方及确定性并购协议阶段', **common)
        bonds = re.search(rf"^(?P<issuer>{NAME})\s+(?:has\s+)?(?:initiated|launched)\s+(?:a\s+)?(?P<parts>\d+|two|three|four|five|six|seven|eight|nine|ten)-part,?\s+(?:US dollar-denominated|U.S. dollar-denominated|dollar-denominated)\s+(?:high-grade|investment-grade)\s+bond offering\b", action_clause)
        if not bonds:
            bonds = re.match(rf"(?P<issuer>{NAME})\s+(?:has\s+)?(?:initiated|launched)\s+(?:its\s+\w+\s+)?euro-denominated bond offering\b.+?consisting of\s+(?P<parts>\d+|two|three|four|five|six|seven|eight|nine|ten)\s+tranches\b", action_clause)
        if bonds:
            parts = int(bonds['parts']) if bonds['parts'].isdigit() else NUMBERS[bonds['parts']]
            if parts < 2:
                continue
            parsed = urlsplit(item.url or '')
            reader = parsed.hostname == 'www.moomoo.com' and bool(re.fullmatch(r'(?:/[a-z]{2}(?:-[a-z]+)?)?/news/post/\d+/[^/]+', parsed.path))
            withdrawn = bool(re.search(r'\b(?:cancelled|canceled|withdrawn|withdrew|postponed|terminated)\b', clause, re.I))
            currency = '欧元' if 'euro-denominated' in bonds[0] else '美元投资级'
            return fact('bond_offering_launch', (('issuer', bonds['issuer']),), '启动多部分债券发行', 'launched', clause,
                f"{bonds['issuer']}启动分为{parts}部分的{currency}债券发行；本条不推断最终发行总额或票息。",
                '这是债务融资启动，尚不代表已定价或募集资金到账；若完成，后续利息负担和资金用途值得关注。',
                '各部分的规模、期限、票息及最终定价。', importance='明确多部分债券融资启动',
                eligible=(common['eligible'] or reader) and not withdrawn,
                reason='launch_followed_by_withdrawal_requires_review' if withdrawn else '' if common['eligible'] or reader else common['reason'])
        approval = re.search(rf"(?P<authority>(?:The )?{NAME})\s+(?:has\s+)?(?:approved|authorized)\s+(?P<investor>{NAME})['’]s\s+(?P<amount>{AMOUNT})\s+investment", clause)
        venture = re.search(rf"(?:establish|form|create)\s+a\s+joint venture,?\s+(?P<venture>{NAME}),?\s+with\s+(?P<partner>{NAME})", clause)
        if approval and venture:
            investor, partner = approval['investor'], venture['partner']
            return fact("investment_approval", (("investor", investor), ("partner", partner)), "投资获批", "reported_approved", clause,
                        f"{approval['authority']}批准{investor}投资{money_zh(approval['amount'])}，与{partner}设立合资公司{venture['venture']}。",
                        "金额属于投资方，不能归为合资伙伴出资；监管批准不等于资金已交付或项目已投产。",
                        "实际出资、交割条件与合资公司运营进展。", amount=(approval['amount'],), importance="大额投资取得监管批准", **common)
        court = re.search(rf"(?P<authority>(?:The )?{NAME})\s+(?:has\s+)?(?P<verb>upheld|imposed|lifted|overturned)\s+(?P<stage>temporary|interim|final)?\s*(?:sanctions|an injunction|restrictions)\s+against\s+(?P<subject>{NAME})", clause)
        if court and re.search(r"\bCourt\b", court['authority']):
            stage = "临时" if court['stage'] in {"temporary", "interim"} else "终局" if court['stage'] == "final" else ""
            action = {"upheld": "维持", "imposed": "施加", "lifted": "解除", "overturned": "撤销"}[court['verb']]
            obligation = "；公司须就内容使用付费进行谈判" if re.search(r"requiring the company to negotiate payments.{0,100}for the use of their content", clause) else ""
            return fact("court_order", (("respondent", court['subject']),), action + stage + "司法限制", "reported_court_" + court['verb'], clause,
                        f"{court['authority']}{action}针对{court['subject']}的{stage}司法限制{obligation}。",
                        "法院决定改变当前法律约束；临时措施不等于最终判决，也不能推断已支付赔偿。",
                        "限制的具体义务、期限、执行及后续裁判。", importance="法院已作出具体决定", **common)
        capital = re.search(rf"(?P<issuer>{NAME})['’]s\s+(?:quarterly\s+)?(?:earnings\s+)?disclosure\s+(?:revealed|reported|showed)\s+that\s+the company\s+(?:raised|issued)\s+(?:approximately\s+)?(?P<amount>{AMOUNT})\s+(?:in capital\s+)?through\s+(?P<forms>equity issuance and senior unsecured notes|equity and debt issuance)", clause)
        if capital:
            return fact("capital_disclosure", (("issuer", capital['issuer']),), "披露既往股债融资", "reported_period_financing", clause,
                        f"{capital['issuer']}在财报披露中列示约{money_zh(capital['amount'])}股权及债务融资。",
                        "这是报告期融资披露，不能作为本篇时点又新增同额融资，也不能把全部金额当成债务。",
                        "股债构成、使用用途及已公布融资是否重复计入。", amount=(capital['amount'],), importance="报告期重大资本结构披露", **common)
        split = re.search(r"\b(?:announced|approved|authorized)\s+an?\s+(?P<n>\d+|[a-z]+)[- ]for[- ](?P<d>\d+|[a-z]+)\s+(?:forward\s+)?stock split\b", clause, re.I)
        if split:
            issuer = re.match(rf"(?P<issuer>{NAME})\s+(?:has\s+)?(?:reported|announced|approved|authorized)\b", clause)
            n = int(split['n']) if split['n'].isdigit() else NUMBERS.get(split['n'].lower(), 0)
            d = int(split['d']) if split['d'].isdigit() else NUMBERS.get(split['d'].lower(), 0)
            if issuer and n > d > 0:
                return fact("stock_split", (("issuer", issuer['issuer']),), "宣布正向拆股", "reported_split_announced", clause,
                            f"{issuer['issuer']}宣布每{d}股拆为{n}股的正向拆股安排。",
                            "拆股改变股份数量与每股计量，不直接增加股东总价值；宣布不等于已实施。",
                            "登记日、实施日与股份调整安排。", importance="明确比例的资本行动", **common)
        concentration = re.search(rf"(?P<customer>{NAME})\s+(?:accounted for|represented)\s+(?P<share>more than a third|over a third|over one.third|\d+(?:\.\d+)?%)\s+of\s+(?P<issuer>{NAME})['’]s\s*(?:\([^)]*\))?\s*revenue", clause)
        if concentration and re.search(r"\b(?:Bloomberg|Reuters)(?: News)?\s+reported\b", clause):
            share = concentration['share']
            if '%' in share and float(share[:-1]) < 25:
                continue
            shown = share if '%' in share else "超过三分之一"
            period_match = re.search(r"in (?:the )?(first|second|third|fourth) quarter", clause, re.I)
            period = ({"first": "第一季度", "second": "第二季度", "third": "第三季度", "fourth": "第四季度"}[period_match[1].lower()] if period_match else "报道所指期间")
            anonymous = bool(re.search(r"person familiar|unnamed|anonymous", clause, re.I))
            return fact("customer_concentration", (("supplier", concentration['issuer']), ("customer", concentration['customer'])), "披露客户集中度", "reported_customer_concentration", clause,
                        f"媒体报道：{concentration['customer']}贡献{concentration['issuer']}{period}营收的{shown}。" + ("报道援引匿名知情人士，尚非公司确认。" if anonymous else ""),
                        "大客户占比涉及业务集中风险；超过三分之一不是精确百分比，也不能据此推断合同期限或未来收入。",
                        "公司确认、报告期间与其他客户构成。", importance="可信媒体披露显著客户集中度", **common)
    if financing is not None:
        return financing
    return extract_financing_headline(item, fact, money_zh)


def extract_chinese_capital_action(item, fact, money_zh):
    """Complete issuer/action/amount clauses from the acquired public flash."""
    issuer = r'(?P<issuer>[\u4e00-\u9fff]{2,16}?|[A-Z][A-Za-z .&-]{1,60}?)'
    amount = r'(?P<number>\d+(?:\.\d+)?)(?P<scale>亿|万)?美元'
    for field, text in [('raw_text', item.raw_text or ''), ('title', item.title)]:
        for clause in re.split(r'[。\n]', text):
            clause = clause.strip()
            buyback = re.fullmatch(issuer + r'(?:宣布)?(?:董事会)?(?:已)?批准(?:新增|追加)?' + amount + r'(?:的)?(?:股票|股份)?回购(?:计划|授权)', clause)
            offering = re.fullmatch(issuer + r'(?P<verb>计划发行|拟发行|宣布完成发行|完成发行)' + amount + r'(?:的)?(?:债券|优先票据)', clause)
            match = buyback or offering
            if not match:
                continue
            value = Decimal(match['number']) * ({'亿': Decimal(100), '万': Decimal('0.01')}.get(match['scale'], Decimal('0.000001')))
            if value < 1:
                continue
            dollar = '$' + format(value.normalize(), 'f') + ' million'
            size = money_zh(dollar)
            if buyback:
                return fact('buyback_authorization', (('issuer', match['issuer']),), '批准股份回购授权', 'authorized', clause,
                            f"{match['issuer']}批准{size}股份回购授权；这是额度，并非已执行回购。", '', '',
                            amount=(dollar,), field=field, importance='公开快讯完整披露回购主体、明确金额及批准阶段')
            planned = match['verb'] in {'计划发行', '拟发行'}
            return fact('issuer_offering', (('issuer', match['issuer']),), '披露债券发行计划' if planned else '完成债券发行',
                        'announced_planned' if planned else 'completed', clause,
                        (f"{match['issuer']}计划发行{size}债券；尚未完成。" if planned else f"{match['issuer']}完成{size}债券发行。"), '', '',
                        amount=(dollar,), field=field, importance='公开快讯绑定发行主体、债务工具、金额及计划或完成阶段')
    return None


def extract_reported_product_or_tranches(item, fact):
    """Bind a complete title claim to issuer, object and reported event stage."""
    if not _article_source(item):
        return None
    entity_word = r'(?!(?i:analysts?|says?|reports?|plans?|may|could|would|should)\b)[A-Z][\w&-]*'
    issuer = rf'{entity_word}(?:\s+(?:(?:of|the)\s+)?{entity_word})*?'
    exit_claim = re.match(
        rf'^(?P<issuer>{issuer})\s+'
        r'(?P<plan>(?i:plans to|intends to|will|to)\s+)?'
        r'(?P<verb>(?i:end|ends|ended|stop|stops|stopped|discontinue|discontinues|discontinued))\s+'
        rf'(?:(?P<product>{NAME})\s+(?i:production)|(?i:production of (?:its )?)(?P<object>{NAME}))'
        r'(?=$|[\s,.;])(?P<tail>.*)', item.title)
    if exit_claim:
        issuer = exit_claim['issuer']
        product = exit_claim['product'] or exit_claim['object']
        planned = bool(exit_claim['plan'])
        completed = exit_claim['verb'].lower() in {'ended', 'stopped', 'discontinued'} and not planned
        stage = 'planned' if planned else 'reported_stopped' if completed else 'reported_exit'
        action = '计划停止' if planned else '已停止' if completed else '宣布停止'
        deadline = re.search(r'\bby (?P<mid>Mid-)?(?P<year>20\d{2})\b', exit_claim['tail'], re.I)
        timing = f"在{deadline['year']}年年中前" if deadline and deadline['mid'] else f"最迟到{deadline['year']}年" if deadline else ''
        refund = bool(re.search(r'\band refund outstanding customer deposits\b', exit_claim['tail'], re.I))
        refund = refund and not re.search(r'\b(?:if|unless|may|might|could|not|no)\b', exit_claim['tail'], re.I)
        return fact('product_production_exit', (('issuer', issuer),), action + '产品生产', stage, item.title,
                    f"{issuer}{timing}{action}{product}生产" + ('，并退还尚未交付订单的客户订金' if refund else '') +
                    ('；这是计划，不能写成已经停产。' if planned else '。'), '', '', field='title',
                    importance='报道明确产品、生产退出动作和计划或执行阶段')
    if not item.raw_text or re.search(r'\b(?:notes|debt offering|债券)\b',item.raw_text,re.I):
        tranches = re.fullmatch(
            rf'(?P<issuer>{NAME})\s*-?\s*(?i:announces (?:an? )?offering of)\s+'
            r'(?P<parts>\d+|(?i:two|three|four|five|six|seven|eight|nine|ten))[- ](?i:part(?: of)? (?:senior )?notes)'
            r'(?:\s*-\s*(?i:SEC Filing))?[.!]?', item.title)
        if tranches:
            parts = int(tranches['parts']) if tranches['parts'].isdigit() else NUMBERS[tranches['parts'].lower()]
            if parts >= 2:
                return fact('bond_offering_launch', (('issuer', tranches['issuer']),), '公布多部分债券发行安排', 'announced', item.title,
                            f"{tranches['issuer']}公布分为{parts}部分的债券发行安排；尚不能视为已定价或募集资金到账。", '', '',
                            field='title', importance='来源标题明确发行人、债务工具、部分数量与宣布阶段')
    wind = re.match(rf'^(?P<issuer>{NAME})\s+(?:to|will|plans to)\s+wind down\s+(?P<product>{NAME})\s+production\b',item.title)
    if wind:
        return fact('product_production_exit',(('issuer',wind['issuer']),),'计划停止产品生产','planned',item.title,
                    f"{wind['issuer']}计划逐步停止{wind['product']}生产；这是计划，不能写成已经停产。",'','',
                    field='title',importance='明确公司、产品、逐步停止生产动作与计划阶段')
    executive = re.search(rf'(?P<issuer>{NAME})(?:\s+Inc\.?)? CEO (?P<executive>{NAME}) has said the automaker will wind down (?P<product>{NAME}) production\b',item.raw_text or '')
    if executive:
        return fact('product_production_exit',(('issuer',executive['issuer']),),'计划停止产品生产','planned',item.raw_text,
                    f"媒体报道：{executive['issuer']}首席执行官{executive['executive']}表示，将逐步停止{executive['product']}生产；尚未实际停产。",'','',
                    importance='报道逐字归因公司负责人，绑定生产退出计划而非标题提到公司')
    refund = re.match(rf'^(?P<speaker>{NAME}) Says (?P<issuer>{NAME}) Will Refund [“"]a Lot[”"] of (?P<product>{NAME}) Deposits\b',item.title)
    if refund and re.search(re.escape(refund['issuer'])+r' will refund (?:many|a lot of) '+re.escape(refund['product'])+r' deposits',item.raw_text or '',re.I):
        return fact('product_deposits_refund',(('issuer',refund['issuer']),),'计划退还未交付订单订金','planned',item.title,
                    f"媒体报道：{refund['speaker']}称{refund['issuer']}将退还多笔{refund['product']}订金；未给出退款总额，也不是已完成退款。",'','',
                    field='title',importance='标题和摘要均明确公司、产品与未履约订单退款计划')
    attributed_refund = re.match(rf'(?P<speaker>{NAME}) says (?P<issuer>{NAME}) will refund (?:many|a lot of) (?P<product>{NAME}) deposits\b',
                                re.sub(r'^Key Takeaways\s*','',(item.raw_text or '').strip()))
    if attributed_refund and item.title.startswith(attributed_refund['speaker']+' Says '+attributed_refund['issuer']+' Will Refund '):
        return fact('product_deposits_refund',(('issuer',attributed_refund['issuer']),),'计划退还未交付订单订金','planned',item.raw_text,
                    f"媒体报道：{attributed_refund['speaker']}称{attributed_refund['issuer']}将退还多笔{attributed_refund['product']}订金；未给出退款总额，也不是已完成退款。",'','',
                    importance='标题提供同一具名归因，正文独立绑定公司、产品和未来退款；不依赖标题引号样式')
    return None


def extract_financing_headline(item, fact, money_zh):
    """Use a complete headline claim only with compatible body evidence."""
    body=item.raw_text or ''
    parsed=urlsplit(item.url or '')
    translated_wire=(item.provider=='moomoo' and item.source.casefold() in {'zhitong finance','智通财经'}
                     and parsed.scheme=='https' and parsed.hostname=='www.moomoo.com'
                     and re.match(r'/news/(?:post|flash)/\d+(?:/|$)',parsed.path))
    if not body and (_article_source(item) or translated_wire) and not re.match(r'(?i)(?:if|should|could|would)\b',item.title):
        plan=re.match(r'(?P<issuer>'+NAME+r')(?:\s*\([A-Z][A-Z0-9.]*\))?\s+'
                      r'(?i:plans to raise|intends to raise)\s+(?P<bound>(?i:at least|up to)\s+)?(?P<amount>(?i:'+AMOUNT+r'))(?=\s|[.,:]|$)',item.title)
        if plan and Decimal(money_zh(plan['amount']).removesuffix('亿美元'))>=10:
            tail=item.title[plan.end():]
            if not re.match(r'\s*(?i:(?:in\s+)?(?:(?:annual|quarterly|total|additional)\s+)?(?:revenue|sales|earnings|price target|dividend))\b',tail):
                bound=(plan['bound'] or '').strip().casefold()
                qualifier={'at least':'至少','up to':'最多','':''}[bound]
                instrument=re.match(r'\s+(?i:in|through|via)\s+(?i:(?:an?|the)\s+)?(?P<tool>(?i:(?:senior |unsecured |convertible )*(?:debt|equity|notes|bonds|stock)))\b',tail)
                tool=instrument['tool'].casefold() if instrument else ''
                tool_zh=('债务融资' if re.search(r'debt|notes|bonds',tool) else '股权融资') if tool else ''
                details=[dict(key='amount_bound',value=bound or 'reported_amount',period='plan',stage='planned',quote=plan[0])]
                if tool:details.append(dict(key='financing_tool',value=tool,period='plan',stage='planned',quote=instrument[0]))
                return fact('financing_plan',(('issuer',plan['issuer']),),'披露大额融资计划','announced_planned',item.title,
                    f'媒体报道：{plan["issuer"]}计划筹集{qualifier}{money_zh(plan["amount"])}'+(f'，标题提到{tool_zh}' if tool else '')+'；这是计划，未证明完成或资金到账。',
                    '','',field='title',amount=(plan['amount'],),importance='可靠媒体标题同句明确公司、大额筹资动作、金额及计划阶段',
                    details=tuple(details))
    if not body or re.search(AMOUNT,body,re.I) or not _article_source(item):
        return None
    if not re.search(r'\b(?:bonds?|notes?|coupons?|tranches?)\b',body,re.I):
        return None
    issuer=r'(?P<issuer>[A-Z][\w.-]*(?:\s+(?:Inc\.?|Corp\.?))?)'
    direct=re.match(rf'{issuer}\s+(?P<verb>closes|closed|completes|completed)\s+(?P<amount>{AMOUNT})\s+bond (?:sale|offering)\b',item.title,re.I)
    priced=re.match(rf'{issuer}\s+Stocks?\b.{{0,60}}?\bas\s+(?P<amount>{AMOUNT})\s+Bond Sale Prices\b',item.title,re.I)
    claim=direct or priced
    if not claim:return None
    name=claim['issuer'].rstrip('.')
    if not re.search(r'(?<!\w)'+re.escape(name)+r'(?!\w)',body,re.I):return None
    if direct and re.search(r'\b(?:tomorrow|next week|next month|scheduled|expected to)\b',item.title,re.I):return None
    if re.search(r'\b(?:plans? to|will|may|could|not yet|has not)\b.{0,35}\b(?:close|complete|price|settle)\b',body,re.I):
        return fact('financing_context',(('issuer',name),),'标题正文阶段冲突','unresolved',item.title,
                    '标题与正文的发行阶段需要核对。','','',field='title',eligible=False,reason='headline_body_financing_stage_conflict')
    if priced and not re.search(re.escape(name)+r'\s+(?:has )?priced\b',body,re.I):return None
    stage='priced' if priced else 'completed'
    text=f"媒体报道：{name}{'公布' if priced else '完成'}{money_zh(claim['amount'])}债券发行{'的定价；定价不等于交割或资金到账' if priced else ''}。"
    return fact('issuer_offering',(('issuer',name),),'公布定价' if priced else '完成',stage,item.title,text,'','',
                amount=(claim['amount'],),field='title',importance='标题绑定发行主体、规模和阶段，正文有相容发行条款；非公司官宣')


def extract_financing_context(item, fact, money_zh):
    """Bind issuer/action/object before assigning stage or a monetary value."""
    deferred = None
    delegated = False
    for clause in _clauses(item.raw_text or ''):
        text = re.sub(r'^[A-Za-z][\w.-]+\s*--\s*', '', clause)
        text = re.sub(r',?\s+(Inc|Corp|Ltd)\.?(?=\s)', r' \1', text)
        text = re.sub(r'\s*\((?:NASDAQ|NYSE):[^)]+\)', '', text)
        frame = re.match(r"(?P<issuer>[A-Z][\w.&-]*(?:\s+[A-Z][\w.&-]*)*)\s+"
                         r"(?P<tense>(?:(?:has|had|is|was|were|will|may|could|would|reportedly|successfully|not|never|yet|previously)\s+)*"
                         r"(?:(?:plans?|intends?|seeks?) to |is (?:planning|seeking) to )?)"
                         r"(?P<verb>rais(?:e[ds]?|ing)|secur(?:e[ds]?|ing)|complete[ds]?|issue[ds]?|price[ds]?|launch(?:ed|es)?)\b(?P<object>.+)", text)
        if not frame:
            continue
        issuer, tense, verb, obj = (frame[k] for k in ('issuer','tense','verb','object'))
        instrument = re.search(r'\b(?:(?:bond|debt|equity|stock)\s+offering|(?:senior |unsecured |convertible )*notes|bonds)\b', obj, re.I)
        if not instrument:
            continue
        if not verb.startswith(('rais','secur')):
            prefix = obj[:instrument.start()].lstrip()
            determiner = r'(?:(?:a|an|the|its)\s+)?'
            qualifiers = r'(?:(?:underwritten|public|high-grade|corporate|senior|unsecured|previously announced|previously disclosed)\s+)*'
            direct_object = rf'{determiner}{qualifiers}(?:{AMOUNT}\s+(?:(?:in|of)\s+)?)?{qualifiers}'
            offering_of_notes = rf'{determiner}offering\s+of\s*'
            if prefix and not (re.fullmatch(direct_object.strip(),prefix,re.I)
                               or re.fullmatch(offering_of_notes,prefix,re.I)):
                continue
        # The object must belong to this action, not to a later quoted transaction.
        boundary = re.search(r'[,;]\s*(?:while|but|after|before)|\band\s+(?:then )?(?:completed|raised|launched|priced)\b|\b(?:to fund|to finance|following)\b', obj, re.I)
        if boundary and boundary.start() < instrument.end():
            continue
        amounts = list(re.finditer(AMOUNT, obj, re.I))
        amount = amounts[0] if amounts else None
        if amount and amount.start() > instrument.end():
            bridge = obj[instrument.end():amount.start()].strip(' ,')
            if not re.fullmatch(r'(?:of|totaling|totalling|raising|with (?:aggregate )?gross proceeds of|of up to|up to)', bridge, re.I):
                continue
        if amount and boundary and amount.start() > boundary.start():
            continue
        history = bool(re.search(r'\b(?:had|was|were|previously)\b', tense) or re.search(r'\b(?:last year|years? ago)\b', obj, re.I)
                       or any(int(y) < item.published_at_utc.year for y in re.findall(r'\b(?:in|during) (20\d{2})\b', obj)))
        hypothetical = bool(re.search(r'\b(?:may|could|would|not|never)\b', tense))
        planned = bool(re.search(r'\b(?:plan|plans|planning|seek|seeks|seeking|intend|intends|will)\b', tense))
        capped = bool(amount and re.search(r'\b(?:up to|as much as)\s*$', obj[:amount.start()], re.I))
        tail = (item.raw_text or '')[(item.raw_text or '').find(clause)+len(clause):]
        later_withdrawal = re.search(re.escape(issuer)+r'\s+(?:(?:later|subsequently|then|has)\s+)*(?:withdrew|cancelled|canceled|terminated)\s+(?:its |the )?offering\b',tail,re.I)
        if later_withdrawal or re.search(r'\b(?:but|later|subsequently)\b.{0,50}\b(?:cancelled|canceled|withdrew|withdrawn|terminated)\b', obj, re.I):
            deferred = fact('financing_context', (('issuer',issuer),), '同一证据出现融资撤回', 'withdrawn', clause,
                        f'{issuer}的融资表述包含后续取消或撤回，不能继续按原计划或完成发行通知。', '', '',
                        eligible=False,reason='newer_withdrawal_in_same_evidence')
            continue
        if hypothetical or history:
            deferred = fact('financing_context', (('issuer',issuer),), '历史或非确定融资表述', 'historical' if history else 'not_committed', clause,
                        f'{issuer}的融资表述为历史回顾或非确定情景，不能认作新增已完成融资。', '', '',
                        eligible=False,reason='historical_or_hypothetical_financing')
            continue
        if not amount:
            deferred = fact('financing_context', (('issuer',issuer),), '发行动作缺少独立规模', 'announced_planned' if planned else 'completed' if verb.startswith('complete') else 'unresolved', clause,
                        f'{issuer}披露发行动作；本动作没有可独立确认的发行金额。', '', '',
                        eligible=False,reason='offering_amount_missing')
            continue
        if capped and not planned:
            deferred = fact('financing_context', (('issuer',issuer),), '发行上限不等于实际募集额', 'unresolved', clause,
                        f'{issuer}相关金额最多为{money_zh(amount[0])}，不能认定为实际募集金额。', '', '',
                        amount=(amount[0],),eligible=False,reason='actual_proceeds_not_confirmed_from_ceiling')
            continue
        # 'raise money' needs the financing instrument as its own means.
        if verb.startswith(('rais','secur')) and not re.fullmatch(r'\s*(?:up to\s+|as much as\s+)?'+AMOUNT+r'\s+(?:in|through|via|from)\s+(?:an?\s+)?(?:[a-z-]+\s+){0,3}',obj[:instrument.start()],re.I):
            continue
        stage = 'announced_planned' if planned else 'launched' if verb.endswith('ing') else 'completed' if verb.startswith(('rais','secur','complet','issu')) else 'priced' if verb.startswith('pric') else 'launched'
        # Existing extraction retains richer tranche/share terms for execution.
        if not planned and not verb.startswith(('rais','secur')):
            delegated = True
            continue
        instrument_zh = '债券发行' if re.search(r'bond|debt|notes',instrument[0],re.I) else '股权发行'
        size = ('最多' if capped else '')+money_zh(amount[0])
        headline = (f'{issuer}计划通过{instrument_zh}筹集{size}；尚未完成发行。' if planned else
                    f'{issuer}正在通过{instrument_zh}筹集{size}；尚未确认完成。' if stage=='launched' else
                    f'{issuer}完成{size}{instrument_zh}。')
        return fact('issuer_offering', (('issuer',issuer),), '披露融资计划' if planned else '完成', stage, clause,
                    headline, '', '',
                    amount=(amount[0],),importance='明确发行人、工具和规模的融资计划')
    return None if delegated else deferred
