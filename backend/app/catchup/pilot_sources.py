"""Bounded, read-only public-source fetcher for the seven-day research pilot.

The caller owns the authorization document and the optional contact User-Agent.
Importing this module never opens the network or creates files.
"""

from __future__ import annotations

import hashlib
import html
from html.parser import HTMLParser
import ipaddress
import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx


DEFAULT_HOSTS = frozenset({
    "www.sec.gov", "data.sec.gov", "pr.aep.com", "x-energy.com",
    "www.oracle.com", "www.astrazeneca.com", "investor.vistracorp.com",
    "investors.micron.com", "investors.coreweave.com",
})
MAX_BYTES = 3 * 1024 * 1024
TIMEOUT_SECONDS = 30.0


def _utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("authorization time is missing")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("authorization time must include a zone")
    return parsed.astimezone(timezone.utc)


def _safe_url(url: str, hosts: set[str]) -> tuple[str, str]:
    if not isinstance(url, str) or len(url) > 4096 or any(ord(c) < 32 for c in url):
        raise ValueError("invalid URL")
    parts = urlsplit(url)
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise ValueError("only public HTTP(S) URLs are allowed")
    if parts.username or parts.password or "@" in parts.netloc:
        raise ValueError("URL credentials are forbidden")
    host = parts.hostname.rstrip(".").lower()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("IP literal is forbidden")
    if host in {"localhost", "localdomain"} or host.endswith((".localhost", ".local", ".internal", ".test")):
        raise ValueError("private host is forbidden")
    if host not in hosts:
        raise ValueError("host is outside the approved source list")
    if parts.port not in (None, 80, 443):
        raise ValueError("nonstandard port is forbidden")
    if parts.fragment:
        parts = parts._replace(fragment="")
    return urlunsplit(parts), host


class _Page(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.skip = 0
        self.text: list[str] = []
        self.links: list[dict[str, str]] = []
        self.dates: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = dict(attrs)
        if tag in {"script", "style", "nav", "footer", "noscript"}:
            self.skip += 1
            return
        if self.skip:
            return
        href = attrs_map.get("href") if tag == "a" else None
        if href and len(self.links) < 200:
            absolute = urljoin(self.base_url, href)
            parsed = urlsplit(absolute)
            if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password:
                self.links.append({"url": urlunsplit(parsed._replace(fragment=""))})
        if tag == "time" and attrs_map.get("datetime"):
            self.dates.append({"field": "time.datetime", "value": attrs_map["datetime"] or ""})
        if tag == "meta":
            key = (attrs_map.get("property") or attrs_map.get("name") or "").lower()
            if key in {"article:published_time", "article:modified_time", "datepublished", "date", "pubdate", "dc.date"}:
                self.dates.append({"field": key, "value": attrs_map.get("content") or ""})

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "nav", "footer", "noscript"} and self.skip:
            self.skip -= 1
        elif not self.skip and tag in {"p", "div", "h1", "h2", "h3", "li", "article", "br"}:
            self.text.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.text.append(data)


def _extract(body: bytes, content_type: str, url: str) -> tuple[str, list[dict[str, str]], list[dict[str, str]]]:
    if "html" not in content_type.lower():
        return body.decode("utf-8", errors="replace"), [], []
    parser = _Page(url)
    parser.feed(body.decode("utf-8", errors="replace"))
    clean = re.sub(r"[ \t]+", " ", html.unescape("".join(parser.text)))
    clean = re.sub(r"\n\s*\n+", "\n", clean).strip()
    return clean, parser.links, parser.dates


class SourceClient:
    """A fail-closed, serial HTTP client with one SQLite ledger per pilot root."""

    def __init__(self, root: str | Path, authorization_dict: dict) -> None:
        self.root = Path(root).resolve()
        self.authorization = dict(authorization_dict)
        self.start = _timestamp(self.authorization.get("start_utc"))
        self.end = _timestamp(self.authorization.get("end_utc"))
        if self.end <= self.start or (self.end - self.start).total_seconds() > 168 * 3600:
            raise ValueError("invalid seven-day authorization window")
        self.cap = min(400, int(self.authorization.get("new_source_request_total_cap", 0)))
        self.metadata_cap = min(4, int(self.authorization.get("price_and_model_metadata_requests_cap", 0)))
        if self.cap <= 0 or self.metadata_cap < 0:
            raise ValueError("request caps are missing or invalid")
        allowed = self.authorization.get("allowed_hosts") or []
        self.hosts = set(DEFAULT_HOSTS) | {str(host).lower().rstrip(".") for host in allowed}
        for host in self.hosts:
            _safe_url("https://" + host + "/", self.hosts)
        self.db_path = self.root / "source_http_ledger.sqlite"

    def _control(self) -> None:
        if self.authorization.get("enabled") is not True or self.authorization.get("authorized") is not True:
            raise PermissionError("pilot authorization is not active")
        control_path = self.root / "CONTROL.json"
        control = json.loads(control_path.read_text(encoding="utf-8"))
        if control.get("enabled") is not True:
            raise PermissionError("pilot control is disabled")
        now = _utc()
        if not self.start <= now < self.end:
            raise PermissionError("outside authorized time window")

    def _connect(self) -> sqlite3.Connection:
        self.root.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        con.execute("PRAGMA busy_timeout=30000")
        con.execute("CREATE TABLE IF NOT EXISTS attempts (id INTEGER PRIMARY KEY, url TEXT NOT NULL, host TEXT NOT NULL, category TEXT NOT NULL, reserved_at TEXT NOT NULL, started_at TEXT, fetched_at TEXT, status INTEGER, error TEXT, sha256 TEXT, result_path TEXT, scheduled_epoch REAL NOT NULL)")
        return con

    def _reserve(self, con: sqlite3.Connection, url: str, host: str, category: str) -> tuple[int, float]:
        con.execute("BEGIN IMMEDIATE")
        try:
            total = con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
            if total >= self.cap:
                raise PermissionError("source HTTP cap exhausted")
            metadata = con.execute("SELECT COUNT(*) FROM attempts WHERE category='metadata'").fetchone()[0]
            if category == "metadata" and metadata >= self.metadata_cap:
                raise PermissionError("metadata HTTP cap exhausted")
            last_any = con.execute("SELECT MAX(scheduled_epoch) FROM attempts").fetchone()[0] or 0.0
            last_host = con.execute("SELECT MAX(scheduled_epoch) FROM attempts WHERE host=?", (host,)).fetchone()[0] or 0.0
            scheduled = max(time.time(), last_any + 1.0, last_host + 2.0)
            row = con.execute("INSERT INTO attempts(url,host,category,reserved_at,scheduled_epoch) VALUES(?,?,?,?,?)", (url, host, category, _iso(_utc()), scheduled))
            con.execute("COMMIT")
            return int(row.lastrowid), scheduled
        except Exception:
            con.execute("ROLLBACK")
            raise

    def fetch(self, url: str, category: str = "source", user_agent: str | None = None) -> dict:
        """Fetch exactly once. Redirects/failures consume a slot; no automatic retry."""
        self._control()
        if category not in {"source", "metadata"}:
            raise ValueError("unsupported request category")
        url, host = _safe_url(url, self.hosts)
        con = self._connect()
        try:
            cached = con.execute("SELECT result_path,fetched_at FROM attempts WHERE url=? AND category=? AND result_path IS NOT NULL ORDER BY id DESC LIMIT 1", (url, category)).fetchone()
            if cached and Path(cached[0]).is_file():
                result = json.loads(Path(cached[0]).read_text(encoding="utf-8"))
                if (_utc() - _timestamp(cached[1])).total_seconds() < 12 * 3600:
                    return {**result, "cache": True}
            attempt_id, scheduled = self._reserve(con, url, host, category)
            time.sleep(max(0.0, scheduled - time.time()))
            self._control()
            if (_timestamp(self.authorization['end_utc']) - _utc()).total_seconds() < TIMEOUT_SECONDS:
                raise PermissionError('insufficient authorized time for source request')
            con.execute("UPDATE attempts SET started_at=? WHERE id=?", (_iso(_utc()), attempt_id))
            status = None
            body = b""
            content_type = ""
            error = None
            redirect_url = None
            try:
                headers = {"User-Agent": user_agent} if user_agent else {}
                with httpx.Client(follow_redirects=False, timeout=TIMEOUT_SECONDS, trust_env=False) as client:
                    with client.stream("GET", url, headers=headers) as response:
                        status = response.status_code
                        content_type = response.headers.get("content-type", "")
                        if response.status_code in (301, 302, 303, 307, 308):
                            candidate = urljoin(url, response.headers.get('location', ''))
                            try:
                                redirect_url, _ = _safe_url(candidate, self.hosts)
                            except ValueError:
                                pass
                        for chunk in response.iter_bytes():
                            body += chunk
                            if len(body) > MAX_BYTES:
                                raise ValueError("response exceeds 3 MB")
            except Exception as exc:
                error = type(exc).__name__ + ": " + str(exc)[:160]
            fetched_at = _iso(_utc())
            digest = hashlib.sha256(body).hexdigest() if body else None
            text, links, dates = _extract(body, content_type, url) if body else ("", [], [])
            result_path = self.root / "source_responses" / f"{attempt_id:05d}.json"
            raw_path = self.root / "source_responses" / f"{attempt_id:05d}.raw"
            result = {"id": 'http:' + str(attempt_id), "url": url, "status": status, "text": text,
                      "links": links, "published_candidates": dates, "fetched_at": fetched_at,
                      "sha256": digest, "path": str(result_path), "raw_path": str(raw_path) if body else None,
                      "error": error, "cache": False, "redirect_url": redirect_url, "content_type": content_type}
            result_path.parent.mkdir(parents=True, exist_ok=True)
            if body:
                raw_path.write_bytes(body)
            result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            con.execute("UPDATE attempts SET fetched_at=?,status=?,error=?,sha256=?,result_path=? WHERE id=?", (fetched_at, status, error, digest, str(result_path), attempt_id))
            return result
        finally:
            con.close()

    def stats(self) -> dict:
        if not self.db_path.exists():
            return {"http_attempts": 0, "remaining": self.cap, "metadata_attempts": 0,
                    "metadata_remaining": self.metadata_cap}
        con = sqlite3.connect(self.db_path)
        try:
            total = con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
            metadata = con.execute("SELECT COUNT(*) FROM attempts WHERE category='metadata'").fetchone()[0]
            return {"http_attempts": total, "remaining": max(0, self.cap - total),
                    "metadata_attempts": metadata, "metadata_remaining": max(0, self.metadata_cap - metadata)}
        finally:
            con.close()
