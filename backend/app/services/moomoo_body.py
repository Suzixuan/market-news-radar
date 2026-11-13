"""Recover article bodies for title-only moomoo rows.

Two tiers, cheapest first:
  A. cross-source: match the same story already stored from finnhub/alpaca/wallstreetcn
  B. fetch the public moomoo article page (rate limited, capped retries, cached)

Failures degrade to the original title-only item; nothing here raises into the worker.
"""

from __future__ import annotations

import asyncio
import html as html_module
import json
import logging
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

logger = logging.getLogger('mnr.services.moomoo_body')

STOP = set('the a an of for to in on at and or with by from as is are was were be been it its this that '
           'says said report reports new'.split())

MIN_SIMILARITY = 0.55
CROSS_WINDOW_HOURS = 6
MAX_BODY_CHARS = 1800
FETCH_TIMEOUT = 20
FETCH_MIN_GAP_SECONDS = 1.0
FETCH_MAX_ATTEMPTS = 2

_cache: dict[str, str | None] = {}
_last_fetch = 0.0
_lock = asyncio.Lock()


def _tokens(text: str) -> set[str]:
    return {w.lower() for w in re.findall(r'[A-Za-z0-9]{3,}', text or '') if w.lower() not in STOP}


def similarity(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def find_cross_source_body(item, db_path: Path, *, window_hours: int = CROSS_WINDOW_HOURS) -> tuple[str, str] | None:
    """Return (body, provider) of the closest same-story article from another provider."""
    published = item.published_at_utc
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    lo = (published - timedelta(hours=window_hours)).isoformat()
    hi = (published + timedelta(hours=window_hours)).isoformat()
    try:
        with sqlite3.connect(Path(db_path).as_uri() + '?mode=ro', uri=True) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT provider,title,raw_text FROM news_items "
                "WHERE provider!='moomoo' AND raw_text IS NOT NULL AND trim(raw_text)!='' "
                "AND published_at_utc BETWEEN ? AND ? LIMIT 400", (lo, hi)).fetchall()
    except sqlite3.Error:
        return None
    best, best_score = None, 0.0
    for row in rows:
        score = similarity(item.title, row['title'])
        if score > best_score:
            best, best_score = row, score
    if best is None or best_score < MIN_SIMILARITY:
        return None
    body = re.sub(r'\s+', ' ', best['raw_text'] or '').strip()[:MAX_BODY_CHARS]
    if len(body) < 80:
        return None
    return body, best['provider']


def _extract_from_html(html: str) -> str | None:
    """moomoo article pages are SSR without a public body field.

    The reliable payload is the meta description (a 100-200 char summary that names
    the issuer, action and often the amount). Fall back to og:description, then to
    the first real <article> paragraph; never return site navigation chrome.
    """
    for pattern in (
        r'<meta[^>]+name="description"[^>]+content="([^"]+)"',
        r'<meta[^>]+property="og:description"[^>]+content="([^"]+)"',
    ):
        match = re.search(pattern, html, re.I)
        if match:
            text = html_module.unescape(match.group(1)).strip()
            text = re.sub(r'\s+', ' ', text)
            if len(text) >= 60:
                return text[:MAX_BODY_CHARS]
    article = re.search(r'<article[^>]*>(.*?)</article>', html, re.S)
    if article:
        text = ' '.join(re.sub(r'<[^>]+>', ' ', p) for p in re.findall(r'<p[^>]*>(.*?)</p>', article.group(1), re.S))
        text = re.sub(r'\s+', ' ', html_module.unescape(text)).strip()
        if len(text) >= 120:
            return text[:MAX_BODY_CHARS]
    return None


async def fetch_moomoo_body(url: str | None) -> str | None:
    """Fetch and cache a public moomoo article body. Never raises."""
    if not url or 'moomoo.com/news' not in url:
        return None
    if url in _cache:
        return _cache[url]
    global _last_fetch
    async with _lock:
        wait = FETCH_MIN_GAP_SECONDS - (time.monotonic() - _last_fetch)
        if wait > 0:
            await asyncio.sleep(wait)
        _last_fetch = time.monotonic()
    body = None
    for attempt in range(FETCH_MAX_ATTEMPTS):
        try:
            async with httpx.AsyncClient(timeout=FETCH_TIMEOUT, follow_redirects=True,
                                         headers={'User-Agent': 'Mozilla/5.0'}) as client:
                response = await client.get(url)
            if response.status_code == 200:
                body = _extract_from_html(response.text)
                if body:
                    break
        except Exception as exc:  # network / TLS / proxy抖动
            logger.info('moomoo page fetch attempt %s failed: %s', attempt + 1, type(exc).__name__)
            await asyncio.sleep(0.8 * (attempt + 1))
    _cache[url] = body
    return body


async def enrich_title_only(item, db_path: Path):
    """Return an item with recovered body text when possible; otherwise the original."""
    if item.raw_text and item.raw_text.strip():
        return item
    if item.provider != 'moomoo':
        return item
    recovered = find_cross_source_body(item, db_path)
    if recovered:
        body, provider = recovered
        meta = dict(item.provider_metadata or {})
        meta['body_recovered_from'] = f'cross_source:{provider}'
        return item.model_copy(update={'raw_text': body, 'provider_metadata': meta})
    body = await fetch_moomoo_body(item.url)
    if body:
        meta = dict(item.provider_metadata or {})
        meta['body_recovered_from'] = 'moomoo_web'
        return item.model_copy(update={'raw_text': body, 'provider_metadata': meta})
    return item
