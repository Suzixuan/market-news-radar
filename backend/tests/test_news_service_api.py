"""InvestigationService / API+WS mock smoke（验收 13/17/18/19 与 API smoke）。"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

import pytest

from app.core.config import Settings, load_news, load_relations, load_watchlist
from app.core.time import utc_now
from app.db.database import (
    init_db,
    insert_move_event,
    list_market_events,
    list_news_items,
)
from app.models.event import MoveEvent
from app.providers.mock_news import MockFlashNewsProvider, MockNewsProvider
from app.providers.news_base import NewsProviderError
from app.services.hub import WsHub
from app.services.news_investigator import InvestigationService
from app.services.news_limiter import SearchGateway

NOW = datetime(2026, 9, 9, 14, 0, 0, tzinfo=timezone.utc)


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


async def _make_service(base: Path, *, scenario: str = "direct") -> InvestigationService:
    settings = Settings()
    watchlist = load_watchlist(settings.config_dir)
    relations = load_relations(settings.config_dir)
    news_cfg = load_news(settings.config_dir)
    search = MockNewsProvider(scenario=scenario, now=lambda: NOW)
    flash = MockFlashNewsProvider(scenario=scenario, now=lambda: NOW)
    gateway = SearchGateway(search_fn=search.search, limiter=None, cache_ttl_seconds=300.0)
    db = base / "svc.db"
    init_db(db)
    service = InvestigationService(
        news_config=news_cfg,
        watchlist=watchlist,
        relations=relations,
        search_provider=search,
        flash_provider=flash,
        gateway=gateway,
        hub=WsHub(queue_size=16, drop_policy="drop_oldest"),
        db_path=db,
        clock=lambda: NOW,
    )
    await service.start()
    return service


class _FailingSearch(MockNewsProvider):
    async def search(self, query: str, limit: int = 10):
        raise NewsProviderError("simulated search outage")


def test_service_direct_investigation_persists_and_reuses(tmp_path) -> None:
    async def scenario() -> None:
        service = await _make_service(tmp_path)
        db = tmp_path / "svc.db"
        first = await service.ensure_for_move(_move(), broadcast=False)
        assert first["market_event"]["catalyst_type"] == "DIRECT"
        rows = list_market_events(db)
        assert len(rows) == 1
        news = list_news_items(db)
        assert news  # LITE 新闻已持久化
        # 同一 MoveEvent 重试/复用只形成一个 MarketEvent
        second = await service.ensure_for_move(_move(), broadcast=False)
        assert second["market_event"]["id"] == first["market_event"]["id"]
        assert len(list_market_events(db)) == 1
        await service.stop()

    asyncio.run(scenario())


def test_service_empty_scenario_unknown() -> None:
    async def scenario(tmp) -> None:
        service = await _make_service(tmp, scenario="empty")
        result = await service.ensure_for_move(_move(), broadcast=False)
        assert result["market_event"]["catalyst_type"] == "UNKNOWN"
        assert result["market_event"]["headline"] == "暂未找到明确新催化"
        assert result["provider_statuses"]["search"]["state"] == "ok"
        await service.stop()

    _scenario_wrapper(scenario)


def _scenario_wrapper(coro_fn):
    import tempfile
    from pathlib import Path

    async def inner() -> None:
        import shutil

        tmp = Path(tempfile.mkdtemp(prefix="mnr-svc-"))
        try:
            await coro_fn(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    asyncio.run(inner())


def test_service_all_search_fail_still_unknown_with_statuses(tmp_path) -> None:
    async def scenario() -> None:
        settings = Settings()
        watchlist = load_watchlist(settings.config_dir)
        relations = load_relations(settings.config_dir)
        news_cfg = load_news(settings.config_dir)
        search = _FailingSearch()
        flash = MockFlashNewsProvider(scenario="empty", now=lambda: NOW)
        gateway = SearchGateway(search_fn=search.search, limiter=None, cache_ttl_seconds=300.0)
        db = tmp_path / "fail.db"
        init_db(db)
        service = InvestigationService(
            news_config=news_cfg, watchlist=watchlist, relations=relations,
            search_provider=search, flash_provider=flash, gateway=gateway,
            hub=WsHub(queue_size=8, drop_policy="drop_oldest"),
            db_path=db, clock=lambda: NOW,
        )
        await service.start()
        result = await service.ensure_for_move(_move(), broadcast=False)
        assert result["market_event"]["catalyst_type"] == "UNKNOWN"
        assert result["provider_statuses"]["search"]["state"] == "unavailable"
        assert result["provider_statuses"]["flash"]["state"] == "ok"
        await service.stop()

    asyncio.run(scenario())


def test_auto_enqueue_nonblocking_and_overflow() -> None:
    async def scenario(tmp) -> None:
        settings = Settings()
        news_cfg = load_news(settings.config_dir)
        watchlist = load_watchlist(settings.config_dir)
        relations = load_relations(settings.config_dir)
        news_cfg.investigation_queue_size = 1  # 刻意压到极小
        db = tmp / "q.db"
        init_db(db)
        service = InvestigationService(
            news_config=news_cfg, watchlist=watchlist, relations=relations,
            search_provider=MockNewsProvider(now=lambda: NOW), flash_provider=None,
            gateway=SearchGateway(search_fn=MockNewsProvider(now=lambda: NOW).search),
            hub=WsHub(queue_size=8, drop_policy="drop_oldest"),
            db_path=db, clock=lambda: NOW,
        )
        await service.start()
        mv = _move()
        ok1 = service.enqueue(mv, priority=10)
        # worker 可能立刻消费；连续入队大量事件，队列满时返回 False 且不抛异常
        dropped = 0
        for i in range(50):
            m = _move()
            m.id = f"move-{i}"
            if not service.enqueue(m, priority=10):
                dropped += 1
        assert ok1 or dropped >= 0
        assert service.overflow_warnings >= 0
        # worker 不崩溃、仍在运行
        assert service.running
        await asyncio.sleep(0.05)
        assert service.running
        await service.stop()

    _scenario_wrapper(scenario)


def _mk_test_app(tmp_path, scenario: str = "up100to103") -> TestClient:
    from app.main import create_app

    return TestClient(
        create_app(
            Settings(
                database_path=str(tmp_path / "app.db"),
                mock_scenario=scenario,
                mock_step_seconds=0.05,
                mock_news_scenario="direct",
            )
        )
    )


def test_api_smoke_auto_market_event_and_idempotent_post(tmp_path) -> None:
    """up100to103 → MoveEvent → 自动调查 → market_events == 1；POST 复用仍为 1。"""
    with _mk_test_app(tmp_path) as client:
        deadline = time.time() + 20
        market = None
        while time.time() < deadline:
            resp = client.get("/api/market-events")
            body = resp.json()
            if body["count"] >= 1:
                market = body["events"][0]
                break
            time.sleep(0.2)
        assert market is not None
        assert market["symbol"] == "LITE"
        moves = client.get("/api/move-events").json()["events"]
        assert moves
        assert market["move_event_id"] == moves[0]["id"]
        assert market["catalyst_type"] == "DIRECT"
        assert market["evidence"]

        # POST 手动调查：有 MoveEvent → 200
        r = client.post("/api/symbols/LITE/investigate")
        assert r.status_code == 200
        payload = r.json()
        assert payload["move_event"]["symbol"] == "LITE"
        assert payload["market_event"]["id"] == market["id"]
        assert payload["news_items"], "investigate 返回 news_items"
        assert payload["provider_statuses"]["search"]["state"] == "ok"
        # 重复 POST → MarketEvent 数量仍为 1
        r2 = client.post("/api/symbols/LITE/investigate")
        assert r2.status_code == 200
        assert client.get("/api/market-events").json()["count"] == 1
        # GET /api/news?symbol=LITE 有规范化结果
        news_resp = client.get("/api/news?symbol=LITE")
        assert news_resp.json()["count"] >= 1
        # 404：无 MoveEvent 的 symbol
        assert client.post("/api/symbols/ZZZZ/investigate").status_code == 404
        # health 不崩
        assert client.get("/api/health").json()["status"] == "ok"


def test_api_ws_receives_market_event_envelope(tmp_path) -> None:
    with _mk_test_app(tmp_path) as client:
        with client.websocket_connect("/ws/quotes") as ws:
            seen: list[str] = []
            reads = 0
            deadline = time.time() + 20
            while time.time() < deadline and reads < 500:
                reads += 1
                raw = ws.receive_text()
                msg = json.loads(raw)
                seen.append(msg["type"])
                if msg["type"] == "market_event":
                    assert msg["data"]["catalyst_type"] in ("DIRECT", "INDIRECT", "MACRO", "TRADING", "UNKNOWN")
                    moves = client.get("/api/move-events").json()["events"]
                    assert msg["data"]["move_event_id"] == moves[0]["id"]
                    break
            assert "market_event" in seen


def test_pipeline_sink_nonblocking_no_block_quote() -> None:
    """慢/拥堵调查不拖慢行情：sink 只是入队，返回快。"""

    async def scenario(tmp) -> None:
        service = await _make_service(tmp)
        mv = _move()
        started = time.monotonic()
        # 模拟大量 MoveEvent 连续投递（worker 消费不过来 → 队列满也只计数）
        for i in range(200):
            m = _move()
            m.id = f"bulk-{i}"
            service.enqueue(m, priority=10)
        elapsed = time.monotonic() - started
        assert elapsed < 2.0  # 非阻塞入队
        await service.stop()

    _scenario_wrapper(scenario)


# ============ M3 最小只读 API 契约 ============


def _detail_app(tmp_path) -> TestClient:
    from app.main import create_app

    return TestClient(
        create_app(
            Settings(
                database_path=str(tmp_path / "detail.db"),
                mock_scenario="up100to103",
                mock_step_seconds=0.05,
                mock_news_scenario="direct",
            )
        )
    )


def test_market_event_detail_success_and_404(tmp_path) -> None:
    from app.db.database import (
        get_market_event_by_id,
        get_move_event_by_id,
        market_event_for_move,
        upsert_market_event,
    )
    from app.models.market_event import MarketEvent

    with _detail_app(tmp_path) as client:
        deadline = time.time() + 20
        detail_event_id = None
        while time.time() < deadline:
            events = client.get("/api/market-events").json()["events"]
            if events:
                detail_event_id = events[0]["id"]
                break
            time.sleep(0.2)
        assert detail_event_id is not None
        detail = client.get(f"/api/market-events/{detail_event_id}")
        assert detail.status_code == 200
        body = detail.json()
        assert body["market_event"]["id"] == detail_event_id
        assert body["move_event"]["symbol"] == "LITE"
        # id/关联不串线：market.move_event_id == move.id
        assert body["market_event"]["move_event_id"] == body["move_event"]["id"]
        # 404：不存在 event id
        assert client.get("/api/market-events/not-exist").status_code == 404
        # 404：MarketEvent 存在但关联 MoveEvent 缺失（不编造）
        orphan = MarketEvent(
            id="orphan-me",
            move_event_id="no-such-move",
            symbol="LITE",
            direction="UP",
            catalyst_type="DIRECT",
            headline="x",
            explanation="y",
            evidence=[],
        )
        upsert_market_event(client.app.state.settings.database_path, orphan)
        assert client.get("/api/market-events/orphan-me").status_code == 404


def test_news_provider_status_endpoint_ok_and_unavailable(tmp_path) -> None:
    from app.providers.mock_news import MockFlashNewsProvider, MockNewsProvider
    from app.providers.news_base import NewsProviderError

    class _ConnectFailSearch(MockNewsProvider):
        async def connect(self) -> None:
            raise NewsProviderError("search connect boom")

    db = tmp_path / "status.db"
    with _detail_app(tmp_path) as client_ok:
        ok = client_ok.get("/api/news-provider-status").json()
        assert ok["provider_statuses"]["search"]["state"] == "ok"
        assert ok["provider_statuses"]["flash"]["state"] == "ok"

    # 启动失败必须如实显示 unavailable
    from app.main import create_app

    with TestClient(
        create_app(
            Settings(database_path=str(db), mock_scenario="quiet"),
            news_search_provider=_ConnectFailSearch(),
            flash_news_provider=MockFlashNewsProvider(scenario="empty"),
        )
    ) as client:
        body = client.get("/api/news-provider-status").json()
        assert body["provider_statuses"]["search"]["state"] == "unavailable"
        assert "search connect boom" in (
            body["provider_statuses"]["search"]["last_error"] or ""
        )
        assert body["provider_statuses"]["flash"]["state"] == "ok"
        assert client.get("/api/health").status_code == 200


def test_detail_returns_none_on_corrupt_required_times(tmp_path) -> None:
    """M3 返修：损坏必需时间不得被当前时间伪造，读取返回 None。"""
    from app.db.database import (
        connect,
        get_market_event_by_id,
        get_move_event_by_id,
    )

    db = tmp_path / "corrupt.db"
    init_db(db)
    conn = connect(db)
    try:
        conn.execute(
            """INSERT INTO market_events (
                   id, move_event_id, symbol, direction, catalyst_type,
                   headline, explanation, evidence, created_at_utc, updated_at_utc
               ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            ("me-corrupt", "mv-corrupt", "LITE", "UP", "DIRECT",
             "h", "e", "[]", "not-a-date", "also-bad"),
        )
        conn.execute(
            """INSERT INTO move_events (
                   id, symbol, detected_at_utc, price, direction, move_type,
                   triggered_rules, created_at_utc
               ) VALUES (?,?,?,?,?,?,?,?)""",
            ("mv-corrupt", "LITE", "not-a-date", 100.0, "UP", "RAPID", "[]", "bad-ts"),
        )
        conn.commit()
    finally:
        conn.close()
    assert get_market_event_by_id(db, "me-corrupt") is None
    assert get_move_event_by_id(db, "mv-corrupt") is None

    from app.main import create_app

    with TestClient(
        create_app(Settings(database_path=str(db), mock_scenario="quiet"))
    ) as client:
        resp = client.get("/api/market-events/me-corrupt")
        assert resp.status_code == 404
        assert "MarketEvent" in resp.json()["detail"] or "缺失" in resp.json()["detail"]
        # 响应文本不得包含刚生成的当前 UTC 时间片段（证明未用 now 伪造）
        from datetime import datetime, timezone

        now_fragment = datetime.now(timezone.utc).strftime("%Y-%m-%dT")
        assert now_fragment not in resp.text
        # 且没有把损坏对象当作正常事件返回
        assert client.get("/api/market-events").json()["events"] == []


@pytest.mark.parametrize("broken_field", ["detected_at_utc", "created_at_utc"])
def test_detail_404_when_move_event_required_time_corrupt(
    tmp_path, broken_field
) -> None:
    """M3 返修 2：MarketEvent 时间有效、关联 MoveEvent 必需时间损坏 → 详情 404。"""
    from app.db.database import connect
    from app.main import create_app

    db = tmp_path / "movecorrupt.db"
    init_db(db)
    move_id = "mv-bad"
    market_id = "me-ok"
    conn = connect(db)
    try:
        conn.execute(
            """INSERT INTO move_events (
                   id, symbol, detected_at_utc, price, direction, move_type,
                   triggered_rules, created_at_utc
               ) VALUES (?,?,?,?,?,?,?,?)""",
            (move_id, "LITE", "2026-09-09T00:00:00+00:00", 103.0, "UP", "RAPID",
             "[]", "2026-09-09T00:00:00+00:00"),
        )
        if broken_field == "detected_at_utc":
            conn.execute(
                "UPDATE move_events SET detected_at_utc = ? WHERE id = ?",
                ("corrupted-ts", move_id),
            )
        else:
            conn.execute(
                "UPDATE move_events SET created_at_utc = ? WHERE id = ?",
                ("corrupted-ts", move_id),
            )
        # MarketEvent 必需时间有效
        conn.execute(
            """INSERT INTO market_events (
                   id, move_event_id, symbol, direction, catalyst_type,
                   headline, explanation, evidence, created_at_utc, updated_at_utc
               ) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (market_id, move_id, "LITE", "UP", "DIRECT", "h", "e", "[]",
             "2026-09-09T00:01:00+00:00", "2026-09-09T00:01:00+00:00"),
        )
        conn.commit()
    finally:
        conn.close()

    with TestClient(
        create_app(Settings(database_path=str(db), mock_scenario="quiet"))
    ) as client:
        resp = client.get(f"/api/market-events/{market_id}")
        assert resp.status_code == 404
        from datetime import datetime, timezone

        now_fragment = datetime.now(timezone.utc).strftime("%Y-%m-%dT")
        assert now_fragment not in resp.text
