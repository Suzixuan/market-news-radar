"""REST/WS API 集成测试（Phase 1/2）。

- GET /api/quotes：无数据 symbol 明确 unavailable，不伪造价格；
- GET /api/move-events：倒序 + limit 上限；
- WS /ws/quotes：连接即收到 provider_status envelope；断开不影响健康接口。
使用 quiet mock 场景避免测试期噪音。
"""

from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


def _client():
    return TestClient(create_app(Settings(mock_scenario="quiet")))


def test_quotes_endpoint_marks_unavailable() -> None:
    with _client() as client:
        resp = client.get("/api/quotes")
    assert resp.status_code == 200
    body = resp.json()
    assert body["quotes"]
    for row in body["quotes"]:
        assert row["symbol"]
        assert row["available"] is False  # quiet 场景无行情：不伪造
        assert row["quote"] is None
        assert row["change_day_pct"] is None


def test_watchlist_endpoint_returns_configured_groups() -> None:
    with _client() as client:
        resp = client.get("/api/watchlist")
    assert resp.status_code == 200
    groups = resp.json()["groups"]
    assert groups
    assert groups[0] == {
        "id": "ai_core",
        "label": "AI 核心股",
        "symbols": [
            "NVDA", "INTC", "AAPL", "AVGO", "ORCL", "DELL", "GOOG", "SPCX",
            "TSLA", "AMZN", "META", "MSFT", "QCOM", "ARM", "AMD", "TSM",
        ],
    }
    assert len(groups) == 7
    symbols = [symbol for group in groups for symbol in group["symbols"]]
    assert len(symbols) == len(set(symbols)) == 61


def test_move_events_endpoint_empty_and_limit() -> None:
    with _client() as client:
        empty = client.get("/api/move-events")
        assert empty.status_code == 200
        assert empty.json()["events"] == []
        # limit 超过上限应被校验拒绝
        bad = client.get("/api/move-events?limit=99999")
        assert bad.status_code == 422
        # 负 limit 同样拒绝
        bad2 = client.get("/api/move-events?limit=-1")
        assert bad2.status_code == 422


def test_provider_status_endpoint() -> None:
    with _client() as client:
        resp = client.get("/api/provider-status")
    assert resp.status_code == 200
    status = resp.json()["provider_status"]
    assert status["provider"] == "mock"
    assert status["state"] in ("starting", "connected", "closed")


def test_ws_quotes_sends_provider_status_envelope_and_disconnect_safe() -> None:
    with _client() as client:
        with client.websocket_connect("/ws/quotes") as ws:
            seen_types: list[str] = []
            deadline = time.time() + 3.0
            while time.time() < deadline:
                raw = ws.receive_text()
                msg = json.loads(raw)
                seen_types.append(msg["type"])
                if msg["type"] == "provider_status":
                    assert msg["data"]["provider"] == "mock"
                    break
        # 客户端断开后服务仍健康
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
    assert "provider_status" in seen_types
