"""SQLite state/outbox for the Telegram-first path.

This database is separate from the existing news database.  It can be disabled
or retained for audit without changing/deleting the source news store.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from app.alerts.decision import AlertDecision
from app.alerts.novelty import NoveltyAssessment, PriorStoryEvidence
from app.alerts.session import safe_news_session
from app.alerts.telegram import DeliveryStatus, SendResult
from app.models.news import NewsItem


OUTBOX_STATES = (
    "pending",
    "sending",
    "accepted",
    "retry_wait",
    "delivery_unknown",
    "failed_permanent",
    "expired_or_suppressed",
)

_MARKET_KILL_SWITCH_KEY = "market_kill_switch"
_MARKET_MUTED_TICKERS_KEY = "market_muted_tickers"
_MARKET_CANARY_MODE_KEY = "market_canary_mode"
_MARKET_CANARY_ARMED_KEY = "market_canary_armed"
_MARKET_CANARY_ARMED_AT_KEY = "market_canary_armed_at_utc"
_MARKET_CANARY_CONSUMED_AT_KEY = "market_canary_consumed_at_utc"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS article_state (
    article_id TEXT PRIMARY KEY,
    content_version TEXT NOT NULL,
    event_id TEXT,
    decision_action TEXT NOT NULL,
    decision_json TEXT,
    first_observed_at_utc TEXT NOT NULL,
    last_observed_at_utc TEXT NOT NULL,
    evaluated_at_utc TEXT,
    source_published_at_utc TEXT,
    provider_received_at_utc TEXT,
    collector_received_at_utc TEXT,
    persisted_at_utc TEXT,
    ai_started_at_utc TEXT,
    ai_finished_at_utc TEXT,
    evaluation_started_at_utc TEXT,
    evaluation_finished_at_utc TEXT,
    analysis_mode TEXT NOT NULL DEFAULT 'none',
    rule_id TEXT,
    novelty_status TEXT NOT NULL DEFAULT 'not_applicable',
    novelty_reason TEXT,
    material_fact_keys TEXT NOT NULL DEFAULT '[]',
    source_session TEXT NOT NULL DEFAULT 'overnight',
    received_session TEXT NOT NULL DEFAULT 'overnight'
);
CREATE INDEX IF NOT EXISTS idx_article_state_event ON article_state(event_id);

CREATE TABLE IF NOT EXISTS event_state (
    event_id TEXT PRIMARY KEY,
    material_revision INTEGER NOT NULL,
    fact_hash TEXT NOT NULL,
    primary_symbols TEXT NOT NULL,
    related_symbols TEXT NOT NULL,
    event_type TEXT NOT NULL,
    fact_summary TEXT NOT NULL,
    decision_json TEXT NOT NULL,
    evidence_ids TEXT NOT NULL,
    first_observed_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    first_message_id INTEGER,
    latest_message_id INTEGER,
    primary_article_id TEXT,
    analysis_mode TEXT NOT NULL DEFAULT 'none',
    ai_update_status TEXT NOT NULL DEFAULT 'not_applicable',
    material_fact_keys TEXT NOT NULL DEFAULT '[]',
    source_status TEXT NOT NULL DEFAULT '待公司确认',
    session TEXT NOT NULL DEFAULT 'overnight',
    first_seen_provider TEXT,
    all_providers TEXT NOT NULL DEFAULT '[]',
    article_ids TEXT NOT NULL DEFAULT '[]',
    official_confirmation_at_utc TEXT,
    latest_material_update_at_utc TEXT
);

CREATE TABLE IF NOT EXISTS outbox (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    material_revision INTEGER NOT NULL,
    channel TEXT NOT NULL,
    destination_key TEXT NOT NULL,
    message_text TEXT NOT NULL,
    operation TEXT NOT NULL DEFAULT 'send',
    target_message_id INTEGER,
    decision_json TEXT,
    reply_to_message_id INTEGER,
    status TEXT NOT NULL CHECK(status IN (
        'pending','sending','accepted','retry_wait','delivery_unknown',
        'failed_permanent','expired_or_suppressed'
    )),
    attempts INTEGER NOT NULL DEFAULT 0,
    unknown_retry_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at_utc TEXT,
    created_at_utc TEXT NOT NULL,
    attempted_at_utc TEXT,
    accepted_at_utc TEXT,
    message_id INTEGER,
    receipts_json TEXT NOT NULL DEFAULT '[]',
    last_error_code TEXT,
    UNIQUE(event_id, material_revision, channel, destination_key)
);
CREATE INDEX IF NOT EXISTS idx_outbox_due ON outbox(status, next_attempt_at_utc);

CREATE TABLE IF NOT EXISTS worker_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS worker_lease (
    name TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    expires_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_budget (
    utc_day TEXT PRIMARY KEY,
    calls INTEGER NOT NULL DEFAULT 0,
    estimated_tokens INTEGER NOT NULL DEFAULT 0,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS market_send_budget (
    utc_day TEXT PRIMARY KEY,
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS event_fact_observations (
    event_id TEXT NOT NULL,
    article_id TEXT NOT NULL,
    content_version TEXT NOT NULL,
    context_fingerprint TEXT NOT NULL,
    first_observed_at_utc TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    PRIMARY KEY(event_id,article_id,content_version,context_fingerprint)
);
CREATE TABLE IF NOT EXISTS pending_review_attempts (
    article_id TEXT NOT NULL,
    content_version TEXT NOT NULL,
    evidence_fingerprint TEXT NOT NULL,
    attempted_at_utc TEXT NOT NULL,
    result TEXT NOT NULL,
    reason TEXT,
    PRIMARY KEY(article_id,content_version,evidence_fingerprint)
);
"""


@dataclass(frozen=True)
class OutboxItem:
    id: str
    event_id: str
    material_revision: int
    destination_key: str
    message_text: str
    operation: str
    target_message_id: int | None
    decision_json: str | None
    reply_to_message_id: int | None
    status_before_claim: str
    attempts: int
    unknown_retry_count: int
    channel: str = "telegram"


@dataclass(frozen=True)
class MarketAttemptGate:
    allowed: bool
    reason: str | None
    effective_mode: str
    daily_attempts: int


# --- TTE 只读快照（additive；不参与原链，不被 AlertStore 调用） -------------


@dataclass(frozen=True)
class ArticleStateSnapshot:
    """`article_state` 只读快照：只含身份/版本/时间/novelty/事实字段。"""

    article_id: str
    content_version: str | None
    event_id: str | None
    decision_action: str | None
    first_observed_at_utc: str | None
    last_observed_at_utc: str | None
    evaluated_at_utc: str | None
    evaluation_started_at_utc: str | None
    evaluation_finished_at_utc: str | None
    source_published_at_utc: str | None
    persisted_at_utc: str | None
    analysis_mode: str | None
    rule_id: str | None
    novelty_status: str | None
    material_fact_keys: tuple[str, ...]


@dataclass(frozen=True)
class EventStateSnapshot:
    """`event_state` 只读快照：重大单事件的既有 Story provenance。

    刻意不含 outbox destination/message_id、worker_meta 或任何凭证。
    """

    event_id: str
    material_revision: int | None
    primary_symbols: tuple[str, ...]
    related_symbols: tuple[str, ...]
    event_type: str | None
    fact_summary: str | None
    evidence_ids: tuple[str, ...]
    first_observed_at_utc: str | None
    updated_at_utc: str | None
    primary_article_id: str | None
    first_seen_provider: str | None
    all_providers: tuple[str, ...]
    article_ids: tuple[str, ...]
    source_status: str | None
    analysis_mode: str | None
    official_confirmation_at_utc: str | None
    latest_material_update_at_utc: str | None


@dataclass(frozen=True)
class AlertStateSnapshot:
    article_states: tuple[ArticleStateSnapshot, ...]
    event_states: tuple[EventStateSnapshot, ...]


_ARTICLE_STATE_SNAPSHOT_COLUMNS = (
    "article_id, content_version, event_id, decision_action, first_observed_at_utc, "
    "last_observed_at_utc, evaluated_at_utc, evaluation_started_at_utc, "
    "evaluation_finished_at_utc, source_published_at_utc, persisted_at_utc, "
    "analysis_mode, rule_id, novelty_status, material_fact_keys"
)

_EVENT_STATE_SNAPSHOT_COLUMNS = (
    "event_id, material_revision, primary_symbols, related_symbols, event_type, "
    "fact_summary, evidence_ids, first_observed_at_utc, updated_at_utc, "
    "primary_article_id, first_seen_provider, all_providers, article_ids, "
    "source_status, analysis_mode, official_confirmation_at_utc, "
    "latest_material_update_at_utc"
)


def _json_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(str(item) for item in value)
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return ()
    if isinstance(parsed, (list, tuple)):
        return tuple(str(item) for item in parsed)
    return ()


def read_state_snapshot(state_path: Path, *, read_only: bool = True) -> AlertStateSnapshot:
    """只读读取 Alert state 的既有身份/版本/时间/novelty/事实字段。

    - 使用 ``file:<path>?mode=ro`` + ``PRAGMA query_only=ON``；
      **不**调用 :meth:`AlertStore.connect`（会设置 WAL）、不调用 ``initialize``、不建表、不改 schema。
    - 表不存在时返回空快照（fail-open，不阻塞调用方）。
    - 不读取/不输出 ``outbox.destination_key``、``message_id``、``worker_meta`` 或任何凭证。
    """
    snapshot = AlertStateSnapshot(article_states=(), event_states=())
    if not read_only:  # 明确拒绝非只读用法，避免误改生产 state
        raise ValueError("read_state_snapshot 仅支持 read_only=True")
    path = Path(state_path)
    if not path.is_file():
        return snapshot
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error:
        return snapshot
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        try:
            article_rows = conn.execute(
                f"SELECT {_ARTICLE_STATE_SNAPSHOT_COLUMNS} FROM article_state "
                "ORDER BY first_observed_at_utc ASC, article_id ASC"
            ).fetchall()
        except sqlite3.Error:
            article_rows = []
        try:
            event_rows = conn.execute(
                f"SELECT {_EVENT_STATE_SNAPSHOT_COLUMNS} FROM event_state "
                "ORDER BY first_observed_at_utc ASC, event_id ASC"
            ).fetchall()
        except sqlite3.Error:
            event_rows = []
    finally:
        conn.close()
    articles = tuple(
        ArticleStateSnapshot(
            article_id=str(row["article_id"]),
            content_version=row["content_version"],
            event_id=row["event_id"],
            decision_action=row["decision_action"],
            first_observed_at_utc=row["first_observed_at_utc"],
            last_observed_at_utc=row["last_observed_at_utc"],
            evaluated_at_utc=row["evaluated_at_utc"],
            evaluation_started_at_utc=row["evaluation_started_at_utc"],
            evaluation_finished_at_utc=row["evaluation_finished_at_utc"],
            source_published_at_utc=row["source_published_at_utc"],
            persisted_at_utc=row["persisted_at_utc"],
            analysis_mode=row["analysis_mode"],
            rule_id=row["rule_id"],
            novelty_status=row["novelty_status"],
            material_fact_keys=_json_tuple(row["material_fact_keys"]),
        )
        for row in article_rows
    )
    events = tuple(
        EventStateSnapshot(
            event_id=str(row["event_id"]),
            material_revision=(
                int(row["material_revision"]) if row["material_revision"] is not None else None
            ),
            primary_symbols=_json_tuple(row["primary_symbols"]),
            related_symbols=_json_tuple(row["related_symbols"]),
            event_type=row["event_type"],
            fact_summary=row["fact_summary"],
            evidence_ids=_json_tuple(row["evidence_ids"]),
            first_observed_at_utc=row["first_observed_at_utc"],
            updated_at_utc=row["updated_at_utc"],
            primary_article_id=row["primary_article_id"],
            first_seen_provider=row["first_seen_provider"],
            all_providers=_json_tuple(row["all_providers"]),
            article_ids=_json_tuple(row["article_ids"]),
            source_status=row["source_status"],
            analysis_mode=row["analysis_mode"],
            official_confirmation_at_utc=row["official_confirmation_at_utc"],
            latest_material_update_at_utc=row["latest_material_update_at_utc"],
        )
        for row in event_rows
    )
    return AlertStateSnapshot(article_states=articles, event_states=events)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime | None = None) -> str:
    value = moment or _utc_now()
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _iso_precise(moment: datetime | None = None) -> str:
    value = moment or _utc_now()
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)


def destination_key(chat_id: str | None) -> str:
    raw = str(chat_id or "unconfigured").encode("utf-8")
    return "telegram:" + hashlib.sha256(raw).hexdigest()[:16]


def normalize_tickers(values: Iterable[str] | str) -> tuple[str, ...]:
    if isinstance(values, str):
        values = (values,)
    normalized = {
        str(value).strip().upper()
        for value in values
        if str(value).strip()
    }
    return tuple(sorted(normalized))


# Judgement memory (audit trail, not an auto-tuner).
_JUDGEMENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS judgement_log (
    article_id TEXT PRIMARY KEY,
    event_key TEXT,
    action TEXT,
    analysis_mode TEXT,
    new_fact_zh TEXT,
    review_verdict TEXT,
    review_issues TEXT,
    human_label TEXT,
    human_note TEXT,
    created_at_utc TEXT,
    updated_at_utc TEXT
);
CREATE TABLE IF NOT EXISTS fact_verification (
    article_id TEXT PRIMARY KEY,
    subject TEXT,
    role TEXT,
    stage TEXT,
    amount TEXT,
    unit TEXT,
    basis TEXT,
    evidence_quote TEXT,
    published_at_utc TEXT,
    first_seen_at_utc TEXT,
    story_id TEXT,
    updated_at_utc TEXT
);
"""

# AI call accounting (2026-11-24, task book phase A). One row per model call so
# "what did this call buy" can be answered per purpose instead of inferring it
# from analysis_mode. Additive table; nothing reads it in the send path.
_AI_CALL_SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_call_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at_utc TEXT NOT NULL,
    article_id TEXT,
    purpose TEXT NOT NULL,
    model TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER,
    status TEXT NOT NULL,
    error_code TEXT,
    http_status INTEGER,
    request_key TEXT
);
CREATE INDEX IF NOT EXISTS idx_ai_call_at ON ai_call_log(at_utc);
CREATE INDEX IF NOT EXISTS idx_ai_call_purpose ON ai_call_log(purpose, at_utc);
"""


class AlertStore:
    def __init__(self, path: Path, *, clock=None, allow_unknown_retry: bool = True) -> None:
        self.path = Path(path)
        self.clock = clock or _utc_now
        self.allow_unknown_retry = allow_unknown_retry

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def initialize(self) -> None:
        with self.connect() as conn:
            conn.executescript(_SCHEMA)
            conn.executescript(_JUDGEMENT_SCHEMA)
            conn.executescript(_AI_CALL_SCHEMA)
            migrations = {
                "article_state": {
                    "provider_received_at_utc": "TEXT",
                    "evaluation_started_at_utc": "TEXT",
                    "evaluation_finished_at_utc": "TEXT",
                    "analysis_mode": "TEXT NOT NULL DEFAULT 'none'",
                    "rule_id": "TEXT",
                    "novelty_status": "TEXT NOT NULL DEFAULT 'not_applicable'",
                    "novelty_reason": "TEXT",
                    "material_fact_keys": "TEXT NOT NULL DEFAULT '[]'",
                    "source_session": "TEXT NOT NULL DEFAULT 'overnight'",
                    "received_session": "TEXT NOT NULL DEFAULT 'overnight'",
                },
                "event_state": {
                    "primary_article_id": "TEXT",
                    "analysis_mode": "TEXT NOT NULL DEFAULT 'none'",
                    "ai_update_status": "TEXT NOT NULL DEFAULT 'not_applicable'",
                    "material_fact_keys": "TEXT NOT NULL DEFAULT '[]'",
                    "source_status": "TEXT NOT NULL DEFAULT '待公司确认'",
                    "session": "TEXT NOT NULL DEFAULT 'overnight'",
                    "first_seen_provider": "TEXT",
                    "all_providers": "TEXT NOT NULL DEFAULT '[]'",
                    "article_ids": "TEXT NOT NULL DEFAULT '[]'",
                    "official_confirmation_at_utc": "TEXT",
                    "latest_material_update_at_utc": "TEXT",
                },
                "outbox": {
                    "operation": "TEXT NOT NULL DEFAULT 'send'",
                    "target_message_id": "INTEGER",
                    "decision_json": "TEXT",
                },
            }
            for table, columns in migrations.items():
                existing = {
                    row["name"]
                    for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
                }
                for column, declaration in columns.items():
                    if column not in existing:
                        conn.execute(
                            f"ALTER TABLE {table} ADD COLUMN {column} {declaration}"
                        )
            conn.execute(
                "INSERT OR REPLACE INTO worker_meta(key,value,updated_at_utc) VALUES(?,?,?)",
                ("schema_version", "5", _iso(self.clock())),
            )

    def baseline_complete(self) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value FROM worker_meta WHERE key='baseline_complete'"
            ).fetchone()
        return bool(row and row["value"] == "true")

    def establish_baseline(self, items: list[NewsItem]) -> int:
        """Record existing history without evaluating or enqueueing it."""
        now = _iso(self.clock())
        inserted = 0
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for item in items:
                cursor = conn.execute(
                    """INSERT OR IGNORE INTO article_state(
                           article_id,content_version,decision_action,first_observed_at_utc,
                           last_observed_at_utc,source_published_at_utc,
                           provider_received_at_utc,collector_received_at_utc,persisted_at_utc,
                           analysis_mode,source_session,received_session
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        item.id,
                        item.content_version(),
                        "BASELINE",
                        now,
                        now,
                        _iso(item.published_at_utc),
                        _iso(item.provider_received_at_utc) if item.provider_received_at_utc else None,
                        _iso(item.fetched_at_utc),
                        _iso(item.persisted_at_utc) if item.persisted_at_utc else None,
                        "none",
                        safe_news_session(item.published_at_utc),
                        safe_news_session(
                            item.provider_received_at_utc
                            or item.persisted_at_utc
                            or item.fetched_at_utc
                        ),
                    ),
                )
                inserted += max(0, cursor.rowcount)
            conn.execute(
                "INSERT OR REPLACE INTO worker_meta(key,value,updated_at_utc) VALUES(?,?,?)",
                ("baseline_complete", "true", now),
            )
        return inserted

    def article_versions(self) -> dict[str, str]:
        """One snapshot per scan avoids opening a connection for every old article."""
        with self.connect() as conn:
            return {str(row["article_id"]): str(row["content_version"])
                    for row in conn.execute("SELECT article_id,content_version FROM article_state")}

    def article_needs_evaluation(self, item: NewsItem) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT content_version FROM article_state WHERE article_id=?", (item.id,)
            ).fetchone()
        return row is None or row["content_version"] != item.content_version()

    def previous_facts(self, primary_symbols: list[str], limit: int = 3) -> list[str]:
        if not primary_symbols:
            return []
        patterns = [f'%"{symbol.upper()}"%' for symbol in primary_symbols]
        clause = " OR ".join("primary_symbols LIKE ?" for _ in patterns)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT fact_summary, first_observed_at_utc, updated_at_utc FROM event_state "
                f"WHERE {clause} ORDER BY updated_at_utc DESC LIMIT ?",
                (*patterns, max(1, min(int(limit), 10))),
            ).fetchall()
        facts = []
        for row in rows:
            stamp = str(row["first_observed_at_utc"] or row["updated_at_utc"] or "")[:10]
            facts.append(f"[{stamp}] {row['fact_summary']}" if stamp else str(row["fact_summary"]))
        return facts

    def event_id_for_article(self, article_id: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT event_id FROM article_state WHERE article_id=?", (article_id,)
            ).fetchone()
        return str(row["event_id"]) if row and row["event_id"] else None

    def story_article_ids_for_symbol(self, symbol: str, since: datetime | None = None, limit: int | None = 200) -> list[str]:
        """Find prior Story evidence by validated actors, independent of Provider tags."""
        pattern = '%"' + str(symbol).upper() + '"%'
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT a.article_id FROM article_state a JOIN event_state e ON e.event_id=a.event_id "
                "WHERE (e.primary_symbols LIKE ? OR e.related_symbols LIKE ?) "
                + ("AND a.source_published_at_utc>=? " if since is not None else "")
                + "ORDER BY a.evaluated_at_utc DESC" + (" LIMIT ?" if limit is not None else ""),
                (pattern, pattern) + ((_iso(since),) if since is not None else ()) + ((limit,) if limit is not None else ()),
            ).fetchall()
        return [str(row["article_id"]) for row in rows]

    def _notification_article_ids(self, conn, event_id: str) -> set[str]:
        rows = conn.execute(
            "SELECT decision_json FROM outbox WHERE event_id=? AND (status IN "
            "('pending','sending','retry_wait','accepted','delivery_unknown') OR attempts>0)",
            (event_id,),
        ).fetchall()
        ids: set[str] = set()
        for row in rows:
            try:
                evidence = json.loads(row['decision_json'] or '{}').get('evidence_ids', [])
                if isinstance(evidence, list):
                    ids.update(str(v) for v in evidence)
            except (TypeError, ValueError):
                continue
        event = conn.execute('SELECT primary_article_id,first_message_id FROM event_state WHERE event_id=?', (event_id,)).fetchone()
        if not ids and event and event['primary_article_id'] and (rows or event['first_message_id'] is not None):
            ids.add(str(event['primary_article_id']))
        return ids

    def novelty_context(self, event_id: str) -> list[PriorStoryEvidence]:
        """Return accumulated facts for an already accepted story, if any."""
        with self.connect() as conn:
            reserved_ids = self._notification_article_ids(conn, event_id)
            if not reserved_ids:
                return []
            rows = conn.execute(
                "SELECT article_id,material_fact_keys,decision_json "
                "FROM article_state WHERE event_id=? "
                "ORDER BY first_observed_at_utc ASC,article_id ASC",
                (event_id,),
            ).fetchall()
            event = conn.execute(
                "SELECT primary_article_id,material_fact_keys,source_status "
                "FROM event_state WHERE event_id=?",
                (event_id,),
            ).fetchone()
        evidence: list[PriorStoryEvidence] = []
        for row in rows:
            if row['article_id'] not in reserved_ids:
                continue
            try:
                facts = tuple(
                    str(value) for value in json.loads(row["material_fact_keys"] or "[]")
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                facts = ()
            try:
                decision = json.loads(row["decision_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                decision = {}
            evidence.append(
                PriorStoryEvidence(
                    article_id=str(row["article_id"]),
                    material_fact_keys=facts,
                    status_label=str(decision.get("status_label") or "待公司确认"),
                )
            )
        if event is not None and not evidence and event['primary_article_id'] in reserved_ids:
            try:
                facts = tuple(
                    str(value) for value in json.loads(event["material_fact_keys"] or "[]")
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                facts = ()
            evidence.append(
                PriorStoryEvidence(
                    article_id=str(event["primary_article_id"] or "event-history"),
                    material_fact_keys=facts,
                    status_label=str(event["source_status"] or "待公司确认"),
                )
            )
        return evidence

    def pending_review_ids(self, *, limit: int = 100) -> list[str]:
        with self.connect() as conn:
            previous=conn.execute("SELECT value FROM worker_meta WHERE key='pending_review_cursor'").fetchone()
            cursor=previous[0] if previous else ''
            rows=conn.execute("SELECT article_id FROM article_state WHERE decision_action='REVIEW_PENDING' AND article_id>? "
                              "ORDER BY article_id LIMIT ?",(cursor,limit)).fetchall()
            if not rows and cursor:
                rows=conn.execute("SELECT article_id FROM article_state WHERE decision_action='REVIEW_PENDING' ORDER BY article_id LIMIT ?",(limit,)).fetchall()
        return [row['article_id'] for row in rows]

    def advance_pending_review_cursor(self, article_id: str) -> None:
        with self.connect() as conn:
            conn.execute('INSERT OR REPLACE INTO worker_meta VALUES(?,?,?)',('pending_review_cursor',article_id,_iso(self.clock())))

    def claim_pending_review(self, item: NewsItem, fingerprint: str) -> bool:
        """Claim before work; crash recovery must not loop the same evidence."""
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            count=conn.execute('SELECT count(*) FROM pending_review_attempts WHERE article_id=? AND content_version=?',
                               (item.id,item.content_version())).fetchone()[0]
            if count>=3:
                return False
            row=conn.execute('INSERT OR IGNORE INTO pending_review_attempts VALUES(?,?,?,?,?,?)',
                             (item.id,item.content_version(),fingerprint,_iso(self.clock()),'claimed','bounded_local_evidence_review'))
            return row.rowcount==1

    def finish_pending_review(self, item: NewsItem, fingerprint: str, *, result: str, reason: str) -> None:
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if result=='resolved_by_evidence':
                payload=json.loads(reason)
                evidence=conn.execute('SELECT content_version,decision_action FROM article_state WHERE article_id=?',
                                      (payload['evidence_id'],)).fetchone()
                row=conn.execute("SELECT decision_json FROM article_state WHERE article_id=? AND content_version=? AND decision_action='REVIEW_PENDING'",
                                 (item.id,item.content_version())).fetchone()
                if (row and evidence and evidence['content_version']==payload['evidence_content_version']
                        and evidence['decision_action'] in {'BREAKING','MATERIAL_UPDATE','SILENT'}):
                    original=json.loads(row['decision_json'])
                    payload['original_decision']=original
                    decision={**original,'action':'SILENT','reason_if_not_pushed':'resolved_by_exact_official_evidence:'+payload['evidence_id']}
                    conn.execute("UPDATE article_state SET decision_action='SILENT',decision_json=? WHERE article_id=? AND content_version=? AND decision_action='REVIEW_PENDING'",
                                 (json.dumps(decision,ensure_ascii=False),item.id,item.content_version()))
                else:
                    result='waiting_new_evidence'
                    payload['gap']='index_or_official_evidence_changed_before_resolution'
                    payload['next_trigger']='new_material_evidence_or_version'
                reason=json.dumps(payload,ensure_ascii=False)
            count=conn.execute('SELECT count(*) FROM pending_review_attempts WHERE article_id=? AND content_version=?',
                               (item.id,item.content_version())).fetchone()[0]
            if count>=3 and result in {'waiting_new_evidence','waiting_for_new_evidence'}:
                result='review_budget_exhausted'
                try:
                    payload=json.loads(reason)
                except (ValueError,TypeError):
                    payload={'gap':reason}
                payload['next_trigger']='new_article_version_or_manual_review'
                reason=json.dumps(payload,ensure_ascii=False)
            conn.execute('UPDATE pending_review_attempts SET result=?,reason=? WHERE article_id=? AND content_version=? AND evidence_fingerprint=?',
                         (result,reason,item.id,item.content_version(),fingerprint))

    def record_decision(
        self,
        *,
        item: NewsItem,
        decision: AlertDecision,
        event_id: str | None,
        message_text: str | None,
        destination: str,
        enqueue: bool,
        ai_started_at: datetime | None,
        ai_finished_at: datetime | None,
        evaluation_started_at: datetime | None = None,
        evaluation_finished_at: datetime | None = None,
        novelty: NoveltyAssessment | None = None,
        muted_tickers: Iterable[str] = (),
    ) -> str | None:
        """Persist article decision and event/outbox atomically."""
        now = _iso(self.clock())
        decision_json = json.dumps(decision.model_dump(), ensure_ascii=False, sort_keys=True)
        fact_hash_source = {
            "summary": decision.new_fact_zh,
            "material_fact_keys": list(novelty.material_fact_keys) if novelty else [],
            "source_status": decision.status_label,
        }
        fact_hash = hashlib.sha256(
            json.dumps(fact_hash_source, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        outbox_id: str | None = None
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if novelty and novelty.evidence_state and event_id:
                state_json=json.dumps(novelty.evidence_state,ensure_ascii=False,sort_keys=True)
                context_json=json.dumps({k:v for k,v in novelty.evidence_state.items() if k!='checked_at'},ensure_ascii=False,sort_keys=True)
                fingerprint=hashlib.sha256(context_json.encode()).hexdigest()
                conn.execute('INSERT OR IGNORE INTO event_fact_observations VALUES(?,?,?,?,?,?)',
                             (event_id,item.id,item.content_version(),fingerprint,now,state_json))
            existing_article = conn.execute(
                "SELECT first_observed_at_utc FROM article_state WHERE article_id=?", (item.id,)
            ).fetchone()
            first_observed = (
                existing_article["first_observed_at_utc"] if existing_article else now
            )
            conn.execute(
                """INSERT INTO article_state(
                       article_id,content_version,event_id,decision_action,decision_json,
                       first_observed_at_utc,last_observed_at_utc,evaluated_at_utc,
                       source_published_at_utc,provider_received_at_utc,
                       collector_received_at_utc,persisted_at_utc,
                       ai_started_at_utc,ai_finished_at_utc,
                       evaluation_started_at_utc,evaluation_finished_at_utc,
                       analysis_mode,rule_id,novelty_status,novelty_reason,
                       material_fact_keys,source_session,received_session
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(article_id) DO UPDATE SET
                       content_version=excluded.content_version,event_id=excluded.event_id,
                       decision_action=excluded.decision_action,decision_json=excluded.decision_json,
                       last_observed_at_utc=excluded.last_observed_at_utc,
                       evaluated_at_utc=excluded.evaluated_at_utc,
                       ai_started_at_utc=excluded.ai_started_at_utc,
                       ai_finished_at_utc=excluded.ai_finished_at_utc,
                       evaluation_started_at_utc=excluded.evaluation_started_at_utc,
                       evaluation_finished_at_utc=excluded.evaluation_finished_at_utc,
                       analysis_mode=excluded.analysis_mode,rule_id=excluded.rule_id,
                       novelty_status=excluded.novelty_status,
                       novelty_reason=excluded.novelty_reason,
                       material_fact_keys=excluded.material_fact_keys,
                       source_session=excluded.source_session,
                       received_session=excluded.received_session""",
                (
                    item.id,
                    item.content_version(),
                    event_id,
                    decision.action,
                    decision_json,
                    first_observed,
                    now,
                    now,
                    _iso(item.published_at_utc),
                    _iso(item.provider_received_at_utc) if item.provider_received_at_utc else None,
                    _iso(item.fetched_at_utc),
                    _iso(item.persisted_at_utc) if item.persisted_at_utc else None,
                    _iso_precise(ai_started_at) if ai_started_at else None,
                    _iso_precise(ai_finished_at) if ai_finished_at else None,
                    _iso_precise(evaluation_started_at or ai_started_at)
                    if (evaluation_started_at or ai_started_at)
                    else None,
                    _iso_precise(evaluation_finished_at or ai_finished_at)
                    if (evaluation_finished_at or ai_finished_at)
                    else None,
                    decision.analysis_mode,
                    decision.rule_id,
                    novelty.status if novelty else "not_applicable",
                    novelty.reason if novelty else None,
                    json.dumps(list(novelty.material_fact_keys) if novelty else []),
                    safe_news_session(item.published_at_utc),
                    safe_news_session(
                        item.provider_received_at_utc
                        or item.persisted_at_utc
                        or item.fetched_at_utc
                    ),
                ),
            )
            if event_id:
                observed_story = conn.execute(
                    "SELECT all_providers,article_ids FROM event_state WHERE event_id=?",
                    (event_id,),
                ).fetchone()
                if observed_story is not None:
                    providers = set(json.loads(observed_story["all_providers"] or "[]"))
                    providers.add(item.provider)
                    articles = set(json.loads(observed_story["article_ids"] or "[]"))
                    articles.add(item.id)
                    conn.execute(
                        "UPDATE event_state SET all_providers=?,article_ids=?,"
                        "official_confirmation_at_utc=COALESCE(official_confirmation_at_utc,?) "
                        "WHERE event_id=?",
                        (json.dumps(sorted(providers)), json.dumps(sorted(articles)),
                         now if item.official_source is True else None, event_id),
                    )
            if (
                decision.action not in {"BREAKING", "MATERIAL_UPDATE"}
                or not event_id
                or not message_text
            ):
                return None
            event = conn.execute(
                "SELECT * FROM event_state WHERE event_id=?", (event_id,)
            ).fetchone()
            if event is None:
                revision = 1
                conn.execute(
                    """INSERT INTO event_state(
                           event_id,material_revision,fact_hash,primary_symbols,related_symbols,
                           event_type,fact_summary,decision_json,evidence_ids,
                           first_observed_at_utc,updated_at_utc,primary_article_id,
                           analysis_mode,ai_update_status,material_fact_keys,source_status,
                           session,first_seen_provider,all_providers,article_ids,
                           official_confirmation_at_utc
                       ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        event_id,
                        revision,
                        fact_hash,
                        json.dumps(decision.primary_symbols),
                        json.dumps(decision.related_symbols),
                        decision.event_type,
                        decision.new_fact_zh,
                        decision_json,
                        json.dumps(decision.evidence_ids),
                        now,
                        now,
                        item.id,
                        decision.analysis_mode,
                        "pending" if decision.analysis_mode == "rule_fallback" else "complete",
                        json.dumps(list(novelty.material_fact_keys) if novelty else []),
                        decision.status_label,
                        safe_news_session(
                            item.provider_received_at_utc
                            or item.persisted_at_utc
                            or item.fetched_at_utc
                        ),
                        item.provider,
                        json.dumps([item.provider]),
                        json.dumps([item.id]),
                        now if item.official_source is True else None,
                    ),
                )
                reply_to = None
            else:
                if event["fact_hash"] == fact_hash or decision.action != "MATERIAL_UPDATE":
                    conn.execute(
                        "UPDATE article_state SET decision_action='SILENT' WHERE article_id=?",
                        (item.id,),
                    )
                    return None
                revision = int(event["material_revision"]) + 1
                reply_to = event["first_message_id"]
                try:
                    accumulated_facts = {
                        str(value)
                        for value in json.loads(event["material_fact_keys"] or "[]")
                    }
                except (TypeError, ValueError, json.JSONDecodeError):
                    accumulated_facts = set()
                if novelty is not None:
                    accumulated_facts.update(novelty.material_fact_keys)
                source_status = (
                    "已确认"
                    if decision.status_label == "已确认" or event["source_status"] == "已确认"
                    else decision.status_label
                )
                conn.execute(
                    """UPDATE event_state SET material_revision=?,fact_hash=?,primary_symbols=?,
                           related_symbols=?,event_type=?,fact_summary=?,decision_json=?,
                           evidence_ids=?,updated_at_utc=?,primary_article_id=?,
                           analysis_mode=?,ai_update_status=?,material_fact_keys=?,
                           source_status=?,session=? WHERE event_id=?""",
                    (
                        revision,
                        fact_hash,
                        json.dumps(decision.primary_symbols),
                        json.dumps(decision.related_symbols),
                        decision.event_type,
                        decision.new_fact_zh,
                        decision_json,
                        json.dumps(decision.evidence_ids),
                        now,
                        item.id,
                        decision.analysis_mode,
                        "pending" if decision.analysis_mode == "rule_fallback" else "complete",
                        json.dumps(sorted(accumulated_facts)),
                        source_status,
                        safe_news_session(
                            item.provider_received_at_utc
                            or item.persisted_at_utc
                            or item.fetched_at_utc
                        ),
                        event_id,
                    ),
                )
                conn.execute(
                    "UPDATE event_state SET latest_material_update_at_utc=? WHERE event_id=?",
                    (now, event_id),
                )
                conn.execute(
                    """UPDATE outbox SET status='expired_or_suppressed',
                              next_attempt_at_utc=NULL,
                              last_error_code='superseded_by_material_revision'
                       WHERE event_id=? AND material_revision < ?
                         AND status IN ('pending','retry_wait')""",
                    (event_id, revision),
                )
            outbox_id = hashlib.sha256(
                f"{event_id}|{revision}|telegram|{destination}".encode("utf-8")
            ).hexdigest()
            muted_symbols = sorted(
                set(decision.primary_symbols)
                & (
                    self._muted_tickers_from_conn(conn)
                    | set(normalize_tickers(muted_tickers))
                )
            )
            destination_disabled = conn.execute(
                "SELECT 1 FROM worker_meta WHERE key=?",
                (f"disabled_destination:{destination}",),
            ).fetchone()
            suppression_reason = None
            if muted_symbols:
                outbox_status = "expired_or_suppressed"
                suppression_reason = f"muted_ticker:{','.join(muted_symbols)}"
            else:
                outbox_status = (
                    "failed_permanent"
                    if enqueue and destination_disabled is not None
                    else "pending" if enqueue else "expired_or_suppressed"
                )
            conn.execute(
                """INSERT OR IGNORE INTO outbox(
                       id,event_id,material_revision,channel,destination_key,message_text,
                       operation,target_message_id,decision_json,reply_to_message_id,
                       status,next_attempt_at_utc,created_at_utc,last_error_code
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    outbox_id,
                    event_id,
                    revision,
                    "telegram",
                    destination,
                    message_text,
                    "send",
                    None,
                    decision_json,
                    reply_to,
                    outbox_status,
                    now if outbox_status == "pending" else None,
                    now,
                    suppression_reason,
                ),
            )
        return outbox_id

    def recover_interrupted_sends(self) -> int:
        now = _iso(self.clock())
        with self.connect() as conn:
            cursor = conn.execute(
                """UPDATE outbox SET status='delivery_unknown',next_attempt_at_utc=?,
                       last_error_code='worker_interrupted_after_claim'
                   WHERE status='sending'""",
                (now,),
            )
        return max(0, cursor.rowcount)

    def fallback_events_pending_ai(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT event_id,primary_article_id,first_message_id,decision_json,material_revision
                   FROM event_state
                   WHERE analysis_mode='rule_fallback' AND ai_update_status='pending'
                     AND first_message_id IS NOT NULL AND primary_article_id IS NOT NULL
                   ORDER BY updated_at_utc ASC LIMIT ?""",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_ai_update_checked(self, event_id: str, status: str, *, expected_revision: int | None = None) -> None:
        allowed = {"pending", "queued", "complete", "no_material_change", "failed"}
        value = status if status in allowed else "failed"
        with self.connect() as conn:
            conn.execute(
                "UPDATE event_state SET ai_update_status=?,updated_at_utc=? WHERE event_id=?"
                + (" AND material_revision=?" if expected_revision is not None else ""),
                (value, _iso(self.clock()), event_id) + ((expected_revision,) if expected_revision is not None else ()),
            )

    def queue_ai_enrichment_edit(
        self,
        *,
        item: NewsItem,
        decision: AlertDecision,
        event_id: str,
        message_text: str,
        destination: str,
        enqueue: bool,
        muted_tickers: Iterable[str] = (),
        expected_revision: int | None = None,
    ) -> str | None:
        if (
            decision.analysis_mode != "ai"
            or decision.action not in {"BREAKING", "MATERIAL_UPDATE"}
            or not decision.material_change_from_previous
            or not message_text
        ):
            self.mark_ai_update_checked(event_id, "no_material_change", expected_revision=expected_revision)
            return None
        now = _iso(self.clock())
        decision_json = json.dumps(decision.model_dump(), ensure_ascii=False, sort_keys=True)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            event = conn.execute(
                "SELECT * FROM event_state WHERE event_id=?", (event_id,)
            ).fetchone()
            if event is None or event["first_message_id"] is None:
                return None
            if expected_revision is not None:
                article = conn.execute("SELECT content_version FROM article_state WHERE article_id=?", (item.id,)).fetchone()
                if (int(event["material_revision"]) != expected_revision
                        or event["primary_article_id"] != item.id
                        or article is None or article["content_version"] != item.content_version()):
                    return None
            previous = json.loads(event["decision_json"] or "{}")
            changed = any(
                str(previous.get(key) or "").strip() != str(decision.model_dump().get(key) or "").strip()
                for key in ("new_fact_zh", "fact_detail_zh", "why_it_matters_zh", "uncertainty_zh")
            )
            if not changed:
                conn.execute(
                    "UPDATE event_state SET ai_update_status='no_material_change',updated_at_utc=? WHERE event_id=?",
                    (now, event_id),
                )
                return None
            revision = int(event["material_revision"]) + 1
            outbox_id = hashlib.sha256(
                f"{event_id}|{revision}|telegram-edit|{destination}".encode("utf-8")
            ).hexdigest()
            destination_disabled = conn.execute(
                "SELECT 1 FROM worker_meta WHERE key=?",
                (f"disabled_destination:{destination}",),
            ).fetchone()
            muted_symbols = sorted(
                set(decision.primary_symbols)
                & (
                    self._muted_tickers_from_conn(conn)
                    | set(normalize_tickers(muted_tickers))
                )
            )
            suppression_reason = (
                f"muted_ticker:{','.join(muted_symbols)}" if muted_symbols else None
            )
            status = (
                "expired_or_suppressed"
                if muted_symbols
                else (
                    "failed_permanent"
                    if enqueue and destination_disabled is not None
                    else "pending" if enqueue else "expired_or_suppressed"
                )
            )
            conn.execute(
                """INSERT OR IGNORE INTO outbox(
                       id,event_id,material_revision,channel,destination_key,message_text,
                       operation,target_message_id,decision_json,reply_to_message_id,
                       status,next_attempt_at_utc,created_at_utc,last_error_code
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    outbox_id,
                    event_id,
                    revision,
                    "telegram",
                    destination,
                    message_text,
                    "edit",
                    int(event["first_message_id"]),
                    decision_json,
                    None,
                    status,
                    now if status == "pending" else None,
                    now,
                    suppression_reason,
                ),
            )
            conn.execute(
                "UPDATE event_state SET ai_update_status='queued',updated_at_utc=? WHERE event_id=?",
                (now, event_id),
            )
        return outbox_id

    def _meta_value(
        self, conn: sqlite3.Connection, key: str, default: str | None = None
    ) -> str | None:
        row = conn.execute(
            "SELECT value FROM worker_meta WHERE key=?", (key,)
        ).fetchone()
        return str(row["value"]) if row is not None else default

    def _set_meta(
        self, conn: sqlite3.Connection, key: str, value: str, now: str | None = None
    ) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO worker_meta(key,value,updated_at_utc) VALUES(?,?,?)",
            (key, value, now or _iso(self.clock())),
        )

    def _muted_tickers_from_conn(self, conn: sqlite3.Connection) -> set[str]:
        raw = self._meta_value(conn, _MARKET_MUTED_TICKERS_KEY, "[]") or "[]"
        try:
            values = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            values = []
        return set(normalize_tickers(values if isinstance(values, list) else []))

    def market_kill_switch_active(self) -> bool:
        with self.connect() as conn:
            value = self._meta_value(conn, _MARKET_KILL_SWITCH_KEY, "false")
        return str(value).lower() in {"1", "true", "yes", "on"}

    def set_market_kill_switch(self, active: bool) -> None:
        now = _iso(self.clock())
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._set_meta(conn, _MARKET_KILL_SWITCH_KEY, "true" if active else "false", now)

    def set_kill_switch(self, active: bool) -> None:
        self.set_market_kill_switch(active)

    def muted_tickers(self) -> tuple[str, ...]:
        with self.connect() as conn:
            return tuple(sorted(self._muted_tickers_from_conn(conn)))

    def set_muted_tickers(self, tickers: Iterable[str]) -> tuple[str, ...]:
        values = normalize_tickers(tickers)
        now = _iso(self.clock())
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._set_meta(
                conn,
                _MARKET_MUTED_TICKERS_KEY,
                json.dumps(list(values), ensure_ascii=False),
                now,
            )
        return values

    def mute_ticker(self, ticker: str) -> tuple[str, ...]:
        values = set(normalize_tickers(ticker))
        if not values:
            raise ValueError("ticker must not be blank")
        now = _iso(self.clock())
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            values.update(self._muted_tickers_from_conn(conn))
            result = tuple(sorted(values))
            self._set_meta(
                conn,
                _MARKET_MUTED_TICKERS_KEY,
                json.dumps(list(result), ensure_ascii=False),
                now,
            )
        return result

    def unmute_ticker(self, ticker: str) -> tuple[str, ...]:
        values = set(normalize_tickers(ticker))
        if not values:
            raise ValueError("ticker must not be blank")
        now = _iso(self.clock())
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            result = tuple(sorted(self._muted_tickers_from_conn(conn) - values))
            self._set_meta(
                conn,
                _MARKET_MUTED_TICKERS_KEY,
                json.dumps(list(result), ensure_ascii=False),
                now,
            )
        return result

    def is_ticker_muted(self, ticker: str) -> bool:
        return str(ticker).strip().upper() in set(self.muted_tickers())

    def arm_market_canary(self) -> None:
        now = _iso(self.clock())
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._set_meta(conn, _MARKET_CANARY_MODE_KEY, "true", now)
            self._set_meta(conn, _MARKET_CANARY_ARMED_KEY, "true", now)
            self._set_meta(conn, _MARKET_CANARY_ARMED_AT_KEY, now, now)
            self._set_meta(conn, _MARKET_CANARY_CONSUMED_AT_KEY, "", now)

    def arm_canary(self) -> None:
        self.arm_market_canary()

    def set_market_continuous_delivery(self) -> None:
        now = _iso(self.clock())
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._set_meta(conn, _MARKET_KILL_SWITCH_KEY, "false", now)
            self._set_meta(conn, _MARKET_CANARY_MODE_KEY, "false", now)
            self._set_meta(conn, _MARKET_CANARY_ARMED_KEY, "false", now)

    def disarm_market_canary(self) -> None:
        now = _iso(self.clock())
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._set_meta(conn, _MARKET_CANARY_MODE_KEY, "true", now)
            self._set_meta(conn, _MARKET_CANARY_ARMED_KEY, "false", now)

    def disarm_canary(self) -> None:
        self.disarm_market_canary()

    def market_canary_status(self) -> dict[str, Any]:
        with self.connect() as conn:
            mode = self._meta_value(conn, _MARKET_CANARY_MODE_KEY, "false")
            armed = self._meta_value(conn, _MARKET_CANARY_ARMED_KEY, "false")
            return {
                "mode": str(mode).lower() in {"1", "true", "yes", "on"},
                "armed": str(armed).lower() in {"1", "true", "yes", "on"},
                "armed_at_utc": self._meta_value(conn, _MARKET_CANARY_ARMED_AT_KEY),
                "consumed_at_utc": self._meta_value(
                    conn, _MARKET_CANARY_CONSUMED_AT_KEY
                )
                or None,
            }

    def market_effective_mode(self, configured_mode: str) -> str:
        if configured_mode != "live":
            return configured_mode
        with self.connect() as conn:
            kill = self._meta_value(conn, _MARKET_KILL_SWITCH_KEY, "false")
            canary_mode = self._meta_value(conn, _MARKET_CANARY_MODE_KEY, "false")
            canary_armed = self._meta_value(conn, _MARKET_CANARY_ARMED_KEY, "false")
        bool_value = lambda value: str(value).lower() in {"1", "true", "yes", "on"}
        if bool_value(kill) or (bool_value(canary_mode) and not bool_value(canary_armed)):
            return "shadow"
        return "live"

    def market_control_snapshot(self) -> dict[str, Any]:
        now_value = self.clock()
        day = now_value.astimezone(timezone.utc).date().isoformat()
        with self.connect() as conn:
            bool_meta = lambda key, default="false": str(
                self._meta_value(conn, key, default)
            ).lower() in {"1", "true", "yes", "on"}
            budget = conn.execute(
                "SELECT attempts FROM market_send_budget WHERE utc_day=?", (day,)
            ).fetchone()
            return {
                "kill_switch": bool_meta(_MARKET_KILL_SWITCH_KEY),
                "muted_tickers": sorted(self._muted_tickers_from_conn(conn)),
                "canary": {
                    "mode": bool_meta(_MARKET_CANARY_MODE_KEY),
                    "armed": bool_meta(_MARKET_CANARY_ARMED_KEY),
                    "armed_at_utc": self._meta_value(
                        conn, _MARKET_CANARY_ARMED_AT_KEY
                    ),
                    "consumed_at_utc": self._meta_value(
                        conn, _MARKET_CANARY_CONSUMED_AT_KEY
                    )
                    or None,
                },
                "utc_day": day,
                "daily_attempts": int(budget["attempts"]) if budget else 0,
            }

    def authorize_market_attempt(
        self,
        item: OutboxItem,
        *,
        configured_mode: str,
        daily_limit: int | None,
        muted_tickers: Iterable[str] = (),
    ) -> MarketAttemptGate:
        if configured_mode != "live":
            return MarketAttemptGate(False, "mode_not_live", configured_mode, 0)
        now_value = self.clock()
        now = _iso(now_value)
        day = now_value.astimezone(timezone.utc).date().isoformat()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT status,decision_json FROM outbox WHERE id=?", (item.id,)
            ).fetchone()
            if row is None or row["status"] != "sending":
                return MarketAttemptGate(False, "not_claimed", "live", 0)

            def bool_meta(key: str, default: str = "false") -> bool:
                value = self._meta_value(conn, key, default)
                return str(value).lower() in {"1", "true", "yes", "on"}

            if bool_meta(_MARKET_KILL_SWITCH_KEY):
                return MarketAttemptGate(False, "kill_switch", "shadow", 0)

            try:
                decision_payload = json.loads(row["decision_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                decision_payload = {}
            primary_symbols = (
                decision_payload.get("primary_symbols", [])
                if isinstance(decision_payload, dict)
                else []
            )
            muted_symbols = sorted(
                set(normalize_tickers(primary_symbols if isinstance(primary_symbols, list) else []))
                & (
                    self._muted_tickers_from_conn(conn)
                    | set(normalize_tickers(muted_tickers))
                )
            )
            if muted_symbols:
                return MarketAttemptGate(
                    False,
                    f"muted_ticker:{','.join(muted_symbols)}",
                    "live",
                    0,
                )

            canary_mode = bool_meta(_MARKET_CANARY_MODE_KEY)
            canary_armed = bool_meta(_MARKET_CANARY_ARMED_KEY)
            if canary_mode and not canary_armed:
                return MarketAttemptGate(False, "canary_spent", "shadow", 0)

            budget_row = conn.execute(
                "SELECT attempts FROM market_send_budget WHERE utc_day=?", (day,)
            ).fetchone()
            attempts = int(budget_row["attempts"]) if budget_row else 0
            if daily_limit is not None:
                limit = int(daily_limit)
                if limit <= 0:
                    return MarketAttemptGate(False, "daily_limit_disabled", "shadow", attempts)
                if attempts >= limit:
                    return MarketAttemptGate(False, "daily_limit_reached", "live", attempts)
            conn.execute(
                """INSERT INTO market_send_budget(utc_day,attempts,updated_at_utc)
                   VALUES(?,?,?) ON CONFLICT(utc_day) DO UPDATE SET
                   attempts=excluded.attempts,updated_at_utc=excluded.updated_at_utc""",
                (day, attempts + 1, now),
            )
            attempts += 1
            if canary_mode:
                self._set_meta(conn, _MARKET_CANARY_ARMED_KEY, "false", now)
                self._set_meta(conn, _MARKET_CANARY_CONSUMED_AT_KEY, now, now)
            return MarketAttemptGate(
                True,
                None,
                "shadow" if canary_mode else "live",
                attempts,
            )

    def outbox_status(self, outbox_id: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT status FROM outbox WHERE id=?", (outbox_id,)
            ).fetchone()
        return str(row["status"]) if row is not None else None

    def resolve_blocked_market_attempt(self, item: OutboxItem, reason: str) -> None:
        now = _iso(self.clock())
        status = "pending" if reason == "kill_switch" else "expired_or_suppressed"
        with self.connect() as conn:
            conn.execute(
                """UPDATE outbox SET status=?,next_attempt_at_utc=?,attempted_at_utc=NULL,
                          last_error_code=? WHERE id=? AND status='sending'""",
                (
                    status,
                    now if status == "pending" else None,
                    f"market_gate:{reason}",
                    item.id,
                ),
            )

    @staticmethod
    def _digest_metadata(raw: str | dict) -> dict:
        payload = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(payload, dict):
            raise ValueError("invalid_digest_metadata")
        for key in ("source_ids", "primary_symbols"):
            values = payload.get(key)
            if not isinstance(values, list) or any(
                not isinstance(v, str) or not v.strip() for v in values
            ):
                raise ValueError("invalid_digest_metadata:" + key)
        versions = payload.get("content_versions")
        if not isinstance(versions, dict) or set(versions) != set(payload["source_ids"]) or any(
            not isinstance(v, str) or not v for v in versions.values()
        ):
            raise ValueError("invalid_digest_metadata:content_versions")
        for key in ("local_day", "timezone", "as_of", "start", "audit_path"):
            if not isinstance(payload.get(key), str) or not payload[key].strip():
                raise ValueError("invalid_digest_metadata:" + key)
        date.fromisoformat(payload["local_day"])
        tz = ZoneInfo(payload["timezone"])
        times = [datetime.fromisoformat(payload[k].replace("Z", "+00:00")) for k in ("start", "as_of")]
        if any(t.tzinfo is None for t in times) or times[0] > times[1]:
            raise ValueError("invalid_digest_metadata:window")
        if times[1].astimezone(tz).date().isoformat() != payload["local_day"]:
            raise ValueError("invalid_digest_metadata:local_day")
        return payload

    def enqueue_digest(self, *, edition_id: str, message_text: str,
                       destination: str, metadata: dict) -> str:
        if not isinstance(edition_id, str) or not edition_id.strip():
            raise ValueError("invalid_digest_edition")
        if not isinstance(message_text, str) or not message_text.strip() or not destination:
            raise ValueError("invalid_digest_message")
        payload = self._digest_metadata(metadata)
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
        event_id = "digest:" + edition_id
        outbox_id = hashlib.sha256(f"{event_id}|1|telegram_digest|{destination}".encode()).hexdigest()
        now = _iso(self.clock())
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            # An edition is immutable even when callers later change destination.
            existing = conn.execute("SELECT id FROM outbox WHERE event_id=? AND channel='telegram_digest'",
                                    (event_id,)).fetchone()
            if existing:
                return str(existing["id"])
            conn.execute("""INSERT OR IGNORE INTO outbox
                (id,event_id,material_revision,channel,destination_key,message_text,
                 decision_json,status,created_at_utc) VALUES(?,?,1,'telegram_digest',?,?,?,'pending',?)""",
                (outbox_id, event_id, destination, message_text, encoded, now))
            self._set_meta(conn, "digest_latest_metadata", encoded, now)
        return outbox_id

    def digest_edition(self, edition_id: str) -> dict | None:
        with self.connect() as conn:
            row = conn.execute("""SELECT id,status,attempts,decision_json,last_error_code FROM outbox
                WHERE event_id=? AND channel='telegram_digest' ORDER BY created_at_utc LIMIT 1""",
                ("digest:" + edition_id,)).fetchone()
        if row is None:
            return None
        return {"id": row["id"], "status": row["status"], "attempts": row["attempts"],
                "metadata": self._digest_metadata(row["decision_json"]), "reason": row["last_error_code"]}

    def last_digest_metadata(self) -> dict | None:
        with self.connect() as conn:
            raw = self._meta_value(conn, "digest_latest_metadata")
        return self._digest_metadata(raw) if raw else None

    def _digest_excluded_ids(self, conn: sqlite3.Connection, *, major_only: bool = False) -> set[str]:
        result: set[str] = set()
        rows = conn.execute("""SELECT e.primary_article_id,e.article_ids,e.evidence_ids,e.event_id,
                o.decision_json FROM outbox o LEFT JOIN event_state e ON e.event_id=o.event_id
                WHERE o.channel='telegram' AND o.status IN ('accepted','delivery_unknown','sending')""").fetchall()
        for row in rows:
            if row["primary_article_id"]:
                result.add(row["primary_article_id"])
            result.update(_json_tuple(row["article_ids"]))
            result.update(_json_tuple(row["evidence_ids"]))
            result.update(r[0] for r in conn.execute("SELECT article_id FROM article_state WHERE event_id=?", (row["event_id"],)))
            payload = json.loads(row["decision_json"] or "{}")
            if isinstance(payload, dict):
                result.update(_json_tuple(payload.get("evidence_ids")))
        if not major_only:
            for row in conn.execute("SELECT decision_json FROM outbox WHERE channel='telegram_digest' AND attempts>0"):
                result.update(self._digest_metadata(row[0])["source_ids"])
        return result

    def digest_excluded_article_ids(self) -> set[str]:
        with self.connect() as conn:
            return self._digest_excluded_ids(conn)

    def _claim_digest(self, *, timezone_name: str, destination: str,
                      muted_tickers: Iterable[str]) -> tuple[OutboxItem | None, str]:
        moment = self.clock()
        day = moment.astimezone(ZoneInfo(timezone_name)).date().isoformat()
        now = _iso(moment)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            truth = lambda key: str(self._meta_value(conn, key, "false")).lower() in {"1", "true", "yes", "on"}
            if truth(_MARKET_KILL_SWITCH_KEY):
                return None, "kill_switch"
            if truth(_MARKET_CANARY_MODE_KEY):
                return None, "digest_requires_continuous"
            budget_key = "digest_attempt_local_day:" + day
            if self._meta_value(conn, budget_key):
                return None, "digest_daily_limit_reached"
            rows = conn.execute("""SELECT * FROM outbox WHERE channel='telegram_digest'
                AND status='pending' AND attempts=0 ORDER BY created_at_utc DESC,id DESC""").fetchall()
            reason = "empty"
            for row in rows:
                try:
                    metadata = self._digest_metadata(row["decision_json"])
                    reason = ""
                    if metadata["local_day"] != day or metadata["timezone"] != timezone_name:
                        reason = "digest_expired_or_timezone_mismatch"
                    elif row["destination_key"] != destination:
                        reason = "digest_destination_mismatch"
                    elif self._meta_value(conn, "disabled_destination:" + destination) is not None:
                        reason = "disabled_destination"
                    elif set(normalize_tickers(metadata["primary_symbols"])) & (self._muted_tickers_from_conn(conn) | set(normalize_tickers(muted_tickers))):
                        reason = "muted_ticker"
                    elif set(metadata["source_ids"]) & self._digest_excluded_ids(conn):
                        reason = "digest_source_already_alerted"
                    elif row["operation"] != "send" or row["target_message_id"] is not None or row["reply_to_message_id"] is not None:
                        reason = "invalid_digest_operation"
                    else:
                        from app.alerts.telegram import split_telegram_text
                        if not row["message_text"].strip() or len(split_telegram_text(row["message_text"])) != 1:
                            reason = "digest_text_requires_single_message"
                except (ValueError, TypeError, KeyError):
                    reason = "invalid_digest_metadata"
                if reason:
                    conn.execute("UPDATE outbox SET status='expired_or_suppressed',last_error_code=? WHERE id=?",
                                 (reason, row["id"]))
                    continue
                self._set_meta(conn, budget_key, row["id"], now)
                conn.execute("""UPDATE outbox SET status='sending',attempts=1,
                    attempted_at_utc=?,next_attempt_at_utc=NULL WHERE id=?""", (now, row["id"]))
                return OutboxItem(id=row["id"], event_id=row["event_id"], material_revision=1,
                    destination_key=row["destination_key"], message_text=row["message_text"],
                    operation="send", target_message_id=None, decision_json=row["decision_json"],
                    reply_to_message_id=None, status_before_claim="pending", attempts=1,
                    unknown_retry_count=0, channel="telegram_digest"), "claimed"
            return None, reason

    def claim_due(self, channel: str = "telegram") -> OutboxItem | None:
        if channel != "telegram":
            raise ValueError("digest claims require the independent daily gate")
        now = _iso(self.clock())
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT * FROM outbox
                   WHERE channel=? AND (? != 'telegram_digest' OR attempts=0) AND (
                       status IN ('pending','retry_wait')
                       OR (? AND status='delivery_unknown' AND unknown_retry_count < 1)
                   ) AND (next_attempt_at_utc IS NULL OR next_attempt_at_utc <= ?)
                   ORDER BY CASE WHEN operation='send' AND attempts=0 AND status='pending' THEN 0 ELSE 1 END,
                            CASE WHEN operation='send' AND attempts=0 AND status='pending' THEN created_at_utc END DESC,
                            created_at_utc,id LIMIT 1""",
                (channel, channel, self.allow_unknown_retry, now),
            ).fetchone()
            if row is None:
                return None
            unknown_retry_count = int(row["unknown_retry_count"]) + (
                1 if row["status"] == "delivery_unknown" else 0
            )
            conn.execute(
                """UPDATE outbox SET status='sending',attempts=attempts+1,
                       unknown_retry_count=?,attempted_at_utc=?,next_attempt_at_utc=NULL
                   WHERE id=?""",
                (unknown_retry_count, now, row["id"]),
            )
            return OutboxItem(
                id=row["id"],
                event_id=row["event_id"],
                material_revision=int(row["material_revision"]),
                destination_key=row["destination_key"],
                message_text=row["message_text"],
                operation=row["operation"],
                target_message_id=row["target_message_id"],
                decision_json=row["decision_json"],
                reply_to_message_id=row["reply_to_message_id"],
                status_before_claim=row["status"],
                attempts=int(row["attempts"]) + 1,
                unknown_retry_count=unknown_retry_count,
                channel=row["channel"],
            )

    def complete_delivery(self, item: OutboxItem, result: SendResult) -> None:
        now = self.clock()
        receipts = [
            {"message_id": r.message_id, "accepted_at": r.accepted_at}
            for r in result.receipts
        ]
        message_id = receipts[-1]["message_id"] if receipts else None
        accepted_at = receipts[-1]["accepted_at"] if receipts else None
        next_attempt: str | None = None
        status = (
            "accepted" if result.status is DeliveryStatus.SENT else result.status.value
        )
        if result.status is DeliveryStatus.RETRY_WAIT:
            wait = max(1, int(result.retry_after or 60))
            next_attempt = _iso(now + timedelta(seconds=wait))
        elif result.status is DeliveryStatus.DELIVERY_UNKNOWN:
            next_attempt = _iso(now + timedelta(seconds=60))
        if item.channel == "telegram_digest":
            next_attempt = None
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """UPDATE outbox SET status=?,next_attempt_at_utc=?,accepted_at_utc=?,
                       message_id=?,receipts_json=?,last_error_code=? WHERE id=?""",
                (
                    status,
                    next_attempt,
                    accepted_at,
                    message_id,
                    json.dumps(receipts),
                    result.error,
                    item.id,
                ),
            )
            if (item.channel == "telegram" and result.status is DeliveryStatus.SENT
                    and message_id is not None):
                if item.operation == "edit" and item.decision_json:
                    try:
                        decision = AlertDecision.model_validate_json(item.decision_json)
                    except Exception:
                        decision = None
                    if decision is not None:
                        fact_hash = hashlib.sha256(
                            decision.new_fact_zh.encode("utf-8")
                        ).hexdigest()
                        conn.execute(
                            """UPDATE event_state SET material_revision=?,fact_hash=?,
                                   primary_symbols=?,related_symbols=?,event_type=?,fact_summary=?,
                                   decision_json=?,evidence_ids=?,analysis_mode='ai',
                                   ai_update_status='complete',updated_at_utc=?,latest_message_id=?
                               WHERE event_id=?""",
                            (
                                item.material_revision,
                                fact_hash,
                                json.dumps(decision.primary_symbols),
                                json.dumps(decision.related_symbols),
                                decision.event_type,
                                decision.new_fact_zh,
                                item.decision_json,
                                json.dumps(decision.evidence_ids),
                                _iso(now),
                                message_id,
                                item.event_id,
                            ),
                        )
                else:
                    conn.execute(
                        """UPDATE event_state SET
                               first_message_id=COALESCE(first_message_id,?),latest_message_id=?
                           WHERE event_id=?""",
                        (message_id, message_id, item.event_id),
                    )
            elif (
                result.status is DeliveryStatus.FAILED_PERMANENT
                and result.disable_destination
            ):
                key = f"disabled_destination:{item.destination_key}"
                conn.execute(
                    "INSERT OR REPLACE INTO worker_meta(key,value,updated_at_utc) VALUES(?,?,?)",
                    (key, result.error or "permanent_delivery_failure", _iso(now)),
                )
                conn.execute(
                    """UPDATE outbox SET status='failed_permanent',next_attempt_at_utc=NULL,
                              last_error_code=COALESCE(last_error_code,'destination_disabled_after_permanent_error')
                       WHERE destination_key=?
                         AND status IN ('pending','retry_wait','delivery_unknown')""",
                    (item.destination_key,),
                )

    def acquire_lease(self, name: str, owner: str, ttl_seconds: int = 60) -> bool:
        now = self.clock()
        expires = _iso(now + timedelta(seconds=max(5, ttl_seconds)))
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT owner,expires_at_utc FROM worker_lease WHERE name=?", (name,)
            ).fetchone()
            active = row is not None and (_parse(row["expires_at_utc"]) or now) > now
            if active and row["owner"] != owner:
                return False
            conn.execute(
                "INSERT OR REPLACE INTO worker_lease(name,owner,expires_at_utc) VALUES(?,?,?)",
                (name, owner, expires),
            )
        return True

    def release_lease(self, name: str, owner: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM worker_lease WHERE name=? AND owner=?", (name, owner))

    def reserve_ai_budget(self, *, call_limit: int, token_limit: int, tokens: int) -> bool:
        if call_limit <= 0 or token_limit <= 0:
            return False
        now = self.clock()
        day = now.astimezone(timezone.utc).date().isoformat()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM ai_budget WHERE utc_day=?", (day,)).fetchone()
            calls = int(row["calls"]) if row else 0
            used = int(row["estimated_tokens"]) if row else 0
            if calls + 1 > call_limit or used + tokens > token_limit:
                return False
            conn.execute(
                """INSERT INTO ai_budget(utc_day,calls,estimated_tokens,updated_at_utc)
                   VALUES(?,?,?,?) ON CONFLICT(utc_day) DO UPDATE SET
                   calls=excluded.calls,estimated_tokens=excluded.estimated_tokens,
                   updated_at_utc=excluded.updated_at_utc""",
                (day, calls + 1, used + tokens, _iso(now)),
            )
        return True

    def heartbeat(self, *, mode: str, provider_status: dict[str, Any] | None = None) -> None:
        now = _iso(self.clock())
        values = {
            "last_heartbeat_at_utc": now,
            "actual_mode": str(mode),
            "provider_status_json": json.dumps(
                provider_status or {}, ensure_ascii=False, sort_keys=True, default=str
            ),
        }
        with self.connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO worker_meta(key,value,updated_at_utc) VALUES(?,?,?)",
                [(key, value, now) for key, value in values.items()],
            )

    def record_channel_test(
        self,
        *,
        message_id: int,
        sent_at_utc: str,
        edit_succeeded: bool,
        edited_at_utc: str | None,
        long_text_split_verified: bool,
    ) -> None:
        """Persist non-secret evidence for the explicitly authorized channel test."""
        now = _iso(self.clock())
        payload = {
            "message_id": int(message_id),
            "sent_at_utc": sent_at_utc,
            "edit_succeeded": bool(edit_succeeded),
            "edited_at_utc": edited_at_utc,
            "long_text_split_verified": bool(long_text_split_verified),
        }
        with self.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO worker_meta(key,value,updated_at_utc) VALUES(?,?,?)",
                ("telegram_channel_test_json", json.dumps(payload, sort_keys=True), now),
            )

    def latency_audit(self, limit: int = 200) -> list[dict[str, Any]]:
        """Return explicit stage timestamps/durations without inventing missing provider time."""
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT a.article_id,a.event_id,a.source_published_at_utc,
                          a.provider_received_at_utc,a.persisted_at_utc,
                          a.collector_received_at_utc,a.evaluation_started_at_utc,
                          a.evaluation_finished_at_utc,a.ai_started_at_utc,
                          a.ai_finished_at_utc,a.analysis_mode,
                          o.created_at_utc,o.attempted_at_utc,o.accepted_at_utc,
                          o.operation,o.status
                   FROM event_state e
                   JOIN article_state a ON a.article_id=e.primary_article_id
                   LEFT JOIN outbox o ON o.event_id=e.event_id
                   ORDER BY COALESCE(o.created_at_utc,a.evaluated_at_utc) DESC
                   LIMIT ?""",
                (max(1, min(int(limit), 2000)),),
            ).fetchall()

        def delta(end: str | None, start: str | None) -> float | None:
            end_dt, start_dt = _parse(end), _parse(start)
            return (end_dt - start_dt).total_seconds() if end_dt and start_dt else None

        output: list[dict[str, Any]] = []
        for row in rows:
            ingested = row["persisted_at_utc"] or row["collector_received_at_utc"]
            queued_at = (
                row["created_at_utc"]
                if row["status"] != "expired_or_suppressed"
                else None
            )
            output.append(
                {
                    "article_id": row["article_id"],
                    "event_id": row["event_id"],
                    "analysis_mode": row["analysis_mode"],
                    "source_published_at": row["source_published_at_utc"],
                    "provider_received_at": row["provider_received_at_utc"],
                    "our_ingested_at": ingested,
                    "evaluation_started_at": row["evaluation_started_at_utc"],
                    "evaluation_finished_at": row["evaluation_finished_at_utc"],
                    "telegram_queued_at": queued_at,
                    "telegram_attempted_at": row["attempted_at_utc"],
                    "telegram_sent_at": row["accepted_at_utc"],
                    "provider_latency": delta(
                        row["provider_received_at_utc"], row["source_published_at_utc"]
                    ),
                    "ingestion_latency": delta(
                        ingested, row["provider_received_at_utc"]
                    ),
                    "ai_latency": delta(
                        row["ai_finished_at_utc"], row["ai_started_at_utc"]
                    ),
                    "queue_latency": delta(row["accepted_at_utc"], queued_at),
                    "total_latency": delta(row["accepted_at_utc"], row["source_published_at_utc"]),
                    "operation": row["operation"],
                    "status": row["status"],
                }
            )
        return output

    def merge_observation_sources(self, observations: list[tuple[str, str, str]]) -> int:
        """Attach same-URL provider identities to existing Stories without creating alerts."""
        by_canonical: dict[str, list[tuple[str, str]]] = {}
        for canonical_id, article_id, provider in observations:
            by_canonical.setdefault(canonical_id, []).append((article_id, provider))
        changed = 0
        with self.connect() as conn:
            stories = conn.execute(
                "SELECT event_id,primary_article_id,article_ids,all_providers "
                "FROM event_state"
            ).fetchall()
            for story in stories:
                ids = set(json.loads(story["article_ids"] or "[]"))
                if story["primary_article_id"]:
                    ids.add(story["primary_article_id"])
                providers = set(json.loads(story["all_providers"] or "[]"))
                old_ids = set(ids)
                old_providers = set(providers)
                for canonical_id in list(ids):
                    for article_id, provider in by_canonical.get(canonical_id, []):
                        ids.add(article_id)
                        providers.add(provider)
                if ids != old_ids or providers != old_providers:
                    conn.execute(
                        "UPDATE event_state SET article_ids=?,all_providers=? WHERE event_id=?",
                        (json.dumps(sorted(ids)), json.dumps(sorted(providers)), story["event_id"]),
                    )
                    changed += 1
        return changed

    # ---- judgement memory -------------------------------------------------
    def record_judgement(self, *, article_id: str, action: str, analysis_mode: str,
                         new_fact: str, event_key: str | None = None,
                         review_verdict: str | None = None,
                         review_issues: list[dict] | None = None) -> None:
        now = _iso(self.clock())
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO judgement_log(article_id,event_key,action,analysis_mode,new_fact_zh,
                       review_verdict,review_issues,created_at_utc,updated_at_utc)
                   VALUES(?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(article_id) DO UPDATE SET
                       action=excluded.action, analysis_mode=excluded.analysis_mode,
                       new_fact_zh=excluded.new_fact_zh, review_verdict=excluded.review_verdict,
                       review_issues=excluded.review_issues, updated_at_utc=excluded.updated_at_utc""",
                (article_id, event_key, action, analysis_mode, (new_fact or '')[:500],
                 review_verdict, json.dumps(review_issues or [], ensure_ascii=False), now, now))

    def record_verification(self, *, article_id: str, subject: str = '', role: str = '',
                            stage: str = '', amount: str = '', unit: str = '',
                            basis: str = 'unknown', evidence_quote: str = '',
                            published_at_utc: str | None = None,
                            first_seen_at_utc: str | None = None,
                            story_id: str | None = None) -> None:
        now = _iso(self.clock())
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO fact_verification(article_id,subject,role,stage,amount,unit,basis,
                       evidence_quote,published_at_utc,first_seen_at_utc,story_id,updated_at_utc)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(article_id) DO UPDATE SET
                       subject=excluded.subject, role=excluded.role, stage=excluded.stage,
                       amount=excluded.amount, unit=excluded.unit, basis=excluded.basis,
                       evidence_quote=excluded.evidence_quote, updated_at_utc=excluded.updated_at_utc""",
                (article_id, subject, role, stage, amount, unit, basis,
                 (evidence_quote or '')[:500], published_at_utc, first_seen_at_utc, story_id, now))

    def label_judgement(self, article_id: str, label: str, note: str = '') -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE judgement_log SET human_label=?, human_note=?, updated_at_utc=? WHERE article_id=?",
                (label, note[:300], _iso(self.clock()), article_id))
            return cur.rowcount > 0

    def record_ai_call(self, *, purpose: str, status: str, article_id: str | None = None,
                       model: str | None = None, input_tokens: int = 0,
                       output_tokens: int = 0, latency_ms: int | None = None,
                       error_code: str | None = None, http_status: int | None = None,
                       request_key: str | None = None, at_utc: str | None = None,
                       detail: str | None = None, **extra: object) -> None:
        """Append one AI call record. Never raises into the worker.

        `detail` and any `**extra` keyword are accepted on purpose: the review path
        passes diagnostic text, and a strict signature once made every review log line
        fail with TypeError that a bare `except` swallowed — the whole review column went
        missing while the calls were billed (2026-11-27).
        """
        try:
            with self.connect() as conn:
                conn.execute(
                    "INSERT INTO ai_call_log(at_utc,article_id,purpose,model,input_tokens,"
                    "output_tokens,latency_ms,status,error_code,http_status,request_key) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (at_utc or _iso(self.clock()), article_id, str(purpose), model,
                     int(input_tokens or 0), int(output_tokens or 0), latency_ms,
                     str(status), error_code, http_status, request_key))
                conn.commit()
        except Exception:
            logging.getLogger(__name__).info('ai_call_log write skipped')


    def snapshot(self) -> dict[str, Any]:
        with self.connect() as conn:
            outbox = {
                row["status"]: int(row["n"])
                for row in conn.execute(
                    "SELECT status,count(*) AS n FROM outbox GROUP BY status"
                ).fetchall()
            }
            articles = int(
                conn.execute("SELECT count(*) AS n FROM article_state").fetchone()["n"]
            )
            oldest = conn.execute(
                """SELECT min(created_at_utc) AS value FROM outbox
                   WHERE status IN ('pending','retry_wait','delivery_unknown')"""
            ).fetchone()["value"]
            last_accepted = conn.execute(
                "SELECT max(accepted_at_utc) AS value FROM outbox WHERE status='accepted'"
            ).fetchone()["value"]
            article_times = conn.execute(
                """SELECT max(collector_received_at_utc) AS received,
                          max(evaluated_at_utc) AS evaluated
                   FROM article_state"""
            ).fetchone()
            review_pending = int(
                conn.execute(
                    "SELECT count(*) AS n FROM article_state WHERE decision_action='REVIEW_PENDING'"
                ).fetchone()["n"]
            )
            analysis_counts = {
                row["analysis_mode"]: int(row["n"])
                for row in conn.execute(
                    "SELECT analysis_mode,count(*) AS n FROM article_state GROUP BY analysis_mode"
                ).fetchall()
            }
            novelty_counts = {
                row["novelty_status"]: int(row["n"])
                for row in conn.execute(
                    "SELECT novelty_status,count(*) AS n FROM article_state "
                    "GROUP BY novelty_status"
                ).fetchall()
            }
            budget = conn.execute(
                "SELECT utc_day,calls,estimated_tokens FROM ai_budget ORDER BY utc_day DESC LIMIT 1"
            ).fetchone()
            meta = {
                row["key"]: row["value"]
                for row in conn.execute(
                    """SELECT key,value FROM worker_meta WHERE key IN (
                           'last_heartbeat_at_utc','actual_mode','provider_status_json',
                           'telegram_channel_test_json'
                       )"""
                ).fetchall()
            }
        return {
            "articles": articles,
            "outbox": outbox,
            "review_pending": review_pending,
            "analysis_modes": analysis_counts,
            "novelty": novelty_counts,
            "oldest_pending_at_utc": oldest,
            "last_accepted_at_utc": last_accepted,
            "latest_collector_received_at_utc": article_times["received"],
            "latest_evaluated_at_utc": article_times["evaluated"],
            "ai_budget": dict(budget) if budget is not None else None,
            "market_controls": self.market_control_snapshot(),
            "last_heartbeat_at_utc": meta.get("last_heartbeat_at_utc"),
            "actual_mode": meta.get("actual_mode", "not_started"),
            "provider_status": json.loads(meta.get("provider_status_json", "{}")),
            "telegram_channel_test": json.loads(
                meta.get("telegram_channel_test_json", "null")
            ),
        }
