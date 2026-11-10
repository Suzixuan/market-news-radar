"""最小合成新闻 fixtures（Phase 3–5 离线验收）。

场景固定以 symbol=LITE 为中心，覆盖：direct / indirect / macro / trading /
empty / dup。发布时间基于注入 now（保证在 lookback 窗口内），跨进程确定性。
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

from app.models.news import NewsItem
from app.services.market_keywords import (  # noqa: F401  # 确保关键词同源
    MACRO_MARKERS_EN,
    MACRO_MARKERS_ZH,
    TRADING_MARKERS_EN,
    TRADING_MARKERS_ZH,
)


def _norm(title: str) -> str:
    return " ".join(
        t for t in re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", title.lower()).split() if len(t) > 1
    )


def _stable(provider: str, title: str, published: datetime) -> str:
    return "sha256:" + hashlib.sha256(
        f"{provider}|{_norm(title)}|{published.isoformat()}".encode("utf-8")
    ).hexdigest()


def _mk(
    *,
    provider: str,
    source: str,
    title: str,
    published: datetime,
    fetched: datetime,
    related: list[str] | None = None,
    raw_text: str | None = None,
    category: str | None = None,
    url: str | None = None,
    provider_id: str | None = None,
) -> NewsItem:
    return NewsItem(
        id=f"{provider}:{provider_id or ''}" if provider_id else _stable(provider, title, published),
        provider=provider,
        provider_id=provider_id,
        source=source,
        title=title,
        normalized_title=_norm(title),
        url=url,
        published_at_utc=published,
        related_symbols=[s.upper() for s in (related or [])],
        category=category,
        raw_text=raw_text,
        fetched_at_utc=fetched,
    )


def _now_based(base: datetime) -> datetime:
    """带 UTC 时区的 now（fixtures 统一锚点）。"""
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return base.astimezone(timezone.utc)


def build_search_items(
    scenario: str,
    *,
    query: str,
    fetched_at_utc: datetime,
    symbol: str = "LITE",
) -> list[NewsItem]:
    """Mock NewsProvider 的确定性搜索数据。query 大小写不敏感。"""
    q = (query or "").strip().upper()
    now = _now_based(fetched_at_utc)
    t_minus = lambda m: now - timedelta(minutes=m)  # noqa: E731

    if scenario == "direct" and q in (symbol, "LUMENTUM", "LUMENTUM HOLDINGS"):
        return [
            _mk(
                provider="moomoo",
                source="PR Newswire",
                title=f"{symbol} Reports Fourth Quarter and Full Year Earnings Results",
                published=t_minus(3),
                fetched=now,
                related=[symbol],
                raw_text="Revenue growth and gross margin expansion drove results. Full year outlook reaffirmed.",
                category="EARNINGS",
                url="https://example.invalid/direct-earnings",
                provider_id="direct-1",
            )
        ]
    if scenario == "indirect" and q in ("GLW", "COHR", "AAOI"):
        party = "GLW" if q == "GLW" else q
        return [
            _mk(
                provider="moomoo",
                source="Reuters",
                title="Verizon and Corning announce multi-year fiber agreement",
                published=t_minus(6),
                fetched=now,
                related=[party],
                raw_text="Corning will supply optical fiber and cable under a large multi-year agreement with Verizon.",
                category="CONTRACT",
                url="https://example.invalid/indirect-contract",
                provider_id=f"indirect-{q}",
            )
        ]
    if scenario == "trading" and q == symbol:
        return [
            _mk(
                provider="moomoo",
                source="Benzinga",
                title=f"{symbol} options activity suggests a potential gamma squeeze",
                published=t_minus(4),
                fetched=now,
                related=[symbol],
                raw_text="Heavy call volume and elevated short interest noted; no company announcement.",
                category="OPTIONS",
                url="https://example.invalid/trading-squeeze",
                provider_id="trading-1",
            )
        ]
    if scenario == "dup" and q == symbol:
        base_title = f"{symbol} Reports Fourth Quarter and Full Year Earnings Results"
        return [
            _mk(
                provider="moomoo",
                source="Reuters",
                title=base_title,
                published=t_minus(5),
                fetched=now,
                related=[symbol],
                raw_text="Revenue growth drove results.",
                category="EARNINGS",
                url="https://example.invalid/dup-reuters",
                provider_id="dup-reuters",
            ),
            _mk(
                provider="moomoo",
                source="Moomoo",
                title=f"{base_title} (Update)",
                published=t_minus(5),
                fetched=now,
                related=[symbol],
                raw_text="Revenue growth drove results.",
                category="EARNINGS",
                url="https://example.invalid/dup-moomoo",
                provider_id="dup-moomoo",
            ),
            _mk(
                provider="moomoo",
                source="Benzinga",
                title=f"{base_title} – Quick Summary",
                published=t_minus(4),
                fetched=now,
                related=[symbol],
                raw_text="Revenue growth drove results.",
                category="EARNINGS",
                url="https://example.invalid/dup-benzinga?utm_source=rss",
                provider_id="dup-benzinga",
            ),
        ]
    return []


def build_flash_items(
    scenario: str,
    *,
    fetched_at_utc: datetime,
    now_override: datetime | None = None,
    macro_offset_minutes: int = 2,
) -> list[NewsItem]:
    """Mock FlashNewsProvider 的确定性快讯数据。"""
    now = _now_based(now_override or fetched_at_utc)
    if scenario not in ("macro",):
        return []
    return [
        _mk(
            provider="wallstreetcn",
            source="华尔街见闻",
            title="Fed minutes point to patience on rate cuts as CPI cools",
            published=now - timedelta(minutes=macro_offset_minutes),
            fetched=now,
            related=[],
            raw_text="多位委员认为在通胀回落前应保持耐心，利率路径仍取决于数据。",
            category="宏观",
            url="https://wallstreetcn.com/live/1001",
        )
    ]
