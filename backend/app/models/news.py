"""NewsItem（PM 冻结契约，Phase 3–5）。

归一化规则：
- 稳定 ID：provider+provider_id → canonical URL → SHA-256(provider+normalized_title+published_at)；
  禁止 Python hash()（跨进程不稳定）。
- 美股来源 publish_time 按 America/New_York naive 时间转 UTC；华尔街见闻带时区按其真实时区。
- 无标题或无法得到可靠发布时间 → 丢弃并 warning，绝不拿当前时间冒充来源时间。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

logger = logging.getLogger("mnr.models.news")

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "gclsrc", "mc_cid", "mc_eid", "ref", "ref_src",
}
TEMPLATE_WORDS = {
    "reuters", "benzinga", "pr", "newswire", "businesswire", "marketwatch",
    "bloomberg", "cnbc", "yahoo", "finance", "seeking", "alpha", "update",
    "updated", "breaking", "breakingnews", "news", "press", "release", "report",
}
_NON_WORD = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")
_WS_PUB_FORMATS = (
    "%Y-%m-%d %H:%M:%S %z",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%d %H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%S.%f%z",
    "%Y-%m-%d %H:%M:%S",
)


class NewsItem(BaseModel):
    """一行已归一化的新闻。"""

    model_config = ConfigDict(extra="ignore")

    id: str
    provider: str
    provider_id: Optional[str] = None
    source: str
    title: str
    normalized_title: str
    url: Optional[str] = None
    published_at_utc: datetime
    source_time_raw: Optional[str] = None
    source_updated_at_utc: Optional[datetime] = None
    provider_received_at_utc: Optional[datetime] = None
    related_symbols: list[str] = list()
    query_symbols: list[str] = Field(default_factory=list)
    company_name_evidence: Optional[str] = None
    official_source: Optional[bool] = None
    filing_type: Optional[str] = None
    accession_number: Optional[str] = None
    provider_metadata: dict[str, Any] = Field(default_factory=dict)
    category: Optional[str] = None
    raw_text: Optional[str] = None
    fetched_at_utc: datetime
    persisted_at_utc: Optional[datetime] = None

    @field_validator("title")
    @classmethod
    def _clean_title(cls, value: str) -> str:
        cleaned = str(value).strip()
        if not cleaned:
            raise ValueError("title 不得为空")
        return cleaned[:500]

    @field_validator("source")
    @classmethod
    def _clean_source(cls, value: str) -> str:
        cleaned = str(value or "unknown").strip()[:200]
        return cleaned or "unknown"

    @field_validator("url")
    @classmethod
    def _clean_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        text = str(value).strip()
        return text[:2048] or None

    @field_validator("raw_text")
    @classmethod
    def _clean_raw(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return str(value).strip()[:2000] or None

    @field_validator("related_symbols", "query_symbols", mode="after")
    @classmethod
    def _dedupe_symbols(cls, value: list[str]) -> list[str]:
        seen: list[str] = []
        for item in value:
            symbol = str(item).strip().upper()
            if symbol and symbol not in seen:
                seen.append(symbol)
        return seen

    @field_validator(
        "published_at_utc",
        "source_updated_at_utc",
        "provider_received_at_utc",
        "fetched_at_utc",
        "persisted_at_utc",
        mode="after",
    )
    @classmethod
    def _require_timezone_aware_utc(
        cls, value: Optional[datetime]
    ) -> Optional[datetime]:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("news timestamps must be timezone-aware")
        return value.astimezone(timezone.utc)

    def as_json(self) -> dict:
        return self.model_dump(mode="json")

    def content_version(self) -> str:
        """Stable digest of factual content; transport timestamps do not create revisions."""
        payload = {
            "title": self.title,
            "raw_text": self.raw_text,
            "url": canonical_url(self.url),
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------- 归一化助手（纯函数，供去重/ID 使用） ----------


def clean_title(title: Any) -> str | None:
    if title is None:
        return None
    text = str(title).strip()
    return text[:500] or None


def canonical_url(url: Any) -> str | None:
    """去 fragment 与跟踪参数后的规范 URL；非法/非 http(s) 返回 None。"""
    if url is None:
        return None
    try:
        parsed = urllib.parse.urlsplit(str(url).strip())
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.hostname == 'gu.qq.com' and parsed.path == '/resources/shy/news/detail-v2/index.html':
        route = urllib.parse.urlsplit(parsed.fragment)
        ids = urllib.parse.parse_qs(route.query).get('id', [])
        if route.path == '/index' and len(ids) == 1 and re.fullmatch(r'[A-Za-z0-9_-]{1,100}', ids[0]):
            return urllib.parse.urlunsplit((parsed.scheme.lower(),parsed.netloc.lower(),parsed.path,'',
                                           '/index?id='+ids[0]))
    query = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS
    ]
    return urllib.parse.urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, urllib.parse.urlencode(query), "")
    )


def normalized_title(title: Any) -> str:
    """仅用于去重的小写、去 ticker/标点/模板词文本，不展示。"""
    text = str(title or "").lower()
    tokens = [t for t in _NON_WORD.split(text) if t and len(t) > 1 and t not in TEMPLATE_WORDS]
    return " ".join(tokens)


def stable_news_id(
    provider: str,
    *,
    provider_id: str | None = None,
    url: str | None = None,
    title: str | None = None,
    published_at_utc: datetime | None = None,
) -> str:
    """确定性稳定 ID；跨进程一致。"""
    if provider_id:
        digest = provider_id
    else:
        canon = canonical_url(url)
        if canon:
            digest = f"url:{canon}"
        else:
            base = f"{provider}|{normalized_title(title)}|{published_at_utc.isoformat() if published_at_utc else ''}"
            digest = "sha256:" + hashlib.sha256(base.encode("utf-8")).hexdigest()
    return f"{provider}:{digest}"


def parse_moomoo_publish_time(value: Any) -> datetime | None:
    """Moomoo publish_time（naive NY）转 UTC；解析失败/无日期返回 None。"""
    from app.core.time import parse_ny_naive

    if value is None:
        return None
    return parse_ny_naive(str(value))


def parse_wallstreetcn_time(value: Any) -> datetime | None:
    """华尔街见闻带时区时间 → UTC；无时区按 Asia/Shanghai？不确定则不猜→UTC naive。

    见闻页面时间通常含时区或为北京时间。带时区优先按其真实时区；
    无时区（未知）时不猜，返回 None 交给调用方丢弃，避免用本地墙钟冒充。
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    lowered = text.lower()
    if "z" in lowered.replace(" ", ""):
        text = lowered.replace("z", "+00:00") if text.rstrip().endswith(("z", "Z")) else text
    for fmt in _WS_PUB_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if parsed.tzinfo is not None:
            return parsed.astimezone(timezone.utc)
        return None  # 无时区不猜
    # 纯时间戳不支持；不猜
    return None


# ---------- provider 行 → NewsItem ----------


def news_item_from_moomoo_row(
    row: dict[str, Any],
    *,
    fetched_at_utc: datetime,
) -> NewsItem | None:
    """把官方 Search News DataFrame 行规整为 NewsItem；坏行返回 None（丢弃+warning）。"""
    title = clean_title(row.get("title"))
    if not title:
        logger.warning("moomoo news row missing title, drop")
        return None
    raw_date = str(row.get("publish_time") or "").strip()
    date_only = bool(re.fullmatch(r"\d{4}/\d{1,2}/\d{1,2}", raw_date))
    published = parse_moomoo_publish_time(raw_date)
    if published is None and date_only:
        try:
            # Storage/sort anchor only; not an asserted publication instant.
            published = datetime.strptime(raw_date, "%Y/%m/%d").replace(tzinfo=timezone.utc)
        except ValueError:
            date_only = False
    if published is None:
        logger.warning("moomoo news row unreliable publish_time, drop: %s", title[:60])
        return None
    provider_id_raw = row.get("provider_id") if isinstance(row.get("provider_id"), str) else None
    url_raw = row.get("url")
    provider_id = str(provider_id_raw).strip() if provider_id_raw else None
    related = row.get("related_securities") or []
    if isinstance(related, str):
        related = [related]
    related = [str(s).split(".")[-1].strip() for s in related]
    raw_text = str(row.get("summary") or "").strip() or None
    normalized = normalized_title(title)
    return NewsItem(
        id=stable_news_id("moomoo", provider_id=provider_id, url=str(url_raw) if url_raw else None,
                          title=title, published_at_utc=published),
        provider="moomoo",
        provider_id=provider_id,
        source=str(row.get("source") or "moomoo").strip()[:200],
        title=title,
        normalized_title=normalized,
        url=str(url_raw).strip()[:2048] if url_raw else None,
        published_at_utc=published,
        source_time_raw=str(row.get("publish_time")).strip() if row.get("publish_time") is not None else None,
        related_symbols=related,
        category=str(row.get("news_sub_type") or None).strip() or None,
        raw_text=raw_text,
        provider_metadata={
            "publish_time": row.get("publish_time"),
            **({"published_time_precision": "date", "published_time_basis": "date_sort_anchor_not_publication_instant",
                "source_timezone": "unknown"} if date_only else {}),
            "news_sub_type": row.get("news_sub_type"),
            "related_securities": related,
        },
        fetched_at_utc=fetched_at_utc,
    )


def news_item_from_flash(
    *,
    provider: str,
    source: str,
    title: Any,
    url: Any,
    published_at: datetime | None,
    related_symbols: list[str] | None = None,
    category: str | None = None,
    raw_text: Any = None,
    fetched_at_utc: datetime,
) -> NewsItem | None:
    """把快讯行（mock / wallstreetcn 统一后）规整为 NewsItem；坏行 None。"""
    clean = clean_title(title)
    if not clean:
        logger.warning("%s flash row missing title, drop", provider)
        return None
    if published_at is None or published_at.tzinfo is None:
        logger.warning("%s flash row unreliable published_at, drop: %s", provider, clean[:60])
        return None
    published = published_at.astimezone(timezone.utc)
    text = raw_text
    normalized = normalized_title(clean)
    return NewsItem(
        id=stable_news_id(provider, url=str(url) if url else None,
                          title=clean, published_at_utc=published),
        provider=provider,
        provider_id=None,
        source=source,
        title=clean,
        normalized_title=normalized,
        url=str(url).strip()[:2048] if url else None,
        published_at_utc=published,
        source_time_raw=None,
        related_symbols=related_symbols or [],
        category=category,
        raw_text=str(text).strip()[:2000] if text else None,
        fetched_at_utc=fetched_at_utc,
    )


# ---------- M8.1：Alpaca / Finnhub 时间与行映射（additive，复用同一 NewsItem） ----------


def parse_rfc3339_utc(value: Any) -> datetime | None:
    """RFC3339/ISO-8601（含 `Z` 或偏移）→ UTC；无时区/非法一律 None（不猜）。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(("z", "Z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None  # 无时区证据：宁可不入库，也不用本机墙钟冒充
    return parsed.astimezone(timezone.utc)


def parse_unix_seconds(value: Any) -> datetime | None:
    """Unix 秒（int/float/数字字符串）→ UTC；非法/非正一律 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = [p.strip() for p in value.split(",")]
    elif isinstance(value, (list, tuple, set)):
        parts = [str(p).strip() for p in value]
    else:
        return []
    out: list[str] = []
    for part in parts:
        upper = part.upper()
        if upper and upper not in out:
            out.append(upper)
    return out


def merge_news_relations(existing: NewsItem, incoming: NewsItem) -> NewsItem:
    """保留既有真实字段，只把相同 identity 的 ticker relation 做稳定 union。"""
    related = sorted(
        {
            symbol
            for raw in [*existing.related_symbols, *incoming.related_symbols]
            if (symbol := str(raw).strip().upper())
        }
    )
    query_symbols = sorted(set(existing.query_symbols) | set(incoming.query_symbols))
    return existing.model_copy(update={
        "related_symbols": related,
        "query_symbols": query_symbols,
    })


def news_item_from_alpaca_article(
    row: dict[str, Any],
    *,
    fetched_at_utc: datetime,
) -> NewsItem | None:
    """Alpaca News 文章 → NewsItem；缺标题/缺可靠时间/缺 id 的坏行返回 None。

    只映射 `PROVIDER_DATA_CONTRACT.md` §1 列出的字段：`content` 不落库（避免把正文
    当作摘要展示），`updated_at`/`author`/`images` 不映射。
    """
    if not isinstance(row, dict):
        return None
    title = clean_title(row.get("headline"))
    if not title:
        logger.warning("alpaca article missing headline, drop")
        return None
    published = parse_rfc3339_utc(row.get("created_at"))
    if published is None:
        logger.warning("alpaca article unreliable created_at, drop: %s", title[:60])
        return None
    raw_id = row.get("id")
    provider_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
    url = row.get("url")
    source_raw = row.get("source")
    source = str(source_raw).strip() if source_raw is not None else ""
    summary = row.get("summary")
    source_updated = parse_rfc3339_utc(row.get("updated_at"))
    return NewsItem(
        id=stable_news_id(
            "alpaca",
            provider_id=provider_id,
            url=str(url) if url else None,
            title=title,
            published_at_utc=published,
        ),
        provider="alpaca",
        provider_id=provider_id,
        source=source or "unknown",
        title=title,
        normalized_title=normalized_title(title),
        url=str(url).strip()[:2048] if url else None,
        published_at_utc=published,
        source_time_raw=str(row.get("created_at")).strip(),
        source_updated_at_utc=source_updated,
        related_symbols=_as_str_list(row.get("symbols")),
        category=None,
        raw_text=str(summary).strip()[:2000] if summary else None,
        provider_metadata={
            "author": row.get("author"),
            "updated_at": row.get("updated_at"),
            "symbols": _as_str_list(row.get("symbols")),
        },
        fetched_at_utc=fetched_at_utc,
    )


def news_item_from_finnhub_company_news(
    row: dict[str, Any],
    *,
    query_symbol: str,
    fetched_at_utc: datetime,
) -> NewsItem | None:
    """Finnhub Company News 行 → NewsItem；坏行返回 None。

    - `datetime` 为 Unix 秒；缺失/非法即丢弃（不猜时间）。
    - `id` 缺失时使用既有 `stable_news_id`（canonical url → 标题+时间哈希），不另造去重体系。
    - `related` 只保留 Provider 明示标签；查询 symbol 单独保留为上下文。
    """
    if not isinstance(row, dict):
        return None
    title = clean_title(row.get("headline"))
    if not title:
        logger.warning("finnhub company-news row missing headline, drop")
        return None
    published = parse_unix_seconds(row.get("datetime"))
    if published is None:
        logger.warning("finnhub company-news row unreliable datetime, drop: %s", title[:60])
        return None
    raw_id = row.get("id")
    provider_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else None
    url = row.get("url")
    source_raw = row.get("source")
    source = str(source_raw).strip() if source_raw is not None else ""
    related = _as_str_list(row.get("related"))
    summary = row.get("summary")
    category = row.get("category")
    return NewsItem(
        id=stable_news_id(
            "finnhub",
            provider_id=provider_id,
            url=str(url) if url else None,
            title=title,
            published_at_utc=published,
        ),
        provider="finnhub",
        provider_id=provider_id,
        source=source or "unknown",
        title=title,
        normalized_title=normalized_title(title),
        url=str(url).strip()[:2048] if url else None,
        published_at_utc=published,
        source_time_raw=str(row.get("datetime")).strip(),
        related_symbols=related,
        query_symbols=_as_str_list(query_symbol),
        category=str(category).strip()[:200] if category else None,
        raw_text=str(summary).strip()[:2000] if summary else None,
        provider_metadata={
            "category": category,
            "related": _as_str_list(row.get("related")),
        },
        fetched_at_utc=fetched_at_utc,
    )
