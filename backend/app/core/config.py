"""统一配置（计划书 §30 core/config.py）。

读取顺序：默认值 <- backend/.env <- 进程环境变量（前缀 MNR_）。
路径类默认值锚定项目根目录；相对值也按项目根目录解析，与启动目录无关。
"""

from __future__ import annotations

from pathlib import Path
from datetime import datetime
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/app/core/config.py -> parents[0]=core, [1]=app, [2]=backend
BASE_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BASE_DIR.parent

#: M8.1 运行模式（脚本显式注入；backend 只做解析与校验，绝不自动探测/切换）
PROVIDER_MODES = frozenset({"mock", "cloud", "moomoo"})
ALERT_MODES = frozenset({"off", "shadow", "live"})
#: 新闻补充源可选值
NEWS_SUPPLEMENT_PROVIDERS = frozenset({"disabled", "finnhub"})
#: 模式推导用的 provider 名称集合（未知名称交由各 factory 报错）
_OPEN_D_PROVIDERS = frozenset({"moomoo"})
_CLOUD_PROVIDERS = frozenset({"alpaca", "finnhub"})


class Settings(BaseSettings):
    """应用设置。环境变量前缀 MNR_（示例：MNR_LOG_LEVEL=DEBUG）。"""

    model_config = SettingsConfigDict(
        env_prefix="MNR_",
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: str = "development"
    app_name: str = "market-news-radar"
    app_version: str = "0.12.0"
    api_prefix: str = "/api"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"
    log_dir: Path = PROJECT_ROOT / "logs"
    # --- M6：日志轮转（标准库 RotatingFileHandler；默认 2 MiB × 3 个备份，UTF-8） ---
    log_max_bytes: int = 2 * 1024 * 1024
    log_backup_count: int = 3
    database_path: Path = PROJECT_ROOT / "data" / "market.db"
    editorial_preview_enabled: bool = False
    editorial_cache_ttl_seconds: int = 30
    config_dir: Path = PROJECT_ROOT / "config"
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://127.0.0.1:3000", "http://localhost:3000"]
    )

    # --- M1: 行情 provider（Phase 1） ---
    # 可选: mock | moomoo。默认 mock：完全离线、可重复，不依赖 OpenD/网络/行情权限。
    quote_provider: str = "mock"
    # Mock provider 场景：default（小幅确定性波动）/ up100to103（脚本）/ quiet
    mock_scenario: str = "default"
    # Mock provider 每个 step 的真实间隔（秒），仅用于让 UI 变化可见
    mock_step_seconds: float = 0.5
    # 真实 Moomoo OpenD 适配器参数（仅在 quote_provider=moomoo 时使用）
    moomoo_host: str = "127.0.0.1"
    moomoo_port: int = 11111
    # WS 慢客户端队列上限与溢出策略（drop_oldest | drop_new）
    ws_queue_size: int = 256
    ws_drop_policy: str = "drop_oldest"

    # --- M2: 新闻 provider（Phase 3–5） ---
    # mock | moomoo（默认 mock，完全离线；moomoo 需 OpenD + 新闻权限）
    news_provider: str = "mock"
    # mock | wallstreetcn | disabled（默认 mock；wallstreetcn 需公网可访问固定 live 页）
    flash_news_provider: str = "mock"
    # Moomoo 新闻搜索场景（mock news provider 使用）：direct/indirect/macro/trading/empty/dup
    mock_news_scenario: str = "direct"
    # 真实 WallstreetCN 探活仅用于可选 smoke（非交付依赖）
    wallstreetcn_public_url: str = "https://wallstreetcn.com/live"

    # --- M7：Incident 聚合窗口（同 ticker、同方向、连续触发） ---
    # 单位分钟，必须 > 0；超过窗口即关闭旧 Incident 并新建
    incident_timeout_minutes: float = 30.0

    # --- M8.1：无 OpenD 数据源（Alpaca / Finnhub） ---
    # 运行模式：mock | cloud | moomoo。留空时由 provider 名称**纯函数推导**（不探测网络/OpenD）。
    provider_mode: str | None = None
    # 新闻补充源：disabled | finnhub（主源仍是 news_provider）
    news_supplement_provider: str = "disabled"
    # 凭证只从环境变量/.env 读取；绝不写入日志、状态或数据库
    alpaca_api_key_id: str | None = None
    alpaca_api_secret_key: str | None = None
    finnhub_api_key: str | None = None
    # 官方基址（可被显式配置覆盖，仅用于离线 stub smoke；不做任何自动探测/切换）
    alpaca_base_url: str = "https://data.alpaca.markets"
    finnhub_base_url: str = "https://api.finnhub.io/api/v1"
    moomoo_news_enabled: bool = False
    sec_edgar_enabled: bool = False
    sec_contact_email: str | None = None

    # --- M9：新闻标题中文翻译（可选 DeepL；缺凭证时保留原文且不阻塞新闻） ---
    deepl_api_key: str | None = None
    # 留空时根据 Free key 的 :fx 后缀选择官方 Free/Pro endpoint。
    deepl_base_url: str | None = None

    # --- TG-R1：Telegram-first headless 通知（默认完全关闭） ---
    alert_mode: Literal["off", "shadow", "live"] = "off"
    news_recap_guard_enabled: bool = False
    news_acquisition_guard_enabled: bool = False
    news_event_evidence_enabled: bool = False
    notification_recovery_cutoff_utc: datetime | None = None
    alert_state_path: Path = PROJECT_ROOT / "data" / "alert-state.sqlite"
    collector_state_path: Path | None = None
    alert_scan_interval_seconds: float = 15.0
    display_timezone: str = "America/Los_Angeles"
    telegram_send_enabled: bool = False
    # 0 is fail-closed; None (env: unlimited) removes only the daily alert quota.
    telegram_market_daily_limit: int | None = 0
    daily_digest_enabled: bool = False
    daily_digest_send_enabled: bool = False
    daily_digest_hour: int = Field(default=18, ge=0, le=23)
    daily_digest_timezone: str = "America/Tijuana"
    daily_digest_startup_delay_seconds: float = Field(default=60, ge=0, le=600)
    daily_digest_output_dir: Path = PROJECT_ROOT / ".run" / "daily-digest"
    daily_digest_cache_path: Path | None = None
    daily_digest_exclusions_path: Path | None = None
    daily_digest_control_path: Path | None = None
    telegram_market_mute_tickers: list[str] = Field(default_factory=list)
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    telegram_message_thread_id: int | None = None
    ai_evaluation_enabled: bool = False
    ai_provider: str | None = None
    ai_api_key: SecretStr | None = None
    ai_base_url: str | None = None
    # Legacy alias retained for existing local configuration; new code prefers
    # AI_EVALUATION_ENABLED and still requires an injected provider adapter.
    ai_enabled: bool = False
    ai_model: str | None = None
    ai_timeout_seconds: float = 8.0
    ai_max_concurrency: int = 1
    ai_daily_call_limit: int = 0
    ai_daily_token_limit: int = 0

    # --- V3：Jev 只读旁路评估（默认 off；正常启动和 CI 不产生调用） ---
    jev_mode: Literal["off", "shadow"] = "off"
    jev_external_eval_allowed: bool = False
    jev_api_key: SecretStr | None = None
    jev_model: str = "jev-1.13.0"
    jev_sample_limit: int = 60
    jev_http_attempt_limit: int = 120
    jev_question_limit: int = 240
    jev_concurrency: int = 2
    jev_timeout_seconds: float = 8.0
    jev_retry_limit: int = 1
    jev_shadow_report_path: Path = PROJECT_ROOT / ".run" / "editorial-jev" / "latest-report.json"

    @field_validator("provider_mode", mode="after")
    @classmethod
    def _normalize_provider_mode(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = str(value).strip().lower()
        if not text:
            return None
        if text not in PROVIDER_MODES:
            raise ValueError(
                f"provider_mode 非法：{value}（可选 {'|'.join(sorted(PROVIDER_MODES))}）"
            )
        return text

    @field_validator("news_supplement_provider", mode="after")
    @classmethod
    def _normalize_supplement(cls, value: str) -> str:
        text = str(value or "disabled").strip().lower()
        if text not in NEWS_SUPPLEMENT_PROVIDERS:
            raise ValueError(
                "news_supplement_provider 非法："
                f"{value}（可选 {'|'.join(sorted(NEWS_SUPPLEMENT_PROVIDERS))}）"
            )
        return text

    @field_validator("telegram_message_thread_id", mode="after")
    @classmethod
    def _positive_thread_id(cls, value: int | None) -> int | None:
        if value is not None and value <= 0:
            raise ValueError("telegram_message_thread_id 必须为正整数")
        return value

    @field_validator("alert_scan_interval_seconds", "ai_timeout_seconds", mode="after")
    @classmethod
    def _positive_alert_seconds(cls, value: float) -> float:
        seconds = float(value)
        if not 0 < seconds <= 3600:
            raise ValueError("通知时间参数必须在 (0, 3600] 秒")
        return seconds

    @field_validator(
        "ai_max_concurrency", "ai_daily_call_limit", "ai_daily_token_limit", mode="after"
    )
    @classmethod
    def _non_negative_ai_limits(cls, value: int) -> int:
        number = int(value)
        if number < 0:
            raise ValueError("AI 并发/预算不得为负数")
        return number

    @field_validator("telegram_market_daily_limit", mode="before")
    @classmethod
    def _unlimited_market_limit(cls, value):
        return None if isinstance(value, str) and value.strip().lower() == "unlimited" else value

    @field_validator("telegram_market_daily_limit", mode="after")
    @classmethod
    def _non_negative_market_limit(cls, value: int | None) -> int | None:
        if value is None:
            return None
        number = int(value)
        if number < 0:
            raise ValueError("telegram_market_daily_limit 不得为负数")
        return number

    @field_validator("telegram_market_mute_tickers", mode="after")
    @classmethod
    def _normalize_market_mutes(cls, value: list[str]) -> list[str]:
        return sorted({str(item).strip().upper() for item in value if str(item).strip()})

    @field_validator("incident_timeout_minutes", mode="after")
    @classmethod
    def _bound_incident_timeout(cls, value: float) -> float:
        minutes = float(value)
        if minutes <= 0:
            raise ValueError("incident_timeout_minutes 必须大于 0")
        if minutes > 24 * 60:
            raise ValueError("incident_timeout_minutes 不得大于 1440（24 小时）")
        return minutes

    @field_validator("editorial_cache_ttl_seconds", mode="after")
    @classmethod
    def _bound_editorial_cache_ttl(cls, value: int) -> int:
        seconds = int(value)
        if not 1 <= seconds <= 30:
            raise ValueError("editorial_cache_ttl_seconds 必须在 1..30 秒")
        return seconds

    @field_validator("jev_sample_limit", mode="after")
    @classmethod
    def _bound_jev_samples(cls, value: int) -> int:
        count = int(value)
        if not 1 <= count <= 60:
            raise ValueError("jev_sample_limit 必须在 1..60")
        return count

    @field_validator("jev_http_attempt_limit", mode="after")
    @classmethod
    def _bound_jev_attempts(cls, value: int) -> int:
        count = int(value)
        if not 1 <= count <= 120:
            raise ValueError("jev_http_attempt_limit 必须在 1..120")
        return count

    @field_validator("jev_question_limit", mode="after")
    @classmethod
    def _bound_jev_questions(cls, value: int) -> int:
        count = int(value)
        if not 1 <= count <= 240:
            raise ValueError("jev_question_limit 必须在 1..240")
        return count

    @field_validator("jev_concurrency", mode="after")
    @classmethod
    def _bound_jev_concurrency(cls, value: int) -> int:
        count = int(value)
        if not 1 <= count <= 2:
            raise ValueError("jev_concurrency 必须在 1..2")
        return count

    @field_validator("jev_timeout_seconds", mode="after")
    @classmethod
    def _bound_jev_timeout(cls, value: float) -> float:
        seconds = float(value)
        if not 1 <= seconds <= 8:
            raise ValueError("jev_timeout_seconds 必须在 1..8 秒")
        return seconds

    @field_validator("jev_retry_limit", mode="after")
    @classmethod
    def _bound_jev_retries(cls, value: int) -> int:
        count = int(value)
        if not 0 <= count <= 1:
            raise ValueError("jev_retry_limit 必须在 0..1")
        return count

    @field_validator(
        "log_dir",
        "database_path",
        "config_dir",
        "jev_shadow_report_path",
        "alert_state_path",
        "collector_state_path",
        "daily_digest_output_dir",
        "daily_digest_cache_path",
        "daily_digest_exclusions_path",
        "daily_digest_control_path",
        mode="after",
    )
    @classmethod
    def _resolve_relative_paths(cls, value: Path | None) -> Path | None:
        if value is None:
            return None
        return value if value.is_absolute() else (PROJECT_ROOT / value).resolve()

    @field_validator("daily_digest_timezone", mode="after")
    @classmethod
    def _digest_timezone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo
        ZoneInfo(value)
        return value

    @field_validator("log_max_bytes", mode="after")
    @classmethod
    def _bound_log_max_bytes(cls, value: int) -> int:
        """轮转阈值必须有界：太小会疯狂轮转，太大失去意义。"""
        size = int(value)
        if size < 64 * 1024:
            raise ValueError("log_max_bytes 不得小于 65536（64 KiB）")
        if size > 64 * 1024 * 1024:
            raise ValueError("log_max_bytes 不得大于 67108864（64 MiB）")
        return size

    @field_validator("log_backup_count", mode="after")
    @classmethod
    def _bound_log_backup_count(cls, value: int) -> int:
        count = int(value)
        if count < 1:
            raise ValueError("log_backup_count 不得小于 1")
        if count > 20:
            raise ValueError("log_backup_count 不得大于 20")
        return count


class WatchlistConfig(BaseModel):
    """config/watchlist.yaml（计划书 §7）。"""

    model_config = ConfigDict(extra="allow")

    version: int = 1
    groups: dict[str, list[str]] = Field(default_factory=dict)
    group_labels: dict[str, str] = Field(default_factory=dict)
    symbol_details: dict[str, dict[str, Any]] = Field(default_factory=dict)

    def all_symbols(self) -> list[str]:
        seen: list[str] = []
        for symbols in self.groups.values():
            for symbol in symbols:
                if symbol not in seen:
                    seen.append(symbol)
        return seen


class IntradayWindow(BaseModel):
    """一个日内快速异动时间窗阈值。"""

    minutes: int
    percent: float


class DetectionConfig(BaseModel):
    """config/detection.yaml（计划书 §8/§9）。所有阈值只在配置中出现。"""

    model_config = ConfigDict(extra="allow")

    version: int = 1
    daily_change_percent: float = 0.0
    cooldown_minutes: float = 15.0
    intraday_windows: list[IntradayWindow] = Field(default_factory=list)
    gap_percent: float = 0.0
    volume_spike_multiplier: float = 0.0
    dynamic_thresholds: dict[str, Any] = Field(default_factory=dict)


class RelationsConfig(BaseModel):
    """config/relations.yaml（计划书 §15）。"""

    model_config = ConfigDict(extra="allow")

    version: int = 1
    sectors: dict[str, dict[str, Any]] = Field(default_factory=dict)
    peers: dict[str, list[str]] = Field(default_factory=dict)

    def sector_symbols(self, sector: str) -> list[str]:
        entry = self.sectors.get(sector, {})
        return list(entry.get("symbols", []) if isinstance(entry, dict) else [])

    def sector_keywords(self, sector: str) -> list[str]:
        entry = self.sectors.get(sector, {})
        return list(entry.get("keywords", []) if isinstance(entry, dict) else [])


class NewsConfig(BaseModel):
    """config/news.yaml（Phase 3–5，M8.1 additive）。所有阈值只来自配置。"""

    model_config = ConfigDict(extra="allow")

    version: int = 1
    lookback_minutes: int = 120
    cache_ttl_seconds: int = 300
    dedup_similarity: float = 0.82
    provider_timeout_seconds: float = 8.0
    response_max_bytes: int = 2_000_000
    search_limit: int = 20
    max_relation_queries: int = 3
    max_evidence_items: int = 5
    investigation_queue_size: int = 100
    moomoo_requests_per_window: int = 10
    moomoo_window_seconds: float = 30.0
    moomoo_symbols_per_round: int = 4
    moomoo_max_items_per_query: int = 100
    sec_symbols_per_round: int = 8
    sec_max_items_per_symbol: int = 30
    wallstreetcn_public_url: str = "https://wallstreetcn.com/live"
    #: 新浪财经滚动条数（该源带正文，用于补 moomoo 只有标题的缺口）
    sina_max_items: int = 40

    # --- M8.1：无 OpenD 自选股新闻同步（全部可配置，默认保守） ---
    watchlist_sync_enabled: bool = True
    news_coverage_window_hours: int = 24
    recovery_max_lookback_days: int = 7
    # 主源（Alpaca）查询窗口与分页上界
    alpaca_lookback_minutes: int = 360
    sync_overlap_minutes: int = 10
    alpaca_page_limit: int = 50
    alpaca_max_pages: int = 2
    alpaca_symbols_per_request: int = 20
    # 周期（秒）：常规 / 盘前盘后 / 休市；无可靠交易日历时回退到常规档（见 API_LIMITATIONS.md）
    alpaca_interval_seconds: float = 120.0
    alpaca_prepost_interval_seconds: float = 300.0
    alpaca_closed_interval_seconds: float = 900.0
    alpaca_requests_per_window: int = 30
    alpaca_window_seconds: float = 60.0
    # 补充源（Finnhub）
    finnhub_news_lookback_days: int = 2
    finnhub_symbols_per_round: int = 2
    finnhub_max_items_per_symbol: int = 20
    finnhub_news_interval_seconds: float = 300.0
    finnhub_news_prepost_interval_seconds: float = 600.0
    finnhub_news_closed_interval_seconds: float = 1800.0
    finnhub_requests_per_window: int = 30
    finnhub_window_seconds: float = 60.0
    # Finnhub 行情轮询（REST → async stream）
    finnhub_quote_poll_seconds: float = 30.0
    finnhub_quote_requests_per_window: int = 30
    finnhub_quote_window_seconds: float = 60.0
    # 优先刷新与退避
    priority_cooldown_seconds: float = 60.0
    retry_base_seconds: float = 60.0
    retry_max_seconds: float = 900.0
    jitter_ratio: float = 0.2
    # stale 判定 = 该 provider 周期 × 该倍数
    stale_after_multiplier: float = 3.0

    @field_validator(
        "alpaca_lookback_minutes",
        "alpaca_page_limit",
        "alpaca_max_pages",
        "alpaca_symbols_per_request",
        "finnhub_news_lookback_days",
        "finnhub_symbols_per_round",
        "finnhub_max_items_per_symbol",
        "moomoo_symbols_per_round",
        "moomoo_max_items_per_query",
        "sec_symbols_per_round",
        "sec_max_items_per_symbol",
        "news_coverage_window_hours",
        "recovery_max_lookback_days",
        "alpaca_requests_per_window",
        "finnhub_requests_per_window",
        "finnhub_quote_requests_per_window",
        "investigation_queue_size",
        "search_limit",
        "max_relation_queries",
        "max_evidence_items",
        mode="after",
    )
    @classmethod
    def _positive_ints(cls, value: int) -> int:
        number = int(value)
        if number < 1:
            raise ValueError("该配置必须 >= 1")
        return number

    @field_validator(
        "alpaca_interval_seconds",
        "alpaca_prepost_interval_seconds",
        "alpaca_closed_interval_seconds",
        "finnhub_news_interval_seconds",
        "finnhub_news_prepost_interval_seconds",
        "finnhub_news_closed_interval_seconds",
        "finnhub_quote_poll_seconds",
        "priority_cooldown_seconds",
        "retry_base_seconds",
        "retry_max_seconds",
        "alpaca_window_seconds",
        "finnhub_window_seconds",
        "finnhub_quote_window_seconds",
        "stale_after_multiplier",
        "jitter_ratio",
        mode="after",
    )
    @classmethod
    def _positive_floats(cls, value: float) -> float:
        number = float(value)
        if number <= 0:
            raise ValueError("该配置必须 > 0")
        return number

    @field_validator("jitter_ratio", mode="after")
    @classmethod
    def _bounded_jitter(cls, value: float) -> float:
        ratio = float(value)
        if ratio > 1.0:
            raise ValueError("jitter_ratio 必须在 (0, 1] 之间")
        return ratio


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"配置文件不存在: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"配置文件根节点必须是映射: {path.name}")
    return data


def load_watchlist(config_dir: Path) -> WatchlistConfig:
    return WatchlistConfig.model_validate(_read_yaml(config_dir / "watchlist.yaml"))


def load_relations(config_dir: Path) -> RelationsConfig:
    return RelationsConfig.model_validate(_read_yaml(config_dir / "relations.yaml"))


def load_detection(config_dir: Path) -> DetectionConfig:
    return DetectionConfig.model_validate(_read_yaml(config_dir / "detection.yaml"))


def load_news(config_dir: Path) -> NewsConfig:
    return NewsConfig.model_validate(_read_yaml(config_dir / "news.yaml"))


def load_configs(
    config_dir: Path,
) -> tuple[WatchlistConfig, RelationsConfig, DetectionConfig, NewsConfig]:
    """一次读取 YAML 配置，供启动与测试复用。"""
    return (
        load_watchlist(config_dir),
        load_relations(config_dir),
        load_detection(config_dir),
        load_news(config_dir),
    )


# ---------- M8.1：运行模式解析（纯函数，可测试；不做任何网络/OpenD 探测） ----------


def provider_names(settings: Settings) -> dict[str, str]:
    """当前配置里四个 provider 槽位的名称（小写）。"""
    return {
        "quote": str(settings.quote_provider or "mock").strip().lower(),
        "news": str(settings.news_provider or "mock").strip().lower(),
        "news_supplement": str(
            settings.news_supplement_provider or "disabled"
        ).strip().lower(),
        "flash": str(settings.flash_news_provider or "mock").strip().lower(),
    }


def resolve_provider_mode(settings: Settings) -> str:
    """解析唯一运行模式：显式 `provider_mode` 优先，否则由 provider 名称确定性推导。

    - 任一是 `moomoo` → `moomoo`（显式 OpenD 意图优先）；
    - 任一是 `alpaca`/`finnhub` → `cloud`；
    - 其余 → `mock`。
    """
    explicit = settings.provider_mode
    if explicit:
        text = str(explicit).strip().lower()
        if text in PROVIDER_MODES:
            return text
        raise ValueError(
            f"provider_mode 非法：{explicit}（可选 {'|'.join(sorted(PROVIDER_MODES))}）"
        )
    names = set(provider_names(settings).values())
    if names & _OPEN_D_PROVIDERS:
        return "moomoo"
    if names & _CLOUD_PROVIDERS:
        return "cloud"
    return "mock"


def credentials_present(settings: Settings) -> dict[str, bool]:
    """各 provider 的凭证是否齐备（只返回布尔值，不返回任何凭证内容）。"""
    return {
        "alpaca": bool(
            (settings.alpaca_api_key_id or "").strip()
            and (settings.alpaca_api_secret_key or "").strip()
        ),
        "finnhub": bool((settings.finnhub_api_key or "").strip()),
        # 不需要凭证的 provider 恒为已配置；Moomoo 的可用性由连接状态表达
        "mock": True,
        "wallstreetcn": True,
        "moomoo": True,
    }
