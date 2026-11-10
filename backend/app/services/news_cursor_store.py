"""Durable collector coverage cursors, separate from the market and alert databases."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


class NewsCursorStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            with conn:
                yield conn
        finally:
            conn.close()

    def initialize(self) -> None:
        with self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS news_sync_cursors ("
                "role TEXT NOT NULL, symbol TEXT NOT NULL, "
                "last_attempt_at_utc TEXT, last_success_at_utc TEXT, "
                "PRIMARY KEY (role, symbol))"
            )

    def snapshot(self) -> dict[tuple[str, str], tuple[datetime | None, datetime | None]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT role, symbol, last_attempt_at_utc, last_success_at_utc "
                "FROM news_sync_cursors"
            ).fetchall()
        return {
            (role, symbol): (
                datetime.fromisoformat(attempt) if attempt else None,
                datetime.fromisoformat(success) if success else None,
            )
            for role, symbol, attempt, success in rows
        }

    def record(self, role: str, symbol: str, *, attempted_at: datetime,
               successful_until: datetime | None = None) -> None:
        if attempted_at.tzinfo is None or (
            successful_until is not None and successful_until.tzinfo is None
        ):
            raise ValueError("collector cursor requires timezone-aware UTC times")
        attempted = attempted_at.astimezone(timezone.utc).isoformat()
        success = successful_until.astimezone(timezone.utc).isoformat() if successful_until else None
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO news_sync_cursors "
                "(role, symbol, last_attempt_at_utc, last_success_at_utc) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(role, symbol) DO UPDATE SET "
                "last_attempt_at_utc = max(news_sync_cursors.last_attempt_at_utc, excluded.last_attempt_at_utc), "
                "last_success_at_utc = CASE "
                "WHEN excluded.last_success_at_utc IS NULL THEN news_sync_cursors.last_success_at_utc "
                "ELSE max(coalesce(news_sync_cursors.last_success_at_utc, excluded.last_success_at_utc), "
                "excluded.last_success_at_utc) END",
                (role, symbol, attempted, success),
            )
