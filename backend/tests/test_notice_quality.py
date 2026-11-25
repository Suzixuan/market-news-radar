"""Quality gate regression for trader-facing AI notices.

2026-11-24: style failures no longer block a notice. A missing boundary or normal
finance vocabulary must pass; only unusable/unsafe text is blocked, and filler is
stripped rather than dropped.
"""

from app.alerts.notice_guard import notice_quality_error, strip_filler

GOOD = """🟠 NVDA｜重大线索

【发生了什么】
报道称英伟达 CEO 黄仁勋辞职，CFO 出任临时 CEO。

【为什么重要】
影响落在治理与战略连续性，而非当期收入；管理层变动不等于订单或产品路线改变。

【几种可能】

1. 若公司否认或继任安排不明 → 治理不确定性延续，股价可能承压

2. 若只是媒体转述、公司未确认 → 维持现状

【注意】
来源为媒体转述，缺公司公告与生效时间。"""


def test_good_notice_passes():
    assert notice_quality_error(GOOD, analysis_mode='ai') is None


def test_direction_word_pressure_is_allowed():
    # 2026-11-18 contract allows 反弹/震荡/承压/继续下探 in 【几种可能】.
    msg = GOOD.replace('治理不确定性延续', '股价可能承压')
    assert notice_quality_error(msg, analysis_mode='ai') is None


def test_finance_vocabulary_is_allowed():
    # 资本成本/风险溢价 are ordinary analysis words, not gate failures.
    msg = GOOD.replace('影响落在治理与战略连续性', '影响落在资本成本与风险溢价')
    assert notice_quality_error(msg, analysis_mode='ai') is None


def test_missing_boundary_no_longer_blocks():
    msg = ("🟠 NVDA｜重大线索\n\n【发生了什么】\n英伟达 CEO 辞职。\n\n"
           "【为什么重要】\n影响治理。\n\n【几种可能】\n\n1. 若否认 → 延续\n\n"
           "【注意】\n来源为媒体转述。")
    assert notice_quality_error(msg, analysis_mode='ai') is None


def test_filler_is_stripped_not_blocked():
    msg = GOOD.replace('影响落在治理与战略连续性', '影响落在治理与战略连续性，赋能生态')
    assert notice_quality_error(msg, analysis_mode='ai') == 'banned_term:赋能'
    repaired = strip_filler(msg)
    assert '赋能' not in repaired
    assert notice_quality_error(repaired, analysis_mode='ai') is None


def test_trade_advice_is_blocked():
    msg = GOOD.replace('【注意】', '建议买入，目标价 200。【注意】')
    assert notice_quality_error(msg, analysis_mode='ai') == 'trade_advice'


def test_scenario_stuffing_is_blocked():
    msg = GOOD + '\n🔻 恶化\n🔺 好转\n🔻 恶化\n🔺 好转'
    assert notice_quality_error(msg, analysis_mode='ai') == 'too_many_scenarios'


def test_missing_caveat_section_is_blocked():
    msg = GOOD.split('【注意】')[0]
    assert notice_quality_error(msg, analysis_mode='ai') == 'missing_caveat_section'


def test_rule_fallback_not_checked():
    # Rule templates are short and have their own boundary wording.
    assert notice_quality_error('🟠 TSLA｜重大线索\n\n停产。', analysis_mode='rule_fallback') is None
