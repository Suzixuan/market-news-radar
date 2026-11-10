"""M7 信息架构验收测试（Incident / CatalystEvent，v0.6.0）。

覆盖任务包第七节 10 个验收案例中的 1–9（第 10 项为前端响应式证据，见
design-evidence/v0.6.0-candidate.1/ 的溢出测量）：

1. CRWV 10 个 MoveEvent、其中 6 个在同方向连续窗口内 → 1 个 ACTIVE Incident；
2. LITE/COHR/AAOI/GLW 各自 Incident + 同一 Verizon–Corning 新闻簇 → 1 CatalystEvent、4 symbols；
3. 无可靠新闻的 Incident 出现在 /moves，不出现在 /events；
4. 后续找到可靠 catalyst → 原 Incident 变 CATALYST_FOUND 且不重复建 Incident；
5. 5 个来源同簇 → 1 CatalystEvent + 5 个 NewsItem 关系，历史不删除；
6. 反转/超窗 → 旧 CLOSED、新建，ACTIVE 最多 1；
7. 同一 MoveEvent 重放不重复计数；
8. migration 在空库 / v3 旧库 / 重复 init 下通过且旧数据与旧 API 不丢；
9. /events 绝不返回 UNKNOWN 或无 evidence。

全部使用脱敏 fixture 与临时数据库，不连接 OpenD、不读取真实数据。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, load_news, load_relations, load_watchlist
from app.db.database import (
    SCHEMA_VERSION,
    insert_move_event,
    connect,
    count_incidents,
    get_active_incident,
    init_db,
    list_catalyst_event_news_ids,
    list_catalyst_event_symbol_impacts,
    list_catalyst_event_symbols,
    list_incident_move_events,
    list_incidents,
    list_move_events,
    upsert_news_items,
)
from app.models.event import MoveEvent
from app.models.market_event import EvidenceRef, MarketEvent
from app.models.news import NewsItem, normalized_title
from app.services.incident_service import IncidentService
from app.services.news_deduper import NewsDeduper

BASE = datetime(2026, 9, 10, 13, 30, 0, tzinfo=timezone.utc)


# ---------- fixtures / helpers ----------


def _news(
    news_id: str,
    *,
    source: str,
    title: str,
    published: datetime,
    url: str = "https://example.invalid/a",
) -> NewsItem:
    return NewsItem(
        id=news_id,
        provider="mock",
        provider_id=news_id,
        source=source,
        title=title,
        normalized_title=normalized_title(title),
        url=f"{url}/{news_id}",
        published_at_utc=published,
        source_updated_raw=None if False else None,  # type: ignore[arg-type]
        related_symbols=[],
        fetched_at_utc=published,
    )


def _move(
    move_id: str,
    *,
    symbol: str = "CRWV",
    direction: str = "DOWN",
    at: datetime = BASE,
    price: float = 100.0,
    change_5m_pct: float | None = -3.0,
    move_type: str = "DAILY",
) -> MoveEvent:
    return MoveEvent(
        id=move_id,
        symbol=symbol,
        detected_at_utc=at,
        price=price,
        direction=direction,  # type: ignore[arg-type]
        move_type=move_type,  # type: ignore[arg-type]
        change_1m_pct=None,
        change_5m_pct=change_5m_pct,
        change_15m_pct=None,
        change_day_pct=-4.0,
        gap_pct=None,
        triggered_rules=["daily_down"],
        created_at_utc=at,
    )


def _market_event(
    *,
    move: MoveEvent,
    catalyst_type: str,
    news_items: list[NewsItem],
    headline: str | None = None,
    explanation: str = "依据证据模板生成的解释。",
) -> MarketEvent:
    evidence = [
        EvidenceRef(
            news_id=item.id,
            source=item.source,
            title=item.title,
            url=item.url,
            published_at_utc=item.published_at_utc,
            relation_kind="SECTOR",
            rationale="属于同行/板块证据，未表明目标为当事方",
        )
        for item in news_items
    ]
    return MarketEvent(
        id=f"me_{move.id}",
        move_event_id=move.id,
        symbol=move.symbol,
        direction=move.direction,
        catalyst_type=catalyst_type,  # type: ignore[arg-type]
        headline=headline or (news_items[0].title if news_items else "暂未找到明确新催化"),
        explanation=explanation,
        evidence=evidence,
        created_at_utc=move.detected_at_utc,
        updated_at_utc=move.detected_at_utc,
    )


def _timeout_deduper() -> NewsDeduper:
    """确定性簇：标题同时含 verizon 与 corning 视为同一现实事件。"""

    def similarity(a: str, b: str) -> float:
        both = ("verizon" in a and "corning" in a) or ("verizon" in b and "corning" in b)
        return 1.0 if both else 0.0

    return NewsDeduper(similarity_threshold=0.82, similarity=similarity)


def _ingest(service: IncidentService, move: MoveEvent, db_path):
    """生产顺序：pipeline 先持久化 raw MoveEvent，再调用聚合 sink。"""
    insert_move_event(db_path, move)
    return service.ingest_move_event(move)


def _service(db_path, *, timeout_minutes: float = 30.0, deduper=None) -> IncidentService:
    settings = Settings()
    news_cfg = load_news(settings.config_dir)
    return IncidentService(
        db_path=db_path,
        news_config=news_cfg,
        timeout_minutes=timeout_minutes,
        deduper=deduper or _timeout_deduper(),
    )


def _client(db_path) -> TestClient:
    from app.main import create_app

    return TestClient(
        create_app(
            Settings(
                database_path=str(db_path),
                log_dir=str(db_path.parent / "logs"),
            )
        )
    )


# ---------- 案例 1：窗口内 6 次聚合为 1 个 ACTIVE Incident ----------


def test_case1_six_moves_in_window_merge_into_single_active_incident(tmp_path) -> None:
    db = tmp_path / "m7-1.db"
    init_db(db)
    service = _service(db)

    # 先来 4 个更早的 MoveEvent：彼此相隔 40 分钟（超过 30 分钟窗口）→ 各自独立历史
    for i in range(4):
        _ingest(
            service,
            _move(f"crwv-old-{i}", at=BASE - timedelta(minutes=40 * (4 - i)), price=90.0 + i),
            db,
        )
    # 再来 6 个同方向、间隔 5 分钟的 MoveEvent（30 分钟窗口内连续）→ 聚合成 1 个 ACTIVE
    for i in range(6):
        _ingest(
            service,
            _move(f"crwv-win-{i}", at=BASE + timedelta(minutes=5 * i), price=100.0 + i),
            db,
        )

    incidents = list_incidents(db, limit=50)
    active = [i for i in incidents if i.lifecycle_status == "ACTIVE"]
    assert len(active) == 1
    current = active[0]
    assert current.symbol == "CRWV"
    assert current.trigger_count == 6
    assert current.first_detected_at_utc == BASE
    assert current.last_detected_at_utc == BASE + timedelta(minutes=25)
    assert current.latest_price == 105.0
    # 最新变化值按冻结优先级取 change_5m_pct
    assert current.latest_change_pct == -3.0
    assert current.trigger_types == ["DAILY"]
    assert get_active_incident(db, "CRWV").id == current.id
    # 更早的 4 次触发没有并入当前窗口，但历史全部保留（1 ACTIVE + 4 历史）
    assert len(incidents) == 5
    assert count_incidents(db, status="CLOSED") == 4

    # 6 条 history 全部保留，且每个 MoveEvent 只属于一个 Incident
    history = list_incident_move_events(db, current.id)
    assert len(history) == 6
    assert [e.id for e in history] == [f"crwv-win-{i}" for i in range(6)]
    assert len(list_move_events(db, limit=50)) == 10  # raw 历史未删除
    # 同 ticker 最多一个 ACTIVE
    assert count_incidents(db, status="ACTIVE") == 1


# ---------- 案例 2 / 5：同一新闻簇 → 1 CatalystEvent、多 Incident、多来源 ----------


def test_case2_and_5_cross_ticker_shared_catalyst_event(tmp_path) -> None:
    db = tmp_path / "m7-2.db"
    init_db(db)
    service = _service(db)
    settings = Settings()
    news_cfg = load_news(settings.config_dir)

    # 5 个媒体来源，同一条 Verizon–Corning 光纤协议现实事件
    titles = [
        "Verizon and Corning sign fiber supply agreement",
        "Verizon Corning fiber deal expands optical network",
        "Corning wins Verizon fiber contract",
        "Verizon taps Corning for fiber buildout",
        "Fiber deal between Verizon and Corning confirmed",
    ]
    sources = ["Reuters", "Benzinga", "PR Newswire", "MarketWatch", "Bloomberg"]
    published = BASE - timedelta(minutes=20)
    items = [
        _news(f"news-{i}", source=sources[i], title=titles[i], published=published + timedelta(minutes=i))
        for i in range(5)
    ]
    upsert_news_items(db, items)

    symbols = ["LITE", "COHR", "AAOI", "GLW"]
    for idx, symbol in enumerate(symbols):
        move = _move(f"{symbol.lower()}-1", symbol=symbol, at=BASE + timedelta(minutes=idx))
        _ingest(service, move, db)
        market_event = _market_event(move=move, catalyst_type="INDIRECT", news_items=items)
        service.apply_investigation_result(move=move, market_event=market_event, news_items=items)

    incidents = list_incidents(db, limit=50)
    assert len(incidents) == 4
    assert {i.symbol for i in incidents} == set(symbols)
    assert all(i.investigation_status == "CATALYST_FOUND" for i in incidents)
    catalyst_ids = {i.catalyst_event_id for i in incidents}
    assert len(catalyst_ids) == 1  # 4 个 Incident 共享同一个 CatalystEvent

    catalyst_id = next(iter(catalyst_ids))
    assert catalyst_id is not None
    news_ids = list_catalyst_event_news_ids(db, catalyst_id)
    assert sorted(news_ids) == sorted(item.id for item in items)  # 5 个来源关系全部保留
    assert sorted(list_catalyst_event_symbols(db, catalyst_id)) == sorted(symbols)
    # NewsItem 历史未被删除
    conn = connect(db)
    try:
        total_news = conn.execute("SELECT COUNT(*) AS n FROM news_items").fetchone()["n"]
    finally:
        conn.close()
    assert total_news == 5

    # 汇总计数：CatalystEvent 与 ACTIVE Incident，而非 raw MoveEvent
    with _client(db) as client:
        catalysts = client.get("/api/catalyst-events").json()
        assert catalysts["count"] == 1
        assert len(catalysts["events"]) == 1
        event = catalysts["events"][0]
        assert event["event_type"] == "INDIRECT"
        assert event["news_count"] == 5
        assert event["incident_count"] == 4
        assert sorted(event["symbols"]) == sorted(symbols)

        listed = client.get("/api/incidents?limit=50").json()
        assert listed["count"] == 4
        assert listed["active_count"] == 4
        # 默认按 last_detected_at_utc DESC
        last_values = [row["last_detected_at_utc"] for row in listed["incidents"]]
        assert last_values == sorted(last_values, reverse=True)

        detail = client.get(f"/api/catalyst-events/{catalyst_id}").json()
        assert detail["catalyst_event"]["id"] == catalyst_id
        assert len(detail["news_items"]) == 5
        assert sorted(detail["symbols"]) == sorted(symbols)
        assert len(detail["incidents"]) == 4


# ---------- 案例 3 / 9：无催化 Incident 只在 /moves，不在 /events ----------


def test_case3_and_9_unknown_incident_not_on_events_page(tmp_path) -> None:
    db = tmp_path / "m7-3.db"
    init_db(db)
    service = _service(db)

    move = _move("crwv-nocat", symbol="CRWV")
    _ingest(service, move, db)
    empty = _market_event(move=move, catalyst_type="UNKNOWN", news_items=[])
    service.apply_investigation_result(move=move, market_event=empty, news_items=[])

    incident = get_active_incident(db, "CRWV")
    assert incident is not None
    assert incident.investigation_status == "NO_CATALYST"
    assert incident.catalyst_event_id is None

    with _client(db) as client:
        moves = client.get("/api/incidents?status=ACTIVE").json()
        assert moves["active_count"] == 1
        assert moves["incidents"][0]["symbol"] == "CRWV"
        assert moves["incidents"][0]["catalyst_headline"] is None

        events = client.get("/api/catalyst-events").json()
        assert events["count"] == 0
        assert events["events"] == []

        # 详情接口可用；没有 CatalystEvent 时明确为 null
        detail = client.get(f"/api/incidents/{incident.id}").json()
        assert detail["catalyst_event"] is None
        assert len(detail["move_events"]) == 1
        # 未知 id / 损坏时间 → 404，而不是用当前时间兜底
        assert client.get("/api/incidents/inc_missing").status_code == 404
        assert client.get("/api/catalyst-events/ce_missing").status_code == 404


def test_case3_unknown_then_catalyst_found_updates_same_incident(tmp_path) -> None:
    """案例 4：先无催化、后找到可靠 catalyst → 同一 Incident 变 CATALYST_FOUND。"""
    db = tmp_path / "m7-4.db"
    init_db(db)
    service = _service(db)

    move = _move("crwv-late", symbol="CRWV")
    _ingest(service, move, db)
    service.apply_investigation_result(
        move=move,
        market_event=_market_event(move=move, catalyst_type="UNKNOWN", news_items=[]),
        news_items=[],
    )
    first = get_active_incident(db, "CRWV")
    assert first is not None and first.investigation_status == "NO_CATALYST"

    item = _news(
        "news-late",
        source="Reuters",
        title="CRWV signs multi-year supply agreement",
        published=BASE + timedelta(minutes=1),
    )
    upsert_news_items(db, [item])
    service.apply_investigation_result(
        move=move,
        market_event=_market_event(move=move, catalyst_type="DIRECT", news_items=[item]),
        news_items=[item],
    )

    after = list_incidents(db, limit=10)
    assert len(after) == 1  # 不重复建 Incident
    assert after[0].id == first.id
    assert after[0].investigation_status == "CATALYST_FOUND"
    assert after[0].catalyst_event_id is not None
    assert after[0].trigger_count == 1


# ---------- 案例 6：方向反转 / 超窗 → 旧关闭、新建 ----------


def test_case6_direction_flip_and_timeout_create_new_incident(tmp_path) -> None:
    db = tmp_path / "m7-6.db"
    init_db(db)
    service = _service(db)

    morning = _move("crwv-am", direction="DOWN", at=BASE)
    service.ingest_move_event(morning)
    # 下午同方向但超过 30 分钟窗口
    afternoon = _move("crwv-pm", direction="DOWN", at=BASE + timedelta(minutes=45))
    service.ingest_move_event(afternoon)
    # 再反转成 UP（窗口内）
    reversal = _move("crwv-up", direction="UP", at=BASE + timedelta(minutes=50), change_5m_pct=2.5)
    service.ingest_move_event(reversal)

    incidents = list_incidents(db, limit=10)
    assert len(incidents) == 3
    active = [i for i in incidents if i.lifecycle_status == "ACTIVE"]
    assert len(active) == 1
    assert active[0].direction == "UP"
    assert active[0].id.endswith("crwvup") or active[0].id  # 稳定 id（仅校验存在）
    closed = [i for i in incidents if i.lifecycle_status == "CLOSED"]
    assert len(closed) == 2
    assert {i.direction for i in closed} == {"DOWN"}
    assert count_incidents(db, status="ACTIVE") == 1
    assert count_incidents(db, status="CLOSED") == 2


# ---------- 案例 7：重放不重复计数 ----------


def test_case7_replayed_move_event_is_idempotent(tmp_path) -> None:
    db = tmp_path / "m7-7.db"
    init_db(db)
    service = _service(db)

    move = _move("crwv-replay")
    first = _ingest(service, move, db)
    assert first is not None
    assert first.trigger_count == 1

    for _ in range(3):  # 同一 MoveEvent 重放
        again = _ingest(service, move, db)
        assert again is not None
        assert again.id == first.id
        assert again.trigger_count == 1  # 不重复计数

    stored = list_incidents(db, limit=10)
    assert len(stored) == 1
    assert stored[0].trigger_count == 1
    history = list_incident_move_events(db, first.id)
    assert len(history) == 1


# ---------- 案例 8：迁移（空库 / v3 旧库 / 重复 init） ----------


_V3_SCHEMA = """
CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS move_events (
    id TEXT PRIMARY KEY, symbol TEXT NOT NULL, detected_at_utc TEXT NOT NULL,
    price REAL NOT NULL, direction TEXT NOT NULL, move_type TEXT NOT NULL,
    change_1m_pct REAL, change_5m_pct REAL, change_15m_pct REAL,
    change_day_pct REAL, gap_pct REAL, triggered_rules TEXT NOT NULL DEFAULT '[]',
    created_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS news_items (
    id TEXT PRIMARY KEY, provider TEXT NOT NULL, provider_id TEXT, source TEXT NOT NULL,
    title TEXT NOT NULL, normalized_title TEXT NOT NULL, url TEXT,
    published_at_utc TEXT NOT NULL, source_time_raw TEXT,
    related_symbols TEXT NOT NULL DEFAULT '[]', category TEXT, raw_text TEXT,
    fetched_at_utc TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS market_events (
    id TEXT PRIMARY KEY, move_event_id TEXT NOT NULL UNIQUE, symbol TEXT NOT NULL,
    direction TEXT NOT NULL, catalyst_type TEXT NOT NULL, headline TEXT NOT NULL,
    explanation TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '[]',
    created_at_utc TEXT NOT NULL, updated_at_utc TEXT NOT NULL
);
INSERT INTO schema_migrations (version, applied_at) VALUES (2, '2026-09-01T00:00:00+00:00');
INSERT INTO schema_migrations (version, applied_at) VALUES (3, '2026-09-01T00:00:00+00:00');
"""


def test_case8_migration_on_empty_v3_and_repeated_init(tmp_path) -> None:
    # 1) 空库
    empty_db = tmp_path / "empty.db"
    init_db(empty_db)
    assert SCHEMA_VERSION == 6

    # 2) v3 旧库（含旧数据）→ 升级后旧数据与旧表保留
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(legacy_db))
    try:
        conn.executescript(_V3_SCHEMA)
        conn.execute(
            "INSERT INTO move_events (id, symbol, detected_at_utc, price, direction, move_type,"
            " triggered_rules, created_at_utc) VALUES (?,?,?,?,?,?,?,?)",
            ("legacy-move", "LITE", BASE.isoformat(), 103.0, "UP", "RAPID", "[]", BASE.isoformat()),
        )
        conn.execute(
            "INSERT INTO news_items (id, provider, source, title, normalized_title,"
            " published_at_utc, related_symbols, fetched_at_utc) VALUES (?,?,?,?,?,?,?,?)",
            ("legacy-news", "mock", "Reuters", "Legacy news", "legacy news",
             BASE.isoformat(), "[]", BASE.isoformat()),
        )
        conn.execute(
            "INSERT INTO market_events (id, move_event_id, symbol, direction, catalyst_type,"
            " headline, explanation, evidence, created_at_utc, updated_at_utc)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("legacy-me", "legacy-move", "LITE", "UP", "UNKNOWN", "旧标题", "旧解释", "[]",
             BASE.isoformat(), BASE.isoformat()),
        )
        conn.commit()
    finally:
        conn.close()

    init_db(legacy_db)
    init_db(legacy_db)  # 重复 init 幂等

    conn = connect(legacy_db)
    try:
        versions = [int(r["version"]) for r in conn.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()]
        tables = {r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        legacy_move = conn.execute("SELECT COUNT(*) AS n FROM move_events").fetchone()["n"]
        legacy_news = conn.execute("SELECT COUNT(*) AS n FROM news_items").fetchone()["n"]
        legacy_me = conn.execute("SELECT COUNT(*) AS n FROM market_events").fetchone()["n"]
    finally:
        conn.close()
    assert versions == [2, 3, 4, 5, 6]
    assert legacy_move == 1 and legacy_news == 1 and legacy_me == 1  # 旧数据未丢失
    assert {"incidents", "incident_move_events", "catalyst_events",
            "catalyst_event_news", "catalyst_event_symbols"}.issubset(tables)
    # 旧 API 依旧可用（兼容路径）
    with _client(legacy_db) as client:
        assert client.get("/api/move-events?limit=10").status_code == 200
        assert client.get("/api/market-events?limit=10").json()["count"] == 1
        assert client.get("/api/news?limit=10").json()["count"] == 1
        assert client.get("/api/health").status_code == 200
        # 新接口对旧库安全：没有新对象就是空列表，不猜、不回填
        assert client.get("/api/incidents").json()["count"] == 0
        assert client.get("/api/catalyst-events").json()["count"] == 0


def test_case8b_failed_migration_leaves_no_partial_schema(tmp_path, monkeypatch) -> None:
    """迁移失败必须回滚：不留半张表、不写入版本号。"""
    from app.db import database as db_module

    db = tmp_path / "broken.db"
    broken = dict(db_module.MIGRATIONS)
    broken[5] = "CREATE TABLE should_rollback (id TEXT PRIMARY KEY);\nTHIS IS NOT SQL;"
    monkeypatch.setattr(db_module, "MIGRATIONS", broken)
    monkeypatch.setattr(db_module, "SCHEMA_VERSION", 5)

    with pytest.raises(sqlite3.Error):
        init_db(db)
    monkeypatch.undo()

    conn = connect(db)
    try:
        versions = [int(r["version"]) for r in conn.execute(
            "SELECT version FROM schema_migrations"
        ).fetchall()]
        partial = conn.execute(
            "SELECT COUNT(*) AS n FROM sqlite_master WHERE name='should_rollback'"
        ).fetchone()["n"]
    finally:
        conn.close()
    assert versions == [2, 3, 4]  # 失败的 5 未记录
    assert partial == 0  # 半张表已回滚

    # 修复后重新 init 仍然成功（可重试）
    init_db(db)
    assert get_active_incident(db, "CRWV") is None


# ---------- 契约边界：UNKNOWN/无证据不产生 CatalystEvent ----------


def test_unknown_or_evidence_free_never_creates_catalyst_event(tmp_path) -> None:
    db = tmp_path / "m7-9.db"
    init_db(db)
    service = _service(db)
    item = _news("news-x", source="Reuters", title="Some unrelated story", published=BASE)
    upsert_news_items(db, [item])

    move_a = _move("crwv-a", symbol="CRWV")
    service.ingest_move_event(move_a)
    service.apply_investigation_result(
        move=move_a,
        market_event=_market_event(move=move_a, catalyst_type="UNKNOWN", news_items=[item]),
        news_items=[item],
    )

    move_b = _move("lite-b", symbol="LITE")
    service.ingest_move_event(move_b)
    service.apply_investigation_result(
        move=move_b,
        market_event=_market_event(move=move_b, catalyst_type="DIRECT", news_items=[]),
        news_items=[],
    )

    with _client(db) as client:
        events = client.get("/api/catalyst-events").json()
        assert events["count"] == 0
        assert events["events"] == []
    assert count_incidents(db, status="ACTIVE") == 2


def test_config_timeout_must_be_positive(monkeypatch) -> None:
    with pytest.raises(ValueError):
        Settings(incident_timeout_minutes=0)
    settings = Settings(incident_timeout_minutes=15)
    assert settings.incident_timeout_minutes == 15.0
    # 环境变量路径同样生效且有界
    monkeypatch.setenv("MNR_INCIDENT_TIMEOUT_MINUTES", "45")
    assert Settings().incident_timeout_minutes == 45.0
    monkeypatch.setenv("MNR_INCIDENT_TIMEOUT_MINUTES", "-1")
    with pytest.raises(ValueError):
        Settings()


# ---------- WS 契约：新增 incident_updated 不影响既有 envelope ----------


def test_incident_updated_envelope_broadcast_and_legacy_envelopes(tmp_path, monkeypatch) -> None:
    """聚合完成时广播 incident_updated；既有 quote/move_event/provider_status 契约不变。"""
    import asyncio
    import time as _time
    from datetime import datetime as _dt, timezone as _tz

    from app.models.quote import NormalizedQuote

    db = tmp_path / "m7-ws.db"
    init_db(db)
    with _client(db) as client:
        app = client.app
        hub = app.state.hub
        seen: list[dict] = []
        original = hub.broadcast

        def _record(payload: dict) -> int:
            seen.append(payload.get("type"))
            return original(payload)

        monkeypatch.setattr(hub, "broadcast", _record)

        now = _dt.now(_tz.utc)
        app.state.pipeline._ingest(
            NormalizedQuote(
                symbol="LITE",
                provider_code="US.LITE",
                provider="mock",
                last_price=106.0,
                prev_close=100.0,
                open_price=100.0,
                high_price=106.5,
                low_price=99.5,
                volume=1000.0,
                turnover=100000.0,
                source_time_raw=now.strftime("%Y-%m-%d %H:%M:%S"),
                source_time_utc=now,
                observed_at_utc=now,
                market_session="REGULAR",
            )
        )

        for _ in range(60):  # 等调查 worker 完成（最多 15s）
            if "incident_updated" in seen:
                break
            _time.sleep(0.25)

    assert "quote" in seen  # 既有 quote envelope 仍按原样广播
    assert "incident_updated" in seen  # 新增聚合通知
    assert seen.count("incident_updated") >= 1

# ---------- 数据口径澄清：CatalystEvent 影响快照必须冻结 ----------


def _impacts(db_path, catalyst_event_id: str) -> dict:
    return {
        row["symbol"]: row for row in list_catalyst_event_symbol_impacts(db_path, catalyst_event_id)
    }


def _seed_news(db_path, news_id: str, title: str, source: str = "Reuters") -> NewsItem:
    item = _news(news_id, source=source, title=title, published=BASE)
    upsert_news_items(db_path, [item])
    return item


def test_impact_snapshot_is_frozen_after_quote_and_incident_updates(tmp_path) -> None:
    """案例 1：CatalystEvent 创建后继续更新 QuoteState/Incident，快照不漂移。"""
    db = tmp_path / "m7-impact-freeze.db"
    init_db(db)
    service = _service(db)
    item = _seed_news(db, "freeze-news", "CRWV signs supply agreement")

    first = _move("freeze-1", symbol="CRWV", at=BASE, change_5m_pct=-6.13)
    _ingest(service, first, db)
    service.apply_investigation_result(
        move=first,
        market_event=_market_event(move=first, catalyst_type="DIRECT", news_items=[item]),
        news_items=[item],
    )
    incident = get_active_incident(db, "CRWV")
    assert incident is not None and incident.catalyst_event_id is not None
    catalyst_id = incident.catalyst_event_id

    snapshot_before = _impacts(db, catalyst_id)["CRWV"]
    assert snapshot_before["impact_change_pct"] == pytest.approx(-6.13)
    assert snapshot_before["impact_observed_at_utc"] == BASE.isoformat(timespec="seconds")

    # 后续行情/异动继续更新同一个 Incident（更大的跌幅 + 更晚时间）
    later = _move(
        "freeze-2", symbol="CRWV", at=BASE + timedelta(minutes=10), change_5m_pct=-9.87
    )
    _ingest(service, later, db)
    updated_incident = get_active_incident(db, "CRWV")
    assert updated_incident is not None
    assert updated_incident.latest_change_pct == pytest.approx(-9.87)  # 当前值确实变了

    # 再次走一次调查（同一簇）→ 关系已存在，快照必须保持首次关联时的值
    service.apply_investigation_result(
        move=later,
        market_event=_market_event(move=later, catalyst_type="DIRECT", news_items=[item]),
        news_items=[item],
    )
    snapshot_after = _impacts(db, catalyst_id)["CRWV"]
    assert snapshot_after == snapshot_before  # 完全不变（含时间）
    assert snapshot_after["impact_change_pct"] == pytest.approx(-6.13)

    # API 也必须返回冻结值，而不是当前行情
    with _client(db) as client:
        listed = client.get("/api/catalyst-events").json()["events"][0]
        impact = {row["symbol"]: row for row in listed["symbol_impacts"]}["CRWV"]
        assert impact["impact_change_pct"] == pytest.approx(-6.13)
        assert impact["impact_observed_at_utc"] == BASE.isoformat(timespec="seconds")
        assert listed["symbols"] == ["CRWV"]  # 兼容字段仍在


def test_impact_snapshots_are_independent_per_symbol(tmp_path) -> None:
    """案例 2：多 affected symbols 各自保存独立快照与时间。"""
    db = tmp_path / "m7-impact-multi.db"
    init_db(db)
    service = _service(db)
    cluster = [
        _seed_news(db, "multi-1", "Verizon and Corning sign fiber supply agreement"),
        _seed_news(db, "multi-2", "Verizon Corning fiber deal expands network", source="Benzinga"),
    ]

    plan = [
        ("LITE", -4.20, 2),
        ("COHR", 3.10, 6),
        ("AAOI", 5.40, 9),
        ("GLW", None, 12),
    ]
    expected: dict[str, tuple[float | None, str]] = {}
    for symbol, change, minutes in plan:
        move = _move(
            f"multi-{symbol.lower()}",
            symbol=symbol,
            at=BASE + timedelta(minutes=minutes),
            change_5m_pct=change,
        )
        if change is None:
            # 明确构造“全部变化值都为空”的样本，验证优先级全空时为 null
            move = move.model_copy(update={"change_day_pct": None, "change_1m_pct": None})
        _ingest(service, move, db)
        service.apply_investigation_result(
            move=move,
            market_event=_market_event(move=move, catalyst_type="INDIRECT", news_items=cluster),
            news_items=cluster,
        )
        observed = BASE + timedelta(minutes=minutes)
        expected[symbol] = (
            None if change is None else change,
            observed.isoformat(timespec="seconds"),
        )

    with _client(db) as client:
        events = client.get("/api/catalyst-events").json()["events"]
    assert len(events) == 1  # 同一簇 → 一个 CatalystEvent
    impacts = {row["symbol"]: row for row in events[0]["symbol_impacts"]}
    assert sorted(impacts) == ["AAOI", "COHR", "GLW", "LITE"]
    for symbol, (change, observed_at) in expected.items():
        if change is None:
            assert impacts[symbol]["impact_change_pct"] is None
        else:
            assert impacts[symbol]["impact_change_pct"] == pytest.approx(change)
        assert impacts[symbol]["impact_observed_at_utc"] == observed_at
    # 各自独立：4 个时间戳互不相同
    timestamps = {row["impact_observed_at_utc"] for row in impacts.values()}
    assert len(timestamps) == 4


def test_impact_snapshot_keeps_null_without_guessing(tmp_path) -> None:
    """案例 3：源值为空 → 快照保持 null，不伪造、不用当前时间兜底。"""
    db = tmp_path / "m7-impact-null.db"
    init_db(db)
    service = _service(db)
    item = _seed_news(db, "null-news", "CRWV signs multi-year agreement")

    move = _move("null-1", symbol="CRWV", at=BASE, change_5m_pct=None)
    move = move.model_copy(update={"change_day_pct": None, "change_1m_pct": None})
    assert move.change_5m_pct is None and move.change_day_pct is None
    _ingest(service, move, db)
    service.apply_investigation_result(
        move=move,
        market_event=_market_event(move=move, catalyst_type="DIRECT", news_items=[item]),
        news_items=[item],
    )

    incident = get_active_incident(db, "CRWV")
    assert incident is not None
    assert incident.latest_change_pct is None  # 契约：全部为空则 null
    catalyst_id = incident.catalyst_event_id
    assert catalyst_id is not None

    row = _impacts(db, catalyst_id)["CRWV"]
    assert row["impact_change_pct"] is None
    # 时间来自 Incident 的真实 last_detected_at_utc（不是 null、也不是“现在”）
    assert row["impact_observed_at_utc"] == BASE.isoformat(timespec="seconds")

    with _client(db) as client:
        impact = client.get("/api/catalyst-events").json()["events"][0]["symbol_impacts"][0]
        assert impact["impact_change_pct"] is None
        assert impact["impact_observed_at_utc"] == BASE.isoformat(timespec="seconds")
