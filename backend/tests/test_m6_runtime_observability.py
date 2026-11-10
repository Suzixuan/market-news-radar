"""M6 runtime-status / 日志 / 可观测性回归（v0.5.0）。

覆盖任务包“故障与资源回归”1–7：
1. runtime-status 初始 null、收到行情后的时间、调查成功/空/degraded/失败后的字段语义；
2. monotonic uptime 非负并随注入 clock 递增；
3. queue size/capacity/overflow 真实；
4. WebSocket subscribe/unsubscribe、队列溢出与 dropped 计数；
5. app factory 多次构建不重复日志 handler、小阈值下轮转生效、UTF-8 可读；
6. 敏感样例字符串不得出现在三个日志文件中；
7. runtime API 在 quote/news provider 失败时仍 200 且状态诚实。

只使用 mock/fake/fixture，不连接 OpenD、不访问公网。
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.core.logging as logging_mod
from app.core.config import Settings, load_news, load_relations, load_watchlist
from app.core.logging import get_logger, setup_logging
from app.db.database import init_db
from app.models.event import MoveEvent
from app.models.quote import NormalizedQuote
from app.providers.mock import MockQuoteProvider
from app.providers.mock_news import MockFlashNewsProvider, MockNewsProvider
from app.services.hub import WsHub
from app.services.news_investigator import InvestigationService
from app.services.news_limiter import SearchGateway
from app.services.pipeline import QuotePipeline
from app.services.runtime_status import RuntimeStatusTracker, build_runtime_status

NOW = datetime(2026, 9, 10, 16, 0, 0, tzinfo=timezone.utc)


class _StepClock:
    """可注入的 monotonic 假时钟。"""

    def __init__(self, start: float = 100.0) -> None:
        self.value = float(start)

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += float(seconds)


def _quote(symbol: str = "LITE") -> NormalizedQuote:
    return NormalizedQuote(
        symbol=symbol,
        provider_code=f"US.{symbol}",
        provider="mock",
        last_price=103.0,
        prev_close=100.0,
        open_price=100.0,
        high_price=103.0,
        low_price=100.0,
        volume=1000.0,
        turnover=100000.0,
        source_time_raw="2026-09-10 12:00:00",
        source_time_utc=NOW,
        observed_at_utc=NOW,
        market_session="REGULAR",
    )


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


# ---------- 2：monotonic uptime ----------


def test_uptime_non_negative_and_increases_with_injected_clock() -> None:
    clock = _StepClock(1000.0)
    tracker = RuntimeStatusTracker(clock=clock)
    assert tracker.uptime_seconds() == 0.0
    clock.advance(12.5)
    assert tracker.uptime_seconds() == pytest.approx(12.5)
    clock.advance(1.0)
    assert tracker.uptime_seconds() > 12.5
    # 墙钟回拨/时钟倒退也不得为负
    clock.value = 999.0
    assert tracker.uptime_seconds() == 0.0
    tracker.mark_start()
    assert tracker.uptime_seconds() == 0.0


# ---------- 1 / 3：runtime-status 初始 null 与真实字段语义 ----------


def _service(tmp_path: Path, search=None, flash=None, *, queue_size: int = 256) -> InvestigationService:
    settings = Settings()
    news_cfg = load_news(settings.config_dir)
    news_cfg.investigation_queue_size = queue_size
    db = tmp_path / "svc.db"
    init_db(db)
    search = search or MockNewsProvider(scenario="direct", now=lambda: NOW)
    flash = flash or MockFlashNewsProvider(scenario="direct", now=lambda: NOW)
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


def _pipeline(tmp_path: Path, hub: WsHub, *, clock=None) -> QuotePipeline:
    settings = Settings()
    from app.core.config import load_detection

    return QuotePipeline(
        settings=settings,
        provider=MockQuoteProvider(),
        hub=hub,
        watchlist_symbols=["LITE"],
        detection=load_detection(settings.config_dir),
        db_path=tmp_path / "svc.db",
        clock=clock or (lambda: NOW),
    )


def test_runtime_status_initial_nulls_and_boundaries(tmp_path) -> None:
    async def scenario() -> None:
        hub = WsHub(queue_size=16)
        service = _service(tmp_path, queue_size=32)
        await service.start()
        pipeline = _pipeline(tmp_path, hub)
        tracker = RuntimeStatusTracker(clock=_StepClock(500.0))

        body = build_runtime_status(tracker=tracker, pipeline=pipeline, hub=hub, news_service=service)
        assert body["uptime_seconds"] == 0.0
        assert body["quote"]["last_received_at_utc"] is None
        assert body["news"]["last_investigation_started_at_utc"] is None
        assert body["news"]["last_investigation_finished_at_utc"] is None
        assert body["news"]["last_usable_news_at_utc"] is None
        assert body["news"]["last_result_count"] is None
        assert body["news"]["queue_size"] == 0
        assert body["news"]["queue_capacity"] == 32
        assert 0 <= body["news"]["queue_size"] <= body["news"]["queue_capacity"]
        assert body["news"]["overflow_count"] == 0
        assert body["websocket"] == {
            "connected_clients": 0,
            "queue_capacity": 16,
            "dropped_messages": 0,
        }
        assert body["generated_at_utc"].endswith("+00:00")
        await service.stop()

    asyncio.run(scenario())


def test_runtime_status_after_accepted_quote(tmp_path) -> None:
    async def scenario() -> None:
        hub = WsHub(queue_size=16)
        service = _service(tmp_path)
        await service.start()
        pipeline = _pipeline(tmp_path, hub)
        tracker = RuntimeStatusTracker(clock=_StepClock(0.0))
        before = build_runtime_status(tracker=tracker, pipeline=pipeline, hub=hub, news_service=service)
        assert before["quote"]["last_received_at_utc"] is None

        pipeline._ingest(_quote())
        after = build_runtime_status(tracker=tracker, pipeline=pipeline, hub=hub, news_service=service)
        assert after["quote"]["last_received_at_utc"] == "2026-09-10T16:00:00+00:00"
        assert after["quote"]["provider"] == "mock"
        await service.stop()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "scenario,expected_count,expected_usable,expected_state",
    [
        ("direct", 1, True, "ok"),
        ("empty", 0, False, "ok"),
    ],
)
def test_runtime_status_investigation_success_and_empty(
    tmp_path, scenario: str, expected_count: int, expected_usable: bool, expected_state: str
) -> None:
    async def run() -> None:
        hub = WsHub(queue_size=16)
        service = _service(
            tmp_path,
            search=MockNewsProvider(scenario=scenario, now=lambda: NOW),
            flash=MockFlashNewsProvider(scenario=scenario, now=lambda: NOW),
        )
        await service.start()
        pipeline = _pipeline(tmp_path, hub)
        await service.ensure_for_move(_move(), broadcast=False)
        body = build_runtime_status(
            tracker=RuntimeStatusTracker(clock=_StepClock(0.0)),
            pipeline=pipeline,
            hub=hub,
            news_service=service,
        )
        assert body["news"]["last_investigation_started_at_utc"] == "2026-09-10T16:00:00+00:00"
        assert body["news"]["last_investigation_finished_at_utc"] == "2026-09-10T16:00:00+00:00"
        assert body["news"]["last_result_count"] == expected_count
        assert (body["news"]["last_usable_news_at_utc"] is not None) is expected_usable
        assert body["news"]["provider_statuses"]["search"]["state"] == expected_state
        assert body["news"]["queue_size"] == 0
        await service.stop()

    asyncio.run(run())


def test_runtime_status_degraded_does_not_claim_usable_news(tmp_path) -> None:
    from app.providers.news_base import (
        REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION,
        NewsProviderDegraded,
    )

    class _Degraded(MockNewsProvider):
        name = "moomoo"

        async def search(self, query: str, limit: int = 10):
            raise NewsProviderDegraded(
                f"{REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION}: 2/2 行精度不足"
            )

    async def run() -> None:
        hub = WsHub(queue_size=16)
        service = _service(tmp_path, search=_Degraded(scenario="direct", now=lambda: NOW))
        await service.start()
        pipeline = _pipeline(tmp_path, hub)
        await service.ensure_for_move(_move(), broadcast=False)
        body = build_runtime_status(
            tracker=RuntimeStatusTracker(clock=_StepClock(0.0)),
            pipeline=pipeline,
            hub=hub,
            news_service=service,
        )
        news = body["news"]
        assert news["provider_statuses"]["search"]["state"] == "degraded"
        assert news["last_result_count"] == 0
        # degraded 没有可用新闻：不得更新 last_usable_news_at_utc
        assert news["last_usable_news_at_utc"] is None
        assert news["last_investigation_finished_at_utc"] is not None
        await service.stop()

    asyncio.run(run())


def test_runtime_status_after_failed_investigation(tmp_path) -> None:
    class _Boom(MockNewsProvider):
        async def search(self, query: str, limit: int = 10):
            raise RuntimeError("boom-search")

    async def run() -> None:
        hub = WsHub(queue_size=16)
        service = _service(tmp_path, search=_Boom(scenario="direct", now=lambda: NOW))
        await service.start()
        pipeline = _pipeline(tmp_path, hub)
        # 未知异常走 provider 隔离路径：状态 unavailable，但调查仍然完成
        await service.ensure_for_move(_move(), broadcast=False)
        body = build_runtime_status(
            tracker=RuntimeStatusTracker(clock=_StepClock(0.0)),
            pipeline=pipeline,
            hub=hub,
            news_service=service,
        )
        assert body["news"]["provider_statuses"]["search"]["state"] == "unavailable"
        assert body["news"]["last_result_count"] == 0
        assert body["news"]["last_usable_news_at_utc"] is None
        await service.stop()

    asyncio.run(run())


def test_queue_metrics_reflect_real_queue_and_overflow(tmp_path) -> None:
    async def run() -> None:
        hub = WsHub(queue_size=8)
        service = _service(tmp_path, queue_size=1)
        await service.start()
        pipeline = _pipeline(tmp_path, hub)
        # 停掉 worker 消费者，制造真实积压
        service._task.cancel()
        try:
            await service._task
        except (asyncio.CancelledError, Exception):
            pass
        service._task = None
        assert service.enqueue(_move(), priority=10) is True
        moved = _move()
        moved.id = "move-2"
        assert service.enqueue(moved, priority=10) is False  # 队列满 → overflow

        body = build_runtime_status(
            tracker=RuntimeStatusTracker(clock=_StepClock(0.0)),
            pipeline=pipeline,
            hub=hub,
            news_service=service,
        )
        assert body["news"]["queue_capacity"] == 1
        assert body["news"]["queue_size"] == 1
        assert body["news"]["overflow_count"] == 1
        assert 0 <= body["news"]["queue_size"] <= body["news"]["queue_capacity"]
        await service.stop()

    asyncio.run(run())


# ---------- 4：WebSocket 客户端与丢弃计数 ----------


def test_hub_dropped_counter_and_client_lifecycle() -> None:
    async def run() -> None:
        hub = WsHub(queue_size=2, drop_policy="drop_oldest")

        class _Ws:
            def __init__(self) -> None:
                self.sent: list[str] = []

            async def send_text(self, text: str) -> None:
                self.sent.append(text)

        ws = _Ws()
        token = await hub.subscribe(ws)
        assert hub.client_count == 1
        assert hub.queue_capacity == 2
        assert hub.dropped_messages == 0

        # 填满队列后继续投递：drop_oldest 会计入丢弃
        assert hub.enqueue(token, {"type": "quote", "data": {"n": 1}}) is True
        assert hub.enqueue(token, {"type": "quote", "data": {"n": 2}}) is True
        assert hub.enqueue(token, {"type": "quote", "data": {"n": 3}}) is True
        assert hub.dropped_messages == 1
        assert hub.enqueue(token, {"type": "quote", "data": {"n": 4}}) is True
        assert hub.dropped_messages == 2

        await hub.unsubscribe(token)
        assert hub.client_count == 0
        # 断开本身不算丢弃
        assert hub.dropped_messages == 2
        assert hub.enqueue(token, {"type": "quote", "data": {"n": 5}}) is False
        assert hub.dropped_messages == 2

    asyncio.run(run())


def test_hub_drop_new_policy_counts_drops() -> None:
    async def run() -> None:
        hub = WsHub(queue_size=1, drop_policy="drop_new")

        class _Ws:
            async def send_text(self, text: str) -> None:
                return None

        token = await hub.subscribe(_Ws())
        assert hub.enqueue(token, {"type": "quote", "data": {"n": 1}}) is True
        assert hub.enqueue(token, {"type": "quote", "data": {"n": 2}}) is False
        assert hub.dropped_messages == 1
        await hub.unsubscribe(token)

    asyncio.run(run())


# ---------- 5 / 6：日志 handler 幂等、轮转、UTF-8、敏感信息 ----------


@pytest.fixture(autouse=True)
def _reset_logging_state():
    """每个测试前后清理 mnr logger handler，避免跨测试污染（生产幂等逻辑由测试本身覆盖）。"""
    root = logging.getLogger("mnr")
    saved = list(root.handlers)
    saved_signature = logging_mod._ACTIVE_SIGNATURE
    yield
    for handler in list(root.handlers):
        if handler not in saved:
            root.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass
    logging_mod._ACTIVE_SIGNATURE = saved_signature


def test_setup_logging_is_idempotent_and_creates_three_files(tmp_path) -> None:
    log_dir = tmp_path / "logs"
    setup_logging(log_dir, "INFO", max_bytes=64 * 1024, backup_count=2)
    root = logging.getLogger("mnr")
    first = list(root.handlers)
    setup_logging(log_dir, "INFO", max_bytes=64 * 1024, backup_count=2)
    second = list(root.handlers)
    assert len(first) == 4  # console + app/provider/error
    assert len(second) == len(first)
    assert set(id(h) for h in second) == set(id(h) for h in first)

    get_logger("test").info("hello-idempotent")
    for handler in root.handlers:
        handler.flush()
    app_log = log_dir / "app.log"
    assert app_log.exists()
    text = app_log.read_text(encoding="utf-8")
    assert text.count("hello-idempotent") == 1  # 不重复写同一条记录
    assert (log_dir / "provider.log").exists()
    assert (log_dir / "error.log").exists()


def test_logging_rotation_small_threshold_and_utf8(tmp_path) -> None:
    log_dir = tmp_path / "logs"
    # 阈值下限校验要求 >=64KiB；这里用允许的最小值并写足量内容触发轮转
    setup_logging(log_dir, "INFO", max_bytes=64 * 1024, backup_count=3)
    logger = get_logger("rotate")
    payload = "中文日志-" + ("x" * 200)
    for _ in range(600):
        logger.info(payload)
    for handler in logging.getLogger("mnr").handlers:
        handler.flush()
    backups = sorted(log_dir.glob("app.log.*"))
    assert backups, "小阈值下应产生轮转备份"
    assert len(backups) <= 3
    # UTF-8 可读（读出来的中文与写入一致）
    sample = (log_dir / "app.log").read_text(encoding="utf-8")
    if "中文日志" not in sample:
        sample = backups[-1].read_text(encoding="utf-8")
    assert "中文日志" in sample


def test_provider_log_contains_provider_records_only(tmp_path) -> None:
    log_dir = tmp_path / "logs"
    setup_logging(log_dir, "INFO", max_bytes=64 * 1024, backup_count=2)
    get_logger("main").info("app-only-message")
    get_logger("pipeline").warning("provider-reconnect-message")
    get_logger("providers.moomoo_news").info("provider-search-message")
    for handler in logging.getLogger("mnr").handlers:
        handler.flush()

    provider_text = (log_dir / "provider.log").read_text(encoding="utf-8")
    assert "provider-reconnect-message" in provider_text
    assert "provider-search-message" in provider_text
    assert "app-only-message" not in provider_text

    app_text = (log_dir / "app.log").read_text(encoding="utf-8")
    assert "app-only-message" in app_text
    assert "provider-search-message" in app_text


def test_error_log_only_errors_and_sensitive_values_redacted(tmp_path) -> None:
    log_dir = tmp_path / "logs"
    setup_logging(log_dir, "INFO", max_bytes=64 * 1024, backup_count=2)
    logger = get_logger("main")
    logger.info("just-info-line")
    logger.error("token=SUPERSECRET-TOKEN password=hunter2 api_key=AKIAEXAMPLE")
    for handler in logging.getLogger("mnr").handlers:
        handler.flush()

    error_text = (log_dir / "error.log").read_text(encoding="utf-8")
    assert "just-info-line" not in error_text
    assert "SUPERSECRET-TOKEN" not in error_text
    assert "hunter2" not in error_text
    assert "AKIAEXAMPLE" not in error_text
    assert "token=***" in error_text

    combined = "".join(
        path.read_text(encoding="utf-8")
        for path in (log_dir / "app.log", log_dir / "provider.log", log_dir / "error.log")
    )
    for secret in ("SUPERSECRET-TOKEN", "hunter2", "AKIAEXAMPLE"):
        assert secret not in combined


def test_sensitive_examples_never_reach_any_log_file(tmp_path) -> None:
    """写一批含敏感样例的记录，三个文件都不得出现原始值。"""
    log_dir = tmp_path / "logs"
    setup_logging(log_dir, "INFO", max_bytes=64 * 1024, backup_count=2)
    secrets = [
        "Authorization=Bearer abc123",
        "cookie=sessionid=deadbeef",
        "password=Pa55w0rd!",
        "api_key=key-9999",
        "secret=s3cr3t",
    ]
    for index, text in enumerate(secrets):
        get_logger("providers.moomoo_news").error("provider failure %s", text)
        get_logger("main").info("app line %s", text)
    for handler in logging.getLogger("mnr").handlers:
        handler.flush()
    combined = "".join(
        path.read_text(encoding="utf-8")
        for path in (log_dir / "app.log", log_dir / "provider.log", log_dir / "error.log")
    )
    for raw in ("abc123", "deadbeef", "Pa55w0rd!", "key-9999", "s3cr3t"):
        assert raw not in combined
    assert combined.count("***") >= len(secrets)


def test_app_factory_rebuild_does_not_duplicate_handlers(tmp_path) -> None:
    from app.main import create_app

    settings = Settings(database_path=str(tmp_path / "a.db"), log_dir=str(tmp_path / "logs"))
    app1 = create_app(settings)
    with TestClient(app1):
        pass
    handlers_after_first = len(logging.getLogger("mnr").handlers)
    app2 = create_app(settings)
    with TestClient(app2):
        pass
    assert len(logging.getLogger("mnr").handlers) == handlers_after_first
    # 两个 app 都能正常提供 runtime-status
    with TestClient(app2) as client:
        assert client.get("/api/runtime-status").status_code == 200


# ---------- 7：provider 失败时 runtime-status 仍 200 且诚实 ----------


class _FailSearch(MockNewsProvider):
    name = "moomoo"

    async def connect(self) -> None:
        raise RuntimeError("moomoo connect failed (fake)")


class _FailFlash(MockFlashNewsProvider):
    name = "wallstreetcn"

    async def connect(self) -> None:
        raise RuntimeError("wallstreetcn connect failed (fake)")


class _FailQuote(MockQuoteProvider):
    name = "moomoo"

    async def connect(self) -> None:
        raise RuntimeError("quote connect failed (fake)")


def test_runtime_status_stays_200_when_providers_fail(tmp_path) -> None:
    from app.main import create_app

    app = create_app(
        Settings(database_path=str(tmp_path / "fail.db"), log_dir=str(tmp_path / "logs")),
        provider=_FailQuote(),
        news_search_provider=_FailSearch(scenario="direct", now=lambda: NOW),
        flash_news_provider=_FailFlash(scenario="direct", now=lambda: NOW),
    )
    with TestClient(app) as client:
        response = client.get("/api/runtime-status")
        assert response.status_code == 200
        body = response.json()
        assert body["uptime_seconds"] >= 0
        # 状态诚实：连接失败的 provider 不得报 connected/ok
        assert body["quote"]["state"] in {"unavailable", "reconnecting", "starting"}
        assert body["quote"]["provider"] == "moomoo"
        assert body["quote"]["last_received_at_utc"] is None
        assert body["news"]["provider_statuses"]["search"]["state"] == "unavailable"
        assert body["news"]["provider_statuses"]["flash"]["state"] == "unavailable"
        assert body["news"]["last_result_count"] is None
        assert body["websocket"]["connected_clients"] == 0
        # 既有只读接口不受影响
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/provider-status").status_code == 200
        assert client.get("/api/news-provider-status").status_code == 200
        # 不泄露价格/路径/命令行
        raw = json.dumps(body, ensure_ascii=False)
        for forbidden in ("last_price", "C:\\", "cmd.exe", "token", "password"):
            assert forbidden not in raw


def test_runtime_status_mock_mode_reports_mock_providers(tmp_path) -> None:
    from app.main import create_app

    app = create_app(
        Settings(database_path=str(tmp_path / "mock.db"), log_dir=str(tmp_path / "logs"))
    )
    with TestClient(app) as client:
        body = client.get("/api/runtime-status").json()
        assert body["quote"]["provider"] == "mock"
        assert body["news"]["provider_statuses"]["search"]["provider"] == "mock"
        assert body["news"]["provider_statuses"]["flash"]["provider"] == "mock_flash"
        assert body["news"]["queue_size"] == 0
        assert body["news"]["queue_capacity"] >= 1


def test_runtime_status_reflects_quote_pipeline_ingest(tmp_path) -> None:
    """真实注入一次规范化行情 → runtime-status 立刻反映最后行情时间。"""
    from app.main import create_app

    tracker = RuntimeStatusTracker(clock=_StepClock(10.0))
    app = create_app(
        Settings(database_path=str(tmp_path / "ingest.db"), log_dir=str(tmp_path / "logs")),
        provider=MockQuoteProvider(),
        runtime_tracker=tracker,
    )
    with TestClient(app) as client:
        pipeline = app.state.pipeline
        pipeline._ingest(_quote("LITE"))
        body = client.get("/api/runtime-status").json()
        assert body["quote"]["last_received_at_utc"] is not None
        assert body["uptime_seconds"] == 0.0
        tracker._started_at_monotonic = tracker._clock() - 5.0
        body2 = client.get("/api/runtime-status").json()
        assert body2["uptime_seconds"] == pytest.approx(5.0, abs=0.01)
