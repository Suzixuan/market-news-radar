"""统一时间语义（计划书 §25）。

- 数据库与日志统一使用 UTC；业务代码只从本模块取时间。
- 美股来源时间按 America/New_York 解释后转 UTC（zoneinfo），禁止手工加减小时。
- 无可靠 session 证据时由上层写 UNKNOWN，本模块不做市场时段猜测。
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")

# 真实行情 SDK 的完整来源时间可能带毫秒（例如 `2026-09-10 11:17:47.670`）。
# strptime 的 %f 接受 1–6 位小数，因此这里同时覆盖秒精度与小数秒精度；
# 仍不接受只有日期（date-only）或缺失日期的输入——宁可 None，也不猜时间。
SOURCE_TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S.%f",
)


def utc_now() -> datetime:
    """返回带 UTC 时区的当前时间。"""
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    """返回 UTC 的 ISO-8601 字符串（秒精度），用于日志与数据库存储。"""
    return utc_now().isoformat(timespec="seconds")


def to_utc_iso(value: datetime | None) -> str | None:
    """datetime -> UTC ISO-8601 字符串；None 保持 None。"""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_ny_naive(text: str | None) -> datetime | None:
    """按 America/New_York 解释本地时间字符串并转 UTC；解析失败返回 None。"""
    if not text:
        return None
    for fmt in SOURCE_TIME_FORMATS:
        try:
            naive = datetime.strptime(text.strip(), fmt)
        except ValueError:
            continue
        return naive.replace(tzinfo=NY_TZ).astimezone(timezone.utc)
    return None
