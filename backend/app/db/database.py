"""SQLite 初始化与幂等迁移（计划书 §24/§30 db/database.py）。

- Phase 0 基础：app_meta 元信息表。
- M1（Phase 1/2）引入 move_events 业务表。
- 迁移采用轻量、幂等的方式：schema_migrations 记录已应用版本，
  未应用的迁移按序在事务中执行，重复执行不会重复建表或报错。
- 所有持久化时间统一 UTC ISO-8601（见 core.time）。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app.core.time import utc_now_iso
from app.models.event import MoveEvent

SCHEMA_VERSION = 7

_INIT_SQL = """
CREATE TABLE IF NOT EXISTS app_meta (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version      INTEGER PRIMARY KEY,
    applied_at   TEXT NOT NULL
);
"""

# 有序迁移列表：version -> DDL/DML（幂等或只在首次应用）
MIGRATIONS: dict[int, str] = {
    2: """
CREATE TABLE IF NOT EXISTS move_events (
    id                TEXT PRIMARY KEY,
    symbol            TEXT NOT NULL,
    detected_at_utc   TEXT NOT NULL,
    price             REAL NOT NULL,
    direction         TEXT NOT NULL CHECK (direction IN ('UP','DOWN')),
    move_type         TEXT NOT NULL CHECK (move_type IN ('RAPID','DAILY','GAP')),
    change_1m_pct     REAL,
    change_5m_pct     REAL,
    change_15m_pct    REAL,
    change_day_pct    REAL,
    gap_pct           REAL,
    triggered_rules   TEXT NOT NULL DEFAULT '[]',
    created_at_utc    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_move_events_detected_at
    ON move_events (detected_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_move_events_symbol
    ON move_events (symbol);
""",
    3: """
CREATE TABLE IF NOT EXISTS news_items (
    id                TEXT PRIMARY KEY,
    provider          TEXT NOT NULL,
    provider_id       TEXT,
    source            TEXT NOT NULL,
    title             TEXT NOT NULL,
    normalized_title  TEXT NOT NULL,
    url               TEXT,
    published_at_utc  TEXT NOT NULL,
    source_time_raw   TEXT,
    related_symbols   TEXT NOT NULL DEFAULT '[]',
    category          TEXT,
    raw_text          TEXT,
    fetched_at_utc    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_news_items_published
    ON news_items (published_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_news_items_symbols
    ON news_items (related_symbols);

CREATE TABLE IF NOT EXISTS market_events (
    id               TEXT PRIMARY KEY,
    move_event_id    TEXT NOT NULL UNIQUE,
    symbol           TEXT NOT NULL,
    direction        TEXT NOT NULL CHECK (direction IN ('UP','DOWN')),
    catalyst_type    TEXT NOT NULL CHECK (catalyst_type IN ('DIRECT','INDIRECT','MACRO','TRADING','UNKNOWN')),
    headline         TEXT NOT NULL,
    explanation      TEXT NOT NULL,
    evidence         TEXT NOT NULL DEFAULT '[]',
    created_at_utc   TEXT NOT NULL,
    updated_at_utc   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_market_events_created
    ON market_events (created_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_market_events_symbol
    ON market_events (symbol);
""",
    # M7：Incident / CatalystEvent —— 完全 additive；旧表（move_events / news_items /
    # market_events）与旧 API 全部保留，作为兼容与回滚路径；不做猜测式全量回填。
    4: """
CREATE TABLE IF NOT EXISTS incidents (
    id                    TEXT PRIMARY KEY,
    symbol                TEXT NOT NULL,
    direction             TEXT NOT NULL CHECK (direction IN ('UP','DOWN')),
    first_detected_at_utc TEXT NOT NULL,
    last_detected_at_utc  TEXT NOT NULL,
    latest_price          REAL NOT NULL,
    latest_change_pct     REAL,
    trigger_count         INTEGER NOT NULL DEFAULT 0,
    trigger_types         TEXT NOT NULL DEFAULT '[]',
    lifecycle_status      TEXT NOT NULL CHECK (lifecycle_status IN ('ACTIVE','CLOSED')),
    investigation_status  TEXT NOT NULL CHECK (
        investigation_status IN ('INVESTIGATING','NO_CATALYST','CATALYST_FOUND')
    ),
    catalyst_event_id     TEXT,
    created_at_utc        TEXT NOT NULL,
    updated_at_utc        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_incidents_last_detected
    ON incidents (last_detected_at_utc DESC);
CREATE INDEX IF NOT EXISTS idx_incidents_symbol_status
    ON incidents (symbol, lifecycle_status);
CREATE INDEX IF NOT EXISTS idx_incidents_catalyst
    ON incidents (catalyst_event_id);

CREATE TABLE IF NOT EXISTS incident_move_events (
    incident_id    TEXT NOT NULL,
    move_event_id  TEXT NOT NULL UNIQUE,
    created_at_utc TEXT NOT NULL,
    PRIMARY KEY (incident_id, move_event_id)
);
CREATE INDEX IF NOT EXISTS idx_incident_move_events_incident
    ON incident_move_events (incident_id);

CREATE TABLE IF NOT EXISTS catalyst_events (
    id               TEXT PRIMARY KEY,
    headline         TEXT NOT NULL,
    summary          TEXT NOT NULL,
    event_type       TEXT NOT NULL CHECK (
        event_type IN ('DIRECT','INDIRECT','MACRO','TRADING')
    ),
    published_at_utc TEXT NOT NULL,
    created_at_utc   TEXT NOT NULL,
    updated_at_utc   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_catalyst_events_published
    ON catalyst_events (published_at_utc DESC);

CREATE TABLE IF NOT EXISTS catalyst_event_news (
    catalyst_event_id TEXT NOT NULL,
    news_item_id      TEXT NOT NULL,
    created_at_utc    TEXT NOT NULL,
    PRIMARY KEY (catalyst_event_id, news_item_id)
);
CREATE INDEX IF NOT EXISTS idx_catalyst_event_news_news
    ON catalyst_event_news (news_item_id);

CREATE TABLE IF NOT EXISTS catalyst_event_symbols (
    catalyst_event_id TEXT NOT NULL,
    symbol            TEXT NOT NULL,
    created_at_utc    TEXT NOT NULL,
    PRIMARY KEY (catalyst_event_id, symbol)
);
CREATE INDEX IF NOT EXISTS idx_catalyst_event_symbols_symbol
    ON catalyst_event_symbols (symbol);
""",
    # M7 数据口径澄清（additive）：catalyst_event_symbols 保存“关联当时”的影响快照，
    # 后续行情/Incident 更新不得改变它；源值为空则保持 NULL（禁止猜测、禁止用当前时间兜底）。
    5: """
ALTER TABLE catalyst_event_symbols ADD COLUMN impact_change_pct REAL;
ALTER TABLE catalyst_event_symbols ADD COLUMN impact_observed_at_utc TEXT;
""",
    # TG-R1：保留文章修订与分段时间；旧行保持 NULL，不猜历史时间。
    6: """
ALTER TABLE news_items ADD COLUMN source_updated_at_utc TEXT;
ALTER TABLE news_items ADD COLUMN provider_received_at_utc TEXT;
ALTER TABLE news_items ADD COLUMN persisted_at_utc TEXT;
ALTER TABLE news_items ADD COLUMN content_version TEXT;
""",
    # Multi-source additive evidence; old news rows remain unchanged/NULL.
    7: """
ALTER TABLE news_items ADD COLUMN query_symbols TEXT;
ALTER TABLE news_items ADD COLUMN company_name_evidence TEXT;
ALTER TABLE news_items ADD COLUMN official_source INTEGER;
ALTER TABLE news_items ADD COLUMN filing_type TEXT;
ALTER TABLE news_items ADD COLUMN accession_number TEXT;
ALTER TABLE news_items ADD COLUMN provider_metadata TEXT;
CREATE TABLE IF NOT EXISTS news_observations (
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
CREATE INDEX IF NOT EXISTS idx_news_observations_canonical
    ON news_observations(canonical_news_id);
CREATE INDEX IF NOT EXISTS idx_news_observations_provider
    ON news_observations(provider, first_seen_at_utc);
""",
}


def ensure_db_dir(db_path: Path) -> None:
    """数据库所在目录不存在时创建（计划书：目录不存在可创建）。"""
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)


def connect(db_path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    """打开 SQLite 连接（自动创建父目录，按行返回结果）。

    ``read_only=True``（TTE 只读输入用，additive）：
    - 使用 ``file:<path>?mode=ro`` URI 并设置 ``PRAGMA query_only=ON``；
    - **不**创建父目录、**不**创建数据库文件、**不**初始化/迁移；
    - 路径不存在时由 SQLite 直接抛错（不会留下空库）。
    默认 ``read_only=False`` 保持原有行为逐字节不变。
    """
    db_path = Path(db_path)
    if read_only:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return conn
    ensure_db_dir(db_path)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Path) -> None:
    """初始化数据库并应用全部待执行迁移（幂等）。"""
    db_path = Path(db_path)
    ensure_db_dir(db_path)
    conn = connect(db_path)
    try:
        conn.executescript(_INIT_SQL)
        applied = _applied_versions(conn)
        now = utc_now_iso()
        for version in sorted(MIGRATIONS):
            if version in applied:
                continue
            _apply_migration(conn, version, MIGRATIONS[version], now)
        conn.execute(
            "INSERT OR REPLACE INTO app_meta (key, value, updated_at) VALUES (?, ?, ?)",
            ("schema_version", str(SCHEMA_VERSION), now),
        )
        conn.execute(
            "INSERT OR REPLACE INTO app_meta (key, value, updated_at) VALUES (?, ?, ?)",
            ("initialized_at", now, now),
        )
        conn.commit()
    finally:
        conn.close()


def _apply_migration(
    conn: sqlite3.Connection, version: int, sql: str, applied_at: str
) -> None:
    """在单个事务里应用一个迁移并记录版本；失败回滚，不留下半张表或错误版本号。"""
    script = (
        "BEGIN IMMEDIATE;\n"
        f"{sql}\n"
        "INSERT INTO schema_migrations (version, applied_at) VALUES "
        f"({int(version)}, '{applied_at}');\n"
        "COMMIT;\n"
    )
    try:
        conn.executescript(script)
    except Exception:
        try:
            conn.rollback()
        except sqlite3.Error:  # pragma: no cover - 回滚失败时原样抛出原异常
            pass
        raise


def _applied_versions(conn: sqlite3.Connection) -> set[int]:
    try:
        rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    except sqlite3.Error:
        return set()
    return {int(r["version"]) for r in rows}


def read_meta(db_path: Path, key: str) -> str | None:
    """读取 app_meta 中的值（用于最小读写验证）。"""
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT value FROM app_meta WHERE key = ?", (key,)
        ).fetchone()
    finally:
        conn.close()
    return row["value"] if row else None


# ---------- MoveEvent 存取（Phase 2） ----------

_INSERT_EVENT_SQL = """
INSERT INTO move_events (
    id, symbol, detected_at_utc, price, direction, move_type,
    change_1m_pct, change_5m_pct, change_15m_pct, change_day_pct, gap_pct,
    triggered_rules, created_at_utc
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def insert_move_event(db_path: Path, event: MoveEvent) -> None:
    """持久化一个 MoveEvent（同 id 重复写入幂等）。"""
    conn = connect(db_path)
    try:
        conn.execute(
            _INSERT_EVENT_SQL,
            (
                event.id,
                event.symbol,
                event.detected_at_utc.isoformat(timespec="seconds"),
                event.price,
                event.direction,
                event.move_type,
                event.change_1m_pct,
                event.change_5m_pct,
                event.change_15m_pct,
                event.change_day_pct,
                event.gap_pct,
                json.dumps(event.triggered_rules, ensure_ascii=False),
                event.created_at_utc.isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
    finally:
        conn.close()


def list_move_events(db_path: Path, limit: int = 20) -> list[MoveEvent]:
    """按 detected_at_utc 倒序读取最近事件（limit 有上限）。"""
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM move_events ORDER BY detected_at_utc DESC LIMIT ?",
            (int(max(1, min(limit, 200))),),
        ).fetchall()
    finally:
        conn.close()
    events: list[MoveEvent] = []
    for row in rows:
        try:
            events.append(
                MoveEvent(
                    id=row["id"],
                    symbol=row["symbol"],
                    detected_at_utc=row["detected_at_utc"],
                    price=row["price"],
                    direction=row["direction"],
                    move_type=row["move_type"],
                    change_1m_pct=row["change_1m_pct"],
                    change_5m_pct=row["change_5m_pct"],
                    change_15m_pct=row["change_15m_pct"],
                    change_day_pct=row["change_day_pct"],
                    gap_pct=row["gap_pct"],
                    triggered_rules=json.loads(row["triggered_rules"] or "[]"),
                    created_at_utc=row["created_at_utc"],
                )
            )
        except Exception:  # 单行损坏不拖垮整个列表
            continue
    return events


# ---------- Phase 3–5 存取（SQLite v3） ----------

from datetime import datetime, timezone

from app.models.catalyst_event import CatalystEvent
from app.models.incident import Incident
from app.models.market_event import EvidenceRef, MarketEvent
from app.models.news import NewsItem, canonical_url


def _parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def latest_move_event_for_symbol(db_path: Path, symbol: str) -> MoveEvent | None:
    """该 symbol 最近一次 MoveEvent（investigate 复用）。"""
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM move_events WHERE symbol = ? "
            "ORDER BY detected_at_utc DESC LIMIT 1",
            (symbol,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    try:
        return MoveEvent(
            id=row["id"],
            symbol=row["symbol"],
            detected_at_utc=row["detected_at_utc"],
            price=row["price"],
            direction=row["direction"],
            move_type=row["move_type"],
            change_1m_pct=row["change_1m_pct"],
            change_5m_pct=row["change_5m_pct"],
            change_15m_pct=row["change_15m_pct"],
            change_day_pct=row["change_day_pct"],
            gap_pct=row["gap_pct"],
            triggered_rules=json.loads(row["triggered_rules"] or "[]"),
            created_at_utc=row["created_at_utc"],
        )
    except Exception:
        return None


def upsert_news_items(db_path: Path, items: list[NewsItem]) -> int:
    """批量 upsert news_items；同 id 幂等更新安全字段。返回写入行数。"""
    if not items:
        return 0
    conn = connect(db_path)
    written = 0
    persisted_now = utc_now_iso()
    preserve_body = """(
        excluded.provider = 'moomoo' AND (excluded.raw_text IS NULL OR trim(excluded.raw_text) = '')
        AND news_items.source = excluded.source AND news_items.title = excluded.title
        AND news_items.url = excluded.url
        AND (excluded.source_updated_at_utc IS NULL
             OR excluded.source_updated_at_utc IS news_items.source_updated_at_utc)
        AND json_extract(news_items.provider_metadata, '$.mnr_content_probe.evidence_level') = 'full'
    )"""
    try:
        for item in items:
            conn.execute(
                f"""INSERT INTO news_items (
                       id, provider, provider_id, source, title, normalized_title,
                       url, published_at_utc, source_time_raw, related_symbols,
                       category, raw_text, fetched_at_utc, source_updated_at_utc,
                       provider_received_at_utc, persisted_at_utc, content_version,
                       query_symbols,company_name_evidence,official_source,
                       filing_type,accession_number,provider_metadata
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                       source=excluded.source,
                       title=excluded.title,
                       normalized_title=excluded.normalized_title,
                       url=excluded.url,
                       related_symbols=excluded.related_symbols,
                       category=excluded.category,
                       raw_text=CASE WHEN {preserve_body} THEN news_items.raw_text ELSE excluded.raw_text END,
                       source_updated_at_utc=excluded.source_updated_at_utc,
                       provider_received_at_utc=COALESCE(news_items.provider_received_at_utc, excluded.provider_received_at_utc),
                       content_version=CASE WHEN {preserve_body} THEN news_items.content_version
                                            ELSE excluded.content_version END,
                       query_symbols=excluded.query_symbols,
                       company_name_evidence=excluded.company_name_evidence,
                       official_source=excluded.official_source,
                       filing_type=excluded.filing_type,
                       accession_number=excluded.accession_number,
                       provider_metadata=CASE WHEN {preserve_body} THEN json_set(
                           excluded.provider_metadata, '$.mnr_content_probe',
                           json_extract(news_items.provider_metadata, '$.mnr_content_probe'))
                           ELSE excluded.provider_metadata END
                """,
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
                    json.dumps(item.related_symbols, ensure_ascii=False),
                    item.category,
                    item.raw_text,
                    item.fetched_at_utc.isoformat(timespec="seconds"),
                    item.source_updated_at_utc.isoformat(timespec="seconds") if item.source_updated_at_utc else None,
                    item.provider_received_at_utc.isoformat(timespec="seconds") if item.provider_received_at_utc else None,
                    item.persisted_at_utc.isoformat(timespec="seconds") if item.persisted_at_utc else persisted_now,
                    item.content_version(),
                    json.dumps(item.query_symbols, ensure_ascii=False),
                    item.company_name_evidence,
                    int(item.official_source) if item.official_source is not None else None,
                    item.filing_type,
                    item.accession_number,
                    json.dumps(item.provider_metadata, ensure_ascii=False, default=str),
                ),
            )
            _insert_news_observation(conn, item, canonical_news_id=item.id, seen_at=persisted_now)
            written += 1
        conn.commit()
    finally:
        conn.close()
    return written


def save_verified_moomoo_body(db_path: Path, original: NewsItem, recovered: NewsItem) -> bool:
    """Attach a same-page body only while the collected article version is current."""
    probe = recovered.provider_metadata.get("mnr_content_probe", {})
    if (
        original.provider != "moomoo"
        or original.id != recovered.id
        or original.url != recovered.url
        or original.title != recovered.title
        or not recovered.raw_text
        or probe.get("url") != original.url
        or probe.get("evidence_level") != "full"
        or probe.get("text_truncated")
    ):
        return False
    conn = connect(db_path)
    try:
        cursor = conn.execute(
            """UPDATE news_items
               SET raw_text=?, content_version=?,
                   provider_metadata=json_set(provider_metadata, '$.mnr_content_probe', json(?))
               WHERE id=? AND content_version=? AND provider='moomoo'
                 AND source_updated_at_utc IS ?
                 AND (raw_text IS NULL OR trim(raw_text)='')""",
            (recovered.raw_text, recovered.content_version(),
             json.dumps(probe, ensure_ascii=False), original.id, original.content_version(),
             original.source_updated_at_utc.isoformat(timespec="seconds") if original.source_updated_at_utc else None),
        )
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()


def _insert_news_observation(
    conn: sqlite3.Connection, item: NewsItem, *, canonical_news_id: str, seen_at: str
) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO news_observations(
               article_id,canonical_news_id,provider,provider_article_id,original_url,
               published_at_utc,first_seen_at_utc,provider_received_at_utc,
               query_symbols,official_source,provider_metadata
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(article_id) DO UPDATE SET
               query_symbols=excluded.query_symbols,
               provider_metadata=excluded.provider_metadata""",
        (
            item.id,
            canonical_news_id,
            item.provider,
            item.provider_id,
            item.url,
            item.published_at_utc.isoformat(timespec="seconds"),
            seen_at,
            item.provider_received_at_utc.isoformat(timespec="seconds")
            if item.provider_received_at_utc else None,
            json.dumps(item.query_symbols, ensure_ascii=False),
            int(item.official_source) if item.official_source is not None else None,
            json.dumps(item.provider_metadata, ensure_ascii=False, default=str),
        ),
    )


def record_news_observations(db_path: Path, observations: list[tuple[NewsItem, str]]) -> None:
    """Keep cross-provider identities even when a canonical URL is already stored."""
    if not observations:
        return
    conn = connect(db_path)
    try:
        seen_at = utc_now_iso()
        for item, canonical_news_id in observations:
            _insert_news_observation(
                conn, item, canonical_news_id=canonical_news_id, seen_at=seen_at
            )
        conn.commit()
    finally:
        conn.close()


def list_news_observation_sources(
    db_path: Path, *, read_only: bool = False
) -> list[tuple[str, str, str]]:
    """Read canonical id, source article id and provider for Story provenance."""
    conn = connect(db_path, read_only=read_only)
    try:
        rows = conn.execute(
            "SELECT canonical_news_id,article_id,provider FROM news_observations"
        ).fetchall()
        return [(row[0], row[1], row[2]) for row in rows]
    finally:
        conn.close()


def count_news_observations(db_path: Path) -> int:
    conn = connect(db_path)
    try:
        return int(conn.execute("SELECT count(*) FROM news_observations").fetchone()[0])
    finally:
        conn.close()


def list_news_replay_provenance(
    db_path: Path, *, read_only: bool = False
) -> dict[str, list[dict]]:
    """Replay 用只读 provenance 视图（additive，无新表/无写接口）。

    只暴露已实际核实的既有列：

    - ``news_items``：id/provider/provider_id/source/url/published_at_utc/
      source_updated_at_utc/provider_received_at_utc/persisted_at_utc/fetched_at_utc/
      content_version/official_source/filing_type/accession_number；
    - ``news_observations``：article_id/canonical_news_id/provider/provider_article_id/
      original_url/published_at_utc/first_seen_at_utc/provider_received_at_utc/official_source。

    ``canonical_url`` 由既有 ``app.models.news.canonical_url`` 派生（B 类，不入库）。
    不新增表、不写库；TTE 输入一律 ``read_only=True``。
    """
    conn = connect(db_path, read_only=read_only)
    try:
        article_rows = conn.execute(
            "SELECT id, provider, provider_id, source, url, published_at_utc, "
            "source_updated_at_utc, provider_received_at_utc, persisted_at_utc, "
            "fetched_at_utc, content_version, official_source, filing_type, "
            "accession_number FROM news_items ORDER BY published_at_utc DESC, id ASC"
        ).fetchall()
        observation_rows = conn.execute(
            "SELECT article_id, canonical_news_id, provider, provider_article_id, "
            "original_url, published_at_utc, first_seen_at_utc, provider_received_at_utc, "
            "official_source FROM news_observations ORDER BY first_seen_at_utc ASC, article_id ASC"
        ).fetchall()
    finally:
        conn.close()
    articles = [
        {
            "id": row["id"],
            "provider": row["provider"],
            "provider_id": row["provider_id"],
            "source": row["source"],
            "url": row["url"],
            "canonical_url": canonical_url(row["url"]),
            "published_at_utc": row["published_at_utc"],
            "source_updated_at_utc": row["source_updated_at_utc"],
            "provider_received_at_utc": row["provider_received_at_utc"],
            "persisted_at_utc": row["persisted_at_utc"],
            "fetched_at_utc": row["fetched_at_utc"],
            "content_version": row["content_version"],
            "official_source": row["official_source"],
            "filing_type": row["filing_type"],
            "accession_number": row["accession_number"],
        }
        for row in article_rows
    ]
    observations = [
        {
            "article_id": row["article_id"],
            "canonical_news_id": row["canonical_news_id"],
            "provider": row["provider"],
            "provider_article_id": row["provider_article_id"],
            "original_url": row["original_url"],
            "canonical_url": canonical_url(row["original_url"]),
            "published_at_utc": row["published_at_utc"],
            "first_seen_at_utc": row["first_seen_at_utc"],
            "provider_received_at_utc": row["provider_received_at_utc"],
            "official_source": row["official_source"],
        }
        for row in observation_rows
    ]
    return {"articles": articles, "observations": observations}

def list_news_items(
    db_path: Path,
    *,
    symbol: str | None = None,
    symbols: list[str] | None = None,
    provider: str | None = None,
    source: str | None = None,
    since: datetime | str | None = None,
    limit: int = 50,
) -> list[NewsItem]:
    """倒序返回 NewsItem（`published_at_utc DESC`）。

    M8.1 additive 过滤（不改变旧参数与排序/limit 语义；多条件为 AND，
    `symbol` 与 `symbols` 内部为 OR）：
    - `symbol`：单个 ticker（旧参数，匹配 `related_symbols` JSON 项）；
    - `symbols`：多个 ticker（与 `symbol` 取并集）；
    - `provider`：精确匹配 `provider`；
    - `source`：大小写不敏感精确匹配；
    - `since`：`published_at_utc >= since`（datetime 或 ISO 字符串）。
    """
    where: list[str] = []
    params: list[object] = []
    wanted: list[str] = []
    for raw in [symbol, *(symbols or [])]:
        text = (raw or "").strip().upper()
        if text and text not in wanted:
            wanted.append(text)
    if wanted:
        where.append("(" + " OR ".join("related_symbols LIKE ?" for _ in wanted) + ")")
        params.extend(f'%"{s}"%' for s in wanted)
    if provider:
        where.append("provider = ?")
        params.append(str(provider).strip().lower())
    if source:
        where.append("lower(source) = lower(?)")
        params.append(str(source).strip())
    since_text = _iso_seconds(since)
    if since_text is not None:
        where.append("published_at_utc >= ?")
        params.append(since_text)
    clause = f"WHERE {' AND '.join(where)} " if where else ""
    params.append(int(max(1, min(limit, 200))))
    conn = connect(db_path)
    try:
        rows = conn.execute(
            f"SELECT * FROM news_items {clause}ORDER BY published_at_utc DESC LIMIT ?",
            tuple(params),
        ).fetchall()
    finally:
        conn.close()
    items: list[NewsItem] = []
    for row in rows:
        try:
            published = _parse_utc(row["published_at_utc"])
            fetched = _parse_utc(row["fetched_at_utc"])
            if published is None or fetched is None:
                continue
            items.append(
                NewsItem(
                    id=row["id"],
                    provider=row["provider"],
                    provider_id=row["provider_id"],
                    source=row["source"],
                    title=row["title"],
                    normalized_title=row["normalized_title"],
                    url=row["url"],
                    published_at_utc=published,
                    source_time_raw=row["source_time_raw"],
                    source_updated_at_utc=_parse_utc(row["source_updated_at_utc"]),
                    provider_received_at_utc=_parse_utc(row["provider_received_at_utc"]),
                    related_symbols=json.loads(row["related_symbols"] or "[]"),
                    query_symbols=json.loads(row["query_symbols"] or "[]"),
                    company_name_evidence=row["company_name_evidence"],
                    official_source=bool(row["official_source"]) if row["official_source"] is not None else None,
                    filing_type=row["filing_type"],
                    accession_number=row["accession_number"],
                    provider_metadata=json.loads(row["provider_metadata"] or "{}"),
                    category=row["category"],
                    raw_text=row["raw_text"],
                    fetched_at_utc=fetched,
                    persisted_at_utc=_parse_utc(row["persisted_at_utc"]),
                )
            )
        except Exception:  # 坏行跳过并继续
            continue
    return items


def list_all_news_items_for_alerts(
    db_path: Path, *, read_only: bool = False
) -> list[NewsItem]:
    """Return all retained articles for cold-start baselining and revision scans."""
    conn = connect(db_path, read_only=read_only)
    try:
        rows = conn.execute(
            "SELECT * FROM news_items ORDER BY published_at_utc DESC"
        ).fetchall()
    finally:
        conn.close()
    items: list[NewsItem] = []
    for row in rows:
        try:
            published = _parse_utc(row["published_at_utc"])
            fetched = _parse_utc(row["fetched_at_utc"])
            if published is None or fetched is None:
                continue
            items.append(
                NewsItem(
                    id=row["id"],
                    provider=row["provider"],
                    provider_id=row["provider_id"],
                    source=row["source"],
                    title=row["title"],
                    normalized_title=row["normalized_title"],
                    url=row["url"],
                    published_at_utc=published,
                    source_time_raw=row["source_time_raw"],
                    source_updated_at_utc=_parse_utc(row["source_updated_at_utc"]),
                    provider_received_at_utc=_parse_utc(row["provider_received_at_utc"]),
                    related_symbols=json.loads(row["related_symbols"] or "[]"),
                    query_symbols=json.loads(row["query_symbols"] or "[]"),
                    company_name_evidence=row["company_name_evidence"],
                    official_source=bool(row["official_source"]) if row["official_source"] is not None else None,
                    filing_type=row["filing_type"],
                    accession_number=row["accession_number"],
                    provider_metadata=json.loads(row["provider_metadata"] or "{}"),
                    category=row["category"],
                    raw_text=row["raw_text"],
                    fetched_at_utc=fetched,
                    persisted_at_utc=_parse_utc(row["persisted_at_utc"]),
                )
            )
        except Exception:
            continue
    return items


def list_news_items_for_symbol_window(
    db_path: Path,
    *,
    symbol: str,
    since: datetime | str,
    until: datetime | str,
    limit: int | None = None,
) -> list[NewsItem]:
    """Return every raw provider-related item for one ticker in a bounded window.

    This read path is intentionally separate from the legacy top-N endpoint so
    relevance counts cannot be distorted by a global or per-request limit.
    """
    wanted = str(symbol).strip().upper()
    since_text = _iso_seconds(since)
    until_text = _iso_seconds(until)
    if not wanted or since_text is None or until_text is None:
        return []
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM news_items WHERE related_symbols LIKE ? "
            "AND published_at_utc >= ? AND published_at_utc <= ? "
            "ORDER BY published_at_utc DESC, id ASC" + (" LIMIT ?" if limit is not None else ""),
            (f'%\"{wanted}\"%', since_text, until_text) + ((max(1, min(limit, 5001)),) if limit is not None else ()),
        ).fetchall()
    finally:
        conn.close()
    items: list[NewsItem] = []
    for row in rows:
        try:
            published = _parse_utc(row["published_at_utc"])
            fetched = _parse_utc(row["fetched_at_utc"])
            if published is None or fetched is None:
                continue
            items.append(
                NewsItem(
                    id=row["id"],
                    provider=row["provider"],
                    provider_id=row["provider_id"],
                    source=row["source"],
                    title=row["title"],
                    normalized_title=row["normalized_title"],
                    url=row["url"],
                    published_at_utc=published,
                    source_time_raw=row["source_time_raw"],
                    source_updated_at_utc=_parse_utc(row["source_updated_at_utc"]),
                    provider_received_at_utc=_parse_utc(row["provider_received_at_utc"]),
                    related_symbols=json.loads(row["related_symbols"] or "[]"),
                    query_symbols=json.loads(row["query_symbols"] or "[]"),
                    company_name_evidence=row["company_name_evidence"],
                    official_source=bool(row["official_source"]) if row["official_source"] is not None else None,
                    filing_type=row["filing_type"],
                    accession_number=row["accession_number"],
                    provider_metadata=json.loads(row["provider_metadata"] or "{}"),
                    category=row["category"],
                    raw_text=row["raw_text"],
                    fetched_at_utc=fetched,
                    persisted_at_utc=_parse_utc(row["persisted_at_utc"]),
                )
            )
        except Exception:
            continue
    return items


def list_news_identity_window(
    db_path: Path,
    *,
    since: datetime | str | None = None,
    limit: int = 2000,
) -> list[dict]:
    """只读：返回窗口内新闻的**身份字段**，供同步服务跨轮次/跨 Provider 去重。

    仅返回 `id / provider / url / normalized_title / published_at_utc`，
    不返回正文或任何敏感内容；不新增表/字段，不改 schema/SchemaVersion。
    """
    since_text = _iso_seconds(since)
    conn = connect(db_path)
    try:
        if since_text is not None:
            rows = conn.execute(
                "SELECT id, provider, url, normalized_title, related_symbols, published_at_utc "
                "FROM news_items WHERE published_at_utc >= ? "
                "ORDER BY published_at_utc DESC LIMIT ?",
                (since_text, int(max(1, min(limit, 5000)))),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, provider, url, normalized_title, related_symbols, published_at_utc "
                "FROM news_items ORDER BY published_at_utc DESC LIMIT ?",
                (int(max(1, min(limit, 5000))),),
            ).fetchall()
    finally:
        conn.close()
    return [
        {
            "id": row["id"],
            "provider": row["provider"],
            "url": row["url"],
            "normalized_title": row["normalized_title"],
            "related_symbols": json.loads(row["related_symbols"] or "[]"),
            "published_at_utc": row["published_at_utc"],
        }
        for row in rows
    ]


def list_news_identity_matches(db_path: Path, items: list[NewsItem]) -> list[dict]:
    """Match exact IDs and canonical URLs without a date or global-row cutoff."""
    ids = {item.id for item in items}
    urls = {canonical_url(item.url) for item in items if item.url}
    matches = []
    conn = connect(db_path)
    try:
        for row in conn.execute("SELECT id, url FROM news_items"):
            if row["id"] in ids or (row["url"] and canonical_url(row["url"]) in urls):
                matches.append({"id": row["id"], "url": row["url"]})
    finally:
        conn.close()
    return matches


def news_coverage_by_symbols(
    db_path: Path,
    *,
    symbols: list[str],
    since: datetime | str,
    until: datetime | str,
) -> dict[str, dict]:
    """一次只读聚合当前窗口内各 ticker 的 unique NewsItem 数与最新时间。"""
    wanted = {str(symbol).strip().upper() for symbol in symbols if str(symbol).strip()}
    output = {symbol: {"count": 0, "latest_news_at_utc": None} for symbol in sorted(wanted)}
    since_text = _iso_seconds(since)
    until_text = _iso_seconds(until)
    if not wanted or since_text is None or until_text is None:
        return output
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT id, published_at_utc, related_symbols FROM news_items "
            "WHERE published_at_utc >= ? AND published_at_utc <= ? "
            "ORDER BY published_at_utc DESC, id ASC",
            (since_text, until_text),
        ).fetchall()
    finally:
        conn.close()
    seen: dict[str, set[str]] = {symbol: set() for symbol in wanted}
    for row in rows:
        try:
            related = {str(value).strip().upper() for value in json.loads(row["related_symbols"] or "[]")}
        except Exception:
            continue
        for symbol in wanted.intersection(related):
            if row["id"] in seen[symbol]:
                continue
            seen[symbol].add(row["id"])
            output[symbol]["count"] += 1
            if output[symbol]["latest_news_at_utc"] is None:
                output[symbol]["latest_news_at_utc"] = row["published_at_utc"]
    return output


def _iso_seconds(value: datetime | str | None) -> str | None:
    """把 since 参数规范成与存储一致的 ISO 秒精度字符串；非法/空返回 None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        moment = value
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).isoformat(timespec="seconds")
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def upsert_market_event(db_path: Path, event: MarketEvent) -> None:
    """同 move_event_id 幂等：重复只更新同一条。"""
    conn = connect(db_path)
    try:
        conn.execute(
            """INSERT INTO market_events (
                   id, move_event_id, symbol, direction, catalyst_type,
                   headline, explanation, evidence, created_at_utc, updated_at_utc
               ) VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(move_event_id) DO UPDATE SET
                   id=excluded.id,
                   symbol=excluded.symbol,
                   catalyst_type=excluded.catalyst_type,
                   headline=excluded.headline,
                   explanation=excluded.explanation,
                   evidence=excluded.evidence,
                   updated_at_utc=excluded.updated_at_utc
            """,
            (
                event.id,
                event.move_event_id,
                event.symbol,
                event.direction,
                event.catalyst_type,
                event.headline,
                event.explanation,
                json.dumps([e.model_dump(mode="json") for e in event.evidence], ensure_ascii=False),
                event.created_at_utc.isoformat(timespec="seconds"),
                event.updated_at_utc.isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def list_market_events(db_path: Path, limit: int = 50) -> list[MarketEvent]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM market_events ORDER BY created_at_utc DESC LIMIT ?",
            (int(max(1, min(limit, 200))),),
        ).fetchall()
    finally:
        conn.close()
    events: list[MarketEvent] = []
    for row in rows:
        try:
            created = _parse_utc(row["created_at_utc"])
            updated = _parse_utc(row["updated_at_utc"])
            if created is None or updated is None:
                continue
            raw_evidence = json.loads(row["evidence"] or "[]")
            evidence = [EvidenceRef.model_validate(e) for e in raw_evidence]
            events.append(
                MarketEvent(
                    id=row["id"],
                    move_event_id=row["move_event_id"],
                    symbol=row["symbol"],
                    direction=row["direction"],
                    catalyst_type=row["catalyst_type"],
                    headline=row["headline"],
                    explanation=row["explanation"],
                    evidence=evidence,
                    created_at_utc=created,
                    updated_at_utc=updated,
                )
            )
        except Exception:
            continue
    return events


def market_event_for_move(db_path: Path, move_event_id: str) -> MarketEvent | None:
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM market_events WHERE move_event_id = ?", (move_event_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    try:
        created = _parse_utc(row["created_at_utc"])
        updated = _parse_utc(row["updated_at_utc"])
        evidence = [
            EvidenceRef.model_validate(e)
            for e in json.loads(row["evidence"] or "[]")
        ]
        return MarketEvent(
            id=row["id"],
            move_event_id=row["move_event_id"],
            symbol=row["symbol"],
            direction=row["direction"],
            catalyst_type=row["catalyst_type"],
            headline=row["headline"],
            explanation=row["explanation"],
            evidence=evidence,
            created_at_utc=created or datetime.now(timezone.utc),
            updated_at_utc=updated or datetime.now(timezone.utc),
        )
    except Exception:
        return None


# ---------- M3：按主键纯读（无 schema 变更） ----------


def get_market_event_by_id(db_path: Path, event_id: str) -> MarketEvent | None:
    """按 market_event.id 读取（事件详情页用）。

    必需时间无法解析时返回 None（不伪造当前时间），详情 API 按契约 404。
    """
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM market_events WHERE id = ?", (event_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    try:
        created = _parse_utc(row["created_at_utc"])
        updated = _parse_utc(row["updated_at_utc"])
        if created is None or updated is None:
            return None  # 损坏的必需时间：不补齐、不猜测
        evidence = [
            EvidenceRef.model_validate(e)
            for e in json.loads(row["evidence"] or "[]")
        ]
        return MarketEvent(
            id=row["id"],
            move_event_id=row["move_event_id"],
            symbol=row["symbol"],
            direction=row["direction"],
            catalyst_type=row["catalyst_type"],
            headline=row["headline"],
            explanation=row["explanation"],
            evidence=evidence,
            created_at_utc=created,
            updated_at_utc=updated,
        )
    except Exception:
        return None


def get_move_event_by_id(db_path: Path, move_event_id: str) -> MoveEvent | None:
    """按 move_event.id 读取（事件详情页关联 MoveEvent）。

    必需时间无法解析时返回 None（不伪造当前时间），详情 API 按契约 404。
    """
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM move_events WHERE id = ?", (move_event_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    try:
        detected = _parse_utc(row["detected_at_utc"])
        created = _parse_utc(row["created_at_utc"])
        if detected is None or created is None:
            return None  # 损坏的必需时间：不补齐、不猜测
        return MoveEvent(
            id=row["id"],
            symbol=row["symbol"],
            detected_at_utc=detected,
            price=row["price"],
            direction=row["direction"],
            move_type=row["move_type"],
            change_1m_pct=row["change_1m_pct"],
            change_5m_pct=row["change_5m_pct"],
            change_15m_pct=row["change_15m_pct"],
            change_day_pct=row["change_day_pct"],
            gap_pct=row["gap_pct"],
            triggered_rules=json.loads(row["triggered_rules"] or "[]"),
            created_at_utc=created,
        )
    except Exception:
        return None


# ---------- M7：Incident / CatalystEvent 存取（SQLite v4，additive） ----------


def _incident_from_row(row: sqlite3.Row) -> Incident | None:
    try:
        first = _parse_utc(row["first_detected_at_utc"])
        last = _parse_utc(row["last_detected_at_utc"])
        created = _parse_utc(row["created_at_utc"])
        updated = _parse_utc(row["updated_at_utc"])
        if first is None or last is None or created is None or updated is None:
            return None  # 必需时间损坏：不猜测、不补齐
        return Incident(
            id=row["id"],
            symbol=row["symbol"],
            direction=row["direction"],
            first_detected_at_utc=first,
            last_detected_at_utc=last,
            latest_price=row["latest_price"],
            latest_change_pct=row["latest_change_pct"],
            trigger_count=int(row["trigger_count"]),
            trigger_types=json.loads(row["trigger_types"] or "[]"),
            lifecycle_status=row["lifecycle_status"],
            investigation_status=row["investigation_status"],
            catalyst_event_id=row["catalyst_event_id"],
            created_at_utc=created,
            updated_at_utc=updated,
        )
    except Exception:
        return None


def get_active_incident(db_path: Path, symbol: str) -> Incident | None:
    """同 ticker 当前 ACTIVE Incident（契约保证最多一条；ORDER BY 保证确定性）。"""
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM incidents WHERE symbol = ? AND lifecycle_status = 'ACTIVE' "
            "ORDER BY last_detected_at_utc DESC, created_at_utc DESC, id ASC LIMIT 1",
            (symbol.upper(),),
        ).fetchone()
    finally:
        conn.close()
    return _incident_from_row(row) if row is not None else None


def get_incident_by_id(db_path: Path, incident_id: str) -> Incident | None:
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM incidents WHERE id = ?", (incident_id,)
        ).fetchone()
    finally:
        conn.close()
    return _incident_from_row(row) if row is not None else None


def insert_incident(db_path: Path, incident: Incident) -> None:
    conn = connect(db_path)
    try:
        conn.execute(
            """INSERT INTO incidents (
                   id, symbol, direction, first_detected_at_utc, last_detected_at_utc,
                   latest_price, latest_change_pct, trigger_count, trigger_types,
                   lifecycle_status, investigation_status, catalyst_event_id,
                   created_at_utc, updated_at_utc
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                incident.id,
                incident.symbol,
                incident.direction,
                incident.first_detected_at_utc.isoformat(timespec="seconds"),
                incident.last_detected_at_utc.isoformat(timespec="seconds"),
                incident.latest_price,
                incident.latest_change_pct,
                incident.trigger_count,
                json.dumps(incident.trigger_types, ensure_ascii=False),
                incident.lifecycle_status,
                incident.investigation_status,
                incident.catalyst_event_id,
                incident.created_at_utc.isoformat(timespec="seconds"),
                incident.updated_at_utc.isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def update_incident(db_path: Path, incident: Incident) -> None:
    conn = connect(db_path)
    try:
        conn.execute(
            """UPDATE incidents SET
                   symbol=?, direction=?, first_detected_at_utc=?, last_detected_at_utc=?,
                   latest_price=?, latest_change_pct=?, trigger_count=?, trigger_types=?,
                   lifecycle_status=?, investigation_status=?, catalyst_event_id=?,
                   updated_at_utc=?
               WHERE id=?""",
            (
                incident.symbol,
                incident.direction,
                incident.first_detected_at_utc.isoformat(timespec="seconds"),
                incident.last_detected_at_utc.isoformat(timespec="seconds"),
                incident.latest_price,
                incident.latest_change_pct,
                incident.trigger_count,
                json.dumps(incident.trigger_types, ensure_ascii=False),
                incident.lifecycle_status,
                incident.investigation_status,
                incident.catalyst_event_id,
                incident.updated_at_utc.isoformat(timespec="seconds"),
                incident.id,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def link_move_event_to_incident(
    db_path: Path, *, incident_id: str, move_event_id: str, created_at_utc: str
) -> bool:
    """把 MoveEvent 挂到 Incident；同一 move_event 只允许挂一次（幂等）。

    返回 True 表示本次真正建立了新关系（用于 trigger_count 去重）。
    """
    conn = connect(db_path)
    try:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO incident_move_events "
            "(incident_id, move_event_id, created_at_utc) VALUES (?,?,?)",
            (incident_id, move_event_id, created_at_utc),
        )
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def incident_for_move_event(db_path: Path, move_event_id: str) -> Incident | None:
    """该 MoveEvent 已经归属的 Incident（重放/幂等判定用）。"""
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT i.* FROM incidents i "
            "JOIN incident_move_events m ON m.incident_id = i.id "
            "WHERE m.move_event_id = ?",
            (move_event_id,),
        ).fetchone()
    finally:
        conn.close()
    return _incident_from_row(row) if row is not None else None


def list_incident_move_events(db_path: Path, incident_id: str) -> list[MoveEvent]:
    """Incident 关联的 raw MoveEvent 历史（升序），保留全部历史。"""
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT e.* FROM move_events e "
            "JOIN incident_move_events m ON m.move_event_id = e.id "
            "WHERE m.incident_id = ? ORDER BY e.detected_at_utc ASC, e.id ASC",
            (incident_id,),
        ).fetchall()
    finally:
        conn.close()
    events: list[MoveEvent] = []
    for row in rows:
        try:
            detected = _parse_utc(row["detected_at_utc"])
            created = _parse_utc(row["created_at_utc"])
            if detected is None or created is None:
                continue
            events.append(
                MoveEvent(
                    id=row["id"],
                    symbol=row["symbol"],
                    detected_at_utc=detected,
                    price=row["price"],
                    direction=row["direction"],
                    move_type=row["move_type"],
                    change_1m_pct=row["change_1m_pct"],
                    change_5m_pct=row["change_5m_pct"],
                    change_15m_pct=row["change_15m_pct"],
                    change_day_pct=row["change_day_pct"],
                    gap_pct=row["gap_pct"],
                    triggered_rules=json.loads(row["triggered_rules"] or "[]"),
                    created_at_utc=created,
                )
            )
        except Exception:
            continue
    return events


def list_incidents(
    db_path: Path, *, limit: int = 50, status: str | None = None
) -> list[Incident]:
    """用户可见 Incident，默认按 last_detected_at_utc DESC。"""
    conn = connect(db_path)
    try:
        if status:
            rows = conn.execute(
                "SELECT * FROM incidents WHERE lifecycle_status = ? "
                "ORDER BY last_detected_at_utc DESC, id ASC LIMIT ?",
                (status.upper(), int(max(1, min(limit, 500)))),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM incidents "
                "ORDER BY last_detected_at_utc DESC, id ASC LIMIT ?",
                (int(max(1, min(limit, 500))),),
            ).fetchall()
    finally:
        conn.close()
    out: list[Incident] = []
    for row in rows:
        incident = _incident_from_row(row)
        if incident is not None:
            out.append(incident)
    return out


def count_incidents(db_path: Path, *, status: str | None = None) -> int:
    conn = connect(db_path)
    try:
        if status:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM incidents WHERE lifecycle_status = ?",
                (status.upper(),),
            ).fetchone()
        else:
            row = conn.execute("SELECT COUNT(*) AS n FROM incidents").fetchone()
    finally:
        conn.close()
    return int(row["n"]) if row is not None else 0


def _catalyst_event_from_row(row: sqlite3.Row) -> CatalystEvent | None:
    try:
        published = _parse_utc(row["published_at_utc"])
        created = _parse_utc(row["created_at_utc"])
        updated = _parse_utc(row["updated_at_utc"])
        if published is None or created is None or updated is None:
            return None
        return CatalystEvent(
            id=row["id"],
            headline=row["headline"],
            summary=row["summary"],
            event_type=row["event_type"],
            published_at_utc=published,
            created_at_utc=created,
            updated_at_utc=updated,
        )
    except Exception:
        return None


def get_catalyst_event_by_id(db_path: Path, catalyst_event_id: str) -> CatalystEvent | None:
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM catalyst_events WHERE id = ?", (catalyst_event_id,)
        ).fetchone()
    finally:
        conn.close()
    return _catalyst_event_from_row(row) if row is not None else None


def insert_catalyst_event(db_path: Path, event: CatalystEvent) -> None:
    """同 id 幂等：已存在则保留原记录（不覆盖历史结论）。"""
    conn = connect(db_path)
    try:
        conn.execute(
            """INSERT OR IGNORE INTO catalyst_events (
                   id, headline, summary, event_type, published_at_utc,
                   created_at_utc, updated_at_utc
               ) VALUES (?,?,?,?,?,?,?)""",
            (
                event.id,
                event.headline,
                event.summary,
                event.event_type,
                event.published_at_utc.isoformat(timespec="seconds"),
                event.created_at_utc.isoformat(timespec="seconds"),
                event.updated_at_utc.isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def touch_catalyst_event(
    db_path: Path, catalyst_event_id: str, *, published_at_utc: str, updated_at_utc: str
) -> None:
    """关联到新证据时只把发布时间前移（取更早的真实时间）并刷新 updated_at。"""
    conn = connect(db_path)
    try:
        conn.execute(
            "UPDATE catalyst_events SET "
            "published_at_utc = MIN(published_at_utc, ?), updated_at_utc = ? "
            "WHERE id = ?",
            (published_at_utc, updated_at_utc, catalyst_event_id),
        )
        conn.commit()
    finally:
        conn.close()


def link_catalyst_event_news(
    db_path: Path, *, catalyst_event_id: str, news_item_id: str, created_at_utc: str
) -> bool:
    conn = connect(db_path)
    try:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO catalyst_event_news "
            "(catalyst_event_id, news_item_id, created_at_utc) VALUES (?,?,?)",
            (catalyst_event_id, news_item_id, created_at_utc),
        )
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def link_catalyst_event_symbol(
    db_path: Path,
    *,
    catalyst_event_id: str,
    symbol: str,
    created_at_utc: str,
    impact_change_pct: float | None = None,
    impact_observed_at_utc: str | None = None,
) -> bool:
    """把 symbol 关联到 CatalystEvent，并冻结“关联当时”的影响快照。

    - `impact_change_pct` 来自该 symbol 关联 Incident 当时的 `latest_change_pct`；
    - `impact_observed_at_utc` 来自该 Incident 当时的 `last_detected_at_utc`；
    - 两者源值为空时保持 NULL（绝不猜测、绝不用当前时间兜底）；
    - 关系已存在时 `INSERT OR IGNORE` 不覆盖 → 快照在首次关联时冻结，后续行情/Incident
      更新不会让它漂移。
    """
    conn = connect(db_path)
    try:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO catalyst_event_symbols "
            "(catalyst_event_id, symbol, created_at_utc, impact_change_pct, impact_observed_at_utc) "
            "VALUES (?,?,?,?,?)",
            (
                catalyst_event_id,
                symbol.upper(),
                created_at_utc,
                None if impact_change_pct is None else float(impact_change_pct),
                impact_observed_at_utc,
            ),
        )
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def list_catalyst_event_symbol_impacts(db_path: Path, catalyst_event_id: str) -> list[dict]:
    """受影响股票 + 冻结的影响快照（按 symbol 排序，NULL 原样返回）。"""
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT symbol, impact_change_pct, impact_observed_at_utc "
            "FROM catalyst_event_symbols WHERE catalyst_event_id = ? ORDER BY symbol ASC",
            (catalyst_event_id,),
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "symbol": str(row["symbol"]),
            "impact_change_pct": row["impact_change_pct"],
            "impact_observed_at_utc": row["impact_observed_at_utc"],
        }
        for row in rows
    ]


def catalyst_event_ids_for_news(db_path: Path, news_ids: list[str]) -> list[str]:
    """这些 NewsItem 已经所属的 CatalystEvent（跨批次/跨 ticker 关联用）。"""
    ids = [str(nid) for nid in news_ids if nid]
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    conn = connect(db_path)
    try:
        rows = conn.execute(
            f"SELECT catalyst_event_id, COUNT(*) AS overlap FROM catalyst_event_news "
            f"WHERE news_item_id IN ({placeholders}) "
            "GROUP BY catalyst_event_id ORDER BY overlap DESC, catalyst_event_id ASC",
            tuple(ids),
        ).fetchall()
    finally:
        conn.close()
    return [str(r["catalyst_event_id"]) for r in rows]


def list_catalyst_event_news_ids(db_path: Path, catalyst_event_id: str) -> list[str]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT news_item_id FROM catalyst_event_news WHERE catalyst_event_id = ? "
            "ORDER BY news_item_id ASC",
            (catalyst_event_id,),
        ).fetchall()
    finally:
        conn.close()
    return [str(r["news_item_id"]) for r in rows]


def list_catalyst_event_symbols(db_path: Path, catalyst_event_id: str) -> list[str]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT symbol FROM catalyst_event_symbols WHERE catalyst_event_id = ? "
            "ORDER BY symbol ASC",
            (catalyst_event_id,),
        ).fetchall()
    finally:
        conn.close()
    return [str(r["symbol"]) for r in rows]


def incidents_for_catalyst_event(db_path: Path, catalyst_event_id: str) -> list[Incident]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM incidents WHERE catalyst_event_id = ? "
            "ORDER BY last_detected_at_utc DESC, id ASC",
            (catalyst_event_id,),
        ).fetchall()
    finally:
        conn.close()
    out: list[Incident] = []
    for row in rows:
        incident = _incident_from_row(row)
        if incident is not None:
            out.append(incident)
    return out


def list_catalyst_events(
    db_path: Path, *, limit: int = 50, only_with_news: bool = True
) -> list[CatalystEvent]:
    """只返回有可靠 evidence 关系的事件（默认），按 published_at_utc DESC。"""
    conn = connect(db_path)
    try:
        if only_with_news:
            rows = conn.execute(
                "SELECT c.* FROM catalyst_events c "
                "WHERE EXISTS (SELECT 1 FROM catalyst_event_news n "
                "              WHERE n.catalyst_event_id = c.id) "
                "ORDER BY c.published_at_utc DESC, c.id ASC LIMIT ?",
                (int(max(1, min(limit, 500))),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM catalyst_events "
                "ORDER BY published_at_utc DESC, id ASC LIMIT ?",
                (int(max(1, min(limit, 500))),),
            ).fetchall()
    finally:
        conn.close()
    out: list[CatalystEvent] = []
    for row in rows:
        event = _catalyst_event_from_row(row)
        if event is not None:
            out.append(event)
    return out


def count_catalyst_events(db_path: Path, *, only_with_news: bool = True) -> int:
    conn = connect(db_path)
    try:
        if only_with_news:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM catalyst_events c "
                "WHERE EXISTS (SELECT 1 FROM catalyst_event_news n "
                "              WHERE n.catalyst_event_id = c.id)"
            ).fetchone()
        else:
            row = conn.execute("SELECT COUNT(*) AS n FROM catalyst_events").fetchone()
    finally:
        conn.close()
    return int(row["n"]) if row is not None else 0


def list_news_items_by_ids(db_path: Path, news_ids: list[str]) -> list[NewsItem]:
    ids = [str(nid) for nid in news_ids if nid]
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    conn = connect(db_path)
    try:
        rows = conn.execute(
            f"SELECT * FROM news_items WHERE id IN ({placeholders}) "
            "ORDER BY published_at_utc ASC, id ASC",
            tuple(ids),
        ).fetchall()
    finally:
        conn.close()
    items: list[NewsItem] = []
    for row in rows:
        try:
            published = _parse_utc(row["published_at_utc"])
            fetched = _parse_utc(row["fetched_at_utc"])
            if published is None or fetched is None:
                continue
            items.append(
                NewsItem(
                    id=row["id"],
                    provider=row["provider"],
                    provider_id=row["provider_id"],
                    source=row["source"],
                    title=row["title"],
                    normalized_title=row["normalized_title"],
                    url=row["url"],
                    published_at_utc=published,
                    source_time_raw=row["source_time_raw"],
                    source_updated_at_utc=_parse_utc(row["source_updated_at_utc"]),
                    provider_received_at_utc=_parse_utc(row["provider_received_at_utc"]),
                    related_symbols=json.loads(row["related_symbols"] or "[]"),
                    query_symbols=json.loads(row["query_symbols"] or "[]"),
                    company_name_evidence=row["company_name_evidence"],
                    official_source=bool(row["official_source"]) if row["official_source"] is not None else None,
                    filing_type=row["filing_type"],
                    accession_number=row["accession_number"],
                    provider_metadata=json.loads(row["provider_metadata"] or "{}"),
                    category=row["category"],
                    raw_text=row["raw_text"],
                    fetched_at_utc=fetched,
                    persisted_at_utc=_parse_utc(row["persisted_at_utc"]),
                )
            )
        except Exception:
            continue
    return items
