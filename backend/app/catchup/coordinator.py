"""Bounded resumable work, reusing the original synchronizer's persistence."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime

from app.catchup.models import utc
from app.catchup.store import CatchupStore, single_owner
from app.db.database import list_news_items_by_ids, list_news_identity_matches
from app.models.news import canonical_url
from app.providers.errors import ProviderError


class CatchupCoordinator:
    def __init__(self, store: CatchupStore, sync, providers: dict, *, clock=None,
                 realtime_due=lambda: False, after_persist=None, before_query=None):
        if sync.db_path.resolve() != store.market_path.resolve():
            raise ValueError("catchup must target isolated research NewsRepository")
        self.store, self.sync, self.providers = store, sync, providers
        self.clock = clock or (lambda: datetime.now().astimezone())
        self.realtime_due = realtime_due
        self.after_persist = after_persist
        self.before_query = before_query

    async def tick(self, job: str, *, max_requests: int = 4) -> dict:
        if not 1 <= max_requests <= 100:
            raise ValueError("bounded request budget required")
        with single_owner(self.store.lock_path):
            for _ in range(max_requests):
                if self.realtime_due():
                    break
                now = utc(self.clock())
                row = self.store.due(job, now)
                if row is None:
                    break
                provider = self.providers.get(row["provider"])
                method = getattr(provider, "fetch_history_page", None)
                if method is None:
                    self.store.unsupported(row)
                    continue
                try:
                    if self.before_query:
                        self.before_query(row)
                    self.store.record_attempt(row, now)
                    # Serialize the whole history page with the existing live
                    # collector. Release immediately after the bounded request.
                    async with self.sync._sync_lock:
                        page = await method(
                            row["scope"].split(","),
                            since=datetime.fromisoformat(row["start"]),
                            until=datetime.fromisoformat(row["end"]), cursor=row["cursor"])
                    # Current discovery is at local commit time, never at publication.
                    committed = utc(self.clock())
                    lo, hi = datetime.fromisoformat(row['start']), datetime.fromisoformat(row['end'])
                    in_window = tuple(i for i in page.items if lo <= i.published_at_utc <= hi
                                      and i.published_at_utc <= committed
                                      and (i.source_updated_at_utc is None or i.source_updated_at_utc <= committed))
                    if len(in_window) != len(page.items):
                        page = replace(page, items=in_window,
                                       rejected=page.rejected+len(page.items)-len(in_window),
                                       reason='source_time_outside_authorized_window')
                    items = [i.model_copy(update={"persisted_at_utc": committed})
                             for i in page.items]
                    async with self.sync._sync_lock:
                        matches = list_news_identity_matches(self.sync.db_path, items)
                        prior = {i.id: i for i in list_news_items_by_ids(
                            self.sync.db_path, [r["id"] for r in matches])}
                        urls = {canonical_url(i.url): i.id for i in prior.values() if canonical_url(i.url)}
                        versions = []
                        accepted = deduped = 0
                        persisted_items = []
                        for item in items:
                            old = prior.get(item.id)
                            same = old is not None and old.content_version() == item.content_version()
                            # Original persisted_at is identity-first, NOT version-first.
                            # After a crash a changed version may already be stored
                            # with the old identity timestamp. Use a safe current
                            # upper bound unless this exact version was journaled.
                            known = self.store.known_version(item.id, item.content_version()) or committed
                            if old is not None and old.persisted_at_utc:
                                item = item.model_copy(update={"persisted_at_utc": old.persisted_at_utc})
                            persisted_items.append(item)
                            versions.append((item, known))
                            duplicate = same or (old is None and canonical_url(item.url) in urls)
                            deduped += int(duplicate)
                            accepted += int(not duplicate)
                            prior[item.id] = item
                            if canonical_url(item.url):
                                urls[canonical_url(item.url)] = item.id
                        self.sync._persist(
                            persisted_items, since=datetime.fromisoformat(row["start"]))
                    # A crash here leaves cursor unchanged; retry is safe with original upsert.
                    if self.after_persist:
                        self.after_persist()
                    self.store.page_committed(row, page, now=committed, accepted=accepted,
                                              deduped=deduped, versions=versions)
                except ProviderError as exc:
                    self.store.error(row, now=utc(self.clock()), reason=exc.reason_code,
                                     delay=exc.retry_after_seconds)
                except (OSError, TimeoutError):
                    self.store.error(row, now=utc(self.clock()), reason="timeout", delay=None)
                except Exception:
                    # No completion advance. Keep arbitrary error details out of the journal.
                    self.store.error(row, now=utc(self.clock()), reason="provider_error", delay=None)
                await asyncio.sleep(0)
        return self.store.coverage(job)
