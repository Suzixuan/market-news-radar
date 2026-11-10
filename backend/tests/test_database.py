"""SQLite 初始化/迁移/读写测试（M1）。

覆盖：
- 目录可创建、可连接、可建表、可读写；
- schema/migration 幂等（重复 init_db 不报错、不重复建表）；
- MoveEvent 可读回、时间全部 UTC；
- 全部使用 tmp_path 临时库，不污染项目 data/market.db。
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.core.time import utc_now_iso
from app.db.database import (
    connect,
    init_db,
    insert_move_event,
    list_move_events,
    read_meta,
)
from app.models.event import MoveEvent


def _mk_event(symbol: str = "LITE") -> MoveEvent:
    now = datetime(2026, 9, 9, 15, 0, 0, tzinfo=timezone.utc)
    return MoveEvent(
        id=f"evt-{symbol}",
        symbol=symbol,
        detected_at_utc=now,
        price=103.0,
        direction="UP",
        move_type="RAPID",
        change_5m_pct=3.0,
        triggered_rules=["rapid_5m_up"],
        created_at_utc=now,
    )


def test_init_db_creates_dir_and_file(tmp_path) -> None:
    db_path = tmp_path / "nested" / "market.db"
    assert not db_path.parent.exists()
    init_db(db_path)
    assert db_path.parent.is_dir()
    assert db_path.is_file()


def test_meta_and_migration_tables_exist(tmp_path) -> None:
    db_path = tmp_path / "market.db"
    init_db(db_path)
    conn = connect(db_path)
    try:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        versions = [
            int(r["version"])
            for r in conn.execute("SELECT version FROM schema_migrations").fetchall()
        ]
    finally:
        conn.close()
    assert {
        "app_meta",
        "schema_migrations",
        "move_events",
        "news_items",
        "market_events",
        "incidents",
        "incident_move_events",
        "catalyst_events",
        "catalyst_event_news",
        "catalyst_event_symbols",
    }.issubset(tables)
    assert versions == [2, 3, 4, 5, 6]

    conn = connect(db_path)
    try:
        news_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(news_items)").fetchall()
        }
    finally:
        conn.close()
    assert {
        "source_updated_at_utc",
        "provider_received_at_utc",
        "persisted_at_utc",
        "content_version",
    }.issubset(news_columns)


def test_migration_idempotent(tmp_path) -> None:
    """重复 init_db 不报错、schema_migrations 不重复、业务表只建一次。"""
    db_path = tmp_path / "market.db"
    init_db(db_path)
    init_db(db_path)
    init_db(db_path)
    conn = connect(db_path)
    try:
        versions = [
            int(r["version"])
            for r in conn.execute("SELECT version FROM schema_migrations").fetchall()
        ]
        counts = {
            name: conn.execute(
                "SELECT count(*) AS c FROM sqlite_master "
                "WHERE type='table' AND name=?", (name,)
            ).fetchone()["c"]
            for name in ("move_events", "news_items", "market_events")
        }
    finally:
        conn.close()
    assert versions == [2, 3, 4, 5, 6]
    assert all(value == 1 for value in counts.values())


def test_read_write_roundtrip(tmp_path) -> None:
    db_path = tmp_path / "market.db"
    init_db(db_path)
    assert read_meta(db_path, "schema_version") == "6"
    assert read_meta(db_path, "initialized_at") is not None

    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO app_meta (key, value, updated_at) VALUES (?, ?, ?)",
            ("probe", "ok", utc_now_iso()),
        )
        conn.commit()
    finally:
        conn.close()
    assert read_meta(db_path, "probe") == "ok"


def test_move_event_roundtrip_and_utc(tmp_path) -> None:
    db_path = tmp_path / "market.db"
    init_db(db_path)
    event = _mk_event()
    insert_move_event(db_path, event)
    # 同 id 重复插入幂等
    insert_move_event(db_path, event)

    rows = list_move_events(db_path, limit=10)
    assert len(rows) == 1
    loaded = rows[0]
    assert loaded.id == event.id
    assert loaded.symbol == "LITE"
    assert loaded.direction == "UP"
    assert loaded.move_type == "RAPID"
    assert loaded.change_5m_pct == 3.0
    assert loaded.triggered_rules == ["rapid_5m_up"]
    # 时间全部 UTC（带 +00:00 时区）
    assert loaded.detected_at_utc.tzinfo is not None
    assert loaded.detected_at_utc.utcoffset().total_seconds() == 0
    assert loaded.created_at_utc.tzinfo is not None
    # 按 detected_at 倒序
    older = _mk_event(symbol="NVDA")
    older.detected_at_utc = datetime(2026, 9, 9, 14, 0, 0, tzinfo=timezone.utc)
    older.id = "evt-NVDA"
    insert_move_event(db_path, older)
    rows = list_move_events(db_path, limit=10)
    assert [r.symbol for r in rows] == ["LITE", "NVDA"]
