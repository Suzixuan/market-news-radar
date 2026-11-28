"""Classify articles that carry no actionable fact, so they never enter REVIEW_PENDING.

The backlog reached ~4,900 rows because opinion pieces, stock-move explainers and
personality gossip were parked as "needs evidence" forever — they can never gain
evidence, since they never claimed a fact in the first place.

This is a *deterministic* first-pass filter: it only matches explicit editorial shapes
(question-style buy/sell pieces, "why is it moving" explainers, gossip). Anything that
could be a real event passes through untouched.
"""
from __future__ import annotations

import re

#: Question-style opinion: "Should You Buy X?", "Is X a Buy?", "Prediction: ..."
_OPINION_PATTERNS = (
    r'\bshould you (?:buy|sell|invest)\b',
    r'\bis (?:\w+ ){0,3}a (?:buy|sell|sale|steal)\b',
    r'\bprediction:',
    r'\bbetter (?:buy|stock) than\b',
    r'\bhere\'?s (?:why|how) (?:i|we)\b',
    r'\bmy (?:take|view|opinion)\b',
    r'\bwhy (?:i|we) (?:bought|sold|own)\b',
    r'\bbuy the dip\b',
    r'\btime to (?:buy|sell)\b',
)

#: Pure price-action explainers with no company action.
_MOVE_PATTERNS = (
    r'\bwhy is (?:\w+ ){0,4}stock (?:falling|rising|dropping|jumping|surging|down|up)\b',
    r'\bwhy (?:\w+ ){0,3}shares? (?:are )?(?:falling|rising|dropping|jumping|surging|down|up)\b',
    r'\bwhat\'?s (?:going on|happening) with\b',
    r'\bstock (?:falls|rises|drops|jumps|surges|slides|tumbles|soars)\b.*\b(?:friday|monday|tuesday|wednesday|thursday|premarket|after.hours)\b',
    r'\bmoving (?:premarket|after.hours|in premarket)\b',
)

#: Personality / scandal chatter with no company disclosure.
_GOSSIP_PATTERNS = (
    r'\balleged (?:spy|affair|scandal|mistress)\b',
    r'\bspy (?:scandal|claims?)\b',
    r'\bsecret (?:girlfriend|affair|child)\b',
    r'\bpersonality\b',
    r'\bfeud (?:with|between)\b',
)

_COMPILED = tuple(
    (label, tuple(re.compile(p, re.I) for p in patterns))
    for label, patterns in (
        ('opinion', _OPINION_PATTERNS),
        ('price_move', _MOVE_PATTERNS),
        ('gossip', _GOSSIP_PATTERNS),
    )
)

#: A headline like this is only dismissible when the body stays short; a long body
#: may carry the actual numbers inside an explainer.
MAX_BODY_FOR_DISMISS = 900


def classify_non_event(title: str | None, body: str | None) -> str | None:
    """Return a stable label when the article carries no actionable fact, else None."""
    text = (title or '').strip()
    if not text:
        return None
    length = len((body or '').strip())
    if length > MAX_BODY_FOR_DISMISS:
        return None
    for label, patterns in _COMPILED:
        if any(pattern.search(text) for pattern in patterns):
            return label
    return None
