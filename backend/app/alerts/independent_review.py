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
    '输出 JSON：{"ok":true|false,"issues":[{"field":"新旧|主体|阶段|数字|财务|遗漏|反证",'
    '"problem":"一句问题","evidence":"原文原句","fix":"应如何改"}],'
    '"verdict":"support|downgrade|needs_evidence"}'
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


async def review_decision(*, api_key: SecretStr | str, item, decision_text: dict,
                          previous_facts: list[str] | None = None,
                          client: httpx.AsyncClient | None = None) -> ReviewResult:
    """Ask a second model pass to falsify the first judgement."""
    key = api_key.get_secret_value() if isinstance(api_key, SecretStr) else str(api_key)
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
        'max_tokens': 700,
        'temperature': 0.0,
        'response_format': {'type': 'json_object'},
    }
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=40)
    try:
        response = await http.post(ENDPOINT, headers={'Authorization': 'Bearer ' + key}, json=request)
        if response.status_code != 200:
            return ReviewResult(ok=False, issues=[], verdict='needs_evidence')
        data = response.json()
        content = data['choices'][0]['message']['content']
        return ReviewResult.model_validate(json.loads(content))
    except Exception:
        # Never fabricate certainty when the reviewer is unavailable.
        return ReviewResult(ok=False, issues=[], verdict='needs_evidence')
    finally:
        if owns_client:
            await http.aclose()
