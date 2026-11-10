"""TTE1 真实历史 replay 驱动：输入校验 + 多 theme 运行 + 审计产物导出。

- 输入只读（``mode=ro`` + ``query_only``）；开始/结束都校验 SHA-256 与 ``quick_check``。
- 输出写到独立 run-id 目录；绝不把输入路径当输出，也不修改输入 DB。
- 不调用 Provider / AI / Telegram / 价格模块；不做任何真实发送。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.themes.config import ThemeDefinition, load_theme_definition
from app.themes.engine import ThemeRunResult, replay
from app.themes.input_bridge import ReplayInputs, load_replay_inputs, provenance_summary
from app.themes.models import json_dumps, to_iso, utc_now
from app.themes.store import ThemeStore

MARKET_DB = "market.db"
STATE_DB = "state.sqlite"


class ReplayInputError(RuntimeError):
    """输入快照缺失、hash 不符或 quick_check 失败 → 停止真实 replay 部分。"""


@dataclass
class InputVerification:
    path: str
    sha256: str
    quick_check: str
    counts: dict[str, int] = field(default_factory=dict)
    matches_manifest: bool = False
    manifest_sha256: str | None = None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def quick_check(path: Path) -> str:
    conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only=ON")
        row = conn.execute("PRAGMA quick_check").fetchone()
        return str(row[0]) if row is not None else "unknown"
    finally:
        conn.close()


def table_counts(path: Path, tables: tuple[str, ...]) -> dict[str, int]:
    conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only=ON")
        output: dict[str, int] = {}
        for table in tables:
            try:
                row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()
                output[table] = int(row[0]) if row is not None else -1
            except sqlite3.Error:
                output[table] = -1
        return output
    finally:
        conn.close()


def load_manifest(path: Path | str) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ReplayInputError("input-manifest.json 根节点必须是映射")
    return payload


def verify_inputs(
    *,
    market_db: Path | str,
    state_db: Path | str,
    manifest_path: Path | str | None = None,
    allow_manifest_mismatch: bool = False,
) -> dict[str, InputVerification]:
    """开始/结束校验：hash + quick_check（+ manifest 对账）。

    manifest 记录存在但 hash 不符时，**默认直接失败**（`ReplayInputError`），
    与任务包“来源快照缺失、hash 不符，停止真实 replay 部分回报”一致。
    ``allow_manifest_mismatch=True`` 只用于诊断工具查看差异，不得用于真实 replay。
    """
    manifest: dict[str, Any] = {}
    if manifest_path is not None:
        manifest = load_manifest(manifest_path)
    databases = manifest.get("databases", {}) if isinstance(manifest, dict) else {}
    output: dict[str, InputVerification] = {}
    for label, raw_path in ((MARKET_DB, market_db), (STATE_DB, state_db)):
        path = Path(raw_path)
        if not path.is_file():
            raise ReplayInputError(f"输入快照缺失: {path}")
        digest = sha256_file(path)
        check = quick_check(path)
        if check != "ok":
            raise ReplayInputError(f"{label} quick_check != ok: {check}")
        entry = databases.get(label, {}) if isinstance(databases, dict) else {}
        expected = entry.get("sha256") if isinstance(entry, dict) else None
        matches = bool(expected) and str(expected).lower() == digest.lower()
        if expected and not matches and not allow_manifest_mismatch:
            raise ReplayInputError(
                f"{label} SHA-256 与 manifest 不符：expected={expected} actual={digest}"
            )
        counts = table_counts(
            path,
            ("news_items", "news_observations")
            if label == MARKET_DB
            else ("article_state", "event_state", "outbox"),
        )
        output[label] = InputVerification(
            path=str(path),
            sha256=digest,
            quick_check=check,
            counts=counts,
            matches_manifest=matches if expected else True,
            manifest_sha256=str(expected) if expected else None,
        )
    return output


@dataclass
class ReplayRun:
    run_id: str
    output_dir: Path
    theme_ids: list[str]
    as_of: datetime
    enabled: bool
    results: dict[str, ThemeRunResult] = field(default_factory=dict)
    input_before: dict[str, InputVerification] = field(default_factory=dict)
    input_after: dict[str, InputVerification] = field(default_factory=dict)
    input_unchanged: bool = False
    store_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    history_counts: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    fingerprint: str = ""
    input_summary: dict[str, Any] = field(default_factory=dict)


def run_replay(
    *,
    market_db: Path | str,
    state_db: Path | str,
    manifest_path: Path | str | None,
    output_root: Path | str,
    run_id: str,
    theme_configs: list[Path | str],
    enabled: bool,
    as_of: datetime,
    as_of_start: datetime | None = None,
    theme_definitions: list[ThemeDefinition] | None = None,
) -> ReplayRun:
    """执行一次完整 replay（可重复调用：同一 run 目录递增 generate_sequence）。"""
    if as_of.tzinfo is None:
        raise ReplayInputError("as-of 必须 timezone-aware")
    if as_of_start is not None and as_of_start.tzinfo is None:
        raise ReplayInputError("as-of-start 必须 timezone-aware")
    if as_of_start is not None and as_of_start > as_of:
        raise ReplayInputError("as-of-start 不得晚于 as-of")
    before = verify_inputs(
        market_db=market_db, state_db=state_db, manifest_path=manifest_path
    )
    output_dir = Path(output_root) / run_id
    output_dir.mkdir(parents=True, exist_ok=True)
    run = ReplayRun(
        run_id=run_id,
        output_dir=output_dir,
        theme_ids=[],
        as_of=as_of,
        enabled=bool(enabled),
        input_before=before,
    )

    definitions = (
        list(theme_definitions)
        if theme_definitions is not None
        else [load_theme_definition(path) for path in theme_configs]
    )
    if not definitions:
        raise ReplayInputError("未提供任何 theme 配置")
    inputs: ReplayInputs = load_replay_inputs(
        market_db, state_db, as_of=as_of, as_of_start=as_of_start
    )
    run.input_summary = provenance_summary(inputs)
    from app.themes.input_bridge import provenance_fingerprint

    run.fingerprint = provenance_fingerprint(inputs)

    store_path = output_dir / "themes.sqlite"

    for definition in definitions:
        run.theme_ids.append(definition.theme_id)

    for definition in definitions:
        store = ThemeStore(store_path, replay_epoch="")
        sequence = store.next_generate_sequence() if store_path.exists() else 1
        epoch = f"epoch:{sequence}:{run_id}:{definition.theme_id}"
        store = ThemeStore(store_path, replay_epoch=epoch)
        try:
            result = replay(
                theme=definition,
                inputs=inputs,
                store=store,
                run_id=run_id,
                input_hashes={
                    MARKET_DB: before[MARKET_DB].sha256,
                    STATE_DB: before[STATE_DB].sha256,
                },
                enabled=bool(enabled),
            )
        except Exception as error:  # fail-open：单个 theme 失败不阻塞其它 theme / 原链
            run.errors.append(f"{definition.theme_id}:{type(error).__name__}:{error}")
            continue
        run.results[definition.theme_id] = result
        run.store_counts[definition.theme_id] = store.counts()
        run.history_counts[definition.theme_id] = len(result.history)

    after = verify_inputs(market_db=market_db, state_db=state_db, manifest_path=manifest_path)
    run.input_after = after
    run.input_unchanged = all(
        before[label].sha256 == after[label].sha256 for label in (MARKET_DB, STATE_DB)
    )
    export_artifacts(run)
    return run


def export_artifacts(run: ReplayRun) -> dict[str, str]:
    """导出本地可检查的 evidence/contribution/history/timeline 产物（含内容哈希）。"""
    output_dir = run.output_dir
    artifacts: dict[str, str] = {}

    evidence: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for theme_id, result in run.results.items():
        for contribution in result.contributions:
            row = contribution.to_row()
            row["known_at"] = to_iso(contribution.known_at)
            evidence.append(row)
        for item in result.rejected:
            rejected.append(
                {
                    "theme_id": theme_id,
                    "article_id": item.article_id,
                    "story_id": item.story_id,
                    "fact_key": item.fact_key,
                    "family": item.family,
                    "reason": item.reason,
                }
            )
        for candidate in result.economy_candidates:
            candidates.append(
                {
                    "theme_id": theme_id,
                    "article_id": candidate.article_id,
                    "story_id": candidate.story_id,
                    "detail": candidate.detail,
                }
            )

    timeline: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    for theme_id, result in run.results.items():
        for as_of, verdict, episode in result.verdicts:
            timeline.append(
                {
                    "theme_id": theme_id,
                    "as_of_utc": as_of,
                    "episode": episode,
                    "state": verdict.state,
                    "reason": verdict.reason,
                    "counters": verdict.counters,
                    "insufficient_reasons": list(verdict.insufficient_reasons),
                    "veto_reasons": list(verdict.veto_reasons),
                    "core_premise_status": verdict.core_premise_status,
                    "window_structure": verdict.window_structure,
                }
            )
        for row in result.history:
            history.append(
                {
                    "theme_id": theme_id,
                    "episode": row[0],
                    "seq": row[1],
                    "old_state": row[2],
                    "new_state": row[3],
                    "changed_at": row[4],
                    "trigger_evidence_ids": list(row[5]),
                    "trigger_reason": row[6],
                    "counters": row[7],
                }
            )

    articles: list[dict[str, Any]] = []
    for theme_id, result in run.results.items():
        for record in result.articles:
            articles.append(
                {
                    "theme_id": theme_id,
                    "article_id": record.article_id,
                    "story_id": record.story_id,
                    "provider": record.provider,
                    "transport_source": record.transport_source,
                    "title": record.title,
                    "published_at_utc": to_iso(record.published_at),
                    "known_at_utc": to_iso(record.known_at.at),
                    "known_at_basis": record.known_at.basis,
                    "known_at_reason": record.known_at.reason,
                    "match_reason": record.match_reason,
                    "matched_entities": list(record.matched_entities),
                    "pre_post_class": record.pre_post_class,
                    "version_conflict": record.version_conflict,
                }
            )

    stories: list[dict[str, Any]] = []
    for theme_id, result in run.results.items():
        for story in result.stories:
            stories.append(
                {
                    "theme_id": theme_id,
                    "story_id": story.story_id,
                    "story_namespace": story.story_namespace,
                    "representative_article_id": story.representative_article_id,
                    "member_article_ids": list(story.member_article_ids),
                    "member_count": story.member_count,
                    "alert_event_id": story.alert_event_id,
                    "note": story.note,
                }
            )

    payloads = {
        "evidence.json": evidence,
        "articles.json": articles,
        "stories.json": stories,
        "rejected.json": rejected,
        "economy-candidates.json": candidates,
        "timeline.json": timeline,
        "history.json": history,
    }
    hashes: dict[str, Any] = {}
    for name, payload in payloads.items():
        path = output_dir / name
        path.write_text(json_dumps(payload) + "\n", encoding="utf-8")
        artifacts[name] = sha256_file(path)
        hashes[name] = artifacts[name]

    summary = {
        "run_id": run.run_id,
        "generated_at_utc": to_iso(utc_now()),
        "enabled": run.enabled,
        "as_of": to_iso(run.as_of),
        "theme_ids": run.theme_ids,
        "input_fingerprint": run.fingerprint,
        "input_before": {
            label: {
                "path": value.path,
                "sha256": value.sha256,
                "quick_check": value.quick_check,
                "matches_manifest": value.matches_manifest,
                "counts": value.counts,
            }
            for label, value in run.input_before.items()
        },
        "input_after": {
            label: {
                "sha256": value.sha256,
                "quick_check": value.quick_check,
            }
            for label, value in run.input_after.items()
        },
        "input_unchanged": run.input_unchanged,
        "input_summary": run.input_summary,
        "store_counts": run.store_counts,
        "history_counts": run.history_counts,
        "errors": run.errors,
        "artifact_sha256": hashes,
        "theme_counters": {
            theme_id: result.counters for theme_id, result in run.results.items()
        },
        "final_state": {
            theme_id: result.final_state for theme_id, result in run.results.items()
        },
    }
    summary_path = output_dir / "run-summary.json"
    summary_path.write_text(json_dumps(summary) + "\n", encoding="utf-8")
    artifacts["run-summary.json"] = sha256_file(summary_path)
    return artifacts


def parse_as_of(value: str) -> datetime:
    """解析 as-of；**不接受**无时区输入（不拿本机墙钟冒充 UTC）。"""
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise ValueError("as-of 必须带时区（例如 +00:00 或 Z）")
    return parsed.astimezone(timezone.utc)
