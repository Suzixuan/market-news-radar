"""Plain-language lead prose and noise triage for rule-level preliminary leads.

Rule-level leads carry no canonical fact, so the wording has to come from the
matched event type. Each entry is (plain, impact, outlook) in the same shape as
the evidence-based notice: what happened, what it may change, what would settle
it. Text never predicts a price direction.
"""

from __future__ import annotations

import re

LeadProse = tuple[str, str, str]

PROSE: dict[str, LeadProse] = {
    "guidance_change": (
        "公司对未来的业绩预期发生了变化，这是“预期”而不是已经实现的利润。",
        "上调通常抬高市场对近期盈利的预期，下调则相反；幅度要拿新旧指引对照，单季实绩不能代替公司指引。",
        "若公司正式确认调整方向与幅度，影响才算坐实；若只是媒体转述或分析师推测，不能据此判断业绩方向。",
    ),
    "executive_departure": (
        "出现公司核心高管（CEO/CFO）离任、被免职或被要求离职的消息。",
        "关键人物变动可能改变战略执行与资本市场沟通；实际影响要看继任安排和董事会表态。",
        "若公司正式公告并给出继任计划，影响才明确；若仍是“考虑中”或传闻，不能当成已经罢免。",
    ),
    "financing": (
        "公司通过发债、增发或其他方式在市场融资。",
        "债务融资增加杠杆和利息负担，股权融资可能带来稀释；若用于置换旧债，净负债变化还要看偿还金额。",
        "若定价、规模和用途明确，影响可测算；仅处于启动或路演阶段，不能当成资金已经到账。",
    ),
    "merger_acquisition": (
        "公司出现并购、收购或资产交易的进展。",
        "交易会改变业务边界与控制权，但谈判、签约、交割是不同阶段，对价与估值要看具体条款。",
        "若正式签约或完成交割，影响确定；若仍在谈判或只是传闻，不能当成交易已经完成。",
    ),
    "major_contract": (
        "公司出现重要合同的签订、获得或终止。",
        "影响收入可见性与客户关系，但合同总额不等于当期收入，也不会一次性计入利润。",
        "若合同生效并开始交付，影响逐步体现；若只是框架协议或意向，不能当成已确认订单。",
    ),
    "material_buyback": (
        "公司批准或扩大了股份回购安排。",
        "回购会减少流通股本，可能支撑每股指标；实际效果取决于执行节奏和资金来源。",
        "若按计划实际买回，影响逐步体现；仅有授权不等于已经回购。",
    ),
    "stock_split": (
        "公司安排了拆股或合股。",
        "股数和每股价格会按比例调整，持仓总值不变；可能降低单股门槛、影响流动性。",
        "若到生效日执行，价格按比例调整；拆股本身不改变公司基本面。",
    ),
    "product_halt": (
        "公司停止或终止了某条产品线或型号的生产。",
        "会影响相关收入、订单和产能安排，需要看是否有替代产品或产线调整。",
        "若确认停产时间表与替代方案，影响可评估；若只是管理层表态，不能当成已经执行。",
    ),
    "quarterly_results": (
        "公司公布季度业绩，且与市场预期存在明显差异。",
        "超预期或不及预期会改变市场对近期盈利的判断，但单季数据常受一次性因素影响。",
        "若随后指引同步调整，影响会延续；若只是单季波动，不能外推到全年。",
    ),
    "index_inclusion": (
        "公司将被纳入或调出主要指数。",
        "被动资金可能带来买盘或卖压，实际规模取决于权重和生效日。",
        "若生效日确认，影响集中在调仓窗口；不能据此推断长期估值。",
    ),
    "regulatory_investigation": (
        "公司涉及监管或执法机构调查的消息。",
        "调查本身不等于违法认定，但可能带来合规成本、业务限制与时间不确定性。",
        "若出现正式指控或和解，影响才具体；仅“调查中”不能推断处罚金额。",
    ),
    "material_lawsuit": (
        "公司涉及金额或影响较大的诉讼。",
        "诉讼可能带来赔偿、禁令或业务限制，但判决前不宜当成已发生的损失。",
        "若出现判决、和解或禁令，影响可测算；仅立案或起诉不能推断结果。",
    ),
    "export_sanction": (
        "公司产品可能受到出口管制或制裁措施影响。",
        "直接影响是对特定客户或地区的销售受限，间接影响取决于替代市场与供应链调整。",
        "若细则明确覆盖范围，影响可评估；仅政策表态不能推断实际营收损失。",
    ),
    "product_ban_recall": (
        "公司产品面临禁售、召回或销售暂停。",
        "会影响销量、成本与合规责任，规模取决于涉及型号和销售区域。",
        "若确认召回数量与处置方案，影响可测算；仅监管动作不能推断品牌损失。",
    ),
    "outage_cyber": (
        "公司出现服务中断、网络攻击或数据泄露事件。",
        "影响运营连续性与客户信任，并可能带来处置成本与责任；实际范围要看受影响系统。",
        "若披露受影响数据或系统范围，影响才具体；仅“遭攻击”不能推断业务停摆。",
    ),
    "fda_regulatory_decision": (
        "公司产品出现监管审批或否决的决定。",
        "审批结果直接决定商业化路径与时间表，但商业化规模还取决于定价与准入。",
        "若正式获批或拒绝并给出理由，影响明确；仅进入审评不能推断结果。",
    ),
    "dividend_suspension": (
        "公司暂停、削减或取消股息。",
        "通常反映资本分配或现金流安排变化，对收益型投资者的吸引力会下降。",
        "若公司说明资金用途或恢复时间，影响才具体；仅暂停动作不能推断财务困境。",
    ),
    "force_majeure": (
        "出现不可抗力或重大履约风险的声明。",
        "可能改变项目履约、付款节奏与成本，具体影响取决于涉及范围与期限。",
        "若公司确认受影响项目与恢复时间，影响可评估；仅通知不能推断合同终止。",
    ),
    "data_center_delay_cancel": (
        "数据中心项目出现延期、取消或许可受阻。",
        "会影响建设节奏、相关合同履约与资本开支预期。",
        "若确认新的时间表或替代方案，影响才具体；仅“可能延期”不能当成已取消。",
    ),
    "bankruptcy_restructuring": (
        "公司出现破产申请或重大债务重组。",
        "会改变持续经营能力、债权与股权结构，影响通常具有实质性。",
        "若进入正式程序并披露方案，影响可评估；仅传闻或聘请顾问不能推断破产。",
    ),
    "customer_loss": (
        "公司出现重要客户终止或流失的消息。",
        "影响收入集中度与近期订单，规模取决于该客户占比。",
        "若公司确认客户与金额，影响可测算；仅“失去客户”不能推断全年收入缺口。",
    ),
    "default": (
        "报道出现与公司相关的重大事件信号。",
        "具体影响需要核对原文的规模、对手方与所处阶段，现有标题不足以量化。",
        "后续以公司公告或权威来源为准；在细节确认前不宜推断结果。",
    ),
}

NOISE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("analyst_rating", r"\b(?:maintains?|maintained|upgrades?|upgraded|downgrades?|downgraded|"
                       r"initiates?|initiated|price target|target price|rating|analyst|"
                       r"bullish stance|bearish stance)\b"),
    ("options_activity", r"\b(?:options? spot-on|unusual options|contracts were traded|"
                         r"open interest|put contract|call contract|v/oi ratio|options activity)\b"),
    ("insider_filing", r"\b(?:form 4|form 144|rule 144|insider|beneficial ownership|proposes? to sell|"
                       r"statement of changes in beneficial ownership)\b"),
    ("price_move", r"\b(?:shares? (?:fall|fell|rise|rose|jump|jumped|drop|dropped|slide|slid|slip|slipped|"
                   r"climb|climbed|surge|surged|plunge|plunged|gain|gained)|"
                   r"stock (?:falls|fell|rises|rose|jumps|jumped|drops|dropped|slides|slid|"
                   r"surging|plunging|soaring|tumbling)|盘前|跌幅|涨幅|涨超|跌超)\b"),
    ("listing_notice", r"\b(?:form of proxy|circular to shareholders|notice of (?:extraordinary|annual) general meeting)\b"),
)


def lead_prose(rule_id: str | None) -> LeadProse:
    return PROSE.get(str(rule_id or ""), PROSE["default"])


def noise_kind(title: str) -> str | None:
    """Return the noise family if a headline is market chatter rather than a company event."""
    text = title or ""
    for kind, pattern in NOISE_PATTERNS:
        if re.search(pattern, text, re.I):
            return kind
    return None
