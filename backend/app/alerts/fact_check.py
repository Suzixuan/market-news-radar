"""Evidence retrieval for fact checking.

Design goals (per PM review 2026-11-19):
  * history is retrieved by relevance (subject, topic, numbers, parties, first-seen time),
    not by "take the latest 5 rows for any related ticker";
  * the verifier is asked concrete questions ("when was $16B/GW first disclosed?",
    "is the AMD lease signed?"), not "search SEC for this ticker";
  * sources are pluggable: local news, existing fact rows, SEC filings today; company IR
    and bounded web search can be added without changing callers.

Every returned piece of evidence carries its source, timestamp and story id so the second
model pass can cite it and a reviewer can audit it.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

STAGE_WORDS = ('拟', '计划', 'plans', 'plan', 'filed', 'slated', 'proposed', 'talks', 'negotiat',
               '意向', '传闻', 'reportedly', 'would', 'could')
DONE_WORDS = ('签署', '签订', 'signed', 'completed', 'closed', '生效', 'effective', '交付', 'delivered')
NUMBER_RE = re.compile(r'\d[\d,.]*\s*(?:亿|万|billion|million|%|GW|吉瓦|美元)?')


@dataclass
class Evidence:
    """One auditable fact, always with provenance."""
    text: str
    source: str                 # local_news / story_fact / sec_filing / official_disclosure
    published_at: str | None
    story_id: str | None = None
    url: str | None = None
    relevance: float = 0.0
    relationship: str = 'indirect'   # direct = 本次事件当事方；indirect = 关联标的

    def as_dict(self) -> dict:
        return {'text': self.text[:400], 'source': self.source,
                'published_at': self.published_at, 'story_id': self.story_id,
                'url': self.url, 'relevance': round(self.relevance, 2),
                'relationship': self.relationship}


@dataclass
class Question:
    """A concrete doubt the verifier must answer from evidence."""
    question: str
    symbol: str | None = None
    kind: str = 'unknown'       # stage / timing / scale / basis / subject


MONEY_MARKERS = ('$', '美元', '亿', '万', 'billion', 'million', '%', 'GW', '吉瓦', 'usd')
IDENTIFIER_RE = re.compile(r'\d+b\d', re.I)          # 10b5-1 and friends


def _numbers(text: str) -> set[str]:
    """Money/quantity fingerprints only.

    A bare integer is not evidence: identifiers, section numbers and dates all look like
    numbers. We keep a number only when a currency or magnitude marker sits next to it,
    and never when it belongs to an identifier such as 10b5-1.
    """
    found = set()
    raw_text = text or ''
    if IDENTIFIER_RE.search(raw_text.replace(' ', '')):
        raw_text = IDENTIFIER_RE.sub(' ', raw_text.replace(' ', ''))
    for match in re.finditer(r'\d+(?:\.\d+)?', raw_text):
        value = match.group(0)
        context = raw_text[max(0, match.start() - 6): match.end() + 8].lower()
        if not any(marker in context for marker in MONEY_MARKERS):
            continue
        found.add(value)
        if '.' in value:
            whole, frac = value.split('.', 1)
            found.add(whole + frac)
            found.add(whole)
    return found


def _normalize(text: str) -> str:
    return re.sub(r'\s+', ' ', (text or '').lower())


def extract_questions(title: str, body: str, symbols: Iterable[str]) -> list[Question]:
    """Turn a candidate into the specific doubts worth checking.

    Deliberately deterministic: the same article always yields the same questions, so the
    verification run is reproducible. The model's own stage-1 output can add more later.
    """
    text = _normalize(title) + ' ' + _normalize(body)
    questions: list[Question] = []
    primary = next(iter(symbols), None)

    if any(word in text for word in STAGE_WORDS):
        questions.append(Question(
            question=f'{primary or "该主体"}的相关事项当前处于什么阶段？是计划、拟议、已签署还是已完成？',
            symbol=primary, kind='stage'))
    if any(word in text for word in DONE_WORDS):
        questions.append(Question(
            question='文中出现完成类表述，是否有原句直接支持已完成（而非计划或预计）？',
            symbol=primary, kind='stage'))

    amounts = _numbers(text)
    if amounts:
        sample = '、'.join(sorted(amounts)[:3])
        questions.append(Question(
            question=f'这些数字（{sample}）属于哪一类口径：合同金额、年化收入、单位经济模型、'
                     f'项目估算成本还是已承诺资本开支？此前是否已经披露过？',
            symbol=primary, kind='basis'))

    if re.search(r'\b(first|首次|此前|previously|earlier|last month|上个月)\b', text):
        questions.append(Question(
            question='该事实最早在何时由谁披露？本条是否只是复述旧披露？',
            symbol=primary, kind='timing'))

    return questions


def relevant_history(*, state_db: Path, market_db: Path, item, limit: int = 12) -> list[Evidence]:
    """Rank stored facts by relevance instead of taking the newest five blindly."""
    title = _normalize(getattr(item, 'title', ''))
    body = _normalize(getattr(item, 'raw_text', '') or '')
    article_numbers = _numbers(title + ' ' + body)
    primary = [s.upper() for s in (getattr(item, 'related_symbols', None) or [])]
    published = getattr(item, 'published_at_utc', None)

    evidence: list[Evidence] = []

    # 1) story facts, ranked
    state = sqlite3.connect(state_db.as_uri() + '?mode=ro', uri=True)
    state.row_factory = sqlite3.Row
    try:
        rows = state.execute(
            "SELECT primary_symbols, fact_summary, first_observed_at_utc, updated_at_utc, event_id "
            "FROM event_state ORDER BY updated_at_utc DESC LIMIT 800").fetchall()
    finally:
        state.close()

    for row in rows:
        try:
            row_symbols = [str(s).upper() for s in json.loads(row['primary_symbols'] or '[]')]
        except Exception:
            continue
        if not row_symbols or not set(row_symbols) & set(primary):
            continue
        fact = row['fact_summary'] or ''
        score = 0.0
        # subject match dominates
        score += 0.5
        # shared numbers are strong evidence of talking about the same thing
        shared = article_numbers & _numbers(fact)
        score += 0.25 * min(3, len(shared))
        # topic overlap via action words
        for group in (('辞职', '离任'), ('签约', '签署', '租约'), ('回购',), ('诉讼',),
                      ('指引', 'outlook', 'guidance'), ('数据中心', 'data center'),
                      ('成本加成', 'cost-plus', '毛利率')):
            if any(word in title + body for word in group) and any(word in _normalize(fact) for word in group):
                score += 0.2
        when = row['first_observed_at_utc'] or row['updated_at_utc']
        if published and when:
            try:
                gap = abs((datetime.fromisoformat(when.replace('Z', '+00:00')) - published).total_seconds())
                if gap <= 7 * 86400:
                    score += 0.15
            except Exception:
                pass
        if score <= 0.5:
            continue
        evidence.append(Evidence(text=fact, source='story_fact', published_at=when,
                                 story_id=row['event_id'], relevance=score,
                                 relationship='direct' if set(row_symbols) & set(primary) else 'indirect'))

    # 2) local news mentioning the same numbers or the same subjects
    market = sqlite3.connect(market_db.as_uri() + '?mode=ro', uri=True)
    market.row_factory = sqlite3.Row
    try:
        if published:
            since = (published - timedelta(days=21)).isoformat()
            until = published.isoformat()
            rows = market.execute(
                "SELECT id, title, provider, published_at_utc, related_symbols FROM news_items "
                "WHERE published_at_utc BETWEEN ? AND ? ORDER BY published_at_utc DESC LIMIT 600",
                (since, until)).fetchall()
        else:
            rows = []
    finally:
        market.close()

    for row in rows:
        ntitle = _normalize(row['title'])
        shared = article_numbers & _numbers(ntitle)
        subject_hit = any(re.search(rf'\b{symbol.lower()}\b', ntitle) for symbol in primary) if primary else False
        score = 0.2 * min(3, len(shared)) + (0.4 if subject_hit else 0)
        if score <= 0.2:
            continue
        evidence.append(Evidence(text=row['title'], source='local_news',
                                 published_at=row['published_at_utc'], story_id=row['id'],
                                 relevance=score, relationship='direct' if subject_hit else 'indirect'))

    evidence.sort(key=lambda e: e.relevance, reverse=True)
    # De-duplicate by text prefix so reprints do not crowd out distinct facts.
    seen, unique = set(), []
    for entry in evidence:
        key = entry.text[:40]
        if key in seen:
            continue
        seen.add(key)
        unique.append(entry)
    return unique[:limit]


def stage_hint(text: str) -> str:
    """Deterministic stage label so the model cannot silently upgrade 拟 to 已完成."""
    low = _normalize(text)
    if any(word in low for word in DONE_WORDS):
        return 'completed_claim'
    if any(word in low for word in STAGE_WORDS):
        return 'planned_or_reported'
    return 'unclear'


@dataclass
class VerificationTask:
    """One bounded, auditable check derived from the model's doubts."""
    question: str
    subject: str = ''
    story_id: str | None = None
    numbers: list[str] = field(default_factory=list)
    stage_at_issue: str = 'unclear'
    evidence_type: str = 'local_fact'      # local_fact / filing / official_statement
    window_days: int = 30
    would_overturn: str = ''

    def as_dict(self) -> dict:
        return {'question': self.question[:200], 'subject': self.subject,
                'story_id': self.story_id, 'numbers': self.numbers[:5],
                'stage_at_issue': self.stage_at_issue,
                'evidence_type': self.evidence_type,
                'window_days': self.window_days,
                'would_overturn': self.would_overturn[:160]}


@dataclass
class TaskResult:
    task: VerificationTask
    hits: list[Evidence] = field(default_factory=list)
    status: str = 'no_local_evidence'   # answered / no_local_evidence / partially_answered
    next_sources: list[str] = field(default_factory=list)
    dropped: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {'task': self.task.as_dict(), 'status': self.status,
                'hits': [h.as_dict() for h in self.hits[:5]],
                'next_sources': self.next_sources,
                'dropped': self.dropped[:5]}


MAX_TASKS = 3
MAX_EVIDENCE_PER_TASK = 4


def build_tasks(*, model_uncertainty: str, item, story_id: str | None = None,
                limit: int = MAX_TASKS) -> list[VerificationTask]:
    """Turn free-text doubts into bounded tasks. Deterministic parts come from the text."""
    title = getattr(item, 'title', '') or ''
    body = getattr(item, 'raw_text', '') or ''
    subject = (getattr(item, 'related_symbols', None) or [''])[0]
    text = _normalize(title) + ' ' + _normalize(body)
    numbers = sorted(_numbers(text))
    tasks: list[VerificationTask] = []

    # Always ask the timing question for statements that look like recaps.
    if re.search(r'\b(previously|earlier|last month|此前|最早|已经披露|披露过)\b', text):
        tasks.append(VerificationTask(
            question='这条事实最早在何时由谁披露？本条是否为复述？',
            subject=subject, story_id=story_id, numbers=numbers[:3],
            evidence_type='local_fact', window_days=60,
            would_overturn='若找到更早的同一披露，本条应视为无新增事实并静默'))

    if numbers:
        tasks.append(VerificationTask(
            question='这些数字属于合同金额、年化收入、单位经济模型还是项目估算成本？',
            subject=subject, story_id=story_id, numbers=numbers[:3],
            evidence_type='local_fact', window_days=45,
            would_overturn='若证明是示例或单位经济模型，不得写成收入或订单增长'))

    stage = stage_hint(title + ' ' + body)
    if stage != 'unclear':
        tasks.append(VerificationTask(
            question='该事项当前处于哪个阶段：已提交规划、已获批、协议已签署，还是服务已开始？',
            subject=subject, story_id=story_id, numbers=numbers[:3],
            stage_at_issue=stage, evidence_type='filing', window_days=30,
            would_overturn='若仅处于申报阶段，则不得表述为已签署或已落地'))

    # Cap by the model's own doubts: each stated doubt gets one task at most.
    if model_uncertainty:
        for chunk in re.split(r'[；;。\n]', model_uncertainty):
            chunk = chunk.strip()
            if len(chunk) < 8:
                continue
            tasks.append(VerificationTask(
                question=chunk[:120], subject=subject, story_id=story_id,
                numbers=numbers[:3], stage_at_issue=stage,
                evidence_type='local_fact', window_days=45,
                would_overturn='若该疑问被证据证实，需要改写事实或降低通知级别'))
            if len(tasks) >= max(limit, MAX_TASKS + 2):
                break

    # De-duplicate by question prefix and enforce the cap.
    seen, unique = set(), []
    for task in tasks:
        key = task.question[:24]
        if key in seen:
            continue
        seen.add(key)
        unique.append(task)
    return unique[:limit]


TOPIC_WORDS = ('租金', '租约', '条款', '期限', '审批', '获批', '签署', '签署', '合同',
               '收入', '指引', '毛利', '成本', '资本开支', '订单', '交付', '投产',
               '财报', '业绩', '诉讼', '回购', 'dividend', 'guidance')


def _topic_words(question: str) -> list[str]:
    low = _normalize(question)
    return [word for word in TOPIC_WORDS if word in low]


def search_for_task(*, task: VerificationTask, state_db: Path, market_db: Path,
                    reference_time: datetime | None = None,
                    limit: int = MAX_EVIDENCE_PER_TASK) -> TaskResult:
    """Answer one task from local data only. Never fabricates, never says 'does not exist'."""
    result = TaskResult(task=task)
    reference = reference_time or datetime.now(timezone.utc)

    state = sqlite3.connect(state_db.as_uri() + '?mode=ro', uri=True)
    state.row_factory = sqlite3.Row
    try:
        rows = state.execute(
            "SELECT primary_symbols, fact_summary, first_observed_at_utc, updated_at_utc, event_id "
            "FROM event_state ORDER BY updated_at_utc DESC LIMIT 800").fetchall()
    finally:
        state.close()

    hits: list[Evidence] = []
    for row in rows:
        fact = row['fact_summary'] or ''
        if task.numbers and not (set(task.numbers) & _numbers(fact)):
            continue
        try:
            symbols = [str(s).upper() for s in json.loads(row['primary_symbols'] or '[]')]
        except Exception:
            symbols = []
        if task.subject and symbols and task.subject.upper() not in symbols:
            continue
        when = row['first_observed_at_utc'] or row['updated_at_utc']
        if when:
            try:
                gap = (reference - datetime.fromisoformat(str(when).replace('Z', '+00:00'))).days
                if gap > task.window_days:
                    continue
            except Exception:
                pass
        hits.append(Evidence(text=fact, source='story_fact', published_at=when,
                             story_id=row['event_id'], relevance=1.0,
                             relationship='direct' if task.subject.upper() in symbols else 'indirect'))
        if len(hits) >= limit:
            break

    if not hits and task.numbers:
        # Numbers are the strongest signal; fall back to a number-only pass.
        for row in rows:
            fact = row['fact_summary'] or ''
            if set(task.numbers) & _numbers(fact):
                hits.append(Evidence(text=fact, source='story_fact',
                                     published_at=row['first_observed_at_utc'] or row['updated_at_utc'],
                                     story_id=row['event_id'], relevance=0.6))
                if len(hits) >= limit:
                    break

    # Relevance gate: subject + number + topic must line up, otherwise drop the hit.
    filtered, dropped = [], []
    topic_words = _topic_words(task.question)
    for hit in hits:
        fact_numbers = _numbers(hit.text)
        number_ok = bool(set(task.numbers) & fact_numbers) if task.numbers else False
        subject_ok = bool(task.subject) and task.subject.lower() in _normalize(hit.text)
        topic_ok = bool(topic_words) and any(word in _normalize(hit.text) for word in topic_words)
        if number_ok and (subject_ok or topic_ok):
            filtered.append(hit)
        else:
            dropped.append({'text': hit.text[:60], 'number_ok': number_ok,
                            'subject_ok': subject_ok, 'topic_ok': topic_ok})
    result.dropped = dropped
    hits = filtered

    result.hits = hits
    if hits:
        result.status = 'answered'
    else:
        result.status = 'no_local_evidence'
        if task.evidence_type == 'filing':
            result.next_sources = ['SEC EDGAR 该公司近期 8-K / 424B / 10-Q',
                                   '公司 IR 公告或投资者日材料']
        else:
            result.next_sources = ['公司投资者日或财报电话会原文',
                                   'SEC 文件中的同口径披露',
                                   '此前同标的的新闻报道（本地库未覆盖的时段）']
    return result


def stage_breakdown(title: str, body: str, numbers: list[str]) -> dict:
    """Split a construction/lease story into its independent status facts.

    Approval status must never be used to infer that a lease was signed.
    """
    text = _normalize(title) + ' ' + _normalize(body)
    plan_filed = bool(re.search(r'\b(filed|submitted|plans|规划|申报|提交)\b', text))
    approved = bool(re.search(r'\b(approved|approval|获批|批准)\b', text))
    lease_signed = bool(re.search(r'\b(signed|executed|签署|签订)\b', text))
    service_started = bool(re.search(r'\b(delivered|operational|开始运营|上线|交付)\b', text))
    capex_basis = 'unknown'
    if re.search(r'\b(development|construction cost|建设|开发成本|估算)\b', text):
        capex_basis = 'project_cost_estimate'
    elif re.search(r'\b(capex|capital expenditure|资本开支)\b', text):
        capex_basis = 'committed_capex'
    return {'plan_filed': plan_filed, 'approved': approved, 'lease_signed': lease_signed,
            'service_started': service_started, 'capex_basis': capex_basis,
            'numbers': numbers[:4]}
