"""Bounded Jev shadow adapter for editorial comparison only.

The default application path never instantiates this adapter.  It evaluates one
article-target pair, returns typed choices/segment IDs, and has no write access to
NewsItem, coverage, relevance, ranking, or the database.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

import httpx

from app.models.news import NewsItem


ROLE_OPTIONS = {
    'PRIMARY_SUBJECT': 'The target company is a main or co-main subject and the supplied content describes its change, decision, or analysis.',
    'EXPLICIT_BUSINESS_LINK': 'Another entity is the main subject, but the content explicitly describes a concrete customer, supplier, competitive, regulatory, or other business link to the target.',
    'COMPARISON_ONLY': 'The target appears only as a price, size, valuation, or historical-performance comparison and has no new target-company development.',
    'INCIDENTAL_MENTION': 'The target appears only in a list, quote, or broad market context without a concrete relationship.',
    'NO_CONTENT_SUPPORT': 'The supplied content contains no target-company or explicit relationship support. This is limited to the supplied scope.',
    'INSUFFICIENT_CONTEXT': 'The content is incomplete, conflicting, ambiguous, or truncated enough that the role cannot be distinguished reliably.',
}
QUESTION_VERSION = 'mnr-editorial-jev-role-support-v1'
OPTIONS_VERSION = 'mnr-editorial-jev-options-v1'
INPUT_PRICE_PER_MTOK_USD = 0.042
Sender = Callable[[dict], Awaitable[dict]]


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _valid_probability(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= float(value) <= 1
    )


def _valid_distribution(value: object, allowed: set[str]) -> bool:
    if not isinstance(value, dict) or set(value) != allowed:
        return False
    if not all(_valid_probability(probability) for probability in value.values()):
        return False
    return abs(sum(float(probability) for probability in value.values()) - 1.0) <= 0.02


def _valid_choice(answer: object, allowed: set[str]) -> bool:
    return (
        isinstance(answer, dict)
        and answer.get('type') == 'choice'
        and answer.get('choice') in allowed
        and _valid_distribution(answer.get('probabilities'), allowed)
        and _valid_probability(answer.get('confidence'))
    )


def _valid_usage(value: object) -> bool:
    return (
        isinstance(value, dict)
        and isinstance(value.get('input_tokens'), int)
        and not isinstance(value.get('input_tokens'), bool)
        and value['input_tokens'] >= 0
        and isinstance(value.get('output_tokens'), int)
        and not isinstance(value.get('output_tokens'), bool)
        and value['output_tokens'] >= 0
    )


def article_version(item: NewsItem) -> str:
    return _digest({
        'id': item.id,
        'title': item.title,
        'summary': item.raw_text,
        'published_at': item.published_at_utc.isoformat(),
    })[:24]


def article_segments(item: NewsItem, *, max_segments: int = 10, max_chars: int = 4_000) -> tuple[list[dict], bool]:
    """Assign stable IDs to already-held title/summary text; never fetches a URL."""
    rows = [{'segment_id':'title:0', 'field':'title', 'position':0, 'text':item.title.strip()}]
    summary = (item.raw_text or '').strip()
    if summary:
        sentences = [value.strip() for value in re.split(r'(?<=[.!?])\s+', summary) if value.strip()]
        rows.extend({'segment_id':f'summary:{index}', 'field':'raw_text', 'position':index,
                     'text':sentence} for index, sentence in enumerate(sentences))
    kept, used = [], 0
    for row in rows:
        if len(kept) >= max_segments or used + len(row['text']) > max_chars:
            break
        kept.append(row)
        used += len(row['text'])
    return kept, len(kept) < len(rows)


def build_request(
    item: NewsItem,
    *,
    target_symbol: str,
    company_name: str,
    aliases: list[str],
    model: str,
    topic: str | None = None,
) -> tuple[dict, dict]:
    segments, truncated = article_segments(item)
    target = {
        'symbol': target_symbol.strip().upper(),
        'company_name': company_name.strip(),
        'aliases': [value for value in aliases if str(value).strip()],
    }
    scope = 'title_summary' if item.raw_text else 'title_only'
    state = {
        'article_id': item.id,
        'article_version': article_version(item),
        'target': target,
        'original_title': item.title,
        'original_summary': item.raw_text,
        'segments': segments,
        'input_scope': scope,
        'truncated': truncated,
    }
    theme = topic or (
        f"Concrete facts or explicit analysis about {company_name} ({target['symbol']}) "
        "in the matter stated by this article's original title."
    )
    segment_criteria = {
        row['segment_id']: f"Select only if the segment with this exact ID best supports the target theme: {theme}"
        for row in segments
    }
    segment_criteria['NONE'] = 'No supplied segment supports the target theme, or the supplied scope is insufficient.'
    questions = {
        'target_role': {
            'type':'choice',
            'instructions': {
                'question':'Using only the supplied original title and content, what role does the target company play in this report?',
                'rules':[
                    'Do not infer from provider labels, query ticker, outside knowledge, or unstated business relationships.',
                    'A price or performance comparison alone is COMPARISON_ONLY, not a target-company development.',
                    'Use EXPLICIT_BUSINESS_LINK only for a concrete relationship stated in the supplied text.',
                ],
                'target':'Read `target` from state and evaluate this one article-target pair.',
            },
            'criteria':ROLE_OPTIONS,
        },
        'support_exists': {
            'type':'noul',
            'instructions':f'Does any supplied segment support this target theme with a concrete fact or explicit analysis: {theme}',
            'criteria': {
                'true':'At least one supplied segment directly supports the theme without adding outside facts.',
                'false':'No supplied segment supports it, or the supplied scope is insufficient.',
            },
        },
        'support_segment': {
            'type':'choice',
            'instructions':f'Which exact segment ID best supports this target theme: {theme}. Return NONE when none does.',
            'criteria':segment_criteria,
        },
    }
    body = {'state':state, 'questions':questions, 'model':model}
    meta = {
        'article_id':item.id,
        'article_version':state['article_version'],
        'target_symbol':target['symbol'],
        'question_version':QUESTION_VERSION,
        'options_version':OPTIONS_VERSION,
        'input_scope':scope,
        'truncated':truncated,
        'segments':segments,
        'input_hash':_digest(body),
    }
    return body, meta


@dataclass
class JevBudget:
    sample_limit: int = 60
    attempt_limit: int = 120
    question_limit: int = 240
    input_char_limit: int = 240_000
    cost_limit_usd: float | None = None
    samples: set[str] = field(default_factory=set)
    attempts: int = 0
    questions: int = 0
    input_chars: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def estimated_cost_usd(self) -> float:
        # The real completed-call usage is retained separately.  Before a call,
        # one Unicode character is treated as one token, a conservative ceiling
        # for this short English workload.
        return max(self.input_tokens, self.input_chars) * INPUT_PRICE_PER_MTOK_USD / 1_000_000

    def reserve(self, sample_key: str, body: dict) -> str | None:
        encoded = json.dumps(body, ensure_ascii=False)
        question_count = len(body.get('questions') or {})
        new_sample = sample_key not in self.samples
        # Character count is a conservative pre-call token ceiling for this small workload.
        estimated_tokens = len(encoded)
        projected_cost = (self.input_chars + estimated_tokens) * INPUT_PRICE_PER_MTOK_USD / 1_000_000
        if new_sample and len(self.samples) >= self.sample_limit:
            return 'sample_limit'
        if self.attempts >= self.attempt_limit:
            return 'attempt_limit'
        if self.questions + question_count > self.question_limit:
            return 'question_limit'
        if self.input_chars + len(encoded) > self.input_char_limit:
            return 'input_limit'
        if self.cost_limit_usd is not None and projected_cost > self.cost_limit_usd:
            return 'cost_limit'
        self.samples.add(sample_key)
        self.attempts += 1
        self.questions += question_count
        self.input_chars += len(encoded)
        return None

    def record_usage(self, usage: dict) -> None:
        if not isinstance(usage, dict):
            return
        input_value = usage.get('input_tokens')
        output_value = usage.get('output_tokens')
        if isinstance(input_value, int) and not isinstance(input_value, bool) and input_value >= 0:
            self.input_tokens += input_value
        if isinstance(output_value, int) and not isinstance(output_value, bool) and output_value >= 0:
            self.output_tokens += output_value


class JsonResultCache:
    def __init__(self, path: Path | None = None):
        self.path = path
        self.values: dict[str, dict] = {}
        if path and path.exists():
            try:
                loaded = json.loads(path.read_text(encoding='utf-8'))
                if isinstance(loaded, dict):
                    self.values = loaded
            except (OSError, ValueError):
                pass

    def get(self, cache_key: str) -> dict | None:
        value = self.values.get(cache_key)
        return dict(value) if isinstance(value, dict) else None

    def put(self, cache_key: str, value: dict) -> None:
        # Validation abstentions are malformed/contradictory upstream results,
        # so they remain retryable and must not become a durable success cache.
        if value.get('status') != 'evaluated':
            return
        self.values[cache_key] = dict(value)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(self.path.suffix + '.tmp')
            temp.write_text(json.dumps(self.values, ensure_ascii=False, indent=2), encoding='utf-8')
            temp.replace(self.path)


class EditorialJevAdapter:
    def __init__(
        self,
        *,
        mode: str = 'off',
        external_eval_allowed: bool = False,
        api_key: str | None = None,
        model: str = 'jev-1.13.0',
        timeout_seconds: float = 8.0,
        retry_limit: int = 0,
        budget: JevBudget | None = None,
        cache: JsonResultCache | None = None,
        sender: Sender | None = None,
    ):
        if mode not in {'off', 'shadow'}:
            raise ValueError('mode must be off or shadow')
        self.mode = mode
        self.external_eval_allowed = bool(external_eval_allowed)
        self.api_key = (api_key or '').strip()
        self.model = model
        self.timeout_seconds = min(8.0, max(1.0, float(timeout_seconds)))
        self.retry_limit = min(1, max(0, int(retry_limit)))
        self.budget = budget or JevBudget()
        self.cache = cache or JsonResultCache()
        self.sender = sender

    async def _send(self, body: dict) -> dict:
        if self.sender is not None:
            return await self.sender(body)
        async with httpx.AsyncClient(timeout=self.timeout_seconds, follow_redirects=False) as client:
            response = await client.post(
                'https://api.typesafe.ai/v1/systemone',
                headers={'Authorization':f'Bearer {self.api_key}', 'Content-Type':'application/json'},
                json=body,
            )
            response.raise_for_status()
            value = response.json()
            if not isinstance(value, dict):
                raise ValueError('Jev response must be an object')
            return value

    async def evaluate(
        self,
        item: NewsItem,
        *,
        target_symbol: str,
        company_name: str,
        aliases: list[str],
        topic: str | None = None,
    ) -> dict:
        body, meta = build_request(
            item, target_symbol=target_symbol, company_name=company_name,
            aliases=aliases, model=self.model, topic=topic,
        )
        base = {**meta, 'requested_model':self.model, 'evaluated_at':datetime.now(timezone.utc).isoformat()}
        if self.mode == 'off':
            return {**base, 'status':'disabled', 'detail':'jev_mode_off'}
        if not self.external_eval_allowed:
            return {**base, 'status':'disabled', 'detail':'external_eval_not_allowed'}
        if not self.api_key and self.sender is None:
            return {**base, 'status':'disabled', 'detail':'credentials_missing'}
        cache_key = _digest({
            'input_hash':meta['input_hash'], 'target':meta['target_symbol'],
            'question_version':QUESTION_VERSION, 'options_version':OPTIONS_VERSION,
            'model':self.model,
        })
        cached = self.cache.get(cache_key)
        if cached is not None:
            return {**cached, 'cache_hit':True}
        result = None
        for attempt_index in range(self.retry_limit + 1):
            limit = self.budget.reserve(f"{item.id}:{meta['target_symbol']}", body)
            if limit:
                return {**base, 'status':'skipped_budget', 'detail':limit}
            try:
                response = await self._send(body)
                # A completed request is billable even when its answers later
                # fail semantic/structural validation.
                self.budget.record_usage(response.get('usage') if isinstance(response, dict) else {})
                result = self._validate(response, base)
                break
            except Exception as exc:
                retryable = isinstance(exc, (httpx.TimeoutException, httpx.TransportError, TimeoutError))
                if isinstance(exc, httpx.HTTPStatusError):
                    retryable = exc.response.status_code == 429 or exc.response.status_code >= 500
                if not retryable or attempt_index >= self.retry_limit:
                    result = {**base, 'status':'error', 'detail':type(exc).__name__}
                    break
        assert result is not None
        self.cache.put(cache_key, result)
        return result

    @staticmethod
    def _validate(response: dict, base: dict) -> dict:
        answers = response.get('answers')
        if not isinstance(answers, dict):
            return {**base, 'status':'abstained', 'detail':'missing_answers'}
        actual_model = response.get('model')
        if not isinstance(actual_model, str) or not actual_model.strip():
            return {**base, 'status':'abstained', 'detail':'invalid_model'}
        usage = response.get('usage')
        if not _valid_usage(usage):
            return {**base, 'status':'abstained', 'detail':'invalid_usage'}
        role = answers.get('target_role')
        exists = answers.get('support_exists')
        segment = answers.get('support_segment')
        valid_ids = {row['segment_id'] for row in base['segments']} | {'NONE'}
        if not _valid_choice(role, set(ROLE_OPTIONS)):
            return {**base, 'status':'abstained', 'detail':'invalid_role'}
        probability = exists.get('noul') if isinstance(exists, dict) and exists.get('type') == 'noul' else None
        if not _valid_probability(probability):
            return {**base, 'status':'abstained', 'detail':'invalid_support_presence'}
        if not _valid_choice(segment, valid_ids):
            return {**base, 'status':'abstained', 'detail':'invalid_segment_id'}
        selected = segment['choice']
        if (probability >= 0.5 and selected == 'NONE') or (probability < 0.5 and selected != 'NONE'):
            return {
                **base,
                'status':'abstained',
                'detail':'support_selection_conflict',
                'actual_response_model':actual_model,
                'role_choice':role['choice'],
                'role_probabilities':role.get('probabilities'),
                'role_confidence':role.get('confidence'),
                'support_probability':float(probability),
                'support_status':'supported' if probability >= 0.5 else 'not_supported',
                'selected_segment_id':selected,
                'segment_probabilities':segment.get('probabilities'),
                'segment_confidence':segment.get('confidence'),
                'usage':usage,
                'cache_hit':False,
            }
        return {
            **base,
            'status':'evaluated',
            'actual_response_model':actual_model,
            'role_choice':role['choice'],
            'role_probabilities':role.get('probabilities'),
            'role_confidence':role.get('confidence'),
            'support_probability':float(probability),
            'support_status':'supported' if probability >= 0.5 else 'not_supported',
            'selected_segment_id':selected,
            'segment_probabilities':segment.get('probabilities'),
            'segment_confidence':segment.get('confidence'),
            'usage':usage,
            'cache_hit':False,
        }
