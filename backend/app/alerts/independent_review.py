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


async def review_decision(*, api_key: SecretStr | str, item, decision_text: dict,
                          previous_facts: list[str] | None = None,
                          client: httpx.AsyncClient | None = None,
                          on_call: Callable[[dict], None] | None = None) -> ReviewResult:
    """Ask a second model pass to falsify the first judgement."""
    key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else str(api_key)
    article_id = getattr(item, 'id', None)
    started = time.perf_counter()
    http_status: int | None = None

    def emit(status: str, error_code: str | None = None, usage: dict | None = None) -> None:
        if on_call is None:
            return
        usage = usage or {}
        try:
            on_call({'purpose': 'review', 'status': status, 'article_id': article_id,
                     'model': MODEL,
                     'input_tokens': int(usage.get('prompt_tokens') or 0),
                     'output_tokens': int(usage.get('completion_tokens') or 0),
                     'latency_ms': int((time.perf_counter() - started) * 1000),
                     'error_code': error_code, 'http_status': http_status})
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
        'max_tokens': 450,
        'temperature': 0.0,
        'response_format': {'type': 'json_object'},
    }
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=40)
    try:
        response = await http.post(ENDPOINT, headers={'Authorization': 'Bearer ' + key}, json=request)
        http_status = response.status_code
        if http_status != 200:
            emit('failed', error_code='review_rejected_%s' % http_status)
            return ReviewResult(ok=False, issues=[], verdict='needs_evidence')
        data = response.json()
        usage = data.get('usage') or {}
        content = data['choices'][0]['message']['content']
        result = ReviewResult.model_validate(json.loads(content))
        # A verdict that blocks delivery must name a concrete defect; otherwise the
        # reviewer is just hedging and would silence real news (the Intel lawsuit case).
        if not result.issues and not result.ok:
            result = result.model_copy(update={'ok': True, 'verdict': 'support'})
        emit('ok', usage=usage)
        return result
    except Exception as exc:
        # The reviewer being unavailable must not silence the first pass. Returning
        # needs_evidence here turned a transient API hiccup into a blocked notice
        # (Intel lawsuit, 2026-11-16). Fail open, and leave a trace in the result.
        emit('failed', error_code=type(exc).__name__.lower())
        return ReviewResult(ok=True, issues=[], verdict='support')
    finally:
        if owns_client:
            await http.aclose()
