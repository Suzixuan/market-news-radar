"""GET /api/health 测试：稳定字段、UTC 时间、不泄露路径与环境。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app


def test_health_ok() -> None:
    with TestClient(app) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["app"] == "market-news-radar"
    assert body["version"] == "0.12.0"
    # UTC ISO-8601（计划书 §25）
    assert body["time"].endswith("+00:00")
    # 只暴露白名单字段，避免环境变量/路径泄漏
    assert set(body.keys()) == {"status", "app", "version", "time"}
    assert "C:" not in response.text
