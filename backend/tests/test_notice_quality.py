"""Quality gate regression for trader-facing AI notices.

Each case mirrors one of the failure families from the product review: jargon
padding, missing boundary, invented trade advice, scenario stuffing, and a
missing caveat section.
"""

from app.alerts.notice_guard import notice_quality_error

GOOD = """🟠 NVDA｜重大线索

【发生了什么】
报道称英伟达 CEO 黄仁勋辞职，CFO 出任临时 CEO。

【为什么重要】
影响落在治理与战略连续性，而非当期收入；管理层变动不等于订单或产品路线改变。

【几种可能】

🔻 恶化｜若公司否认或继任安排不明 → 治理不确定性延续

➖ 中性｜若只是媒体转述、公司未确认 → 维持现状

🔺 好转｜若公司公告确认并给出继任计划 → 交接进入执行阶段

【注意】
来源为媒体转述，缺公司公告与生效时间。"""


def test_good_notice_passes():
    assert notice_quality_error(GOOD, analysis_mode='ai') is None


def test_jargon_is_blocked():
    msg = GOOD.replace('而非当期收入', '是物理载体')
    assert notice_quality_error(msg, analysis_mode='ai') == 'banned_term:物理载体'


def test_missing_boundary_is_blocked():
    msg = ("🟠 NVDA｜重大线索\n\n【发生了什么】\n英伟达 CEO 辞职。\n\n"
           "【为什么重要】\n影响治理。\n\n【几种可能】\n\n🔻 恶化｜若否认 → 延续\n\n"
           "【注意】\n来源为媒体转述。")
    assert notice_quality_error(msg, analysis_mode='ai') == 'missing_boundary'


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
