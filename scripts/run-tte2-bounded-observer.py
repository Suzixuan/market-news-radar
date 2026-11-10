#!/usr/bin/env python
"""TTE2 有限观察 Runner（snapshot-per-cycle / offline）。

设计边界（D_TASK_TTE2_BOUNDED_OBSERVER_RUNNER_R1）：
- **默认关闭**：无显式 ``--enable`` 时返回 ``disabled``，且**不创建**检查点、
  日志、锁或任何快照目录。
- 显式启用后串行运行现有 ``ShadowObserver.observe_once``；有限轮次，不无限循环。
- ``snapshot-per-cycle``：每轮先对真实源做**只读 SQLite backup** 到本轮新目录，
  该副本作为该轮不可变输入；复用现有产品观察层与**同一**派生检查点。
- 单实例：run-root 下独占锁由 OS 持有并在进程退出时释放；第二实例被拒绝且
  不影响第一实例。
- 即时日志：JSONL **逐行 append + flush**，运行中即可读。
- 停止：``stop.requested`` sentinel + Ctrl+C；等待期及时停止，计算中只标
  ``stop_requested`` 并等当前轮安全结束，不承诺产品没有的途中取消。
- 本工具不改产品、不建平行新闻链、不接网络/Provider/AI/Telegram。

用法见 ``--help`` 或报告文档。
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import math
import json
import os
import shutil
import signal
import sqlite3
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND = REPO_ROOT / "backend"

# ---------------------------------------------------------------------------
# 0. 网络拒绝仪表：必须在任何产品 import 之前安装
# ---------------------------------------------------------------------------


def install_network_guard(explicit_path: Path | None = None) -> Any:
    """在**任何产品 import 之前**加载既有网络拒绝仪表（不重写、不改语义）。"""
    candidates = []
    if explicit_path is not None:
        candidates.append(Path(explicit_path))
    candidates.append(BACKEND / "tests" / "tte2_net_deny.py")
    for candidate in candidates:
        if candidate.is_file():
            spec = importlib.util.spec_from_file_location(
                "tte2_net_deny_runtime", candidate
            )
            if spec is None or spec.loader is None:  # pragma: no cover
                continue
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            module.install()
            return module
    raise SystemExit(
        "找不到网络拒绝仪表（tte2_net_deny.py）；拒绝在无拒绝桩的情况下运行"
    )


# ---------------------------------------------------------------------------
# 1. 日志（JSONL 即时 append + flush）
# ---------------------------------------------------------------------------


class JsonlLog:
    """逐行 append + flush 的 JSONL 日志；运行中即可读。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and self.path.stat().st_size:
            with self.path.open("rb") as previous:
                previous.seek(-1, os.SEEK_END)
                incomplete = previous.read(1) != b"\n"
            if incomplete:
                with self.path.open("ab") as previous:
                    previous.write(b"\n")
        self._handle = self.path.open("a", encoding="utf-8")
        self._lock = threading.Lock()

    def emit(self, event: str, **fields: Any) -> dict[str, Any]:
        record = {
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "monotonic": time.monotonic(),
            "event": event,
        }
        record.update(fields)
        line = json.dumps(record, ensure_ascii=False, default=str)
        with self._lock:
            self._handle.write(line + "\n")
            self._handle.flush()
            os.fsync(self._handle.fileno())
        return record

    def close(self) -> None:
        with self._lock:
            if not self._handle.closed:
                self._handle.flush()
                self._handle.close()

    def tail(self, limit: int | None = 20) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        if limit is not None:
            lines = lines[-limit:]
        out = []
        for line in lines:
            with contextlib.suppress(json.JSONDecodeError):
                out.append(json.loads(line))
        return out


# ---------------------------------------------------------------------------
# 2. 单实例独占锁（OS 持有，进程退出即释放）
# ---------------------------------------------------------------------------


class SingleInstanceLock:
    """独占锁：Windows 用 ``msvcrt.locking``，POSIX 用 ``fcntl.flock``。

    锁由 OS 随进程退出释放，**不用"文件存在"当永久锁**。
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle: Any = None
        self.acquired = False

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 用 os.open 而非 "a+"（append 模式会让写入位置停在文件尾，
        # 使 msvcrt.locking 锁在非 0 偏移上，第二个实例反而成功）。
        flags = os.O_RDWR | os.O_CREAT
        fd = os.open(self.path, flags, 0o644)
        handle = os.fdopen(fd, "r+", encoding="utf-8")
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                # 保证文件至少 1 字节，否则 LK_NBLCK 可能立即失败
                if os.fstat(fd).st_size == 0:
                    handle.write(" ")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover - Windows 为主
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        self.acquired = True
        payload = json.dumps(
            {
                "pid": os.getpid(),
                "started_at_utc": datetime.now(timezone.utc).isoformat(),
            },
            ensure_ascii=False,
        ).ljust(1)
        handle.seek(0)
        handle.truncate()
        handle.write(" ")
        handle.seek(0)
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
        return True

    def release(self) -> None:
        handle = self._handle
        if handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                with contextlib.suppress(OSError):
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:  # pragma: no cover
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
            self._handle = None
            self.acquired = False

    def __enter__(self) -> "SingleInstanceLock":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


# ---------------------------------------------------------------------------
# 3. 路径防护（源/输出隔离、别名、大小写、相对路径）
# ---------------------------------------------------------------------------


class PathGuardError(RuntimeError):
    pass


def _norm(path: Path | str) -> str:
    resolved = Path(path)
    with contextlib.suppress(OSError):
        resolved = resolved.resolve()
    return os.path.normcase(str(resolved)).rstrip("\\/")


def assert_run_root_safe(
    run_root: Path,
    *,
    market_db: Path,
    state_db: Path,
    extra_forbidden: tuple[Path, ...] = (),
) -> None:
    """run-root 必须与源文件/生产 run 目录隔离；失败在**写任何派生文件前**抛出。"""
    root = _norm(run_root)
    for label, source in (("market", market_db), ("state", state_db)):
        source_norm = _norm(source)
        if root == source_norm:
            raise PathGuardError(f"run-root 不能等于源文件（{label}）")
        if root == _norm(Path(source).parent):
            raise PathGuardError(f"run-root 不能等于源文件所在目录（{label}）")
        if root.startswith(_norm(Path(source).parent) + os.sep):
            raise PathGuardError(f"run-root 不能位于源文件所在目录内（{label}）")
        if _norm(Path(source).parent).startswith(root + os.sep):
            raise PathGuardError(
                f"run-root 不能是源文件所在目录的父目录（{label}）"
            )
    for forbidden in extra_forbidden:
        forbidden_norm = _norm(forbidden)
        if root == forbidden_norm or root.startswith(forbidden_norm + os.sep):
            raise PathGuardError(f"run-root 落在受保护目录内: {forbidden}")
    # 源文件必须存在且是普通文件
    for label, source in (("market", market_db), ("state", state_db)):
        if not Path(source).is_file():
            raise PathGuardError(f"源文件不存在（{label}）: {source}")
    # 大小写/别名：与已存在的输出比较用 samefile
    if Path(run_root).exists():
        for label, source in (("market", market_db), ("state", state_db)):
            try:
                if os.path.samefile(run_root, source):
                    raise PathGuardError(f"run-root 与源文件是同一文件（{label}）")
            except OSError:
                pass


def assert_output_inside_run_root(run_root: Path, target: Path) -> None:
    root = _norm(run_root)
    if not _norm(target).startswith(root + os.sep):
        raise PathGuardError(f"输出必须位于 run-root 内: {target}")
    if target.is_symlink() or (target.exists() and target.stat().st_nlink > 1):
        raise PathGuardError(f"输出不能使用文件别名: {target}")


# ---------------------------------------------------------------------------
# 4. 只读 backup
# ---------------------------------------------------------------------------


def read_only_backup(source: Path, target: Path) -> dict[str, Any]:
    """只读 SQLite backup 到**新文件**；不普通复制、不暂停 writer、不改源。"""
    target = Path(target)
    if target.exists():
        raise FileExistsError(f"目标已存在，拒绝覆盖: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    began = datetime.now(timezone.utc)
    monotonic_began = time.monotonic()
    src = sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    try:
        src.execute("PRAGMA query_only = ON")
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()
    ended = datetime.now(timezone.utc)
    return {
        "source": str(source),
        "target": str(target),
        "began_utc": began.isoformat(),
        "ended_utc": ended.isoformat(),
        "seconds": time.monotonic() - monotonic_began,
        "target_sha256": sha256_file(target),
        "target_bytes": target.stat().st_size,
    }


def sha256_file(path: Path | str) -> str:
    import hashlib

    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def quick_check(path: Path) -> str:
    conn = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    try:
        return str(conn.execute("PRAGMA quick_check").fetchone()[0])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 5. Runner
# ---------------------------------------------------------------------------


class StopRequested(Exception):
    """收到停止请求（sentinel 或 Ctrl+C）。"""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _projection_snapshot(checkpoint: Path, theme_id: str) -> dict[str, Any]:
    conn = sqlite3.connect(f"file:{Path(checkpoint).as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        meta_row = conn.execute(
            "SELECT * FROM shadow_projection_meta WHERE theme_id = ?", (theme_id,)
        ).fetchone()
        meta = dict(meta_row) if meta_row else None
        fingerprint = meta.get("source_fingerprint") if meta else None
        current_rows = (
            conn.execute(
                "SELECT count(*) FROM shadow_story_projection WHERE source_fingerprint = ?",
                (fingerprint,),
            ).fetchone()[0]
            if fingerprint
            else None
        )
        physical_rows = conn.execute(
            "SELECT count(*) FROM shadow_story_projection"
        ).fetchone()[0]
    finally:
        conn.close()
    return {
        "projection_meta": meta,
        "fingerprint": fingerprint,
        "current_story_rows": current_rows,
        "physical_story_rows": physical_rows,
        "built_at_utc": meta.get("built_at_utc") if meta else None,
        "build_seconds": meta.get("build_seconds") if meta else None,
    }


def _position_snapshot(store: Any) -> dict[str, Any]:
    position = store.get_position()
    return {
        "state": position.state,
        "episode": position.episode,
        "episode_closed": position.episode_closed,
        "generation": position.generation,
        "commit_epoch": position.commit_epoch,
        "committed_boundary_utc": position.committed_boundary_utc,
        "last_evaluated_at_utc": position.last_evaluated_at_utc,
        "last_success_at_utc": position.last_success_at_utc,
        "last_attempt_at_utc": position.last_attempt_at_utc,
        "consecutive_failures": position.consecutive_failures,
        "backlog_versions": position.backlog_versions,
        "last_error": position.last_error,
        "total_cycles": position.total_cycles,
        "total_aggregations": position.total_aggregations,
        "total_skipped": position.total_skipped,
    }


class Runner:
    MONITOR_ALIVE_SECONDS = 20.0

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.run_root = Path(args.run_root)
        self.checkpoint = Path(args.checkpoint)
        self.market_db = Path(args.market_db)
        self.state_db = Path(args.state_db)
        self.cycles = int(args.cycles)
        self.interval = float(args.interval_seconds)
        self.mode = args.mode
        self.attempt_id = uuid.uuid4().hex
        self.run_id = args.run_id or f"tte2run:{self.attempt_id}"
        self.stop_dir = self.run_root / "stop"
        self.stop_path = self.stop_dir / "requested"
        self.stale_stop_dir = self.run_root / "stale-stop"
        self.log: JsonlLog | None = None
        self.lock = SingleInstanceLock(self.run_root / "runner.lock")
        self.checkpoint_lock = SingleInstanceLock(Path(str(self.checkpoint) + ".runner.lock"))
        self.network: Any = None
        self.stop_requested = False
        self._monitor_stop = threading.Event()
        self._monitor: threading.Thread | None = None
        self.stop_reason: str | None = None
        self._sigint_count = 0
        self._stop_logged = False
        self._stop_log_lock = threading.Lock()
        self.identity_path = self.run_root / "runner-input-identity.json"
        self.identity: dict[str, Any] = {}

    # --- 运行前检查 -----------------------------------------------------
    def preflight(self) -> None:
        paths = [self.run_root, self.checkpoint, self.market_db, self.state_db]
        if self.mode == "offline":
            if not self.args.frozen_market or not self.args.frozen_state:
                raise PathGuardError("offline 必须提供冻结输入")
            paths += [Path(self.args.frozen_market), Path(self.args.frozen_state)]
        if any(not path.is_absolute() for path in paths):
            raise PathGuardError("来源和输出必须提供绝对路径")
        assert_run_root_safe(
            self.run_root,
            market_db=self.market_db,
            state_db=self.state_db,
        )
        if self.mode == "offline":
            assert_run_root_safe(
                self.run_root,
                market_db=Path(self.args.frozen_market),
                state_db=Path(self.args.frozen_state),
            )
        sources = [self.market_db, self.state_db]
        if self.mode == "offline":
            sources += [Path(self.args.frozen_market), Path(self.args.frozen_state)]
        from app.themes.shadow_store import assert_distinct_from_sources

        for target in (
            self.run_root / "runner.lock",
            self.run_root / "runner.jsonl",
            self.identity_path,
            self.checkpoint,
            self.checkpoint_lock.path,
            Path(str(self.checkpoint) + "-wal"),
            Path(str(self.checkpoint) + "-shm"),
            Path(str(self.checkpoint) + "-journal"),
            self.stop_path,
        ):
            assert_output_inside_run_root(self.run_root, target)
            assert_distinct_from_sources(target, sources)
        for directory in (self.run_root / "inputs", self.stale_stop_dir, self.stop_dir):
            assert_output_inside_run_root(self.run_root, directory)
        if self.args.theme_id != "MEMORY_STORAGE":
            raise PathGuardError("本包只允许 MEMORY_STORAGE")
        product_files = sorted(
            list((BACKEND / "app").rglob("*.py"))
            + list((REPO_ROOT / "config").rglob("*.yaml"))
        )
        product_files += [Path(__file__), BACKEND / "tests" / "tte2_net_deny.py"]
        self.identity = {
            "contract": "bounded-runner:1",
            "mode": self.mode,
            "checkpoint": _norm(self.checkpoint),
            "theme_id": self.args.theme_id,
            "market_db": _norm(self.market_db),
            "state_db": _norm(self.state_db),
            "runtime_sha256": {
                str(path.relative_to(REPO_ROOT)): sha256_file(path)
                for path in product_files
            },
        }
        if self.mode == "offline":
            self.identity["frozen_inputs"] = {
                _norm(Path(value)): sha256_file(Path(value))
                for value in (self.args.frozen_market, self.args.frozen_state)
            }

    def _assert_checkpoint_state(self) -> None:
        """锁之后的检查点身份门：resume 语义与既有检查点必须一致。"""
        if self.args.resume and not self.checkpoint.exists() and not self.identity_path.is_file():
            raise SystemExit(
                f"--resume 要求检查点已存在（同一身份合同）：{self.checkpoint}"
            )
        if not self.args.resume and self.checkpoint.exists():
            raise SystemExit(
                f"检查点已存在但未提供 --resume，拒绝在既有派生库上继续：{self.checkpoint}"
            )
        if self.args.resume:
            if not self.identity_path.is_file():
                raise SystemExit("恢复缺少 runner 身份清单；保留旧目录，使用新输出")
            previous = json.loads(self.identity_path.read_text(encoding="utf-8"))
            if previous != self.identity:
                raise SystemExit("恢复身份不兼容：模式、来源、产品或工具已变化")
            if self.checkpoint.exists() and quick_check(self.checkpoint) != "ok":
                raise SystemExit("恢复检查点 quick_check 失败")
        elif self.identity_path.exists() or (self.run_root / "runner.jsonl").exists():
            raise SystemExit("输出已有运行现场；不能以新检查点复用旧日志")
        else:
            with self.identity_path.open("x", encoding="utf-8") as handle:
                json.dump(self.identity, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())

    # --- 提交后日志缺失的对账 -------------------------------------------
    def _reconcile_recovered_commit(self) -> None:
        """一轮已提交但 cycle_finish 日志缺失时，用检查点已提交记录补记。

        保留原缺口；不伪造原结束时间、不重复消费。
        """
        from app.themes.shadow_store import ShadowStore

        if not self.checkpoint.exists() or self.log is None:
            return
        logged_cycle_seqs = {
            row.get("cycle_seq")
            for row in self.log.tail(limit=None)
            if row.get("event") in {"cycle_finish", "recovered_commit"}
        }
        store = ShadowStore.open_read_only(self.checkpoint, theme_id=self.args.theme_id)
        try:
            committed = store.cycles(limit=None)
        finally:
            store.close()
        for cycle in committed:
            seq = cycle.get("cycle_seq")
            if seq in logged_cycle_seqs:
                continue
            self.log.emit(
                "recovered_commit",
                run_id=self.run_id,
                attempt_id=self.attempt_id,
                cycle_seq=seq,
                cycle_id=cycle.get("cycle_id"),
                status=cycle.get("status"),
                committed_boundary_utc=cycle.get("boundary_utc")
                if cycle.get("status") in {"ok", "skipped"} else None,
                boundary_utc=cycle.get("boundary_utc"),
                recorded_finished_at_utc=cycle.get("finished_at_utc"),
                evidence_total=cycle.get("evidence_total"),
                articles_total=cycle.get("articles_total"),
                note=(
                    "检查点已提交但原 cycle_finish 日志缺失：按已提交记录补记，"
                    "不伪造原结束时间、不重复消费"
                ),
            )

    # --- 停止 -----------------------------------------------------------
    def _install_signal_handler(self) -> None:
        def handler(signum, _frame):  # noqa: ANN001
            self._sigint_count += 1
            self.stop_requested = True
            self.stop_reason = f"signal:{signum}"
            # 信号处理器只置标记，不能重入被中断的日志锁。

        signal.signal(signal.SIGINT, handler)
        with contextlib.suppress(AttributeError, ValueError):
            signal.signal(signal.SIGTERM, handler)

    def _check_stop_sentinel(self) -> bool:
        if self.stop_path.exists() or self.stop_requested:
            if not self.stop_requested:
                self.stop_requested = True
                self.stop_reason = "sentinel:stop/requested"
            with self._stop_log_lock:
                if not self._stop_logged and self.log is not None:
                    self.log.emit("stop_requested", source=self.stop_reason,
                                  run_id=self.run_id, attempt_id=self.attempt_id,
                                  note="计算中延迟到当前轮安全结束")
                    self._stop_logged = True
            return True
        return False

    def _archive_stale_stop(self) -> None:
        """resume 时把上一轮遗留的 stop sentinel **归档**（不删除），避免永久阻塞。

        stop 是"停止下一个动作"的信号；每轮 finish 后即被消费。
        若 operator 遗留 sentinel，下一次 resume 会立刻停 —— 这里显式归档并记录，
        保留审计痕迹，同时让 resume 真正可继续。
        """
        if self.log is None or not self.stop_path.exists():
            return
        self.stale_stop_dir.mkdir(parents=True, exist_ok=True)
        stamp = self.attempt_id
        target = self.stale_stop_dir / f"requested.{stamp}"
        try:
            os.replace(self.stop_path, target)
        except OSError as error:  # pragma: no cover
            self.log.emit("stale_stop_archive_failed", error=str(error))
            return
        self.log.emit(
            "stale_stop_archived",
            archived_to=str(target),
            note=(
                "发现上一轮遗留的 stop sentinel：已归档（未删除），"
                "本轮按显式 --resume 继续；若确实要继续停止，请重新创建 sentinel"
            ),
        )

    def _sleep_with_stop_checks(self, seconds: float, *, cycle_index: int) -> str:
        """等待期把 sleep 切片，以便及时响应 stop。返回 'stopped' 或 'elapsed'。"""
        remaining = float(seconds)
        while remaining > 0:
            if self._check_stop_sentinel():
                return "stopped"
            if self.stop_requested:
                return "stopped"
            slice_seconds = min(1.0, remaining)
            time.sleep(slice_seconds)
            remaining -= slice_seconds
        return "elapsed"

    # --- 进程存活记录 ---------------------------------------------------
    def _start_monitor(self, cycle_index: int, cycle_seq_before: Any) -> None:
        self._monitor_stop.clear()

        def loop() -> None:
            last_alive = time.monotonic()
            while not self._monitor_stop.wait(1.0):
                self._check_stop_sentinel()
                if self.log is not None and time.monotonic() - last_alive >= self.MONITOR_ALIVE_SECONDS:
                    self.log.emit(
                        "process_alive",
                        cycle_index=cycle_index,
                        cycle_seq_before=cycle_seq_before,
                        run_id=self.run_id,
                        attempt_id=self.attempt_id,
                        pid=os.getpid(),
                        note="cycle 仍未完成；这不是 worker 成功心跳或计算进度",
                    )
                    last_alive = time.monotonic()

        self._monitor = threading.Thread(target=loop, daemon=True)
        self._monitor.start()

    def _stop_monitor(self) -> None:
        self._monitor_stop.set()
        monitor = self._monitor
        if monitor is not None:
            monitor.join(timeout=2.0)
            self._monitor = None

    # --- 主流程 ---------------------------------------------------------
    def run(self) -> int:
        if not self.args.enable:
            payload = {
                "status": "disabled",
                "run_root": str(self.run_root),
                "note": "未显式 --enable：未创建检查点、日志、锁或快照目录",
            }
            print(json.dumps(payload, ensure_ascii=False))
            return 0

        self.preflight()
        self.run_root.mkdir(parents=True, exist_ok=True)
        # 单实例必须是**第一道**门：先拿锁，再谈检查点状态
        if not self.lock.acquire():
            payload = {
                "status": "rejected_second_instance",
                "run_root": str(self.run_root),
                "lock": str(self.lock.path),
                "note": "同一 run-root 已有 runner 持有独占锁；未扰动第一实例",
            }
            print(json.dumps(payload, ensure_ascii=False))
            return 3
        if not self.checkpoint_lock.acquire():
            self.lock.release()
            print(json.dumps({"status": "rejected_second_instance",
                              "note": "该检查点已有 runner 持有独占锁"}))
            return 3
        try:
            self._assert_checkpoint_state()
        except (SystemExit, Exception) as error:
            self.checkpoint_lock.release()
            self.lock.release()
            print(str(error), file=sys.stderr)
            return 1

        self.log = JsonlLog(self.run_root / "runner.jsonl")
        self._install_signal_handler()
        self.network = self.args.network_guard

        exit_code = 0
        try:
            self.log.emit(
                "run_start",
                run_id=self.run_id,
                attempt_id=self.attempt_id,
                input_identity=self.identity,
                mode=self.mode,
                cycles=self.cycles,
                interval_seconds=self.interval,
                checkpoint=str(self.checkpoint),
                run_root=str(self.run_root),
                market_db=str(self.market_db),
                state_db=str(self.state_db),
                frozen_market=self.args.frozen_market,
                frozen_state=self.args.frozen_state,
                pid=os.getpid(),
                python=sys.version.split()[0],
            )
            if self.mode == "offline":
                self.market_db = Path(self.args.frozen_market)
                self.state_db = Path(self.args.frozen_state)
                self.log.emit(
                    "offline_inputs_selected",
                    market_db=str(self.market_db),
                    state_db=str(self.state_db),
                    market_sha256=sha256_file(self.market_db),
                    state_sha256=sha256_file(self.state_db),
                )
            if self.args.resume:
                self.log.emit(
                    "resume_start",
                    checkpoint=str(self.checkpoint),
                    checkpoint_sha256=sha256_file(self.checkpoint)
                    if self.checkpoint.exists()
                    else None,
                    checkpoint_quick_check=quick_check(self.checkpoint)
                    if self.checkpoint.exists()
                    else None,
                    note="显式 resume：核验既有检查点后沿原事务与观察合同恢复",
                )
                self._archive_stale_stop()
                self._reconcile_recovered_commit()
            exit_code = self._run_cycles()
        except StopRequested as stop:
            self.log.emit("run_finish", status="stopped", reason=str(stop))
            exit_code = 4
        except Exception as error:  # noqa: BLE001 - 顶层失败口径
            self.log.emit(
                "run_finish",
                status="failed",
                error_type=type(error).__name__,
                error=str(error),
            )
            exit_code = 5
        finally:
            self._stop_monitor()
            try:
                if self.log is not None:
                    # 保持独占到最后一条退出日志关闭之后。
                    self.log.emit("run_exit", exit_code=exit_code)
                    self.log.close()
            finally:
                self.checkpoint_lock.release()
                self.lock.release()
        return exit_code

    def _run_cycles(self) -> int:
        from app.themes.config import load_theme_definition
        from app.themes.shadow import ShadowObserver, ShadowSettings
        from app.themes.shadow_store import ShadowStore

        theme = load_theme_definition()
        settings = ShadowSettings.from_theme(theme)
        settings.max_versions_per_cycle = None
        assert self.log is not None

        completed = 0
        for index in range(1, self.cycles + 1):
            if self._check_stop_sentinel() or self.stop_requested:
                raise StopRequested(self.stop_reason or "stop_requested")

            market_db, state_db = self.market_db, self.state_db
            cycle_input: dict[str, Any] = {"kind": "direct"}
            if self.mode == "snapshot-per-cycle":
                cycle_dir = self.run_root / "inputs" / self.attempt_id / f"cycle-{index:02d}"
                assert_output_inside_run_root(self.run_root, cycle_dir)
                if cycle_dir.exists():
                    raise RuntimeError(f"本轮输入目录已存在，拒绝覆盖: {cycle_dir}")
                self.log.emit("backup_start", cycle_index=index, target=str(cycle_dir))
                try:
                    market_backup = read_only_backup(
                        Path(self.args.market_db), cycle_dir / "market.db"
                    )
                    state_backup = read_only_backup(
                        Path(self.args.state_db), cycle_dir / "state.sqlite"
                    )
                except Exception as error:  # noqa: BLE001
                    self.log.emit(
                        "backup_failed",
                        cycle_index=index,
                        error_type=type(error).__name__,
                        error=str(error),
                        note="备份失败：不调用 observer、不推进成功水位",
                    )
                    self.log.emit(
                        "run_finish",
                        status="failed",
                        reason="backup_failed",
                        cycle_index=index,
                    )
                    return 5
                market_db = Path(market_backup["target"])
                state_db = Path(state_backup["target"])
                cycle_input = {
                    "kind": "snapshot",
                    "market": market_backup,
                    "state": state_backup,
                    "market_quick_check": quick_check(market_db),
                    "state_quick_check": quick_check(state_db),
                    "non_atomic_note": "两个库是顺序 backup，不是原子成对快照",
                }
                if cycle_input["market_quick_check"] != "ok" or cycle_input["state_quick_check"] != "ok":
                    raise RuntimeError("输入快照 quick_check 失败，未调用 observer")
                self.log.emit(
                    "backup_end",
                    cycle_index=index,
                    market_sha256=market_backup["target_sha256"],
                    state_sha256=state_backup["target_sha256"],
                    market_seconds=market_backup["seconds"],
                    state_seconds=state_backup["seconds"],
                )

            input_hashes_before = {
                "market": sha256_file(market_db), "state": sha256_file(state_db)
            }
            position_before = None
            checkpoint_existed = self.checkpoint.exists()
            store = ShadowStore.open_for_write(
                self.checkpoint,
                theme_id=theme.theme_id,
                created_at_utc=_utc_now().isoformat(),
                sources=(market_db, state_db),
            )
            try:
                position_before = _position_snapshot(store)
                projection_before = _projection_snapshot(self.checkpoint, theme.theme_id)
                observer = ShadowObserver(
                    theme=theme,
                    market_db=market_db,
                    state_db=state_db,
                    store=store,
                    settings=settings,
                )
                self.log.emit(
                    "cycle_start",
                    cycle_index=index,
                    run_id=self.run_id,
                    attempt_id=self.attempt_id,
                    checkpoint_created=not checkpoint_existed,
                    cycle_input=cycle_input,
                    position_before=position_before,
                    projection_before=projection_before,
                    network_attempts_before=len(self.args.network_guard.NETWORK_ATTEMPTS),
                )
                self._start_monitor(index, position_before.get("total_cycles"))
                began = time.monotonic()
                try:
                    outcome = observer.observe_once(enabled=True)
                finally:
                    elapsed = time.monotonic() - began
                    self._stop_monitor()
                cycle = outcome.cycle
                input_hashes_after = {
                    "market": sha256_file(market_db), "state": sha256_file(state_db)
                }
                if input_hashes_after != input_hashes_before:
                    raise RuntimeError("本轮冻结输入被修改；保留现场，观察不能验收")
                position_after = _position_snapshot(store)
                projection_after = _projection_snapshot(self.checkpoint, theme.theme_id)
                story_rebuilt = (
                    projection_before.get("built_at_utc")
                    != projection_after.get("built_at_utc")
                )
                self.log.emit(
                    "cycle_finish",
                    cycle_index=index,
                    run_id=self.run_id,
                    attempt_id=self.attempt_id,
                    input_hashes_before=input_hashes_before,
                    input_hashes_after=input_hashes_after,
                    wall_seconds=elapsed,
                    status=cycle.status,
                    reason=cycle.reason,
                    cycle_seq=cycle.cycle_seq,
                    cycle_id=cycle.cycle_id,
                    change_reasons=list(cycle.change_reasons),
                    aggregation_calls=cycle.aggregation_calls,
                    articles_total=cycle.articles_total,
                    new_versions=cycle.new_versions,
                    reappeared_versions=cycle.reappeared_versions,
                    backlog_versions=cycle.backlog_versions,
                    evidence_total=cycle.evidence_total,
                    state_after=cycle.state_after,
                    history_rows_added=cycle.history_rows_added,
                    boundary_utc=cycle.boundary_utc,
                    input_fingerprint=cycle.input_fingerprint,
                    position_after=position_after,
                    projection_after=projection_after,
                    story_rebuilt=story_rebuilt,
                    history_digest=store.history_digest(),
                    last_aggregated_digest=store.last_aggregated_digest(),
                    network_attempts=len(self.args.network_guard.NETWORK_ATTEMPTS),
                    note=(
                        "aggregation_calls 计数 Theme 重评，不等于 Story 重建；"
                        "以 projection built_at/指纹判断是否重建"
                    ),
                )
                if cycle.status == "failed" or self.args.network_guard.NETWORK_ATTEMPTS:
                    self.log.emit(
                        "run_finish",
                        status="failed",
                        reason="network_attempted" if self.args.network_guard.NETWORK_ATTEMPTS else f"cycle_failed:{cycle.reason}",
                        cycle_index=index,
                    )
                    return 5
            finally:
                store.close()

            completed += 1
            if index < self.cycles:
                if self._check_stop_sentinel() or self.stop_requested:
                    raise StopRequested(self.stop_reason or "stop_requested")
                self.log.emit(
                    "wait",
                    cycle_index=index,
                    seconds=self.interval,
                    note="完成后等待；等待期间可被 stop 打断",
                )
                wait_result = self._sleep_with_stop_checks(
                    self.interval, cycle_index=index
                )
                self.log.emit(
                    "wait_finish", cycle_index=index, result=wait_result
                )
                if wait_result == "stopped":
                    raise StopRequested(self.stop_reason or "stop_requested")

        self.log.emit(
            "run_finish",
            status="completed",
            cycles_completed=completed,
            network_attempts=len(self.args.network_guard.NETWORK_ATTEMPTS),
        )
        return 0


# ---------------------------------------------------------------------------
# 6. CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="TTE2 有限观察 Runner（默认关闭；snapshot-per-cycle / offline）"
    )
    parser.add_argument(
        "--enable",
        action="store_true",
        help="显式启用；未提供则返回 disabled 且不创建任何文件",
    )
    parser.add_argument(
        "--mode",
        choices=("offline", "snapshot-per-cycle"),
        default="offline",
        help="offline=使用明确冻结输入；snapshot-per-cycle=每轮只读 backup 真实源",
    )
    parser.add_argument("--market-db", required=True, help="只读 market.db 绝对路径")
    parser.add_argument("--state-db", required=True, help="只读 state.sqlite 绝对路径")
    parser.add_argument("--run-root", required=True, help="本工具独立输出根（绝对路径）")
    parser.add_argument(
        "--checkpoint",
        required=True,
        help="派生检查点 sqlite 绝对路径（必须位于 run-root 内）",
    )
    parser.add_argument("--cycles", type=int, required=True, help="有限轮次（必填）")
    parser.add_argument(
        "--interval-seconds",
        type=float,
        default=None,
        help="每轮完成后的等待秒数（必填；仅轮间）",
    )
    parser.add_argument(
        "--frozen-market", default=None, help="offline 模式的冻结 market.db"
    )
    parser.add_argument(
        "--frozen-state", default=None, help="offline 模式的冻结 state.sqlite"
    )
    parser.add_argument("--run-id", default=None, help="本次运行标识（默认时间戳）")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="显式声明在既有同一检查点上恢复（不提供则拒绝在既有检查点上继续）",
    )
    parser.add_argument(
        "--theme-id",
        default="MEMORY_STORAGE",
        help="唯一 Theme（默认 MEMORY_STORAGE）",
    )
    parser.add_argument(
        "--network-guard",
        default=None,
        help="网络拒绝仪表路径（默认 backend/tests/tte2_net_deny.py）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cycles < 1:
        parser.error("--cycles 必须 >= 1（禁止无限循环）")
    if args.interval_seconds is None:
        parser.error("--interval-seconds 必填（禁止无限循环默认值）")
    if not math.isfinite(args.interval_seconds) or args.interval_seconds < 0:
        parser.error("--interval-seconds 不能为负")

    # 网络拒绝仪表必须在任何产品 import 之前安装
    args.network_guard = install_network_guard(
        Path(args.network_guard) if args.network_guard else None
    )
    sys.path.insert(0, str(BACKEND))

    runner = Runner(args)
    try:
        return runner.run()
    except PathGuardError as error:
        print(
            json.dumps(
                {"status": "rejected_unsafe_paths", "error": str(error)},
                ensure_ascii=False,
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
