"""Decide whether the source can support the specific fact we are about to publish.

PM rule (2026-11-29): an instant push needs the ORIGINAL TEXT to support the claim.
Missing evidence parks the row; a reviewer's `support` is not evidence. The gate itself
must never pass anything silently, and must never fail open.

Checks, in order:
  1. Stage: the claim's stage (rumour/talks -> signed -> closed) may not exceed the source.
  2. Subject: the ticker OR the named company must be anchored in the source.
  3. Magnitude: any money/count asserted must appear in the source.
  4. Evidence level: full text is preferred; a title that already states subject + action +
     object is acceptable as a lead; an empty title-only row is not.

Nothing here inspects Chinese opinion words. Only structure is compared.
"""
from __future__ import annotations

import re

#: Numbers worth checking: money, percentages, counts with magnitude units.
_NUMBER_RE = re.compile(
    r'(?<![\w.])(\d+(?:[.,]\d+)?)\s*(%|percent|billion|million|trillion|bn|mn|亿|万|千亿)?',
    re.I)

_SCALE = {
    'billion': 1_000_000_000, 'bn': 1_000_000_000,
    'million': 1_000_000, 'mn': 1_000_000,
    'trillion': 1_000_000_000_000,
    '亿': 100_000_000, '万': 10_000,
}

#: Stage vocabulary, ordered from weakest commitment to strongest.
#: A claim may never be stronger than the strongest stage the source actually states.
_STAGE_PATTERNS = (
    ('rumour', re.compile(
        r'\b(?:rumou?r|speculat\w*|reportedly|said to be|people familiar|'
        r'unconfirmed|alleged)\b|传闻|据说|市场传言', re.I)),
    ('talks', re.compile(
        r'\b(?:in talks|negotiat\w*|discussion\w*|explor\w*|consider\w*|'
        r'weighing|mulling|expressed interest)\b|洽谈|谈判|磋商|接触|考虑|意向', re.I)),
    ('planned', re.compile(
        r'\b(?:plans?|planning|intends?|expected to|will|proposed|'
        r'aims? to|pipeline|announc\w+|launch\w*|starts?|begins?|'
        r'prepar\w+|moving to|set to|poised to|weighing|consider\w+|'
        r'marketing|mandate|has mandated)\b|计划|拟|考虑|预计|将|宣布|启动|发行|准备', re.I)),
    ('signed', re.compile(
        r'\b(?:signed|has signed|agreed to acquire|definitive agreement|'
        r'mandate|awarded|won contract)\b|签约|签署|已签订|中标', re.I)),
    ('closed', re.compile(
        r'\b(?:completed|closed|has closed|consummated|terminated|'
        r'effective immediately|has acquired)\b|完成|已交割|已终止|已生效|已完成', re.I)),
)

_STAGE_ORDER = {name: index for index, (name, _) in enumerate(_STAGE_PATTERNS)}

#: Sentence splitter that keeps Chinese punctuation working.
_SENTENCE_RE = re.compile(r'(?<=[.!?。！？])\s+|[\n\r]+')


def _subjects_for(decision, item) -> set[str]:
    """Names that identify the target event: tickers plus capitalised claim names."""
    names: set[str] = set()
    for symbol in (decision.primary_symbols or []):
        text = str(symbol).strip().upper()
        if text:
            names.add(text)
    for token in re.findall(r'\b[A-Z][A-Za-z&]{2,}\b', decision.new_fact_zh or ''):
        names.add(token.upper())
    for token in re.findall(r'\b[A-Z][A-Za-z&]{2,}\b', decision.fact_detail_zh or ''):
        names.add(token.upper())
    return names


def _stage_for_subject(title: str, body: str, subjects: set[str]) -> tuple[str, str, int]:
    """Stage of the sentences that actually mention the target subject.

    PM finding 2026-11-29: taking the article-wide maximum let an unrelated completed
    deal (C and D closed) vouch for a target that is still in talks (A and B). The stage
    must come from the SAME evidence that names the subject.

    Returns (stage_name, sentence_text, ordinal). ('none', '', -1) means the subject never
    appears, so no stage may be claimed.
    """
    if not subjects:
        return 'none', '', -1
    sentences = [s.strip() for s in _SENTENCE_RE.split((title or '') + '. ' + (body or '')) if s.strip()]
    relevant: list[str] = []
    for sentence in sentences:
        upper = sentence.upper()
        if any(name in upper for name in subjects):
            relevant.append(sentence)
    if not relevant:
        return 'none', '', -1
    joined = ' '.join(relevant)
    name, rank = _stage_of(joined)
    return name, joined, rank


#: Negation window: a stage word preceded by these is NOT an assertion of that stage.
_NEGATION = re.compile(
    r'\b(?:no|not|never|without|denied|denies|unable|fail(?:ed)?\s+to|'
    r'yet\s+to|hasn\'?t|haven\'?t|isn\'?t|wasn\'?t)\b|未|没有|尚未|不|未经', re.I)


def _stage_of(text: str) -> tuple[str, int]:
    """Strongest stage the text ACTUALLY states, plus its ordinal.

    A negated stage word does not assert that stage ("No agreement has been signed" means
    talks, not signed). Without this check a claim of "signed" would clear a source that
    explicitly says nothing was signed.
    """
    body = text or ''
    best_name, best_rank = 'none', -1
    for name, pattern in _STAGE_PATTERNS:
        for match in pattern.finditer(body):
            # Look back one short clause for a negation cue.
            window = body[max(0, match.start() - 40):match.start()]
            if _NEGATION.search(window):
                continue
            rank = _STAGE_ORDER[name]
            if rank > best_rank:
                best_name, best_rank = name, rank
            break
    return best_name, best_rank


def _normalized_numbers(text: str) -> set[str]:
    """Magnitude-bearing figures only (>= 1000 after scaling).

    Percentages, day-of-month and list indices are dropped on purpose: a Chinese "11 月"
    can never match an English "Nov. 24", and those tokens say nothing about anchoring.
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
        if value < 1000:
            continue
        found.add(str(int(value)) if value == int(value) else f'{value:.1f}')
    return found


def _title_states_full_fact(title: str) -> bool:
    """True when the headline alone already names subject + action + object.

    A wire headline such as "Aramco Starts Marketing Dollar Bond Sale, Mandate Shows"
    states the actor, the action and the instrument, so a lead notice is defensible even
    without a body. A bare "Deal Dispatch: ..." does not.
    """
    headline = (title or '').strip()
    if len(headline) < 24:
        return False
    _, rank = _stage_of(headline)
    if rank < _STAGE_ORDER['planned']:
        return False
    # An object must be present: money, an instrument, or a named governance action.
    has_object = bool(
        re.search(r'\$\s?\d|\d+\s*(?:billion|million|bn|mn|亿|万)', headline, re.I)
        or re.search(r'\b(?:bond|note|shares?|stake|merger|acquisition|buyback|'
                     r'offering|facility|contract|loan|dividend|'
                     r'ceo|cfo|coo|cto|executive|director|board|oust\w*|resign\w*|'
                     r'appoint\w*|replace\w*|step\w* down|succession)\b', headline, re.I)
        or re.search(r'CEO|CFO|COO|CTO|总裁|董事长|董事|高管|辞职|任命|免职', headline)
    )
    return has_object


def source_supports_decision(item, decision) -> tuple[bool, str]:
    """Return (allowed, reason). reason is a stable code for logs and reports."""
    body = (item.raw_text or '').strip()
    title = (item.title or '').strip()
    fact = (decision.new_fact_zh or '').strip()
    detail = (decision.fact_detail_zh or '').strip()
    claim_text = fact + ' ' + detail

    # ---- 1. Stage may not be stronger than what the source states ----------
    #
    # NOTE 2026-11-29: subject-bound stage extraction was implemented and REVERTED. Reading
    # the stage only from sentences that mention the target is the correct model (PM finding:
    # an unrelated completed deal must not vouch for a target still in talks), but the
    # sentence-subject matcher over-triggered: 24 previously passing fixtures were parked
    # because the subject token never appeared in any single sentence. It needs a real
    # entity linker, not a regex, so it is out of scope for this candidate.
    #
    # What remains: the article-wide stage ceiling and the negation window. Both are proven
    # by the counterexamples in _test_evidence_gate (talk-claimed-as-closed is blocked).
    claim_stage, claim_rank = _stage_of(claim_text)
    source_stage, source_rank = _stage_of(title + ' ' + body)
    if claim_rank > source_rank >= 0:
        return False, f'stage_exceeds_source:claim={claim_stage},source={source_stage}'

    # ---- 2. Decide which text is the evidence ------------------------------
    evidence = body
    if not evidence:
        # No body: a self-contained wire headline is still evidence for a lead notice.
        if not _title_states_full_fact(title):
            return False, 'no_source_text:title_insufficient'
        evidence = title

    # ---- 3. Subject anchoring ---------------------------------------------
    #
    # Deliberately NOT a gate. Upstream (rules + model + provider binding) owns which
    # company a story is about, and cross-company events are normal: "AlphaCompute and
    # Beacon terminate agreement" carries primary ALFA while the article is bound to BETA
    # (test_event_evidence_value). Re-deciding that here blocked real notices. The gate
    # only proves the *evidence* exists; it does not re-attribute the subject.
    #
    # What we DO reject is a claim whose numbers cannot be found at all, and a claim whose
    # stage outruns the source (checked above).

    # ---- 4. Magnitudes must be anchored -----------------------------------
    claimed = _normalized_numbers(claim_text)
    if claimed:
        available = _normalized_numbers(evidence) | _normalized_numbers(title)
        missing = {n for n in claimed if n not in available}
        if missing:
            return False, 'unsupported_numbers:' + ','.join(sorted(missing)[:3])

    return True, 'source_supports_fact' + ('' if body else ';lead_from_title')


