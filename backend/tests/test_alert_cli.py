from __future__ import annotations

import asyncio
import json
import pytest
from datetime import datetime, timezone
from pathlib import Path

from app.alerts.cli import _loop_sleep_seconds, replay_fixture, run_headless
from app.alerts.store import AlertStore
from app.core.config import Settings
from app.db.database import upsert_news_items
from app.models.news import NewsItem


FIXTURE = Path(__file__).parent / "fixtures" / "telegram_replay.json"


def test_optional_observation_duration_finishes_with_lifecycle_evidence(tmp_path, capsys):
    settings = Settings(alert_mode="shadow", database_path=tmp_path / "news.db",
                        alert_state_path=tmp_path / "state.db")
    assert asyncio.run(run_headless(settings, once=False, max_rounds=0,
                                   consume_existing_db=True, max_runtime_seconds=.000001)) == 0
    captured = capsys.readouterr()
    rounds = [json.loads(line) for line in captured.out.splitlines()]
    events = [json.loads(line) for line in captured.err.splitlines()]
    assert len(rounds) == 1
    assert [e["event"] for e in events] == ["worker_started", "worker_completed"]
    assert events[-1]["rounds"] == 1
    assert events[-1]["telegram_send_enabled"] is False


def test_worker_exception_records_type_and_releases_lease(tmp_path, monkeypatch, capsys):
    settings = Settings(alert_mode="shadow", database_path=tmp_path / "news.db",
                        alert_state_path=tmp_path / "state.db")
    async def fail(self):
        raise RuntimeError("private provider details must not appear in lifecycle")
    monkeypatch.setattr("app.alerts.cli.AlertWorker.scan_once", fail)
    with pytest.raises(RuntimeError):
        asyncio.run(run_headless(settings, once=True, max_rounds=1, consume_existing_db=True))
    captured = capsys.readouterr()
    events = [json.loads(line) for line in captured.err.splitlines()]
    assert events[-1]["event"] == "worker_failed"
    assert events[-1]["exception_type"] == "RuntimeError"
    assert "private provider details" not in captured.err
    assert AlertStore(settings.alert_state_path).acquire_lease("alert-worker", "next-worker")


def test_off_mode_starts_no_provider_ai_telegram_or_web(tmp_path, monkeypatch) -> None:
    def forbidden(*args, **kwargs):
        raise AssertionError("off mode must not build a provider or make network calls")

    monkeypatch.setattr("app.alerts.cli.build_headless_sync", forbidden)
    settings = Settings(
        alert_mode="off",
        database_path=tmp_path / "market.db",
        alert_state_path=tmp_path / "state.db",
        config_dir=Path(__file__).parents[2] / "config",
    )
    assert asyncio.run(run_headless(settings, once=True, max_rounds=1)) == 0
    snapshot = AlertStore(settings.alert_state_path).snapshot()
    assert snapshot["articles"] == 0
    assert snapshot["outbox"] == {}


def test_offline_replay_is_shadow_only_and_creates_no_pending_send(tmp_path, capsys) -> None:
    market = tmp_path / "market.db"
    state = tmp_path / "state.db"
    assert asyncio.run(replay_fixture(FIXTURE, market, state)) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["replay"]["baseline"] == 0
    assert output["replay"]["evaluated"] == 2
    assert output["replay"]["news_received"] == 2
    assert output["replay"]["queued"] == 0
    assert output["state"]["outbox"] == {"expired_or_suppressed": 1}
    assert output["state"]["review_pending"] == 0


def test_existing_db_mode_never_builds_a_second_provider(tmp_path, monkeypatch) -> None:
    def forbidden(*args, **kwargs):
        raise AssertionError("existing-db mode must not start a Provider")

    monkeypatch.setattr("app.alerts.cli.build_headless_sync", forbidden)
    settings = Settings(
        alert_mode="shadow",
        database_path=tmp_path / "market.db",
        alert_state_path=tmp_path / "state.db",
        config_dir=Path(__file__).parents[2] / "config",
    )
    assert (
        asyncio.run(
            run_headless(
                settings,
                once=True,
                max_rounds=1,
                consume_existing_db=True,
            )
        )
        == 0
    )
    assert AlertStore(settings.alert_state_path).snapshot()["provider_status"] == {
        "network_calls": 0,
        "source": "existing_db",
    }


def test_provider_polling_never_uses_shorter_local_alert_scan_interval() -> None:
    class Sync:
        def next_interval_seconds(self) -> float:
            return 120.0

    settings = Settings(alert_scan_interval_seconds=15.0)
    assert _loop_sleep_seconds(settings, Sync()) == 120.0
    assert _loop_sleep_seconds(settings, None) == 15.0


def test_self_sync_baselines_after_startup_backfill_without_evaluating_history(
    tmp_path, monkeypatch
) -> None:
    settings = Settings(
        alert_mode="shadow",
        database_path=tmp_path / "market.db",
        alert_state_path=tmp_path / "state.db",
        config_dir=Path(__file__).parents[2] / "config",
    )
    historical = NewsItem(
        id="alpaca:startup-history",
        provider="alpaca",
        provider_id="startup-history",
        source="Reuters",
        title="NVDA historical startup backfill",
        normalized_title="nvda historical startup backfill",
        published_at_utc=datetime(2026, 9, 24, 12, tzinfo=timezone.utc),
        related_symbols=["NVDA"],
        fetched_at_utc=datetime(2026, 9, 25, 6, tzinfo=timezone.utc),
    )

    class Sync:
        primary = None
        supplement = None

        async def sync_once(self):
            upsert_news_items(settings.database_path, [historical])
            return {"written": 1}

        async def stop(self):
            return None

    class Registry:
        def snapshot(self):
            return []

    monkeypatch.setattr(
        "app.alerts.cli.build_headless_sync", lambda _settings: (Sync(), Registry())
    )
    assert asyncio.run(run_headless(settings, once=True, max_rounds=1)) == 0
    store = AlertStore(settings.alert_state_path)
    assert store.snapshot()["articles"] == 1
    assert store.snapshot()["review_pending"] == 0
    with store.connect() as conn:
        row = conn.execute(
            "SELECT decision_action FROM article_state WHERE article_id=?",
            (historical.id,),
        ).fetchone()
    assert row["decision_action"] == "BASELINE"
