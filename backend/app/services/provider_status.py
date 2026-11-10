"""Provider 运行状态登记与组装（M8.1，只读对外契约）。

职责：
- 让每个 Provider 的**真实**生命周期可被 API/UI 表达：selected / configured /
  status / reason_code / last_attempt_at_utc / last_success_at_utc / stale / limited；
- `last_success_at_utc` **只在真实成功时更新**；失败、跳过、降级都不刷新；
- 绝不返回密钥、Authorization 头、正文或带 token 的 URL query。

字段契约见 `PROVIDER_DATA_CONTRACT.md` §6。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from app.core.time import to_utc_iso, utc_now
from app.providers.errors import KNOWN_REASON_CODES

ROLE_QUOTE = "quote"
ROLE_NEWS_PRIMARY = "news_primary"
ROLE_NEWS_SUPPLEMENT = "news_supplement"
ROLE_NEWS_MOOMOO = "news_moomoo"
ROLE_NEWS_SEC = "news_sec"
ROLE_FLASH = "flash"

ROLE_ORDER = (ROLE_QUOTE, ROLE_NEWS_PRIMARY, ROLE_NEWS_SUPPLEMENT,
              ROLE_NEWS_MOOMOO, ROLE_NEWS_SEC, ROLE_FLASH)

STATE_NOT_SELECTED = "not_selected"
STATE_CREDENTIALS_MISSING = "credentials_missing"

#: 允许对外暴露的状态值（白名单，防止内部字符串泄漏到 UI）
KNOWN_STATES = frozenset(
    {
        "starting",
        "connected",
        "ok",
        "degraded",
        "unavailable",
        "reconnecting",
        "closed",
        STATE_NOT_SELECTED,
        STATE_CREDENTIALS_MISSING,
    }
)


@dataclass
class ProviderRuntimeEntry:
    role: str
    provider: str
    selected: bool
    configured: bool
    status: str = "starting"
    reason_code: str | None = None
    last_attempt_at_utc: datetime | None = None
    last_success_at_utc: datetime | None = None
    last_error: str | None = None
    limited: bool = False
    stale_after_seconds: float = 900.0
    registered_at_utc: datetime = field(default_factory=utc_now)
    counters: dict = field(default_factory=dict)
    consecutive_failures: int = 0
    last_recovery_at_utc: datetime | None = None
    latency_ms: float | None = None

    def is_stale(self, now: datetime) -> bool:
        """新鲜度判定：以最后一次**真实成功**为基准；从未成功则从注册时刻起算。"""
        if not self.selected:
            return False
        reference = self.last_success_at_utc or self.registered_at_utc
        return (now - reference).total_seconds() > max(1.0, self.stale_after_seconds)

    def as_json(self, now: datetime) -> dict:
        health_state = (
            "disabled" if not self.selected else
            "not_configured" if not self.configured else
            "healthy" if self.status in {"ok", "connected"} and not self.is_stale(now) else
            "down" if self.status in {"unavailable", "closed"} else "degraded"
        )
        return {
            "role": self.role,
            "provider": self.provider,
            "selected": bool(self.selected),
            "configured": bool(self.configured),
            "status": self.status if self.status in KNOWN_STATES else "unavailable",
            "reason_code": (
                self.reason_code if self.reason_code in KNOWN_REASON_CODES else None
            ),
            "last_attempt_at_utc": to_utc_iso(self.last_attempt_at_utc),
            "last_success_at_utc": to_utc_iso(self.last_success_at_utc),
            "last_error": (self.last_error or None),
            "stale": self.is_stale(now),
            "limited": bool(self.limited),
            "counters": dict(self.counters or {}),
            "consecutive_failures": self.consecutive_failures,
            "last_recovery_at_utc": to_utc_iso(self.last_recovery_at_utc),
            "latency_ms": self.latency_ms,
            "health_state": health_state,
            "articles_received": int((self.counters or {}).get("fetched", 0)),
            "error_type": self.reason_code,
        }


class ProviderStatusRegistry:
    """进程级 Provider 状态登记表（单实例；按 role 唯一）。"""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or utc_now
        self._entries: dict[str, ProviderRuntimeEntry] = {}

    # ---------- 登记 ----------

    def register(
        self,
        role: str,
        provider: str,
        *,
        selected: bool,
        configured: bool,
        stale_after_seconds: float,
    ) -> ProviderRuntimeEntry:
        status = "starting" if selected else STATE_NOT_SELECTED
        if selected and not configured:
            status = STATE_CREDENTIALS_MISSING
        entry = ProviderRuntimeEntry(
            role=role,
            provider=provider,
            selected=bool(selected),
            configured=bool(configured),
            status=status,
            reason_code=None if configured else "credentials_missing",
            stale_after_seconds=float(stale_after_seconds),
            registered_at_utc=self._clock(),
            limited=False,
        )
        self._entries[role] = entry
        return entry

    def entry(self, role: str) -> ProviderRuntimeEntry | None:
        return self._entries.get(role)

    def roles(self) -> list[str]:
        return [role for role in ROLE_ORDER if role in self._entries]

    # ---------- 状态更新 ----------

    def mark_attempt(self, role: str, *, provider: str | None = None) -> None:
        entry = self._entries.get(role)
        if entry is None:
            return
        if provider:
            entry.provider = provider
        entry.last_attempt_at_utc = self._clock()

    def mark_success(
        self,
        role: str,
        *,
        limited: bool = False,
        counters: dict | None = None,
        status: str = "ok",
    ) -> None:
        """真实成功后调用：推进 last_success_at_utc 并清错误。"""
        entry = self._entries.get(role)
        if entry is None:
            return
        now = self._clock()
        entry.last_attempt_at_utc = entry.last_attempt_at_utc or now
        entry.last_success_at_utc = now
        if entry.consecutive_failures:
            entry.last_recovery_at_utc = now
        entry.consecutive_failures = 0
        entry.status = status if status in KNOWN_STATES else "ok"
        entry.reason_code = None
        entry.last_error = None
        entry.limited = bool(limited)
        if counters is not None:
            entry.counters = dict(counters)

    def mark_failure(
        self,
        role: str,
        *,
        reason_code: str | None,
        error: str | None,
        counters: dict | None = None,
        status: str | None = None,
    ) -> None:
        """失败/降级：更新尝试时间与错误，**不动** last_success_at_utc。"""
        entry = self._entries.get(role)
        if entry is None:
            return
        entry.last_attempt_at_utc = self._clock()
        entry.consecutive_failures += 1
        entry.reason_code = (
            reason_code if reason_code in KNOWN_REASON_CODES else None
        )
        entry.last_error = (error or None)
        entry.status = (
            status
            if status in KNOWN_STATES
            else (STATE_CREDENTIALS_MISSING if reason_code == "credentials_missing" else "unavailable")
        )
        entry.limited = True
        if counters is not None:
            entry.counters = dict(counters)

    def mark_skipped(self, role: str, *, reason: str | None = None) -> None:
        """本轮被跳过（限流冷却/退避中）：不改 last_success，只标记受限。"""
        entry = self._entries.get(role)
        if entry is None:
            return
        entry.limited = True
        if reason:
            entry.last_error = reason

    def snapshot(self) -> list[dict]:
        now = self._clock()
        return [self._entries[role].as_json(now) for role in self.roles()]

    def overall_news_status(self) -> str:
        news = [entry for entry in self.snapshot()
                if entry["role"].startswith("news_") and entry["selected"]]
        if not news:
            return "disabled"
        if any(entry["health_state"] == "healthy" for entry in news):
            return "operational"
        if any(entry["health_state"] in {"degraded", "not_configured"} for entry in news):
            return "degraded"
        return "outage"

    def set_configured(self, role: str, configured: bool) -> None:
        entry = self._entries.get(role)
        if entry is None:
            return
        entry.configured = bool(configured)
        if entry.selected and not configured:
            entry.status = STATE_CREDENTIALS_MISSING
            entry.reason_code = "credentials_missing"


# ---------- 对外状态视图组装（additive，不改旧键） ----------

_HEALTHY_STATES = frozenset({"ok", "connected"})


def quote_status_view(
    *,
    provider: str,
    state: str | None,
    reason_code: str | None = None,
    last_error: str | None = None,
    updated_at: datetime | None = None,
    last_received_at: datetime | None = None,
    stale_after_seconds: float = 180.0,
    now: datetime | None = None,
) -> dict:
    """把 `QuotePipeline.status`（+ 最后收到行情时间）转成 status view 的 quote 覆盖块。

    语义：`last_success_at_utc` = 最后一次真实收到规范化行情的时间（不存在则 null）；
    `stale` 依据该时间与 `stale_after_seconds` 判定，绝不用当前时间兜底成功。
    """
    moment = now or utc_now()
    status = state if state in KNOWN_STATES else "unavailable"
    if reason_code == "credentials_missing":
        status = STATE_CREDENTIALS_MISSING
    if last_received_at is None:
        stale = status not in _HEALTHY_STATES
    else:
        stale = (moment - last_received_at).total_seconds() > max(1.0, stale_after_seconds)
    return {
        "provider": provider,
        "status": status,
        "reason_code": reason_code if reason_code in KNOWN_REASON_CODES else None,
        "last_attempt_at_utc": to_utc_iso(updated_at),
        "last_success_at_utc": to_utc_iso(last_received_at),
        "last_error": last_error or None,
        "stale": bool(stale),
        "limited": status not in _HEALTHY_STATES,
    }


def _derived_entry(
    *,
    role: str,
    provider: str,
    state: str | None,
    last_error: str | None,
    reason_code: str | None = None,
    selected: bool = True,
) -> dict:
    """没有登记表的 role（moomoo/mock 的 search/flash）按既有状态推导一个条目。"""
    status = state if state in KNOWN_STATES else "unavailable"
    if reason_code == "credentials_missing":
        status = STATE_CREDENTIALS_MISSING
    return {
        "role": role,
        "provider": provider or "unknown",
        "selected": bool(selected),
        "configured": True,
        "status": status,
        "reason_code": reason_code,
        "last_attempt_at_utc": None,
        "last_success_at_utc": None,
        "last_error": last_error or None,
        "stale": status not in _HEALTHY_STATES,
        "limited": status in ("degraded", "unavailable", "reconnecting"),
        "counters": {},
    }


def build_provider_status_view(
    *,
    registry: ProviderStatusRegistry,
    mode: str,
    quote: dict | None = None,
    search_status: dict | None = None,
    flash_status: dict | None = None,
    now: datetime | None = None,
) -> list[dict]:
    """组装 additive `providers[]`：quote 用 pipeline 实时状态，news 用登记表/既有状态。

    `quote` 形状（由调用方从 `QuotePipeline.status` 计算）：
    `{provider, status, reason_code, last_attempt_at_utc, last_success_at_utc, last_error, stale, limited}`。
    """
    moment = now or utc_now()
    snapshot = {entry["role"]: entry for entry in registry.snapshot()}
    out: list[dict] = []

    quote_entry = snapshot.get(ROLE_QUOTE)
    if quote_entry is None:
        quote_entry = _derived_entry(
            role=ROLE_QUOTE,
            provider=(quote or {}).get("provider") or "unknown",
            state=(quote or {}).get("status"),
            last_error=(quote or {}).get("last_error"),
            reason_code=(quote or {}).get("reason_code"),
        )
    if quote:
        merged = dict(quote_entry)
        merged.update(
            {
                "provider": quote.get("provider") or merged.get("provider"),
                "status": quote.get("status") or merged.get("status"),
                "reason_code": quote.get("reason_code"),
                "last_attempt_at_utc": quote.get("last_attempt_at_utc")
                or merged.get("last_attempt_at_utc"),
                "last_success_at_utc": quote.get("last_success_at_utc")
                or merged.get("last_success_at_utc"),
                "last_error": quote.get("last_error"),
                "stale": bool(quote.get("stale", merged.get("stale"))),
                "limited": bool(quote.get("limited", True)),
            }
        )
        quote_entry = merged
    quote_entry = dict(quote_entry)
    quote_entry["stale"] = quote_entry.get("status") not in _HEALTHY_STATES or bool(
        (quote or {}).get("stale", False)
    )
    out.append(quote_entry)

    primary = snapshot.get(ROLE_NEWS_PRIMARY)
    if primary is None:
        primary = _derived_entry(
            role=ROLE_NEWS_PRIMARY,
            provider=(search_status or {}).get("provider") or "unknown",
            state=(search_status or {}).get("state"),
            last_error=(search_status or {}).get("last_error"),
        )
    out.append(primary)

    supplement = snapshot.get(ROLE_NEWS_SUPPLEMENT)
    if supplement is None:
        supplement = _derived_entry(
            role=ROLE_NEWS_SUPPLEMENT,
            provider="disabled",
            state=STATE_NOT_SELECTED,
            last_error=None,
            selected=False,
        )
        supplement["status"] = STATE_NOT_SELECTED
    out.append(supplement)

    for role in (ROLE_NEWS_MOOMOO, ROLE_NEWS_SEC):
        if role in snapshot:
            out.append(snapshot[role])

    flash = snapshot.get(ROLE_FLASH)
    if flash is None:
        flash = _derived_entry(
            role=ROLE_FLASH,
            provider=(flash_status or {}).get("provider") or "unknown",
            state=(flash_status or {}).get("state"),
            last_error=(flash_status or {}).get("last_error"),
        )
    out.append(flash)
    _ = mode  # 模式本身由调用方作为 `mode` 字段返回；此处保持单一职责
    _ = moment
    return out
