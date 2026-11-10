"""TTE2 Shadow 观察检查点（独立派生库；不复用 replay_epoch）。

本模块是返修后的检查点合同。核心不变式：

1. **源只读**：``open_for_write`` 在任何写入前校验检查点路径与 market/state 源
   不是同一文件（含已存在文件别名），并拒绝非本体系 schema 的已有 SQLite 文件。
   ``open_read_only`` 使用 ``mode=ro`` + ``query_only``，**不** initialize、
   **不**改 journal、**不**建表。
2. **唯一写入者**：``commit_cycle`` 在**同一事务**里做 CAS
   （``commit_epoch`` 必须等于读取时的值）。竞争失败抛
   :class:`ShadowContentionError`，调用方重读后重试；
   不允许用 ``ON CONFLICT DO NOTHING`` 吞掉竞争。
3. **水位单调**：``committed_boundary_utc`` 只增不减（调用方按 MAX 语义写入）。
4. **可恢复**：持久化当前世代的 Evidence（含有效支持/反证集合）、当前 Thesis、
   实际 History、Story 投影、观察-可知时间绑定、配置/代码/schema 身份。
   重启后不需要重算事实时间即可复现同一状态。
5. **失败不等于成功**：``last_success_at_utc``（成功提交）、``last_attempt_at_utc``
   （心跳）、``consecutive_failures``、``backlog_versions`` 分开记录。
   源缺失/版本错配不推进水位。
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

#: 检查点 schema 版本。与派生 replay 库的 SCHEMA_VERSION 独立。
#: v3：shadow_cycles 增加 `aggregated` 标记；digest 只由**实际聚合并写入**的轮次推进。
SHADOW_SCHEMA_VERSION = 3

_SCHEMA = """
CREATE TABLE IF NOT EXISTS shadow_meta (
    schema_version  INTEGER NOT NULL,
    created_at_utc  TEXT NOT NULL,
    updated_at_utc  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shadow_observer (
    theme_id            TEXT PRIMARY KEY,
    observer_id         TEXT,
    config_hash         TEXT,
    code_identity       TEXT,
    schema_version      INTEGER NOT NULL,
    generation          INTEGER NOT NULL DEFAULT 0,
    commit_epoch        INTEGER NOT NULL DEFAULT 0,
    state               TEXT NOT NULL,
    episode             INTEGER NOT NULL,
    episode_closed      INTEGER NOT NULL DEFAULT 0,
    started_at_utc      TEXT,
    last_changed_at_utc TEXT,
    period_start_utc    TEXT,
    last_evaluated_at_utc TEXT,
    last_boundary_utc   TEXT,
    committed_boundary_utc TEXT,
    last_cycle_seq      INTEGER NOT NULL DEFAULT 0,
    last_cycle_id       TEXT,
    last_input_fingerprint TEXT,
    last_attempt_at_utc TEXT,
    last_success_at_utc TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    backlog_versions    INTEGER NOT NULL DEFAULT 0,
    last_error          TEXT,
    total_cycles        INTEGER NOT NULL DEFAULT 0,
    total_aggregations  INTEGER NOT NULL DEFAULT 0,
    total_skipped       INTEGER NOT NULL DEFAULT 0,
    total_history_rows  INTEGER NOT NULL DEFAULT 0,
    updated_at_utc      TEXT NOT NULL
);

-- 每个 (article, content_version) 的观察绑定：可见时刻与首次观察时刻只写一次。
CREATE TABLE IF NOT EXISTS shadow_observation (
    theme_id            TEXT NOT NULL,
    article_id          TEXT NOT NULL,
    content_version     TEXT NOT NULL,
    provider            TEXT,
    published_at_utc    TEXT,
    observable_at_utc   TEXT,
    first_seen_at_utc   TEXT NOT NULL,
    first_seen_cycle_seq INTEGER NOT NULL,
    last_verdict        TEXT NOT NULL DEFAULT 'pending',
    last_verdict_at_utc TEXT,
    story_id            TEXT,
    PRIMARY KEY (theme_id, article_id, content_version)
);

CREATE INDEX IF NOT EXISTS idx_shadow_observation_observable
    ON shadow_observation (theme_id, observable_at_utc);

CREATE TABLE IF NOT EXISTS shadow_evidence (
    theme_id              TEXT NOT NULL,
    generation            INTEGER NOT NULL,
    evidence_id           TEXT NOT NULL,
    source_event_id       TEXT NOT NULL,
    root_kind             TEXT,
    root_identity         TEXT,
    claim_id              TEXT,
    fact_key              TEXT,
    fact_group            TEXT,
    family                TEXT,
    direction             TEXT,
    fact                  TEXT,
    known_at              TEXT,
    known_at_basis        TEXT,
    known_at_reason       TEXT,
    published_at          TEXT,
    original_source       TEXT,
    quality_tier          TEXT,
    evidence_status       TEXT,
    expires_at            TEXT,
    independence_status   TEXT,
    core_premise          TEXT,
    counter_outcome       TEXT,
    important_counter     INTEGER NOT NULL DEFAULT 0,
    uncertain             INTEGER NOT NULL DEFAULT 0,
    ttl_hours             REAL NOT NULL DEFAULT 72.0,
    article_ids_json      TEXT,
    provider_sources_json TEXT,
    payload_json          TEXT NOT NULL,
    PRIMARY KEY (theme_id, generation, evidence_id)
);

CREATE TABLE IF NOT EXISTS shadow_thesis (
    theme_id        TEXT NOT NULL,
    generation      INTEGER NOT NULL,
    state           TEXT NOT NULL,
    episode         INTEGER NOT NULL,
    reason          TEXT,
    counters_json   TEXT,
    supporting_json TEXT,
    contradicting_json TEXT,
    payload_json    TEXT NOT NULL,
    updated_at_utc  TEXT NOT NULL,
    PRIMARY KEY (theme_id, generation)
);

CREATE TABLE IF NOT EXISTS shadow_history (
    theme_id     TEXT NOT NULL,
    episode      INTEGER NOT NULL,
    seq          INTEGER NOT NULL,
    cycle_seq    INTEGER NOT NULL,
    old_state    TEXT NOT NULL,
    new_state    TEXT NOT NULL,
    changed_at   TEXT NOT NULL,
    trigger_evidence_ids TEXT,
    trigger_reason TEXT,
    counters_json TEXT,
    PRIMARY KEY (theme_id, episode, seq)
);

CREATE TABLE IF NOT EXISTS shadow_story_projection (
    theme_id        TEXT NOT NULL,
    story_id        TEXT NOT NULL,
    story_namespace TEXT NOT NULL,
    cluster_key     TEXT,
    representative_article_id TEXT,
    member_article_ids TEXT NOT NULL,
    alert_event_id  TEXT,
    member_count    INTEGER NOT NULL,
    note            TEXT,
    source_fingerprint TEXT NOT NULL,
    projection      TEXT NOT NULL,
    updated_at_utc  TEXT NOT NULL,
    PRIMARY KEY (theme_id, story_id)
);

CREATE TABLE IF NOT EXISTS shadow_article_story (
    theme_id   TEXT NOT NULL,
    article_id TEXT NOT NULL,
    story_id   TEXT NOT NULL,
    source_fingerprint TEXT NOT NULL,
    PRIMARY KEY (theme_id, article_id)
);

CREATE TABLE IF NOT EXISTS shadow_projection_meta (
    theme_id           TEXT PRIMARY KEY,
    source_fingerprint TEXT NOT NULL,
    projection         TEXT NOT NULL,
    story_count        INTEGER NOT NULL,
    built_at_utc       TEXT NOT NULL,
    build_seconds      REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS shadow_cycles (
    theme_id        TEXT NOT NULL,
    cycle_seq       INTEGER NOT NULL,
    cycle_id        TEXT NOT NULL,
    status          TEXT NOT NULL,
    reason          TEXT NOT NULL,
    enabled         INTEGER NOT NULL,
    boundary_utc    TEXT,
    clock_utc       TEXT,
    boundary_requested_utc TEXT,
    boundary_rejected INTEGER NOT NULL DEFAULT 0,
    started_at_utc  TEXT NOT NULL,
    finished_at_utc TEXT NOT NULL,
    duration_ms     INTEGER NOT NULL DEFAULT 0,
    generation      INTEGER NOT NULL DEFAULT 0,
    commit_epoch    INTEGER NOT NULL DEFAULT 0,
    input_changed   INTEGER NOT NULL DEFAULT 0,
    change_reasons  TEXT,
    input_fingerprint TEXT,
    aggregation_calls INTEGER NOT NULL DEFAULT 0,
    -- 1 = 本轮真正聚合（并用实际 History 推进 history_digest）
    aggregated      INTEGER NOT NULL DEFAULT 0,
    new_versions    INTEGER NOT NULL DEFAULT 0,
    reappeared_versions INTEGER NOT NULL DEFAULT 0,
    total_versions  INTEGER NOT NULL DEFAULT 0,
    backlog_versions INTEGER NOT NULL DEFAULT 0,
    articles_total  INTEGER NOT NULL DEFAULT 0,
    evidence_total  INTEGER NOT NULL DEFAULT 0,
    independent_source_events INTEGER NOT NULL DEFAULT 0,
    state_before    TEXT,
    state_after     TEXT,
    episode_after   INTEGER,
    history_rows_added INTEGER NOT NULL DEFAULT 0,
    history_digest  TEXT,
    error           TEXT,
    detail_json     TEXT,
    PRIMARY KEY (theme_id, cycle_seq)
);
"""

#: 本体系必须出现的表；用于识别"已有无关 SQLite 文件"。
_REQUIRED_TABLES = frozenset(
    {
        "shadow_meta",
        "shadow_observer",
        "shadow_observation",
        "shadow_evidence",
        "shadow_thesis",
        "shadow_history",
        "shadow_story_projection",
        "shadow_article_story",
        "shadow_projection_meta",
        "shadow_cycles",
    }
)


class ShadowStoreError(RuntimeError):
    """检查点不可用（损坏/版本不兼容/路径非法）。"""


class ShadowContentionError(ShadowStoreError):
    """另一写入者先提交：CAS 失败，调用方必须重读后重试。"""


class ShadowPathConflict(ShadowStoreError):
    """检查点与源库同文件/别名，或指向已有无关 SQLite。"""


class ShadowSourceUnavailable(ShadowStoreError):
    """来源库缺失/不可用：不得伪装成"空成功"，不推进成功水位。"""


class ShadowConfigMismatch(ShadowStoreError):
    """实际配置/合同身份与检查点绑定不一致：拒绝复用旧检查点。"""


def assert_config_compatible(
    position: "ObserverPosition", theme: "Any"
) -> None:
    """恢复前比较实际配置 hash；不兼容必须明确拒绝（不静默重解释旧记录）。"""
    if not position.config_hash:
        return
    from app.themes.models import json_dumps

    actual = sha256_hex(json_dumps(theme.model_dump(mode="json")), 32)
    if actual != position.config_hash:
        raise ShadowConfigMismatch(
            f"配置/合同身份不兼容：检查点绑定 {position.config_hash}，"
            f"当前配置 {actual}。拒绝复用旧检查点（需新观察世代或显式迁移）"
        )


def sha256_hex(value: str, length: int = 32) -> str:
    import hashlib

    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


@dataclass
class ObserverPosition:
    """一个 theme 的 live 观察位置（可恢复的完整合同）。"""

    theme_id: str
    observer_id: str | None = None
    config_hash: str | None = None
    code_identity: str | None = None
    schema_version: int = SHADOW_SCHEMA_VERSION
    generation: int = 0
    commit_epoch: int = 0
    state: str = "inactive"
    episode: int = 1
    episode_closed: bool = False
    started_at_utc: str | None = None
    last_changed_at_utc: str | None = None
    period_start_utc: str | None = None
    last_evaluated_at_utc: str | None = None
    last_boundary_utc: str | None = None
    committed_boundary_utc: str | None = None
    last_cycle_seq: int = 0
    last_cycle_id: str | None = None
    last_input_fingerprint: str | None = None
    last_attempt_at_utc: str | None = None
    last_success_at_utc: str | None = None
    consecutive_failures: int = 0
    backlog_versions: int = 0
    last_error: str | None = None
    total_cycles: int = 0
    total_aggregations: int = 0
    total_skipped: int = 0
    total_history_rows: int = 0


@dataclass
class CycleRecord:
    """一轮观察的审计记录。"""

    theme_id: str
    cycle_seq: int
    cycle_id: str
    status: str
    reason: str
    enabled: bool
    started_at_utc: str
    finished_at_utc: str
    clock_utc: str | None = None
    boundary_utc: str | None = None
    boundary_requested_utc: str | None = None
    boundary_rejected: bool = False
    duration_ms: int = 0
    generation: int = 0
    commit_epoch: int = 0
    input_changed: bool = False
    change_reasons: tuple[str, ...] = ()
    input_fingerprint: str | None = None
    aggregation_calls: int = 0
    new_versions: int = 0
    reappeared_versions: int = 0
    total_versions: int = 0
    backlog_versions: int = 0
    articles_total: int = 0
    evidence_total: int = 0
    independent_source_events: int = 0
    state_before: str | None = None
    state_after: str | None = None
    episode_after: int | None = None
    history_rows_added: int = 0
    history_digest: str | None = None
    error: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)


def resolved(path: Path | str) -> Path:
    return Path(path).expanduser().resolve()


def same_file(left: Path | str, right: Path | str) -> bool:
    """判定两个路径是否指向同一文件（含符号链接/硬链接别名）。"""
    a, b = resolved(left), resolved(right)
    if a == b:
        return True
    try:
        if a.exists() and b.exists() and os.path.samefile(a, b):
            return True
    except OSError:  # pragma: no cover - 平台差异
        return False
    return False


def assert_distinct_from_sources(
    checkpoint: Path | str, sources: Sequence[Path | str]
) -> None:
    """写入前校验：检查点不得与任何源库同文件/别名。"""
    for source in sources:
        if same_file(checkpoint, source):
            raise ShadowPathConflict(
                f"checkpoint 与源库是同一文件（含别名），拒绝写入: {checkpoint} == {source}"
            )


def _table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {str(row[0]) for row in rows}


def assert_own_schema(path: Path | str) -> None:
    """已有文件必须是本体系 schema；否则拒绝（不自动覆盖无关 SQLite）。"""
    target = Path(path)
    if not target.exists() or target.stat().st_size == 0:
        return
    try:
        conn = sqlite3.connect(f"{target.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as error:
        raise ShadowPathConflict(f"无法以只读方式打开已有检查点: {error}") from error
    try:
        tables = _table_names(conn)
    finally:
        conn.close()
    if not tables:
        return
    missing = _REQUIRED_TABLES - tables
    if missing:
        raise ShadowPathConflict(
            "已有文件不是 TTE2 shadow 检查点（缺少 "
            f"{sorted(missing)}），拒绝写入以免覆盖无关 SQLite"
        )


class ShadowStore:
    """检查点库。写入用 ``open_for_write``，只读体检用 ``open_read_only``。"""

    def __init__(
        self,
        path: Path | str,
        *,
        theme_id: str,
        conn: sqlite3.Connection | None = None,
        read_only: bool = False,
    ) -> None:
        self.path = Path(path)
        self.theme_id = theme_id
        self._conn = conn
        self._read_only = read_only

    # --- 打开方式 ---------------------------------------------------------

    @classmethod
    def open_for_write(
        cls,
        path: Path | str,
        *,
        theme_id: str,
        created_at_utc: str,
        sources: Sequence[Path | str] = (),
    ) -> "ShadowStore":
        """源只读 + 无别名 + 非无关库校验通过后，建目录并（必要时）建表。"""
        assert_distinct_from_sources(path, sources)
        assert_own_schema(path)
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(target))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        store = cls(target, theme_id=theme_id, conn=conn)
        try:
            with conn:
                conn.executescript(_SCHEMA)
                row = conn.execute("SELECT schema_version FROM shadow_meta").fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO shadow_meta (schema_version, created_at_utc, updated_at_utc)"
                        " VALUES (?,?,?)",
                        (SHADOW_SCHEMA_VERSION, created_at_utc, created_at_utc),
                    )
                elif int(row[0]) != SHADOW_SCHEMA_VERSION:
                    raise ShadowStoreError(
                        f"shadow schema_version={row[0]} != {SHADOW_SCHEMA_VERSION}"
                        "（不兼容配置/版本必须明确拒绝，不静默重解释旧记录）"
                    )
        except Exception:
            store.close()
            raise
        return store

    @classmethod
    def open_read_only(cls, path: Path | str, *, theme_id: str) -> "ShadowStore":
        """严格只读：mode=ro + query_only，不 initialize、不改 journal、不建表。"""
        target = Path(path)
        if not target.exists():
            raise ShadowStoreError(f"检查点不存在: {target}")
        conn = sqlite3.connect(f"{target.resolve().as_uri()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        store = cls(target, theme_id=theme_id, conn=conn, read_only=True)
        try:
            missing = _REQUIRED_TABLES - _table_names(conn)
        except sqlite3.Error as error:
            store.close()
            raise ShadowStoreError(f"检查点不可读: {error}") from error
        if missing:
            store.close()
            raise ShadowStoreError(
                f"不是 TTE2 shadow 检查点（缺少 {sorted(missing)}）: {target}"
            )
        return store

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
        self._conn = None

    def __enter__(self) -> "ShadowStore":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:  # pragma: no cover
            raise ShadowStoreError("检查点连接已关闭")
        return self._conn

    # --- 健康与位置 -------------------------------------------------------

    def quick_check(self) -> str:
        row = self._connection().execute("PRAGMA quick_check").fetchone()
        return str(row[0]) if row else "unknown"

    def get_position(self) -> ObserverPosition:
        row = self._connection().execute(
            "SELECT * FROM shadow_observer WHERE theme_id = ?", (self.theme_id,)
        ).fetchone()
        if row is None:
            return ObserverPosition(theme_id=self.theme_id)
        return ObserverPosition(
            theme_id=str(row["theme_id"]),
            observer_id=row["observer_id"],
            config_hash=row["config_hash"],
            code_identity=row["code_identity"],
            schema_version=int(row["schema_version"]),
            generation=int(row["generation"]),
            commit_epoch=int(row["commit_epoch"]),
            state=str(row["state"]),
            episode=int(row["episode"]),
            episode_closed=bool(row["episode_closed"]),
            started_at_utc=row["started_at_utc"],
            last_changed_at_utc=row["last_changed_at_utc"],
            period_start_utc=row["period_start_utc"],
            last_evaluated_at_utc=row["last_evaluated_at_utc"],
            last_boundary_utc=row["last_boundary_utc"],
            committed_boundary_utc=row["committed_boundary_utc"],
            last_cycle_seq=int(row["last_cycle_seq"]),
            last_cycle_id=row["last_cycle_id"],
            last_input_fingerprint=row["last_input_fingerprint"],
            last_attempt_at_utc=row["last_attempt_at_utc"],
            last_success_at_utc=row["last_success_at_utc"],
            consecutive_failures=int(row["consecutive_failures"]),
            backlog_versions=int(row["backlog_versions"]),
            last_error=row["last_error"],
            total_cycles=int(row["total_cycles"]),
            total_aggregations=int(row["total_aggregations"]),
            total_skipped=int(row["total_skipped"]),
            total_history_rows=int(row["total_history_rows"]),
        )

    def integrity_report(self) -> dict[str, Any]:
        """只读健康报告（不修改任何行）。"""
        position = self.get_position()
        conn = self._connection()
        report: dict[str, Any] = {
            "path": str(self.path),
            "quick_check": self.quick_check(),
            "observer": position.__dict__,
            "read_only": self._read_only,
        }
        orphan = conn.execute(
            "SELECT COUNT(*) FROM shadow_article_story s"
            " LEFT JOIN shadow_story_projection p"
            "   ON p.theme_id = s.theme_id AND p.story_id = s.story_id"
            " WHERE s.theme_id = ? AND p.story_id IS NULL",
            (self.theme_id,),
        ).fetchone()
        report["orphan_article_story"] = int(orphan[0]) if orphan else 0
        history = conn.execute(
            "SELECT COUNT(*) FROM shadow_history WHERE theme_id = ?", (self.theme_id,)
        ).fetchone()
        report["history_rows"] = int(history[0]) if history else 0
        last = conn.execute(
            "SELECT history_digest, status, finished_at_utc FROM shadow_cycles"
            " WHERE theme_id = ? ORDER BY cycle_seq DESC LIMIT 1",
            (self.theme_id,),
        ).fetchone()
        report["last_cycle"] = dict(last) if last else None
        report["history_digest_persisted"] = last["history_digest"] if last else None
        return report

    # --- 观察绑定 ---------------------------------------------------------

    def observations(self) -> list[dict[str, Any]]:
        rows = self._connection().execute(
            "SELECT * FROM shadow_observation WHERE theme_id = ?"
            " ORDER BY first_seen_cycle_seq, article_id, content_version",
            (self.theme_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def observation_index(self) -> dict[tuple[str, str], dict[str, Any]]:
        return {
            (str(row["article_id"]), str(row["content_version"])): row
            for row in self.observations()
        }

    def first_seen_map(self) -> dict[tuple[str, str], str]:
        return {
            (str(row["article_id"]), str(row["content_version"])): str(
                row["first_seen_at_utc"]
            )
            for row in self.observations()
        }

    def latest_versions(self) -> dict[str, str]:
        rows = self._connection().execute(
            "SELECT article_id, content_version FROM shadow_observation"
            " WHERE theme_id = ? AND first_seen_cycle_seq = ("
            "   SELECT MAX(first_seen_cycle_seq) FROM shadow_observation v2"
            "   WHERE v2.theme_id = shadow_observation.theme_id"
            "     AND v2.article_id = shadow_observation.article_id)",
            (self.theme_id,),
        ).fetchall()
        return {str(row["article_id"]): str(row["content_version"]) for row in rows}

    # --- 当前世代内容 -----------------------------------------------------

    def evidence_payloads(self, generation: int) -> list[dict[str, Any]]:
        rows = self._connection().execute(
            "SELECT payload_json FROM shadow_evidence WHERE theme_id = ? AND generation = ?"
            " ORDER BY evidence_id",
            (self.theme_id, generation),
        ).fetchall()
        return [json.loads(str(row["payload_json"])) for row in rows]

    def evidence_rows(self, generation: int) -> list[dict[str, Any]]:
        rows = self._connection().execute(
            "SELECT * FROM shadow_evidence WHERE theme_id = ? AND generation = ?"
            " ORDER BY evidence_id",
            (self.theme_id, generation),
        ).fetchall()
        return [dict(row) for row in rows]

    def thesis_payload(self, generation: int) -> dict[str, Any] | None:
        """当前世代的 Thesis 快照（含有效支持/反证集合；顶层与 payload 都带）。"""
        row = self._connection().execute(
            "SELECT * FROM shadow_thesis WHERE theme_id = ? AND generation = ?",
            (self.theme_id, generation),
        ).fetchone()
        if row is None:
            return None
        payload = json.loads(str(row["payload_json"]))
        supporting = json.loads(str(row["supporting_json"] or "[]"))
        contradicting = json.loads(str(row["contradicting_json"] or "[]"))
        payload.setdefault("supporting_evidence_ids", supporting)
        payload.setdefault("counter_evidence_ids", contradicting)
        payload.setdefault("counters", json.loads(str(row["counters_json"] or "{}")))
        payload.setdefault("state", str(row["state"]))
        payload.setdefault("episode", int(row["episode"]))
        return {
            **payload,
            "supporting": supporting,
            "contradicting": contradicting,
            "payload": payload,
        }

    def history_rows(self) -> list[dict[str, Any]]:
        rows = self._connection().execute(
            "SELECT * FROM shadow_history WHERE theme_id = ? ORDER BY episode, seq",
            (self.theme_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def history_digest(self) -> str:
        """提交后实际 History 的确定性摘要（与写入的 digest 同源）。"""
        return history_digest(self.history_rows())

    def last_aggregated_digest(self) -> str | None:
        """最近一次**真正聚合**轮次写入的 digest（未聚合轮次不改它）。"""
        row = self._connection().execute(
            "SELECT history_digest FROM shadow_cycles"
            " WHERE theme_id = ? AND aggregated = 1"
            " ORDER BY cycle_seq DESC LIMIT 1",
            (self.theme_id,),
        ).fetchone()
        return str(row["history_digest"]) if row and row["history_digest"] else None

    def cycles(self, limit: int | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM shadow_cycles WHERE theme_id = ? ORDER BY cycle_seq DESC"
        params: list[Any] = [self.theme_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [dict(row) for row in self._connection().execute(sql, params).fetchall()]

    # --- Story 投影缓存 ---------------------------------------------------

    def projection_meta(self) -> dict[str, Any] | None:
        row = self._connection().execute(
            "SELECT * FROM shadow_projection_meta WHERE theme_id = ?", (self.theme_id,)
        ).fetchone()
        return dict(row) if row else None

    def load_projection(self, fingerprint: str) -> tuple[list[Any], dict[str, str]] | None:
        """按输入指纹取回 Story 投影缓存；指纹不符返回 None。"""
        meta = self.projection_meta()
        if meta is None or str(meta["source_fingerprint"]) != fingerprint:
            return None
        from app.themes.models import StoryView

        conn = self._connection()
        stories = [
            StoryView(
                story_id=str(row["story_id"]),
                story_namespace=str(row["story_namespace"]),
                representative_article_id=str(row["representative_article_id"] or ""),
                member_article_ids=list(json.loads(str(row["member_article_ids"]))),
                alert_event_id=row["alert_event_id"],
                member_count=int(row["member_count"]),
                cluster_key=row["cluster_key"],
                note=str(row["note"] or ""),
                projection=str(row["projection"]),
            )
            for row in conn.execute(
                "SELECT * FROM shadow_story_projection WHERE theme_id = ? AND source_fingerprint = ?"
                " ORDER BY story_id",
                (self.theme_id, fingerprint),
            ).fetchall()
        ]
        mapping = {
            str(row["article_id"]): str(row["story_id"])
            for row in conn.execute(
                "SELECT article_id, story_id FROM shadow_article_story WHERE theme_id = ? AND source_fingerprint = ?",
                (self.theme_id, fingerprint),
            ).fetchall()
        }
        return stories, mapping

    # --- 提交 -------------------------------------------------------------

    def commit_cycle(
        self,
        *,
        position: ObserverPosition,
        expected_epoch: int,
        cycle: CycleRecord,
        observations: Sequence[dict[str, Any]] = (),
        evidence: Sequence[dict[str, Any]] = (),
        thesis: dict[str, Any] | None = None,
        history_rows: Sequence[tuple[Any, ...]] = (),
        stories: Iterable[Any] = (),
        story_of_article: dict[str, str] | None = None,
        projection_meta: dict[str, Any] | None = None,
        replace_content: bool = True,
        updated_at_utc: str,
    ) -> int:
        """单事务提交一轮：CAS + 内容替换 + 水位推进。

        返回新的 ``commit_epoch``；CAS 失败抛 :class:`ShadowContentionError`。
        """
        conn = self._connection()
        if self._read_only:
            raise ShadowStoreError("只读检查点不允许提交")
        story_of_article = story_of_article or {}
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as error:  # pragma: no cover - 极端锁竞争
            raise ShadowContentionError(f"无法取得写锁: {error}") from error
        try:
            current = conn.execute(
                "SELECT commit_epoch, last_cycle_seq FROM shadow_observer WHERE theme_id = ?",
                (self.theme_id,),
            ).fetchone()
            current_epoch = int(current["commit_epoch"]) if current else 0
            if current is not None and current_epoch != int(expected_epoch):
                raise ShadowContentionError(
                    f"检查点已被其他写入者提交（epoch {current_epoch} != 期望 {expected_epoch}）"
                )
            new_epoch = current_epoch + 1
            # cycle_seq 由**已提交位置**推进：两个写入者不会算出同一个 seq，
            # 也不会因各自持有旧位置而重复/回退序号；同时避开早期失败尝试留下的行。
            cycle_seq = max(
                int(current["last_cycle_seq"]) if current else 0,
                _max_cycle_seq(conn, self.theme_id),
            ) + 1
            cycle.cycle_seq = cycle_seq
            # CAS 成功：把新的乐观锁版本与序号写回，调用方据此得到新位置。
            position.commit_epoch = new_epoch
            position.last_cycle_seq = cycle_seq
            position.last_cycle_id = cycle.cycle_id

            for row in observations:
                conn.execute(
                    """INSERT INTO shadow_observation (
                           theme_id, article_id, content_version, provider, published_at_utc,
                           observable_at_utc, first_seen_at_utc, first_seen_cycle_seq,
                           last_verdict, last_verdict_at_utc, story_id
                       ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(theme_id, article_id, content_version) DO UPDATE SET
                           last_verdict=excluded.last_verdict,
                           last_verdict_at_utc=excluded.last_verdict_at_utc,
                           story_id=excluded.story_id,
                           observable_at_utc=MIN(
                               shadow_observation.observable_at_utc, excluded.observable_at_utc
                           )
                    """,
                    (
                        self.theme_id,
                        row["article_id"],
                        row["content_version"],
                        row.get("provider"),
                        row.get("published_at_utc"),
                        row.get("observable_at_utc"),
                        row["first_seen_at_utc"],
                        int(row["first_seen_cycle_seq"]),
                        row.get("last_verdict", "pending"),
                        row.get("last_verdict_at_utc"),
                        row.get("story_id"),
                    ),
                )

            if replace_content:
                conn.execute(
                    "DELETE FROM shadow_evidence WHERE theme_id = ? AND generation = ?",
                    (self.theme_id, int(position.generation)),
                )
                for row in evidence:
                    conn.execute(
                        """INSERT INTO shadow_evidence (
                               theme_id, generation, evidence_id, source_event_id, root_kind,
                               root_identity, claim_id, fact_key, fact_group, family, direction,
                               fact, known_at, known_at_basis, known_at_reason, published_at,
                               original_source, quality_tier, evidence_status, expires_at,
                               independence_status, core_premise, counter_outcome,
                               important_counter, uncertain, ttl_hours, article_ids_json,
                               provider_sources_json, payload_json
                           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            self.theme_id,
                            int(position.generation),
                            row["evidence_id"],
                            row.get("source_event_id") or "",
                            row.get("root_kind"),
                            row.get("root_identity"),
                            row.get("claim_id"),
                            row.get("fact_key"),
                            row.get("fact_group"),
                            row.get("family"),
                            row.get("direction"),
                            row.get("fact"),
                            row.get("known_at"),
                            row.get("known_at_basis"),
                            row.get("known_at_reason"),
                            row.get("published_at"),
                            row.get("original_source"),
                            row.get("quality_tier"),
                            row.get("evidence_status"),
                            row.get("expires_at"),
                            row.get("independence_status"),
                            row.get("core_premise"),
                            row.get("counter_outcome"),
                            1 if row.get("important_counter") else 0,
                            1 if row.get("uncertain") else 0,
                            float(row.get("ttl_hours") or 72.0),
                            json.dumps(row.get("article_ids") or [], ensure_ascii=False),
                            json.dumps(row.get("provider_sources") or [], ensure_ascii=False),
                            json.dumps(row.get("payload") or {}, ensure_ascii=False, sort_keys=True),
                        ),
                    )

                if thesis is not None:
                    conn.execute(
                        "DELETE FROM shadow_thesis WHERE theme_id = ? AND generation = ?",
                        (self.theme_id, int(position.generation)),
                    )
                    conn.execute(
                        """INSERT INTO shadow_thesis (
                               theme_id, generation, state, episode, reason, counters_json,
                               supporting_json, contradicting_json, payload_json, updated_at_utc
                           ) VALUES (?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            self.theme_id,
                            int(position.generation),
                            str(thesis.get("state") or "inactive"),
                            int(thesis.get("episode") or 1),
                            thesis.get("reason"),
                            json.dumps(
                                thesis.get("counters") or {}, ensure_ascii=False, sort_keys=True
                            ),
                            json.dumps(thesis.get("supporting") or [], ensure_ascii=False),
                            json.dumps(thesis.get("contradicting") or [], ensure_ascii=False),
                            json.dumps(
                                thesis.get("payload") or {}, ensure_ascii=False, sort_keys=True
                            ),
                            updated_at_utc,
                        ),
                    )

                for row in history_rows:
                    conn.execute(
                        """INSERT INTO shadow_history (
                               theme_id, episode, seq, cycle_seq, old_state, new_state,
                               changed_at, trigger_evidence_ids, trigger_reason, counters_json
                           ) VALUES (?,?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(theme_id, episode, seq) DO NOTHING
                        """,
                        (
                            self.theme_id,
                            int(row[0]),
                            int(row[1]),
                            cycle_seq,
                            str(row[2]),
                            str(row[3]),
                            str(row[4]),
                            json.dumps(list(row[5]), ensure_ascii=False),
                            str(row[6]),
                            json.dumps(_jsonable(row[7]), ensure_ascii=False, sort_keys=True),
                        ),
                    )

                # digest 必须覆盖**提交后的完整实际 History**（不是只算本轮新增行）。
                digest = history_digest(
                    [
                        dict(row)
                        for row in conn.execute(
                            "SELECT episode, seq, old_state, new_state, changed_at"
                            " FROM shadow_history WHERE theme_id = ?"
                            " ORDER BY episode, seq",
                            (self.theme_id,),
                        ).fetchall()
                    ]
                )
                if history_rows:
                    position.history_digest = digest

                if projection_meta is not None:
                    _upsert_by_pk(
                        conn,
                        "shadow_projection_meta",
                        {"theme_id": self.theme_id, **_jsonable(projection_meta)},
                        ["theme_id"],
                    )
                    for story in stories:
                        _upsert_by_pk(
                            conn,
                            "shadow_story_projection",
                            {
                                "theme_id": self.theme_id,
                                "story_id": story.story_id,
                                "story_namespace": story.story_namespace,
                                "cluster_key": story.cluster_key,
                                "representative_article_id": story.representative_article_id,
                                "member_article_ids": json.dumps(
                                    list(story.member_article_ids), ensure_ascii=False
                                ),
                                "alert_event_id": story.alert_event_id,
                                "member_count": int(story.member_count),
                                "note": story.note,
                                "source_fingerprint": projection_meta["source_fingerprint"],
                                "projection": getattr(
                                    story, "projection", "news_deduper_full"
                                ),
                                "updated_at_utc": updated_at_utc,
                            },
                            ["theme_id", "story_id"],
                        )
                    for article_id, story_id in story_of_article.items():
                        _upsert_by_pk(
                            conn,
                            "shadow_article_story",
                            {
                                "theme_id": self.theme_id,
                                "article_id": article_id,
                                "story_id": story_id,
                                "source_fingerprint": projection_meta["source_fingerprint"],
                            },
                            ["theme_id", "article_id"],
                        )

            _upsert_by_pk(
                conn, "shadow_observer", _position_row(position, updated_at_utc), ["theme_id"]
            )
            conn.execute(
                """INSERT INTO shadow_cycles (
                       theme_id, cycle_seq, cycle_id, status, reason, enabled,
                       boundary_utc, clock_utc, boundary_requested_utc, boundary_rejected,
                       started_at_utc, finished_at_utc, duration_ms, generation, commit_epoch,
                       input_changed, change_reasons, input_fingerprint, aggregation_calls,
                       aggregated, new_versions, reappeared_versions, total_versions,
                       backlog_versions, articles_total, evidence_total,
                       independent_source_events, state_before, state_after, episode_after,
                       history_rows_added, history_digest, error, detail_json
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    self.theme_id,
                    cycle_seq,
                    cycle.cycle_id,
                    cycle.status,
                    cycle.reason,
                    1 if cycle.enabled else 0,
                    cycle.boundary_utc,
                    cycle.clock_utc,
                    cycle.boundary_requested_utc,
                    1 if cycle.boundary_rejected else 0,
                    cycle.started_at_utc,
                    cycle.finished_at_utc,
                    int(cycle.duration_ms),
                    int(cycle.generation),
                    new_epoch,
                    1 if cycle.input_changed else 0,
                    json.dumps(list(cycle.change_reasons), ensure_ascii=False),
                    cycle.input_fingerprint,
                    int(cycle.aggregation_calls),
                    1 if replace_content else 0,
                    int(cycle.new_versions),
                    int(cycle.reappeared_versions),
                    int(cycle.total_versions),
                    int(cycle.backlog_versions),
                    int(cycle.articles_total),
                    int(cycle.evidence_total),
                    int(cycle.independent_source_events),
                    cycle.state_before,
                    cycle.state_after,
                    cycle.episode_after,
                    int(cycle.history_rows_added),
                    # 只有真正聚合的轮次才推进 digest（空轮/失败轮沿用上一次聚合计）。
                    digest if replace_content else self.last_aggregated_digest(),
                    cycle.error,
                    json.dumps(_jsonable(cycle.detail), ensure_ascii=False, sort_keys=True),
                ),
            )
            conn.execute(
                "UPDATE shadow_meta SET updated_at_utc = ? WHERE rowid = 1",
                (updated_at_utc,),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        return new_epoch


def history_digest(rows: Sequence[dict[str, Any]]) -> str:
    """按实际 History 行计算确定性摘要（写入与校验同源）。"""
    from app.themes.models import json_dumps, sha256_hex

    payload = [
        [
            int(row["episode"]),
            int(row["seq"]),
            str(row["old_state"]),
            str(row["new_state"]),
            str(row["changed_at"]),
        ]
        for row in rows
    ]
    return sha256_hex(json_dumps(payload), 32)


def _max_cycle_seq(conn: sqlite3.Connection, theme_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(cycle_seq), 0) FROM shadow_cycles WHERE theme_id = ?",
        (theme_id,),
    ).fetchone()
    return int(row[0]) if row else 0


def _position_row(position: ObserverPosition, updated_at_utc: str) -> dict[str, Any]:
    return {
        "theme_id": position.theme_id,
        "observer_id": position.observer_id,
        "config_hash": position.config_hash,
        "code_identity": position.code_identity,
        "schema_version": int(position.schema_version),
        "generation": int(position.generation),
        "commit_epoch": int(position.commit_epoch),
        "state": position.state,
        "episode": int(position.episode),
        "episode_closed": 1 if position.episode_closed else 0,
        "started_at_utc": position.started_at_utc,
        "last_changed_at_utc": position.last_changed_at_utc,
        "period_start_utc": position.period_start_utc,
        "last_evaluated_at_utc": position.last_evaluated_at_utc,
        "last_boundary_utc": position.last_boundary_utc,
        "committed_boundary_utc": position.committed_boundary_utc,
        "last_cycle_seq": int(position.last_cycle_seq),
        "last_cycle_id": position.last_cycle_id,
        "last_input_fingerprint": position.last_input_fingerprint,
        "last_attempt_at_utc": position.last_attempt_at_utc,
        "last_success_at_utc": position.last_success_at_utc,
        "consecutive_failures": int(position.consecutive_failures),
        "backlog_versions": int(position.backlog_versions),
        "last_error": position.last_error,
        "total_cycles": int(position.total_cycles),
        "total_aggregations": int(position.total_aggregations),
        "total_skipped": int(position.total_skipped),
        "total_history_rows": int(position.total_history_rows),
        "updated_at_utc": updated_at_utc,
    }


def _upsert_by_pk(
    conn: sqlite3.Connection, table: str, row: dict[str, Any], pk: Sequence[str]
) -> None:
    keys = list(row.keys())
    placeholders = ",".join("?" for _ in keys)
    updates = ",".join(f"{key}=excluded.{key}" for key in keys if key not in set(pk))
    sql = f"INSERT INTO {table} ({','.join(keys)}) VALUES ({placeholders})"
    if updates:
        sql += f" ON CONFLICT({','.join(pk)}) DO UPDATE SET {updates}"
    else:
        sql += f" ON CONFLICT({','.join(pk)}) DO NOTHING"
    conn.execute(sql, [row[key] for key in keys])


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)
