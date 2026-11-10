"""A bounded local daily edition inside the existing DB-only worker."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from app.alerts.store import destination_key


def due_day(now: datetime, previous: dict | None, *, zone: str, hour: int,
            startup: bool) -> str | None:
    local = now.astimezone(ZoneInfo(zone))
    day = local.date().isoformat()
    if previous is None:
        return day
    last_day = str(previous['local_day'])
    if last_day >= day:
        return None
    if local.hour >= hour:
        return day
    yesterday = (local.date() - timedelta(days=1)).isoformat()
    if startup and last_day < yesterday:
        return day
    return None


def _atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding='utf8')
    temporary.replace(path)


class DailyDigestService:
    def __init__(self, settings, store, *, generator=None):
        self.settings, self.store = settings, store
        self.root = Path(settings.daily_digest_output_dir)
        self.started = self.store.clock()
        self.startup = True
        self.task = None
        self.current = None
        self.retry_after = self.started
        self.generator = generator
        self.last_state = {'phase': 'STARTING'}

    def controls(self) -> tuple[bool, bool]:
        enabled = bool(self.settings.daily_digest_enabled)
        send = bool(self.settings.daily_digest_send_enabled)
        path = self.settings.daily_digest_control_path
        if path is not None:
            try:
                value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
                enabled = enabled and value.get('enabled') is True
                send = send and value.get('send_enabled') is True
            except (OSError, ValueError, TypeError):
                return False, False
        return enabled, enabled and send

    def status(self, phase: str, **detail) -> dict:
        self.last_state = {'phase': phase, 'observed_at_utc': self.store.clock().isoformat(),
                           'new_ai_calls': 0, 'new_history_requests': 0, **detail}
        _atomic_json(self.root / 'status.json', self.last_state)
        return self.last_state

    def excluded(self) -> set[str]:
        result = self.store.digest_excluded_article_ids()
        path = self.settings.daily_digest_exclusions_path
        if path is not None:
            value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
            ids = value.get('article_ids')
            if not isinstance(ids, list) or any(not isinstance(x, str) for x in ids):
                raise ValueError('invalid_previous_delivery_exclusions')
            result.update(ids)
        return result

    async def tick(self) -> dict:
        try:
            return await self._tick()
        except Exception as exc:
            self.retry_after = self.store.clock() + timedelta(minutes=5)
            # A local generation failure must not break the existing alert loop.
            try:
                return self.status('ISOLATED_FAILURE', error_class=type(exc).__name__)
            except OSError:
                return {'phase': 'ISOLATED_FAILURE', 'error_class': type(exc).__name__}

    async def _tick(self) -> dict:
        enabled, send = self.controls()
        if not enabled:
            return {'phase': 'DISABLED'}
        now = self.store.clock()
        if (now - self.started).total_seconds() < self.settings.daily_digest_startup_delay_seconds:
            return {'phase': 'WAITING_FIRST_SCAN'}
        if self.task is not None:
            if not self.task.done():
                return {'phase': 'GENERATING', 'edition_id': self.current['edition_id']}
            completed, self.task = self.task, None
            bundle = completed.result()
            edition = self.current
            if now.astimezone(ZoneInfo(self.settings.daily_digest_timezone)).date().isoformat() != edition['local_day']:
                return self.status('GENERATION_CROSSED_DAY', edition_id=edition['edition_id'])
            if set(bundle['source_ids']) & self.excluded():
                # A major alert won the race while the local research ran.
                return self.status('REGENERATE_AFTER_ALERT', edition_id=edition['edition_id'])
            metadata = {
                **edition, 'source_ids': bundle['source_ids'],
                'content_versions': bundle['content_versions'],
                'primary_symbols': bundle.get('primary_symbols', []),
                'as_of': bundle['as_of'], 'start': bundle['start'],
                'audit_path': str(edition['output_dir']), 'counts': bundle.get('counts', {}),
                'ai': bundle.get('ai', {}),
            }
            metadata.pop('output_dir', None)
            outbox_id = self.store.enqueue_digest(
                edition_id=edition['edition_id'], message_text=bundle['text'],
                destination=destination_key(self.settings.telegram_chat_id), metadata=metadata)
            _atomic_json(Path(edition['output_dir']) / 'READY.json', {
                'outbox_id': outbox_id, 'metadata': metadata, 'text': bundle['text'],
            })
            self.startup = False
            return self.status('GENERATED', edition_id=edition['edition_id'],
                               outbox_id=outbox_id, send_authorized=send,
                               source_count=len(bundle['source_ids']), audit_path=metadata['audit_path'])
        if now < self.retry_after:
            return self.last_state
        previous = self.store.last_digest_metadata()
        day = due_day(now, previous, zone=self.settings.daily_digest_timezone,
                      hour=self.settings.daily_digest_hour, startup=self.startup)
        if day is None:
            self.startup = False
            return {'phase': 'WAITING_NEXT_EDITION', 'last_edition_day': previous.get('local_day') if previous else None}
        zone = ZoneInfo(self.settings.daily_digest_timezone)
        local = now.astimezone(zone)
        start = (local - timedelta(days=1)).astimezone(timezone.utc)
        if previous and previous.get('as_of'):
            previous_end = datetime.fromisoformat(previous['as_of'])
            # A long outage is summarized once, with an explicit bounded range.
            start = max(previous_end, now - timedelta(days=7))
        excluded = self.excluded()
        edition_id = self.settings.daily_digest_timezone + ':' + day
        output = self.root / day / now.strftime('%H%M%S-%f')
        self.current = {'edition_id': edition_id, 'local_day': day,
                        'timezone': self.settings.daily_digest_timezone,
                        'trigger': 'startup' if self.startup else 'scheduled',
                        'output_dir': output,
                        'earlier_unreviewed_range': bool(previous and previous.get('as_of') and
                            datetime.fromisoformat(previous['as_of']) < start)}
        generator = self.generator
        if generator is None:
            from app.catchup.daily_material import generate_daily_bundle
            generator = generate_daily_bundle
        self.task = asyncio.create_task(asyncio.to_thread(
            generator, news_db=self.settings.database_path, state_db=self.settings.alert_state_path,
            config_dir=self.settings.config_dir, output_dir=output, as_of=now, start=start,
            excluded_article_ids=excluded, cached_ai_path=self.settings.daily_digest_cache_path,
        ), name='daily-digest-local-generation')
        return self.status('GENERATING', edition_id=edition_id, trigger=self.current['trigger'],
                           start=start.isoformat(), as_of=now.isoformat())

    def record_delivery(self, result: dict) -> None:
        if result.get('status') not in {'disabled', 'empty'} and result.get('reason') != 'digest_daily_limit_reached':
            self.status('DELIVERY_OBSERVED', delivery=result)

    async def stop(self) -> None:
        if self.task is not None:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
