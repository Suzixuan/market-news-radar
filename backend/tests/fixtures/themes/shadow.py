"""TTE2 Shadow 测试夹具：把合成新闻写进**真实 schema** 的临时 market.db / state.sqlite。

不使用内存替身，而是走与生产同名的表与列，让观察层经由真实的
``database.list_all_news_items_for_alerts`` / ``read_state_snapshot`` 读取路径，
从而验证"读取、去重、检查点、恢复"这些 TTE2 特有行为的真实代码路径。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.models.news import NewsItem, canonical_url, normalized_title
from app.themes.input_bridge import ArticleProvenance  # noqa: F401  (类型提示用)

BASE_TIME = datetime(2026, 10, 1, 12, 0, 0, tzinfo=timezone.utc)

_NEWS_ITEMS_COLUMNS = (
    "id, provider, provider_id, source, title, normalized_title, url, "
    "published_at_utc, source_time_raw, related_symbols, category, raw_text, "
    "fetched_at_utc, source_updated_at_utc, provider_received_at_utc, "
    "persisted_at_utc, content_version, official_source, filing_type, accession_number"
)

_ARTICLE_STATE_COLUMNS = (
    "article_id, content_version, event_id, decision_action, first_observed_at_utc, "
    "last_observed_at_utc, evaluated_at_utc, evaluation_started_at_utc, "
    "evaluation_finished_at_utc, source_published_at_utc, persisted_at_utc, "
    "analysis_mode, rule_id, novelty_status, material_fact_keys"
)


@dataclass
class ShadowFixture:
    """临时 market.db + state.sqlite（真实 schema），带显式写入接口。"""

    root: Path
    market_db: Path
    state_db: Path
    checkpoint: Path

    def __post_init__(self) -> None:
        self._init_market()
        self._init_state()

    # --- 建库 -------------------------------------------------------------

    def _init_market(self) -> None:
        conn = sqlite3.connect(self.market_db)
        try:
            conn.executescript(
                """
                CREATE TABLE news_items (
                    id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    provider_id TEXT,
                    source TEXT NOT NULL,
                    title TEXT NOT NULL,
                    normalized_title TEXT NOT NULL,
                    url TEXT,
                    published_at_utc TEXT NOT NULL,
                    source_time_raw TEXT,
                    related_symbols TEXT NOT NULL DEFAULT '[]',
                    category TEXT,
                    raw_text TEXT,
                    fetched_at_utc TEXT NOT NULL,
                    source_updated_at_utc TEXT,
                    provider_received_at_utc TEXT,
                    persisted_at_utc TEXT,
                    content_version TEXT,
                    official_source INTEGER,
                    filing_type TEXT,
                    accession_number TEXT,
                    query_symbols TEXT NOT NULL DEFAULT '[]',
                    company_name_evidence TEXT,
                    provider_metadata TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE news_observations (
                    article_id TEXT PRIMARY KEY,
                    canonical_news_id TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    provider_article_id TEXT,
                    original_url TEXT,
                    published_at_utc TEXT NOT NULL,
                    first_seen_at_utc TEXT NOT NULL,
                    provider_received_at_utc TEXT,
                    query_symbols TEXT NOT NULL DEFAULT '[]',
                    official_source INTEGER,
                    provider_metadata TEXT NOT NULL DEFAULT '{}'
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def _init_state(self) -> None:
        conn = sqlite3.connect(self.state_db)
        try:
            conn.executescript(
                """
                CREATE TABLE article_state (
                    article_id TEXT PRIMARY KEY,
                    content_version TEXT,
                    event_id TEXT,
                    decision_action TEXT,
                    first_observed_at_utc TEXT,
                    last_observed_at_utc TEXT,
                    evaluated_at_utc TEXT,
                    evaluation_started_at_utc TEXT,
                    evaluation_finished_at_utc TEXT,
                    source_published_at_utc TEXT,
                    persisted_at_utc TEXT,
                    analysis_mode TEXT,
                    rule_id TEXT,
                    novelty_status TEXT,
                    material_fact_keys TEXT
                );
                CREATE TABLE event_state (
                    event_id TEXT PRIMARY KEY,
                    material_revision INTEGER,
                    primary_symbols TEXT,
                    related_symbols TEXT,
                    event_type TEXT,
                    fact_summary TEXT,
                    evidence_ids TEXT,
                    first_observed_at_utc TEXT,
                    updated_at_utc TEXT,
                    primary_article_id TEXT,
                    first_seen_provider TEXT,
                    all_providers TEXT,
                    article_ids TEXT,
                    source_status TEXT,
                    analysis_mode TEXT,
                    official_confirmation_at_utc TEXT,
                    latest_material_update_at_utc TEXT
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    # --- 写入 -------------------------------------------------------------

    def add_article(
        self,
        *,
        article_id: str,
        title: str,
        raw_text: str | None = None,
        provider: str = "finnhub",
        source: str = "Yahoo",
        published_at: datetime | None = None,
        symbols: list[str] | None = None,
        url: str | None = None,
        offset_hours: float = 0.0,
        version_bound: bool = True,
        official_source: bool | None = None,
        accession_number: str | None = None,
    ) -> NewsItem:
        """写入一条 news_items（+ 版本绑定的 article_state）。"""
        import json

        published = published_at or (BASE_TIME + timedelta(hours=float(offset_hours)))
        item = NewsItem(
            id=article_id,
            provider=provider,
            provider_id=article_id.split(":")[-1],
            source=source,
            title=title,
            normalized_title=normalized_title(title),
            url=url or f"https://example.invalid/{article_id.replace(':', '-')}",
            published_at_utc=published,
            related_symbols=list(symbols or []),
            raw_text=raw_text,
            fetched_at_utc=published,
            persisted_at_utc=published,
            official_source=official_source,
            accession_number=accession_number,
        )
        conn = sqlite3.connect(self.market_db)
        try:
            conn.execute(
                f"INSERT OR REPLACE INTO news_items ({_NEWS_ITEMS_COLUMNS})"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    item.id,
                    item.provider,
                    item.provider_id,
                    item.source,
                    item.title,
                    item.normalized_title,
                    item.url,
                    item.published_at_utc.isoformat(timespec="seconds"),
                    item.source_time_raw,
                    json.dumps(item.related_symbols),
                    item.category,
                    item.raw_text,
                    item.fetched_at_utc.isoformat(timespec="seconds"),
                    None,
                    None,
                    published.isoformat(timespec="seconds"),
                    item.content_version(),
                    1 if official_source else (0 if official_source is False else None),
                    item.filing_type,
                    item.accession_number,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        if version_bound:
            self.bind_version(item, moment=published)
        return item

    def bind_version(self, item: NewsItem, *, moment: datetime) -> None:
        """写一条与**当前内容版本**一致的 article_state（known_at 可用）。"""
        conn = sqlite3.connect(self.state_db)
        try:
            conn.execute(
                f"INSERT OR REPLACE INTO article_state ({_ARTICLE_STATE_COLUMNS})"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    item.id,
                    item.content_version(),
                    None,
                    "REVIEW_PENDING",
                    moment.isoformat(timespec="seconds"),
                    moment.isoformat(timespec="seconds"),
                    moment.isoformat(timespec="seconds"),
                    moment.isoformat(timespec="seconds"),
                    moment.isoformat(timespec="seconds"),
                    item.published_at_utc.isoformat(timespec="seconds"),
                    moment.isoformat(timespec="seconds"),
                    "none",
                    None,
                    "not_applicable",
                    "[]",
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def bind_stale_version(self, item: NewsItem, *, moment: datetime) -> None:
        """写一条 content_version **不匹配**的 article_state（应被隔离）。"""
        conn = sqlite3.connect(self.state_db)
        try:
            conn.execute(
                f"INSERT OR REPLACE INTO article_state ({_ARTICLE_STATE_COLUMNS})"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    item.id,
                    "stale-version-digest",
                    None,
                    "REVIEW_PENDING",
                    moment.isoformat(timespec="seconds"),
                    moment.isoformat(timespec="seconds"),
                    moment.isoformat(timespec="seconds"),
                    moment.isoformat(timespec="seconds"),
                    moment.isoformat(timespec="seconds"),
                    item.published_at_utc.isoformat(timespec="seconds"),
                    moment.isoformat(timespec="seconds"),
                    "none",
                    None,
                    "not_applicable",
                    "[]",
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def delete_article_state(self, article_id: str) -> None:
        conn = sqlite3.connect(self.state_db)
        try:
            conn.execute("DELETE FROM article_state WHERE article_id = ?", (article_id,))
            conn.commit()
        finally:
            conn.close()

    def hash_market(self) -> str:
        return _sha256(self.market_db)

    def hash_state(self) -> str:
        return _sha256(self.state_db)


def _sha256(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()
