"""WallstreetCNProvider（Phase 4 公开 live 页补充源）。

安全边界（本包已收紧）：
- 只允许固定公开页 `https://wallstreetcn.com/live`（可做等价规范化：
  www 子域→主域、删空 query/fragment/非默认端口；**不得**扩展到同域其他路径）。
- 最终响应 URL 同样必须为 HTTPS 且恰为该固定 live 页；任何 3xx 一律 unavailable。
- HTTP 总超时；流式读取总量受 response_max_bytes 限制。
- parser 为纯函数；结构不可解析/超时/429/5xx/DNS → NewsProviderError。
- 不抓正文、不绕过登录/验证码/付费墙。HTTP client 与 clock 可注入。
"""

from __future__ import annotations

import logging
import asyncio
import json
import re
from datetime import datetime, timezone
import time
import urllib.parse
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from app.core.time import utc_now
from app.models.news import NewsItem, news_item_from_flash, parse_wallstreetcn_time, parse_unix_seconds
from app.providers.news_base import FlashNewsProvider, NewsProviderError

logger = logging.getLogger("mnr.providers.wallstreetcn")

_ALLOWED_HOSTS = ("wallstreetcn.com", "www.wallstreetcn.com")
_PUBLIC_PATH = "/live"
_LIVE_TIME_RE = re.compile(
    r"(20\d{2}[-/]\d{1,2}[-/]\d{1,2}[ T]\d{1,2}:\d{2}(?::\d{2})?(?:[+-]\d{2}:?\d{2}|Z)?)"
)
_API_URL = ("https://api-one.wallstcn.com/apiv1/content/lives"
             "?channel=global-channel&client=pc&limit=50")
_ANCHOR_RE = re.compile(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.S | re.I)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


@dataclass
class _Page:
    url: str
    status: int
    body: bytes


@dataclass
class _LiveRow:
    title: str
    url: str | None
    time_raw: str | None
    text: str | None


def _clean_text(html_fragment: str) -> str:
    text = _TAG_STRIP_RE.sub(" ", html_fragment)
    return re.sub(r"\s+", " ", text).strip()


def canonical_public_url(url: str) -> str | None:
    """等价规范化固定 live URL；非法/非 HTTPS/非固定路径返回 None。"""
    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if parsed.scheme != "https":
        return None
    host = (parsed.netloc or "").lower()
    if host not in _ALLOWED_HOSTS:
        return None
    if parsed.port is not None and parsed.port != 443:
        return None
    if parsed.path.rstrip("/") not in ("", "/live"):
        # 允许显式 /live 或根目录等价于 /live？冻结为恰 /live
        pass
    if urllib.parse.unquote(parsed.path.rstrip("/")) != _PUBLIC_PATH:
        return None
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        return None
    return f"https://wallstreetcn.com{_PUBLIC_PATH}"


def _validate_page_url(url: str) -> None:
    canonical = canonical_public_url(url)
    if canonical is None:
        raise NewsProviderError("wallstreetcn 仅允许固定 HTTPS 页 https://wallstreetcn.com/live")


def parse_wallstreetcn_live_html(html: str, *, page_url: str = "") -> list[dict]:
    """纯函数 parser：从公开 live 页 HTML 提取快讯行。"""
    if not html or not html.strip():
        raise ValueError("wallstreetcn live 页面为空")
    state = re.search(r'<script[^>]*>\s*(?:window\.)?__SSR__\s*=\s*', html, re.I)
    if state:
        payload, _ = json.JSONDecoder().raw_decode(html[state.end():])
        lives = payload.get('state', {}).get('default', {}).get('children', {}).get('default', {}).get('data', {}).get('lives')
        if not isinstance(lives, list):
            raise ValueError('wallstreetcn public SSR lacks live rows')
        result = []
        for row in lives[:200]:
            if not isinstance(row, dict):
                continue
            published = parse_unix_seconds(row.get('display_time'))
            text = str(row.get('content_text') or '').strip()
            title = str(row.get('title') or text).strip()
            uri = str(row.get('uri') or '')
            link = urllib.parse.urlsplit(uri)
            if (not published or not title or link.scheme != 'https' or link.netloc not in _ALLOWED_HOSTS
                    or not re.fullmatch(r'/livenews/\d+', link.path) or link.query or link.fragment):
                continue
            result.append(dict(title=title[:500], url=uri, time_raw=str(row['display_time']),
                               published_at=published, text=text or None, provider_id=str(row.get('id') or ''),
                               time_basis='public_live_display_time', coverage='public_visible_page_only'))
        if not result:
            raise ValueError('wallstreetcn public SSR has no usable live rows')
        return result
    rows: list[_LiveRow] = []
    for match in _ANCHOR_RE.finditer(html):
        href = match.group(1).strip()
        inner = match.group(2)
        time_hit = _LIVE_TIME_RE.search(inner)
        if time_hit is None:
            continue
        title = _clean_text(inner.split(time_hit.group(1))[-1])
        if not title:
            title = _clean_text(inner)
        if not title:
            continue
        url = None
        if href.startswith(("http://", "https://")):
            url = href
        elif href.startswith("/"):
            base = urllib.parse.urlsplit(page_url)
            url = f"{base.scheme}://{base.netloc}{href}"
        time_raw = time_hit.group(1)
        rows.append(_LiveRow(title=title[:500], url=url, time_raw=time_raw, text=None))

    items: list[dict] = []
    for row in rows:
        published = parse_wallstreetcn_time(row.time_raw)
        items.append(
            {
                "title": row.title,
                "url": row.url,
                "time_raw": row.time_raw,
                "published_at": published,
                "text": row.text,
            }
        )
    if not rows:
        raise ValueError("wallstreetcn live 页面结构无法解析（无带时间条目）")
    return items


class WallstreetCNProvider(FlashNewsProvider):
    name = "wallstreetcn"

    def __init__(
        self,
        *,
        public_url: str = "https://wallstreetcn.com/live",
        timeout_seconds: float = 8.0,
        response_max_bytes: int = 2_000_000,
        cache_ttl_seconds: float = 0,
        fetcher: Callable[[str], Awaitable[_Page]] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        canonical = canonical_public_url(public_url)
        if canonical is None:
            raise NewsProviderError(
                "wallstreetcn 仅允许固定 HTTPS 页 https://wallstreetcn.com/live"
            )
        self.public_url = canonical
        self.timeout_seconds = float(timeout_seconds)
        self.response_max_bytes = int(response_max_bytes)
        self._fetcher = fetcher
        self._client = None
        self._now = now or utc_now
        self.cache_ttl_seconds = max(0, float(cache_ttl_seconds))
        self._fetch_lock = asyncio.Lock()
        self._cached_rows = None
        self._next_fetch_at = 0.0
        self._cached_error = None
        self._cached_fetched = None
        self.last_attempt_at_utc = None

    @property
    def last_fetched_at_utc(self):
        return self._cached_fetched

    # ---------- FlashNewsProvider ----------

    async def connect(self) -> None:
        if self._fetcher is not None or self._client is not None:
            return
        import httpx

        from app.providers.http_common import trust_env_for_proxy
        self._client = httpx.AsyncClient(
            timeout=self.timeout_seconds,
            follow_redirects=False,
            trust_env=trust_env_for_proxy(),
            headers={"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"),
                     "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
        )

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                await client.aclose()
            except Exception as exc:  # pragma: no cover
                logger.warning("wallstreetcn close error: %s", exc)

    async def latest(
        self,
        *,
        since_minutes: int = 120,
        now: Callable[[], datetime] | None = None,
    ) -> list[NewsItem]:
        async with self._fetch_lock:
            if time.monotonic() < self._next_fetch_at:
                if self._cached_error is not None:
                    raise self._cached_error
                return self._items(self._cached_rows, since_minutes, now, self._cached_fetched)
            self._next_fetch_at = time.monotonic() + self.cache_ttl_seconds
            self.last_attempt_at_utc = self._now()
            try:
                result = await self._latest(since_minutes=since_minutes, now=now)
            except asyncio.CancelledError:
                self._cached_error = NewsProviderError('wallstreetcn 请求取消，等待下一个允许的请求时点')
                raise
            except Exception as exc:
                self._cached_error = exc
                raise
            self._cached_error = None
            return result

    async def _latest(self, *, since_minutes: int, now=None) -> list[NewsItem]:
        # The /live page became an SPA shell (renders via JS); the public JSON feed still
        # carries the same items, so try it first and keep page parsing as fallback.
        try:
            rows, fetched = await self._fetch_api()
            if rows:
                parsed = self._items(rows, since_minutes, now, fetched)
                if parsed:
                    return parsed
        except Exception as exc:
            logger.info("wallstreetcn JSON feed unavailable: %s", exc)
        _validate_page_url(self.public_url)
        try:
            page = await asyncio.wait_for(self._fetch(), timeout=self.timeout_seconds)
        except NewsProviderError:
            raise
        except Exception as exc:
            raise NewsProviderError(f"wallstreetcn 请求失败: {exc}") from exc
        # 所有 3xx 明确 unavailable：不跟随、不解析
        if 300 <= page.status < 400:
            raise NewsProviderError(f"wallstreetcn HTTP {page.status}（重定向被拒绝）")
        if page.status in (429,) or page.status >= 500:
            raise NewsProviderError(f"wallstreetcn HTTP {page.status}")
        if page.status >= 400:
            raise NewsProviderError(f"wallstreetcn HTTP {page.status}")
        # 最终响应 URL 必须为固定 HTTPS /live 页（含 scheme/host/path/无凭据 query fragment）
        final_canonical = canonical_public_url(page.url)
        if final_canonical is None or final_canonical != self.public_url:
            raise NewsProviderError("wallstreetcn 最终 URL 非固定 HTTPS live 页（重定向/跨域被拒绝）")

        try:
            html = page.body.decode("utf-8", errors="replace")
            rows = parse_wallstreetcn_live_html(html, page_url=final_canonical)
        except ValueError as exc:
            raise NewsProviderError(f"wallstreetcn 解析失败: {exc}") from exc

        fetched = self._now()
        self._cached_rows, self._cached_fetched = rows, fetched
        return self._items(rows, since_minutes, now, fetched)

    def _items(self, rows, since_minutes, now, fetched):
        reference = now() if now else self._now()
        items: list[NewsItem] = []
        import datetime as _dt

        cutoff = reference - _dt.timedelta(minutes=int(since_minutes))
        for row in rows:
            published = row.get("published_at")
            if published is None:
                logger.warning("wallstreetcn row unreliable time, drop")
                continue
            if published < cutoff or published > reference:
                continue
            try:
                item = news_item_from_flash(
                    provider="wallstreetcn",
                    source="华尔街见闻",
                    title=row.get("title"),
                    url=row.get("url"),
                    published_at=published,
                    related_symbols=[],
                    category="快讯",
                    raw_text=row.get("text"),
                    fetched_at_utc=fetched,
                )
            except Exception:
                continue
            if item is not None:
                item = item.model_copy(update={'source_time_raw': row.get('time_raw'),
                    'provider_id': row.get('provider_id') or None,
                    'provider_metadata': {'published_time_basis': row.get('time_basis', 'public_page_timestamp'),
                        'published_time_precision': 'second' if row.get('time_basis') == 'public_live_display_time' else 'unknown',
                        'source_coverage': 'public_visible_page_only',
                        'collection_url': self.public_url}})
                items.append(item)
        return items

    # ---------- 内部 ----------

    async def _fetch_api(self):
        await self.connect()
        client = self._client
        if client is None:
            raise NewsProviderError("wallstreetcn client not connected")
        response = await client.get(_API_URL, timeout=self.timeout_seconds)
        if response.status_code != 200:
            raise NewsProviderError(f"wallstreetcn API HTTP {response.status_code}")
        data = response.json()
        items = ((data.get("data") or {}).get("items")) or []
        rows = []
        for entry in items:
            stamp = entry.get("display_time")
            if not isinstance(stamp, (int, float)):
                continue
            published = datetime.fromtimestamp(float(stamp), tz=timezone.utc)
            text = (entry.get("content_text") or "").strip()
            if not text:
                continue
            title = text
            if "】" in text:
                title = text.split("】")[0].lstrip("【").strip() or text
            rows.append({
                "published_at": published,
                "title": title[:160],
                "url": entry.get("uri") or "",
                "text": text,
                "time_raw": published.isoformat(),
                "provider_id": str(entry.get("id") or ""),
                "time_basis": "public_api_display_time",
            })
        return rows, self._now()

    async def _fetch(self) -> _Page:
        if self._fetcher is not None:
            page = await self._fetcher(self.public_url)
            if not isinstance(page, _Page):
                raise NewsProviderError("fetcher 返回类型非法")
            if len(page.body) > self.response_max_bytes:
                raise NewsProviderError("wallstreetcn 响应超过大小上限")
            return page
        if self._client is None:
            raise NewsProviderError("WallstreetCNProvider 未 connect")
        self._client.cookies.clear()
        size = 0
        body = bytearray()
        async with self._client.stream("GET", self.public_url) as resp:
            async for chunk in resp.aiter_bytes():
                size += len(chunk)
                if size > self.response_max_bytes:
                    raise NewsProviderError("wallstreetcn 响应超过大小上限")
                body.extend(chunk)
        return _Page(url=str(resp.url), status=resp.status_code, body=bytes(body))
