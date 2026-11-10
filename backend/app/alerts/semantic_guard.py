"""Opt-in final acquisition consistency check; never alters source facts."""
from __future__ import annotations

from dataclasses import dataclass
import re

from app.alerts.decision import AlertDecision
from app.models.news import NewsItem

_MA = re.compile(r'\b(?:acquir\w*|acquisition|merger|buyout)\b', re.I)
_DENIAL = re.compile(r"\b(?:would|will|does|did|has|have|is)(?:\s+not|n't)\s+(?:(?:be|pursue|seek|plan|to)\s+){0,3}(?:acquir\w*|(?:an?\s+)?acquisition|(?:signed|completed)\s+[^.;]{0,35}(?:acquisition|merger))\b|\b(?:denies|denied|rules? out)\b[^.;\n]{0,60}\b(?:acquisition|merger|buyout|talks)\b", re.I)
_NO_COMMENT = re.compile(r'\b(?:declined to comment|does not comment|no comment|not commenting)\b', re.I)
_CANCEL = re.compile(r'\b(?:terminated|cancelled|canceled|terminates|cancels)\s+(?:(?:the|its|previously|agreed|proposed)\s+){0,4}(?:acquisition|merger|deal|agreement)\b', re.I)
_SIGNED = re.compile(r'\b(?:signed|signs|entered into)\b[^.;\n]{0,65}\b(?:definitive|merger|acquisition|agreement)\b|\bagreed to acquire\b', re.I)
_COMPLETE = re.compile(r'\b(?:has completed|completed|completes|closed)\s+(?:(?:its|the|previously announced)\s+){0,3}(?:acquisition|merger)\b', re.I)
_RUMOR = re.compile(r'\b(?:in talks|reportedly considering|may acquire|could acquire|rumou?rs?)\b', re.I)
_OLD = re.compile(r'\b(?:recap|recounts?|last year|last month|previously denied|historical review)\b', re.I)
_NEGATED_MILESTONE = re.compile(r"\b(?:has|have|had|did|will|does)(?:\s+(?:not|never)|n't)\s+(?:yet\s+)?(?:sign\w*|complet\w*|cancel\w*|terminat\w*)\b",re.I)


@dataclass(frozen=True)
class SemanticResult:
    decision: AlertDecision
    stage: str
    quote: str
    changed: bool
    reason: str


def configured_subject_names(decision: AlertDecision, context) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(context.get(s,{}).get('company') or context.get(s,{}).get('name') or '')
                               for s in decision.primary_symbols if context.get(s,{}).get('company') or context.get(s,{}).get('name')))


def acquisition_stage(item: NewsItem, *, subject_names=()) -> tuple[str, str]:
    # Keep original excerpts; normalization is only for matching contractions.
    chunks = re.split(r'\n|(?<=[.!?])\s+(?=[A-Z])|;\s*', '\n'.join((item.title, item.raw_text or '')))
    found = []
    for quote in chunks:
        text = quote.replace('’', "'")
        if not _MA.search(text):
            continue
        if _DENIAL.search(text) or _NEGATED_MILESTONE.search(text):
            stage = 'HISTORICAL_DENIAL' if _OLD.search(text) else 'DENIED'
        elif _CANCEL.search(text):
            stage = 'CANCELLED'
        elif _COMPLETE.search(text):
            # "has not completed" is not completion, nor is a future closing.
            stage = 'UNKNOWN' if re.search(r'\b(?:not|never|will|expects? to)\b[^.;]{0,24}\bcomplet', text, re.I) else 'COMPLETED'
        elif _SIGNED.search(text):
            stage = 'SIGNED'
        elif _NO_COMMENT.search(text):
            stage = 'NO_COMMENT'
        elif _RUMOR.search(text):
            stage = 'SPECULATION'
        else:
            stage = 'UNKNOWN'
        if stage in {'CANCELLED','COMPLETED','SIGNED'}:
            if _OLD.search(text):
                stage='HISTORICAL_'+stage
            elif subject_names and not any(re.search(r'(?<!\w)'+re.escape(name)+r'(?!\w)',text,re.I) for name in subject_names):
                stage='UNBOUND_'+stage
        found.append((stage, quote))
    # Explicit new positive stages must not be suppressed by an unrelated/old denial.
    for stage in ('CANCELLED', 'COMPLETED', 'SIGNED'):
        match = next((x for x in found if x[0] == stage), None)
        if match:
            return match
    current=next((x for x in found if x[0] in {'DENIED','NO_COMMENT','SPECULATION'}),None)
    if current:
        return current
    return next((x for x in found if x[0].startswith('HISTORICAL_')), ('UNKNOWN', ''))


def guard_acquisition(item: NewsItem, decision: AlertDecision, *, enabled=False, subject_names=()) -> SemanticResult:
    if not enabled or decision.action not in {'BREAKING', 'MATERIAL_UPDATE'}:
        return SemanticResult(decision, 'NOT_APPLIED', '', False, 'disabled_or_not_push')
    if decision.rule_id != 'merger_acquisition' and decision.event_type not in {'并购', 'merger_acquisition'}:
        return SemanticResult(decision, 'NOT_APPLIED', '', False, 'different_event')
    stage, quote = acquisition_stage(item,subject_names=subject_names)
    if stage in {'DENIED', 'HISTORICAL_DENIAL', 'NO_COMMENT', 'SPECULATION',
                 'HISTORICAL_SIGNED','HISTORICAL_COMPLETED','HISTORICAL_CANCELLED'}:
        labels = {'DENIED':'澄清/否认', 'HISTORICAL_DENIAL':'历史否认回顾',
                  'NO_COMMENT':'不予评论', 'SPECULATION':'并购传言/谈判',
                  'HISTORICAL_SIGNED':'历史签约背景','HISTORICAL_COMPLETED':'历史完成背景',
                  'HISTORICAL_CANCELLED':'历史取消背景'}
        updated = decision.model_copy(update={
            'action':'SILENT' if stage == 'HISTORICAL_DENIAL' else 'REVIEW_PENDING',
            'event_type':labels[stage], 'new_fact_zh':labels[stage]+'（原句待核）',
            'fact_detail_zh':quote, 'why_it_matters_zh':'是否属于新澄清及是否有重大影响仍需核实。',
            'uncertainty_zh':('历史背景不证明本轮新发生或本次交易阶段；须核新披露时点与对象。'
                              if stage in {'HISTORICAL_SIGNED','HISTORICAL_COMPLETED','HISTORICAL_CANCELLED'}
                              else '不能将本次原句写成已完成的收购；原文时点、主体与官方确认程度须分别核实。'),
            'material_change_from_previous':None, 'direction_if_explicit':'unclear',
            'reason_if_not_pushed':'semantic_guard:'+stage.lower()})
        return SemanticResult(updated, stage, quote, True, 'source_stage_not_positive_acquisition')
    if stage == 'CANCELLED':
        updated=decision.model_copy(update={'event_type':'并购终止/取消', 'new_fact_zh':'原文报告交易终止/取消',
            'fact_detail_zh':quote, 'direction_if_explicit':'unclear'})
        return SemanticResult(updated, stage, quote, updated != decision, 'cancellation_kept_as_material_event')
    return SemanticResult(decision, stage, quote, False, 'positive_or_unknown_preserved')
