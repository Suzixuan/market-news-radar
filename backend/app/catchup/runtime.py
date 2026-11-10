"""Optional lifecycle hook for a future approved collector switch; never auto-loaded."""
from __future__ import annotations

from pathlib import Path
import sqlite3

from app.catchup.coordinator import CatchupCoordinator
from app.catchup.store import CatchupStore
from app.core.config import NewsConfig
from app.db.database import init_db
from app.services.provider_status import ProviderStatusRegistry
from app.services.watchlist_sync import WatchlistNewsSyncService


def research_sync(store: CatchupStore, *, symbols: list[str], clock=None, config=None,
                  deduper=None):
    init_db(store.market_path)
    return WatchlistNewsSyncService(config=config or NewsConfig(), mode="mock", primary=None,
                                   supplement=None, watchlist_symbols=symbols,
                                   db_path=store.market_path, registry=ProviderStatusRegistry(),
                                   clock=clock, deduper=deduper)


def attach_to_collector(collector, store: CatchupStore, *, enabled=False,
                        health_ok=False, clock=None):
    """Share existing instances/limiter/lock; caller schedules bounded idle ticks.

    This does not start providers, a backend, a task or a periodic worker.
    Stage B must explicitly approve the caller-side startup wiring.
    """
    if not enabled:
        return None
    if not health_ok or not collector.running:
        raise ValueError("healthy existing collector required")
    store.bind_mode("LIVE_PROVIDER")
    sync = research_sync(store, symbols=list(collector._symbols), clock=clock,
                         config=collector.config, deduper=collector.deduper)
    sync._sync_lock = collector._sync_lock
    providers = {p.name: p for p in (collector.primary, collector.supplement,
                                   *collector.extra_providers.values()) if p is not None}
    return CatchupCoordinator(store, sync, providers, clock=clock,
                              realtime_due=lambda: collector._sync_lock.locked()
                              or collector._wake.is_set())


def startup_plan(coordinator: CatchupCoordinator, *, initial_since, until,
                 overlap_hours=2):
    """Future startup caller supplies an approved bootstrap range, not news time.

    Returns the same unfinished job on repeated startup. The existing collector
    invokes tick(max_requests=1) between realtime rounds; no second loop starts.
    """
    symbols = sorted(set(coordinator.sync._symbols))
    scopes = {}
    for name in coordinator.providers:
        if name == "alpaca":
            size = coordinator.sync.config.alpaca_symbols_per_request
            scopes[name] = [",".join(symbols[i:i + size])
                            for i in range(0, len(symbols), size)]
        else:
            scopes[name] = symbols
    return coordinator.store.plan(scopes, initial_since=initial_since, until=until,
                                  overlap_hours=overlap_hours)


def read_formal_snapshot(path: Path, *, replay_epoch: str,
                         theme_id="MEMORY_STORAGE") -> dict | None:
    """Explicit original formal table, read-only; never manufactures inactive."""
    if not Path(path).is_file():
        return None
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        db.row_factory = sqlite3.Row
        try:
            row = db.execute(
                "SELECT state,updated_at_utc,replay_epoch,theme_id FROM tte_thesis "
                "WHERE replay_epoch=? AND theme_id=?", (replay_epoch, theme_id)).fetchone()
        except sqlite3.DatabaseError:
            try:
                # Existing continuous TTE checkpoint stores committed formal
                # engine output under shadow_thesis, not tte_thesis.
                row = db.execute(
                    "SELECT t.state,t.updated_at_utc,t.theme_id,t.generation "
                    "FROM shadow_thesis t JOIN shadow_observer o "
                    "ON o.theme_id=t.theme_id AND o.generation=t.generation "
                    "WHERE t.theme_id=?", (theme_id,)).fetchone()
            except sqlite3.DatabaseError:
                return None
            return {**dict(row), "replay_epoch": None,
                    "snapshot_kind": "committed_shadow_thesis",
                    "snapshot_path": str(Path(path).resolve()),
                    "read_only": True} if row else None
        return {**dict(row), "snapshot_path": str(Path(path).resolve()),
                "read_only": True} if row else None
