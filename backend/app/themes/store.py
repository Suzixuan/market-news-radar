"""TTE 派生持久化（独立 ``themes.sqlite``）。

- 只在本派生库初始化；不迁移、不建表、不写任何生产 ``market.db`` / ``state.sqlite``。
- 使用现有 SQLite + 轻量事务惯例（``BEGIN IMMEDIATE`` + 幂等 upsert），不引入新数据库/框架/依赖。
- 幂等：每个 run 使用独立 ``replay_epoch``；同一 epoch 内所有 upsert 幂等，
  重复 replay 不新增 History 行，也不删除其它 epoch 的行（历史 run 保留）。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from app.themes.models import (
    ArticleRecord,
    Contribution,
    StoryView,
    Verdict,
    json_dumps,
    parse_iso,
    to_iso,
    utc_now,
)

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tte_meta (
    key            TEXT PRIMARY KEY,
    value          TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tte_articles (
    replay_epoch      TEXT NOT NULL,
    article_id        TEXT NOT NULL,
    theme_id          TEXT NOT NULL,
    story_id          TEXT NOT NULL,
    provider          TEXT NOT NULL,
    transport_source  TEXT NOT NULL,
    url               TEXT,
    canonical_url     TEXT,
    published_at_utc  TEXT,
    known_at          TEXT,
    known_at_basis    TEXT NOT NULL,
    known_at_reason   TEXT NOT NULL,
    content_version   TEXT,
    match_reason      TEXT NOT NULL,
    matched_entities  TEXT NOT NULL DEFAULT '[]',
    relationship_id   TEXT,
    relationship_candidate TEXT,
    pre_post_class    TEXT NOT NULL,
    evidence_status   TEXT NOT NULL,
    version_conflict  TEXT,
    PRIMARY KEY (replay_epoch, article_id, theme_id)
);
CREATE INDEX IF NOT EXISTS idx_tte_articles_story ON tte_articles(replay_epoch, story_id);

CREATE TABLE IF NOT EXISTS tte_stories (
    replay_epoch        TEXT NOT NULL,
    story_id            TEXT NOT NULL,
    theme_id            TEXT NOT NULL,
    story_namespace     TEXT NOT NULL,
    representative_article_id TEXT NOT NULL,
    member_article_ids  TEXT NOT NULL DEFAULT '[]',
    member_count        INTEGER NOT NULL DEFAULT 0,
    alert_event_id      TEXT,
    cluster_key         TEXT,
    note                TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (replay_epoch, story_id, theme_id)
);

CREATE TABLE IF NOT EXISTS tte_evidence (
    replay_epoch          TEXT NOT NULL,
    evidence_id           TEXT NOT NULL,
    theme_id              TEXT NOT NULL,
    story_id              TEXT NOT NULL,
    source_event_id       TEXT NOT NULL,
    root_kind             TEXT NOT NULL,
    root_identity         TEXT NOT NULL,
    claim_id              TEXT NOT NULL,
    fact_key              TEXT NOT NULL,
    evidence_family       TEXT NOT NULL,
    direction             TEXT NOT NULL,
    fact                  TEXT NOT NULL,
    known_at              TEXT,
    known_at_basis        TEXT NOT NULL,
    known_at_reason       TEXT NOT NULL,
    published_at          TEXT,
    provider_received_at  TEXT,
    original_source       TEXT,
    provider_sources      TEXT NOT NULL DEFAULT '[]',
    transport_sources     TEXT NOT NULL DEFAULT '[]',
    affected_entities     TEXT NOT NULL DEFAULT '[]',
    confidence            TEXT NOT NULL,
    confidence_basis      TEXT NOT NULL,
    quality_tier          TEXT NOT NULL,
    evidence_status       TEXT NOT NULL,
    expires_at            TEXT,
    independence_status   TEXT NOT NULL,
    independence_reason   TEXT NOT NULL,
    core_premise          TEXT,
    counter_outcome       TEXT,
    important_counter     INTEGER NOT NULL DEFAULT 0,
    pre_post_class        TEXT NOT NULL,
    fact_group            TEXT NOT NULL DEFAULT '',
    article_ids           TEXT NOT NULL DEFAULT '[]',
    content_versions      TEXT NOT NULL DEFAULT '[]',
    lineage               TEXT NOT NULL DEFAULT '{}',
    source_url            TEXT,
    superseded_by         TEXT,
    contradicted_by       TEXT NOT NULL DEFAULT '[]',
    uncertain             INTEGER NOT NULL DEFAULT 0,
    post_hoc              INTEGER NOT NULL DEFAULT 0,
    ttl_hours             REAL NOT NULL DEFAULT 72,
    status_reason         TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (replay_epoch, evidence_id)
);
CREATE INDEX IF NOT EXISTS idx_tte_evidence_known_at
    ON tte_evidence(replay_epoch, theme_id, known_at);
CREATE INDEX IF NOT EXISTS idx_tte_evidence_event
    ON tte_evidence(replay_epoch, theme_id, source_event_id);
CREATE INDEX IF NOT EXISTS idx_tte_evidence_fact_group
    ON tte_evidence(replay_epoch, theme_id, fact_group);

CREATE TABLE IF NOT EXISTS tte_evidence_links (
    replay_epoch       TEXT NOT NULL,
    evidence_id        TEXT NOT NULL,
    relation           TEXT NOT NULL,
    linked_evidence_id TEXT NOT NULL,
    PRIMARY KEY (replay_epoch, evidence_id, relation, linked_evidence_id)
);

CREATE TABLE IF NOT EXISTS tte_thesis (
    replay_epoch              TEXT NOT NULL,
    theme_id                  TEXT NOT NULL,
    state                     TEXT NOT NULL,
    episode                   INTEGER NOT NULL,
    started_at                TEXT,
    last_changed_at           TEXT,
    state_reason              TEXT NOT NULL,
    supporting_evidence_ids   TEXT NOT NULL DEFAULT '[]',
    counter_evidence_ids      TEXT NOT NULL DEFAULT '[]',
    independent_source_events INTEGER NOT NULL DEFAULT 0,
    independent_evidence_count INTEGER NOT NULL DEFAULT 0,
    active_families           TEXT NOT NULL DEFAULT '[]',
    high_value_family_present INTEGER NOT NULL DEFAULT 0,
    counter_evidence_count    INTEGER NOT NULL DEFAULT 0,
    important_counter_count   INTEGER NOT NULL DEFAULT 0,
    core_premise_status       TEXT NOT NULL DEFAULT '{}',
    invalidated_by_evidence_id TEXT,
    summary_basis             TEXT NOT NULL DEFAULT '{}',
    primary_window_hours      REAL NOT NULL DEFAULT 24,
    updated_at_utc            TEXT NOT NULL,
    PRIMARY KEY (replay_epoch, theme_id)
);

CREATE TABLE IF NOT EXISTS tte_thesis_history (
    replay_epoch        TEXT NOT NULL,
    theme_id            TEXT NOT NULL,
    episode             INTEGER NOT NULL,
    seq                 INTEGER NOT NULL,
    old_state           TEXT NOT NULL,
    new_state           TEXT NOT NULL,
    changed_at          TEXT NOT NULL,
    trigger_evidence_ids TEXT NOT NULL DEFAULT '[]',
    trigger_reason      TEXT NOT NULL,
    counters            TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (replay_epoch, theme_id, episode, seq)
);

CREATE TABLE IF NOT EXISTS tte_thesis_snapshots (
    replay_epoch      TEXT NOT NULL,
    theme_id          TEXT NOT NULL,
    as_of_utc         TEXT NOT NULL,
    state             TEXT NOT NULL,
    episode           INTEGER NOT NULL,
    reason            TEXT NOT NULL,
    counters          TEXT NOT NULL DEFAULT '{}',
    veto_reasons      TEXT NOT NULL DEFAULT '[]',
    window_structure  TEXT NOT NULL DEFAULT '{}',
    core_premise_status TEXT NOT NULL DEFAULT '{}',
    supporting_evidence_ids TEXT NOT NULL DEFAULT '[]',
    counter_evidence_ids    TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (replay_epoch, theme_id, as_of_utc)
);

CREATE TABLE IF NOT EXISTS tte_economy_candidates (
    replay_epoch  TEXT NOT NULL,
    theme_id      TEXT NOT NULL,
    candidate_id  TEXT NOT NULL,
    article_id    TEXT,
    story_id      TEXT,
    detail        TEXT NOT NULL,
    PRIMARY KEY (replay_epoch, theme_id, candidate_id)
);
"""


@dataclass(frozen=True)
class ThesisRow:
    theme_id: str
    state: str
    episode: int
    started_at: str | None
    last_changed_at: str | None
    state_reason: str
    supporting_evidence_ids: tuple[str, ...]
    counter_evidence_ids: tuple[str, ...]
    independent_source_events: int
    independent_evidence_count: int
    active_families: tuple[str, ...]
    high_value_family_present: bool
    counter_evidence_count: int
    important_counter_count: int
    core_premise_status: dict[str, str]
    invalidated_by_evidence_id: str | None
    summary_basis: dict[str, Any]
    primary_window_hours: float
    updated_at_utc: str
    replay_epoch: str


@dataclass(frozen=True)
class ThesisChange:
    episode: int
    seq: int
    old_state: str
    new_state: str
    changed_at: str
    trigger_evidence_ids: tuple[str, ...]
    trigger_reason: str
    counters: dict[str, Any]


def _loads(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (list, tuple, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class ThemeStore:
    """派生 ``themes.sqlite`` 的读写入口。"""

    def __init__(self, path: Path | str, *, replay_epoch: str) -> None:
        self.path = Path(path)
        self.replay_epoch = replay_epoch

    # --- 连接与 schema ---------------------------------------------------

    def _connect(self, *, read_only: bool = False) -> sqlite3.Connection:
        if read_only:
            conn = sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            return conn
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def initialize(self) -> None:
        """只在本派生库初始化 schema（幂等）。"""
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            self._set_meta(conn, "schema_version", str(SCHEMA_VERSION))

    def schema_version(self) -> int | None:
        value = self.meta("schema_version")
        return int(value) if value is not None else None

    def _set_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO tte_meta(key,value,updated_at_utc) VALUES(?,?,?)",
            (key, value, to_iso(utc_now())),
        )

    def set_meta(self, key: str, value: str) -> None:
        with self._connect() as conn:
            self._set_meta(conn, key, value)

    def meta(self, key: str) -> str | None:
        if not self.path.is_file():
            return None
        with self._connect(read_only=True) as conn:
            row = conn.execute(
                "SELECT value FROM tte_meta WHERE key=?", (key,)
            ).fetchone()
        return str(row["value"]) if row is not None else None

    def meta_all(self) -> dict[str, str]:
        if not self.path.is_file():
            return {}
        with self._connect(read_only=True) as conn:
            rows = conn.execute("SELECT key,value FROM tte_meta").fetchall()
        return {str(row["key"]): str(row["value"]) for row in rows}

    def next_generate_sequence(self) -> int:
        """重复运行同一 run 目录时递增；用于 epoch 命名（不删除旧行）。"""
        current = self.meta("generate_sequence")
        value = int(current) if current is not None and str(current).isdigit() else 0
        return value + 1

    # --- 写入 -----------------------------------------------------------

    def write_run(
        self,
        *,
        theme_id: str,
        run_id: str,
        inputs: dict[str, str],
        as_window: dict[str, str],
        articles: Sequence[ArticleRecord],
        stories: Sequence[StoryView],
        contributions: Sequence[Contribution],
        verdicts: Sequence[tuple[str, Verdict, str]],
        history: Sequence[tuple[int, int, str, str, str, Sequence[str], str, dict[str, Any]]],
        economy_candidates: Sequence[dict[str, Any]] = (),
    ) -> None:
        """单事务写入全部派生结果（当前 Thesis 更新与 History 插入原子提交）。"""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            now = to_iso(utc_now())
            for key, value in inputs.items():
                self._set_meta(conn, key, value)
            self._set_meta(conn, "theme_id", theme_id)
            self._set_meta(conn, "run_id", run_id)
            self._set_meta(conn, "replay_epoch", self.replay_epoch)
            self._set_meta(conn, "schema_version", str(SCHEMA_VERSION))
            for key, value in as_window.items():
                self._set_meta(conn, f"as_of_{key}", value)
            self._set_meta(conn, "written_at_utc", now)

            conn.executemany(
                """INSERT OR REPLACE INTO tte_articles(
                       replay_epoch, article_id, theme_id, story_id, provider, transport_source,
                       url, canonical_url, published_at_utc, known_at, known_at_basis,
                       known_at_reason, content_version, match_reason, matched_entities,
                       relationship_id, relationship_candidate, pre_post_class,
                       evidence_status, version_conflict
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    (
                        self.replay_epoch,
                        record.article_id,
                        theme_id,
                        record.story_id,
                        record.provider,
                        record.transport_source,
                        record.url,
                        record.canonical_url,
                        to_iso(record.published_at),
                        to_iso(record.known_at.at),
                        record.known_at.basis,
                        record.known_at.reason,
                        record.content_version,
                        record.match_reason,
                        json_dumps(list(record.matched_entities)),
                        record.matched_relationship_id,
                        record.relationship_candidate,
                        record.pre_post_class,
                        record.evidence_status,
                        record.version_conflict,
                    )
                    for record in articles
                ],
            )
            conn.executemany(
                """INSERT OR REPLACE INTO tte_stories(
                       replay_epoch, story_id, theme_id, story_namespace,
                       representative_article_id, member_article_ids, member_count,
                       alert_event_id, cluster_key, note
                   ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                [
                    (
                        self.replay_epoch,
                        story.story_id,
                        theme_id,
                        story.story_namespace,
                        story.representative_article_id,
                        json_dumps(list(story.member_article_ids)),
                        int(story.member_count),
                        story.alert_event_id,
                        story.cluster_key,
                        story.note,
                    )
                    for story in stories
                ],
            )

            evidence_rows = [contribution.to_row() for contribution in contributions]
            columns = [
                "evidence_id", "theme_id", "story_id", "source_event_id", "root_kind",
                "root_identity", "claim_id", "fact_key", "evidence_family", "direction",
                "fact", "known_at", "known_at_basis", "known_at_reason", "published_at",
                "provider_received_at", "original_source", "provider_sources",
                "transport_sources", "affected_entities", "confidence", "confidence_basis",
                "quality_tier", "evidence_status", "expires_at", "independence_status",
                "independence_reason", "core_premise", "counter_outcome", "important_counter",
                "pre_post_class", "fact_group", "article_ids", "content_versions", "lineage",
                "source_url", "superseded_by", "contradicted_by", "uncertain", "post_hoc",
                "ttl_hours", "status_reason",
            ]
            placeholders = ",".join("?" for _ in columns)
            # 每个 evidence_id 在同一 epoch 内唯一（构建期已加序号）。
            # 用 ON CONFLICT DO UPDATE 而不是 INSERT OR REPLACE：同一行重跑幂等，
            # 且不会因为主键冲突删除旧行、丢掉 lineage。
            updates = ",".join(
                f"{column}=excluded.{column}" for column in columns if column != "evidence_id"
            )
            conn.executemany(
                f"INSERT INTO tte_evidence("
                f"replay_epoch,{','.join(columns)}) VALUES(?,{placeholders}) "
                f"ON CONFLICT(replay_epoch,evidence_id) DO UPDATE SET {updates}",
                [
                    (self.replay_epoch, *[row[column] for column in columns])
                    for row in evidence_rows
                ],
            )
            conn.executemany(
                """INSERT OR REPLACE INTO tte_evidence_links(
                       replay_epoch, evidence_id, relation, linked_evidence_id) VALUES(?,?,?,?)""",
                [
                    (self.replay_epoch, link[0], link[1], link[2])
                    for link in _evidence_links(contributions)
                ],
            )

            history_rows = [
                (
                    self.replay_epoch,
                    theme_id,
                    int(episode),
                    int(seq),
                    old_state,
                    new_state,
                    changed_at,
                    json_dumps(list(trigger_ids)),
                    reason,
                    json_dumps(counters),
                )
                for episode, seq, old_state, new_state, changed_at, trigger_ids, reason, counters in history
            ]
            conn.executemany(
                """INSERT OR REPLACE INTO tte_thesis_history(
                       replay_epoch, theme_id, episode, seq, old_state, new_state,
                       changed_at, trigger_evidence_ids, trigger_reason, counters
                   ) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                history_rows,
            )

            conn.executemany(
                """INSERT OR REPLACE INTO tte_thesis_snapshots(
                       replay_epoch, theme_id, as_of_utc, state, episode, reason, counters,
                       veto_reasons, window_structure, core_premise_status,
                       supporting_evidence_ids, counter_evidence_ids
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    (
                        self.replay_epoch,
                        theme_id,
                        as_of,
                        verdict.state,
                        int(verdict.counters.get("episode", 1)),
                        verdict.reason,
                        json_dumps(verdict.counters),
                        json_dumps(list(verdict.veto_reasons)),
                        json_dumps(verdict.window_structure),
                        json_dumps(verdict.core_premise_status),
                        json_dumps(list(verdict.supporting_evidence_ids)),
                        json_dumps(list(verdict.counter_evidence_ids)),
                    )
                    for as_of, verdict, _ in verdicts
                ],
            )
            conn.executemany(
                """INSERT OR REPLACE INTO tte_economy_candidates(
                       replay_epoch, theme_id, candidate_id, article_id, story_id, detail
                   ) VALUES(?,?,?,?,?,?)""",
                [
                    (
                        self.replay_epoch,
                        theme_id,
                        str(candidate.get("candidate_id")),
                        candidate.get("article_id"),
                        candidate.get("story_id"),
                        str(candidate.get("detail")),
                    )
                    for candidate in economy_candidates
                ],
            )
            if verdicts:
                as_of, verdict, _ = verdicts[-1]
                del as_of
                self._upsert_thesis(conn, theme_id, verdict, history)
            conn.commit()

    def _upsert_thesis(
        self,
        conn: sqlite3.Connection,
        theme_id: str,
        verdict: Verdict,
        history: Sequence[tuple[Any, ...]],
    ) -> None:
        started_at = verdict.counters.get("thesis_started_at_utc", verdict.counters.get("period_start_utc"))
        last_changed_at = verdict.counters.get("last_changed_at_utc") or (
            history[-1][4] if history else verdict.counters.get("period_start_utc")
        )
        conn.execute(
            """INSERT OR REPLACE INTO tte_thesis(
                   replay_epoch, theme_id, state, episode, started_at, last_changed_at,
                   state_reason, supporting_evidence_ids, counter_evidence_ids,
                   independent_source_events, independent_evidence_count, active_families,
                   high_value_family_present, counter_evidence_count,
                   important_counter_count, core_premise_status,
                   invalidated_by_evidence_id, summary_basis, primary_window_hours,
                   updated_at_utc
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                self.replay_epoch,
                theme_id,
                verdict.state,
                int(verdict.counters.get("episode", 1)),
                started_at,
                last_changed_at,
                verdict.reason,
                json_dumps(list(verdict.supporting_evidence_ids)),
                json_dumps(list(verdict.counter_evidence_ids)),
                int(verdict.counters.get("independent_source_events", 0)),
                int(verdict.counters.get("independent_evidence", 0)),
                json_dumps(list(verdict.active_families)),
                1 if verdict.counters.get("high_value_family_present") else 0,
                int(verdict.counters.get("contradicting_evidence", 0)),
                int(verdict.counters.get("important_counter_evidence", 0)),
                json_dumps(verdict.core_premise_status),
                verdict.invalidated_by_evidence_id,
                json_dumps(
                    {
                        "reason": verdict.reason,
                        "insufficient_reasons": list(verdict.insufficient_reasons),
                        "veto_reasons": list(verdict.veto_reasons),
                        "strengthening_triggers": list(verdict.strengthening_triggers),
                        "weakening_triggers": list(verdict.weakening_triggers),
                    }
                ),
                float(verdict.counters.get("primary_window_hours", 24.0)),
                to_iso(utc_now()),
            ),
        )

    # --- 只读接口（原文 §57/§58，供 CLI/报告使用） ----------------------

    def get_theme_state(self, theme_id: str) -> ThesisRow | None:
        row = self._fetchone(
            "SELECT * FROM tte_thesis WHERE replay_epoch=? AND theme_id=?",
            (self.replay_epoch, theme_id),
        )
        return _thesis_row(row) if row is not None else None

    def get_active_evidence(
        self, theme_id: str, *, as_of: str | None = None
    ) -> list[dict[str, Any]]:
        if as_of is None:
            rows = self._fetchall(
                "SELECT * FROM tte_evidence WHERE replay_epoch=? AND theme_id=? "
                "ORDER BY known_at ASC, evidence_id ASC",
                (self.replay_epoch, theme_id),
            )
        else:
            rows = self._fetchall(
                "SELECT * FROM tte_evidence WHERE replay_epoch=? AND theme_id=? "
                "AND known_at IS NOT NULL AND known_at<=? "
                "AND (expires_at IS NULL OR expires_at>?) "
                "AND evidence_status IN ('active','contradicted') "
                "ORDER BY known_at ASC, evidence_id ASC",
                (self.replay_epoch, theme_id, as_of, as_of),
            )
        return [_evidence_dict(row) for row in rows]

    def get_theme_changes(self, theme_id: str, *, since: str | None = None) -> list[ThesisChange]:
        if since is None:
            rows = self._fetchall(
                "SELECT * FROM tte_thesis_history WHERE replay_epoch=? AND theme_id=? "
                "ORDER BY episode ASC, seq ASC",
                (self.replay_epoch, theme_id),
            )
        else:
            rows = self._fetchall(
                "SELECT * FROM tte_thesis_history WHERE replay_epoch=? AND theme_id=? "
                "AND changed_at>=? ORDER BY episode ASC, seq ASC",
                (self.replay_epoch, theme_id, since),
            )
        return [
            ThesisChange(
                episode=int(row["episode"]),
                seq=int(row["seq"]),
                old_state=str(row["old_state"]),
                new_state=str(row["new_state"]),
                changed_at=str(row["changed_at"]),
                trigger_evidence_ids=tuple(
                    str(value) for value in _loads(row["trigger_evidence_ids"], [])
                ),
                trigger_reason=str(row["trigger_reason"]),
                counters=_loads(row["counters"], {}),
            )
            for row in rows
        ]

    def get_theme_snapshot(self, theme_id: str, *, as_of: str | None = None) -> dict[str, Any]:
        thesis = self.get_theme_state(theme_id)
        snapshots = self._fetchall(
            "SELECT * FROM tte_thesis_snapshots WHERE replay_epoch=? AND theme_id=? "
            + ("AND as_of_utc=? " if as_of else "")
            + "ORDER BY as_of_utc ASC",
            (self.replay_epoch, theme_id, as_of) if as_of else (self.replay_epoch, theme_id),
        )
        return {
            "theme_id": theme_id,
            "replay_epoch": self.replay_epoch,
            "thesis": thesis.__dict__ if thesis is not None else None,
            "snapshots": [
                {
                    "as_of_utc": str(row["as_of_utc"]),
                    "state": str(row["state"]),
                    "episode": int(row["episode"]),
                    "reason": str(row["reason"]),
                    "counters": _loads(row["counters"], {}),
                    "veto_reasons": _loads(row["veto_reasons"], []),
                    "window_structure": _loads(row["window_structure"], {}),
                    "core_premise_status": _loads(row["core_premise_status"], {}),
                    "supporting_evidence_ids": _loads(row["supporting_evidence_ids"], []),
                    "counter_evidence_ids": _loads(row["counter_evidence_ids"], []),
                }
                for row in snapshots
            ],
        }

    def put_discovery_candidate(self, theme_id: str, candidate_id: str, detail: dict[str, Any]) -> None:
        """Derived candidate catalog only; never writes formal Evidence/Thesis."""
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO tte_economy_candidates(replay_epoch,theme_id,candidate_id,article_id,story_id,detail) "
                "VALUES(?,?,?,?,?,?) ON CONFLICT(replay_epoch,theme_id,candidate_id) "
                "DO UPDATE SET detail=excluded.detail",
                (self.replay_epoch, theme_id, candidate_id, detail.get("article_id"),
                 detail.get("story_id"), json_dumps(detail)),
            )

    def get_discovery_candidate(self, theme_id: str, candidate_id: str) -> dict[str, Any] | None:
        row = self._fetchone(
            "SELECT detail FROM tte_economy_candidates WHERE replay_epoch=? AND theme_id=? AND candidate_id=?",
            (self.replay_epoch, theme_id, candidate_id),
        )
        return _loads(row["detail"], {}) if row is not None else None

    def counts(self) -> dict[str, int]:
        if not self.path.is_file():
            return {}
        tables = (
            "tte_articles",
            "tte_stories",
            "tte_evidence",
            "tte_evidence_links",
            "tte_thesis",
            "tte_thesis_history",
            "tte_thesis_snapshots",
            "tte_economy_candidates",
        )
        with self._connect(read_only=True) as conn:
            output: dict[str, int] = {}
            for table in tables:
                try:
                    row = conn.execute(
                        f"SELECT count(*) AS n FROM {table} WHERE replay_epoch=?",
                        (self.replay_epoch,),
                    ).fetchone()
                    output[table] = int(row["n"]) if row is not None else 0
                except sqlite3.Error:
                    output[table] = -1
        return output

    def history_count(self) -> int:
        return self.counts().get("tte_thesis_history", 0)

    def quick_check(self) -> str:
        if not self.path.is_file():
            return "missing"
        with self._connect(read_only=True) as conn:
            row = conn.execute("PRAGMA quick_check").fetchone()
        return str(row[0]) if row is not None else "unknown"

    # --- 内部 -----------------------------------------------------------

    def _fetchone(self, sql: str, params: tuple[Any, ...]) -> sqlite3.Row | None:
        if not self.path.is_file():
            return None
        with self._connect(read_only=True) as conn:
            return conn.execute(sql, params).fetchone()

    def _fetchall(self, sql: str, params: tuple[Any, ...]) -> list[sqlite3.Row]:
        if not self.path.is_file():
            return []
        with self._connect(read_only=True) as conn:
            return list(conn.execute(sql, params).fetchall())


def _evidence_links(
    contributions: Iterable[Contribution],
) -> list[tuple[str, str, str]]:
    links: list[tuple[str, str, str]] = []
    by_event: dict[str, list[Contribution]] = {}
    by_claim: dict[str, list[Contribution]] = {}
    for contribution in contributions:
        by_event.setdefault(contribution.source_event_id, []).append(contribution)
        by_claim.setdefault(contribution.claim_id, []).append(contribution)
        if contribution.superseded_by:
            links.append((contribution.evidence_id, "supersedes", contribution.superseded_by))
        for linked in contribution.contradicted_by:
            links.append((contribution.evidence_id, "contradicts", linked))
    for left, right in _pairs(by_event):
        links.append((left, "same_source_event", right))
    for left, right in _pairs(by_claim):
        links.append((left, "same_claim", right))
    return sorted(set(links))


def _pairs(
    groups: dict[str, list[Contribution]], *, max_members: int = 20
) -> list[tuple[str, str]]:
    """组内两两关系；成员过多时只对前 ``max_members`` 个建立审计关系。

    这是**审计产物的体量控制**，不影响任何 Evidence / 门槛 / 状态判定：
    组内成员集合本身仍完整保存在 ``tte_evidence`` 的 lineage 里。
    """
    output: list[tuple[str, str]] = []
    for items in groups.values():
        if len(items) < 2:
            continue
        ordered = sorted(items, key=lambda value: value.evidence_id)[:max_members]
        for index, left in enumerate(ordered):
            for right in ordered[index + 1 :]:
                output.append((left.evidence_id, right.evidence_id))
    return output


def _thesis_row(row: sqlite3.Row) -> ThesisRow:
    return ThesisRow(
        theme_id=str(row["theme_id"]),
        state=str(row["state"]),
        episode=int(row["episode"]),
        started_at=row["started_at"],
        last_changed_at=row["last_changed_at"],
        state_reason=str(row["state_reason"]),
        supporting_evidence_ids=tuple(
            str(value) for value in _loads(row["supporting_evidence_ids"], [])
        ),
        counter_evidence_ids=tuple(
            str(value) for value in _loads(row["counter_evidence_ids"], [])
        ),
        independent_source_events=int(row["independent_source_events"]),
        independent_evidence_count=int(row["independent_evidence_count"]),
        active_families=tuple(str(value) for value in _loads(row["active_families"], [])),
        high_value_family_present=bool(row["high_value_family_present"]),
        counter_evidence_count=int(row["counter_evidence_count"]),
        important_counter_count=int(row["important_counter_count"]),
        core_premise_status={
            str(key): str(value)
            for key, value in _loads(row["core_premise_status"], {}).items()
        },
        invalidated_by_evidence_id=row["invalidated_by_evidence_id"],
        summary_basis=_loads(row["summary_basis"], {}),
        primary_window_hours=float(row["primary_window_hours"]),
        updated_at_utc=str(row["updated_at_utc"]),
        replay_epoch=str(row["replay_epoch"]),
    )


def _evidence_dict(row: sqlite3.Row) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for key in row.keys():
        value = row[key]
        if key in {
            "provider_sources",
            "transport_sources",
            "affected_entities",
            "article_ids",
            "content_versions",
            "contradicted_by",
        }:
            output[key] = _loads(value, [])
        elif key == "lineage":
            output[key] = _loads(value, {})
        elif key in {"uncertain", "post_hoc", "important_counter"}:
            output[key] = bool(value)
        elif key == "known_at":
            output[key] = parse_iso(value)
        else:
            output[key] = value
    return output
