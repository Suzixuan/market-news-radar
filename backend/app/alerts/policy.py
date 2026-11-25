"""Notification policy combining deterministic urgency with optional AI."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
import logging

from app.alerts.decision import AlertDecision, DecisionService
from app.alerts.novelty import NoveltyAssessment
from app.alerts.rules import RuleAssessment, UrgentRuleEngine
from app.models.news import NewsItem


@dataclass(frozen=True)
class PolicyOutcome:
    decision: AlertDecision
    rule: RuleAssessment
    ai_evaluated: bool
    novelty: NoveltyAssessment | None = None
    evaluation_started_at: datetime | None = None
    evaluation_finished_at: datetime | None = None


class NotificationPolicy:
    def __init__(
        self,
        *,
        rules: UrgentRuleEngine,
        ai: DecisionService,
        semantic_guard_enabled: bool = False,
        editorial_enabled: bool = False,
    ) -> None:
        self.rules = rules
        self.ai = ai
        self.semantic_guard_enabled = semantic_guard_enabled
        self.editorial_enabled = editorial_enabled

    async def evaluate(
        self, item: NewsItem, *, previous_facts=None, assessment=None, novelty=None,
    ) -> PolicyOutcome:
        outcome = await self._evaluate(item, previous_facts=previous_facts,
                                       assessment=assessment, novelty=novelty)
        if self.semantic_guard_enabled:
            try:
                from app.alerts.semantic_guard import guard_acquisition, configured_subject_names
                checked = guard_acquisition(item, outcome.decision, enabled=True,
                    subject_names=configured_subject_names(outcome.decision,self.rules.watchlist.symbol_details))
                if checked.changed:
                    logging.getLogger(__name__).info('semantic_guard stage=%s', checked.stage)
                    outcome = replace(outcome, decision=checked.decision)
            except Exception:
                logging.getLogger(__name__).warning('semantic_guard_unavailable_original_preserved')
        from app.alerts.breaking_evidence import extract_event, review_breaking
        checked, _ = review_breaking(item, outcome.decision,
                                    symbol_context=self.rules.watchlist.symbol_details)
        from app.alerts.lead_prose import noise_kind
        noise = noise_kind(item.title)
        fact = extract_event(item)
        if noise and checked.action in {'BREAKING', 'MATERIAL_UPDATE'} and not (fact and fact.eligible):
            # Insider filings, analyst notes, option activity and price recaps are
            # declarations or commentary, not company events. A filing that merely
            # announces an intention must not ship as breaking news.
            checked = checked.model_copy(update={'action': 'SILENT', 'reason_if_not_pushed': 'noise:' + noise})
        elif checked.action == 'REVIEW_PENDING' and not outcome.ai_evaluated:
            if noise and not (fact and fact.eligible):
                # Analyst notes, option activity, insider filings and price recaps
                # are not company events; keep them out of the review backlog.
                checked = checked.model_copy(update={'action': 'SILENT', 'reason_if_not_pushed': 'noise:' + noise})
            elif fact and fact.reason in {'historical_or_hypothetical_financing',
                                         'quarterly_numbers_without_material_change',
                                         'forecast_or_interest_not_company_execution'}:
                checked = checked.model_copy(update={'action': 'SILENT', 'reason_if_not_pushed': fact.reason})
            elif not outcome.rule.is_candidate:
                checked = checked.model_copy(update={'action': 'SILENT', 'reason_if_not_pushed': 'no_watchlist_event_subject'})
        return replace(outcome, decision=checked)

    async def _evaluate(
        self,
        item: NewsItem,
        *,
        previous_facts: list[str] | None = None,
        assessment: RuleAssessment | None = None,
        novelty: NoveltyAssessment | None = None,
    ) -> PolicyOutcome:
        assessment = assessment or self.rules.assess(item)
        if assessment.is_critical and novelty is not None and not novelty.allows_notification:
            decision = AlertDecision(
                action="REVIEW_PENDING" if novelty.status == "review_pending" else "SILENT",
                primary_symbols=[assessment.primary_symbol] if assessment.primary_symbol else [],
                related_symbols=[
                    symbol
                    for symbol in assessment.candidate_symbols
                    if symbol != assessment.primary_symbol
                ],
                event_type=(assessment.matched_rule.event_type if assessment.matched_rule else "其他"),
                evidence_ids=[item.id],
                reason_if_not_pushed=f"novelty:{novelty.status}:{novelty.reason}",
                analysis_mode="rule_fallback",
                rule_id=(assessment.matched_rule.rule_id if assessment.matched_rule else None),
            )
            return PolicyOutcome(decision, assessment, ai_evaluated=False, novelty=novelty)

        from app.alerts.breaking_evidence import extract_event
        fact = extract_event(item)
        if assessment.is_critical and fact and fact.eligible :
            # The rule is a fast lane, not the final judge: when the model is available
            # it decides whether this fact is worth a phone notification.
            if self.ai.available:
                critical_item = item.model_copy(update={"related_symbols": list(dict.fromkeys([
                    *item.related_symbols, *assessment.candidate_symbols]))})
                critical_result = await self.ai.evaluate_with_status(
                    critical_item, previous_facts=previous_facts)
                critical_decision = critical_result.decision
                if (critical_decision.analysis_mode == 'ai'
                        and critical_decision.action in {'BREAKING', 'MATERIAL_UPDATE', 'SILENT', 'REVIEW_PENDING'}):
                    if critical_decision.action in {'BREAKING', 'MATERIAL_UPDATE'} and novelty is not None and novelty.is_material_update:
                        critical_decision = critical_decision.model_copy(
                            update={'action': 'MATERIAL_UPDATE',
                                    'material_change_from_previous': novelty.reason})
                    return PolicyOutcome(critical_decision, assessment,
                                         ai_evaluated=True, novelty=novelty)
            decision = self.rules.fallback_decision(item, assessment, ai_reason="")
            if novelty is not None and novelty.is_material_update:
                decision = decision.model_copy(update={"action": "MATERIAL_UPDATE", "material_change_from_previous": novelty.reason})
            return PolicyOutcome(decision, assessment, ai_evaluated=False, novelty=novelty)

        # Candidate expansion is local reasoning context, never a Provider rewrite.
        ai_item = item.model_copy(update={"related_symbols": list(dict.fromkeys([
            *item.related_symbols, *assessment.candidate_symbols]))})
        ai_result = await self.ai.evaluate_with_status(
            ai_item, previous_facts=previous_facts
        )
        ai_decision = ai_result.decision

        if ai_decision.action in {"BREAKING", "MATERIAL_UPDATE"}:
            if novelty is not None and novelty.is_material_update:
                ai_decision = ai_decision.model_copy(
                    update={
                        "action": "MATERIAL_UPDATE",
                        "material_change_from_previous": (
                            ai_decision.material_change_from_previous
                            or novelty.reason
                        ),
                    }
                )
            return PolicyOutcome(
                ai_decision,
                assessment,
                ai_evaluated=ai_result.attempted,
                novelty=novelty,
            )

        # An explicit, validated AI choice must survive deterministic recall.
        # Failed/unavailable AI still preserves concrete high-urgency fallback.
        if ai_decision.analysis_mode == 'ai':
            return PolicyOutcome(ai_decision, assessment, ai_evaluated=ai_result.attempted, novelty=novelty)

        if assessment.is_critical:
            if self.editorial_enabled and assessment.matched_rule.rule_id == 'data_center_delay_cancel':
                from app.catchup.editorial import operating_anchor
                if not operating_anchor(item.title + '\n' + (item.raw_text or '')):
                    from app.alerts.decision import review_pending
                    return PolicyOutcome(review_pending('specific_project_fact_required_for_rule_alert'),
                        assessment, ai_evaluated=ai_result.attempted, novelty=novelty)
            reason = ai_decision.reason_if_not_pushed or (
                "ai_did_not_request_push" if ai_result.attempted else "ai_disabled"
            )
            fallback = self.rules.fallback_decision(item, assessment, ai_reason=reason)
            if novelty is not None and novelty.is_material_update:
                fallback = fallback.model_copy(
                    update={
                        "action": "MATERIAL_UPDATE",
                        "material_change_from_previous": novelty.reason,
                    }
                )
            if ai_decision.analysis_mode != "ai":
                # AI did not produce a usable decision (disabled, budget, failure,
                # invalid output). Do not release every rule match: only a concrete
                # source-bound fact may notify; noise/old news stays silent; anything
                # else waits for evidence instead of being pushed or dropped.
                fallback = self._degraded_critical_decision(item, fallback, novelty)
            return PolicyOutcome(
                fallback,
                assessment,
                ai_evaluated=ai_result.attempted,
                novelty=novelty,
            )

        return PolicyOutcome(
            ai_decision,
            assessment,
            ai_evaluated=ai_result.attempted,
            novelty=novelty,
        )

    @staticmethod
    def _degraded_critical_decision(item, fallback, novelty):
        """Bound what a rule may push while AI is unavailable.

        notify  : a concrete source-bound fact exists and the story is not stale/dup
        silent  : known noise (insider filing, analyst note, price recap) or old news
        review  : rule matched but no source-bound fact yet -> wait for evidence
        """
        from app.alerts.breaking_evidence import extract_event
        from app.alerts.decision import review_pending
        from app.alerts.lead_prose import noise_kind

        fact = extract_event(item)
        eligible = bool(fact is not None and getattr(fact, "eligible", False))
        noise = noise_kind(item.title or "")
        if noise and not eligible:
            return fallback.model_copy(update={
                "action": "SILENT",
                "reason_if_not_pushed": "degraded_noise:" + noise,
            })
        if novelty is not None and not novelty.allows_notification:
            return fallback.model_copy(update={
                "action": "SILENT",
                "reason_if_not_pushed": "degraded_novelty:" + str(novelty.status),
            })
        if eligible:
            return fallback
        return review_pending("ai_unavailable_needs_evidence")
