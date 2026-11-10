"""配置读取测试：统一 Settings 与三份 YAML 均可解析、结构承接计划书。"""

from __future__ import annotations

import pytest

from app.core.config import (
    Settings,
    load_detection,
    load_relations,
    load_watchlist,
)


@pytest.fixture(scope="module")
def settings() -> Settings:
    return Settings()


def test_settings_defaults(settings: Settings) -> None:
    assert settings.app_name == "market-news-radar"
    assert settings.environment == "development"
    assert settings.app_version == "0.12.0"


def test_telegram_secret_is_redacted_and_alerts_default_off() -> None:
    # Assert class defaults, not the operator's ignored local .env (which may
    # intentionally run shadow while send remains disabled).
    settings = Settings(
        _env_file=None,
        telegram_bot_token="123456:private-test-token",
    )
    assert settings.alert_mode == "off"
    assert settings.telegram_send_enabled is False
    assert "private-test-token" not in repr(settings)
    assert settings.api_prefix == "/api"
    assert settings.quote_provider == "mock"
    assert settings.moomoo_host == "127.0.0.1"
    assert settings.moomoo_port == 11111
    assert "http://127.0.0.1:3000" in settings.cors_origins
    assert settings.database_path.suffix == ".db"
    assert settings.database_path.is_absolute()


def test_settings_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MNR_APP_NAME", "override-app")
    monkeypatch.setenv("MNR_CORS_ORIGINS", '["http://localhost:9999"]')
    monkeypatch.setenv("MNR_QUOTE_PROVIDER", "moomoo")
    settings = Settings()
    assert settings.app_name == "override-app"
    assert settings.cors_origins == ["http://localhost:9999"]
    assert settings.quote_provider == "moomoo"


def test_watchlist_yaml(settings: Settings) -> None:
    cfg = load_watchlist(settings.config_dir)
    assert cfg.groups["semiconductors"]
    assert "LITE" in cfg.groups["ai_infrastructure"]
    assert cfg.group_labels["ai_infrastructure"] == "AI 基础设施"
    assert cfg.symbol_details["LITE"]["company"] == "Lumentum"
    assert cfg.symbol_details["LITE"]["aliases"] == ["Lumentum Holdings"]
    symbols = cfg.all_symbols()
    assert len(symbols) == len(set(symbols))
    assert len(symbols) == 61
    assert len(cfg.groups) == 7
    assert "LITE" in symbols


def test_relations_yaml(settings: Settings) -> None:
    cfg = load_relations(settings.config_dir)
    assert "optical_networking" in cfg.sectors
    symbols = cfg.sectors["optical_networking"]["symbols"]
    assert {"LITE", "COHR", "GLW"}.issubset(set(symbols))
    assert cfg.sectors["ai_infrastructure"]["keywords"]
    assert "LITE" in cfg.peers
    assert "COHR" in cfg.peers["LITE"]


def test_detection_yaml(settings: Settings) -> None:
    cfg = load_detection(settings.config_dir)
    assert cfg.daily_change_percent > 0
    assert cfg.gap_percent > 0
    assert cfg.volume_spike_multiplier > 0
    assert cfg.cooldown_minutes > 0
    assert cfg.dynamic_thresholds["enabled"] is False
    minutes = [w.minutes for w in cfg.intraday_windows]
    assert minutes == sorted(minutes)
    assert all(w.percent > 0 for w in cfg.intraday_windows)
    # 计划书 §8：1/5/15 分钟窗口
    assert minutes == [1, 5, 15]


def test_news_yaml(settings: Settings) -> None:
    from app.core.config import load_news

    cfg = load_news(settings.config_dir)
    assert cfg.lookback_minutes > 0
    assert cfg.dedup_similarity == 0.82
    assert cfg.moomoo_requests_per_window == 10
    assert cfg.moomoo_window_seconds == 30
    assert cfg.max_evidence_items == 5
    assert cfg.wallstreetcn_public_url.startswith("https://wallstreetcn.com")
    assert settings.news_provider == "mock"
    assert settings.flash_news_provider == "mock"


def test_missing_config_raises(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        load_watchlist(tmp_path)
