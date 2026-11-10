"""Display-only PT session labels for the 24/7 alert path.

These labels are operational metadata.  They must never decide whether an
article is evaluated, suppressed, queued, or delivered.
"""

from __future__ import annotations

from datetime import datetime, time
from typing import Literal
from zoneinfo import ZoneInfo


NewsSession = Literal[
    "overnight", "premarket", "regular", "afterhours", "weekend", "unknown"
]


def classify_news_session(
    moment: datetime,
    *,
    timezone_name: str = "America/Los_Angeles",
) -> NewsSession:
    """Return a deterministic PT label without applying a notification gate."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("session timestamps must be timezone-aware")
    local = moment.astimezone(ZoneInfo(timezone_name))
    if local.weekday() >= 5:
        return "weekend"
    wall = local.timetz().replace(tzinfo=None)
    if time(4, 0) <= wall < time(6, 30):
        return "premarket"
    if time(6, 30) <= wall < time(13, 0):
        return "regular"
    if time(13, 0) <= wall < time(17, 0):
        return "afterhours"
    return "overnight"


def safe_news_session(
    moment: datetime,
    *,
    timezone_name: str = "America/Los_Angeles",
) -> NewsSession:
    """Fail open for processing: bad labels must never block alert evaluation."""
    try:
        return classify_news_session(moment, timezone_name=timezone_name)
    except (TypeError, ValueError, KeyError):
        return "unknown"
