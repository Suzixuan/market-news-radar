"""Bounded evidence recovery for title-only Moomoo articles."""

from __future__ import annotations

import asyncio
import re
import sqlite3
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import httpx

MOOMOO_HOST = 'www.moomoo.com'
ARTICLE_PATH = re.compile(r'/(?:hans/)?news/post/[0-9]+/?')
FETCH_TIMEOUT = 8.0
FETCH_MIN_GAP = 1.0
MAX_RESPONSE_BYTES = 512 * 1024
MAX_TEXT_CHARS = 1800
RETRY_AFTER_SECONDS = 180
SUCCESS_CACHE_SECONDS = 900
CACHE_LIMIT = 256
CROSS_WINDOW = timedelta(hours=6)


@dataclass(frozen=True)
class PageEvidence:
    status: str
    text: str | None = None
    http_status: int | None = None
    truncated: bool = False
    retry_after_utc: str | None = None


_cache: OrderedDict[tuple[str, str], tuple[float, PageEvidence]] = OrderedDict()
_fetch_lock = asyncio.Lock()
_last_fetch = -FETCH_MIN_GAP


def _article_url(url: str | None) -> str | None:
    try:
        parsed = urlsplit(url or '')
        if (parsed.scheme == 'https' and parsed.hostname == MOOMOO_HOST
                and parsed.username is None and parsed.password is None
                and parsed.port in {None, 443} and ARTICLE_PATH.fullmatch(parsed.path)):
            return f'https://{MOOMOO_HOST}{parsed.path.rstrip("/")}'
    except ValueError:
        pass
    return None


def _normalized(text: str) -> str:
    return ' '.join(re.sub(r'[\W_]+', ' ', text.casefold()).split())


class ArticlePage(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.metadata: dict[str, str] = {}
        self.title_parts: list[str] = []
        self.paragraphs: list[str] = []
        self._in_title = False
        self._article_depth = 0
        self._ignore_depth = 0
        self._paragraph_parts: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {'script', 'style'}:
            self._ignore_depth += 1
        elif tag == 'title':
            self._in_title = True
        elif tag == 'article':
            self._article_depth += 1
        elif tag == 'p' and self._article_depth:
            self._paragraph_parts = []
        elif tag == 'meta':
            attributes = dict(attrs)
            key = attributes.get('property') or attributes.get('name')
            value = attributes.get('content')
            if key and value:
                self.metadata.setdefault(key.casefold(), value)

    def handle_endtag(self, tag: str) -> None:
        if tag in {'script', 'style'}:
            self._ignore_depth = max(0, self._ignore_depth - 1)
        elif tag == 'title':
            self._in_title = False
        elif tag == 'article':
            self._article_depth = max(0, self._article_depth - 1)
        elif tag == 'p' and self._paragraph_parts is not None:
            paragraph = ' '.join(''.join(self._paragraph_parts).split())
            if paragraph:
                self.paragraphs.append(paragraph)
            self._paragraph_parts = None

    def handle_data(self, data: str) -> None:
        if self._ignore_depth:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._paragraph_parts is not None:
            self._paragraph_parts.append(data)


def _page_evidence(html: str, expected_title: str) -> PageEvidence:
    page = ArticlePage()
    page.feed(html)
    page.close()
    title = _normalized(expected_title)
    page_titles = (page.metadata.get('og:title', ''), ''.join(page.title_parts))
    matching_title = title and any(
        f' {title} ' in f' {_normalized(candidate)} ' for candidate in page_titles)
    if matching_title:
        article = '\n'.join(page.paragraphs).strip()
        if len(article) >= 120 and _normalized(article) != title:
            return PageEvidence('article_text', article[:MAX_TEXT_CHARS], 200, len(article) > MAX_TEXT_CHARS)
        for key in ('og:description', 'description'):
            summary = ' '.join(page.metadata.get(key, '').split())
            normalized_summary = _normalized(summary)
            if (len(summary) >= 60 and normalized_summary != title
                    and not normalized_summary.startswith(('moomoo is a', 'moomoo is an', 'download moomoo'))):
                return PageEvidence('summary', summary[:MAX_TEXT_CHARS], 200, len(summary) > MAX_TEXT_CHARS)
    if re.search(r'(?:enable|turn on) javascript.{0,100}(?:continue|view|run|access|work)'
                 r'|javascript is required', html, re.I):
        return PageEvidence('javascript_gate', http_status=200)
    return PageEvidence('no_content' if matching_title else 'source_mismatch', http_status=200)


async def _request_page(client: httpx.AsyncClient, url: str, title: str) -> PageEvidence:
    global _last_fetch
    async with _fetch_lock:
        wait = FETCH_MIN_GAP - (time.monotonic() - _last_fetch)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_fetch = time.monotonic()

    async with client.stream('GET', url, follow_redirects=False, timeout=FETCH_TIMEOUT) as response:
        status = response.status_code
        if 300 <= status < 400:
            return PageEvidence('redirect_blocked', http_status=status)
        if status != 200:
            return PageEvidence('http_error', http_status=status)
        mime = response.headers.get('content-type', '').split(';', 1)[0].strip().lower()
        if mime not in {'text/html', 'application/xhtml+xml'}:
            return PageEvidence('invalid_content_type', http_status=status)
        length = response.headers.get('content-length', '')
        if length.isascii() and length.isdecimal() and len(length) <= 20 and int(length) > MAX_RESPONSE_BYTES:
            return PageEvidence('response_too_large', http_status=status)
        body = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=16384):
            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                return PageEvidence('response_too_large', http_status=status)
            body.extend(chunk)
        return _page_evidence(body.decode(response.encoding or 'utf-8', errors='replace'), title)


async def fetch_moomoo_body(url: str, title: str, *, client: httpx.AsyncClient | None = None) -> PageEvidence:
    """Read a known article URL with a bounded response and no redirects."""
    canonical = _article_url(url)
    if not canonical:
        return PageEvidence('blocked_url')
    cache_key = (canonical, _normalized(title))
    if cached := _cache.get(cache_key):
        expires, result = cached
        if expires > time.monotonic():
            _cache.move_to_end(cache_key)
            return result
        del _cache[cache_key]

    async def fetch() -> PageEvidence:
        if client is not None:
            return await _request_page(client, canonical, title)
        async with httpx.AsyncClient(headers={'Accept': 'text/html, application/xhtml+xml'}) as owned:
            return await _request_page(owned, canonical, title)

    try:
        result = await asyncio.wait_for(fetch(), timeout=FETCH_TIMEOUT)
    except (TimeoutError, httpx.TimeoutException):
        result = PageEvidence('timeout')
    except httpx.HTTPError:
        result = PageEvidence('transport_error')
    except (LookupError, ValueError):
        result = PageEvidence('parse_error')

    ttl = SUCCESS_CACHE_SECONDS if result.text else RETRY_AFTER_SECONDS
    if not result.text:
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=ttl)
        result = replace(result, retry_after_utc=retry_at.isoformat())
    _cache[cache_key] = (time.monotonic() + ttl, result)
    while len(_cache) > CACHE_LIMIT:
        _cache.popitem(last=False)
    return result


def _matching_local_article(item, db_path: Path) -> dict | None:
    """Keep a matching local article as independent evidence with its own ID and URL."""
    anchor = item.published_at_utc
    if item.provider_metadata.get('published_time_precision') == 'date':
        anchor = item.persisted_at_utc or item.fetched_at_utc
    try:
        with sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                """SELECT id, provider, source, url FROM news_items
                   WHERE provider!='moomoo' AND published_at_utc BETWEEN ? AND ?
                     AND normalized_title=? AND raw_text IS NOT NULL AND trim(raw_text)!=''
                     AND url LIKE 'https://%'
                   ORDER BY published_at_utc DESC LIMIT 1""",
                ((anchor - CROSS_WINDOW).isoformat(), (anchor + CROSS_WINDOW).isoformat(),
                 item.normalized_title),
            ).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row else None


async def enrich_title_only(item, db_path: Path):
    """Return a Moomoo row with attributed evidence or a reason for missing content."""
    if item.provider != 'moomoo' or (item.raw_text or '').strip():
        return item

    canonical = _article_url(item.url)
    result = await fetch_moomoo_body(canonical, item.title) if canonical else PageEvidence('blocked_url')
    probe = {
        'url': item.url,
        'fetched_url': canonical,
        'content_status': result.status,
        'evidence_level': {'article_text': 'full', 'summary': 'lead'}.get(result.status, 'none'),
    }
    if result.http_status is not None:
        probe['http_status'] = result.http_status
    if result.truncated:
        probe['text_truncated'] = True
    if result.text is None:
        if result.retry_after_utc:
            probe['retry_after_utc'] = result.retry_after_utc
        if candidate := _matching_local_article(item, db_path):
            probe['candidate_evidence'] = candidate

    metadata = {**item.provider_metadata, 'mnr_content_probe': probe}
    if result.text:
        metadata['body_recovered_from'] = 'moomoo_web'
    return item.model_copy(update={'raw_text': result.text, 'provider_metadata': metadata})
