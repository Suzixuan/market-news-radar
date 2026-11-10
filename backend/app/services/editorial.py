"""Read-only R1 editorial projection of existing NewsItem records."""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from app.core.config import WatchlistConfig, RelationsConfig
from app.db.database import list_news_items_for_symbol_window
from app.models.news import NewsItem, canonical_url
from app.services.ticker_news_relevance import TickerNewsRelevanceService


_TOPIC_STOPWORDS = {
    'about', 'after', 'amid', 'and', 'are', 'as', 'at', 'before', 'for', 'from',
    'has', 'have', 'how', 'into', 'its', 'new', 'of', 'on', 'or', 'says', 'stock',
    'stocks', 'that', 'the', 'this', 'to', 'with', 'why', 'will', 'could', 'should',
}


def key(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:24]


def text_key(value: str) -> str:
    # Unlike the ingestion normalized_title, retain every word and number.
    return ' '.join(re.findall(r'[\w]+', value.casefold()))


def conflicts(a: NewsItem, b: NewsItem) -> bool:
    """Never bridge conflicting explicit amounts or dated event facts."""
    texts = [x.title + ' ' + (x.raw_text or '') for x in (a, b)]
    for pattern in (r'\b20\d{2}\b', r'\b(?:Q[1-4]|Crew-\d+)\b'):
        left, right = [set(re.findall(pattern, t, re.I)) for t in texts]
        if left and right and left.isdisjoint(right):
            return True
    amounts = []
    for text in texts:
        amounts.append({round(float(n.replace(',', '')) * (1000 if u.lower() in {'b','bn','billion'} else 1), 3)
                        for n,u in re.findall(r'\$([\d,.]+)\s*(billion|million|bn|[bm])\b',text,re.I)})
    return bool(amounts[0] and amounts[1] and amounts[0].isdisjoint(amounts[1]))


def evidence(item: NewsItem, field: str, quote: str) -> dict:
    if field not in {'title', 'raw_text'} or not quote or quote not in (getattr(item, field) or ''):
        raise ValueError('Claim is not supported by its declared source field')
    return {'news_id': item.id, 'field': field, 'quote': quote}


def validate_story(story: dict, items: dict[str, NewsItem]) -> None:
    ids = set(story['article_ids'])
    if story['representative_article_id'] not in ids:
        raise ValueError('Representative outside story')
    claims = [*story['claims'], *(r['evidence'] for r in story['relations'])]
    for claim in claims:
        if claim['news_id'] not in ids:
            raise ValueError('Evidence outside story')
        evidence(items[claim['news_id']], claim['field'], claim['quote'])


class EditorialService:
    def __init__(self, watchlist: WatchlistConfig, relations: RelationsConfig):
        self.watchlist = watchlist
        self.symbols = sorted(watchlist.all_symbols())
        self.relevance = TickerNewsRelevanceService(watchlist, relations)

    def read(self, path: Path, as_of: datetime, per_symbol_limit: int = 1000) -> dict:
        if as_of.tzinfo is None or not 1 <= per_symbol_limit <= 5000:
            raise ValueError('Aware as_of and bounded per-symbol limit required')
        since = as_of - timedelta(hours=24)
        items, coverage = {}, {}
        for symbol in self.symbols:
            rows = list_news_items_for_symbol_window(path, symbol=symbol, since=since, until=as_of, limit=per_symbol_limit + 1)
            scanned = len(rows)
            rows = [r for r in rows[:per_symbol_limit] if r.provider != 'mock']
            coverage[symbol] = {'available_at_least': scanned, 'processed': len(rows),
                                'truncated': scanned > per_symbol_limit}
            items.update((r.id, r) for r in rows)
        result = self.build(list(items.values()), as_of)
        result.update(per_symbol=coverage, truncated=any(v['truncated'] for v in coverage.values()),
                      limits={'per_symbol_processing': per_symbol_limit,
                              'repository_read': '现有24小时逐ticker查询，每股最多读取上限+1以检测截断；不使用全局200。'},
                      coverage_note='仅代表本地已收录缓存；未验证上游完整性。历史查询上下文/上游原标签未单独保存。')
        return result

    def _relations(self, item: NewsItem) -> list[dict]:
        result = []
        for symbol in self.symbols:
            aliases, _ = self.relevance._aliases(symbol)
            if not self.relevance._matches_any(item.title + ' ' + (item.raw_text or ''), [symbol, *aliases]):
                continue
            proof = self.relevance.content_evidence(item, symbol)
            if proof:
                result.append({'symbol': symbol, 'type': self.relevance.classify(item, symbol).classification,
                               'evidence': evidence(item, *proof)})
        return result

    @staticmethod
    def _article_key(item: NewsItem) -> str:
        # Same original headline/day: conservative same-copy grouping; never use translation.
        # Corrections with changed headlines get different identities.
        conflict = bool(re.search(r'\b(denies|denied|correction|corrected|revised|not confirmed)\b', item.raw_text or '', re.I))
        suffix = '|' + text_key(item.raw_text or '') if conflict else ''
        return 'article:' + key(text_key(item.title) + '|' + item.published_at_utc.date().isoformat() + suffix)

    def _event_key(self, item: NewsItem, relations: list[dict], article_key: str) -> str:
        title = item.title
        # A narrow, strong anchor is safer than ticker/day or similarity chaining.
        # Uncertain themes remain separate article stories.
        money = re.findall(r'\$([\d,.]+)\s*(billion|million|bn|[bm])\b', title, re.I)
        values = sorted({str(round(float(n.replace(',', '')) * (1000 if u.lower() in {'billion','bn','b'} else 1), 3)) for n,u in money})
        parties = sorted(set(re.findall(r'\b[A-Z]{2,6}\b', title)) - set(self.symbols) - {'AI','CEO','CFO','IPO','USD'})
        # An acronym modifying an event object (e.g. station flights) is not a counterparty.
        parties = [p for p in parties if not re.search(rf'\b{re.escape(p)}\s+(?:flights?|missions?|stations?|satellites?|chips?|platforms?)\b', title)]
        subjects = sorted(r['symbol'] for r in relations if r['type'] == 'DIRECT')
        if (values and len(subjects) == 1
                and re.search(r'\bconvertible\b', title, re.I)
                and re.search(r'\b(notes?|debt|offering)\b', title, re.I)
                and not re.search(r'\b(denies|denied|correction|corrected|cancelled)\b', title + ' ' + (item.raw_text or ''), re.I)):
            return 'financing:' + key('|'.join([*subjects, 'convertible', *values, item.published_at_utc.date().isoformat()]))
        objects = sorted(set(re.findall(r'\b(crew|satellite|cargo|rocket|chip|power|energy)\w*\b', title, re.I)))
        objects = [v.lower() for v in objects]
        if (re.search(r'\b(contract|deal|awards?|missions?)\b', title, re.I)
                and values and parties and objects and len(subjects) == 1
                and not re.search(r'\b(denies|denied|correction|corrected|revised|cancel|not|rumou?r)\b', title + ' ' + (item.raw_text or ''), re.I)):
            # Every member must have exactly these explicit title facts; no transitive similarity.
            return 'contract:' + key('|'.join([*subjects, *parties, *objects, *values, item.published_at_utc.date().isoformat()]))
        return article_key

    @staticmethod
    def _topic_tokens(value: str) -> set[str]:
        return {
            token for token in re.findall(r'[a-z0-9]+', value.casefold())
            if len(token) >= 3 and token not in _TOPIC_STOPWORDS
        }

    def _summary_alignment(self, item: NewsItem, relations: list[dict]) -> int:
        """Prefer summaries that actually discuss the headline subject.

        Provider summaries can be attached to a broad roundup headline while only
        describing another constituent.  A longer summary is therefore not enough.
        """
        summary = (item.raw_text or '').strip()
        if not summary or text_key(summary) == text_key(item.title):
            return 0
        direct = [r['symbol'] for r in relations if r['type'] == 'DIRECT']
        if direct:
            for symbol in direct:
                aliases, _ = self.relevance._aliases(symbol)
                if self.relevance._matches_any(summary, [symbol, *aliases]):
                    return 3
        overlap = self._topic_tokens(item.title) & self._topic_tokens(summary)
        return 2 if len(overlap) >= 2 else 1 if overlap else 0

    def _quality(self, item: NewsItem, relations: list[dict]) -> tuple:
        summary = (item.raw_text or '').strip()
        alignment = self._summary_alignment(item, relations)
        return (alignment >= 2, alignment,
                bool(summary and text_key(summary) != text_key(item.title)),
                min(len(summary), 600), bool(canonical_url(item.url)), item.id)

    def build(self, candidates: list[NewsItem], as_of: datetime) -> dict:
        since = as_of - timedelta(hours=24)
        items = {r.id:r for r in candidates if r.provider != 'mock' and since <= r.published_at_utc <= as_of}
        article_groups = defaultdict(list)
        relation_map = {}
        for item in sorted(items.values(), key=lambda n:n.id):
            article_id = self._article_key(item)
            if any(conflicts(item, old) for old in article_groups[article_id]):
                article_id += ':conflict:' + key(text_key(item.raw_text or item.title))
            article_groups[article_id].append(item)
            relation_map[item.id] = self._relations(item)
        grouped = defaultdict(list)
        excluded = []
        for article_id, copies in sorted(article_groups.items()):
            rep = max(copies, key=lambda item: self._quality(item, relation_map[item.id]))
            relations = [r for c in copies for r in relation_map[c.id]]
            low_value = re.search(r'\b(top research reports|breakout watch|what .*invested|invested .*worth|whale activity|top analyst forecasts)\b', rep.title, re.I)
            concrete = re.search(r'\b(announced|launched|signed|awarded|recalled|approved)\b', rep.raw_text or '', re.I)
            if low_value and not concrete:
                relations = []
            if not relations:
                excluded.append({'article_group': article_id, 'article_ids':[c.id for c in copies],
                                 'reason':'没有合格的内容主体/具体关联证据，或为泛榜单/回报比较；原始记录保留'})
                continue
            event_id = self._event_key(rep, relation_map[rep.id], article_id)
            if any(conflicts(new, old) for _, previous in grouped[event_id] for old in previous for new in copies):
                event_id += ':conflict:' + article_id
            grouped[event_id].append((article_id, copies))
        stories = []
        for derived_key, groups in sorted(grouped.items()):
            members = [c for _,copies in groups for c in copies]
            rep = max(members, key=lambda item: self._quality(item, relation_map[item.id]))
            relations = {}
            for member in sorted(members, key=lambda n:n.id):
                for relation in relation_map[member.id]:
                    previous = relations.get(relation['symbol'])
                    if previous is None or (relation['type']=='DIRECT' and previous['type']!='DIRECT'):
                        relations[relation['symbol']] = relation
            headline_claim = evidence(rep, 'title', rep.title)
            summary = (rep.raw_text or '').strip()
            # Quote an actual sentence, do not rewrite a causal or financial conclusion.
            # Do not cut a date at its month abbreviation ("Sept. 28").
            sentence = re.split(r'(?<=[.!?])\s+(?=[A-Z][a-z])', summary)[0] if summary else ''
            aligned_summary = self._summary_alignment(rep, relation_map[rep.id]) >= 2
            claim = (evidence(rep, 'raw_text', sentence)
                     if aligned_summary and sentence and text_key(sentence) != text_key(rep.title)
                     else None)
            interpretation = bool(re.search(r'\b(why|could|should|says?|is .*buy|matters|outlook)\b',rep.title,re.I))
            kind = '媒体解读' if interpretation else '公司报道'
            published = min(m.published_at_utc for m in members)
            priority = bool(re.search(r'\b(launch(?:es|ed)?|contract|awards?|recalls?|earnings|revenue|delay(?:ed|s)?|deal|approval|cuts?|offering|acqui(?:res|red|sition)|patent|alliance|strike)\b', rep.title, re.I))
            direct_count = sum(r['type'] == 'DIRECT' for r in relations.values())
            marketing_question = bool(re.search(r'\b(?:is it|should you|priced in|game changer|time to)\b', rep.title, re.I))
            story = dict(story_id='story:'+key(derived_key), derived_key=derived_key, kind=kind,
                headline=rep.title, headline_mode='真实原标题退回', what_happened=sentence if claim else None,
                why_read=None, claims=[headline_claim, *([claim] if claim else [])],
                article_ids=sorted(m.id for m in members), representative_article_id=rep.id,
                recommendation_reason='优先有非重复摘要、可读信息更充分且有原文链接的稿件；不按品牌或渠道数投票',
                article_groups=[{'id':aid,'article_ids':sorted(c.id for c in copies),
                                 'copy_count':len(copies),'independent_confirmation_count':None,
                                 'reason':'原始标题一致且同一发布日期；不同渠道不算独立证实'} for aid,copies in groups],
                relations=sorted(relations.values(),key=lambda r:r['symbol']),
                published_at=published.isoformat(), precision='stored_timestamp; source precision retained in raw record', updated_at=None,
                quote_context=None, priority='具体变化' if priority else '解释/背景',
                editorial_rank={'direct_subjects':direct_count,
                                'aligned_summary':aligned_summary,
                                'specific_change':priority,
                                'marketing_question':marketing_question},
                event_basis=('标题主体、交易对方、合同对象、金额和发布日期一致，逐对核对冲突' if derived_key.startswith('contract:')
                             else '发行人、可转债工具、金额和发布日期一致，逐对核对期限/金额冲突' if derived_key.startswith('financing:')
                             else '归组证据不足，独立保留'),
                limitations=['摘要是源站说法，未核实全文；不推断股价因果','作者/首发站/事件发生时间未知'])
            validate_story(story, items)
            stories.append(story)
        stories.sort(key=lambda s:(s['editorial_rank']['direct_subjects'] > 0,
                                   s['editorial_rank']['specific_change'],
                                   s['editorial_rank']['aligned_summary'],
                                   not s['editorial_rank']['marketing_question'],
                                   s['published_at'],s['story_id']),reverse=True)
        articles = {i:r.model_dump(mode='json') for i,r in sorted(items.items())}
        revision_material = {
            'stories': stories,
            'articles': {
                article_id: {
                    field: row.get(field) for field in (
                        'provider', 'provider_id', 'source', 'title', 'url',
                        'published_at_utc', 'related_symbols', 'category', 'raw_text'
                    )
                }
                for article_id, row in articles.items()
            },
            'groups': self.watchlist.groups,
            'excluded': excluded,
        }
        revision = key(json.dumps(revision_material, sort_keys=True, ensure_ascii=False))
        return dict(as_of=as_of.isoformat(), window={'since':since.isoformat(),'until':as_of.isoformat()},
            symbols=self.symbols, groups=self.watchlist.groups,
            group_labels=self.watchlist.group_labels, stories=stories, excluded=excluded,
            articles=articles,
            counts={'raw':len(items),'article_groups':len(article_groups),
                    'folded':len(items)-len(article_groups),'stories':len(stories),
                    'selected':min(6,len(stories)),'excluded_groups':len(excluded)},
            initial_limit=6, version=revision,
            latest_article_published=max((r.published_at_utc.isoformat() for r in items.values()), default=None))
