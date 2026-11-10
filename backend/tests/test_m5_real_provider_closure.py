"""M5 现实 provider 收口定向回归（v0.4.1）。

覆盖任务包“必须新增的回归”1–9：
1. NY 时间秒精度/`T` 形式/1–6 位小数秒 + DST 由 zoneinfo 决定；
2. `2026-09-10 11:17:47.670` 精确转 `2026-09-10T15:17:47.670000+00:00`；
3. 缺日期/坏格式返回 None，不猜；
4. Search News 完整时间正例仍生成 NewsItem；
5. 原始空结果返回空列表，不报错；
6. 原始非空且全部为 `9/10` 类 date-only → 零 NewsItem + degraded + 稳定原因码；
7. 混合好/坏行保留可靠行，不因单行击穿批次；
8. mock/moomoo 三组 provider 映射无静默 fallback（backend 工厂 + 环境变量契约）；
9. 真实 search/flash 初始化失败时 health/页面不崩溃，状态准确。

只使用脱敏 fixture / fake SDK，不连接 OpenD，不读取真实行情、新闻、账号或凭证。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, load_news, load_relations, load_watchlist
from app.core.time import parse_ny_naive
from app.db.database import init_db, list_news_items
from app.models.event import MoveEvent
from app.models.news import parse_moomoo_publish_time
from app.providers.moomoo_news import MoomooNewsProvider
from app.providers.news_base import (
    REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION,
    NewsProviderDegraded,
    NewsProviderError,
)
from app.providers.news_factory import build_flash_provider, build_search_provider
from app.providers.mock_news import MockFlashNewsProvider, MockNewsProvider
from app.providers.wallstreetcn import WallstreetCNProvider
from app.providers.moomoo import _normalize_row as normalize_quote_row
from app.services.hub import WsHub
from app.services.news_investigator import InvestigationService
from app.services.news_limiter import SearchGateway

NOW = datetime(2026, 9, 10, 15, 20, 0, tzinfo=timezone.utc)


# ---------- 1–3：NY 时间解析（秒精度 / T 形式 / 小数秒 / 不猜） ----------


def test_parse_ny_naive_second_precision_and_t_form() -> None:
    assert parse_ny_naive("2026-09-10 11:17:47").isoformat() == "2026-09-10T15:17:47+00:00"
    assert parse_ny_naive("2026-09-10T11:17:47").isoformat() == "2026-09-10T15:17:47+00:00"
    assert parse_ny_naive("  2026-09-10 11:17:47  ").isoformat() == "2026-09-10T15:17:47+00:00"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2026-09-10 11:17:47.6", "2026-09-10T15:17:47.600000+00:00"),
        ("2026-09-10 11:17:47.67", "2026-09-10T15:17:47.670000+00:00"),
        ("2026-09-10 11:17:47.670", "2026-09-10T15:17:47.670000+00:00"),
        ("2026-09-10 11:17:47.6701", "2026-09-10T15:17:47.670100+00:00"),
        ("2026-09-10 11:17:47.670123", "2026-09-10T15:17:47.670123+00:00"),
        ("2026-09-10T11:17:47.670", "2026-09-10T15:17:47.670000+00:00"),
    ],
)
def test_parse_ny_naive_fractional_seconds_1_to_6(raw: str, expected: str) -> None:
    parsed = parse_ny_naive(raw)
    assert parsed is not None
    assert parsed.isoformat() == expected


def test_parse_ny_naive_exact_millisecond_example_from_real_sdk() -> None:
    """PM 真实环境证据：来源时间 `2026-09-10 11:17:47.670`（America/New_York）。"""
    parsed = parse_ny_naive("2026-09-10 11:17:47.670")
    assert parsed is not None
    assert parsed.isoformat() == "2026-09-10T15:17:47.670000+00:00"
    assert parsed.microsecond == 670000
    assert parsed.tzinfo is not None and parsed.utcoffset().total_seconds() == 0


def test_parse_ny_naive_dst_from_zoneinfo() -> None:
    # 2026-03-08 美国东部进入夏令时：02:00 EST -> 03:00 EDT
    assert parse_ny_naive("2026-03-08 01:30:00").isoformat() == "2026-03-08T06:30:00+00:00"
    assert parse_ny_naive("2026-03-08 03:30:00").isoformat() == "2026-03-08T07:30:00+00:00"
    # 2026-11-01 回退到冬令时：01:30 属于重复时刻，zoneinfo fold=0 → EDT
    assert parse_ny_naive("2026-11-01 01:30:00").isoformat() == "2026-11-01T05:30:00+00:00"
    # 12 月为 EST（UTC-5）
    assert parse_ny_naive("2026-12-01 09:00:00").isoformat() == "2026-12-01T14:00:00+00:00"


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "   ",
        "9/10",                  # date-only：不得猜年份或时刻
        "09/10",
        "2026-09-10",            # 只有日期
        "11:17:47",              # 只有时刻
        "2026-09-10 11:17",      # 缺秒
        "not-a-time",
        "2026-13-40 25:61:61",
    ],
)
def test_parse_ny_naive_never_guesses(raw) -> None:
    assert parse_ny_naive(raw) is None


def test_quote_row_with_millisecond_source_time_gets_utc() -> None:
    """真实行情带毫秒的来源时间必须得到 UTC（M5 修复点）。"""
    row = {
        "code": "US.NVDA",
        "last_price": "149.53",
        "prev_close_price": "149.50",
        "update_time": "2026-09-10 11:17:47.670",
    }
    quote = normalize_quote_row(row, observed=NOW)
    assert quote is not None
    assert quote.source_time_raw == "2026-09-10 11:17:47.670"
    assert quote.source_time_utc is not None
    assert quote.source_time_utc.isoformat() == "2026-09-10T15:17:47.670000+00:00"
    # SDK 无可靠 session 字段时仍为 UNKNOWN，不按时钟猜时段
    assert quote.market_session == "UNKNOWN"


# ---------- 4–7：Moomoo Search News 行级时间精度 ----------

_GOOD_ROW = {
    "title": "NVDA beats earnings estimates",
    "source": "Reuters",
    "news_sub_type": "EARNINGS",
    "publish_time": "2026-09-10 09:31:00",
    "related_securities": "US.NVDA",
    "url": "https://example.invalid/nvda",
}
_DATE_ONLY_ROWS = [
    {"title": "Company update A", "source": "Moomoo", "publish_time": "9/10"},
    {"title": "Company update B", "source": "Moomoo", "publish_time": "9/10"},
]


class _FakeSearchCtx:
    """最小 fake：只实现 get_search_news/close，不触网、不连 OpenD。"""

    def __init__(self, rows, ret: int = 0) -> None:
        self.rows = rows
        self.ret = ret
        self.calls: list[tuple] = []
        self.closed = False

    def get_search_news(self, keyword, max_count=10, news_sub_type="ALL"):
        self.calls.append((keyword, max_count, news_sub_type))
        return self.ret, self.rows

    def close(self) -> None:
        self.closed = True


def _provider_with(rows, ret: int = 0) -> tuple[MoomooNewsProvider, _FakeSearchCtx]:
    provider = MoomooNewsProvider(host="127.0.0.1", port=11111)
    ctx = _FakeSearchCtx(rows, ret=ret)
    provider._ctx = ctx  # 直接注入 fake context，避免 connect() 触碰真实 OpenD
    return provider, ctx


def test_search_news_full_timestamp_row_still_becomes_news_item() -> None:
    async def scenario() -> None:
        provider, _ = _provider_with([_GOOD_ROW])
        items = await provider.search("NVDA", limit=10)
        assert len(items) == 1
        assert items[0].provider == "moomoo"
        assert items[0].published_at_utc.isoformat() == "2026-09-10T13:31:00+00:00"
        assert items[0].source_time_raw == "2026-09-10 09:31:00"

    asyncio.run(scenario())


def test_search_news_raw_empty_is_plain_empty_result() -> None:
    async def scenario() -> None:
        provider, _ = _provider_with([])
        assert await provider.search("NVDA", limit=10) == []
        # 真·空结果不得被当成 provider 故障
        assert parse_moomoo_publish_time(None) is None

    asyncio.run(scenario())


def test_search_news_all_date_only_rows_degrade_explicitly() -> None:
    async def scenario() -> None:
        provider, _ = _provider_with(_DATE_ONLY_ROWS)
        with pytest.raises(NewsProviderDegraded) as excinfo:
            await provider.search("NVDA", limit=10)
        exc = excinfo.value
        assert isinstance(exc, NewsProviderError)  # 既有 except 分支仍能兜住
        assert exc.reason_code == REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION
        assert REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION in str(exc)
        assert "2/2" in str(exc)  # 稳定、可测试的计数
        # 不泄露标题等原始内容
        assert "Company update" not in str(exc)

    asyncio.run(scenario())


def test_search_news_mixed_rows_keep_reliable_rows() -> None:
    async def scenario() -> None:
        provider, _ = _provider_with([_DATE_ONLY_ROWS[0], _GOOD_ROW])
        items = await provider.search("NVDA", limit=10)
        assert len(items) == 1
        assert items[0].title == "NVDA beats earnings estimates"

    asyncio.run(scenario())


def test_date_only_row_never_becomes_news_item_or_db_row(tmp_path) -> None:
    """date-only 不得进入 NewsItem / 数据库（模型层防线）。"""
    from app.models.news import news_item_from_moomoo_row

    assert news_item_from_moomoo_row(_DATE_ONLY_ROWS[0], fetched_at_utc=NOW) is None
    db = tmp_path / "date-only.db"
    init_db(db)
    assert list_news_items(db) == []


# ---------- 6（服务层）：degraded 状态、零证据、页面可见 ----------


class _DegradedSearch(MockNewsProvider):
    name = "moomoo"

    async def search(self, query: str, limit: int = 10):
        raise NewsProviderDegraded(
            f"{REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION}: 2/2 行 publish_time 精度不足"
        )


class _FailingSearch(MockNewsProvider):
    name = "moomoo"

    async def search(self, query: str, limit: int = 10):
        raise NewsProviderError("simulated search outage")


def _move() -> MoveEvent:
    return MoveEvent(
        id="move-LITE",
        symbol="LITE",
        detected_at_utc=NOW,
        price=103.0,
        direction="UP",
        move_type="RAPID",
        change_5m_pct=3.0,
        triggered_rules=["rapid_5m_up"],
        created_at_utc=NOW,
    )


def _service(tmp_path: Path, search, flash=None) -> InvestigationService:
    settings = Settings()
    news_cfg = load_news(settings.config_dir)
    db = tmp_path / "svc.db"
    init_db(db)
    flash = flash if flash is not None else MockFlashNewsProvider(scenario="empty", now=lambda: NOW)
    return InvestigationService(
        news_config=news_cfg,
        watchlist=load_watchlist(settings.config_dir),
        relations=load_relations(settings.config_dir),
        search_provider=search,
        flash_provider=flash,
        gateway=SearchGateway(search_fn=search.search, limiter=None, cache_ttl_seconds=300.0),
        hub=WsHub(queue_size=8, drop_policy="drop_oldest"),
        db_path=db,
        clock=lambda: NOW,
    )


def test_degraded_search_status_is_not_connected_and_persists_no_evidence(tmp_path) -> None:
    async def scenario() -> None:
        service = _service(tmp_path, _DegradedSearch(scenario="direct", now=lambda: NOW))
        await service.start()
        result = await service.ensure_for_move(_move(), broadcast=False)
        status = result["provider_statuses"]["search"]
        assert status["state"] == "degraded"
        assert REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION in (status["last_error"] or "")
        # 零证据：不写 NewsItem，不伪造催化
        assert list_news_items(tmp_path / "svc.db") == []
        assert result["market_event"]["catalyst_type"] == "UNKNOWN"
        assert result["market_event"]["evidence"] == []
        # 页面读到的 /api/news-provider-status 基线同样不得回退成 connected
        assert service.base_provider_statuses()["search"]["state"] == "degraded"
        await service.stop()

    asyncio.run(scenario())


def test_genuinely_empty_search_stays_ok(tmp_path) -> None:
    """真·空结果是合法结果，不得误报故障/降级。"""
    async def scenario() -> None:
        service = _service(tmp_path, MockNewsProvider(scenario="empty", now=lambda: NOW))
        await service.start()
        result = await service.ensure_for_move(_move(), broadcast=False)
        assert result["provider_statuses"]["search"]["state"] == "ok"
        assert service.base_provider_statuses()["search"]["state"] == "ok"
        await service.stop()

    asyncio.run(scenario())


def test_search_outage_stays_unavailable_not_degraded(tmp_path) -> None:
    async def scenario() -> None:
        service = _service(tmp_path, _FailingSearch(scenario="direct", now=lambda: NOW))
        await service.start()
        result = await service.ensure_for_move(_move(), broadcast=False)
        status = result["provider_statuses"]["search"]
        assert status["state"] == "unavailable"
        assert "simulated search outage" in (status["last_error"] or "")
        await service.stop()

    asyncio.run(scenario())


# ---------- 8：三 provider 映射（backend 工厂 + 环境变量契约，无静默 fallback） ----------


@pytest.mark.parametrize(
    "quote,news,flash",
    [
        ("mock", "mock", "mock"),
        ("moomoo", "moomoo", "wallstreetcn"),
    ],
)
def test_provider_env_mapping_builds_expected_providers(
    monkeypatch, quote: str, news: str, flash: str
) -> None:
    """启动脚本注入的就是这三组 MNR_* 变量；映射必须一一对应。"""
    monkeypatch.setenv("MNR_QUOTE_PROVIDER", quote)
    monkeypatch.setenv("MNR_NEWS_PROVIDER", news)
    monkeypatch.setenv("MNR_FLASH_NEWS_PROVIDER", flash)
    settings = Settings()
    assert settings.quote_provider == quote
    assert settings.news_provider == news
    assert settings.flash_news_provider == flash

    news_cfg = load_news(settings.config_dir)
    search = build_search_provider(settings)
    flash_provider = build_flash_provider(settings, news_cfg)
    if news == "mock":
        assert isinstance(search, MockNewsProvider)
    else:
        assert isinstance(search, MoomooNewsProvider)
    if flash == "mock":
        assert isinstance(flash_provider, MockFlashNewsProvider)
    else:
        assert isinstance(flash_provider, WallstreetCNProvider)
        # flash 只允许既有固定公开页，不放宽域名
        assert flash_provider.public_url == "https://wallstreetcn.com/live"


def test_moomoo_mode_never_falls_back_to_mock(monkeypatch) -> None:
    monkeypatch.setenv("MNR_QUOTE_PROVIDER", "moomoo")
    monkeypatch.setenv("MNR_NEWS_PROVIDER", "moomoo")
    monkeypatch.setenv("MNR_FLASH_NEWS_PROVIDER", "wallstreetcn")
    settings = Settings()
    news_cfg = load_news(settings.config_dir)
    search = build_search_provider(settings)
    flash_provider = build_flash_provider(settings, news_cfg)
    assert search.name == "moomoo"
    assert flash_provider is not None and flash_provider.name == "wallstreetcn"
    # 真实 provider 与 mock 类型完全不同：不存在“部分真实 + 部分 mock”的静默混合
    assert not isinstance(search, MockNewsProvider)
    assert not isinstance(flash_provider, MockFlashNewsProvider)


def test_unknown_provider_value_raises_instead_of_silent_mock(monkeypatch) -> None:
    monkeypatch.setenv("MNR_NEWS_PROVIDER", "bogus")
    settings = Settings()
    with pytest.raises(ValueError):
        build_search_provider(settings)
    monkeypatch.setenv("MNR_NEWS_PROVIDER", "mock")
    monkeypatch.setenv("MNR_FLASH_NEWS_PROVIDER", "bogus")
    settings = Settings()
    with pytest.raises(ValueError):
        build_flash_provider(settings, load_news(settings.config_dir))


# ---------- 9：真实源初始化失败时 health/页面不崩溃、状态准确 ----------


class _ConnectFailSearch(MockNewsProvider):
    name = "moomoo"

    async def connect(self) -> None:
        raise NewsProviderError("moomoo news connect 失败: OpenD 未授权（fake）")


class _ConnectHangSearch(MockNewsProvider):
    """模拟“TCP 可达但 SDK 握手不返回”：connect 永久阻塞。"""

    name = "moomoo"

    async def connect(self) -> None:
        await asyncio.sleep(3600)


class _ConnectFailFlash(MockFlashNewsProvider):
    name = "wallstreetcn"

    async def connect(self) -> None:
        raise NewsProviderError("wallstreetcn connect 失败: 网络不可达（fake）")


def test_provider_init_failure_keeps_health_and_reports_unavailable(tmp_path) -> None:
    from app.main import create_app

    app = create_app(
        Settings(database_path=str(tmp_path / "app.db"), log_dir=str(tmp_path / "logs")),
        news_search_provider=_ConnectFailSearch(scenario="direct", now=lambda: NOW),
        flash_news_provider=_ConnectFailFlash(scenario="direct", now=lambda: NOW),
    )
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["version"] == "0.12.0"

        status = client.get("/api/news-provider-status")
        assert status.status_code == 200
        body = status.json()["provider_statuses"]
        assert body["search"]["state"] == "unavailable"
        assert "connect 失败" in (body["search"]["last_error"] or "")
        assert body["flash"]["state"] == "unavailable"
        assert "connect 失败" in (body["flash"]["last_error"] or "")

        # 其余只读 API 与首页数据不受影响
        assert client.get("/api/market-events?limit=5").status_code == 200
        assert client.get("/api/quotes").status_code == 200


def test_hanging_provider_connect_is_bounded_and_degrades(tmp_path) -> None:
    """TCP 可达但握手不返回时：connect 有界结束，状态 unavailable（不换 mock）。

    lifespan 会 await 本 service.start()，因此“有界”就是“应用仍能启动/服务”的保证；
    真实环境中该上界由 DEFAULT_CONNECT_TIMEOUT_SECONDS（20s）给出。
    """
    from app.services.news_investigator import DEFAULT_CONNECT_TIMEOUT_SECONDS

    assert DEFAULT_CONNECT_TIMEOUT_SECONDS > 0
    search = _ConnectHangSearch(scenario="direct", now=lambda: NOW)

    async def scenario() -> None:
        settings = Settings()
        news_cfg = load_news(settings.config_dir)
        db = tmp_path / "hang.db"
        init_db(db)
        service = InvestigationService(
            news_config=news_cfg,
            watchlist=load_watchlist(settings.config_dir),
            relations=load_relations(settings.config_dir),
            search_provider=search,
            flash_provider=MockFlashNewsProvider(scenario="direct", now=lambda: NOW),
            gateway=SearchGateway(search_fn=search.search, limiter=None),
            hub=WsHub(queue_size=8, drop_policy="drop_oldest"),
            db_path=db,
            clock=lambda: NOW,
            connect_timeout_seconds=0.05,
        )
        await asyncio.wait_for(service.start(), timeout=5)
        base = service.base_provider_statuses()
        assert base["search"]["state"] == "unavailable"
        assert "超时" in (base["search"]["last_error"] or "")
        assert base["flash"]["state"] == "ok"  # 另一个 provider 不受牵连
        await service.stop()

    asyncio.run(scenario())
