"""Pre-send quality gate for AI notices.

2026-11-24 (task book): style failures must not be treated as evidence that the
event is unimportant. The old gate dropped whole notices for a missing "不等于"
boundary or for normal finance words (资本成本/风险溢价), which silently killed
real BREAKING messages (40 承压 + 83 missing_boundary historical rows).

This gate now only blocks defects that make the text unusable or unsafe:
trade instructions, padded filler, scenario stuffing, a missing caveat section.
Style issues are repaired (filler stripped) instead of dropping the notice.
"""

from __future__ import annotations

import re

# Pure filler. Finance vocabulary (资本成本, 风险溢价, 商业化路径, 物理载体, 冲击)
# is allowed: it is ordinary analysis language, not evidence of a bad event.
BANNED_TERMS = (
    '赋能', '值得持续关注', '持续跟踪', '值得关注',
)

# A boundary statement is good writing, not a send precondition.
BOUNDARY_MARKERS = ('不等于', '而非', '不能', '未必', '尚不', '并不意味着', '不等于说')

# Outright trade advice that the notice contract forbids.
TRADE_ADVICE = re.compile(
    r'(建议(?:买入|卖出|加仓|减仓|持有)|目标价\s*\d|止损|止盈|应当立即(?:买入|卖出)|可以抄底)')

SCENARIO_MARKERS = ('🔻', '➖', '🔺', '恶化', '中性', '好转')


def strip_filler(text: str | None) -> str:
    """Remove banned filler phrases without touching facts or numbers."""
    cleaned = text or ''
    for term in BANNED_TERMS:
        cleaned = cleaned.replace(term, '')
    cleaned = re.sub(r'[ \t]{2,}', ' ', cleaned)
    return cleaned.strip()


def notice_quality_error(message: str, *, analysis_mode: str | None) -> str | None:
    """Return a reason key if the message fails the quality gate, else None."""
    text = message or ''
    if analysis_mode != 'ai':
        return None
    for term in BANNED_TERMS:
        if term in text:
            return f'banned_term:{term}'
    if TRADE_ADVICE.search(text):
        return 'trade_advice'
    scenario_hits = sum(text.count(marker) for marker in SCENARIO_MARKERS)
    if scenario_hits > 6:  # 3 scenarios x (tone word + icon) upper bound
        return 'too_many_scenarios'
    # A recall/dup notice must state a concrete subject and time basis.
    if '【发生了什么】' in text and '【注意】' not in text:
        return 'missing_caveat_section'
    return None
