"""SinaFinanceProvider — 中文财经快讯补充源（有正文）。

为什么加它：moomoo 的 OpenAPI 只返回标题（`summary` 恒为 None），没有正文，
AI 判断时只能判「证据不足」，导致待核队列只进不出。新浪财经的滚动接口
带 intro 摘要，详情页 `#artibody` 还有近千字正文，正好补上前者的空洞。

边界：
- 只读公开滚动接口与公开详情页；
- 正文抓取有上限（每条一次、全轮有上限），失败只降级为 intro，不抛错；
- 不绕过登录/付费墙/验证码；响应尺寸有上限。
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Callable

import httpx

from app.models.news import NewsItem
from app.providers.news_base import FlashNewsProvider, NewsProviderError

logger = logging.getLogger('mnr.providers.sina_finance')

ROLL_URL = ('https://feed.mix.sina.com.cn/api/roll/get'
            '?pageid=153&lid=2516&num={num}&page=1')
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
_TAG_RE = re.compile(r'<[^>]+>')
_SCRIPT_RE = re.compile(r'<script[\s\S]*?</script>', re.I)
_STYLE_RE = re.compile(r'<style[\s\S]*?</style>', re.I)
_ARTICLE_RE = re.compile(r'<div[^>]+id="artibody"[^>]*>([\s\S]*?)</div>\s*<div', re.I)

#: How many detail pages one round may fetch; keeps the source polite.
MAX_BODY_FETCH = 20
MAX_BODY_CHARS = 2400


def _clean(html_fragment: str) -> str:
    text = _SCRIPT_RE.sub(' ', html_fragment or '')
    text = _STYLE_RE.sub(' ', text)
    text = _TAG_RE.sub(' ', text)
    return re.sub(r'\s+', ' ', text).strip()


class SinaFinanceProvider(FlashNewsProvider):
    name = 'sina_finance'

    def __init__(self, *, timeout: float = 12.0, fetch_bodies: bool = True,
                 max_items: int = 40, client: httpx.AsyncClient | None = None) -> None:
        self._timeout = timeout
        self._fetch_bodies = fetch_bodies
        self._max_items = max_items
        self._client = client
        self._owns_client = client is None

    async def connect(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._timeout, follow_redirects=True,
                headers={'User-Agent': UA, 'Accept-Language': 'zh-CN,zh;q=0.9'})
            self._owns_client = True

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def latest(self, *, since_minutes: int = 120,
                     now: Callable[[], datetime] | None = None) -> list[NewsItem]:
        await self.connect()
        clock = now or (lambda: datetime.now(timezone.utc))
        cutoff = clock() - timedelta(minutes=since_minutes)
        assert self._client is not None
        try:
            response = await self._client.get(ROLL_URL.format(num=self._max_items))
        except httpx.HTTPError as exc:
            raise NewsProviderError(f'sina_finance 请求失败: {type(exc).__name__}',
                                    reason_code='sina_unavailable') from exc
        if response.status_code != 200:
            raise NewsProviderError(f'sina_finance HTTP {response.status_code}',
                                    reason_code='sina_unavailable')
        try:
            payload = response.json()
        except ValueError as exc:
            raise NewsProviderError('sina_finance 返回非 JSON',
                                    reason_code='sina_unavailable') from exc

        rows = ((payload.get('result') or {}).get('data')) or []
        parsed: list[dict] = []
        for row in rows:
            title = str(row.get('title') or '').strip()
            if not title:
                continue
            try:
                published = datetime.fromtimestamp(int(row.get('ctime') or 0), tz=timezone.utc)
            except (TypeError, ValueError, OSError):
                continue
            if published < cutoff:
                continue
            parsed.append({
                'title': title,
                'intro': str(row.get('intro') or '').strip(),
                'url': str(row.get('url') or '').strip() or None,
                'published': published,
                'media': str(row.get('media_name') or 'sina').strip(),
                'docid': str(row.get('docid') or '').strip(),
            })
        if not parsed:
            return []

        # Bodies raise evidence quality the most, so fetch them newest-first with a cap.
        if self._fetch_bodies:
            budget = MAX_BODY_FETCH
            for entry in parsed:
                if budget <= 0:
                    break
                if not entry['url']:
                    continue
                budget -= 1
                body = await self._fetch_body(entry['url'])
                if body:
                    entry['body'] = body

        items: list[NewsItem] = []
        for entry in parsed:
            intro = entry['intro']
            body = entry.get('body') or ''
            raw_text = body if len(body) >= 160 else intro
            if not raw_text:
                raw_text = entry['title']
            ident = f"sina:{entry['docid'] or entry['url'] or entry['title'][:40]}"
            items.append(NewsItem(
                id=ident,
                provider='sina_finance',
                provider_id=entry['docid'] or None,
                source=entry['media'] or 'sina',
                title=entry['title'][:500],
                normalized_title=re.sub(r'\s+', ' ', entry['title']).strip().lower()[:500],
                url=entry['url'],
                published_at_utc=entry['published'],
                source_time_raw=str(int(entry['published'].timestamp())),
                related_symbols=[],
                provider_metadata={'has_body': bool(body), 'intro_chars': len(intro)},
                category='flash',
                raw_text=raw_text[:MAX_BODY_CHARS],
                fetched_at_utc=clock(),
            ))
        return items

    async def _fetch_body(self, url: str) -> str:
        """Fetch one article body; any failure degrades to empty, never raises."""
        assert self._client is not None
        try:
            response = await self._client.get(url)
        except httpx.HTTPError:
            return ''
        if response.status_code != 200 or len(response.content) > 3_000_000:
            return ''
        match = _ARTICLE_RE.search(response.text)
        if not match:
            return ''
        text = _clean(match.group(1))
        return text[:MAX_BODY_CHARS] if len(text) >= 120 else ''
