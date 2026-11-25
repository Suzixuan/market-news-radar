"""Headless Telegram-first entry point.  Defaults to no AI and no sending."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter
from typing import Any

from app.alerts.adapters import resolve_ai_adapter
from app.alerts.decision import DecisionService, StaticDecisionAdapter
from app.alerts.headless import build_headless_sync
from app.alerts.store import AlertStore
from app.alerts.telegram import DeliveryStatus, TelegramSender, split_telegram_text
from app.alerts.worker import AlertWorker, format_alert_message
from app.alerts.policy import NotificationPolicy
from app.alerts.rules import UrgentRuleEngine
from app.alerts.session import safe_news_session
from app.core.config import Settings, load_relations, load_watchlist
from app.db.database import init_db, list_all_news_items_for_alerts, upsert_news_items
from app.models.news import NewsItem


def _print_json(payload: Any) -> None:
    """Emit machine-readable JSON on Windows consoles with legacy encodings."""
    print(json.dumps(payload, ensure_ascii=True, default=str), flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Market News Radar headless alert worker")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="reuse configured provider; never starts the web UI")
    run.add_argument("--once", action="store_true")
    run.add_argument(
        "--no-unknown-retry",
        action="store_true",
        help="leave delivery_unknown rows untouched instead of retrying them",
    )
    run.add_argument("--max-rounds", type=int, default=0)
    run.add_argument("--max-runtime-seconds", type=float, default=0,
                     help="optional bounded observation duration; 0 means continuous")
    run.add_argument(
        "--consume-existing-db",
        action="store_true",
        help="scan an already-updated market DB without starting another Provider sync",
    )
    replay = sub.add_parser("replay", help="offline fixture replay; no provider/AI/Telegram")
    replay.add_argument("--fixture", type=Path, required=True)
    replay.add_argument("--market-db", type=Path, required=True)
    replay.add_argument("--state-db", type=Path, required=True)
    dry_run = sub.add_parser(
        "dry-run",
        help="evaluate recent stored real news with rules; no Provider/AI/Telegram calls",
    )
    dry_run.add_argument("--market-db", type=Path, required=True)
    dry_run.add_argument("--state-db", type=Path, required=True)
    dry_run.add_argument("--hours", type=float, default=24.0)
    dry_run.add_argument("--example-limit", type=int, default=20)
    status = sub.add_parser("status", help="read local alert state only")
    status.add_argument("--state-db", type=Path)
    channel_test = sub.add_parser(
        "telegram-test",
        help="send exactly one explicit non-market test message, then edit it in place",
    )
    channel_test.add_argument(
        "--confirm-single-test-message",
        action="store_true",
        help="required guard for the one authorized external test write",
    )
    channel_test.add_argument("--state-db", type=Path)
    control = sub.add_parser(
        "control",
        aliases=["market-control"],
        help="change local market-delivery controls; never calls Telegram",
    )
    control.add_argument("--state-db", type=Path)
    control_action = control.add_subparsers(dest="control_action", required=True)
    kill_switch = control_action.add_parser("kill-switch")
    kill_switch.add_argument("state", choices=("on", "off"))
    mute = control_action.add_parser("mute")
    mute.add_argument("ticker")
    unmute = control_action.add_parser("unmute")
    unmute.add_argument("ticker")
    canary = control_action.add_parser("canary")
    canary.add_argument("state", choices=("arm", "disarm"))
    control_action.add_parser("show")
    return parser


def _sender(settings: Settings) -> TelegramSender | None:
    if not (
        settings.alert_mode == "live"
        and settings.telegram_send_enabled
        and settings.telegram_bot_token
        and settings.telegram_chat_id
    ):
        return None
    return TelegramSender(
        settings.telegram_bot_token.get_secret_value(), settings.telegram_chat_id
    )


def _worker(settings: Settings, store: AlertStore) -> AlertWorker:
    watchlist = load_watchlist(settings.config_dir)
    relations = load_relations(settings.config_dir)
    adapter = resolve_ai_adapter(settings)
    # Phase A accounting: one ai_call_log row per model call, purpose-tagged.
    if getattr(adapter, "adapter", None) is not None and hasattr(adapter.adapter, "call_sink"):
        adapter.adapter.call_sink = lambda record: store.record_ai_call(**record)
    decisions = DecisionService(
        adapter=adapter.adapter,
        enabled=settings.ai_evaluation_enabled or settings.ai_enabled,
        timeout_seconds=settings.ai_timeout_seconds,
        max_concurrency=settings.ai_max_concurrency,
        budget_authorizer=lambda tokens: store.reserve_ai_budget(
            call_limit=settings.ai_daily_call_limit,
            token_limit=settings.ai_daily_token_limit,
            tokens=tokens,
        ),
        symbol_context=watchlist.symbol_details,
        model_name=settings.ai_model,
        unavailable_reason=adapter.status,
        call_sink=lambda record: store.record_ai_call(**record),
    )
    rules = UrgentRuleEngine(watchlist, relations)
    policy = NotificationPolicy(
        rules=rules, ai=decisions,
        semantic_guard_enabled=settings.news_acquisition_guard_enabled,
    )
    return AlertWorker(
        news_db_path=settings.database_path,
        store=store,
        decisions=decisions,
        policy=policy,
        alert_mode=settings.alert_mode,
        telegram_sender=_sender(settings),
        telegram_chat_id=settings.telegram_chat_id,
        telegram_thread_id=settings.telegram_message_thread_id,
        display_timezone=settings.display_timezone,
        market_daily_limit=settings.telegram_market_daily_limit,
        muted_tickers=settings.telegram_market_mute_tickers,
        recap_guard_enabled=settings.news_recap_guard_enabled,
        event_evidence_enabled=settings.news_event_evidence_enabled,
        notification_recovery_cutoff_utc=settings.notification_recovery_cutoff_utc,
    )


def run_alert_control(action: str, state_db: Path | None) -> int:
    settings = Settings()
    store = AlertStore(state_db or settings.alert_state_path)
    store.initialize()
    if action == "kill-on":
        store.set_market_kill_switch(True)
    elif action == "kill-off":
        store.set_market_kill_switch(False)
    elif action.startswith("mute:"):
        store.mute_ticker(action.split(":", 1)[1])
    elif action.startswith("unmute:"):
        store.unmute_ticker(action.split(":", 1)[1])
    elif action == "canary-arm":
        store.arm_market_canary()
    elif action == "canary-disarm":
        store.disarm_market_canary()
    _print_json({"status": "ok", "market_controls": store.market_control_snapshot()})
    return 0


def _loop_sleep_seconds(settings: Settings, sync) -> float:
    local_scan = max(1.0, float(settings.alert_scan_interval_seconds))
    if sync is None:
        return local_scan
    return max(local_scan, float(sync.next_interval_seconds()))


async def drain_due_deliveries(worker, *, limit: int, renew_lease=None) -> list[dict]:
    results = []
    for _ in range(max(1, min(int(limit), 5))):
        if renew_lease is not None and not renew_lease():
            raise RuntimeError("alert worker lost its lease before delivery")
        result = await worker.deliver_due_once()
        results.append(result)
        if result.get("status") not in {"sent", "delivery_unknown", "blocked"}:
            break
        if result.get("reason") in {"kill_switch", "daily_limit_reached"}:
            break
    return results


async def run_headless(
    settings: Settings,
    *,
    once: bool,
    max_rounds: int,
    consume_existing_db: bool = False,
    max_runtime_seconds: float = 0,
    allow_unknown_retry: bool = True,
) -> int:
    init_db(settings.database_path)
    store = AlertStore(settings.alert_state_path, allow_unknown_retry=allow_unknown_retry)
    store.initialize()
    if settings.alert_mode == "off":
        _print_json({"mode": "off", "network_calls": 0, **store.snapshot()})
        return 0
    owner = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    lease_ttl = max(120, int(settings.alert_scan_interval_seconds * 2) + 60)
    if not store.acquire_lease("alert-worker", owner, ttl_seconds=lease_ttl):
        _print_json({"status": "already_running"})
        return 3
    sync = None
    registry = None
    if not consume_existing_db:
        sync, registry = build_headless_sync(settings)
    worker = _worker(settings, store)
    daily = None
    if settings.daily_digest_enabled:
        from app.catchup.daily_service import DailyDigestService
        daily = DailyDigestService(settings, store)
    store.recover_interrupted_sends()
    # Existing-DB consumers can baseline immediately. A self-synchronizing
    # worker must first complete its bounded startup backfill; otherwise those
    # historical rows look new and may create a cold-start notification burst.
    if sync is None and not store.baseline_complete():
        store.establish_baseline([] if settings.notification_recovery_cutoff_utc is not None
                                 else list_all_news_items_for_alerts(settings.database_path))
    rounds = 0
    started = perf_counter()
    def lifecycle(event: str, **fields: Any) -> None:
        print(json.dumps({"event": event, "pid": os.getpid(),
                          "at_utc": datetime.now(timezone.utc).isoformat(),
                          "mode": settings.alert_mode, "consume_existing_db": consume_existing_db,
                          "telegram_send_enabled": settings.telegram_send_enabled,
                          "ai_enabled": settings.ai_enabled or settings.ai_evaluation_enabled,
                          "rounds": rounds, **fields}), file=sys.stderr, flush=True)
    lifecycle("worker_started")
    enrichment_task = None
    def renew_delivery_lease():
        return store.acquire_lease("alert-worker", owner, ttl_seconds=lease_ttl)
    immediate_deliveries = []
    async def deliver_ready():
        result = await drain_due_deliveries(worker, limit=1, renew_lease=renew_delivery_lease)
        immediate_deliveries.extend(result)
        return result
    try:
        if sync is not None and sync.primary is not None:
            await sync.primary.connect()
        if sync is not None and sync.supplement is not None:
            await sync.supplement.connect()
        if sync is not None:
            for role, provider in getattr(sync, "extra_providers", {}).items():
                if not getattr(provider, "configured", True):
                    continue
                try:
                    await provider.connect()
                except Exception as exc:
                    registry.mark_failure(
                        role, reason_code=getattr(exc, "reason_code", None) or "provider_error",
                        error=f"{provider.name} connect failed ({type(exc).__name__})",
                    )
        while True:
            immediate_deliveries.clear()
            round_session = safe_news_session(
                datetime.now(timezone.utc),
                timezone_name=settings.display_timezone,
            )
            sync_result = (
                await sync.sync_once()
                if sync is not None
                else {"status": "existing_db_only", "network_calls": 0}
            )
            if not store.baseline_complete():
                scan_result = {
                    "baseline": store.establish_baseline(
                        list_all_news_items_for_alerts(settings.database_path)
                    ),
                    "news_received": 0,
                    "candidates": 0,
                    "rule_critical": 0,
                    "suppressed_as_old_or_commentary": 0,
                    "would_send": 0,
                    "deduped": 0,
                    "processing_latency_ms": 0,
                    "evaluated": 0,
                    "queued": 0,
                    "session": round_session,
                }
            else:
                # Widen AI coverage so rule-missed candidates are actually screened; the daily
                # budget authorizer still caps total spend.
                scan_result = await worker.scan_once(deliver_callback=deliver_ready, max_ai_evaluations=20)
            batch_limit = 5 if settings.telegram_market_daily_limit is None else settings.telegram_market_daily_limit
            deliveries = [*immediate_deliveries, *await drain_due_deliveries(worker, limit=batch_limit, renew_lease=renew_delivery_lease)]
            delivery = deliveries[0]
            enrichment = {"status": "ai_disabled" if not worker.decisions.available else "background"}
            if enrichment_task is not None and enrichment_task.done():
                try:
                    enrichment = enrichment_task.result()
                except Exception as exc:
                    enrichment = {"status": "isolated_failure", "error_class": type(exc).__name__}
                enrichment_task = None
            if enrichment_task is None and worker.decisions.available:
                enrichment_task = asyncio.create_task(worker.enrich_rule_fallbacks_once(limit=1))
            daily_state = await daily.tick() if daily is not None else {"phase": "DISABLED"}
            daily_delivery = {"status": "disabled"}
            if daily is not None:
                _, daily_send = daily.controls()
                try:
                    if not renew_delivery_lease():
                        raise RuntimeError("alert worker lost its lease before daily delivery")
                    daily_delivery = await worker.deliver_digest_once(
                        enabled=daily_send, timezone_name=settings.daily_digest_timezone)
                    daily.record_delivery(daily_delivery)
                except Exception as exc:
                    daily_delivery = {"status": "isolated_failure", "error_class": type(exc).__name__}
            rounds += 1
            provider_status = (
                registry.snapshot()
                if registry is not None
                else {"source": "existing_db", "network_calls": 0}
            )
            effective_mode = store.market_effective_mode(settings.alert_mode)
            store.heartbeat(mode=effective_mode, provider_status=provider_status)
            _print_json(
                {
                    "mode": settings.alert_mode,
                    "effective_mode": effective_mode,
                    "session": round_session,
                    "round": rounds,
                    "sync": sync_result,
                    "scan": scan_result,
                    "ai_enrichment": enrichment,
                    "delivery": delivery,
                    "deliveries": deliveries,
                    "daily_digest": daily_state,
                    "daily_digest_delivery": daily_delivery,
                    "providers": provider_status,
                    "news_overall_status": (
                        registry.overall_news_status()
                        if registry is not None and hasattr(registry, "overall_news_status")
                        else "existing_db_only"
                    ),
                    "state": store.snapshot(),
                }
            )
            if once or (max_rounds > 0 and rounds >= max_rounds) or (
                max_runtime_seconds > 0 and perf_counter() - started >= max_runtime_seconds
            ):
                break
            if not store.acquire_lease(
                "alert-worker", owner, ttl_seconds=lease_ttl
            ):
                raise RuntimeError("alert worker lost its single-instance lease")
            delay = _loop_sleep_seconds(settings, sync)
            if max_runtime_seconds > 0:
                delay = min(delay, max(0, max_runtime_seconds - (perf_counter() - started)))
            await asyncio.sleep(delay)
        lifecycle("worker_completed")
    except BaseException as exc:
        lifecycle("worker_failed", exception_type=type(exc).__name__)
        raise
    finally:
        if enrichment_task is not None:
            enrichment_task.cancel()
            try:
                await enrichment_task
            except (asyncio.CancelledError, Exception):
                pass
        if daily is not None:
            await daily.stop()
        if sync is not None:
            await sync.stop()
        store.release_lease("alert-worker", owner)
    return 0


async def replay_fixture(fixture: Path, market_db: Path, state_db: Path) -> int:
    raw = json.loads(fixture.read_text(encoding="utf-8"))
    items = [NewsItem.model_validate(item) for item in raw.get("items", [])]
    decisions = raw.get("decisions", {})
    init_db(market_db)
    store = AlertStore(state_db)
    store.initialize()
    store.establish_baseline([])
    upsert_news_items(market_db, items)
    service = DecisionService(
        adapter=StaticDecisionAdapter(decisions), enabled=True, timeout_seconds=1
    )
    worker = AlertWorker(
        news_db_path=market_db,
        store=store,
        decisions=service,
        alert_mode="shadow",
        telegram_sender=None,
        telegram_chat_id=None,
    )
    result = await worker.scan_once()
    _print_json({"replay": result, "state": store.snapshot()})
    return 0


async def dry_run_recent(
    market_db: Path,
    state_db: Path,
    *,
    hours: float = 24.0,
    example_limit: int = 20,
) -> int:
    started = perf_counter()
    settings = Settings(
        alert_mode="shadow",
        database_path=market_db,
        alert_state_path=state_db,
        ai_evaluation_enabled=False,
        ai_enabled=False,
        telegram_send_enabled=False,
    )
    init_db(settings.database_path)
    store = AlertStore(settings.alert_state_path)
    store.initialize()
    if not store.baseline_complete():
        store.establish_baseline([])
    worker = _worker(settings, store)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max(0.1, float(hours)))
    items = sorted(
        (
            item
            for item in list_all_news_items_for_alerts(settings.database_path)
            if item.published_at_utc >= cutoff
        ),
        key=lambda item: (item.published_at_utc, item.provider, item.id),
    )
    candidate_count = 0
    rule_critical_count = 0
    ai_evaluated_count = 0
    would_send_count = 0
    suppressed_count = 0
    deduped_count = 0
    examples: list[dict[str, Any]] = []
    for item in items:
        outcome = await worker.evaluate_item(item)
        candidate_count += int(outcome.rule.is_candidate)
        rule_critical_count += int(outcome.rule.is_critical)
        ai_evaluated_count += int(outcome.ai_evaluated)
        outbox_id = worker.persist_outcome(item, outcome)
        novelty_status = outcome.novelty.status if outcome.novelty else "not_applicable"
        suppressed_count += int(novelty_status in {"stale", "commentary"})
        deduped_count += int(novelty_status == "duplicate")
        # Count the post-policy, post-event-dedupe main notifications, not raw
        # rule matches. Shadow rows are persisted as suppressed and never sent.
        if outbox_id is None:
            if outcome.decision.action in {"BREAKING", "MATERIAL_UPDATE"}:
                deduped_count += 1
            continue
        would_send_count += 1
        if len(examples) < max(0, int(example_limit)):
            examples.append(
                {
                    "article_id": item.id,
                    "symbols": outcome.decision.primary_symbols,
                    "source": item.source,
                    "original_headline": item.title,
                    "published_at_utc": item.published_at_utc.isoformat(),
                    "provider_received_at_utc": (
                        item.provider_received_at_utc.isoformat()
                        if item.provider_received_at_utc
                        else None
                    ),
                    "our_ingested_at_utc": (
                        item.persisted_at_utc or item.fetched_at_utc
                    ).isoformat(),
                    "analysis_mode": outcome.decision.analysis_mode,
                    "rule_id": outcome.decision.rule_id,
                    "message": format_alert_message(
                        item,
                        outcome.decision,
                        observed_at=item.persisted_at_utc or item.fetched_at_utc,
                        display_timezone=settings.display_timezone,
                    ),
                }
            )
    result = {
        "mode": "shadow_dry_run",
        "window_hours": float(hours),
        "news_count": len(items),
        "candidate_count": candidate_count,
        "rule_critical_count": rule_critical_count,
        "ai_evaluated_count": ai_evaluated_count,
        "telegram_would_send_count": would_send_count,
        "suppressed_as_old_or_commentary_count": suppressed_count,
        "deduped_count": deduped_count,
        "processing_latency_ms": int(round((perf_counter() - started) * 1000)),
        "provider_network_calls": 0,
        "telegram_network_calls": 0,
        "examples": examples,
        "state": store.snapshot(),
        "latency_audit": store.latency_audit(limit=max(1, would_send_count)),
    }
    _print_json(result)
    return 0


async def run_telegram_channel_test(settings: Settings, state_db: Path | None) -> int:
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        _print_json({"status": "not_configured", "secrets_printed": False})
        return 2
    store = AlertStore(state_db or settings.alert_state_path)
    store.initialize()
    sender = TelegramSender(
        settings.telegram_bot_token.get_secret_value(),
        settings.telegram_chat_id,
    )
    base = (
        "🧪 Market News Radar 测试通知\n"
        "Telegram 通道正常\n"
        "本消息不是市场新闻\n\n"
        "测试链接：https://github.com/Suzixuan/us-stock-telegram-bot"
    )
    long_probe = "长文本分段验证。" * 600
    chunks = split_telegram_text(long_probe)
    split_verified = len(chunks) > 1 and "".join(chunks) == long_probe
    result = await sender.send_text(
        base,
        message_thread_id=settings.telegram_message_thread_id,
    )
    if result.status is not DeliveryStatus.SENT or len(result.receipts) != 1:
        _print_json(
            {
                "status": result.status.value,
                "sent_messages": len(result.receipts),
                "edit_succeeded": False,
                "long_text_split_verified": split_verified,
                "secrets_printed": False,
            }
        )
        return 4
    receipt = result.receipts[0]
    edited = await sender.edit_text(
        receipt.message_id,
        base + "\n\n编辑验证：同一条消息已更新",
    )
    edit_succeeded = edited.status is DeliveryStatus.SENT
    edited_at = edited.receipts[0].accepted_at if edit_succeeded and edited.receipts else None
    store.record_channel_test(
        message_id=receipt.message_id,
        sent_at_utc=receipt.accepted_at,
        edit_succeeded=edit_succeeded,
        edited_at_utc=edited_at,
        long_text_split_verified=split_verified,
    )
    _print_json(
        {
            "status": "sent_and_edited" if edit_succeeded else "sent_edit_failed",
            "sent_messages": 1,
            "message_id": receipt.message_id,
            "edit_succeeded": edit_succeeded,
            "long_text_split_verified": split_verified,
            "alert_mode_after": settings.alert_mode,
            "telegram_send_enabled_after": settings.telegram_send_enabled,
            "secrets_printed": False,
        }
    )
    return 0 if edit_succeeded else 5


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "status":
        settings = Settings()
        store = AlertStore(args.state_db or settings.alert_state_path)
        store.initialize()
        _print_json(store.snapshot())
        return 0
    if args.command == "replay":
        return asyncio.run(replay_fixture(args.fixture, args.market_db, args.state_db))
    if args.command == "dry-run":
        return asyncio.run(
            dry_run_recent(
                args.market_db,
                args.state_db,
                hours=args.hours,
                example_limit=args.example_limit,
            )
        )
    if args.command == "telegram-test":
        if not args.confirm_single_test_message:
            _print_json({"status": "confirmation_flag_required", "network_calls": 0})
            return 2
        return asyncio.run(run_telegram_channel_test(Settings(), args.state_db))
    if args.command in {"control", "market-control"}:
        if args.control_action == "kill-switch":
            action = f"kill-{args.state}"
        elif args.control_action == "mute":
            action = f"mute:{args.ticker}"
        elif args.control_action == "unmute":
            action = f"unmute:{args.ticker}"
        elif args.control_action == "canary":
            action = f"canary-{args.state}"
        else:
            action = "show"
        return run_alert_control(action, args.state_db)
    settings = Settings()
    return asyncio.run(
        run_headless(
            settings,
            once=args.once,
            max_rounds=args.max_rounds,
            consume_existing_db=args.consume_existing_db,
            max_runtime_seconds=args.max_runtime_seconds,
            allow_unknown_retry=not args.no_unknown_retry,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
