"""Pre-send quality gate for AI notices.

Encodes the failure families the trader review asked for: jargon padding, missing
boundary statements, invented trade advice, and scenario stuffing. A message that
trips this gate is not sent; it is downgraded to REVIEW_PENDING with the reason.

This is deliberately deterministic (no AI call) so it cannot drift between runs.
"""

from __future__ import annotations

import re

# Jargon that reads as report-speak instead of talking to a colleague.
BANNED_TERMS = (
    '物理载体', '风险溢价', '资本成本', '商业化路径', '赋能', '承压',
    '值得持续关注', '持续跟踪', '值得关注',
)

# A boundary statement must separate what happened from what did not.
BOUNDARY_MARKERS = ('不等于', '而非', '不能', '未必', '尚不', '并不意味着', '不等于说')

# Outright trade advice that the notice contract forbids.
TRADE_ADVICE = re.compile(
    r'(建议(?:买入|卖出|加仓|减仓|持有)|目标价\s*\d|止损|止盈|应当立即(?:买入|卖出)|可以抄底)')

SCENARIO_MARKERS = ('🔻', '➖', '🔺', '恶化', '中性', '好转')


def notice_quality_error(message: str, *, analysis_mode: str | None) -> str | None:
    """Return a reason key if the message fails the quality gate, else None."""
    text = message or ''
    if analysis_mode != 'ai':
        return None
    for term in BANNED_TERMS:
        if term in text:
            return f'banned_term:{term}'
    if not any(marker in text for marker in BOUNDARY_MARKERS):
        return 'missing_boundary'
    if TRADE_ADVICE.search(text):
        return 'trade_advice'
    scenario_hits = sum(text.count(marker) for marker in SCENARIO_MARKERS)
    if scenario_hits > 6:  # 3 scenarios x (tone word + icon) upper bound
        return 'too_many_scenarios'
    # A recall/dup notice must state a concrete subject and time basis.
    if '【发生了什么】' in text and '【注意】' not in text:
        return 'missing_caveat_section'
    return None
