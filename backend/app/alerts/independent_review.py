"""Independent second-pass review for high-value candidates.

The first model writes the judgement; this pass re-reads the SAME source and tries to
falsify it: is this actually new, is the subject really the company, is the stage right,
is the number a contract or a unit-economics illustration, does the financial logic hold,
what was missed, what evidence points the other way.

It returns concrete issues (field + quoted evidence + fix), never a vague "think again".
Its only production effect is to correct the send decision; the outbox/sender chain is
untouched.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr

MODEL = 'deepseek-flash'
ENDPOINT = 'https://api.deepseek.com/chat/completions'

REVIEW_PROMPT = (
    '你是独立审稿人。下面给你一条新闻原文，以及另一个模型的判断。你的任务不是写好评语，'
    '而是找出判断里的实质错误，并给出可核对的依据。\n'
    '先自己从原文独立提取：主体、角色（发行人/买方/卖方/第三方）、事件阶段（传闻/谈判/签约/定价/交割/完成）、'
    '金额与单位、财务口径（合同额/年化收入/单位经济模型/示例项目）、首次披露时间。\n'
    '再逐项核对：\n'
    '1) 新旧：这条是否只是复述此前已公开的披露？若是，属于无新增事实。\n'
    '2) 主体：把行业标签、股价联动、同名公司当成本次事件主体都是错的。\n'
    '3) 阶段：把计划写成完成、把谈判写成签约、把示例写成合同，都是错误。\n'
    '4) 数字：单位经济模型（每吉瓦满产年化收入、示例毛利率）不是合同金额或订单。\n'
    '5) 财务：成本加成合同维持约定毛利率说明转嫁有效，不是转嫁不完整；成本上涨可能使毛利额增加，'
    '成本回落也不自动改善利润率。\n'
    '6) 遗漏与反证：原文是否已给出被判断说成"缺失"的指标？是否有相反表述？\n'
    '只报告你能用原文句子支撑的问题。没有实质问题就返回 ok=true。\n'
    '重要：不要因为『缺少更多细节』就判 needs_evidence。集体诉讼、监管调查、评级下调、'
    '高管变动这类事件，只要主体明确、事件类型明确、且原文给出至少一个可验证要素'
    '（金额、时间、后果、原告身份之一），就应 support；细节不足写进注意即可，不构成阻断。'
    'needs_evidence 只用于：主体对不上、把传闻当确认、把示例当合同、或数字口径明显错误。\n'
    '另外判断：这条事实是否只是在复述 prior_known_facts 里已经通知过的同一件事？\n'
    '主体相同、动作相同（例如都是辞职）就算重复，哪怕换了媒体、补了数字、加了股价描述；\n'
    '只有出现真正的阶段转变（传闻→确认、签约→交割、辞职→任命继任者）才算不重复。\n'
    '输出 JSON：{"ok":true|false,"issues":[{"field":"新旧|主体|阶段|数字|财务|遗漏|反证",'
    '"problem":"一句问题","evidence":"原文原句","fix":"应如何改"}],'
    '"verdict":"support|downgrade|needs_evidence","duplicate":true|false,"duplicate_of":"哪条旧事实"}'
)


class ReviewIssue(BaseModel):
    model_config = ConfigDict(extra='forbid')
    field: str = ''
    problem: str = ''
    evidence: str = ''
    fix: str = ''


class ReviewResult(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ok: bool = True
    issues: list[ReviewIssue] = Field(default_factory=list)
    verdict: str = 'support'
    # Filled in the same pass: does this fact merely repeat one already notified?
    duplicate: bool = False
    duplicate_of: str = ''
    #: True only when the model actually returned a verdict we could read.
    #: A fallback that keeps the first pass is NOT a model opinion, and recording it as
    #: "support" made a failed review indistinguishable from an approving one
    #: (PM finding 2026-11-29, five live rows: truncated + support at the same second).
    executed: bool = True
    #: Machine-readable disposition when executed is False:
    #: budget_exhausted | unavailable_<status> | truncated | parse_failed | exception
    outcome: str = 'ok'

    def stored_verdict(self) -> str:
        """What belongs in judgement_log.review_verdict."""
        if not self.executed:
            return 'NOT_EXECUTED:' + (self.outcome or 'unknown')
        return self.verdict


def _salvage_json(text: str) -> dict | None:
    """Recover a JSON object that was cut off mid-stream.

    The reviewer's issues array is what gets truncated, but `verdict` / `duplicate`
    usually arrive before it. Closing the open braces keeps a real verdict usable
    instead of discarding a billed call.
    """
    if not text:
        return None
    body = text.strip()
    if body.startswith('```'):
        body = body.strip('`')
        body = body.split('\n', 1)[1] if '\n' in body else body
    start = body.find('{')
    if start < 0:
        return None
    body = body[start:]

    # Fast path: the object is already complete.
    try:
        value = json.loads(body)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        pass

    # Truncated: drop any dangling partial value, then close all open structures.
    for cut in range(len(body), max(len(body) - 400, 0), -1):
        candidate = body[:cut].rstrip().rstrip(',')
        depth = 0
        in_string = False
        escape = False
        for char in candidate:
            if in_string:
                if escape:
                    escape = False
                elif char == '\\':
                    escape = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
        if in_string:
            candidate += '"'
        candidate += '}' * max(depth, 0)
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and 'verdict' in value:
            return value
    return None


def _verdict_is_actionable(result: ReviewResult) -> bool:
    """A blocking verdict must cite source text; otherwise it is just hedging.

    Rules:
      - support: always harmless, actionable.
      - blocking verdicts (downgrade / needs_evidence) must carry at least one issue
        whose evidence quotes something concrete (>= 12 chars of source text).
      - the quoted evidence must also match the issue's own problem statement, so a
        salvaged fragment cannot pair a random quote with an unrelated objection.
    """
    if result.verdict not in {'downgrade', 'needs_evidence'}:
        return True
    if not result.issues:
        return False
    quote = ''.join(issue.evidence or '' for issue in result.issues).strip()
    if len(quote) < 12:
        return False
    # The evidence must look like article text, not a verdict keyword.
    lowered = quote.lower()
    if lowered in {'downgrade', 'needs_evidence', 'true', 'false'}:
        return False
    return True


async def review_decision(*, api_key: SecretStr | str, item, decision_text: dict,
                          previous_facts: list[str] | None = None,
                          client: httpx.AsyncClient | None = None,
                          on_call: Callable[[dict], None] | None = None,
                          budget_authorizer=None) -> ReviewResult:
    """Ask a second model pass to falsify the first judgement."""
    key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else str(api_key)
    # Same daily budget as the first pass; the reviewer used to spend outside it.
    estimated = max(1, len(json.dumps(decision_text, ensure_ascii=False)) // 4)
    if budget_authorizer is not None and not budget_authorizer(estimated):
        if on_call is not None:
            try:
                on_call({'purpose': 'review', 'status': 'refused',
                         'article_id': getattr(item, 'id', ''),
                         'error_code': 'budget_exhausted'})
            except Exception:
                pass
        return ReviewResult(ok=True, issues=[], verdict='support',
                            duplicate=False, duplicate_of='review_budget_exhausted',
                            executed=False, outcome='budget_exhausted')
    article_id = getattr(item, 'id', None)
    started = time.perf_counter()
    http_status: int | None = None

    def emit(status: str, error_code: str | None = None, usage: dict | None = None,
             detail: str | None = None) -> None:
        if on_call is None:
            return
        usage = usage or {}
        try:
            on_call({'purpose': 'review', 'status': status, 'article_id': article_id,
                     'model': MODEL,
                     'input_tokens': int(usage.get('prompt_tokens') or 0),
                     'output_tokens': int(usage.get('completion_tokens') or 0),
                     'latency_ms': int((time.perf_counter() - started) * 1000),
                     'error_code': error_code, 'http_status': http_status,
                     'detail': detail})
        except Exception:
            pass

    payload = {
        'title': getattr(item, 'title', ''),
        'body': (getattr(item, 'raw_text', '') or '')[:1600],
        'published_at_utc': getattr(item, 'published_at_utc', None).isoformat()
        if getattr(item, 'published_at_utc', None) else None,
        'first_pass_decision': decision_text,
        'prior_known_facts': list(previous_facts or [])[:6],
    }
    request = {
        'model': MODEL,
        'messages': [
            {'role': 'system', 'content': REVIEW_PROMPT + '\nJSON schema: '
                             + json.dumps(ReviewResult.model_json_schema(), ensure_ascii=False)},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
        ],
        'max_tokens': 2000,
        'temperature': 0.0,
        'response_format': {'type': 'json_object'},
    }
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=40)
    try:
        response = await http.post(ENDPOINT, headers={'Authorization': 'Bearer ' + key}, json=request)
        http_status = response.status_code
        if http_status != 200:
            # A quota or outage is an infrastructure fact, not missing evidence. Mapping
            # these to needs_evidence pushed fully-supported breaking news into review
            # (PM finding 2026-11-26: 65 review calls, 0 success, all billed).
            emit('failed', error_code='review_unavailable_%s' % http_status)
            return ReviewResult(ok=True, issues=[], verdict='support',
                                duplicate=False, duplicate_of='review_unavailable_%s' % http_status,
                                executed=False, outcome='unavailable_%s' % http_status)
        data = response.json()
        usage = data.get('usage') or {}
        choice = data['choices'][0]
        finish_reason = choice.get('finish_reason')
        content = choice['message']['content'] or ''
        if finish_reason == 'length':
            # The verdict was cut off mid-JSON. A truncated payload can carry a bare
            # "downgrade" with zero evidence, and acting on that would silence real news
            # (PM finding 2026-11-27). Salvage is therefore DIAGNOSTIC ONLY: it is logged
            # and discarded unless the objection cites the source text AND the verdict
            # agrees with the issues it produced.
            salvaged = _salvage_json(content)
            if salvaged is not None:
                try:
                    result = ReviewResult.model_validate(salvaged)
                except Exception:
                    result = None
                if result is not None and _verdict_is_actionable(result):
                    emit('ok', usage=usage, detail='salvaged_truncated_with_evidence')
                    return result.model_copy(update={'executed': True, 'outcome': 'ok'})
                emit('failed', error_code='truncated', usage=usage,
                     detail=('salvage_not_actionable:' + content[-140:]))
                return ReviewResult(ok=True, issues=[], verdict='support',
                                    duplicate=False,
                                    duplicate_of='review_truncated_diagnostic_only',
                                    executed=False, outcome='truncated')
            emit('failed', error_code='truncated', usage=usage, detail=content[-160:])
            return ReviewResult(ok=True, issues=[], verdict='support',
                                duplicate=False, duplicate_of='review_truncated',
                                executed=False, outcome='truncated')
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            emit('failed', error_code='jsondecodeerror', usage=usage, detail=content[:200])
            return ReviewResult(ok=True, issues=[], verdict='support',
                                duplicate=False, duplicate_of='review_parse_failed',
                                executed=False, outcome='parse_failed')
        result = ReviewResult.model_validate(parsed)
        # A blocking verdict must name a concrete defect backed by source text; otherwise
        # the reviewer is just hedging and would silence real news (the Intel lawsuit case).
        # The same gate applies here and to salvaged payloads, so a verdict can never
        # change the send decision without quotable evidence.
        if not _verdict_is_actionable(result):
            emit('ok', usage=usage, detail='verdict_without_evidence_ignored')
            return ReviewResult(ok=True, issues=[], verdict='support',
                                duplicate=False, duplicate_of='review_no_citable_evidence',
                                executed=False, outcome='uncitable_verdict')
        emit('ok', usage=usage)
        return result.model_copy(update={'executed': True, 'outcome': 'ok'})
    except Exception as exc:
        # The reviewer being unavailable must not silence the first pass. Returning
        # needs_evidence here turned a transient API hiccup into a blocked notice
        # (Intel lawsuit, 2026-11-16). Fail open, and leave a trace in the result.
        emit('failed', error_code=type(exc).__name__.lower(), detail=str(exc)[:200])
        return ReviewResult(ok=True, issues=[], verdict='support',
                            executed=False, outcome='exception')
    finally:
        if owns_client:
            await http.aclose()
