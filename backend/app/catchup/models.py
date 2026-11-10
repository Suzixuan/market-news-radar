from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from app.models.news import NewsItem


def utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timezone-aware time required")
    return value.astimezone(timezone.utc)


def stamp(value: datetime) -> str:
    return utc(value).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class HistoryPage:
    items: tuple[NewsItem, ...]
    raw_count: int
    next_cursor: str | None = None
    exhausted: bool = True
    rejected: int = 0
    completeness_known: bool = True
    reason: str = ""

    def __post_init__(self):
        if self.raw_count < len(self.items) + self.rejected or self.rejected < 0:
            raise ValueError("invalid history page counts")
        if self.exhausted == bool(self.next_cursor):
            raise ValueError("cursor must match terminal state")
