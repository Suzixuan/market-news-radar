"""Deterministic high-urgency news prefilter for Telegram fallback.

The rules do not produce investment advice.  A match requires both explicit
watchlist-company subject evidence and a contextual event phrase; provider
``related_symbols`` or a lone keyword is never sufficient.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from app.alerts.decision import AlertDecision
from app.alerts.novelty import material_fact_keys
from app.core.config import RelationsConfig, WatchlistConfig
from app.models.news import NewsItem
from app.services.ticker_news_relevance import TickerNewsRelevanceService


@dataclass(frozen=True)
class UrgentRule:
    rule_id: str
    event_type: str
    label_zh: str
    reason_zh: str
    groups: tuple[tuple[str, ...], ...]

    def matches(self, text: str) -> bool:
        return all(any(re.search(pattern, text, re.I) for pattern in group) for group in self.groups)


@dataclass(frozen=True)
class RuleAssessment:
    candidate_symbols: tuple[str, ...]
    matched_rule: UrgentRule | None = None
    primary_symbol: str | None = None

    @property
    def is_candidate(self) -> bool:
        return bool(self.candidate_symbols)

    @property
    def is_critical(self) -> bool:
        return self.matched_rule is not None and self.primary_symbol is not None


URGENT_RULES: tuple[UrgentRule, ...] = (
    UrgentRule(
        "force_majeure",
        "项目执行",
        "不可抗力或重大履约风险",
        "不可抗力通知可能改变项目履约、付款或成本风险，需要立即核对原文与公司确认。",
        ((r"\bforce majeure\b",), (r"\bnotice\b", r"\bdeclar(?:e|es|ed|ing)\b", r"\binvok(?:e|es|ed|ing)\b", r"\bissu(?:e|es|ed|ing)\b", r"\bsent\b", r"\bfiled\b")),
    ),
    UrgentRule(
        "data_center_delay_cancel",
        "项目执行",
        "数据中心延期或取消风险",
        "数据中心项目延期、取消或许可受阻可能改变建设节奏、合同履约与资本开支预期。",
        ((r"\bdata[ -]?cent(?:er|re)s?\b", r"\bproject jupiter\b"), (r"\bdelay(?:s|ed|ing)?\b", r"\bcancel(?:s|led|ing|lation)?\b", r"\bpostpon(?:e|es|ed|ing)\b", r"\bpermit(?:ting)?\b", r"\bforce majeure\b")),
    ),
    UrgentRule(
        "guidance_change",
        "业绩指引",
        "业绩指引发生实质变化",
        "公司上调、下调或撤回业绩指引，会直接改变市场对近期经营结果的预期。",
        ((r"\bguidance\b", r"\boutlook\b", r"\b(?:revenue|earnings|profit) forecast\b"), (r"\brais(?:e|es|ed|ing)\b", r"\blift(?:s|ed|ing)?\b", r"\bboost(?:s|ed|ing)?\b", r"\bcut(?:s|ting)?\b", r"\blower(?:s|ed|ing)?\b", r"\breduc(?:e|es|ed|ing)\b", r"\bwithdraw(?:s|n|ing)?\b", r"\bsuspend(?:s|ed|ing)?\b")),
    ),
    UrgentRule(
        "financing",
        "融资",
        "新增股权或债务融资",
        "发行、ATM、可转债或债务融资可能改变稀释、杠杆与资金安排，需要立即核对规模和条款。",
        ((r"\bofferings?\b", r"\bat-the-market\b", r"\bATM (?:program|facility|offering)\b", r"\bconvertible (?:notes?|debt)\b", r"\bdebt financing\b", r"\bsenior notes?\b", r"\bbond offering\b", r"\bbond issu(?:e|es|ance|ing)\b", r"\broadshow\b", r"\bnotes? issu(?:e|es|ance|ing)\b"), (r"\bannounc(?:e|es|ed|ing)\b", r"\blaunch(?:es|ed|ing)?\b", r"\bpric(?:e|es|ed|ing)\b", r"\bfile(?:s|d|ing)?\b", r"\benter(?:s|ed|ing)?\b", r"\brais(?:e|es|ed|ing)\b", r"\bpropos(?:e|es|ed|ing)\b", r"\bprice(?:s|d)?\b", r"\bbegins?\b")),
    ),
    UrgentRule(
        "bankruptcy_restructuring",
        "重组",
        "破产或重大重组",
        "破产申请或重大债务重组可能改变公司的持续经营、债权和股权结构。",
        ((r"\bbankrupt(?:cy)?\b", r"\bchapter 11\b", r"\brestructur(?:e|es|ed|ing)\b"), (r"\bfile(?:s|d|ing)?\b", r"\bseek(?:s|ing)?\b", r"\benter(?:s|ed|ing)?\b", r"\bannounc(?:e|es|ed|ing)\b", r"\bplan(?:s|ned|ning)?\b", r"\bconsider(?:s|ed|ing)?\b")),
    ),
    UrgentRule(
        "merger_acquisition",
        "并购",
        "并购交易发生重大进展",
        "合并、收购、终止或完成交易会改变公司控制权、估值或业务边界。",
        ((r"\bmerger\b", r"\bacquisition\b", r"\bacquir(?:e|es|ed|ing)\b", r"\bbuyout\b"), (r"\bagree(?:s|d|ing)?\b", r"\bannounc(?:e|es|ed|ing)\b", r"\bterminat(?:e|es|ed|ing)\b", r"\bcomplet(?:e|es|ed|ing)\b", r"\breject(?:s|ed|ing)?\b", r"\boffer(?:s|ed|ing)?\b")),
    ),
    UrgentRule(
        "customer_loss",
        "客户关系",
        "重要客户流失",
        "重要客户终止或取消合作可能影响收入集中度和近期订单。",
        ((r"\bcustomer\b", r"\bclient\b"), (r"\bterminat(?:e|es|ed|ing)\b", r"\bcancel(?:s|led|ing|lation)?\b", r"\bdrop(?:s|ped|ping)?\b", r"\bleav(?:e|es|ing)\b", r"\blos(?:e|es|t|ing)\b"), (r"\bmajor\b", r"\bkey\b", r"\blargest\b", r"\bmaterial\b", r"\bbillion\b", r"\bmillion\b")),
    ),
    UrgentRule(
        "major_contract",
        "重大合同",
        "重大合同签订、获得、丢失或取消",
        "重大合同的签订、获得、终止或取消可能改变收入可见性和客户关系。",
        ((r"\bcontract\b", r"\bagreement\b", r"\border\b", r"\bdeal\b"), (r"\bwin(?:s)?\b", r"\bwon\b", r"\baward(?:s|ed|ing)?\b", r"\bsecur(?:e|es|ed|ing)\b", r"\bsign(?:s|ed|ing)?\b", r"\bcancel(?:s|led|ing|lation)?\b", r"\bterminat(?:e|es|ed|ing)\b", r"\blos(?:e|es|t|ing)\b"), (r"\bmajor\b", r"\bmaterial\b", r"\bbillion\b", r"\bmillion\b", r"\bmulti[- ]year\b", r"\b(?:1[0-9]|[2-9][0-9])[- ]year\b", r"\blargest\b")),
    ),
    UrgentRule(
        "executive_departure",
        "管理层",
        "CEO/CFO 离任或被免职",
        "核心高管突然离任或被免职可能改变治理、战略和财务执行。",
        ((r"\bCEO\b", r"\bCFO\b", r"\bchief executive\b", r"\bchief financial officer\b"), (r"\bresign(?:s|ed|ing|ation)?\b", r"\bstep(?:s|ped|ping)? down\b", r"\bremov(?:e|es|ed|ing)\b", r"\bfir(?:e|es|ed|ing)\b", r"\bterminat(?:e|es|ed|ing)\b", r"\boust(?:s|ed|ing)?\b", r"\bdepart(?:s|ed|ing|ure)?\b", r"\bexit(?:s|ed|ing)?\b", r"\bleav(?:e|es|ing)\b", r"\bstep(?:s|ped|ping)? aside\b", r"\breplac(?:e|es|ed|ing)\b")),
    ),
    UrgentRule(
        "quarterly_results",
        "财报",
        "季度业绩大幅超预期或不及预期",
        "季度业绩明显偏离预期会改变市场对近期盈利的判断；仅为例行披露且无预期差时不单独通知。",
        ((r"\b(?:Q[1-4]|fiscal|first|second|third|fourth)[- ]?(?:quarter|q)?\b", r"\bquarterly\b", r"\bearnings\b", r"\bresults\b"), (r"\b(?:beats?|misses?|tops?|exceeds?|falls? short)\b",), (r"\b(?:estimat|expect|consensus|analyst)",)),
    ),
    UrgentRule(
        "regulatory_investigation",
        "监管调查",
        "重大监管或执法调查",
        "SEC、DOJ 或 FTC 的调查、传票或执法行动可能带来重大法律和经营影响。",
        ((r"\bSEC\b", r"\bDOJ\b", r"\bFTC\b", r"\bdepartment of justice\b", r"\bfederal trade commission\b"), (r"\binvestigation\b", r"\bprobe\b", r"\bsubpoena\b", r"\bcharg(?:e|es|ed|ing)\b", r"\benforcement\b")),
    ),
    UrgentRule(
        "material_lawsuit",
        "重大诉讼",
        "可能产生重大影响的诉讼",
        "涉及重大金额、禁令、反垄断或核心专利的诉讼可能显著影响公司经营。",
        ((r"\blawsuit\b", r"\blitigation\b", r"\bsu(?:e|es|ed|ing)\b", r"\bcourt\b"), (r"\bmaterial\b", r"\bbillion\b", r"\bmillion\b", r"\bantitrust\b", r"\bpatent\b", r"\binjunction\b", r"\bdamages\b")),
    ),
    UrgentRule(
        "export_sanction",
        "出口限制",
        "出口限制或制裁",
        "出口管制、制裁或实体清单变化可能直接限制产品销售、供应链或客户交付。",
        ((r"\bexport (?:restriction|control|ban)s?\b", r"\bsanction(?:s|ed)?\b", r"\bblacklist(?:s|ed)?\b", r"\bentity list\b"), (r"\bimpos(?:e|es|ed|ing)\b", r"\badd(?:s|ed|ing)?\b", r"\brestrict(?:s|ed|ing)?\b", r"\bblock(?:s|ed|ing)?\b", r"\bban(?:s|ned|ning)?\b", r"\bsubject to\b")),
    ),
    UrgentRule(
        "product_ban_recall",
        "产品监管",
        "产品禁售或召回",
        "产品禁售或召回可能影响销量、成本、合规责任和品牌信誉。",
        ((r"\bproduct\b", r"\bdevice\b", r"\bvehicle\b", r"\bdrug\b", r"\bmodel\b"), (r"(?<!ray-)\bban(?:s|ned|ning)?\b", r"\brecall(?:s|ed|ing)?\b", r"\bsuspend(?:s|ed|ing)? sales\b", r"\bhalt(?:s|ed|ing)? sales\b")),
    ),
    UrgentRule(
        "outage_cyber",
        "运营中断",
        "重大服务中断或网络安全事件",
        "重大中断、勒索软件或数据泄露可能影响客户、运营连续性和潜在责任。",
        ((r"\boutage\b", r"\bservice disruption\b", r"\bcybersecurity breach\b", r"\bdata breach\b", r"\bransomware\b", r"\bcyber ?attack\b"), (r"\breport(?:s|ed|ing)?\b", r"\bsuffer(?:s|ed|ing)?\b", r"\bconfirm(?:s|ed|ing)?\b", r"\bdisclos(?:e|es|ed|ing)\b", r"\bhit by\b", r"\bexperienc(?:e|es|ed|ing)\b", r"\bcaus(?:e|es|ed|ing)\b")),
    ),
    UrgentRule(
        "fda_regulatory_decision",
        "监管决定",
        "FDA 或监管决定",
        "FDA 或其他监管机构的批准、拒绝、临床暂停或警告可能改变产品商业化路径。",
        ((r"\bFDA\b", r"\bfood and drug administration\b", r"\bregulator(?:y|s)?\b"), (r"\bapprov(?:e|es|ed|al)\b", r"\breject(?:s|ed|ion)?\b", r"\bden(?:y|ies|ied|ial)\b", r"\bdecision\b", r"\bclinical hold\b", r"\bwarning letter\b")),
    ),
    UrgentRule(
        "dividend_suspension",
        "股东回报",
        "股息暂停或取消",
        "暂停、取消或大幅削减股息通常反映资本分配或现金流安排出现重要变化。",
        ((r"\bdividend\b",), (r"\bsuspend(?:s|ed|ing)?\b", r"\bhalt(?:s|ed|ing)?\b", r"\beliminat(?:e|es|ed|ing)\b", r"\bcancel(?:s|led|ing|lation)?\b", r"\bcut(?:s|ting)?\b")),
    ),
    UrgentRule(
        "material_buyback",
        "股份回购",
        "重大股份回购计划",
        "达到明确金额或比例的回购授权可能显著改变资本分配与流通股本。",
        ((r"\bbuyback\b", r"\bshare repurchase\b"), (r"\bannounc(?:e|es|ed|ing)\b", r"\bapprov(?:e|es|ed|ing)\b", r"\bauthoriz(?:e|es|ed|ing)\b", r"\bincreas(?:e|es|ed|ing)\b", r"\bexpand(?:s|ed|ing)?\b", r"\blaunch(?:es|ed|ing)?\b", r"\bset(?:s)?\b", r"\bon\b"), (r"\b\$?\d+(?:\.\d+)?\s*(?:billion|million|bn|m)\b", r"\b\d+(?:\.\d+)?%\b")),
    ),
    UrgentRule(
        "stock_split",
        "拆股",
        "拆股或合股安排",
        "拆股改变每股价格与股数，不改变持仓总值；可能影响下单门槛与流动性。",
        ((r"\b(?:stock|share)\s+split\b", r"\bsplitting\s+its\s+stock\b", r"\bsplit\s+its\s+stock\b", r"\b\d+-for-\d+\b"),),
    ),
    UrgentRule(
        "product_halt",
        "产品",
        "产品停产或终止",
        "停产或终止产品线会影响相关收入、订单与产能安排，需核对替代计划与时间表。",
        ((r"\b(?:end|ends|ended|ending|halt|halts|halted|stop|stops|stopped|discontinu\w*|kill\w*)\b",),
         (r"\bproduction\b", r"\bproduction line\b", r"\bmanufactur\w*\b")),
    ),
    UrgentRule(
        "index_inclusion",
        "指数调入",
        "被纳入主要指数",
        "被纳入指数会带来被动资金买盘，但需核对生效日、权重与指数规则。",
        ((r"\b(?:joins?|joined|joining|added to|to be added|inclusion in|will join)\b",),
         (r"\bS&P 500\b", r"\bNasdaq-100\b", r"\bRussell\b", r"\bMSCI\b", r"\bDow Jones\b", r"\b\d{2,3}\s+index\b")),
    ),
)


class UrgentRuleEngine:
    def __init__(self, watchlist: WatchlistConfig, relations: RelationsConfig) -> None:
        self.watchlist = watchlist
        self.relevance = TickerNewsRelevanceService(watchlist, relations)

    def assess(self, item: NewsItem) -> RuleAssessment:
        from app.alerts.breaking_evidence import extract_event, actor_symbols
        if (item.provider=='sec_edgar' and item.official_source is True
                and item.provider_metadata.get('issuer_identity_verified') is True
                and item.provider_metadata.get('evidence_level')=='metadata_only'
                and not item.raw_text):
            return RuleAssessment(tuple(symbol for symbol in item.related_symbols
                                         if symbol in self.watchlist.all_symbols()))
        fact = extract_event(item)
        if fact and fact.eligible:
            actors = actor_symbols(fact, self.watchlist.symbol_details)
            if actors:
                mapping = {"company_acquisition": "merger_acquisition", "asset_purchase": "merger_acquisition",
                           "issuer_offering": "financing", "financing_plan": "financing", "equity_investment": "financing", "financing_support": "financing",
                           "capital_disclosure": "financing", "stock_split": "financing",
                           "guidance_range": "guidance_change", "guidance_revision": "guidance_change", "guidance_outlook": "guidance_change",
                           "service_recovery": "outage_cyber", "service_outage": "outage_cyber", "cybersecurity_breach": "outage_cyber",
                           "commercial_supply": "major_contract", "customer_concentration": "major_contract", "contract_cancelled": "major_contract",
                           "contract_nonrenewal": "major_contract", "contract_agreement": "major_contract",
                           "acquisition_agreement": "merger_acquisition", "buyback_authorization": "material_buyback",
                           "project_cancelled": "data_center_delay_cancel", "project_execution": "data_center_delay_cancel", "court_order": "material_lawsuit",
                           "investment_approval": "regulatory_investigation", "executive_governance": "executive_departure",
                           "quarterly_results": "quarterly_results"}
                rule_id = mapping.get(fact.kind)
                rule = next((rule for rule in URGENT_RULES if rule.rule_id == rule_id), None)
                if rule is None:
                    rule = UrgentRule("evidence_major_action", fact.kind, fact.headline, fact.importance, ())
                return RuleAssessment(tuple(actors), rule, actors[0])
        provider_symbols = [
            symbol.upper()
            for symbol in item.related_symbols
            if symbol.upper() in set(self.watchlist.all_symbols())
        ]
        # Provider relations are candidate hints, not authority. Some real
        # Finnhub rows label an Oracle headline as BE-only, so also inspect the
        # bounded 61-name watchlist and let explicit title/summary evidence win.
        symbols = tuple(
            dict.fromkeys([*provider_symbols, *self.watchlist.all_symbols()])
        )
        candidates = tuple(
            symbol for symbol in symbols if self._has_subject_evidence(item, symbol)
        )
        if not candidates:
            return RuleAssessment(candidate_symbols=())
        if re.match(r"^Top (?:Midday|Morning|After-Hours) Stories\s*:", item.title, re.I):
            return RuleAssessment(candidates)
        if re.search(r":\s*(?:why|what|how|is|are|will|should)\b[^?]*\?$", item.title, re.I):
            return RuleAssessment(candidates)
        text = self._text(item)
        for rule in URGENT_RULES:
            if not rule.matches(text):
                continue
            # A rule is a headline-level event signal: if the core event word only
            # appears deep in the body, the article is usually commentary about
            # something else (e.g. a CRO appointment mentioned after "trading lower").
            if not any(re.search(pattern, item.title, re.I) for pattern in rule.groups[0]):
                continue
            for symbol in candidates:
                if self._subject_and_rule_share_context(item, symbol, rule):
                    return RuleAssessment(candidates, rule, symbol)
        return RuleAssessment(candidates)

    def fallback_decision(self, item: NewsItem, assessment: RuleAssessment, *, ai_reason: str) -> AlertDecision:
        if not assessment.is_critical:
            raise ValueError("rule fallback requires a critical assessment")
        rule = assessment.matched_rule
        symbol = str(assessment.primary_symbol)
        assert rule is not None
        status = self._source_status(item)
        boundary = "初步线索：规则只识别到事件信号，可能误判；金额、条款与阶段以原文和公司披露为准。"
        if ai_reason:
            boundary += f" AI 状态：{ai_reason}。"
        facts = material_fact_keys(item)
        label = rule.label_zh
        if rule.rule_id in {"stock_split", "material_buyback", "index_inclusion", "product_halt"}:
            boundary = ("初步线索：规则只识别到「" + label + "」信号，可能误判；具体条款与生效时间"
                        "以原文和公司披露为准。")
        else:
            boundary = "初步线索：规则只识别到事件信号，可能误判；金额、条款与阶段以原文和公司披露为准。"
        detail = item.title
        if rule.rule_id == "regulatory_investigation" and "status:investigation_closed" in facts:
            label = "监管调查已结束"
            detail = "报道表示相关调查已经结束。"
            if re.search(r"\bwithout (?:pursuing |taking )?legal action\b", self._text(item), re.I):
                detail += "报道同时表示未采取法律行动。"
        elif rule.rule_id in {"force_majeure", "data_center_delay_cancel", "major_contract"} and "status:contract_reaffirmed" in facts:
            label = "重申合同承诺"
            detail = "报道提及重申既有合同承诺；这不等于新签合同或项目延期已解除。"
        return AlertDecision(
            action="BREAKING",
            primary_symbols=[symbol],
            related_symbols=[s for s in assessment.candidate_symbols if s != symbol],
            event_type=rule.event_type,
            new_fact_zh=f"{symbol} 报道涉及{label}",
            fact_detail_zh=detail,
            why_it_matters_zh=rule.reason_zh,
            uncertainty_zh=boundary,
            evidence_ids=[item.id],
            analysis_mode="rule_fallback",
            status_label=status,
            rule_id=rule.rule_id,
            reason_if_not_pushed=None,
        )

    def _has_subject_evidence(self, item: NewsItem, symbol: str) -> bool:
        # Reuse the stricter presentation evidence contract: a trusted company
        # name in a platform/peer roll-call is not enough, while a RELATED
        # classification can qualify when the target is actually in the title.
        return self.relevance.content_evidence(item, symbol) is not None

    def _subject_and_rule_share_context(self, item: NewsItem, symbol: str, rule: UrgentRule) -> bool:
        names = self._subject_names(symbol)
        title = item.title
        if rule.rule_id == "guidance_change" and re.search(
            r"\b(appoint\w*|appointment|named|hires?|joins? as|board member)\b", title, re.I,
        ):
            return False
        if rule.rule_id == "merger_acquisition" and re.search(
            r"\b(voluntary buyout|job cuts?|employees?|workforce|layoffs?|severance)\b", title, re.I,
        ):
            return False
        if rule.rule_id == "material_buyback" and not re.search(
            r"\b(?:announc\w*|approv\w*|authoriz\w*|increas\w*|expand\w*|launch\w*)\b",
            title, re.I,
        ):
            return False
        if rule.rule_id == "material_lawsuit" and not re.search(
            r"\b(?:su(?:e|es|ed|ing)|file\w*|settle\w*|resolv\w*|rul\w*|"
            r"grant\w*|den\w*|order\w*|trial (?:begins|starts|opens)|"
            r"(?:lawsuit|litigation) (?:filed|dismissed|settled))\b",
            title, re.I,
        ):
            return False
        if rule.rule_id == "executive_departure" and not re.search(
            r"\b(?:resign\w*|step\w* down|step\w* aside|depart\w*|remov\w*|fir(?:es|ed|ing)|"
            r"terminat\w*|oust\w*|exit\w*|leav(?:e|es|ing)|replac\w*)\b",
            title, re.I,
        ):
            return False
        if rule.rule_id == "quarterly_results" and not re.search(
            r"\b(?:beats?|misses?|tops?|exceeds?|falls? short)\b", title, re.I,
        ):
            return False
        if rule.rule_id == "fda_regulatory_decision" and not re.search(
            r"\b(?:approv(?:es|ed)|grant\w* approval|reject\w*|den(?:ies|ied)|"
            r"decision|clinical hold|warning letter)\b",
            title, re.I,
        ):
            return False
        contexts = [item.title, *self._sentences(item.raw_text or "")]
        guidance_headline = rule.rule_id == "guidance_change" and bool(
            re.search(r"\b(?:guidance|outlook|forecast)\b", item.title, re.I)
            and not re.search(r"\b(?:analyst|price target|target price|[A-Z]{1,5} target)\b", item.title, re.I)
        )
        for context in contexts:
            filing_disclosure = rule.rule_id == "data_center_delay_cancel" and bool(
                re.search(r"\b(?:new SEC filing today|SEC filing today|in (?:a|its) SEC filing)\b", context, re.I)
                and re.search(r"\b(?:disclos(?:e|es|ed)|confirm(?:s|ed)|file(?:s|d))\b", context, re.I)
            )
            if (
                rule.rule_id in {
                    "guidance_change", "bankruptcy_restructuring", "data_center_delay_cancel", "major_contract"
                }
                and context != item.title
                and not filing_disclosure
                and not guidance_headline
            ):
                continue
            if rule.rule_id == "guidance_change" and re.search(
                r"\b(?:analyst|price target|target price|(?:its|his|her) [A-Z]{1,5} target)\b",
                context,
                re.I,
            ):
                continue
            if rule.rule_id == "data_center_delay_cancel":
                if re.search(r"\b(?:may|might|could|would|risk|questions|analyst)\b", context, re.I):
                    continue
                subject_positions = self._name_positions(context, names)
                delay_positions = [
                    match.start()
                    for match in re.finditer(
                        r"\b(?:delay(?:s|ed|ing)?|cancel(?:s|led|ing|lation)?|postpon(?:e|es|ed|ing))\b",
                        context,
                        re.I,
                    )
                ]
                if not any(0 <= delay - subject <= 100 for subject in subject_positions for delay in delay_positions):
                    continue
            if not self._contains(context, names) or not self._context_matches_rule(context, rule):
                continue
            if symbol == "MSTR" and not self._strategy_company_context(context):
                continue
            if rule.rule_id == "regulatory_investigation" and not self._regulatory_subject(context, names):
                continue
            if rule.rule_id == "major_contract" and not self._contract_subject(context, names):
                continue
            if (
                rule.rule_id in {"force_majeure", "data_center_delay_cancel"}
                and self._is_secondary_market_reaction(context, symbol)
            ):
                continue
            target_distance = self._subject_event_distance(context, names, rule)
            if target_distance is None or target_distance > 96:
                continue
            owner_distance = min(
                (
                    distance
                    for candidate in self.watchlist.all_symbols()
                    if (
                        distance := self._subject_event_distance(
                            context, self._subject_names(candidate), rule
                        )
                    )
                    is not None
                ),
                default=target_distance,
            )
            if target_distance <= owner_distance + 8:
                return True
        return False

    @staticmethod
    def _strategy_company_context(context: str) -> bool:
        if re.search(r"\b(?:MSTR|MicroStrategy|Strategy\s*(?:,?\s*Inc\.?|\(MSTR\)))\b", context, re.I):
            return True
        return bool(re.search(
            r"\bStrategy(?:'s)?\s+(?:announc(?:e|es|ed)|file(?:s|d)|"
            r"issu(?:e|es|ed)|pric(?:e|es|ed)|rais(?:e|es|ed)|"
            r"secur(?:e|es|ed)|acquir(?:e|es|ed)|report(?:s|ed))\b",
            context,
            re.I,
        ))

    @staticmethod
    def _regulatory_subject(context: str, names: Iterable[str]) -> bool:
        name = "(?:" + "|".join(re.escape(n) for n in names if n) + ")"
        target = rf"(?:[\w-]+\s+){{0,3}}{name}\b"
        action = r"(?:investigation|probe|subpoena|charges?|charged|investigat(?:e|es|ed|ing)|enforcement)"
        return bool(re.search(
            rf"\b{action}\b\s+(?:(?:into|of|against|on|to)\s+)?{target}"
            rf"|\b{name}\b[^.!?;\n]{{0,45}}\b(?:under investigation|"
            rf"receiv(?:e|es|ed)\s+(?:an?\s+)?(?:SEC|DOJ|FTC)\s+subpoena|"
            rf"fac(?:e|es|ed)\s+(?:an?\s+)?(?:SEC|DOJ|FTC)\s+{action})\b",
            context,
            re.I,
        ))

    @classmethod
    def _contract_subject(cls, context: str, names: Iterable[str]) -> bool:
        # Require a grammatical company/action link, not proximity to an
        # unrelated loss ("lost 97% ... order alongside Palantir's name").
        name = "(?:" + "|".join(re.escape(n) for n in names if n) + ")"
        action = r"(?:wins?|won|secures?|secured|signs?|signed|loses?|lost|cancels?|cancelled|canceled|terminates?|terminated|awards?|awarded)"
        obj = r"(?:contract|agreement|order|deal)"
        return bool(re.search(
            rf"\b{name}\b(?:\s*\([A-Z:.]+\))?\s+(?:(?:has|have|had|been|was|just|today|reportedly|successfully|announced(?: that)? it)\s+)*{action}\b[^.!?;\n]{{0,65}}\b{obj}\b"
            rf"|\b{obj}\b[^.!?;\n]{{0,45}}\b(?:awarded to|secured by|won by|cancelled by|canceled by|terminated by)\s+{name}\b",
            context, re.I,
        ))

    def _is_secondary_market_reaction(self, context: str, symbol: str) -> bool:
        target_names = self._subject_names(symbol)
        target_reaction = any(
            re.search(
                rf"(?<![0-9A-Za-z]){re.escape(name)}(?![0-9A-Za-z]).{{0,55}}"
                r"\b(?:fall(?:s|ing)?|fell|lower|sink(?:s|ing)?|sank|drop(?:s|ped|ping)?|"
                r"down|declin(?:e|es|ed|ing)|rall(?:y|ies|ied|ying)|ris(?:e|es|ing)|rose)\b",
                context,
                0 if name.isupper() and len(name) <= 5 else re.I,
            )
            for name in target_names
            if name
        )
        if not target_reaction:
            return False
        return any(
            candidate != symbol
            and self._contains(context, self._subject_names(candidate))
            for candidate in self.watchlist.all_symbols()
        )

    @classmethod
    def _subject_event_distance(
        cls, context: str, names: Iterable[str], rule: UrgentRule
    ) -> int | None:
        subject_positions = cls._name_positions(context, names)
        event_positions = [
            match.start()
            for group in rule.groups
            for pattern in group
            for match in re.finditer(pattern, context, re.I)
        ]
        if not subject_positions or not event_positions:
            return None
        return min(abs(subject - event) for subject in subject_positions for event in event_positions)

    @staticmethod
    def _context_matches_rule(context: str, rule: UrgentRule) -> bool:
        if not rule.matches(context):
            return False
        if rule.rule_id != "guidance_change":
            return True
        if re.search(
            r"\b(?:no|not|without)\b.{0,32}\b(?:guidance|outlook|forecast)\b",
            context,
            re.I,
        ):
            return False
        # Credit-rating outlook changes and generic analyst prose are not the
        # company's earnings guidance.  "Outlook" therefore needs an explicit
        # issuer/management action unless the sentence says "guidance" itself.
        if re.search(r"\b(?:rating|ratings|credit|moody'?s|fitch|s&p global)\b", context, re.I):
            return False
        if re.search(r"\bguidance\b", context, re.I):
            return True
        # Headline forms such as "Nebius Lowers FY Outlook" / "Raises Full-Year
        # Forecast" name the direction directly before outlook/forecast.
        if re.search(
            r"\b(?:lower(?:s|ed|ing)?|cut(?:s|ting)?|trim(?:s|med|ming)?|slash(?:es|ed|ing)?|"
            r"rais(?:e|es|ed|ing)|lift(?:s|ed|ing)?|boost(?:s|ed|ing)?|hike(?:s|d|ing)?|"
            r"reduc(?:e|es|ed|ing)|improv(?:e|es|ed|ing))\b"
            r".{0,40}\b(?:outlook|forecast)\b",
            context,
            re.I,
        ):
            return True
        if re.search(
            r"\b(?:outlook|forecast)\b.{0,30}\b"
            r"(?:lowered|cut|trimmed|slashed|raised|boosted|lifted|improved)\b",
            context,
            re.I,
        ):
            return True
        return bool(
            re.search(
                r"\b(?:management|the company|company now|now expects?|now sees?|"
                r"revis(?:e|es|ed|ing) its|rais(?:e|es|ed|ing) its|"
                r"cut(?:s|ting)? its|withdraw(?:s|n|ing)? its)\b",
                context,
                re.I,
            )
        )

    def _subject_names(self, symbol: str) -> list[str]:
        details = self.watchlist.symbol_details.get(symbol, {})
        names = [symbol]
        if isinstance(details, dict):
            if details.get("company"):
                names.append(str(details["company"]))
            names.extend(str(value) for value in details.get("aliases", []) if value)
        return names

    @classmethod
    def _contains(cls, text: str, names: Iterable[str]) -> bool:
        return bool(cls._name_positions(text, names))

    @staticmethod
    def _name_positions(text: str, names: Iterable[str]) -> list[int]:
        positions: list[int] = []
        for name in names:
            value = str(name).strip()
            if not value:
                continue
            # Short ticker symbols such as BE/NOW must remain case-sensitive;
            # otherwise ordinary English words become false company evidence.
            flags = 0 if value.isupper() and len(value) <= 5 else re.I
            positions.extend(
                match.start()
                for match in re.finditer(
                    rf"(?<![0-9A-Za-z]){re.escape(value)}(?![0-9A-Za-z])",
                    text,
                    flags,
                )
            )
        return positions

    @staticmethod
    def _sentences(text: str) -> list[str]:
        return [part.strip() for part in re.split(r"(?<=[.!?;])\s+", text) if part.strip()]

    @staticmethod
    def _text(item: NewsItem) -> str:
        return f"{item.title}\n{item.raw_text or ''}"

    @staticmethod
    def _source_status(item: NewsItem) -> str:
        if item.official_source is True:
            return "已确认"
        source = (item.source or "").lower()
        if any(marker in source for marker in ("sec", "investor relations", "company website", "official")):
            return "已确认"
        if any(marker in source for marker in ("reuters", "bloomberg", "yahoo", "benzinga", "cnbc", "marketwatch")):
            return "媒体报道"
        return "待公司确认"
