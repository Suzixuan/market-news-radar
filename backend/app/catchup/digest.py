"""Pure offline catch-up projection; never calls AI, Providers, stores or senders.

``known_at`` must bind each supplied frozen NewsItem *version*, not merely its ID.
``cached_ai`` is keyed by article ID; each entry contains ``content_version`` and
``decision`` (an existing AlertDecision JSON object), and the original response's
``observed_at`` or ``finished_at``. Results remain old cached
research, never evidence of a new model call or human-verified accuracy.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import ValidationError

from app.alerts.decision import AlertDecision, build_decision_payload, validate_decision_for_article
from app.alerts.discovery import assess_discovery
from app.alerts.quality_shadow import MODEL_VERSION, PROMPT_VERSION
from app.alerts.rules import UrgentRuleEngine
from app.alerts.shadow_cache import cache_key, decision_scope, factual_version
from app.alerts.shadow_selection import select_candidates
from app.core.config import load_relations, load_watchlist
from app.models.news import NewsItem
from app.themes.config import load_theme_definition
from app.themes.discovery import observe_theme, retain_facts
from app.themes.extractor import extract_claims_for_article, match_theme, resolve_root_source
from app.themes.input_bridge import _build_stories
from app.themes.models import json_dumps, sha256_hex


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timezone-aware datetime required")
    return value.astimezone(timezone.utc)


def _stamp(value: datetime | None) -> str | None:
    return _utc(value).isoformat() if value is not None else None


def _json(value):
    if isinstance(value, datetime):
        return _stamp(value)
    if isinstance(value, dict):
        return {k: _json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json(v) for v in value]
    return value


def _link(url: str | None) -> dict:
    try:
        parsed = urlsplit(url or "")
    except ValueError:
        return {"url": url, "kind": "missing_or_invalid", "label": "链接缺失或不可阅读"}
    readable = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    wrapper = (parsed.hostname or "").lower() in {"finnhub.io", "www.finnhub.io"} and parsed.path.startswith("/api/news")
    return {"url": url, "kind": "provider_wrapper" if wrapper else "article" if readable else "missing_or_invalid",
            "label": "Provider 包装链接，阅读未核实" if wrapper else "原文链接（未联网核验）" if readable else "链接缺失或不可阅读"}


def _formal(snapshot: dict | None, as_of: datetime) -> dict:
    if snapshot is None:
        return {"status": "NOT_QUERIED", "state": None, "as_of": None, "replay_epoch": None,
                "label": "未查询（调用方未提供正式快照）"}
    row = deepcopy(snapshot)
    at = row.get("as_of") or row.get("as_of_utc") or row.get("updated_at_utc")
    if at is None:
        return {"status": "UNVERIFIED_SNAPSHOT", "state": None, "as_of": None,
                "replay_epoch": row.get("replay_epoch"), "label": "快照时间未核，状态未采用"}
    try:
        parsed = _utc(at if isinstance(at, datetime) else datetime.fromisoformat(at.replace("Z", "+00:00")))
        future = parsed > as_of
    except (ValueError, TypeError, AttributeError):
        return {"status": "INVALID_SNAPSHOT", "state": None, "as_of": str(at),
                "replay_epoch": row.get("replay_epoch"), "label": "快照时点无效，状态未采用"}
    at = _stamp(parsed)
    if future:
        return {"status": "FUTURE_SNAPSHOT", "state": None, "as_of": at,
                "replay_epoch": row.get("replay_epoch"), "label": "快照晚于简报时点，状态未采用"}
    if row.get("theme_id", "MEMORY_STORAGE") != "MEMORY_STORAGE":
        return {"status": "WRONG_THEME", "state": None, "as_of": at,
                "replay_epoch": row.get("replay_epoch"), "label": "非当前主题快照，状态未采用"}
    return {**_json(row), "status": "PROVIDED", "as_of": at, "state": row.get("state"),
            "label": str(row.get("state") or "已查询，状态未知")}


def _cached_scope(entry: dict, item: NewsItem, as_of: datetime) -> None:
    if not isinstance(entry, dict) or entry.get("content_version") != item.content_version():
        raise ValueError("content_version_mismatch_or_missing")
    response_times = [entry[k] for k in ("observed_at", "finished_at") if entry.get(k) is not None]
    if not response_times:
        raise ValueError("cached_response_time_missing")
    for value in response_times:
        try:
            at = _utc(value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00")))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("cached_response_time_invalid") from None
        if at > as_of:
            raise ValueError("cached_response_after_as_of")


def _cached(entry: dict, item: NewsItem, context: dict, as_of: datetime) -> AlertDecision:
    _cached_scope(entry,item,as_of)
    decision = AlertDecision.model_validate(entry.get("decision"))
    # No evidence-ID rebinding of old inferences to another article or revision.
    if decision.evidence_ids != [item.id]:
        raise ValueError("decision_evidence_not_bound_to_article")
    checked = validate_decision_for_article(decision, item, symbol_context=context)
    if checked != decision:
        raise ValueError("decision_failed_existing_validation")
    return checked


def build_digest(items: list[NewsItem], *, coverage: dict, as_of: datetime,
                 config_dir: Path, known_at: dict[str, datetime],
                 cached_ai: dict[str, dict] | None = None,
                 formal_snapshot: dict | None = None,
                 semantic_guard_enabled: bool = False,
                 research_enabled: bool = False) -> dict:
    """Build JSON-serializable local research, preserving the original item order.

    Publication time, fetch time and first ingestion never substitute known_at.
    Only the supplied frozen versions known by as_of enter Story/rules/TTE/AI
    selection. Coverage is a caller-provided receipt, not an accuracy estimate.
    The returned ai_manifest is inert and requires separate execution approval.
    """
    cutoff = _utc(as_of)
    config_dir = Path(config_dir)
    watchlist = load_watchlist(config_dir)
    engine = UrgentRuleEngine(watchlist, load_relations(config_dir))
    theme = load_theme_definition(config_dir / "themes" / "memory_storage.yaml")
    context = watchlist.symbol_details
    formal = _formal(formal_snapshot, cutoff)
    eligible, excluded, stamps = [], [], {}
    seen = set()
    for item in items:
        if item.id in seen:
            raise ValueError("duplicate_article_ids: supply one frozen version per article")
        seen.add(item.id)
        at = known_at.get(item.id)
        try:
            at = _utc(at)
        except ValueError:
            excluded.append({"article_id": item.id, "reason": "known_at_unknown"})
            continue
        if at > cutoff:
            excluded.append({"article_id": item.id, "reason": "known_at_after_as_of"})
            continue
        if item.published_at_utc > cutoff or (item.source_updated_at_utc and item.source_updated_at_utc > cutoff):
            excluded.append({"article_id": item.id, "reason": "source_time_after_as_of"})
            continue
        eligible.append(item)
        stamps[item.id] = at

    stories, mapping = _build_stories(eligible, {})
    by_id = {item.id: item for item in eligible}
    actions, reviews, sources, decisions = {}, {}, {}, {}
    baseline_facts = []
    assisted_facts, research, semantics, display_notes = [], [], [], {}
    cache_hits, cache_rejections, theme_cache_hits, theme_cache_rejections = [], [], [], []
    for item in eligible:
        assessment = engine.assess(item)
        legacy = (engine.fallback_decision(item, assessment, ai_reason="离线简报未运行 AI")
                  if assessment.is_critical else AlertDecision(
                      action="REVIEW_PENDING", primary_symbols=list(assessment.candidate_symbols),
                      evidence_ids=[item.id], reason_if_not_pushed="offline_rules_only"))
        if semantic_guard_enabled:
            from app.alerts.semantic_guard import guard_acquisition, configured_subject_names
            checked = guard_acquisition(item, legacy, enabled=True,
                subject_names=configured_subject_names(legacy,context))
            if checked.changed:
                semantics.append({'article_id':item.id,'before':legacy.action,'after':checked.decision.action,
                                  'stage':checked.stage,'quote':checked.quote,'reason':checked.reason})
            legacy = checked.decision
        actions[item.id] = legacy.action
        decisions[item.id] = legacy.model_dump(mode="json")
        args = dict(story_id=mapping[item.id], known_at=stamps[item.id],
                    symbol_context=context, enabled=True)
        baseline = assess_discovery(item, legacy, **args)
        review, origin = baseline, "local_rules"
        if cached_ai is not None and item.id in cached_ai:
            try:
                ai = _cached(cached_ai[item.id], item, context, cutoff)
                review = assess_discovery(item, legacy, raw_ai=ai, **args)
                origin = "old_cached_ai"
                cache_hits.append(item.id)
            except (ValueError, TypeError, ValidationError) as error:
                cache_rejections.append({"article_id": item.id, "reason": str(error).split("\n")[0]})
        reviews[item.id] = {**review.to_dict(), "origin": origin, "baseline_tier": baseline.tier,
                            "additional_candidate": baseline.tier == "NO_NOTIFY" and review.tier == "WORTH_VERIFY"}
        facts = retain_facts(theme, item, mapping[item.id], stamps[item.id], [], enabled=True)
        baseline_facts.extend(facts)
        # Theme quotes are bound to version/response time independently of a
        # SILENT alert's empty evidence_ids; native Theme validation still applies.
        raw_claims = []
        if cached_ai is not None and item.id in cached_ai:
            try:
                entry=cached_ai[item.id]
                _cached_scope(entry,item,cutoff)
                raw_claims=entry.get('theme_claims', [])
                if not isinstance(raw_claims,list):
                    raise ValueError('theme_claims_not_list')
                source=item.title+'\n'+(item.raw_text or '')
                if any(not isinstance(x,dict) or not x.get('fact_quote') or x['fact_quote'] not in source for x in raw_claims):
                    raise ValueError('theme_quote_not_in_frozen_version')
                theme_cache_hits.append(item.id)
            except (ValueError,TypeError):
                raw_claims=[]
                theme_cache_rejections.append({'article_id':item.id,'reason':'theme_version_time_or_quote_not_bound'})
        assisted_facts.extend(retain_facts(theme,item,mapping[item.id],stamps[item.id],raw_claims,enabled=True))
        if research_enabled:
            from app.catchup.research import research_leads, display_caveat
            research.extend(research_leads(item,story_id=mapping[item.id],known_at=stamps[item.id]))
            note=display_caveat(item)
            if note:
                display_notes[item.id]=note
        match = match_theme(theme, item)
        claims = extract_claims_for_article(theme, item, match) if match.matched else []
        # Root resolver ignores its Claim argument; no synthetic claim is created.
        root = resolve_root_source(theme, item, claims[0] if claims else None)
        sources[item.id] = {
            "article_id": item.id, "content_version": item.content_version(), "title": item.title,
            "quote": item.raw_text or item.title, "source": item.source, "provider": item.provider,
            "published_at": _stamp(item.published_at_utc), "known_at": _stamp(stamps[item.id]),
            "known_at_quality": "caller_version_bound_upper_bound",
            "first_ingested_at": _stamp(item.persisted_at_utc),
            "provider_received_at": _stamp(item.provider_received_at_utc),
            "source_updated_at": _stamp(item.source_updated_at_utc),
            "link": _link(item.url), "root_source": asdict(root), "independence_status": "UNKNOWN",
        }

    selections = select_candidates(eligible, story_mapping=mapping, rule_actions=actions,
                                   theme=theme, known_at={k: _stamp(v) for k, v in stamps.items()})
    manifest = {}
    version_members = {}
    for item in eligible:
        version_members.setdefault((mapping[item.id], factual_version(item)), []).append(item.id)
    theme_version = sha256_hex(json_dumps(theme.model_dump(mode="json")), 64)
    for selection in selections:
        if not selection.selected:
            continue
        item = by_id[selection.article_id]
        for task_type in selection.paths:
            # Deduplicate identical factual versions across reprint members of
            # the existing Story; source scope of the selected member is retained.
            group = (selection.story_id, factual_version(item), task_type)
            if group in manifest:
                continue
            scope = decision_scope(build_decision_payload(item, symbol_context=context))
            scope.update(official_source=item.official_source, source_identity=item.source,
                         replay_observed_at=_stamp(stamps[item.id]))
            key = cache_key(model_version=MODEL_VERSION, prompt_version=PROMPT_VERSION,
                            task_type=task_type, story_id=selection.story_id,
                            content_version=factual_version(item), input_scope=scope,
                            theme_config_version=theme_version)
            manifest[group] = {
                "task_key": key, "story_id": selection.story_id, "article_id": item.id,
                "content_version": item.content_version(), "factual_version": factual_version(item),
                "member_article_ids": version_members[group[:2]], "task_type": task_type,
                "model_version": MODEL_VERSION, "prompt_version": PROMPT_VERSION,
                "input_scope": scope, "theme_config_version": theme_version if task_type == "theme_evidence" else None,
                "audit_sample": selection.audit_sample, "selection_reason": selection.reason,
                "status": "AUTHORIZATION_REQUIRED", "executed": False,
                "cached_decision_available": item.id in cache_hits if task_type == "single_event" else False,
            }

    observation = observe_theme(theme, baseline_facts, cutoff, enabled=True, formal_state=formal.get("state"))
    assisted_observation = observe_theme(theme, assisted_facts, cutoff, enabled=True, formal_state=formal.get('state'))
    major, verify = [], []
    story_rows = []
    for story in stories:
        members = [by_id[k] for k in story.member_article_ids]
        members.sort(key=lambda item: (item.published_at_utc, item.id), reverse=True)
        major_members = [x for x in members if actions[x.id] in {"BREAKING", "MATERIAL_UPDATE"} and x.id not in display_notes]
        candidates = [x for x in members if reviews[x.id]["tier"] == "WORTH_VERIFY" and x.id not in display_notes]
        chosen = (major_members or candidates or members)[0]
        row = {
            "story_id": story.story_id, "representative_article_id": story.representative_article_id,
            "title": chosen.title, "latest_published_at": max(_stamp(x.published_at_utc) for x in members),
            "decision": decisions[chosen.id], "review": reviews[chosen.id],
            "sources": [sources[x.id] for x in members], "historical_catchup": True,
            "discovered_via": "BACKFILL", "realtime_notification": False,
        }
        story_rows.append(row)
        if major_members:
            major.append(row)
        elif candidates:
            verify.append(row)
    for rows in (major, verify, story_rows):
        rows.sort(key=lambda row: (row["latest_published_at"], row["story_id"]), reverse=True)
    receipt = _json(deepcopy(coverage))
    receipt["ai_executed"] = False
    windows = receipt.get("windows", [])
    gaps = [row for row in windows if row.get("status") != "COMPLETE" or row.get("suspected_gap") or row.get("pending")
            or row.get('source_coverage_status') == 'PARTIAL']
    return {
        "schema_version": "OPT14-A-digest-v1", "as_of": _stamp(cutoff), "coverage": receipt,
        "ai_executed": False,
        "ai": {"status": "CACHE_ONLY" if cache_hits or theme_cache_hits else "NOT_RUN", "new_calls": 0,
               "cache_hits": cache_hits, "cache_rejections": cache_rejections,
               "theme_cache_hits":theme_cache_hits,"theme_cache_rejections":theme_cache_rejections,
               "label": "旧缓存结果复用，非本轮付费、非新模型响应" if cache_hits or theme_cache_hits else "AI 未执行",
               "human_label_status": "UNKNOWN", "accuracy": None},
        "formal_snapshot": formal, "major_changes": major, "worth_verifying": verify,
        "theme_observations": [observation] if observation else [],
        "tte": {"ai_executed": False, "additional_proof": False, "new_formal_votes": 0,
                "label": "本地 TTE 规则观察；AI 未执行、TTE 无额外证明"},
        "stories": story_rows, "ai_manifest": list(manifest.values()), "selection": [asdict(x) for x in selections],
        "gaps": gaps, "excluded": excluded,
        "research_enabled":research_enabled,"research_leads":research,"semantic_disagreements":semantics,
        "display_caveats":display_notes,
        "tte_comparison":{"without_ai_facts":len(baseline_facts),"cached_ai_facts":len(assisted_facts),
                          "new_fact_signatures":sorted(set(f.canonical_fact for f in assisted_facts)-set(f.canonical_fact for f in baseline_facts)),
                          "cached_ai_observation":assisted_observation,"formal_history_writes":0},
        "counts": {"input": len(items), "eligible": len(eligible), "excluded": len(excluded),
                   "stories": len(stories), "ai_tasks": len(manifest)},
    }


def _render_source(source: dict) -> list[str]:
    link = source["link"]
    lines = [f"  原句：{source['quote']}",
             f"  来源：{source['source']}（传输：{source['provider']}）；原源独立性：UNKNOWN（未证）",
             f"  发稿：{source['published_at']}；首次入库：{source['first_ingested_at'] or '未知'}；"
             f"版本可知上界：{source['known_at']}（不证明最早获知）",
             f"  {link['label']}：{link['url'] or '无'}"]
    root = source["root_source"]
    if root.get("declared_source"):
        lines.append(f"  原源归因：{root['declared_source']}；报告身份：{root.get('identity') or '未知'}；同源不能重复算独立验证")
    return lines


def render_digest(result: dict) -> str:
    """Render one local Chinese briefing; rendering has no persistence side effects."""
    coverage = result["coverage"]
    labels = {"COMPLETE": "查询完成（非来源穷尽）", "PARTIAL": "部分", "UNSUPPORTED": "不支持",
              "RETRYABLE_ERROR": "可重试错误", "PENDING": "待处理", "RUNNING": "处理中"}
    lines = ["📰 电脑离线期间美股新闻回顾（自动补采）",
             f"区间：{coverage.get('start', '未知')} → {coverage.get('end', '未知')}；最新分析时点：{result['as_of']}",
             f"覆盖：{labels.get(coverage.get('status'), coverage.get('status') or '未知')}；作业：{coverage.get('job_id') or coverage.get('id') or '未知'}",
             f"分析：{result['ai']['label']}；新 AI 调用：0；未有人标，准确率未知。"]
    windows=coverage.get('windows',[])
    display_windows=windows if len(windows)<=12 else []
    if windows and not display_windows:
        for provider in sorted({w['provider'] for w in windows}):
            group=[w for w in windows if w['provider']==provider]
            done=sum(w.get('query_complete', w.get('status')=='COMPLETE') for w in group)
            lines.append(f'- {provider}：{done}/{len(group)}窗口查询结束；来源覆盖PARTIAL，未证明穷尽。逐窗证据见catchup_state.json。')
    for window in display_windows:
        lines.append(f"- {window.get('provider', '未知')} / {window.get('scope', '未知')}："
                     f"{labels.get(window.get('status'), window.get('status') or '未知')}；"
                     f"{window.get('start', '未知')} → {window.get('end', '未知')}；"
                     f"返回/新增或修订/重复：{window.get('raw', '未知')}/{window.get('accepted', '未知')}/{window.get('deduped', '未知')}")
    roles = {"actor": "动作主体", "mentioned": "仅提及", "co_party": "共同当事方",
             "counterparty": "交易对方", "unknown": "角色待核", "beneficiary": "受益方", "indirect": "间接关联"}
    for heading, key in (("重大变化（历史补采，非实时突发）", "major_changes"),
                         ("待核（本地规则与旧缓存候选）", "worth_verifying")):
        lines.extend(["", heading])
        if not result[key]:
            lines.append("- 本次无符合条件的事件。")
        for row in result[key]:
            review = row["review"]
            lines.extend([f"- {row['title']}", f"  原文线索：{review.get('fact_summary') or review['fact_quote']}",
                          f"  为什么关注（推断）：{review['impact'] or row['decision'].get('why_it_matters_zh') or '经营影响仍待核'}",
                          f"  主要未知：{review['unknown']}"])
            if review["origin"] == "old_cached_ai":
                lines.append("  旧缓存结果，非本轮付费；新增待核候选：" + ("是（未经人标）" if review["additional_candidate"] else "未证明"))
            for name, role in review.get("company_roles", {}).items():
                evidence = role.get("quote") or role.get("evidence") or row["title"]
                lines.append(f"  {role.get('name', name)}：{roles.get(role.get('role'), '待核')}；主体证据：{evidence}")
                if role.get("role") in {"mentioned", "unknown"}:
                    lines.append("  标题/原句提供主体线索；动作归属仍待核，不能视作公司已确认公告。")
            for source in row["sources"]:
                lines.extend(_render_source(source))
    lines.extend(["", "主题观察（TTE，MEMORY_STORAGE）", result["tte"]["label"]])
    formal = result["formal_snapshot"]
    lines.append(f"正式 Thesis：{formal['label']}；快照时点：{formal.get('as_of') or '未知'}；epoch：{formal.get('replay_epoch') or '未知'}")
    if formal.get("snapshot_kind") == "committed_shadow_thesis":
        lines.append(f"实读已提交的影子快照 generation={formal.get('generation')}；仅代表上述快照时点，不冒充当前生产状态。")
    lines.append("本次正式票数：0；原源独立性未知不能投票；仍缺独立原源、跨维度事实及原正式状态机的形成条件。")
    if not result["theme_observations"]:
        lines.append("- 当前材料未形成额外主题观察。")
    for observation in result["theme_observations"]:
        lines.append(f"- {observation['why_interesting']}")
        facts = observation["facts"] + observation["research_only_facts"]
        facts.sort(key=lambda row: (row.get("published_at") or "", row["story_id"]), reverse=True)
        source_map = {s["article_id"]: s for story in result["stories"] for s in story["sources"]}
        for fact in facts:
            kind = "条件假设" if fact["fact_type"] == "hypothesis" else "原文报道事实（独立未核）"
            lines.append(f"  {kind}/{fact['family']}：{fact['quote']}")
            lines.extend(_render_source({**source_map[fact["article_id"]], "quote": fact["quote"]}))
        for mechanism in observation["mechanism_inferences"]:
            lines.append("  可能机制（推断）：" + mechanism["text"])
        conditional = observation["assumptions"] or any(
            f["fact_type"] == "hypothesis" or f.get("claim_status") in {"assumption", "conditional_risk"}
            for f in facts)
        lines.append("  相反作用与风险：" + ("有条件假设/风险原句，兑现尚待核；不是已证反证。" if conditional else "未取得已核实反证；不能据此认为风险不存在。"))
        lines.append("  下一步核实：需求能否兑现为出货与收入、产品/价格口径、库存、原始报告及同源关系。")
    lines.extend(["", "缺口（遗漏/覆盖缺口）"])
    if not coverage.get("windows"):
        lines.append("- 未提供逐窗口回执，覆盖未证。")
    if not result["gaps"] and coverage.get("windows"):
        lines.append("- 当前回执未报告窗口缺口；仅限已授权且可回溯的 API 范围，不保证全网补齐。")
    for gap in result["gaps"]:
        if len(result['gaps'])>12:
            lines.append(f"- {len(result['gaps'])} 个窗口存在覆盖缺口或无法穷尽；逐窗范围和原因见 catchup_state.json，不等于漏采条数。")
            break
        lines.append(f"- {gap.get('provider', '未知')} / {gap.get('scope', '未知')}："
                     f"{gap.get('start', '未知')} → {gap.get('end', '未知')}；"
                     f"{labels.get(gap.get('status'), gap.get('status') or '未知')}；"
                     f"{gap.get('reason') or '原因未提供'}；覆盖风险标记：{gap.get('suspected_gap', '未知')}（实际漏采条数未知）")
    if result["excluded"]:
        lines.append(f"- 隔离 {len(result['excluded'])} 条未知/未来时点版本，不进入历史事实、主题或 AI 任务。")
    if result.get('research_enabled'):
        lines.extend(['','待核产业研究（不计正式TTE票）'])
        seen=set()
        for lead in result['research_leads']:
            key=(lead['story_id'],lead['quote'])
            if key in seen:
                continue
            seen.add(key)
            lines.extend([f"- {lead['kind']} / {lead['product_scope']}：{lead['quote']}",
                          f"  原来源：{lead['source']}；{lead['url'] or '链接缺失'}；独立性UNKNOWN；正式票0",
                          f"  发稿：{lead['published_at']}；版本已知上界：{lead['known_at']}",
                          '  可能机制（推断）：'+lead['supporting_mechanism'],
                          '  相反作用/缺证：'+lead['opposing_mechanism']])
        if not seen:
            lines.append('- 无带原句的新增产业研究线索；不制造发现成果。')
        compare=result['tte_comparison']
        lines.append(f"  正式候选材料对照：无AI {compare['without_ai_facts']} / 缓存AI {compare['cached_ai_facts']}；新增签名 {len(compare['new_fact_signatures'])}；新调用0。")
        lines.extend(['  综合催化尚未确认；以上为研究整理增量，不是AI独有新发现。',
                      '  最关键研究问题：具体产品的供给承诺能否兑现为出货/收入，消费端成本和需求是否抵消？仍缺一致产品口径、客户提货、ASP、库存和独立原源。'])
        for change in result.get('semantic_disagreements',[]):
            lines.append(f"  规则/原句分歧：{change['article_id']} {change['before']}→{change['after']}（{change['stage']}）；{change['quote']}")
        if result.get('display_caveats'):
            lines.append(f"  {len(result['display_caveats'])}条奖项/估值/评级评论未当作已确认经营事件，原始Story保留。")
    lines.append(f"待另行授权研究任务：{len(result['ai_manifest'])}；清单未执行。")
    lines.append("注：这是开机后补采简报，不是关机期间实时推送记录；本模块不发送、不建 outbox。")
    return "\n".join(lines)
