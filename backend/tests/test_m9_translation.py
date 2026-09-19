"""M9 标题翻译 API：凭证边界、DeepL 契约、失败兜底与缓存。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import translate
from app.core.config import Settings


def _app(**settings_overrides) -> FastAPI:
    app = FastAPI()
    app.state.settings = Settings(**settings_overrides)
    app.include_router(translate.router, prefix="/api")
    return app


def setup_function() -> None:
    translate._cache.clear()


def test_unconfigured_keeps_original_path_available() -> None:
    with TestClient(_app(deepl_api_key=None)) as client:
        response = client.post("/api/translate/news-titles", json={"texts": ["Nvidia rises"]})

    assert response.status_code == 200
    assert response.json() == {
        "status": "unconfigured",
        "translations": [None],
        "cached": 0,
        "detail": "未配置 DeepL API Key，保留英文原题。",
    }


def test_free_key_uses_official_free_endpoint() -> None:
    assert translate._endpoint("secret:fx", None) == "https://api-free.deepl.com/v2/translate"
    assert translate._endpoint("secret", None) == "https://api.deepl.com/v2/translate"


def test_deepl_translation_and_cache(monkeypatch) -> None:
    calls: list[dict] = []

    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"translations": [{"text": "英伟达上涨"}]}

    class FakeClient:
        def __init__(self, **kwargs) -> None:
            calls.append({"client": kwargs})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        async def post(self, url, *, headers, json):
            calls.append({"url": url, "headers": headers, "json": json})
            return FakeResponse()

    monkeypatch.setattr(translate.httpx, "AsyncClient", FakeClient)
    app = _app(deepl_api_key="local-secret:fx")
    with TestClient(app) as client:
        first = client.post("/api/translate/news-titles", json={"texts": ["Nvidia rises"]})
        second = client.post("/api/translate/news-titles", json={"texts": ["Nvidia rises"]})

    assert first.json()["translations"] == ["英伟达上涨"]
    assert first.json()["cached"] == 0
    assert second.json()["cached"] == 1
    request_calls = [item for item in calls if "url" in item]
    assert len(request_calls) == 1
    assert request_calls[0]["url"] == "https://api-free.deepl.com/v2/translate"
    assert request_calls[0]["headers"]["Authorization"] == "DeepL-Auth-Key local-secret:fx"
    assert request_calls[0]["json"]["target_lang"] == "ZH-HANS"


def test_rejects_oversized_title() -> None:
    with TestClient(_app()) as client:
        response = client.post("/api/translate/news-titles", json={"texts": ["x" * 501]})

    assert response.status_code == 422
