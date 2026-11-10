#!/usr/bin/env python
"""Opt-in local lifecycle controller. Aggregation belongs to the existing runner."""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone

REPO = Path(__file__).resolve().parent.parent
BOUNDED = REPO / 'scripts/run-tte2-bounded-observer.py'
STATUS = 'controller-status.json'
CONFIG = 'controller-config.json'
_BOUNDED_MODULE = None


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding='utf-8'))


def atomic_json(path: Path, value: dict) -> None:
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    with temp.open('x', encoding='utf-8') as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


def process_info(pid: int | None) -> dict:
    if not pid:
        return {'alive': False, 'creation_token': None, 'cpu_seconds': None}
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
            return {'alive': True, 'creation_token': None, 'cpu_seconds': None}
        except OSError:
            return {'alive': False, 'creation_token': None, 'cpu_seconds': None}
    class FT(ctypes.Structure):
        _fields_ = [('low', ctypes.c_ulong), ('high', ctypes.c_ulong)]
    api = ctypes.windll.kernel32
    api.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    api.OpenProcess.restype = ctypes.c_void_p
    api.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(FT)] * 4
    api.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    api.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = api.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return {'alive': False, 'creation_token': None, 'cpu_seconds': None}
    try:
        code = ctypes.c_ulong()
        creation, ended, kernel, user = FT(), FT(), FT(), FT()
        alive = bool(api.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        ok = api.GetProcessTimes(handle, *[ctypes.byref(x) for x in (creation, ended, kernel, user)])
        value = lambda x: (x.high << 32) | x.low
        return {'alive': alive, 'creation_token': str(value(creation)) if ok else None,
                'cpu_seconds': (value(kernel) + value(user)) / 10_000_000 if ok else None}
    finally:
        api.CloseHandle(handle)


def checkpoint_position(path: Path) -> dict:
    if not path.is_file():
        return {'last_cycle_seq': 0, 'last_success_at_utc': None}
    conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
    try:
        conn.execute('PRAGMA query_only=ON')
        conn.row_factory = sqlite3.Row
        row = conn.execute('SELECT last_cycle_seq,last_success_at_utc,committed_boundary_utc,state,backlog_versions,total_history_rows FROM shadow_observer WHERE theme_id=?', ('MEMORY_STORAGE',)).fetchone()
        return dict(row) if row else {'last_cycle_seq': 0, 'last_success_at_utc': None}
    finally:
        conn.close()


def load_bounded():
    global _BOUNDED_MODULE
    if _BOUNDED_MODULE is not None:
        return _BOUNDED_MODULE
    spec = importlib.util.spec_from_file_location('tte2_bounded_reused', BOUNDED)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _BOUNDED_MODULE = module
    return module


class Controller:
    def __init__(self, args):
        self.args = args
        self.root = Path(args.run_root)
        self.child_root = self.root / 'observer'
        self.checkpoint = self.child_root / 'MEMORY_STORAGE.shadow.sqlite'
        self.stop_path = self.root / 'stop/requested'
        self.child_stop = self.child_root / 'stop/requested'
        self.session = args.session_id or uuid.uuid4().hex
        self.bounded = load_bounded()
        self.stopping = False
        self.worker_pid = None
        self.worker_token = None
        self.child = None
        self.log = None
        self.offset = 0
        self.fragment = b''
        self.child_events = []
        self.restart_count = 0
        self.consecutive_failures = 0
        self.phase = 'starting'
        self.started = now()
        self.stop_before_epoch = args.launch_epoch if args.launch_epoch is not None else time.time()

    def worker_args(self, run_id: str) -> list[str]:
        result = ['--enable', '--mode', 'snapshot-per-cycle',
                  '--market-db', self.args.market_db, '--state-db', self.args.state_db,
                  '--run-root', str(self.child_root), '--checkpoint', str(self.checkpoint),
                  '--cycles', '1', '--interval-seconds', '0', '--run-id', run_id]
        if (self.child_root / 'runner-input-identity.json').exists():
            result.append('--resume')
        return result

    def prepare(self) -> None:
        if not all(Path(x).is_absolute() for x in (self.args.market_db, self.args.state_db, self.root)):
            raise ValueError('Absolute source and output paths required')
        guard = self.bounded.install_network_guard()
        self.network_guard = guard
        sys.path.insert(0, str(REPO / 'backend'))
        child_args = self.bounded.build_parser().parse_args(self.worker_args('preflight'))
        child_args.network_guard = guard
        runner = self.bounded.Runner(child_args)
        runner.preflight()
        self.bounded.assert_run_root_safe(self.root, market_db=Path(self.args.market_db), state_db=Path(self.args.state_db))
        self.safe_output(self.child_root)
        for target in (self.root / STATUS, self.root / CONFIG, self.root / 'controller.lock',
                       self.root / 'controller.jsonl', self.stop_path, self.root / 'launchers', self.root / 'workers'):
            self.safe_output(target)
        self.binding = {'contract': 'tte2-continuous-shadow:1',
                        'controller_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                        'runner_identity': runner.identity,
                        'interval_seconds': self.args.interval_seconds,
                        'retry_seconds': self.args.retry_seconds, 'max_restarts': self.args.max_restarts,
                        'minimum_free_bytes': self.args.minimum_free_bytes}
        if guard.NETWORK_ATTEMPTS:
            raise ValueError('Network attempted during controller preflight')

    def safe_output(self, path: Path) -> None:
        self.bounded.assert_output_inside_run_root(self.root, path)

    def assert_binding(self) -> None:
        path = self.root / CONFIG
        if path.exists():
            if not self.args.resume:
                raise ValueError('Existing controller requires explicit --resume')
            if read_json(path) != self.binding:
                raise ValueError('Controller/runtime/source/config identity changed; preserve run and use a new root')
        elif self.args.resume or (self.child_root / 'runner.jsonl').exists() or self.checkpoint.exists():
            raise ValueError('Resume identity missing; preserve run and use a new root')

    def publish(self, phase: str, **extra) -> dict:
        self.phase = phase
        worker = process_info(self.worker_pid)
        if self.worker_token and worker['creation_token'] != self.worker_token:
            worker['alive'] = False
            worker['cpu_seconds'] = None
        value = {'schema': 1, 'session_id': self.session, 'updated_at_utc': now(),
                 'started_at_utc': self.started, 'phase': phase, 'mode': 'snapshot-per-cycle',
                 'supervisor_pid': os.getpid(), 'supervisor_creation_token': process_info(os.getpid())['creation_token'],
                 'worker_pid': self.worker_pid, 'worker_creation_token': self.worker_token, 'worker_alive': worker['alive'],
                 'worker_cpu_seconds': worker['cpu_seconds'], 'restart_count': self.restart_count,
                 'consecutive_failures': self.consecutive_failures, 'stop_requested': self.stopping,
                 'tte_enabled_for_this_controller': True, 'theme': 'MEMORY_STORAGE',
                 'ai_enabled': False, 'theme_telegram_enabled': False,
                 'controller_network_attempts': len(self.network_guard.NETWORK_ATTEMPTS),
                 'checkpoint': str(self.checkpoint), 'position': {}, **extra}
        try:
            value['position'] = checkpoint_position(self.checkpoint)
        except sqlite3.Error:
            value['checkpoint_read_status'] = 'temporarily_unavailable'
        self.safe_output(self.root / STATUS)
        atomic_json(self.root / STATUS, value)
        return value

    def stop_requested(self) -> bool:
        if self.stopping or self.stop_path.exists():
            self.stopping = True
        return self.stopping

    def consume_events(self) -> None:
        path = self.child_root / 'runner.jsonl'
        if not path.exists():
            return
        with path.open('rb') as handle:
            handle.seek(self.offset)
            data = handle.read()
            self.offset = handle.tell()
        lines = (self.fragment + data).split(b'\n')
        self.fragment = lines.pop()
        for line in lines:
            with contextlib.suppress(json.JSONDecodeError, UnicodeDecodeError):
                row = json.loads(line)
                self.child_events.append(row)
                if row.get('event') == 'run_start':
                    self.worker_pid = row['pid']
                    self.worker_token = process_info(self.worker_pid)['creation_token']

    def wait(self, seconds: float, phase: str) -> bool:
        deadline = time.monotonic() + seconds
        next_publish = 0.0
        while time.monotonic() < deadline:
            if self.stop_requested():
                return False
            if time.monotonic() >= next_publish:
                self.publish(phase, wait_remaining_seconds=max(0, deadline - time.monotonic()))
                next_publish = time.monotonic() + 5
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))
        return not self.stop_requested()

    def one_worker(self) -> tuple[int, list[dict]]:
        worker_id = uuid.uuid4().hex
        folder = self.root / 'workers'
        self.safe_output(folder)
        folder.mkdir(exist_ok=True)
        out, err = folder / f'{worker_id}.stdout.log', folder / f'{worker_id}.stderr.log'
        for path in (out, err):
            self.safe_output(path)
        self.worker_pid = self.worker_token = None
        self.child_events = []
        self.fragment = b''
        log_path = self.child_root / 'runner.jsonl'
        self.offset = log_path.stat().st_size if log_path.exists() else 0
        flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        with out.open('x', encoding='utf-8') as stdout, err.open('x', encoding='utf-8') as stderr:
            self.child = subprocess.Popen([sys.executable, str(BOUNDED), *self.worker_args(f'continuous:{self.session}:{worker_id}')],
                                          cwd=REPO / 'backend', stdout=stdout, stderr=stderr,
                                          env={**os.environ, 'PYTHONIOENCODING': 'utf-8'}, creationflags=flags)
            self.log.emit('worker_launch', session_id=self.session, worker_id=worker_id, launcher_pid=self.child.pid)
            next_publish = 0.0
            forwarded = False
            while self.child.poll() is None:
                self.consume_events()
                if self.stop_requested() and not forwarded:
                    self.safe_output(self.child_stop)
                    self.child_stop.parent.mkdir(parents=True, exist_ok=True)
                    with self.child_stop.open('a', encoding='utf-8') as marker:
                        marker.write('controller graceful stop\n')
                    forwarded = True
                    self.log.emit('stop_forwarded', note='Only own runner; computing waits for safe cycle boundary')
                if time.monotonic() >= next_publish:
                    self.publish('stopping_worker' if self.stopping else 'observing')
                    next_publish = time.monotonic() + 5
                time.sleep(0.2)
            self.consume_events()
            code = self.child.returncode
        self.log.emit('worker_exit', session_id=self.session, worker_id=worker_id, exit_code=code)
        return code, self.child_events

    @staticmethod
    def retryable(code: int, events: list[dict]) -> bool:
        if any(row.get('network_attempts', 0) for row in events):
            return False
        if not any(row.get('event') == 'run_exit' for row in events):
            return code not in (0, 2, 3) and any(row.get('event') == 'run_start' for row in events)
        return any(row.get('event') == 'run_finish' and row.get('reason', '').startswith(('backup_failed', 'cycle_failed:source_unavailable')) for row in events)

    def run(self) -> int:
        self.prepare()
        self.root.mkdir(parents=True, exist_ok=True)
        lock = self.bounded.SingleInstanceLock(self.root / 'controller.lock')
        if not lock.acquire():
            print(json.dumps({'status': 'rejected_second_instance'}))
            return 3
        try:
            self.assert_binding()
            if not (self.root / CONFIG).exists():
                atomic_json(self.root / CONFIG, self.binding)
            if self.args.resume and self.stop_path.exists() and self.stop_path.stat().st_mtime < self.stop_before_epoch:
                archived = self.root / 'stop' / f'requested.{uuid.uuid4().hex}.archived'
                self.safe_output(archived)
                self.stop_path.rename(archived)
            self.log = self.bounded.JsonlLog(self.root / 'controller.jsonl')
            self.log.emit('controller_start', session_id=self.session, pid=os.getpid(), resume=self.args.resume)
            def signal_stop(_sig, _frame):
                self.stopping = True
            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, signal_stop)
            self.publish('starting')
            while not self.stop_requested():
                if shutil.disk_usage(self.root).free < self.args.minimum_free_bytes:
                    self.log.emit('disk_space_pause', minimum_free_bytes=self.args.minimum_free_bytes)
                    if not self.wait(30, 'paused_disk_space'):
                        break
                    continue
                code, events = self.one_worker()
                finished = [r for r in events if r.get('event') == 'cycle_finish']
                if code == 0 and len(finished) == 1 and finished[0]['status'] in ('ok', 'skipped'):
                    self.consecutive_failures = 0
                    self.log.emit('cycle_committed', cycle_seq=finished[0]['cycle_seq'], new_versions=finished[0]['new_versions'],
                                  reappeared_versions=finished[0]['reappeared_versions'], network_attempts=finished[0]['network_attempts'])
                    if not self.wait(self.args.interval_seconds, 'waiting'):
                        break
                elif self.stop_requested():
                    break
                elif self.retryable(code, events) and self.consecutive_failures < self.args.max_restarts:
                    self.consecutive_failures += 1
                    self.restart_count += 1
                    delay = self.args.retry_seconds * 2 ** (self.consecutive_failures - 1)
                    self.log.emit('worker_recovery_scheduled', restart_count=self.restart_count, delay_seconds=delay,
                                  note='Explicit controller recovery; checkpoint/runtime identity rechecked by existing runner')
                    if not self.wait(delay, 'recovering_worker'):
                        break
                else:
                    self.publish('failed', last_worker_exit_code=code)
                    self.log.emit('controller_exit', status='failed', exit_code=5)
                    return 5
            self.publish('stopped')
            self.log.emit('controller_exit', status='stopped', exit_code=0)
            return 0
        finally:
            if self.log:
                self.log.close()
            lock.release()


def status(root: Path) -> dict:
    path = root / STATUS
    if not path.is_file():
        return {'status': 'not_started', 'run_root': str(root)}
    value = read_json(path)
    owner = process_info(value.get('supervisor_pid'))
    token = value.get('supervisor_creation_token')
    value['supervisor_alive'] = owner['alive'] and (not token or token == owner['creation_token'])
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(value['updated_at_utc'])).total_seconds()
    value['heartbeat_age_seconds'] = max(0, age)
    value['status'] = value['phase'] if value['supervisor_alive'] else 'not_running'
    worker = process_info(value.get('worker_pid'))
    worker_token = value.get('worker_creation_token')
    value['worker_alive'] = worker['alive'] and (not worker_token or worker_token == worker['creation_token'])
    value['worker_cpu_seconds'] = worker['cpu_seconds'] if value['worker_alive'] else None
    if value['supervisor_alive'] and age > 60:
        value['status'] = 'stale_controller_heartbeat'
    return value


def launch(args) -> int:
    controller = Controller(args)
    controller.prepare()
    current = status(controller.root)
    if current.get('supervisor_alive'):
        print(json.dumps({'status': 'rejected_second_instance', 'supervisor_pid': current['supervisor_pid']}))
        return 3
    controller.assert_binding()
    controller.root.mkdir(parents=True, exist_ok=True)
    folder = controller.root / 'launchers'
    controller.safe_output(folder)
    folder.mkdir(exist_ok=True)
    args.session_id = controller.session
    arguments = [sys.executable, str(Path(__file__).resolve()), 'run', '--enable',
                 '--market-db', args.market_db, '--state-db', args.state_db, '--run-root', args.run_root,
                 '--interval-seconds', str(args.interval_seconds), '--retry-seconds', str(args.retry_seconds),
                 '--max-restarts', str(args.max_restarts), '--minimum-free-bytes', str(args.minimum_free_bytes),
                 '--session-id', controller.session, '--launch-epoch', str(controller.stop_before_epoch)]
    if args.resume:
        arguments.append('--resume')
    out, err = folder / f'{controller.session}.stdout.log', folder / f'{controller.session}.stderr.log'
    for path in (out, err):
        controller.safe_output(path)
    with out.open('x', encoding='utf-8') as stdout, err.open('x', encoding='utf-8') as stderr:
        child = subprocess.Popen(arguments, stdout=stdout, stderr=stderr, cwd=REPO / 'backend',
                                 env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
                                 creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
                                 start_new_session=os.name != 'nt')
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        current = status(controller.root)
        if current.get('session_id') == controller.session and current.get('supervisor_alive'):
            print(json.dumps({'status': 'started', 'supervisor_pid': current['supervisor_pid'],
                              'session_id': controller.session, 'run_root': args.run_root, 'phase': current['phase']}))
            return 0
        code = child.poll()
        if code is not None:
            print(json.dumps({'status': 'start_failed', 'exit_code': code, 'stderr_path': str(err)}))
            return code or 5
        time.sleep(0.1)
    print(json.dumps({'status': 'start_pending', 'launcher_pid': child.pid, 'run_root': args.run_root}))
    return 6


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Opt-in continuous readonly TTE shadow; start/stop/status')
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ('start', 'run'):
        p = sub.add_parser(command)
        p.add_argument('--enable', action='store_true')
        p.add_argument('--run-root', required=True)
        p.add_argument('--market-db')
        p.add_argument('--state-db')
        p.add_argument('--resume', action='store_true')
        p.add_argument('--interval-seconds', type=float, default=600)
        p.add_argument('--retry-seconds', type=float, default=5)
        p.add_argument('--max-restarts', type=int, default=3)
        p.add_argument('--minimum-free-bytes', type=int, default=1_073_741_824)
        p.add_argument('--session-id', help=argparse.SUPPRESS)
        p.add_argument('--launch-epoch', type=float, help=argparse.SUPPRESS)
    for command in ('stop', 'status'):
        p = sub.add_parser(command)
        p.add_argument('--run-root', required=True)
    args = parser.parse_args(argv)
    root = Path(args.run_root)
    if args.command in ('start', 'run') and not args.enable:
        print(json.dumps({'status': 'disabled', 'created_files': False}))
        return 0
    if not root.is_absolute():
        parser.error('run-root must be absolute')
    try:
        if args.command == 'status':
            print(json.dumps(status(root), ensure_ascii=False))
            return 0
        if args.command == 'stop':
            if not (root / CONFIG).is_file():
                print(json.dumps({'status': 'not_started'}))
                return 0
            bounded = load_bounded()
            cfg = read_json(root / CONFIG)['runner_identity']
            bounded.assert_output_inside_run_root(root, root / CONFIG)
            if cfg['checkpoint'] != bounded._norm(root / 'observer/MEMORY_STORAGE.shadow.sqlite'):
                raise ValueError('Controller root does not match persisted checkpoint identity')
            target = root / 'stop/requested'
            bounded.assert_output_inside_run_root(root, target)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('a', encoding='utf-8') as marker:
                marker.write('user requested graceful stop\n')
            print(json.dumps({'status': 'stop_requested', 'note': 'Current computing cycle finishes safely; production untouched'}))
            return 0
        if not args.market_db or not args.state_db:
            parser.error('enabled start requires market-db and state-db')
        if any(not math.isfinite(x) or x <= 0 for x in (args.interval_seconds, args.retry_seconds)):
            parser.error('interval and retry must be positive finite seconds')
        if not 0 <= args.max_restarts <= 5 or args.minimum_free_bytes < 0:
            parser.error('max-restarts must be 0..5 and minimum-free-bytes nonnegative')
        return launch(args) if args.command == 'start' else Controller(args).run()
    except (ValueError, OSError, sqlite3.Error, load_bounded().PathGuardError) as error:
        print(json.dumps({'status': 'rejected', 'error_type': type(error).__name__, 'error': str(error)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
