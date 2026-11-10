"""Candidate presentation only. Delivery stays with the existing outbox/sender."""
from __future__ import annotations


def observation_has_increment(current: dict | None, previous: dict | None) -> bool:
    if not current:
        return False
    if not previous:
        return True
    def fact_signatures(value):
        rows = [*value.get('facts', []), *value.get('research_only_facts', [])]
        return {(f['story_id'], f['canonical_fact'], f['family'], f['direction'],
                 f.get('product_scope'), f.get('fact_type'), f.get('claim_status'),
                 f.get('counter_outcome'), f.get('chronology_eligible', True)) for f in rows}
    # Expiration, reprints, transport count and wall-clock changes are not new facts.
    return bool(fact_signatures(current) - fact_signatures(previous))


def format_observation(value: dict) -> str:
    status = value.get("candidate_status", "worth_review")
    state = value.get("formal_thesis_state") or "未知（调用方未提供）"
    research = value.get("research_only_facts", [])
    unknown_time = any(not f.get("known_at") or f.get("known_at_quality") == "unknown" for f in research)
    label = ("研究线索（时点未知，不进入历史排序）" if unknown_time
             else "中性行业研究（非跨源确认，不进入正式历史）") if status == "research_only" else "候选观察（待核实）"
    if research and all(f.get("research_only") for f in research) and not value.get("facts"):
        lines = ["🟠 MEMORY_STORAGE｜中性行业研究卡（不是综合催化）"]
        for fact in research[:2]:
            lines.append(f"- {fact.get('research_summary_zh') or '原文中的中性行业观察；具体公司影响未知。'}")
        sources = {(f.get("source_name") or "未知", f.get("source_url") or "来源链接缺失") for f in research}
        lines.append("来源：" + "；".join(f"{name} {url}" for name, url in sorted(sources)))
        for fact in research[:2]:
            lines.append(f"原句：{fact['quote'][:140]}\n原发布时间：{fact.get('published_at') or '未知'}；known_at：{fact.get('known_at') or '未知'}（{ '未知' if not fact.get('known_at') or fact.get('known_at_quality')=='unknown' else '保守上界，非最早到达证明' }）")
        lines.extend(["研究缺口：独立来源、具体产品口径、合同价、库存与真实提货；不能据成本推出短缺或个股方向。",
                      f"正式Thesis：{state}（不改变）；独立来源：未知；正式票数：0。",
                      "仅作研究，时点未知不进历史排序。" if unknown_time else "保留原known_at质量；有时点仍不代表来源独立或可投正式票。",
                      f"观察as_of：{value['as_of']}"])
        return "\n\n".join(lines)
    lines = ["🟠 MEMORY_STORAGE｜主题候选观察", f"{label}；正式 Thesis：{state}（本候选不改变正式状态）。"]

    def append_group(title: str, facts: list[dict], empty: str, limit: int = 2) -> None:
        lines.append(title)
        if not facts:
            lines.append(empty)
            return
        unique={}
        for fact in sorted(facts,key=lambda f:(f.get('claim_status')!='company_forecast',f.get('claim_status')!='reported_financial_result',f.get('claim_status')!='conditional_risk',f.get('family')!='INVENTORY')):
            unique.setdefault((fact.get('article_id'),fact['quote']),fact)
        displayed=list(unique.values())[:limit]
        for fact in displayed:
            claim_status = fact.get("claim_status")
            if fact.get("research_only"):
                kind = "原文报告的行业观察（方向及个股影响未知）"
            elif claim_status == "company_forecast":
                kind = "公司预测（预测内容属事实；能否兑现未知）"
            elif claim_status == "conditional_risk":
                kind = "条件性风险假设（非已发生反证）"
            elif fact.get("fact_type") == "hypothesis" or claim_status == "assumption":
                kind = "尚待验证的假设"
            else:
                kind = "原文事实"
            at = fact.get("known_at") or "未知"
            independence = fact.get("source_independence", "unknown")
            time_quality={'verified':'已核时点','upper_bound':'保守上界，非最早到达证明','unknown':'未知'}.get(fact.get('known_at_quality'),'未知' if not fact.get('known_at') else '保守上界，非最早到达证明')
            lines.append(
                f"- {kind}｜{ {'SUPPLY':'供给','DEMAND':'需求/经营指标','PRICING':'产品价格','INVENTORY':'库存','INDUSTRY':'产业背景'}.get(fact['family'],fact['family'])} [{fact.get('product_scope', '未限定')}]："
                f"{fact['quote'][:160]}{'…' if len(fact['quote'])>160 else ''}\n  来源：{fact.get('source_name') or '未知'}；原始发布时间：{fact.get('published_at') or '未知'}；"
                f"known_at：{at}（{time_quality}）；"
                f"来源独立性：{'未知' if independence=='unknown' else independence}\n  {fact.get('source_url') or '来源链接缺失'}"
            )
        if len(unique)>limit:
            lines.append(f"其余 {len(unique)-limit} 组原句见完整候选记录。")

    append_group("已知事实：", value.get("supporting_facts", []), "当前候选无可列示的已知事实。",3)
    append_group("假设与条件风险：", value.get("assumptions", []), "当前输入未发现需列示的假设。",1)
    append_group("已证反证：", value.get("verified_counter_evidence", []), "当前输入未发现可确认的已证反证。")
    append_group("研究材料（与正式投票分离）：", research, "无。",2)

    lines.append("经营机制推断（推断，非事实）：")
    mechanisms = value.get("mechanism_inferences", [])
    if mechanisms:
        for inference in sorted(mechanisms,key=lambda m:m.get('relationship_status')!='unverified_theme_lead')[:2]:
            lines.append(f"- {inference['text']}")
    else:
        lines.append("- 当前事实不足以支持具体经营机制推断。")
    lines.append("缺口：")
    gap_labels = {
        "source independence is unknown": "来源独立性未知；转载/同源内容不计独立票数",
        "causal linkage is unestablished": "因果联系尚未证实",
    }
    for gap in value.get("unknowns", []):
        lines.append(f"- {gap_labels.get(gap, gap)}")
    lines.append("- 候选观察不写入历史 Thesis 排序，不改变正式状态。")
    if unknown_time:
        lines.append('- 时点未知材料是本轮研究整理，不能断言它在所示 as_of 时已可见。')
    elif research:
        lines.append('- 所示 known_at 保留原质量；有时点不等于独立来源确认，研究材料不投正式票。')
    lines.extend([
        f"证据族覆盖（仅描述，不代表独立票数）：{', '.join(value.get('family_coverage', [])) or '无'}",
        "来源独立性未知不加票；正式票数：0。",
        f"观察 as_of：{value['as_of']}",
    ])
    return "\n\n".join(lines)
