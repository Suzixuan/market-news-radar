"""Phase-A regression: every model call is attributed with purpose/status/code."""

import asyncio
import json
import sqlite3

from pydantic import SecretStr

from app.alerts.deepseek_adapter import DeepSeekDecisionAdapter
from app.alerts.store import AlertStore


class FakeResponse:
    def __init__(self, status_code, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)

    async def post(self, url, headers=None, json=None):
        return self.responses.pop(0)

    async def aclose(self):
        pass


DECISION = {
    "choices": [{"message": {"content": json.dumps({
        "action": "SILENT", "event_type": "其他", "evidence_ids": ["art-1"],
        "primary_symbols": [], "related_symbols": [],
    })}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
}


def test_calls_are_attributed_and_fatal_auth_opens_circuit(tmp_path):
    store = AlertStore(tmp_path / "state.sqlite")
    store.initialize()
    client = FakeClient([
        FakeResponse(200, {"choices": [{"message": {"content": json.dumps(
            {"action": "SILENT", "symbols": [], "one_line": "x"})}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 10}}),
        FakeResponse(200, DECISION),
        FakeResponse(429, {"error": "rate"}),
        FakeResponse(401, {"error": "auth"}),
    ])
    adapter = DeepSeekDecisionAdapter(
        api_key=SecretStr("sk-test"), model="deepseek-flash", client=client,
        call_sink=lambda record: store.record_ai_call(**record))
    payload = {"article": {"id": "art-1", "title": "t", "summary_or_excerpt": "",
                           "candidate_relations": [], "evidence": []}}

    asyncio.run(adapter.screen_news(payload))
    asyncio.run(adapter.evaluate_news(payload))
    for _ in range(2):
        try:
            asyncio.run(adapter.evaluate_news(payload))
        except Exception:
            pass

    db = sqlite3.connect(tmp_path / "state.sqlite")
    rows = [dict(purpose=r[0], status=r[1], error_code=r[2], http_status=r[3],
                 input_tokens=r[4], output_tokens=r[5])
            for r in db.execute("SELECT purpose,status,error_code,http_status,"
                                "input_tokens,output_tokens FROM ai_call_log ORDER BY id")]
    db.close()

    assert [r["purpose"] for r in rows] == ["screen", "evaluate", "evaluate", "evaluate"]
    assert [r["status"] for r in rows] == ["ok", "ok", "failed", "failed"]
    assert rows[2]["error_code"] == "rate_limited" and rows[2]["http_status"] == 429
    assert rows[3]["error_code"] == "auth_failed" and rows[3]["http_status"] == 401
    assert rows[0]["input_tokens"] == 50 and rows[1]["output_tokens"] == 20
    assert adapter.circuit_open() is True
