"""Opt-in, isolated SQLite cost ledger for shadow model requests.

This module never performs network I/O. Its default configuration is disabled,
and a disabled or unauthorized instance does not open or create its database.
All monetary values are recorded as integer micro-CNY. Settled values are
usage-based estimates at conservative peak rates, not provider invoice data.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Mapping


MAX_BUDGET_CNY = Decimal("20")
MAX_WINDOW = timedelta(days=7)
MODEL = "deepseek-flash"
PRICE_SOURCE = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
ACCOUNT_ALIAS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
VALID_RESULT_STATUS = frozenset({"success", "failed", "incomplete", "refused", "error"})


class BudgetError(RuntimeError):
    """Base class for safe, non-secret budget ledger errors."""


class BudgetDisabled(BudgetError):
    pass


class AuthorizationError(BudgetError):
    pass


class DuplicateRequest(BudgetError):
    pass


class BudgetExhausted(BudgetError):
    pass


class BudgetFrozen(BudgetError):
    pass


class InvalidUsage(BudgetError):
    pass


@dataclass(frozen=True)
class PricingSnapshot:
    """A versioned official CNY tariff snapshot, priced per million tokens."""

    version: str
    effective_date: str
    cache_hit_cny_per_million: Decimal = Decimal("0.04")
    cache_miss_cny_per_million: Decimal = Decimal("2")
    output_cny_per_million: Decimal = Decimal("8")
    source_url: str = PRICE_SOURCE
    currency: str = "CNY"

    def canonical_hash(self) -> str:
        body = {
            "version": self.version,
            "effective_date": self.effective_date,
            "cache_hit_cny_per_million": _decimal_string(self.cache_hit_cny_per_million),
            "cache_miss_cny_per_million": _decimal_string(self.cache_miss_cny_per_million),
            "output_cny_per_million": _decimal_string(self.output_cny_per_million),
            "source_url": self.source_url,
            "currency": self.currency,
            "model": MODEL,
        }
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class BudgetConfig:
    """Explicit authorization boundary. Defaults are fully OFF."""

    enabled: bool = False
    authorized: bool = False
    model: str | None = None
    account_identity: str | None = None  # Nonsecret operator-supplied alias only.
    pricing: PricingSnapshot | None = None
    pricing_hash: str | None = None
    authorized_start: datetime | None = None
    authorized_end: datetime | None = None
    max_budget_cny: Decimal = Decimal("20")
    max_duration_days: int = 0
    max_input_bytes: int | None = None
    max_output_tokens: int | None = None
    max_calls: int = 0
    max_concurrency: int | None = None
    max_request_seconds: int | None = None


@dataclass(frozen=True)
class Reservation:
    request_id: str
    reserved_microcny: int
    started_at: str
    billing_period: str = "peak_conservative"


@dataclass(frozen=True)
class UsageCostBounds:
    """Peak and off-peak usage estimates; neither value is an invoice amount."""

    peak_microcny: int
    offpeak_microcny: int
    currency: str = "CNY"
    invoice_amount: bool = False


def usage_cost_bounds(usage: Mapping[str, Any], pricing: PricingSnapshot) -> UsageCostBounds:
    """Estimate coherent usage at official peak and half-price off-peak rates.

    The time period is intentionally not inferred. Callers can retain the
    interval when exact billing-period timing/calendar is unavailable; the
    budget ledger uses ``peak_microcny`` as its conservative reservation.
    """
    _prompt, hit, miss, output, _reasoning, _raw_keys = _parse_usage(usage)
    rates = _pricing_rates(pricing)
    peak = _cost_microcny(hit, miss, output, *rates)
    offpeak = _cost_microcny(hit, miss, output, *(rate / Decimal(2) for rate in rates))
    return UsageCostBounds(peak, offpeak)


class Budget:
    """Atomic reservation/settlement ledger using an isolated SQLite file.

    ``input_byte_bound`` is the caller's conservative input-token upper bound,
    derived from the complete UTF-8 encoded request including wrapper overhead.
    For example, the caller may use ceil((body_bytes + 2048) * 1.25); this
    module uses that bound as supplied and does not expand it again. The reserve
    treats every input token as uncached and every output token at peak rates.
    """

    def __init__(self, path: str | Path, config: BudgetConfig | None = None):
        self.path = Path(path)
        self.config = config or BudgetConfig()
        self._active = bool(self.config.enabled and self.config.authorized)
        if not self._active:
            return
        self._validate_config()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def reserve(
        self,
        request_id: str,
        story_id: str,
        task_type: str,
        prompt_version: str,
        input_byte_bound: int,
        max_output_tokens: int,
        now: datetime,
    ) -> Reservation:
        self._require_active()
        for name, value in (("request_id", request_id), ("story_id", story_id),
                             ("task_type", task_type), ("prompt_version", prompt_version)):
            _safe_identifier(name, value)
        _aware(now, "now")
        if type(input_byte_bound) is not int or input_byte_bound <= 0:
            raise ValueError("input_byte_bound_must_be_positive_integer")
        if type(max_output_tokens) is not int or max_output_tokens <= 0:
            raise ValueError("max_output_tokens_must_be_positive_integer")
        if input_byte_bound > self.config.max_input_bytes:
            raise BudgetExhausted("input_byte_limit_exceeded")
        if max_output_tokens > self.config.max_output_tokens:
            raise BudgetExhausted("output_token_limit_exceeded")

        start, end = _utc(self.config.authorized_start), _utc(self.config.authorized_end)
        at = _utc(now)
        if at < start or at > end or at + timedelta(seconds=self.config.max_request_seconds) > end:
            raise AuthorizationError("outside_authorized_request_window")
        reserved = self._reserve_cost(input_byte_bound, max_output_tokens)
        started = at.isoformat(timespec="microseconds")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            frozen = self._frozen_reason(connection)
            if frozen:
                raise BudgetFrozen(frozen)
            exists = connection.execute(
                "SELECT 1 FROM requests WHERE request_id=?", (request_id,)
            ).fetchone()
            if exists:
                raise DuplicateRequest("request_id_already_seen")
            calls = connection.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
            active = connection.execute(
                "SELECT COUNT(*) FROM requests WHERE status IN ('reserved','frozen')"
            ).fetchone()[0]
            if calls >= self.config.max_calls:
                self._freeze(connection, "call_limit_reached")
                raise BudgetExhausted("call_limit_reached")
            if active >= self.config.max_concurrency:
                raise BudgetExhausted("concurrency_limit_reached")
            settled, held = connection.execute(
                "SELECT COALESCE(SUM(settled_microcny),0), "
                "COALESCE(SUM(CASE WHEN status IN ('reserved','frozen') "
                "THEN reserved_microcny ELSE 0 END),0) FROM requests"
            ).fetchone()
            cap = _cny_to_micro(self.config.max_budget_cny)
            if settled + held + reserved > cap:
                self._freeze(connection, "budget_cap_reached")
                raise BudgetExhausted("budget_cap_reached")
            connection.execute(
                "INSERT INTO requests(request_id,story_id,task_type,model,prompt_version,"
                "account_identity,pricing_version,pricing_hash,started_at,billing_period,"
                "input_byte_bound,max_output_tokens,retry_count,preflight_reserved_microcny,reserved_microcny,status) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?,?, 'reserved')",
                (request_id, story_id, task_type, self.config.model, prompt_version,
                 self.config.account_identity, self.config.pricing.version,
                 self.config.pricing_hash, started, "peak_conservative", input_byte_bound,
                 max_output_tokens, reserved, reserved),
            )
            connection.commit()
            return Reservation(request_id, reserved, started)
        except Exception:
            if connection.in_transaction:
                # Cap/call freezes are persisted; ordinary validation errors roll back.
                if self._frozen_reason(connection):
                    connection.commit()
                else:
                    connection.rollback()
            raise
        finally:
            connection.close()

    def settle(
        self,
        request_id: str,
        usage: Mapping[str, Any],
        result_status: str,
        provider_request_id: str | None,
        finished_at: datetime,
    ) -> int:
        """Reconcile valid provider usage and return the estimated integer micro-CNY."""
        self._require_active()
        _safe_identifier("request_id", request_id)
        if provider_request_id is not None:
            _safe_identifier("provider_request_id", provider_request_id)
        _aware(finished_at, "finished_at")
        if not isinstance(result_status, str) or result_status not in VALID_RESULT_STATUS:
            raise ValueError("invalid_result_status")
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status,started_at,reserved_microcny,input_byte_bound,max_output_tokens "
                "FROM requests WHERE request_id=?",
                (request_id,),
            ).fetchone()
            if row is None:
                self._freeze(connection, "settlement_for_unknown_request")
                connection.commit()
                raise InvalidUsage("unknown_request_id")
            status, started_at, reserved, input_byte_bound, max_output_tokens = row
            if status not in ("reserved", "frozen"):
                raise InvalidUsage("request_already_reconciled")
            try:
                prompt, hit, miss, output, reasoning, raw_keys = _parse_usage(usage)
                if prompt > input_byte_bound or output > max_output_tokens:
                    raise InvalidUsage("usage_exceeds_reserved_token_bounds")
                bounds = usage_cost_bounds(usage, self.config.pricing)
                cost = bounds.peak_microcny
                finish = _utc(finished_at)
                elapsed = (finish - datetime.fromisoformat(started_at)).total_seconds()
                if elapsed < 0 or elapsed > self.config.max_request_seconds:
                    raise InvalidUsage("request_duration_out_of_bounds")
                if cost > reserved:
                    raise InvalidUsage("usage_cost_exceeds_reservation")
            except (InvalidUsage, ValueError, TypeError, InvalidOperation) as exc:
                reason = str(exc) if str(exc) else "malformed_usage"
                self._freeze(connection, reason[:120])
                connection.execute(
                    "UPDATE requests SET status='frozen',error_class=? WHERE request_id=?",
                    ("usage_unreconciled", request_id),
                )
                connection.commit()
                raise InvalidUsage("usage_unreconciled; reservation_preserved") from None
            finish_text = finish.isoformat(timespec="microseconds")
            ratio = (Decimal(hit) / Decimal(prompt)) if prompt else Decimal(0)
            connection.execute(
                "UPDATE requests SET status='settled',finished_at=?,result_status=?,"
                "provider_request_id=?,prompt_tokens=?,cached_input_tokens=?,"
                "uncached_input_tokens=?,completion_tokens=?,reasoning_tokens=?,"
                "usage_key_names=?,cache_hit_ratio=?,estimated_microcny=?,"
                "estimated_offpeak_microcny=?,settled_microcny=?,"
                "reserved_microcny=0 WHERE request_id=?",
                (finish_text, result_status, provider_request_id, prompt, hit, miss, output,
                 reasoning, json.dumps(raw_keys, separators=(",", ":")), str(ratio),
                 bounds.peak_microcny, bounds.offpeak_microcny, bounds.peak_microcny, request_id),
            )
            connection.commit()
            return cost
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    def fail(self, request_id: str, error_class: str) -> None:
        """Freeze future reservations and retain the full reservation as uncertain."""
        self._require_active()
        _safe_identifier("request_id", request_id)
        _safe_identifier("error_class", error_class)
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status FROM requests WHERE request_id=?", (request_id,)
            ).fetchone()
            self._freeze(connection, "request_failed_unknown_billing")
            if row is None:
                connection.commit()
                raise InvalidUsage("unknown_request_id")
            if row[0] not in ("reserved", "frozen"):
                connection.rollback()
                raise InvalidUsage("request_already_reconciled")
            connection.execute(
                "UPDATE requests SET status='frozen',error_class=? WHERE request_id=?",
                (error_class, request_id),
            )
            connection.commit()
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    def audit(self, request_id: str) -> dict[str, Any] | None:
        """Read one safe audit row; raw prompts, headers, keys, and usage bodies are absent."""
        self._require_active()
        _safe_identifier("request_id", request_id)
        connection = self._connect()
        try:
            connection.row_factory = sqlite3.Row
            row = connection.execute("SELECT * FROM requests WHERE request_id=?", (request_id,)).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["currency"] = "CNY"
            result["preflight_reserved_cny"] = _micro_to_cny(result.pop("preflight_reserved_microcny"))
            result["reservation_held_cny"] = _micro_to_cny(result.pop("reserved_microcny"))
            estimated = result.pop("estimated_microcny")
            settled = result.pop("settled_microcny")
            result["estimated_cost_cny"] = _micro_to_cny(estimated) if estimated is not None else None
            offpeak = result.pop("estimated_offpeak_microcny")
            result["estimated_cost_peak_cny"] = _micro_to_cny(estimated) if estimated is not None else None
            result["estimated_cost_offpeak_cny"] = _micro_to_cny(offpeak) if offpeak is not None else None
            result["settled_cost_cny"] = _micro_to_cny(settled) if settled is not None else None
            return result
        finally:
            connection.close()

    @property
    def frozen_reason(self) -> str | None:
        self._require_active()
        connection = self._connect()
        try:
            return self._frozen_reason(connection)
        finally:
            connection.close()

    def _reserve_cost(self, input_bytes: int, output_tokens: int) -> int:
        # Byte fallback provides a conservative token upper bound. Round each
        # request upward to the next integer micro-CNY.
        _hit_rate, miss_rate, output_rate = _pricing_rates(self.config.pricing)
        raw = Decimal(input_bytes) * miss_rate + Decimal(output_tokens) * output_rate
        return int(raw.to_integral_value(rounding=ROUND_CEILING))

    def _validate_config(self) -> None:
        c = self.config
        if not (c.enabled and c.authorized):
            raise BudgetDisabled("budget_disabled")
        if c.model != MODEL:
            raise AuthorizationError("authorized_model_must_be_deepseek_flash")
        if not isinstance(c.account_identity, str) or not ACCOUNT_ALIAS.fullmatch(c.account_identity):
            raise AuthorizationError("nonsecret_account_alias_required")
        if c.pricing is None or not c.pricing_hash or c.pricing_hash != c.pricing.canonical_hash():
            raise AuthorizationError("pricing_snapshot_hash_mismatch")
        if c.pricing.currency != "CNY" or c.pricing.source_url != PRICE_SOURCE:
            raise AuthorizationError("unsupported_pricing_snapshot")
        if c.pricing.version.strip() != c.pricing.version or not c.pricing.version:
            raise AuthorizationError("pricing_version_required")
        try:
            datetime.strptime(c.pricing.effective_date, "%Y-%m-%d")
        except (TypeError, ValueError):
            raise AuthorizationError("pricing_effective_date_required") from None
        for value in (c.pricing.cache_hit_cny_per_million, c.pricing.cache_miss_cny_per_million,
                      c.pricing.output_cny_per_million):
            amount = _decimal(value, "invalid_pricing_rate")
            if amount < 0:
                raise AuthorizationError("negative_pricing_rate")
        budget = _decimal(c.max_budget_cny, "invalid_budget_cap")
        if budget <= 0 or budget > MAX_BUDGET_CNY:
            raise AuthorizationError("budget_cap_must_be_between_zero_and_20_cny")
        if type(c.max_duration_days) is not int or not 1 <= c.max_duration_days <= 7:
            raise AuthorizationError("duration_limit_must_be_1_to_7_days")
        if any(type(x) is not int or x <= 0 for x in
               (c.max_input_bytes, c.max_output_tokens, c.max_calls, c.max_concurrency,
                c.max_request_seconds)):
            raise AuthorizationError("positive_input_output_call_concurrency_and_request_limits_required")
        _aware(c.authorized_start, "authorized_start")
        _aware(c.authorized_end, "authorized_end")
        span = _utc(c.authorized_end) - _utc(c.authorized_start)
        if span <= timedelta(0) or span > timedelta(days=c.max_duration_days) or span > MAX_WINDOW:
            raise AuthorizationError("authorization_window_exceeds_duration_limit")

    def _require_active(self) -> None:
        if not self._active:
            raise BudgetDisabled("budget_disabled_or_not_authorized")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        connection.execute("PRAGMA busy_timeout=30000")
        return connection

    def _initialize(self) -> None:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("CREATE TABLE IF NOT EXISTS control (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS requests ("
                "request_id TEXT PRIMARY KEY,story_id TEXT NOT NULL,task_type TEXT NOT NULL,"
                "model TEXT NOT NULL,prompt_version TEXT NOT NULL,account_identity TEXT NOT NULL,"
                "pricing_version TEXT NOT NULL,pricing_hash TEXT NOT NULL,started_at TEXT NOT NULL,"
                "finished_at TEXT,billing_period TEXT NOT NULL,input_byte_bound INTEGER NOT NULL,"
                "max_output_tokens INTEGER NOT NULL,retry_count INTEGER NOT NULL,"
                "prompt_tokens INTEGER,cached_input_tokens INTEGER,uncached_input_tokens INTEGER,"
                "completion_tokens INTEGER,reasoning_tokens INTEGER,usage_key_names TEXT,"
                "cache_hit_ratio TEXT,result_status TEXT,provider_request_id TEXT,error_class TEXT,"
                "preflight_reserved_microcny INTEGER NOT NULL,reserved_microcny INTEGER NOT NULL,"
                "estimated_microcny INTEGER,estimated_offpeak_microcny INTEGER,"
                "settled_microcny INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL CHECK"
                "(status IN ('reserved','frozen','settled')))"
            )
            signature = self._config_signature()
            found = connection.execute("SELECT value FROM control WHERE key='config_signature'").fetchone()
            if found and found[0] != signature:
                raise AuthorizationError("ledger_configuration_mismatch")
            connection.execute(
                "INSERT OR IGNORE INTO control(key,value) VALUES('config_signature',?)", (signature,)
            )
            connection.commit()
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.close()

    def _config_signature(self) -> str:
        c = self.config
        data = {
            "model": c.model, "account_identity": c.account_identity,
            "pricing_version": c.pricing.version, "pricing_hash": c.pricing_hash,
            "authorized_start": _utc(c.authorized_start).isoformat(),
            "authorized_end": _utc(c.authorized_end).isoformat(),
            "max_budget_microcny": _cny_to_micro(c.max_budget_cny),
            "max_duration_days": c.max_duration_days, "max_input_bytes": c.max_input_bytes,
            "max_output_tokens": c.max_output_tokens, "max_calls": c.max_calls,
            "max_concurrency": c.max_concurrency, "max_request_seconds": c.max_request_seconds,
        }
        return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    @staticmethod
    def _frozen_reason(connection: sqlite3.Connection) -> str | None:
        row = connection.execute("SELECT value FROM control WHERE key='frozen_reason'").fetchone()
        return row[0] if row else None

    @staticmethod
    def _freeze(connection: sqlite3.Connection, reason: str) -> None:
        connection.execute("INSERT OR IGNORE INTO control(key,value) VALUES('frozen_reason',?)", (reason[:120],))


def _parse_usage(usage: Mapping[str, Any]) -> tuple[int, int, int, int, int, list[str]]:
    if not isinstance(usage, Mapping):
        raise InvalidUsage("usage_not_mapping")
    prompt = _usage_int(usage.get("prompt_tokens"), "prompt_tokens")
    output = _usage_int(usage.get("completion_tokens"), "completion_tokens")
    has_hit = "prompt_cache_hit_tokens" in usage
    has_miss = "prompt_cache_miss_tokens" in usage
    if has_hit != has_miss:
        raise InvalidUsage("incoherent_cache_split")
    if has_hit:
        hit = _usage_int(usage["prompt_cache_hit_tokens"], "prompt_cache_hit_tokens")
        miss = _usage_int(usage["prompt_cache_miss_tokens"], "prompt_cache_miss_tokens")
        if hit + miss != prompt:
            raise InvalidUsage("cache_split_does_not_match_prompt_tokens")
    else:
        # Missing split is safely charged at the cache-miss rate.
        hit, miss = 0, prompt
    details = usage.get("completion_tokens_details", {})
    if not isinstance(details, Mapping):
        raise InvalidUsage("completion_tokens_details_not_mapping")
    reasoning = _usage_int(details.get("reasoning_tokens", 0), "reasoning_tokens")
    if reasoning > output:
        raise InvalidUsage("reasoning_tokens_exceed_completion_tokens")
    all_keys = [str(key) for key in usage.keys()]
    all_keys.extend(f"completion_tokens_details.{key}" for key in details.keys())
    if any(not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", key) for key in all_keys):
        raise InvalidUsage("unsafe_usage_key_name")
    keys = sorted(all_keys)
    return prompt, hit, miss, output, reasoning, sorted(keys)


def _usage_int(value: Any, field: str) -> int:
    if type(value) is not int or value < 0:
        raise InvalidUsage(f"malformed_{field}")
    return value


def _cost_microcny(
    cache_hit: int,
    cache_miss: int,
    output: int,
    hit_rate: Decimal,
    miss_rate: Decimal,
    output_rate: Decimal,
) -> int:
    raw = (Decimal(cache_hit) * hit_rate + Decimal(cache_miss) * miss_rate
           + Decimal(output) * output_rate)
    return int(raw.to_integral_value(rounding=ROUND_CEILING))


def _pricing_rates(pricing: PricingSnapshot) -> tuple[Decimal, Decimal, Decimal]:
    if pricing.currency != "CNY":
        raise InvalidUsage("invalid_cny_pricing_snapshot")
    rates = tuple(_decimal(value, "invalid_pricing_rate") for value in (
        pricing.cache_hit_cny_per_million,
        pricing.cache_miss_cny_per_million,
        pricing.output_cny_per_million,
    ))
    if any(rate < 0 for rate in rates):
        raise InvalidUsage("invalid_cny_pricing_snapshot")
    return rates


def _safe_identifier(name: str, value: Any) -> None:
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise ValueError(f"invalid_safe_{name}")


def _aware(value: Any, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name}_must_be_timezone_aware")


def _utc(value: datetime) -> datetime:
    _aware(value, "timestamp")
    return value.astimezone(timezone.utc)


def _decimal(value: Any, error: str) -> Decimal:
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(error) from None
    if not parsed.is_finite():
        raise ValueError(error)
    return parsed


def _decimal_string(value: Decimal) -> str:
    return format(_decimal(value, "invalid_decimal"), "f")


def _cny_to_micro(value: Decimal) -> int:
    amount = _decimal(value, "invalid_currency_amount")
    if amount < 0:
        raise ValueError("negative_currency_amount")
    return int((amount * Decimal(1_000_000)).to_integral_value(rounding=ROUND_CEILING))


def _micro_to_cny(value: int) -> str:
    return format(Decimal(value) / Decimal(1_000_000), ".6f")
