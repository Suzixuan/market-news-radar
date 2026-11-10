"""新闻相关性排序（Phase 5）。

内部 relevance 分数只用于稳定排序，绝不暴露到 API/UI（不显示伪精确分数）。
排序键：relevance 降序 → published_at 升序 → provider → id（保证重复运行一致）。
"""

from __future__ import annotations

from app.models.news import NewsItem
from app.services.market_keywords import has_company_event_word

# 来源质量（越高越可靠；仅内部使用）
_SOURCE_QUALITY = {
    "reuters": 5,
    "benzinga": 4,
    "pr newswire": 4,
    "businesswire": 4,
    "moomoo": 2,
    "华尔街见闻": 3,
}


def relevance(item: NewsItem, symbol: str, aliases: list[str]) -> int:
    """内部相关性分：ticker/公司/related/事件词/来源/时效加权。"""
    score = 0
    symbol_upper = symbol.upper()
    title_lower = item.title.lower()
    raw_lower = (item.raw_text or "").lower()
    haystack = f"{title_lower} {raw_lower}"

    if symbol_upper in (s.upper() for s in item.related_symbols) or symbol_upper in haystack:
        score += 6
    for alias in aliases:
        if alias and alias.lower() in haystack:
            score += 5
            break
    if item.related_symbols:
        score += 2
    if has_company_event_word(item.title, item.raw_text):
        score += 3
    if item.source:
        lowered = item.source.lower()
        for source, quality in _SOURCE_QUALITY.items():
            if source.lower() in lowered or lowered in source.lower():
                score += quality
                break
    return score


def sort_items(items: list[NewsItem], symbol: str, aliases: list[str]) -> list[NewsItem]:
    """稳定排序：relevance 降序 → 时间升序 → provider → id。"""
    return sorted(
        items,
        key=lambda it: (
            -relevance(it, symbol, aliases),
            it.published_at_utc,
            it.provider,
            it.id,
        ),
    )
