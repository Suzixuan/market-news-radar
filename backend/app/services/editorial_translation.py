"""Chinese display overlay only; never change editorial identity, selection or evidence."""
from __future__ import annotations
import json
import re
from pathlib import Path
from app.api.translate import TranslateTitlesIn, translate_texts


def chunks(text: str) -> list[str]:
    result = []
    while len(text) > 500:
        end = text.rfind(' ', 0, 500)
        end = end if end > 250 else 500
        result.append(text[:end])
        text = text[end:].lstrip()
    if text:
        result.append(text)
    return result


async def translate_editorial(payload: dict, settings, cache_path: Path | None = None) -> dict:
    if payload.get('translation', {}).get('status') == 'ok':
        return payload
    texts = dict.fromkeys([*(a['title'] for a in payload['articles'].values()),
                          *(s['headline'] for s in payload['stories']),
                          *(s['what_happened'] for s in payload['stories'] if s['what_happened'])])
    cache = {}
    if cache_path and cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding='utf-8'))
        except (ValueError, OSError):
            pass
    if not isinstance(cache, dict):
        cache = {}
    fragments = {t: chunks(t) for t in texts}
    missing = list(dict.fromkeys(c for parts in fragments.values() for c in parts
                                if not isinstance(cache.get(c), str) or not cache[c]))
    status = 'ok'
    for start in range(0, len(missing), 40):
        batch = missing[start:start + 40]  # <= 40 * 500 = existing 20,000-char bound
        result = await translate_texts(TranslateTitlesIn(texts=batch), settings)
        for original, translated in zip(batch, result.translations, strict=True):
            if translated and re.search(r'[\u3400-\u9fff]', translated):
                cache[original] = translated
        if cache_path:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding='utf-8')
        if result.status != 'ok':
            status = result.status
            break  # no blind retries or repeated quota failures
    translations = {t: ' '.join(cache[c] for c in parts) for t, parts in fragments.items()
                    if all(isinstance(cache.get(c), str) and cache[c] for c in parts)}
    if len(translations) < len(texts) and status == 'ok':
        status = 'degraded'
    return {**payload, 'translation': {'provider':'DeepL', 'target':'ZH-HANS', 'status':status,
            'translated':len(translations), 'total':len(texts), 'texts':translations,
            'note':'机器翻译仅供阅读；原始内容与证据不变。'}}
