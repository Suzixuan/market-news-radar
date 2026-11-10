"""Optional live editorial API; preview factory has no provider or database-writing lifespan."""
import asyncio
import hashlib
import json
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.core.config import Settings, PROJECT_ROOT, load_watchlist, load_relations
from app.services.editorial import EditorialService
from app.services.editorial_translation import translate_editorial

router = APIRouter()


def render_preview(payload: dict) -> str:
    import json
    template = (PROJECT_ROOT / 'frontend/preview/editorial.html').read_text(encoding='utf-8-sig')
    css = (PROJECT_ROOT / 'frontend/app/globals.css').read_text(encoding='utf-8')
    # Escape HTML script termination in untrusted news fields.
    data = json.dumps(payload, ensure_ascii=False).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    return template.replace('/*__SHARED_CSS__*/', css).replace('/*__DATA__*/null', data)


@lru_cache(maxsize=8)
def _projection(path: str, config_dir: str, as_of: str, repository_token: tuple, config_token: tuple) -> dict:
    service = EditorialService(load_watchlist(Path(config_dir)), load_relations(Path(config_dir)))
    return service.read(Path(path), datetime.fromisoformat(as_of))


def _stat_token(path: Path) -> tuple[int, int]:
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size
    except FileNotFoundError:
        return 0, 0


def _config_token(config_dir: Path) -> tuple:
    return tuple(_stat_token(config_dir / name) for name in ('watchlist.yaml', 'relations.yaml'))


def projection(request: Request) -> dict:
    settings = request.app.state.settings
    if not settings.editorial_preview_enabled:
        raise HTTPException(404, 'Editorial preview disabled')
    if hasattr(request.app.state, 'editorial_payload'):
        return request.app.state.editorial_payload
    fixed = getattr(request.app.state, 'editorial_as_of', None)
    if fixed:
        as_of = fixed
    else:
        ttl = int(settings.editorial_cache_ttl_seconds)
        bucket = int(time.time() // ttl) * ttl
        as_of = datetime.fromtimestamp(bucket, tz=timezone.utc).isoformat()
    return _projection(
        str(settings.database_path), str(settings.config_dir), as_of,
        _stat_token(settings.database_path), _config_token(settings.config_dir),
    )


def _last_successful_sync(request: Request) -> str | None:
    registry = getattr(request.app.state, 'provider_registry', None)
    if registry is None:
        return None
    values = [
        item.get('last_success_at_utc')
        for item in registry.snapshot()
        if str(item.get('role', '')).startswith('news_') and item.get('last_success_at_utc')
    ]
    return max(values, default=None)


def _shadow_report(settings: Settings) -> dict:
    if settings.jev_mode != 'shadow':
        return {'mode':'off', 'available':False}
    path = settings.jev_shadow_report_path
    try:
        body = json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError, OSError, ValueError):
        return {'mode':'shadow', 'available':False}
    if not isinstance(body, dict) or body.get('schema') != 'mnr-editorial-jev-shadow-v1':
        return {'mode':'shadow', 'available':False, 'error':'invalid_report'}
    return {'mode':'shadow', 'available':True, 'report':body}


def _display_revision(payload: dict) -> str:
    material = {
        'content': payload.get('version'),
        'translation': payload.get('translation'),
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]


async def _translated_projection(request: Request, payload: dict) -> dict:
    """Cache only the display overlay; current window/status fields stay fresh."""
    cache = getattr(request.app.state, 'editorial_translation_overlays', None)
    if cache is None:
        cache = request.app.state.editorial_translation_overlays = {}
    lock = getattr(request.app.state, 'editorial_translation_lock', None)
    if lock is None:
        lock = request.app.state.editorial_translation_lock = asyncio.Lock()
    cache_key = str(payload.get('version') or '')
    overlay = cache.get(cache_key)
    if overlay is None:
        async with lock:
            overlay = cache.get(cache_key)
            if overlay is None:
                translated = await translate_editorial(
                    payload,
                    request.app.state.settings,
                    PROJECT_ROOT / '.run/editorial-r1/translation-cache.json',
                )
                overlay = translated.get('translation')
                cache[cache_key] = overlay
                while len(cache) > 8:
                    cache.pop(next(iter(cache)))
    return {**payload, 'translation':overlay}


@router.get('/api/editorial')
async def editorial_list(request: Request):
    payload = projection(request)
    if hasattr(request.app.state, "editorial_payload"):
        return payload
    settings = request.app.state.settings
    result = await _translated_projection(request, payload)
    checked = datetime.now(timezone.utc).isoformat()
    result = dict(result)
    result['editorial_revision'] = _display_revision(result)
    result['refresh'] = {
        'mode':'dynamic_repository',
        'checked_at':checked,
        'last_successful_sync':_last_successful_sync(request),
        'latest_article_published':result.get('latest_article_published'),
        'editorial_revision':result['editorial_revision'],
        'cache_ttl_seconds':int(settings.editorial_cache_ttl_seconds),
        'window_hours':24,
    }
    result['jev_shadow'] = _shadow_report(settings)
    return result


@router.get('/dev/editorial', response_class=HTMLResponse)
async def editorial_preview(request: Request):
    return render_preview(await editorial_list(request))


def create_preview_app(database_path: Path, as_of: str | None = None, config_dir: Path | None = None) -> FastAPI:
    app = FastAPI(title='R1 readonly preview')
    values = dict(_env_file=None, database_path=database_path, editorial_preview_enabled=True)
    if config_dir:
        values['config_dir'] = config_dir
    app.state.settings = Settings(**values)
    if as_of is not None:
        app.state.editorial_as_of = as_of
    app.include_router(router)
    return app
