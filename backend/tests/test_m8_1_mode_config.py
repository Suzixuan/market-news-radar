"""M8.1 模式解析、凭证与诚实状态测试（无 OpenD、无凭证、无网络）。

覆盖任务包 §12 / §3 的成功标准：
- OpenD 未运行、`127.0.0.1:11111` 不可达时，backend 能以 `cloud` 配置启动；
- 缺密钥时状态为 `credentials_missing`，页面/API 不得显示“实时”，也不得生成 mock 数据；
- `cloud` 绝不静默回退 mock；
- 运行模式解析是显式配置 + 纯函数推导，不做任何探测。
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.core.config import (
    Settings,
    credentials_present,
    load_watchlist,
    provider_names,
    resolve_provider_mode,
)
from app.providers.alpaca_news import AlpacaNewsProvider
from app.providers.factory import build_provider
from app.providers.finnhub_news import FinnhubNewsProvider
from app.providers.finnhub_quote import FinnhubQuoteProvider
from app.providers.news_factory import build_search_provider, build_supplement_provider
from app.services.provider_status import (
    ROLE_FLASH,
    ROLE_NEWS_PRIMARY,
    ROLE_NEWS_SUPPLEMENT,
    ROLE_QUOTE,
    ProviderStatusRegistry,
    build_provider_status_view,
    quote_status_view,
)


def _cloud_settings(tmp_path, **overrides) -> Settings:
    base = dict(
        provider_mode="cloud",
        quote_provider="finnhub",
        news_provider="alpaca",
        news_supplement_provider="finnhub",
        flash_news_provider="wallstreetcn",
        database_path=str(tmp_path / "cloud.db"),
        log_dir=str(tmp_path / "logs"),
    )
    base.update(overrides)
    # 缺凭证/离线契约必须与开发机真实 backend/.env 隔离。
    return Settings(_env_file=None, **base)


# ---------------- 模式解析 ----------------


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({}, "mock"),
        ({"provider_mode": "cloud"}, "cloud"),
        ({"provider_mode": "MOCK"}, "mock"),
        ({"quote_provider": "moomoo"}, "moomoo"),
        ({"news_provider": "moomoo", "quote_provider": "finnhub"}, "moomoo"),
        ({"quote_provider": "finnhub"}, "cloud"),
        ({"news_provider": "alpaca"}, "cloud"),
        ({"news_supplement_provider": "finnhub"}, "cloud"),
    ],
)
def test_resolve_provider_mode(overrides: dict, expected: str) -> None:
    assert resolve_provider_mode(Settings(**overrides)) == expected


def test_invalid_explicit_mode_fails_loudly() -> None:
    with pytest.raises(Exception):
        Settings(provider_mode="cloudy")
    settings = Settings()
    object.__setattr__(settings, "provider_mode", "cloudy")
    with pytest.raises(ValueError):
        resolve_provider_mode(settings)


def test_credentials_present_never_returns_values() -> None:
    settings = Settings(
        alpaca_api_key_id="id-value",
        alpaca_api_secret_key="secret-value",
        finnhub_api_key=None,
    )
    flags = credentials_present(settings)
    assert flags["alpaca"] is True
    assert flags["finnhub"] is False
    assert all(isinstance(value, bool) for value in flags.values())
    assert "secret-value" not in json.dumps(flags)


def test_invalid_supplement_provider_fails_loudly() -> None:
    with pytest.raises(Exception):
        Settings(news_supplement_provider="bloomberg")


# ---------------- 工厂接线 ----------------


def test_cloud_factories_build_expected_providers() -> None:
    settings = Settings(
        provider_mode="cloud",
        quote_provider="finnhub",
        news_provider="alpaca",
        news_supplement_provider="finnhub",
        flash_news_provider="wallstreetcn",
    )
    from app.core.config import load_news

    news_cfg = load_news(Settings().config_dir)
    assert isinstance(build_provider(settings, news_cfg), FinnhubQuoteProvider)
    assert isinstance(build_search_provider(settings, news_cfg), AlpacaNewsProvider)
    assert isinstance(build_supplement_provider(settings, news_cfg), FinnhubNewsProvider)
    assert provider_names(settings) == {
        "quote": "finnhub",
        "news": "alpaca",
        "news_supplement": "finnhub",
        "flash": "wallstreetcn",
    }


def test_supplement_disabled_returns_none() -> None:
    settings = Settings(news_supplement_provider="disabled")
    assert build_supplement_provider(settings, None) is None


# ---------------- 状态视图 ----------------


def test_provider_status_view_merges_registry_and_quote_override() -> None:
    registry = ProviderStatusRegistry(clock=lambda: __import__("datetime").datetime(2026, 9, 11, tzinfo=__import__("datetime").timezone.utc))
    registry.register(ROLE_QUOTE, "finnhub", selected=True, configured=False, stale_after_seconds=90)
    registry.register(
        ROLE_NEWS_PRIMARY, "alpaca", selected=True, configured=True, stale_after_seconds=360
    )
    registry.register(
        ROLE_NEWS_SUPPLEMENT, "finnhub", selected=True, configured=True, stale_after_seconds=900
    )
    registry.register(
        ROLE_FLASH, "wallstreetcn", selected=True, configured=True, stale_after_seconds=900
    )
    quote = quote_status_view(
        provider="finnhub",
        state="unavailable",
        reason_code="credentials_missing",
        last_error="Finnhub 凭证未配置（缺少 MNR_FINNHUB_API_KEY）",
        updated_at=None,
        last_received_at=None,
    )
    view = build_provider_status_view(
        registry=registry,
        mode="cloud",
        quote=quote,
        search_status={"provider": "alpaca", "state": "ok", "last_error": None},
        flash_status={"provider": "wallstreetcn", "state": "ok", "last_error": None},
    )
    roles = {entry["role"]: entry for entry in view}
    assert roles[ROLE_QUOTE]["status"] == "credentials_missing"
    assert roles[ROLE_QUOTE]["last_success_at_utc"] is None
    assert roles[ROLE_QUOTE]["stale"] is True
    assert roles[ROLE_NEWS_PRIMARY]["provider"] == "alpaca"
    assert roles[ROLE_NEWS_SUPPLEMENT]["selected"] is True
    assert json.dumps(view)  # 可序列化且不含任何凭证


def test_provider_status_view_synthesizes_missing_roles() -> None:
    registry = ProviderStatusRegistry()
    view = build_provider_status_view(
        registry=registry,
        mode="mock",
        quote={"provider": "mock", "status": "connected", "last_error": None},
        search_status={"provider": "mock", "state": "ok", "last_error": None},
        flash_status={"provider": "mock_flash", "state": "ok", "last_error": None},
    )
    roles = {entry["role"]: entry for entry in view}
    assert set(roles) == {ROLE_QUOTE, ROLE_NEWS_PRIMARY, ROLE_NEWS_SUPPLEMENT, ROLE_FLASH}
    assert roles[ROLE_NEWS_SUPPLEMENT]["status"] == "not_selected"
    assert roles[ROLE_NEWS_SUPPLEMENT]["selected"] is False


# ---------------- 无 OpenD 启动（cloud 缺凭证） ----------------


def test_cloud_mode_starts_without_opend_and_reports_credentials_missing(tmp_path) -> None:
    from app.main import create_app

    app = create_app(_cloud_settings(tmp_path))
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        payload = client.get("/api/news-provider-status").json()
        assert payload["mode"] == "cloud"
        providers = {entry["role"]: entry for entry in payload["providers"]}
        # 缺凭证必须诚实：不显示 connected/ok，不显示“实时”，且不得回退 mock
        assert providers[ROLE_QUOTE]["provider"] == "finnhub"
        assert providers[ROLE_QUOTE]["status"] == "credentials_missing"
        assert providers[ROLE_NEWS_PRIMARY]["provider"] == "alpaca"
        assert providers[ROLE_NEWS_PRIMARY]["status"] == "credentials_missing"
        assert providers[ROLE_NEWS_PRIMARY]["configured"] is False
        assert providers[ROLE_NEWS_SUPPLEMENT]["status"] == "credentials_missing"
        # 不得出现 Moomoo（cloud 不需要 OpenD）与 mock 数据源
        assert all(entry["provider"] != "moomoo" for entry in payload["providers"])
        assert all(entry["provider"] != "mock" for entry in payload["providers"])

        # 行情不可用但保留 ticker（不补价格、不换 mock）
        quotes = client.get("/api/quotes").json()["quotes"]
        assert len(quotes) == len(load_watchlist(_cloud_settings(tmp_path).config_dir).all_symbols())
        assert all(row["available"] is False for row in quotes)
        assert all(row["quote"] is None for row in quotes)
        assert all(row["change_day_pct"] is None for row in quotes)

        # 新闻为空而不是 mock 内容
        assert client.get("/api/news").json()["count"] == 0

        runtime = client.get("/api/runtime-status").json()
        assert runtime["mode"] == "cloud"
        assert runtime["quote"]["reason_code"] == "credentials_missing"
        assert runtime["news"]["sync"]["enabled"] is True
        assert runtime["news"]["sync"]["written_total"] == 0


def test_cloud_mode_does_not_fall_back_to_mock_even_when_provider_fails(tmp_path) -> None:
    """凭证缺失下再等多轮：状态仍是 credentials_missing，绝不出现 mock 数据。"""
    from app.main import create_app

    app = create_app(_cloud_settings(tmp_path))
    with TestClient(app) as client:
        for _ in range(3):
            payload = client.get("/api/news-provider-status").json()
            assert payload["mode"] == "cloud"
            roles = {entry["role"]: entry for entry in payload["providers"]}
            assert roles[ROLE_NEWS_PRIMARY]["status"] == "credentials_missing"
            assert roles[ROLE_NEWS_PRIMARY]["provider"] == "alpaca"
        assert client.get("/api/news").json()["news"] == []


def test_cloud_quote_provider_status_carries_reason_code(tmp_path) -> None:
    from app.main import create_app

    app = create_app(_cloud_settings(tmp_path))
    with TestClient(app) as client:
        status = client.get("/api/provider-status").json()["provider_status"]
    assert status["provider"] == "finnhub"
    assert status["state"] in ("unavailable", "reconnecting", "starting")
    assert status["reason_code"] == "credentials_missing"
    assert "MNR_FINNHUB_API_KEY" in (status["last_error"] or "")


def test_mock_mode_reports_mock_providers_and_disabled_supplement(tmp_path) -> None:
    from app.main import create_app

    settings = Settings(
        database_path=str(tmp_path / "mock.db"),
        log_dir=str(tmp_path / "logs"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        payload = client.get("/api/news-provider-status").json()
        assert payload["mode"] == "mock"
        roles = {entry["role"]: entry for entry in payload["providers"]}
        assert roles[ROLE_QUOTE]["provider"] == "mock"
        assert roles[ROLE_NEWS_PRIMARY]["provider"] == "mock"
        assert roles[ROLE_NEWS_SUPPLEMENT]["status"] == "not_selected"
        assert roles[ROLE_FLASH]["provider"] == "mock_flash"


def test_moomoo_mode_is_explicit_and_not_selected_in_cloud(tmp_path) -> None:
    """cloud 不包含 Moomoo；moomoo 模式才注册 Moomoo provider。"""
    from app.main import create_app

    cloud = create_app(_cloud_settings(tmp_path))
    with TestClient(cloud) as client:
        providers = client.get("/api/news-provider-status").json()["providers"]
        assert {entry["provider"] for entry in providers} == {
            "finnhub",
            "alpaca",
            "wallstreetcn",
        }

    moomoo_settings = Settings(
        provider_mode="moomoo",
        quote_provider="moomoo",
        news_provider="moomoo",
        flash_news_provider="wallstreetcn",
        database_path=str(tmp_path / "moomoo.db"),
        log_dir=str(tmp_path / "logs"),
    )
    # 只在工厂层断言接线：绝不在测试里真实连接 OpenD（避免 SDK 线程/长重试）
    assert resolve_provider_mode(moomoo_settings) == "moomoo"
    from app.providers.moomoo import MoomooQuoteProvider
    from app.providers.moomoo_news import MoomooNewsProvider

    assert isinstance(build_provider(moomoo_settings, None), MoomooQuoteProvider)
    assert isinstance(build_search_provider(moomoo_settings, None), MoomooNewsProvider)


def test_sync_service_disabled_when_no_cloud_provider(tmp_path) -> None:
    from app.main import create_app

    settings = Settings(
        database_path=str(tmp_path / "mock2.db"),
        log_dir=str(tmp_path / "logs"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        assert app.state.news_sync_service.enabled is False
        assert asyncio.run(app.state.news_sync_service.sync_once())["written"] == 0
