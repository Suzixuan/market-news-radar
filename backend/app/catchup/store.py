"""Derived coverage journal. No schema changes to market.db or alert state."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3

from app.catchup.models import stamp, utc


@contextmanager
def single_owner(path: Path):
    """OS lock is released on process death; lock file is never deleted."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0, 2)
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        locked = False
        try:
            if __import__("os").name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
            yield
        finally:
            if locked:
                handle.seek(0)
                if __import__("os").name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class CatchupStore:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        marker = self.root / "OPT14_RESEARCH_ONLY"
        if not marker.exists():
            if self.root.exists() and any(self.root.iterdir()):
                raise ValueError("new empty research workspace required")
            self.root.mkdir(parents=True, exist_ok=True)
            marker.write_text("Isolated research; never attach the live sender.\n", encoding="utf8")
        self.path = self.root / "catchup-control.sqlite"
        self.market_path = self.root / "catchup-news.sqlite"
        self.lock_path = self.root / "catchup-owner.lock"
        with self.connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            INSERT OR IGNORE INTO meta VALUES('schema_version','1');
            INSERT OR IGNORE INTO meta VALUES('source_mode','UNBOUND');
            CREATE TABLE IF NOT EXISTS jobs(
              id TEXT PRIMARY KEY,start TEXT,end TEXT,status TEXT,created TEXT);
            CREATE TABLE IF NOT EXISTS windows(
              id INTEGER PRIMARY KEY,job_id TEXT,provider TEXT,scope TEXT,
              start TEXT,end TEXT,cursor TEXT,status TEXT DEFAULT 'PARTIAL',
              pending INTEGER DEFAULT 1,turns INTEGER DEFAULT 0,
              raw INTEGER DEFAULT 0,accepted INTEGER DEFAULT 0,deduped INTEGER DEFAULT 0,
              suspected_gap INTEGER DEFAULT 0,rate_limited INTEGER DEFAULT 0,
              reason TEXT DEFAULT '',coverage_completed_at TEXT,
              UNIQUE(job_id,provider,scope,start,end));
            CREATE TABLE IF NOT EXISTS pages(
              window_id INTEGER,cursor_key TEXT,next_cursor TEXT,completed TEXT,
              PRIMARY KEY(window_id,cursor_key));
            CREATE TABLE IF NOT EXISTS backoff(
              provider TEXT PRIMARY KEY,until TEXT,failures INTEGER,reason TEXT);
            CREATE TABLE IF NOT EXISTS versions(
              job_id TEXT,article_id TEXT,version TEXT,known_at TEXT,
              payload TEXT,discovered_via TEXT NOT NULL DEFAULT 'BACKFILL',
              PRIMARY KEY(job_id,article_id,version));
            CREATE TABLE IF NOT EXISTS digests(
              job_id TEXT PRIMARY KEY,body TEXT,fingerprint TEXT,updated TEXT);
            """)
            if db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != "1":
                raise ValueError("unsupported catchup schema")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA busy_timeout=5000")
            with db:
                yield db
        finally:
            db.close()

    def plan(self, scopes: dict[str, list[str]], *, initial_since: datetime,
             until: datetime, overlap_hours: float = 2, max_windows: int = 20000,
             lookback_hours_by_provider: dict[str, float] | None = None) -> str:
        """Resume unfinished job first. Start only from proven contiguous coverage."""
        start, end = utc(initial_since), utc(until)
        if start >= end or overlap_hours < 0:
            raise ValueError("invalid catchup bounds")
        with single_owner(self.lock_path), self.connect() as db:
            active = db.execute("SELECT id FROM jobs WHERE status='RUNNING' LIMIT 1").fetchone()
            if active:
                return active["id"]
            normalized = {p: sorted(set(v)) for p, v in sorted(scopes.items())}
            mode = db.execute("SELECT value FROM meta WHERE key='source_mode'").fetchone()[0]
            identity = json.dumps([mode, normalized, stamp(start), stamp(end), overlap_hours])
            if lookback_hours_by_provider:
                if any(hours <= 0 for hours in lookback_hours_by_provider.values()):
                    raise ValueError('positive lookback required')
                identity += json.dumps(lookback_hours_by_provider, sort_keys=True)
            job = hashlib.sha256(identity.encode()).hexdigest()[:24]
            if db.execute("SELECT 1 FROM jobs WHERE id=?", (job,)).fetchone():
                return job
            planned = []
            for provider, targets in normalized.items():
                for scope in targets:
                    if not scope:
                        raise ValueError("empty provider scope")
                    complete = [dict(r) for r in db.execute(
                        "SELECT start,end FROM windows WHERE provider=? AND scope=? AND status='COMPLETE' ORDER BY start",
                        (provider, scope))]
                    bound = start
                    for row in complete:
                        lo, hi = datetime.fromisoformat(row["start"]), datetime.fromisoformat(row["end"])
                        if lo <= bound < hi:
                            bound = hi
                    since = max(start, min(bound, end) - timedelta(hours=overlap_hours))
                    point = since
                    while point < end:
                        next_day = point.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
                        stop = min(end, next_day)
                        planned.append((job, provider, scope, stamp(point), stamp(stop)))
                        if len(planned) > max_windows:
                            raise ValueError("plan too large; choose explicit bounded tranche; no dates discarded")
                        point = stop
            db.execute("INSERT INTO jobs VALUES(?,?,?,?,?)",
                       (job, stamp(start), stamp(end), "RUNNING", stamp(datetime.now().astimezone())))
            db.executemany("INSERT INTO windows(job_id,provider,scope,start,end) VALUES(?,?,?,?,?)", planned)
            for provider, hours in (lookback_hours_by_provider or {}).items():
                limit = end - timedelta(hours=hours)
                # Do not silently drop inaccessible dates or partially intersecting windows.
                for row in list(db.execute('SELECT * FROM windows WHERE job_id=? AND provider=?', (job,provider))):
                    lo, hi = datetime.fromisoformat(row['start']), datetime.fromisoformat(row['end'])
                    if hi <= limit:
                        db.execute("UPDATE windows SET status='BLOCKED',pending=0,suspected_gap=1,reason='history_lookback_exceeded' WHERE id=?", (row['id'],))
                    elif lo < limit < hi:
                        db.execute('UPDATE windows SET start=? WHERE id=?',(stamp(limit),row['id']))
                        db.execute("INSERT INTO windows(job_id,provider,scope,start,end,status,pending,suspected_gap,reason) VALUES(?,?,?,?,?,'BLOCKED',0,1,'history_lookback_exceeded')",(job,provider,row['scope'],stamp(lo),stamp(limit)))
            if db.execute('SELECT count(*) FROM windows WHERE job_id=?',(job,)).fetchone()[0] > max_windows:
                raise ValueError('plan exceeds window cap including explicit lookback gaps')
            self._finish(db, job)
            return job

    def due(self, job: str, now: datetime):
        with self.connect() as db:
            row = db.execute("""
              SELECT w.* FROM windows w LEFT JOIN backoff b ON b.provider=w.provider
              WHERE w.job_id=? AND w.pending=1 AND (b.until IS NULL OR b.until<=?)
              ORDER BY w.end DESC,w.turns ASC,w.provider,w.scope LIMIT 1
              """, (job, stamp(now))).fetchone()
            return dict(row) if row else None

    def page_committed(self, row: dict, page, *, now: datetime,
                       accepted: int, deduped: int, versions: list):
        with self.connect() as db:
            self._runtime(db, row['id'], last_success_at=stamp(now))
            key = row["cursor"] or ""
            if db.execute("SELECT 1 FROM pages WHERE window_id=? AND cursor_key=?",
                          (row["id"], key)).fetchone():
                raise ValueError("already checkpointed page")
            if page.next_cursor and (page.next_cursor == row["cursor"] or db.execute(
                "SELECT 1 FROM pages WHERE window_id=? AND cursor_key=?",
                (row["id"], page.next_cursor)).fetchone()):
                raise ValueError("provider cursor loop")
            gap = page.rejected + int(not page.completeness_known)
            prior_gap = int(row["suspected_gap"])
            complete = page.exhausted and not gap and not prior_gap
            status = "COMPLETE" if complete else "PARTIAL"
            db.execute("INSERT INTO pages VALUES(?,?,?,?)",
                       (row["id"], key, page.next_cursor, stamp(now)))
            for item, known in versions:
                db.execute("INSERT OR IGNORE INTO versions(job_id,article_id,version,known_at,payload) VALUES(?,?,?,?,?)",
                           (row["job_id"], item.id, item.content_version(), stamp(known),
                            json.dumps(item.as_json(), ensure_ascii=False)))
            db.execute("""UPDATE windows SET cursor=?,pending=?,status=?,turns=turns+1,
              raw=raw+?,accepted=accepted+?,deduped=deduped+?,suspected_gap=suspected_gap+?,
              reason=?,coverage_completed_at=? WHERE id=?""",
                       (page.next_cursor, int(not page.exhausted), status, page.raw_count,
                        accepted, deduped, gap, page.reason if gap else ("prior_rejected_rows" if prior_gap else ""),
                        stamp(now) if complete else None, row["id"]))
            db.execute("DELETE FROM backoff WHERE provider=?", (row["provider"],))
            self._finish(db, row["job_id"])

    def unsupported(self, row: dict):
        with self.connect() as db:
            db.execute("UPDATE windows SET status='UNSUPPORTED',pending=0,reason='history_not_supported',suspected_gap=1 WHERE id=?",
                       (row["id"],))
            self._finish(db, row["job_id"])

    def error(self, row: dict, *, now: datetime, reason: str, delay: float | None):
        # Only known reason codes, never exception text or response headers.
        from app.providers.errors import KNOWN_REASON_CODES
        reason = reason if reason in KNOWN_REASON_CODES else "provider_error"
        with self.connect() as db:
            self._runtime(db, row['id'], last_failure_at=stamp(now), failure_class=reason)
            prev = db.execute("SELECT failures FROM backoff WHERE provider=?", (row["provider"],)).fetchone()
            count = (prev[0] if prev else 0) + 1
            seconds = max(min(900, 30 * 2 ** min(count - 1, 5)), delay or 0)
            db.execute("INSERT OR REPLACE INTO backoff VALUES(?,?,?,?)",
                       (row["provider"], stamp(utc(now) + timedelta(seconds=seconds)), count, reason))
            db.execute("UPDATE windows SET status='RETRYABLE_ERROR',turns=turns+1,reason=?,rate_limited=rate_limited+? WHERE id=?",
                       (reason, int(reason == "rate_limited"), row["id"]))

    @staticmethod
    def _runtime(db, window_id, **updates):
        key = f'window_runtime:{window_id}'
        old = db.execute('SELECT value FROM meta WHERE key=?',(key,)).fetchone()
        value = json.loads(old[0]) if old else {}
        value.update(updates)
        db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',(key,json.dumps(value)))

    def record_attempt(self, row: dict, now: datetime):
        with self.connect() as db:
            self._runtime(db,row['id'],last_attempt_at=stamp(now),attempt_stage='query_intent_before_shared_lock_not_wire_receipt')

    @staticmethod
    def _finish(db, job):
        if db.execute("SELECT COUNT(*) FROM windows WHERE job_id=? AND pending=1", (job,)).fetchone()[0]:
            return
        incomplete = db.execute("SELECT COUNT(*) FROM windows WHERE job_id=? AND status!='COMPLETE'", (job,)).fetchone()[0]
        db.execute("UPDATE jobs SET status=? WHERE id=?", ("PARTIAL" if incomplete else "COMPLETE", job))

    def coverage(self, job: str) -> dict:
        with self.connect() as db:
            head = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
            if head is None:
                raise ValueError("unknown job")
            rows = [dict(r) for r in db.execute("SELECT * FROM windows WHERE job_id=? ORDER BY end DESC,provider,scope", (job,))]
            for row in rows:
                row['query_complete'] = bool(db.execute('SELECT 1 FROM pages WHERE window_id=? AND next_cursor IS NULL',(row['id'],)).fetchone())
                row['last_completed_page_at'] = db.execute('SELECT MAX(completed) FROM pages WHERE window_id=?',(row['id'],)).fetchone()[0]
                meta = db.execute('SELECT value FROM meta WHERE key=?',(f"window_runtime:{row['id']}",)).fetchone()
                row.update(json.loads(meta[0]) if meta else {})
                backoff = db.execute('SELECT until,reason FROM backoff WHERE provider=?',(row['provider'],)).fetchone()
                row['rate_limited_until'] = backoff[0] if backoff and backoff[1]=='rate_limited' else None
                row['retry_not_before'] = backoff[0] if backoff else None
            mode = db.execute("SELECT value FROM meta WHERE key='source_mode'").fetchone()[0]
            return {**dict(head), "job_id": job, "source_mode": mode, "windows": rows,
                    "complete_windows": sum(r["status"] == "COMPLETE" for r in rows),
                    "pending_windows": sum(bool(r["pending"]) for r in rows),
                    "total_windows": len(rows), "raw": sum(r["raw"] for r in rows),
                    "accepted": sum(r["accepted"] for r in rows),
                    "deduped": sum(r["deduped"] for r in rows),
                    "ai_executed": False, "coverage_meaning": "API query windows only; not all Internet news",
                    "source_coverage_status": "PARTIAL"}

    def research_inputs(self, job: str, *, as_of: datetime | None = None):
        from app.models.news import NewsItem
        with self.connect() as db:
            rows = db.execute("SELECT * FROM versions WHERE job_id=? ORDER BY known_at,article_id,version", (job,)).fetchall()
        # For present digest select last actually observed revision, never rewrite past versions.
        latest = {}
        for row in rows:
            if as_of is not None and datetime.fromisoformat(row["known_at"]) > utc(as_of):
                continue
            latest[row["article_id"]] = row
        return ([NewsItem.model_validate_json(r["payload"]) for r in latest.values()],
                {r["article_id"]: datetime.fromisoformat(r["known_at"]) for r in latest.values()})

    def known_version(self, article_id: str, version: str):
        with self.connect() as db:
            row = db.execute("SELECT MIN(known_at) FROM versions WHERE article_id=? AND version=?",
                             (article_id, version)).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None

    def bind_mode(self, mode: str):
        if mode not in {"MOCK", "LIVE_PROVIDER"}:
            raise ValueError("unknown source provenance")
        with single_owner(self.lock_path), self.connect() as db:
            current = db.execute("SELECT value FROM meta WHERE key='source_mode'").fetchone()[0]
            fixture = db.execute("SELECT 1 FROM meta WHERE key='fixture_sha256'").fetchone()
            if fixture and mode != "MOCK":
                raise ValueError("mock workspace cannot supply live coverage")
            if current == mode:
                return
            if current != "UNBOUND" or db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]:
                raise ValueError("source mode immutable; use fresh workspace")
            db.execute("UPDATE meta SET value=? WHERE key='source_mode'", (mode,))

    def save_digest(self, job: str, body: str, now: datetime):
        fingerprint = hashlib.sha256(body.encode()).hexdigest()
        with single_owner(self.lock_path):
            with self.connect() as db:
                db.execute("INSERT INTO digests VALUES(?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET body=excluded.body,fingerprint=excluded.fingerprint,updated=excluded.updated",
                           (job, body, fingerprint, stamp(now)))
            # One local path per job; DB receipt can regenerate a missing file.
            target = self.root / f"offline-digest-{job}.md"
            temporary = target.with_suffix(".tmp")
            temporary.write_text(body, encoding="utf8")
            temporary.replace(target)
        return target
