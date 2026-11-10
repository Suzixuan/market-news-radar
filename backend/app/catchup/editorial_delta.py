"""Local shared assertions for Breaking and daily editing; no IO or new state machine."""
from datetime import datetime
from urllib.parse import urlsplit

from app.catchup.editorial import normalized, semantic_hash


def _time(value):
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('timezone_required')
    return stamp


def assertion(source, quote, *, text, as_of, known_at_upper_bound=None):
    """Quotes define coverage; an article ID alone never proves a fact was sent."""
    if len(quote.strip()) < 20 or quote not in source['text']:
        raise ValueError('unbound_or_unspecific_quote')
    known = source.get('known_at') or known_at_upper_bound
    if not known:
        raise ValueError('unknown_knowledge_time')
    if _time(known) > _time(as_of) or _time(source['published_at']) > _time(as_of):
        raise ValueError('future_evidence')
    return {'key': semantic_hash(quote), 'source_id': source['id'], 'quote': quote,
            'story_id': source.get('story_id'),
            'text': text, 'url': source.get('url'), 'published_at': source['published_at'],
            'known_at': known, 'known_at_quality': 'actual' if source.get('known_at') else 'frozen_upper_bound'}


def delta(claims, receipts, *, as_of):
    accepted, unknown = [], []
    for receipt in receipts:
        if _time(receipt['at']) > _time(as_of):
            continue
        if receipt['status'] == 'accepted':
            accepted += receipt.get('assertions', [])
        elif receipt['status'] in {'delivery_unknown', 'sending'}:
            unknown += receipt.get('assertions', [])

    def covered(claim, prior):
        quote = normalized(claim['quote'])
        return any((claim['source_id'] == p['source_id'] or
                    (claim.get('story_id') and claim['story_id'] == p.get('story_id')))
                   and (quote == normalized(p['quote']) or quote in normalized(p['quote'])) for p in prior)

    new, removed, held = [], [], []
    for claim in claims:
        if _time(claim['known_at']) > _time(as_of):
            held.append({'claim': claim, 'reason': 'future_evidence'})
        elif covered(claim, accepted):
            removed.append({'claim': claim, 'reason': 'same_assertion_already_accepted'})
        elif covered(claim, unknown):
            held.append({'claim': claim, 'reason': 'delivery_uncertain_no_automatic_repetition'})
        elif any(covered(claim, [p]) for p in new):
            removed.append({'claim': claim, 'reason': 'duplicate_in_edition'})
        else:
            new.append(claim)
    return {'new': new, 'removed': removed, 'held': held}


def readable_url(url):
    parsed = urlsplit(url or '')
    if parsed.scheme not in {'http', 'https'} or not parsed.netloc:
        return None
    if parsed.hostname in {'finnhub.io', 'api.finnhub.io'}:
        return None
    return url


def reader_digest(claims, *, day, limit=5):
    chosen = claims[:min(limit, 5)]
    parts = [f'📰 自选股简报｜{day}']
    if not chosen:
        parts.append('本批没有可新增呈现的实质变化。')
    for index, claim in enumerate(chosen, 1):
        parts.append(f"{index}. {claim['text']}")
    links = list(dict.fromkeys(readable_url(c.get('url')) for c in chosen))
    links = [link for link in links if link]
    if links:
        parts.append('报道：\n' + '\n'.join(links))
    return '\n\n'.join(parts)
