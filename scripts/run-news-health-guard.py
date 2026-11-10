"""One silent, bounded Windows task invocation; operational Telegram only."""
import argparse
import asyncio
import copy
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import sys


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, path)


async def run(args):
    root = args.config.resolve().parent
    cfg = json.loads(args.config.read_text(encoding='utf-8'))
    if not cfg.get('enabled'):
        return
    sys.path.insert(0, cfg['backend_path'])
    from app.alerts.health_guard import collect, plan
    deployment = json.loads(Path(cfg['deployment_config']).read_text(encoding='utf-8'))
    deployment['guard_enabled_since'] = cfg['enabled_since']
    state_path = root / 'state.json'
    state = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {}
    deployment['guard_tracked_versions'] = {**{key:value['version'] for key,value in state.get('pending_versions', {}).items()}, **state.get('incident_pending', {})}
    snapshot = collect(deployment)
    now = datetime.now(timezone.utc)
    working = state if args.send else copy.deepcopy(state)
    text = plan(working, snapshot, now)
    report = dict(at_utc=now.isoformat(), dry_run=not args.send, snapshot=snapshot,
                  planned_message=text, delivered=False)
    if args.send:
        save(state_path, working)
    if text and args.send:
        from dotenv import load_dotenv
        load_dotenv(deployment['environment_file'], override=False)
        from app.core.config import Settings
        from app.alerts.telegram import TelegramSender
        settings = Settings()
        logging.getLogger('httpx').setLevel(logging.WARNING)
        logging.getLogger('httpcore').setLevel(logging.WARNING)
        try:
            from app.alerts.telegram import DEFAULT_CHUNK_LIMIT
            if len(text)>DEFAULT_CHUNK_LIMIT:
                raise ValueError('operational_message_exceeds_single_message_limit')
            sender = TelegramSender(settings.telegram_bot_token.get_secret_value(), settings.telegram_chat_id, timeout=10)
            result = await sender.send_text(text)
            working['delivery'] = result.status.value
            report.update(delivered=result.ok, delivery=result.status.value,
                          message_ids=[r.message_id for r in result.receipts])
        except Exception as exc:
            working['delivery'] = 'delivery_unknown'
            report.update(delivery='delivery_unknown', error_type=type(exc).__name__)
        save(state_path, working)
    save(root / ('last-check.json' if args.send else 'dry-run.json'), report)
    if text and args.send:
        with (root / 'notifications.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(report, ensure_ascii=False) + '\n')
    print(json.dumps(dict(at_utc=now.isoformat(), dry_run=not args.send,
                         planned=bool(text), delivered=report['delivered'])))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--send', action='store_true')
    args = parser.parse_args()
    root = args.config.resolve().parent
    # Task Scheduler IgnoreNew plus an OS lock also protects manual invocations.
    lock = (root / 'guard.lock').open('a+b')
    try:
        import msvcrt
        lock.seek(0)
        if not lock.read(1):
            lock.write(b'0'); lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return
        try:
            asyncio.run(run(args))
        except Exception as exc:
            # Never log a credential-bearing request URL or configuration value.
            save(root / 'last-error.json', dict(at_utc=datetime.now(timezone.utc).isoformat(), error_type=type(exc).__name__))
            raise SystemExit(2)
        finally:
            lock.seek(0); msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        lock.close()


if __name__ == '__main__':
    main()
