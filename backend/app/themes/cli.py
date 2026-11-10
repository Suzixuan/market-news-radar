"""TTE 离线 CLI（冻结参数）。

```
python -m app.themes.cli verify-inputs --market-db ... --state-db ... --manifest ...
python -m app.themes.cli replay --market-db ... --state-db ... --manifest ... \
    --output-run <run-id> --output-root <dir> --theme-config <yaml> \
    --enable --as-of-start <ISO> --as-of-end <ISO>
python -m app.themes.cli report --run-dir <dir> [--format markdown|json]

python -m app.themes.cli shadow-status --market-db ... --state-db ... \
    --checkpoint <sqlite> [--theme-config <yaml>]
python -m app.themes.cli shadow-once --market-db ... --state-db ... \
    --checkpoint <sqlite> --enable [--projection-as-of <ISO>] [--reconcile]
```

- ``--enable`` 必须显式给；缺省即 disabled 干跑（aggregation 调用 0，不建状态）。
- ``shadow-*`` 是 TTE2 观察层：默认关闭、只读输入、不发送任何消息。
- 不接生产入口，不调用 Provider / AI / Telegram / 价格模块，不做真实发送。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from app.themes.config import ThemeDefinition, TteConfigError, load_theme_definition
from app.themes.models import json_dumps
from app.themes.replay import (
    ReplayInputError,
    parse_as_of,
    run_replay,
    verify_inputs,
)
from app.themes.store import ThemeStore

DEFAULT_OUTPUT_ROOT = ".run/tte0-tte1-output-20261007"
DEFAULT_SHADOW_ROOT = ".run/tte2-shadow"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.themes.cli",
        description="Theme Thesis Engine（TTE0/TTE1）离线工具",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    verify = sub.add_parser("verify-inputs", help="只读校验输入 hash 与 quick_check")
    verify.add_argument("--market-db", required=True)
    verify.add_argument("--state-db", required=True)
    verify.add_argument("--manifest", default=None)

    replay_parser = sub.add_parser("replay", help="执行离线历史 replay")
    replay_parser.add_argument("--market-db", required=True)
    replay_parser.add_argument("--state-db", required=True)
    replay_parser.add_argument("--manifest", default=None)
    replay_parser.add_argument("--output-run", required=True)
    replay_parser.add_argument("--output-root", default=DEFAULT_OUTPUT_ROOT)
    replay_parser.add_argument("--theme-config", action="append", default=None)
    replay_parser.add_argument(
        "--enable",
        action="store_true",
        help="显式启用聚合；缺省为 disabled 干跑（不建状态、不写 History）",
    )
    replay_parser.add_argument("--as-of-start", required=True)
    replay_parser.add_argument("--as-of-end", required=True)
    replay_parser.add_argument(
        "--report-json",
        default=None,
        help="把运行摘要写到该路径（便于报告脚本读取）",
    )

    report = sub.add_parser("report", help="从派生库导出审计摘要")
    report.add_argument("--run-dir", required=True)
    report.add_argument("--theme-config", default=None)
    report.add_argument("--format", choices=("markdown", "json"), default="json")

    status = sub.add_parser("shadow-status", help="只读查看 TTE2 观察检查点（不推进、不建库）")
    _add_shadow_args(status, require_enable=False)
    status.add_argument("--cycles", type=int, default=5, help="显示最近多少轮")
    status.add_argument("--format", choices=("markdown", "json"), default="json")

    once = sub.add_parser("shadow-once", help="执行一轮 TTE2 观察（默认关闭）")
    _add_shadow_args(once, require_enable=True)
    once.add_argument(
        "--projection-as-of",
        default=None,
        help="可见性边界（不得超过观察时钟；低于已提交水位时被拒绝）",
    )
    once.add_argument("--report-json", default=None)

    loop = sub.add_parser("shadow-loop", help="有限轮次/可停止的持续观察（默认关闭）")
    _add_shadow_args(loop, require_enable=True)
    loop.add_argument("--cycles", type=int, required=True, help="轮次上限（有限轮次）")
    loop.add_argument("--interval-seconds", type=float, default=None, help="轮次间隔秒数")
    loop.add_argument(
        "--projection-as-of",
        default=None,
        help="首轮可见性边界（不得超过观察时钟；低于已提交水位时被拒绝）",
    )
    loop.add_argument("--report-json", default=None)
    return parser


def _add_shadow_args(parser: argparse.ArgumentParser, *, require_enable: bool) -> None:
    parser.add_argument("--market-db", required=True)
    parser.add_argument("--state-db", required=True)
    parser.add_argument("--checkpoint", default=None, help="检查点 sqlite 路径")
    parser.add_argument("--checkpoint-root", default=DEFAULT_SHADOW_ROOT)
    parser.add_argument("--theme-config", default=None)
    if require_enable:
        parser.add_argument(
            "--enable",
            action="store_true",
            help="显式启用聚合；缺省为 disabled 干跑（不建派生状态、不创建检查点）",
        )


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "verify-inputs":
        return _cmd_verify_inputs(args)
    if args.command == "replay":
        return _cmd_replay(args)
    if args.command == "report":
        return _cmd_report(args)
    if args.command == "shadow-status":
        return _cmd_shadow_status(args)
    if args.command == "shadow-once":
        return _cmd_shadow_once(args)
    if args.command == "shadow-loop":
        return _cmd_shadow_loop(args)
    return 2  # pragma: no cover - argparse 已限制取值


def _cmd_verify_inputs(args: argparse.Namespace) -> int:
    try:
        verification = verify_inputs(
            market_db=args.market_db, state_db=args.state_db, manifest_path=args.manifest
        )
    except ReplayInputError as error:
        print(json_dumps({"ok": False, "error": str(error)}))
        return 3
    payload: dict[str, Any] = {"ok": True}
    for label, value in verification.items():
        payload[label] = {
            "path": value.path,
            "sha256": value.sha256,
            "quick_check": value.quick_check,
            "matches_manifest": value.matches_manifest,
            "counts": value.counts,
        }
    print(json_dumps(payload))
    return 0


def _cmd_replay(args: argparse.Namespace) -> int:
    config_paths = args.theme_config or [str(_default_config())]
    try:
        definitions: list[ThemeDefinition] = [
            load_theme_definition(path) for path in config_paths
        ]
    except TteConfigError as error:
        print(json_dumps({"ok": False, "error": f"theme_config_invalid: {error}"}))
        return 4
    as_of_start = parse_as_of(args.as_of_start)
    as_of_end = parse_as_of(args.as_of_end)
    if as_of_end < as_of_start:
        print(json_dumps({"ok": False, "error": "as-of-end 早于 as-of-start"}))
        return 5
    try:
        run = run_replay(
            market_db=args.market_db,
            state_db=args.state_db,
            manifest_path=args.manifest,
            output_root=args.output_root,
            run_id=args.output_run,
            theme_configs=config_paths,
            enabled=bool(args.enable),
            as_of=as_of_end,
            as_of_start=as_of_start,
            theme_definitions=definitions,
        )
    except ReplayInputError as error:
        print(json_dumps({"ok": False, "error": str(error)}))
        return 3
    payload = {
        "ok": not run.errors,
        "run_id": run.run_id,
        "output_dir": str(run.output_dir),
        "enabled": run.enabled,
        "as_of": run.as_of.isoformat(timespec="seconds"),
        "as_of_start": as_of_start.isoformat(timespec="seconds"),
        "input_unchanged": run.input_unchanged,
        "input_fingerprint": run.fingerprint,
        "final_state": {
            theme_id: result.final_state for theme_id, result in run.results.items()
        },
        "history_counts": run.history_counts,
        "store_counts": run.store_counts,
        "theme_counters": {
            theme_id: result.counters for theme_id, result in run.results.items()
        },
        "errors": run.errors,
    }
    text = json_dumps(payload)
    print(text)
    if args.report_json:
        Path(args.report_json).write_text(text + "\n", encoding="utf-8")
    return 0 if not run.errors else 6


def _default_config() -> Path:
    return Path(__file__).resolve().parents[3] / "config" / "themes" / "memory_storage.yaml"


# --- TTE2 Shadow 子命令 ---------------------------------------------------


def _load_shadow_theme(args: argparse.Namespace) -> ThemeDefinition:
    path = args.theme_config or str(_default_config())
    return load_theme_definition(path)


def _checkpoint_path(args: argparse.Namespace, theme_id: str) -> Path:
    if args.checkpoint:
        return Path(args.checkpoint)
    safe = theme_id.lower().replace("/", "_")
    return Path(args.checkpoint_root) / f"{safe}.shadow.sqlite"


def _sources(args: argparse.Namespace) -> tuple[Path, Path]:
    return Path(args.market_db), Path(args.state_db)


def _shadow_guard(path: Path, args: argparse.Namespace) -> str | None:
    """写入前的源只读守护：检查点不得与源库同文件/别名。

    返回错误信息（None = 通过）。**在创建任何目录/文件之前**执行。
    """
    from app.themes.shadow_store import ShadowPathConflict, assert_distinct_from_sources

    market, state = _sources(args)
    try:
        assert_distinct_from_sources(path, [market, state])
    except ShadowPathConflict as error:
        return str(error)
    return None


def _cmd_shadow_status(args: argparse.Namespace) -> int:
    try:
        theme = _load_shadow_theme(args)
    except TteConfigError as error:
        print(json_dumps({"ok": False, "error": f"theme_config_invalid: {error}"}))
        return 4
    from app.themes.shadow_store import (
        ShadowPathConflict,
        ShadowStore,
        ShadowStoreError,
        assert_distinct_from_sources,
    )

    path = _checkpoint_path(args, theme.theme_id)
    market, state = _sources(args)
    # status 也不接受"检查点 = 源库"这种配置（避免误用同一文件）
    try:
        assert_distinct_from_sources(path, [market, state])
    except ShadowPathConflict as error:
        print(json_dumps({"ok": False, "error": str(error), "checkpoint": str(path)}))
        return 3
    if not path.is_file():
        print(
            json_dumps(
                {
                    "ok": True,
                    "theme_id": theme.theme_id,
                    "checkpoint": str(path),
                    "exists": False,
                    "enabled_by_default": bool(theme.shadow.enabled),
                    "observer": None,
                    "note": "检查点尚未创建；status 严格只读，未创建任何文件或表",
                }
            )
        )
        return 0
    try:
        # 严格只读：mode=ro + query_only；不 initialize、不改 journal、不建表。
        with ShadowStore.open_read_only(path, theme_id=theme.theme_id) as store:
            payload = {
                "ok": True,
                "theme_id": theme.theme_id,
                "checkpoint": str(path),
                "exists": True,
                "read_only": True,
                "enabled_by_default": bool(theme.shadow.enabled),
                "integrity": store.integrity_report(),
                "observer": store.get_position().__dict__,
                "observations": len(store.observations()),
                "history_rows": len(store.history_rows()),
                "projection": store.projection_meta(),
                "recent_cycles": store.cycles(limit=int(args.cycles)),
            }
    except ShadowStoreError as error:
        print(json_dumps({"ok": False, "error": str(error)}))
        return 3
    if args.format == "json":
        print(json_dumps(payload))
    else:
        print(_render_shadow_markdown(payload))
    return 0


def _cmd_shadow_once(args: argparse.Namespace) -> int:
    return _shadow_cycle_command(args, loops=1, continuous=False)


def _cmd_shadow_loop(args: argparse.Namespace) -> int:
    return _shadow_cycle_command(args, loops=int(args.cycles), continuous=True)


def _shadow_cycle_command(
    args: argparse.Namespace, *, loops: int, continuous: bool
) -> int:
    try:
        theme = _load_shadow_theme(args)
    except TteConfigError as error:
        print(json_dumps({"ok": False, "error": f"theme_config_invalid: {error}"}))
        return 4

    # disabled 必须在派生状态/目录初始化之前返回（不建 checkpoint、不建表）。
    if not args.enable:
        print(
            json_dumps(
                {
                    "ok": True,
                    "theme_id": theme.theme_id,
                    "checkpoint": str(_checkpoint_path(args, theme.theme_id)),
                    "status": "disabled",
                    "enabled": False,
                    "created_checkpoint": False,
                    "observer": None,
                    "cycle": None,
                    "reason": "未显式 --enable：不聚合、不建派生状态、不创建检查点",
                    "sent_messages": 0,
                    "theme_outbox_rows": 0,
                    "theme_telegram_calls": 0,
                }
            )
        )
        return 0

    from app.themes.models import utc_now
    from app.themes.shadow import ShadowObserver, ShadowSettings, run_loop
    from app.themes.shadow_store import ShadowStore, ShadowStoreError

    path = _checkpoint_path(args, theme.theme_id)
    guard = _shadow_guard(path, args)
    if guard is not None:
        print(json_dumps({"ok": False, "error": guard, "checkpoint": str(path)}))
        return 3

    projection_as_of = None
    if args.projection_as_of:
        projection_as_of = parse_as_of(args.projection_as_of)

    payload: dict[str, Any] = {
        "theme_id": theme.theme_id,
        "checkpoint": str(path),
        "sent_messages": 0,
        "theme_telegram_calls": 0,
        "theme_outbox_rows": 0,
    }
    try:
        with ShadowStore.open_for_write(
            path,
            theme_id=theme.theme_id,
            created_at_utc=utc_now().isoformat(timespec="seconds"),
            sources=_sources(args),
        ) as store:
            settings = ShadowSettings.from_theme(theme)
            observer = ShadowObserver(
                theme=theme,
                market_db=args.market_db,
                state_db=args.state_db,
                store=store,
                settings=settings,
            )
            if continuous:
                outcomes = run_loop(
                    observer,
                    enabled=True,
                    interval_seconds=float(
                        args.interval_seconds or settings.interval_seconds
                    ),
                    max_cycles=loops,
                )
                cycles = [outcome.to_dict() for outcome in outcomes]
            else:
                outcome = observer.observe_once(
                    enabled=True, projection_as_of=projection_as_of
                )
                cycles = [outcome.to_dict()]
            payload.update(
                {
                    "ok": all(row["status"] != "failed" for row in cycles),
                    "enabled": True,
                    "cycles": cycles,
                    "status": cycles[-1]["status"] if cycles else "skipped",
                    "observer": store.get_position().__dict__,
                    "quick_check": store.quick_check(),
                    "history_digest": store.history_digest(),
                }
            )
    except ShadowStoreError as error:
        print(json_dumps({"ok": False, "error": str(error), "checkpoint": str(path)}))
        return 3
    except ReplayInputError as error:
        print(json_dumps({"ok": False, "error": str(error)}))
        return 3

    text = json_dumps(payload)
    print(text)
    if args.report_json:
        Path(args.report_json).write_text(text + "\n", encoding="utf-8")
    if not payload.get("ok", True):
        return 6
    return 0


def _render_shadow_markdown(payload: dict[str, Any]) -> str:
    lines = ["# TTE2 Shadow 观察状态", ""]
    if not payload.get("exists"):
        lines.append("- 检查点尚未创建（shadow 默认关闭；status 未创建任何文件）")
        return "\n".join(lines)
    observer = payload.get("observer") or {}
    lines.append(f"- theme: `{payload.get('theme_id')}`")
    lines.append(f"- checkpoint: `{payload.get('checkpoint')}`（只读）")
    lines.append(f"- quick_check: `{(payload.get('integrity') or {}).get('quick_check')}`")
    lines.append(f"- state: `{observer.get('state')}` (episode {observer.get('episode')})")
    lines.append(f"- last_changed_at: `{observer.get('last_changed_at_utc')}`")
    lines.append(
        f"- boundary: `{observer.get('last_boundary_utc')}` "
        f"(committed `{observer.get('committed_boundary_utc')}`)"
    )
    lines.append(
        f"- cycles={observer.get('total_cycles')} "
        f"aggregations={observer.get('total_aggregations')} "
        f"skipped={observer.get('total_skipped')} "
        f"failures={observer.get('consecutive_failures')} "
        f"backlog={observer.get('backlog_versions')}"
    )
    lines.append(f"- last_success_at: `{observer.get('last_success_at_utc')}`")
    lines.append(f"- history_rows: {payload.get('history_rows')}")
    lines.append(f"- observations: {payload.get('observations')}")
    lines.append("")
    lines.append("| cycle | status | state | events | evidence | new | backlog | at |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for row in payload.get("recent_cycles", []):
        lines.append(
            f"| {row['cycle_seq']} | {row['status']} | {row.get('state_after')} | "
            f"{row.get('independent_source_events')} | {row.get('evidence_total')} | "
            f"{row.get('new_versions')} | {row.get('backlog_versions')} | "
            f"{row.get('finished_at_utc')} |"
        )
    return "\n".join(lines)


def _cmd_report(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir)
    store_path = run_dir / "themes.sqlite"
    if not store_path.is_file():
        print(json_dumps({"ok": False, "error": f"派生库不存在: {store_path}"}))
        return 3
    epochs = _epochs(store_path)
    output: dict[str, Any] = {"ok": True, "run_dir": str(run_dir), "epochs": epochs}
    for theme_id, epoch in epochs.items():
        store = ThemeStore(store_path, replay_epoch=epoch)
        output[theme_id] = {
            "epoch": epoch,
            "state": store.get_theme_state(theme_id).__dict__
            if store.get_theme_state(theme_id)
            else None,
            "history": [change.__dict__ for change in store.get_theme_changes(theme_id)],
            "counts": store.counts(),
            "quick_check": store.quick_check(),
        }
    if args.format == "json":
        print(json_dumps(output))
    else:
        print(_render_markdown(output))
    return 0


def _epochs(store_path: Path) -> dict[str, str]:
    import sqlite3

    conn = sqlite3.connect(f"{store_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT replay_epoch, theme_id FROM tte_thesis ORDER BY replay_epoch"
        ).fetchall()
    finally:
        conn.close()
    epochs: dict[str, str] = {}
    for row in rows:
        epochs.setdefault(str(row["theme_id"]), str(row["replay_epoch"]))
    return epochs


def _render_markdown(output: dict[str, Any]) -> str:
    lines = ["# TTE 派生库摘要", ""]
    for theme_id, payload in output.items():
        if not isinstance(payload, dict):
            continue
        lines.append(f"## {theme_id}")
        lines.append("")
        lines.append(f"- epoch: `{payload.get('epoch')}`")
        lines.append(f"- quick_check: `{payload.get('quick_check')}`")
        state = payload.get("state") or {}
        lines.append(f"- state: `{state.get('state')}` (episode {state.get('episode')})")
        lines.append(f"- reason: {state.get('state_reason')}")
        lines.append("")
        lines.append("| episode | seq | old | new | changed_at | reason |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        for change in payload.get("history", []):
            lines.append(
                f"| {change['episode']} | {change['seq']} | {change['old_state']} | "
                f"{change['new_state']} | {change['changed_at']} | {change['trigger_reason']} |"
            )
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
