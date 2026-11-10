"""催化/事件/交易/宏观关键词（Phase 5 规则用，中英各一组）。

词边界语义：
- ASCII 关键词用 token 集合/连续短语做确定性完整匹配（不做裸子串），
  因此 `fed` 不匹配 `FedEx`、`option` 不匹配 `adoption`、`oil` 不匹配长词。
- 公司全名/多词 alias 与含空格关键词按 token 短语（连续窗口）匹配。
- 中文关键词保留子串匹配（CJK 无词边界问题）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable

COMPANY_EVENT_WORDS_EN = (
    "earnings", "fiscal", "guidance", "outlook", "contract", "agreement",
    "acquisition", "merger", "fda", "approval", "buyback", "repurchase",
    "financing", "offering", "ceo", "executive", "q1", "q2", "q3", "q4",
    "revenue", "results",
)
COMPANY_EVENT_WORDS_ZH = (
    "财报", "指引", "合同", "并购", "收购", "回购", "融资", "管理层", "业绩",
)

TRADING_MARKERS_EN = (
    "short squeeze", "squeeze", "options", "option", "gamma", "breakout",
    "rotation", "short interest", "call volume", "put volume",
)
TRADING_MARKERS_ZH = ("逼空", "轧空", "期权", "伽马", "突破", "轮动", "空头持仓")

MACRO_MARKERS_EN = (
    "federal reserve", "fed", "interest rate", "rate cut", "rate hike",
    "cpi", "inflation", "us dollar", "dollar index", "oil", "crude",
    "bitcoin", "btc", "tariff", "export controls", "treasury", "pce", "payrolls",
)
MACRO_MARKERS_ZH = ("美联储", "利率", "通胀", "美元", "油价", "原油", "比特币", "关税", "出口管制", "非农")

_ASCII_RE = re.compile(r"[^0-9a-z]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def is_ascii_phrase(text: str) -> bool:
    return bool(text) and _CJK_RE.search(text) is None


def token_list(text: str) -> list[str]:
    """小写 ASCII token 列表（保序，用于短语连续窗口）。"""
    return [t for t in _ASCII_RE.split((text or "").lower()) if t]


def tokens(text: str | None) -> set[str]:
    return set(token_list(text or ""))


def has_ascii_word(text: str, word: str) -> bool:
    return word.lower() in tokens(text)


def has_ascii_phrase(text: str, phrase: str) -> bool:
    words = [w for w in _ASCII_RE.split(phrase.lower()) if w]
    if not words:
        return False
    tl = token_list(text)
    if len(words) == 1:
        return words[0] in tl
    width = len(words)
    for i in range(len(tl) - width + 1):
        if tl[i : i + width] == words:
            return True
    return False


def keyword_in(text: str, phrase: str) -> bool:
    """英文短语按 token 边界；中文按子串（大小写不敏感仅用于 ASCII）。"""
    if is_ascii_phrase(phrase):
        return has_ascii_phrase(text, phrase)
    return phrase.lower() in (text or "").lower()


def match_any(text: str, phrases: Iterable[str]) -> bool:
    for phrase in phrases:
        if keyword_in(text, phrase):
            return True
    return False


def match_any_cjk(text: str, cjk_words: Iterable[str]) -> bool:
    """CJK 子串匹配；纯 ASCII 条目一律跳过（ASCII 只能走词边界路径）。"""
    lowered = (text or "").lower()
    for word in cjk_words:
        if not word or _CJK_RE.search(word) is None:
            continue  # 防御：ASCII 词永不进入裸子串路径
        if word in lowered:
            return True
    return False


def has_company_event_word(*texts: str | None) -> bool:
    for text in texts:
        if not text:
            continue
        if match_any_cjk(text, COMPANY_EVENT_WORDS_ZH):
            return True
        if any(keyword_in(text, w) for w in COMPANY_EVENT_WORDS_EN if is_ascii_phrase(w)):
            return True
    return False


def has_trading_marker(*texts: str | None) -> bool:
    for text in texts:
        if not text:
            continue
        if match_any_cjk(text, TRADING_MARKERS_ZH):
            return True
        if match_any(text, TRADING_MARKERS_EN):
            return True
    return False


def has_macro_marker(*texts: str | None) -> bool:
    for text in texts:
        if not text:
            continue
        if match_any_cjk(text, MACRO_MARKERS_ZH):
            return True
        if match_any(text, MACRO_MARKERS_EN):
            return True
    return False
