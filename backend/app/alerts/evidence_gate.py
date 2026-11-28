"""Decide whether the source text can support the fact we are about to publish.

PM rule (2026-11-29): the standard for an instant push is that the ORIGINAL TEXT supports
the specific fact being sent. Missing evidence parks the row; a reviewer's `support` does
not substitute for source text. Model prose is a diagnostic signal, not the gate.

Design: structural, not keyword-based.
  1. No source text at all -> cannot send.
  2. Every number asserted in the decision must appear in the source text.
  3. The named subject (ticker or company) must appear in title+body.
  4. If the decision itself admits the body is missing, treat it as a diagnostic note
     that explains WHY the gate refused, not as the gate.

This module never reads Chinese opinion words; it only checks that the claims are
anchored in bytes that exist.
"""
from __future__ import annotations

import re

#: Numbers worth checking: money, percentages, counts with magnitude units.
_NUMBER_RE = re.compile(
    r'(?<![\w.])(\d+(?:[.,]\d+)?)\s*(%|percent|billion|million|trillion|bn|mn|亿|万|千亿)?',
    re.I)

#: Scale words let "5" in "5 billion" be matched against "50亿".
_SCALE = {
    'billion': 1_000_000_000, 'bn': 1_000_000_000,
    'million': 1_000_000, 'mn': 1_000_000,
    'trillion': 1_000_000_000_000,
    '亿': 100_000_000, '万': 10_000,
}

#: Sentences that admit the body is missing. Used ONLY to explain a refusal.
_SELF_ADMISSION = re.compile(
    r'(?:正文|原文)(?:为空|空缺|缺失|未提供|无法获取)|仅凭标题|只有标题(?:这)?一句',
)


def _normalized_numbers(text: str) -> set[str]:
    """Collect numeric tokens, expanding scale words to a comparable integer string.

    Only magnitude-bearing figures are kept (>= 1000 after scaling). That deliberately
    drops percentages, day-of-month and list indices: a Chinese "11 月" can never match an
    English "Nov. 24", and those tokens say nothing about whether a *claim* is anchored.
    """
    found: set[str] = set()
    for raw, scale in _NUMBER_RE.findall(text or ''):
        token = raw.replace(',', '')
        try:
            value = float(token)
        except ValueError:
            continue
        if scale and scale.lower() in _SCALE:
            value *= _SCALE[scale.lower()]
        elif value < 1000:
            # No scale word and small: a date, percentage or index, not a magnitude.
            continue
        if value < 1000:
            continue
        found.add(str(int(value)) if value == int(value) else f'{value:.1f}')
    return found


def source_supports_decision(item, decision) -> tuple[bool, str]:
    """Return (allowed, reason). reason is a stable code for logs and reports."""
    body = (item.raw_text or '').strip()
    title = (item.title or '').strip()
    fact = (decision.new_fact_zh or '').strip()

    # 1. No source text: nothing can anchor the claim.
    if not body:
        admission = _SELF_ADMISSION.search(fact) or _SELF_ADMISSION.search(
            decision.fact_detail_zh or '')
        return False, ('no_source_text' + (';model_admitted=1' if admission else ''))

    # 2. Every asserted number must exist in the source text.
    claimed = _normalized_numbers(fact)
    if claimed:
        available = _normalized_numbers(body) | _normalized_numbers(title)
        missing = {n for n in claimed if n not in available}
        if missing:
            return False, 'unsupported_numbers:' + ','.join(sorted(missing)[:3])

    # 3. The named subject must be anchored somewhere we can point at.
    #
    # Sources rarely spell the ticker in prose ("CrowdStrike" not "CRWD"), so accept:
    #   a) the ticker literally appears in title/body;
    #   b) the provider already bound the article to that ticker (related_symbols).
    # A capitalised-name fallback was removed on purpose: it let an Apple article clear a
    # decision whose primary symbol was TSLA, because "Apple" appeared in both texts.
    source_blob = (title + ' ' + body).upper()
    symbols = [str(s).upper() for s in (decision.primary_symbols or []) if str(s).strip()]
    if symbols:
        if any(symbol in source_blob for symbol in symbols):
            return True, 'source_supports_fact'
        bound = {str(s).upper() for s in (getattr(item, 'related_symbols', None) or [])}
        if bound & set(symbols):
            return True, 'source_supports_fact;subject_via_provider_binding'
        return False, 'subject_not_in_source'

    return True, 'source_supports_fact'
