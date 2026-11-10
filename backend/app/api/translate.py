"""M9 新闻标题翻译：可选 DeepL、进程内缓存、失败保留原文。"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from typing import Literal

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, field_validator

router = APIRouter()

_CACHE_LIMIT = 2_000
_cache: OrderedDict[str, str] = OrderedDict()
_cache_lock = asyncio.Lock()


class TranslateTitlesIn(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=50)

    @field_validator("texts")
    @classmethod
    def _validate_texts(cls, values: list[str]) -> list[str]:
        cleaned = [str(value).strip() for value in values]
        if any(not value for value in cleaned):
            raise ValueError("翻译文本不能为空")
        if any(len(value) > 500 for value in cleaned):
            raise ValueError("单条标题不得超过 500 字符")
        if sum(len(value) for value in cleaned) > 20_000:
            raise ValueError("单次翻译总字符数不得超过 20000")
        return cleaned


class TranslateTitlesOut(BaseModel):
    status: Literal["ok", "unconfigured", "degraded"]
    translations: list[str | None]
    cached: int = 0
    detail: str | None = None


def _endpoint(api_key: str, configured: str | None) -> str:
    base = (configured or "").strip().rstrip("/")
    if not base:
        base = "https://api-free.deepl.com" if api_key.endswith(":fx") else "https://api.deepl.com"
    return f"{base}/v2/translate"


async def _cache_get(text: str) -> str | None:
    async with _cache_lock:
        value = _cache.get(text)
        if value is not None:
            _cache.move_to_end(text)
        return value


async def _cache_put(text: str, translated: str) -> None:
    async with _cache_lock:
        _cache[text] = translated
        _cache.move_to_end(text)
        while len(_cache) > _CACHE_LIMIT:
            _cache.popitem(last=False)


@router.post("/translate/news-titles", response_model=TranslateTitlesOut)
async def translate_news_titles(payload: TranslateTitlesIn, request: Request) -> TranslateTitlesOut:
    """将公开新闻标题翻译为简体中文；任何失败都不阻断原始新闻。"""
    return await translate_texts(payload, request.app.state.settings)


async def translate_texts(payload: TranslateTitlesIn, settings) -> TranslateTitlesOut:
    """Shared bounded DeepL translation; display consumers retain original evidence."""
    api_key = (settings.deepl_api_key or "").strip()
    if not api_key:
        return TranslateTitlesOut(
            status="unconfigured",
            translations=[None] * len(payload.texts),
            detail="未配置 DeepL API Key，保留英文原题。",
        )

    output: list[str | None] = [None] * len(payload.texts)
    missing: list[tuple[int, str]] = []
    cached = 0
    for index, text in enumerate(payload.texts):
        translated = await _cache_get(text)
        if translated is None:
            missing.append((index, text))
        else:
            output[index] = translated
            cached += 1

    if missing:
        try:
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
                response = await client.post(
                    _endpoint(api_key, settings.deepl_base_url),
                    headers={
                        "Authorization": f"DeepL-Auth-Key {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "text": [text for _, text in missing],
                        "target_lang": "ZH-HANS",
                        "source_lang": "EN",
                        "preserve_formatting": True,
                    },
                )
            response.raise_for_status()
            body = response.json()
            rows = body.get("translations") if isinstance(body, dict) else None
            if not isinstance(rows, list) or len(rows) != len(missing):
                raise ValueError("DeepL 返回数量与请求不一致")
            for (index, original), row in zip(missing, rows, strict=True):
                translated = str(row.get("text", "")).strip() if isinstance(row, dict) else ""
                if not translated:
                    raise ValueError("DeepL 返回空翻译")
                output[index] = translated
                await _cache_put(original, translated)
        except (httpx.HTTPError, ValueError, TypeError):
            return TranslateTitlesOut(
                status="degraded",
                translations=output,
                cached=cached,
                detail="翻译服务暂不可用，未翻译标题保留英文原题。",
            )

    return TranslateTitlesOut(status="ok", translations=output, cached=cached)
