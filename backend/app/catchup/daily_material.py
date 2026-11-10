"""Current stored news to a local daily bundle; no provider or sender access."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path

from app.alerts.store import read_state_snapshot
from app.catchup.digest import build_digest, render_digest, _utc
from app.catchup.user_digest import user_digest
from app.db import database
from app.themes.input_bridge import _build_provenance, known_at_for_article


def generate_daily_bundle(*, news_db: Path, state_db: Path, config_dir: Path,
                          output_dir: Path, as_of: datetime, start: datetime,
                          excluded_article_ids: set[str] | None = None,
                          cached_ai_path: Path | None = None) -> dict:
    """Generate artifacts from read-only, version-bound inputs in (start, as_of].

    output_dir is a caller-owned staging directory. Only returned card identities
    are delivery candidates; the full input and rejected versions stay in audit.
    """
    cutoff, begin = _utc(as_of), _utc(start)
    if begin >= cutoff:
        raise ValueError('start must precede as_of')
    items = database.list_all_news_items_for_alerts(Path(news_db), read_only=True)
    provenance = _build_provenance(database.list_news_replay_provenance(Path(news_db), read_only=True))
    state = read_state_snapshot(Path(state_db), read_only=True)
    links = {row.article_id: row for row in state.article_states}
    excluded = set(excluded_article_ids or ())
    selected, stamps, inputs, quarantined, filtered = [], {}, [], [], []
    for item in items:
        record = {'article_id': item.id, 'content_version': item.content_version(),
                  'article': item.model_dump(mode='json')}
        inputs.append(record)
        if item.id in excluded:
            filtered.append({'article_id': item.id, 'reason': 'caller_excluded'})
            continue
        link = links.get(item.id)
        known, conflict = known_at_for_article(item=item, provenance=provenance.get(item.id),
                                               story_link=link)
        record.update(known_at=asdict(known), version_conflict=conflict)
        # A missing state version cannot bind even if a legacy row has a time.
        if link is None or link.content_version != item.content_version() or not known.version_bound or known.at is None:
            quarantined.append({**record, 'reason': 'missing_or_conflicting_version_bound_known_at'})
            continue
        at = _utc(known.at)
        if not begin < at <= cutoff:
            filtered.append({'article_id': item.id, 'reason': 'outside_known_at_interval'})
            continue
        selected.append(item)
        stamps[item.id] = at
    cache, cache_rejections = {}, []
    if cached_ai_path is None:
        cache_rejections.append({'reason': 'cache_path_not_supplied'})
    else:
        try:
            raw = json.loads(Path(cached_ai_path).read_text(encoding='utf-8-sig'))
            cache = raw.get('cached_ai', raw) if isinstance(raw, dict) else None
            if not isinstance(cache, dict):
                raise ValueError('cache_envelope_not_object')
        except (OSError, ValueError):
            cache = {}
            cache_rejections.append({'reason': 'cache_missing_unreadable_or_invalid'})
    analysis = build_digest(selected, coverage={'start': begin.isoformat(), 'end': cutoff.isoformat(),
        'status': 'PARTIAL', 'windows': [], 'source': 'stored_news_only', 'new_provider_queries': 0},
        as_of=cutoff, config_dir=Path(config_dir), known_at=stamps, cached_ai=cache,
        semantic_guard_enabled=True, research_enabled=True)
    analysis['ai']['cache_rejections'].extend(cache_rejections)
    analysis['ai']['mode'] = 'cache-only'
    view = user_digest(analysis, config_dir=Path(config_dir), daily=True)
    ids = view['source_ids']
    versions = {item.id: item.content_version() for item in selected if item.id in ids}
    counts = {**analysis['counts'], 'stored': len(items), 'quarantined': len(quarantined),
              'filtered': len(filtered), 'displayed_sources': len(ids),
              'displayed_cards': len(view['audit']['selected_user_cards'])}
    audit = {**view['audit'], 'input_manifest': inputs, 'quarantined': quarantined,
             'filtered': filtered, 'counts': counts, 'source_ids': ids,
             'content_versions': versions, 'as_of': cutoff.isoformat(), 'start': begin.isoformat()}
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    paths = {'user': output / 'DAILY_DIGEST.txt', 'audit_json': output / 'DAILY_DIGEST_AUDIT.json',
             'audit_markdown': output / 'DAILY_DIGEST_AUDIT.md'}
    paths['user'].write_text(view['text'], encoding='utf8')
    paths['audit_json'].write_text(json.dumps(audit, ensure_ascii=False, indent=2,
                                             default=lambda value: value.isoformat()), encoding='utf8')
    paths['audit_markdown'].write_text(render_digest(analysis), encoding='utf8')
    return {'text': view['text'], 'source_ids': ids, 'content_versions': versions,
            'primary_symbols': view['primary_symbols'], 'as_of': cutoff.isoformat(),
            'start': begin.isoformat(), 'paths': {k: str(v.resolve()) for k, v in paths.items()},
            'counts': counts, 'ai': analysis['ai']}
