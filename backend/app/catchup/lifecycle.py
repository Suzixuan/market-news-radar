"""Bounded, opt-in research in the existing backend/collector process."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import time

from app.catchup.digest import build_digest, render_digest
from app.catchup.models import stamp
from app.catchup.runtime import attach_to_collector, startup_plan, read_formal_snapshot
from app.catchup.store import CatchupStore, single_owner

_HISTORY = ContextVar("catchup_http", default=None)


class CatchupLifecycle:
    def __init__(self, collector, config_dir: Path, activation: Path):
        self.collector, self.config_dir, self.activation = collector, Path(config_dir), Path(activation)
        self.cfg = json.loads(self.activation.read_text(encoding="utf8"))
        self.root = Path(self.cfg["evidence_root"])
        self.root.mkdir(parents=True, exist_ok=True)
        self.status_path = self.root / "catchup-status.json"
        self.journal_path = self.root / "provider-attempts.json"
        self._task = None
        self._hooks = []
        self.job = None
        self.store = None
        self._run_deadline = None

    @staticmethod
    def now():
        return datetime.now(timezone.utc)

    @staticmethod
    def write(path, value):
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), encoding="utf8")
        temp.replace(path)

    def start(self):
        self._task = asyncio.create_task(self.run(), name="local-offline-catchup")

    async def stop(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        for client, kind, callback in self._hooks:
            if callback in client.event_hooks[kind]:
                client.event_hooks[kind].remove(callback)

    def journal(self):
        return (json.loads(self.journal_path.read_text("utf8")) if self.journal_path.exists()
                else {"reservations": [], "http_attempts": [], "http_responses": []})

    def reserve(self, row):
        if (not self.cfg.get("authorized")
                or not json.loads(self.activation.read_text("utf8")).get("authorized")
                or self.now() >= datetime.fromisoformat(self.cfg["deadline_utc"])):
            raise RuntimeError("catchup authorization ended")
        value = self.journal()
        if len(value["reservations"]) >= self.cfg["max_requests"]:
            raise RuntimeError("catchup request cap reached")
        value["reservations"].append({"seq": len(value["reservations"]) + 1,
            "provider": row["provider"], "scope": row["scope"],
            "window_id": row["id"], "start": row["start"], "end": row["end"],
            "cursor_sha256": hashlib.sha256((row["cursor"] or "").encode()).hexdigest(),
            "reserved_at": stamp(self.now())})
        self.write(self.journal_path, value)

    async def hook(self, request):
        if _HISTORY.get() != self.job:
            return
        if (self.now() >= datetime.fromisoformat(self.cfg["deadline_utc"])
                or (self._run_deadline is not None and time.monotonic() >= self._run_deadline)
                or not json.loads(self.activation.read_text("utf8")).get("authorized")):
            raise RuntimeError("history authorization expired before HTTP")
        value = self.journal()
        if len(value["http_attempts"]) >= len(value["reservations"]):
            raise RuntimeError("history request without reservation")
        value["http_attempts"].append({"seq": len(value["http_attempts"]) + 1,
            "provider": "alpaca" if request.url.host == "data.alpaca.markets" else "finnhub",
            "path": request.url.path, "attempted_at": stamp(self.now())})
        self.write(self.journal_path, value)

    async def response_hook(self, response):
        if _HISTORY.get() != self.job:
            return
        value = self.journal()
        value.setdefault("http_responses", []).append({
            "seq": len(value.get("http_responses", [])) + 1,
            "status_code": response.status_code, "received_at": stamp(self.now())})
        self.write(self.journal_path, value)

    def status(self, phase, **detail):
        self.write(self.status_path, {"phase": phase, "updated_at_utc": stamp(self.now()),
                                     "job_id": self.job, "pid": __import__("os").getpid(),
                                     "ai_enabled": False, "telegram_send_enabled": False, **detail})

    def digest(self, phase):
        coverage = self.store.coverage(self.job)
        cutoff = self.now()
        from app.catchup.status import coverage_state
        coverage = coverage_state(coverage, now=cutoff, authorized=bool(self.cfg.get('authorized')),
                                  deadline=datetime.fromisoformat(self.cfg['deadline_utc']))
        self.write(self.root / 'catchup_state.json', coverage)
        items, known = self.store.research_inputs(self.job, as_of=cutoff)
        formal = (read_formal_snapshot(Path(self.cfg["formal_snapshot"]), replay_epoch="")
                  if self.cfg.get("formal_snapshot") else None)
        value = build_digest(items, coverage=coverage, as_of=cutoff, config_dir=self.config_dir,
                             known_at=known, formal_snapshot=formal)
        path = self.store.save_digest(self.job, render_digest(value), cutoff)
        self.write(self.root / "backfill-analysis.json", value)
        self.status(phase, coverage=coverage, unique_source_articles=len(items),
                    story_count=len(value["stories"]), digest_path=str(path),
                    provider_reservations=len(self.journal()["reservations"]),
                    actual_history_http_attempts=len(self.journal()["http_attempts"]))

    async def run(self):
        try:
            if (not self.cfg.get("authorized") or not 1 <= self.cfg.get("max_requests", 0) <= 160
                    or not 0 < self.cfg.get("max_runtime_seconds", 0) <= 1800):
                if not self.status_path.exists():
                    self.status("NOT_AUTHORIZED")
                from app.catchup.status import read_pending_state
                self.write(self.root / 'catchup_state.json', read_pending_state(
                    Path(self.cfg['research_root']), now=self.now(), authorized=False))
                return
            if self.now() >= datetime.fromisoformat(self.cfg["deadline_utc"]):
                self.status("AUTHORIZATION_EXPIRED")
                return
            self.status("WAITING_EXISTING_COLLECTOR")
            # Initial realtime round must have real successful source receipts.
            roles = ("news_primary", "news_supplement")
            while True:
                if self.now() >= datetime.fromisoformat(self.cfg["deadline_utc"]):
                    self.status("HEALTH_WAIT_EXPIRED")
                    return
                entries = [self.collector.registry.entry(role) for role in roles]
                if (self.collector.running and any(e is not None and e.last_success_at_utc
                                                    and e.status == "ok" for e in entries)
                        and not self.collector._sync_lock.locked()):
                    break
                await asyncio.sleep(1)
            self.store = CatchupStore(Path(self.cfg["research_root"]))
            coordinator = attach_to_collector(self.collector, self.store, enabled=True, health_ok=True)
            start, end = (datetime.fromisoformat(self.cfg[k]) for k in ("start_utc", "end_utc"))
            self.job = startup_plan(coordinator, initial_since=start, until=end)
            coordinator.before_query = self.reserve
            seen_clients = set()
            for provider in coordinator.providers.values():
                client = getattr(provider, "_client", None)
                if client is not None and id(client) not in seen_clients:
                    seen_clients.add(id(client))
                    for kind, callback in (("request", self.hook), ("response", self.response_hook)):
                        client.event_hooks[kind].append(callback)
                        self._hooks.append((client, kind, callback))
            deadline = time.monotonic() + self.cfg["max_runtime_seconds"]
            self._run_deadline = deadline
            self.digest("RUNNING")
            last_save = time.monotonic()
            while (self.now() < datetime.fromisoformat(self.cfg["deadline_utc"])
                   and time.monotonic() < deadline
                   and len(self.journal()["reservations"]) < self.cfg["max_requests"]):
                if not json.loads(self.activation.read_text("utf8")).get("authorized"):
                    break
                if self.store.coverage(self.job)["status"] != "RUNNING":
                    break
                row = self.store.due(self.job, self.now())
                if row is None or coordinator.realtime_due():
                    await asyncio.sleep(1)
                    continue
                provider = coordinator.providers.get(row["provider"])
                limiter = getattr(provider, "limiter", None)
                # Leave headroom in the existing limiter for realtime requests.
                if limiter and limiter.used_in_window >= max(1, limiter.rate - 4):
                    await asyncio.sleep(1)
                    continue
                token = _HISTORY.set(self.job)
                try:
                    remaining = min(deadline-time.monotonic(),
                        (datetime.fromisoformat(self.cfg["deadline_utc"])-self.now()).total_seconds())
                    if remaining <= 0:
                        break
                    try:
                        await asyncio.wait_for(coordinator.tick(self.job, max_requests=1), timeout=remaining)
                    except asyncio.TimeoutError:
                        break
                finally:
                    _HISTORY.reset(token)
                with self.store.connect() as db:
                    # Authentication failures are not repeatedly retried under this pilot.
                    db.execute("UPDATE windows SET pending=0,suspected_gap=1 "
                               "WHERE job_id=? AND reason='credentials_invalid'", (self.job,))
                    self.store._finish(db, self.job)
                if time.monotonic() - last_save > 10:
                    self.digest("RUNNING")
                    last_save = time.monotonic()
                await asyncio.sleep(0.25)
            coverage = self.store.coverage(self.job)
            self.digest("FINISHED" if coverage["status"] != "RUNNING" else "BOUNDED_PAUSE")
            self.cfg["authorized"] = False
            self.cfg["closed_at_utc"] = stamp(self.now())
            self.write(self.activation, self.cfg)
        except asyncio.CancelledError:
            if self.store and self.job:
                self.digest("INTERRUPTED_RESUMABLE")
            raise
        except Exception as exc:
            # Fail-open to all existing realtime functions.
            self.status("ISOLATED_FAILURE", error_class=type(exc).__name__)
