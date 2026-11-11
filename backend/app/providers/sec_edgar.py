"""保守的 SEC EDGAR submissions 新闻适配器。

只读取 SEC 的公司 ticker 映射和 submissions ``recent`` 元数据；不下载 filing
正文，不把 filing metadata 直接升级为 Telegram BREAKING。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from app.models.news import NewsItem, merge_news_relations, normalized_title, stable_news_id
from app.providers.errors import (
    REASON_CREDENTIALS_MISSING,
    REASON_PROVIDER_ERROR,
    REASON_RATE_LIMITED,
    REASON_TIMEOUT,
    ProviderError,
)
from app.providers.http_common import read_retry_after
from app.providers.news_base import NewsProvider, NewsProviderError, SymbolNewsProvider

logger = logging.getLogger("mnr.providers.sec_edgar")

DEFAULT_TICKER_URL = "https://www.sec.gov/files/company_tickers.json"
DEFAULT_DATA_BASE_URL = "https://data.sec.gov"
SEC_ARCHIVES_BASE_URL = "https://www.sec.gov/Archives"
DEFAULT_CACHE_TTL_SECONDS = 24 * 60 * 60
DEFAULT_MIN_REQUEST_INTERVAL_SECONDS = 0.2
_ACCESSION_RE = re.compile(r"^(?P<cik>\d{10})-?(?P<year>\d{2})-?(?P<sequence>\d{6})$")
_FORM_PREFIXES = ("8-K", "10-Q", "10-K", "6-K", "20-F", "S-3", "424B", "425", "FWP", "DEF 14A")


def select_official_fact_passages(text: str, filing_type: str, *, max_chars: int = 2000) -> dict:
    """Project already acquired text before NewsItem's cap; never fetch a document.

    Offsets refer to the unmodified extracted text, not the HTML bytes. Missing
    fields and an over-budget projection remain explicit, never silently clipped.
    """
    passages = []
    missing = []

    def take(field, pattern, *, many=False):
        matches = list(re.finditer(pattern, text, re.M | re.S))
        if not matches:
            missing.append(field)
        for match in matches if many else matches[:1]:
            value = match[0]
            # PDF-style page labels are not part of the issuer's sentence.
            value = re.sub(r'^S-\d+\s*\n|^Table of Contents[^\n]*\n', '', value, flags=re.M)
            value = value.replace('\u200b', '')
            value = re.sub(r'[^\S\n]+', ' ', value)
            value = re.sub(r'\n+', '\n', value).strip()
            passages.append(dict(field=field, start=match.start(), end=match.end(), text=value))

    if filing_type == '424B5':
        take('issuer_and_principal', r'^\$[\d,]+\n[^\n]+\n(?:\$[\d,]+ [\d.]+% Notes due 20\d{2}\n?)+')
        take('issuer_action', r'We are offering')
        take('price_header', r'Price to\s*\npublic[^\n]*')
        take('public_prices', r'Per\s+20\d{2}\s+Note[\s\u200b]*\d+(?:\.\d+)?%', many=True)
        take('expected_settlement', r'Delivery of the notes is expected[^\n]+\.')
        take('document_date', r'Prospectus Supplement Dated [A-Z][a-z]+ \d{1,2}, 20\d{2}')
        take('net_proceeds_and_use', r'We estimate that the net proceeds of this offering,.*?See [“\"]Use of Proceeds[”\"][^\n]*\.')
        if re.search(r'\bsubject to completion\b', text, re.I):
            take('preliminary_qualifier', r'(?i:subject to completion)')
    elif filing_type == 'EX-99.1':
        take('issuer_intro', r'^[^\n]+ Reports[^\n]+\n.*?today reported financial results[^\n]*\.')
        take('expected_customer_funding', r'Our growth is supported by[^\n]*?customer prepayments and deposits expected in the next three months alone\.')
        take('business_outlook', r'^Business Outlook[^\n]*\n(?:We[^\n]*\n)+(?:Finally,[^\n]*\.)?')
    else:
        raise ValueError('unsupported_official_passage_projection')
    raw_text = '\n[…]\n'.join(p['text'] for p in passages)
    within_limit = len(raw_text) <= max_chars
    return dict(raw_text=raw_text if within_limit else None, passages=passages,
                missing_fields=missing, within_limit=within_limit,
                selected_chars=len(raw_text), scope='pricing/use or outlook/funding fields only',
                normalization='page labels and zero-width characters removed; whitespace normalized')


class SecEdgarTickerCache:
    """可选的本地 ticker→CIK 缓存；默认不创建任何文件。"""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self._clock = clock or _utc_now
        self._mapping: dict[str, str] = {}
        self._fetched_at: datetime | None = None
        if self.path is not None:
            self._load()

    def get_mapping(self) -> dict[str, str] | None:
        if not self._mapping or self._fetched_at is None:
            return None
        age = self._now() - self._fetched_at
        if age.total_seconds() > self.ttl_seconds:
            return None
        return dict(self._mapping)

    def put(self, mapping: Mapping[str, str]) -> None:
        self._mapping = _normalise_ticker_mapping(mapping)
        self._fetched_at = self._now()
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "fetched_at": self._fetched_at.isoformat(),
                "mapping": self._mapping,
            }
            self.path.write_text(
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("SEC EDGAR ticker cache write failed: %s", type(exc).__name__)

    def _load(self) -> None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return
        if not isinstance(payload, dict):
            return
        fetched_at = _parse_datetime(payload.get("fetched_at"))
        mapping = _normalise_ticker_mapping(payload.get("mapping"))
        if fetched_at is not None and mapping:
            self._fetched_at = fetched_at
            self._mapping = mapping

    def _now(self) -> datetime:
        return _as_utc(self._clock())


class SecEdgarNewsProvider(SymbolNewsProvider, NewsProvider):
    """SEC EDGAR submissions provider using filing metadata only."""

    name = "sec_edgar"

    def __init__(
        self,
        *,
        user_agent: str | None = None,
        contact: str | None = None,
        contact_email: str | None = None,
        base_url: str = DEFAULT_DATA_BASE_URL,
        ticker_url: str = DEFAULT_TICKER_URL,
        timeout_seconds: float = 8.0,
        response_max_bytes: int = 2_000_000,
        max_retries: int = 2,
        retry_base_seconds: float = 1.0,
        retry_max_seconds: float = 16.0,
        min_request_interval_seconds: float = DEFAULT_MIN_REQUEST_INTERVAL_SECONDS,
        ticker_cache: SecEdgarTickerCache | Mapping[str, Any] | None = None,
        cache: SecEdgarTickerCache | Mapping[str, Any] | None = None,
        cache_path: str | Path | None = None,
        ticker_cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        client: Any = None,
        clock: Callable[[], datetime] | None = None,
        sleeper: Callable[[float], Any] | None = None,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        self.contact = (contact or contact_email or "").strip()
        configured_user_agent = (user_agent or "").strip()
        if configured_user_agent and self.contact and self.contact.lower() not in configured_user_agent.lower():
            configured_user_agent = f"{configured_user_agent} ({self.contact})"
        elif not configured_user_agent and self.contact:
            configured_user_agent = f"market-news-radar-sec-edgar ({self.contact})"
        self.user_agent = configured_user_agent
        self.base_url = (base_url or DEFAULT_DATA_BASE_URL).rstrip("/")
        self.ticker_url = ticker_url or DEFAULT_TICKER_URL
        self.timeout_seconds = max(0.1, float(timeout_seconds))
        self.response_max_bytes = max(1, int(response_max_bytes))
        self.max_retries = max(0, int(max_retries))
        self.retry_base_seconds = max(0.0, float(retry_base_seconds))
        self.retry_max_seconds = max(self.retry_base_seconds, float(retry_max_seconds))
        self.min_request_interval_seconds = max(0.0, float(min_request_interval_seconds))
        self._clock = clock or _utc_now
        self._sleeper = sleeper or asyncio.sleep
        self._monotonic = monotonic or time.monotonic
        self._client = client
        self._owns_client = False
        self._connected = False
        self._rate_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self._static_ticker_mapping: dict[str, str] | None = None
        supplied_cache = ticker_cache if ticker_cache is not None else cache
        if isinstance(supplied_cache, Mapping):
            self._static_ticker_mapping = _normalise_ticker_mapping(supplied_cache)
            self._ticker_cache: SecEdgarTickerCache | Any | None = None
        elif supplied_cache is not None:
            self._ticker_cache = supplied_cache
        else:
            self._ticker_cache = SecEdgarTickerCache(
                cache_path,
                ttl_seconds=ticker_cache_ttl_seconds,
                clock=self._clock,
            )
        self._ticker_cache_ttl_seconds = max(0.0, float(ticker_cache_ttl_seconds))
        self._last_ticker_refresh_at: datetime | None = None
        self.last_request_count = 0
        self.last_ticker_map_request_count = 0

    @property
    def configured(self) -> bool:
        return bool(self.user_agent)

    async def connect(self) -> None:
        if not self.configured:
            raise NewsProviderError(
                "SEC EDGAR User-Agent/contact 未配置，拒绝发起请求",
                reason_code=REASON_CREDENTIALS_MISSING,
            )
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.timeout_seconds,
                follow_redirects=False,
            )
            self._owns_client = True
        self._connected = True

    async def close(self) -> None:
        self._connected = False
        if self._client is not None and self._owns_client:
            client, self._client = self._client, None
            self._owns_client = False
            try:
                await client.aclose()
            except Exception as exc:  # pragma: no cover - 关闭失败不影响 provider 状态
                logger.warning("SEC EDGAR client close error: %s", type(exc).__name__)

    async def search(self, query: str, limit: int = 10) -> list[NewsItem]:
        symbol = str(query or "").strip().upper()
        if not symbol or not _looks_like_ticker(symbol):
            return []
        now = self._now()
        return await self.fetch_symbols(
            [symbol],
            since=now - timedelta(days=1),
            until=now,
            max_items=max(1, int(limit)),
        )

    async def fetch_symbols(
        self,
        symbols: list[str],
        *,
        since: datetime,
        until: datetime,
        max_items: int,
    ) -> list[NewsItem]:
        wanted = _normalise_symbols(symbols)
        if not wanted:
            return []
        await self.connect()
        since_utc = _as_utc(since)
        until_utc = _as_utc(until)
        if since_utc > until_utc:
            return []

        ticker_mapping = await self._get_ticker_mapping(wanted)
        grouped: dict[str, list[str]] = {}
        for symbol in wanted:
            cik = ticker_mapping.get(symbol)
            if not cik:
                logger.info(
                    "SEC EDGAR ticker mapping missing ticker=%s cik=unknown source=company_tickers.json at=%s",
                    symbol, self._now().isoformat(),
                )
                continue
            grouped.setdefault(cik, []).append(symbol)
        if not grouped:
            return []

        fetched_at = self._now()
        per_cik_limit = max(1, int(max_items))
        items_by_accession: dict[str, NewsItem] = {}
        failures: list[NewsProviderError] = []
        successful_ciks = 0
        for cik, related_symbols in grouped.items():
            try:
                payload = await self._request_json(
                    f"{self.base_url}/submissions/CIK{cik}.json"
                )
            except NewsProviderError as exc:
                failures.append(exc)
                logger.warning(
                    "SEC EDGAR submissions failed for CIK %s: %s",
                    cik,
                    exc.reason_code or REASON_PROVIDER_ERROR,
                )
                continue
            try:
                tickers=payload.get('tickers') if isinstance(payload, Mapping) else None
                if (not isinstance(payload, Mapping) or _normalise_cik(payload.get('cik'))!=cik
                        or not isinstance(tickers,list) or not all(isinstance(value,str) for value in tickers)
                        or not set(related_symbols).issubset(set(tickers))):
                    raise NewsProviderError('SEC EDGAR submissions issuer identity mismatch',reason_code=REASON_PROVIDER_ERROR)
                rows = _recent_rows(payload)
            except NewsProviderError as exc:
                failures.append(exc)
                logger.warning(
                    "SEC EDGAR submissions metadata invalid for CIK %s: %s",
                    cik,
                    exc.reason_code or REASON_PROVIDER_ERROR,
                )
                continue
            successful_ciks += 1
            candidate_items: list[NewsItem] = []
            for row in rows:
                item = _news_item_from_row(
                    row,
                    cik=cik,
                    related_symbols=related_symbols,
                    company_name=str(payload.get("name") or "").strip(),
                    fetched_at_utc=fetched_at,
                )
                if item is None or not since_utc <= item.published_at_utc <= until_utc:
                    continue
                candidate_items.append(item)
            candidate_items.sort(
                key=lambda item: (item.published_at_utc, item.id),
                reverse=True,
            )
            for item in candidate_items[:per_cik_limit]:
                previous = items_by_accession.get(item.provider_id or item.id)
                items_by_accession[item.provider_id or item.id] = (
                    merge_news_relations(previous, item) if previous is not None else item
                )

        if failures and successful_ciks == 0:
            raise failures[0]
        return sorted(
            items_by_accession.values(),
            key=lambda item: (item.published_at_utc, item.id),
            reverse=True,
        )

    async def _get_ticker_mapping(self, wanted: list[str]) -> dict[str, str]:
        if self._static_ticker_mapping is not None:
            return dict(self._static_ticker_mapping)
        cached = self._cache_get()
        if cached is not None:
            missing = [symbol for symbol in wanted if symbol not in cached]
            if not missing:
                return cached
            if not self._should_refresh_for_missing_ticker():
                return cached

        payload = await self._request_json(self.ticker_url, is_ticker_map=True)
        mapping = _parse_ticker_payload(payload)
        if not mapping:
            raise NewsProviderError(
                "SEC EDGAR company_tickers.json 结构无有效 ticker/CIK",
                reason_code=REASON_PROVIDER_ERROR,
            )
        self._cache_put(mapping)
        self._last_ticker_refresh_at = self._now()
        return mapping

    def _cache_get(self) -> dict[str, str] | None:
        cache = getattr(self, "_ticker_cache", None)
        if cache is None:
            return None
        getter = getattr(cache, "get_mapping", None)
        if not callable(getter):
            return None
        try:
            mapping = getter()
        except Exception as exc:  # pragma: no cover - 可注入缓存的失败隔离
            logger.warning("SEC EDGAR ticker cache read failed: %s", type(exc).__name__)
            return None
        return _normalise_ticker_mapping(mapping) if mapping is not None else None

    def _cache_put(self, mapping: Mapping[str, str]) -> None:
        cache = getattr(self, "_ticker_cache", None)
        if cache is None:
            return
        putter = getattr(cache, "put", None)
        if not callable(putter):
            return
        try:
            putter(mapping)
        except Exception as exc:  # pragma: no cover - 可注入缓存的失败隔离
            logger.warning("SEC EDGAR ticker cache write failed: %s", type(exc).__name__)

    def _should_refresh_for_missing_ticker(self) -> bool:
        if self._last_ticker_refresh_at is None:
            return True
        elapsed = (self._now() - self._last_ticker_refresh_at).total_seconds()
        cooldown = max(60.0, self._ticker_cache_ttl_seconds)
        return elapsed >= cooldown

    async def _request_json(self, url: str, *, is_ticker_map: bool = False) -> Any:
        if self._client is None or not self._connected:
            await self.connect()
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate",
        }
        last_error: NewsProviderError | None = None
        for attempt in range(self.max_retries + 1):
            should_retry = False
            await self._throttle()
            self.last_request_count += 1
            if is_ticker_map:
                self.last_ticker_map_request_count += 1
            try:
                response = await self._client.request("GET", url, headers=headers)
            except (httpx.TimeoutException, TimeoutError) as exc:
                should_retry = True
                last_error = NewsProviderError(
                    f"SEC EDGAR 请求超时 @ {_redact_url(url)}",
                    reason_code=REASON_TIMEOUT,
                )
            except ProviderError:
                raise
            except Exception as exc:
                should_retry = True
                last_error = NewsProviderError(
                    f"SEC EDGAR 请求失败：{type(exc).__name__} @ {_redact_url(url)}",
                    reason_code=REASON_PROVIDER_ERROR,
                )
            else:
                last_error = self._response_error(response, url)
                should_retry = response.status_code == 429 or response.status_code >= 500
                if last_error is None:
                    should_retry = False
                    body = response.content or b""
                    if len(body) > self.response_max_bytes:
                        last_error = NewsProviderError(
                            "SEC EDGAR 响应超过大小上限",
                            reason_code=REASON_PROVIDER_ERROR,
                        )
                    else:
                        try:
                            return response.json()
                        except Exception as exc:
                            should_retry = False
                            last_error = NewsProviderError(
                                f"SEC EDGAR 响应不是合法 JSON @ {_redact_url(url)}",
                                reason_code=REASON_PROVIDER_ERROR,
                            )
            if last_error is None or not should_retry or attempt >= self.max_retries:
                raise last_error or NewsProviderError(
                    "SEC EDGAR 请求失败",
                    reason_code=REASON_PROVIDER_ERROR,
                )
            await self._sleeper(self._retry_delay(last_error, attempt))
        raise last_error or NewsProviderError(
            "SEC EDGAR 请求失败",
            reason_code=REASON_PROVIDER_ERROR,
        )

    def _response_error(self, response: httpx.Response, url: str) -> NewsProviderError | None:
        status = int(response.status_code)
        if 200 <= status < 300:
            return None
        if status == 429:
            return NewsProviderError(
                f"SEC EDGAR 被限流（HTTP 429） @ {_redact_url(url)}",
                reason_code=REASON_RATE_LIMITED,
                retry_after_seconds=read_retry_after(response.headers),
            )
        return NewsProviderError(
            f"SEC EDGAR 请求失败（HTTP {status}） @ {_redact_url(url)}",
            reason_code=REASON_PROVIDER_ERROR,
            retry_after_seconds=read_retry_after(response.headers),
        )

    async def _throttle(self) -> None:
        interval = self.min_request_interval_seconds
        if interval <= 0:
            return
        async with self._rate_lock:
            now = self._monotonic()
            wait = max(0.0, self._next_request_at - now)
            if wait > 0:
                await self._sleeper(wait)
            self._next_request_at = max(self._next_request_at, self._monotonic()) + interval

    def _retry_delay(self, error: NewsProviderError, attempt: int) -> float:
        exponential = min(self.retry_max_seconds, self.retry_base_seconds * (2**attempt))
        if error.retry_after_seconds is None:
            return exponential
        return min(self.retry_max_seconds, max(exponential, error.retry_after_seconds))

    def _now(self) -> datetime:
        return _as_utc(self._clock())


SECEDGARNewsProvider = SecEdgarNewsProvider
SecEdgarProvider = SecEdgarNewsProvider


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = None
    if parsed is not None and parsed.tzinfo is not None and parsed.utcoffset() is not None:
        return parsed.astimezone(timezone.utc)
    return None


def _normalise_symbols(symbols: Sequence[Any] | None) -> list[str]:
    out: list[str] = []
    for raw in symbols or []:
        symbol = str(raw or "").strip().upper()
        if symbol and symbol not in out:
            out.append(symbol)
    return out


def _looks_like_ticker(symbol: str) -> bool:
    return bool(re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,11}", symbol))


def _normalise_cik(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or not text.isdigit():
        return None
    try:
        number = int(text)
    except ValueError:
        return None
    if number < 0 or number > 9_999_999_999:
        return None
    return f"{number:010d}"


def _normalise_ticker_mapping(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping):
        return {}
    if all(isinstance(key, str) and isinstance(row, Mapping) for key, row in value.items()):
        rows = value.values()
    else:
        rows = []
    out: dict[str, str] = {}
    for row in rows:
        ticker = str(row.get("ticker") or "").strip().upper()
        cik = _normalise_cik(row.get("cik_str", row.get("cik")))
        if ticker and cik:
            out[ticker] = cik
    if out:
        return out
    for ticker, cik_value in value.items():
        if not isinstance(ticker, str):
            continue
        cik = _normalise_cik(cik_value)
        symbol = ticker.strip().upper()
        if symbol and cik:
            out[symbol] = cik
    return out


def _parse_ticker_payload(payload: Any) -> dict[str, str]:
    if isinstance(payload, list):
        return _normalise_ticker_mapping({str(index): row for index, row in enumerate(payload)})
    return _normalise_ticker_mapping(payload)


def _column_value(column: Any, index: int) -> Any:
    if isinstance(column, (list, tuple)) and index < len(column):
        return column[index]
    return None


def _recent_rows(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping):
        raise NewsProviderError(
            "SEC EDGAR submissions 响应结构非对象",
            reason_code=REASON_PROVIDER_ERROR,
        )
    recent = payload.get("filings", {}).get("recent") if isinstance(payload.get("filings"), Mapping) else None
    if not isinstance(recent, Mapping):
        return []
    accessions = recent.get("accessionNumber")
    if not isinstance(accessions, (list, tuple)):
        return []
    columns = {
        "accessionNumber": accessions,
        "filingDate": recent.get("filingDate"),
        "acceptanceDateTime": recent.get("acceptanceDateTime"),
        "reportDate": recent.get("reportDate"),
        "form": recent.get("form"),
        "items": recent.get("items"),
        "primaryDocument": recent.get("primaryDocument"),
        "primaryDocDescription": recent.get("primaryDocDescription"),
    }
    rows: list[dict[str, Any]] = []
    for index in range(len(accessions)):
        rows.append({name: _column_value(column, index) for name, column in columns.items()})
    return rows


def _canonical_accession(value: Any) -> str | None:
    text = str(value or "").strip()
    match = _ACCESSION_RE.fullmatch(text)
    if match is None:
        return None
    return f"{match.group('cik')}-{match.group('year')}-{match.group('sequence')}"


def _normalise_items(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        text = ",".join(str(part) for part in value)
    else:
        text = str(value)
    out: list[str] = []
    for part in re.split(r"[,;]", text):
        item = part.strip()
        if item and item not in out:
            out.append(item[:30])
    return out


def _form_category(form: str) -> str:
    upper = form.upper()
    if upper.startswith("8-K"):
        return "material_event_candidate"
    if upper.startswith("S-3") or upper.startswith("424B"):
        return "offering"
    if upper.startswith("DEF 14A"):
        return "management"
    return "filing_update"


def _is_supported_form(form: str) -> bool:
    upper = form.strip().upper()
    return any(upper.startswith(prefix) for prefix in _FORM_PREFIXES)


def _safe_primary_document(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text or text.startswith(("/", "\\")) or ".." in text or "\\" in text:
        return None
    return text


def _filing_url(cik: str, accession: str, primary_document: Any) -> str:
    cik_path = str(int(cik))
    directory = f"{SEC_ARCHIVES_BASE_URL}/edgar/data/{cik_path}/{accession.replace('-', '')}"
    primary = _safe_primary_document(primary_document)
    if primary is not None:
        return f"{directory}/{quote(primary, safe='-._~/')}"
    return f"{directory}/{accession}-index.htm"


def _news_item_from_row(
    row: Mapping[str, Any],
    *,
    cik: str,
    related_symbols: list[str],
    company_name: str,
    fetched_at_utc: datetime,
) -> NewsItem | None:
    form = str(row.get("form") or "").strip().upper()
    if not _is_supported_form(form):
        return None
    accession = _canonical_accession(row.get("accessionNumber"))
    if accession is None:
        return None
    # The accession prefix identifies the submitter, which may be a filing
    # agent. Issuer identity is checked on the requested submissions payload.
    published_raw = row.get("acceptanceDateTime")
    published = _parse_datetime(published_raw)
    if published is None:
        return None
    items = _normalise_items(row.get("items"))
    category = _form_category(form)
    event_type = _filing_event_type(form, items)
    if category == "material_event_candidate" and event_type == "filing_update":
        category = "filing_update"
    title = f"SEC {form} filing"
    if category == "material_event_candidate" and items:
        title += f" (items {', '.join(items)})"
    url = _filing_url(cik, accession, row.get("primaryDocument"))
    return NewsItem(
        id=stable_news_id("sec_edgar", provider_id=accession),
        provider="sec_edgar",
        provider_id=accession,
        source="SEC EDGAR",
        title=title,
        normalized_title=normalized_title(title),
        url=url,
        published_at_utc=published,
        source_time_raw=str(published_raw).strip() if published_raw is not None else None,
        source_updated_at_utc=None,
        provider_received_at_utc=None,
        related_symbols=related_symbols,
        query_symbols=related_symbols,
        company_name_evidence=company_name or None,
        official_source=True,
        filing_type=form,
        accession_number=accession,
        provider_metadata={
            "cik": cik,
            "accession_submitter_cik": accession[:10],
            "issuer_identity_verified": True,
            "published_time_basis": "sec_acceptance",
            "form": form,
            "item_codes": items,
            "filing_event_type": event_type,
            "evidence_level": "metadata_only",
        },
        category=category,
        raw_text=None,
        fetched_at_utc=fetched_at_utc,
    )


def _filing_event_type(form: str, items: list[str]) -> str:
    if form.startswith("8-K"):
        signals = {
            "1.01": "material_agreement",
            "1.02": "agreement_termination",
            "1.03": "bankruptcy_or_restructuring",
            "2.01": "acquisition_or_disposition",
            "2.02": "earnings",
            "2.03": "debt_financing",
            "2.05": "restructuring_cost",
            "2.06": "impairment",
            "3.02": "unregistered_equity_sale",
            "4.01": "auditor_change",
            "5.02": "management_change",
            "7.01": "regulation_fd_disclosure",
        }
        for code in items:
            if code in signals:
                return signals[code]
        return "filing_update"
    if form.startswith(("S-3", "424B")):
        return "offering_filing"
    if form.startswith("DEF 14A"):
        return "proxy_filing"
    return "filing_update"


def _redact_url(url: str) -> str:
    return str(url).split("?", 1)[0].split("#", 1)[0]
