"""Headless article scanner, decision processor, message formatter and outbox worker."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter
from typing import Any, Iterable
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from app.alerts.decision import AlertDecision, DecisionService, explicitly_mentioned_symbols
from app.alerts.novelty import (
    EventNoveltyGate,
    PriorStoryEvidence,
    story_family,
)
from app.alerts.policy import NotificationPolicy, PolicyOutcome
from app.alerts.rules import RuleAssessment
from app.alerts.session import safe_news_session
from app.alerts.store import AlertStore, OutboxItem, destination_key, normalize_tickers
from app.alerts.telegram import TelegramSender, split_telegram_text
from app.db.database import (
    count_news_observations,
    list_all_news_items_for_alerts,
    list_news_observation_sources,
    list_news_items,
    list_news_items_by_ids,
    save_verified_moomoo_body,
)
from app.models.news import NewsItem


_STORY_TOKEN_RE = re.compile(r"[a-z0-9]+")
_PROJECT_ANCHOR_RE = re.compile(r"\bproject\s+([a-z0-9][a-z0-9-]{2,})\b", re.IGNORECASE)
_STORY_STOP_WORDS = {
    "after", "and", "are", "but", "company", "concerns", "data", "for",
    "from", "has", "have", "its", "new", "news", "on", "report", "reports",
    "said", "says", "stock", "that", "the", "this", "to", "update", "with",
}


def _story_tokens(item: NewsItem) -> set[str]:
    return {
        token
        for token in _STORY_TOKEN_RE.findall(f"{item.title} {item.raw_text or ''}".lower())
        if len(token) > 2 and token not in _STORY_STOP_WORDS
    }


def _story_anchors(item: NewsItem) -> set[str]:
    text = f"{item.title} {item.raw_text or ''}"
    anchors = {f"project:{match.lower()}" for match in _PROJECT_ANCHOR_RE.findall(text)}
    anchors.update(
        f"amount:{amount.lower().replace(' ', '')}"
        for amount in re.findall(
            r"(?:\$|usd\s*)\d+(?:\.\d+)?\s*(?:million|billion|m|bn|b)?",
            text,
            flags=re.IGNORECASE,
        )
    )
    return anchors


def _same_rule_story(left: NewsItem, right: NewsItem, *, symbol_context=None) -> bool:
    """Conservative rolling-story match used only to bridge clock/date boundaries."""
    from app.alerts.breaking_evidence import extract_event, fact_identity
    left_fact, right_fact = extract_event(left), extract_event(right)
    concrete = left_fact and right_fact and left_fact.eligible and right_fact.eligible
    if concrete:
        if left_fact.kind != right_fact.kind:
            return False
        def roles(fact):
            def normalized_entity(name):
                name = re.sub(r"(?:,?\s+(?:Inc\.?|Incorporated|Corp\.?|Corporation|Ltd\.?|Limited|PLC))+$", "", name, flags=re.I)
                return re.sub(r"[^a-z0-9]", "", name.casefold())
            def identity(name):
                normalized = normalized_entity(name)
                for symbol, detail in (symbol_context or {}).items():
                    aliases = detail.get("aliases", [])
                    if isinstance(aliases, str):
                        aliases = [aliases]
                    if any(normalized == normalized_entity(str(alias))
                           for alias in [symbol, detail.get("company", ""), *aliases] if alias):
                        return symbol
                return normalized
            return tuple((role, identity(name)) for role, name in fact.actors)
        if roles(left_fact) != roles(right_fact):
            return False
        if (left_fact.kind in {'financing_plan','bond_orderbook'}
                and left_fact.evidence_field == right_fact.evidence_field == 'title'):
            # Publisher wording is not a new issuance or a new order book.
            def terms(fact):
                from app.alerts.breaking_evidence import money_zh
                currency = 'EUR' if '欧元债券' in fact.quote else 'USD' if '美元债券' in fact.quote else None
                return fact.stage,currency,tuple(money_zh(v) for v in fact.money)
            if terms(left_fact) == terms(right_fact):
                return True
        if left_fact.kind == "company_acquisition" or fact_identity(left_fact) == fact_identity(right_fact):
            return True
        if left_fact.kind == "issuer_offering" and left_fact.stage != right_fact.stage:
            def instrument(fact):
                return tuple(token for token in ("at-the-market", "common stock", "depositary shares") if token in fact.quote.casefold())
            if instrument(left_fact) and instrument(left_fact) == instrument(right_fact) and set(left_fact.money) & set(right_fact.money):
                return True
    if left.url and right.url and left.url == right.url:
        return True
    anchors = _story_anchors(left) & _story_anchors(right)
    if anchors and (not concrete or any(a.startswith("project:") for a in anchors)):
        return True
    left_tokens = _story_tokens(left)
    right_tokens = _story_tokens(right)
    if not left_tokens or not right_tokens:
        return False
    overlap = left_tokens & right_tokens
    union = left_tokens | right_tokens
    containment = len(overlap) / min(len(left_tokens), len(right_tokens))
    return len(overlap) >= 4 and (len(overlap) / len(union) >= 0.4 or containment >= 0.6)


def build_event_id(item: NewsItem, decision: AlertDecision) -> str:
    symbol = decision.primary_symbols[0] if decision.primary_symbols else "UNKNOWN"
    # The model's evidence-bound fact summary is closer to subject + action +
    # object than a publisher headline.  It therefore lets three differently
    # worded reprints converge while distinct facts for one ticker remain
    # separate. This is ordinary duplicate suppression, not an exactly-once
    # guarantee.
    if decision.analysis_mode == "rule_fallback":
        # Rules deliberately produce conservative, templated fact summaries.
        # Group the two overlapping project-execution rules into one PT-day
        # story family so "force majeure" and "data-center delay" coverage of
        # the same event cannot create two main Telegram notifications. The day
        # keeps a later independent event from being suppressed forever.
        family = (
            "project_execution"
            if decision.rule_id in {"force_majeure", "data_center_delay_cancel"}
            else decision.rule_id or decision.event_type
        )
        local_day = item.published_at_utc.astimezone(
            ZoneInfo("America/Los_Angeles")
        ).date().isoformat()
        fact = f"rule:{family}:{local_day}"
        from app.alerts.breaking_evidence import extract_event, fact_identity
        evidence = extract_event(item)
        if evidence and evidence.eligible:
            scope = hashlib.sha256(repr(fact_identity(evidence)).encode("utf-8")).hexdigest()[:24]
            fact += f"|{evidence.kind}|{scope}"
    else:
        fact = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", decision.new_fact_zh.lower())
    if not fact:
        fact = re.sub(
            r"\b(update|updated|breaking|exclusive|report|reports|reported)\b",
            " ",
            item.normalized_title,
            flags=re.IGNORECASE,
        )
        fact = " ".join(fact.split())
    raw = f"{symbol}|{decision.event_type}|{fact[:300]}".encode("utf-8")
    return "evt:" + hashlib.sha256(raw).hexdigest()[:24]


def _zh_similarity(a: str, b: str) -> float:
    """Character 2-gram Jaccard; cheap and good enough for same-event re-reports."""
    def grams(text: str) -> set[str]:
        flat = re.sub(r'\s+', '', text or '')
        return {flat[i:i + 2] for i in range(len(flat) - 1)}

    ga, gb = grams(a), grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / min(len(ga), len(gb))


STAGE_WORDS = ('签约', '签署', '完成', '交割', '获批', '批准', '上调', '下调', '撤回',
               '终止', '取消', '交付', '定价', '上市', '召回', '罢免', '辞职', '任命')


def _carries_new_stage(new_fact: str, prior_facts: list[str] | None) -> bool:
    """True only when the update announces a genuinely new stage of the same event.

    A second report of the same launch with one extra price is not an update; moving
    from pre-order to on-sale, or from talks to signing, is.
    """
    text = new_fact or ''
    prior_text = ' '.join(prior_facts or [])
    for word in STAGE_WORDS:
        if word in text and word not in prior_text:
            return True
    return False



STALE_PUSH_HOURS = 24

ACTION_GROUPS = (
    ('辞职', '辞任', '辞去', '离任', '卸任', '退出', 'resign', 'step down', 'steps down'),
    ('复职', '回归', '重任', '重返', 'reinstat'),
    ('回购', 'buyback', 'repurchase'),
    ('分红', '派息', 'dividend'),
    ('收购', '并购', 'acquisition', 'merger', 'buyout'),
    ('起诉', '诉讼', 'lawsuit', 'class action', 'sued'),
    ('上调', '下调', 'guidance', 'outlook'),
)


def _shared_action(text_a: str, text_b: str) -> bool:
    """True when both texts describe the same kind of action."""
    low_a, low_b = (text_a or '').lower(), (text_b or '').lower()
    for group in ACTION_GROUPS:
        if any(word in low_a for word in group) and any(word in low_b for word in group):
            return True
    return False



def format_alert_message(
    item: NewsItem,
    decision: AlertDecision,
    *,
    observed_at: datetime,
    display_timezone: str = "America/Los_Angeles",
    editorial_output: dict | None = None,
) -> str:
    if editorial_output is not None:
        from app.catchup.editorial import format_validated_notice
        # Explicit editorial callers must satisfy the same market fact contract.
        text = format_validated_notice(item, editorial_output, observed_at)
        from app.alerts.breaking_evidence import queued_message_error
        error = queued_message_error(item, decision, text)
        if error:
            raise ValueError(error)
        return text
    if decision.action in {"BREAKING", "MATERIAL_UPDATE"}:
        from app.alerts.breaking_evidence import render_notice
        return render_notice(item, decision)
    raise ValueError("non_notification_decision_has_no_phone_message")


class AlertWorker:
    def __init__(
        self,
        *,
        news_db_path: Path,
        store: AlertStore,
        decisions: DecisionService,
        policy: NotificationPolicy | None = None,
        alert_mode: str,
        telegram_sender: TelegramSender | None = None,
        telegram_chat_id: str | None = None,
        telegram_thread_id: int | None = None,
        display_timezone: str = "America/Los_Angeles",
        novelty_gate: EventNoveltyGate | None = None,
        clock=None,
        market_daily_limit: int | None = None,
        muted_tickers: Iterable[str] = (),
        recap_guard_enabled: bool = False,
        event_evidence_enabled: bool = False,
        notification_recovery_cutoff_utc: datetime | None = None,
    ) -> None:
        self.news_db_path = Path(news_db_path)
        self.store = store
        self.decisions = decisions
        self.policy = policy
        self.alert_mode = alert_mode
        self.telegram_sender = telegram_sender
        self.telegram_chat_id = telegram_chat_id
        self.telegram_thread_id = telegram_thread_id
        self.display_timezone = display_timezone
        self.novelty_gate = novelty_gate or EventNoveltyGate()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        if market_daily_limit is not None and int(market_daily_limit) < 0:
            raise ValueError("market_daily_limit must be non-negative or None")
        self.market_daily_limit = (
            None if market_daily_limit is None else int(market_daily_limit)
        )
        self.recovery_started_at = self.clock()
        self.muted_tickers = normalize_tickers(muted_tickers)
        self.recap_guard_enabled = recap_guard_enabled
        self.event_evidence_enabled = event_evidence_enabled
        if notification_recovery_cutoff_utc is not None and notification_recovery_cutoff_utc.utcoffset() is None:
            raise ValueError('notification recovery cutoff must include timezone')
        self.notification_recovery_cutoff_utc = notification_recovery_cutoff_utc
        self._scan_evidence: list[NewsItem] | None = None
        self._rule_cache: dict[tuple[str, str], RuleAssessment] = {}
        self._resolved_event_ids: dict[tuple[str, str], str] = {}
        self._last_observation_count = -1

    def _recovery_history(self, item: NewsItem) -> bool:
        # A fixed, explicitly approved boundary after loss of the delivery ledger.
        # It never advances on reboot and is not a rolling news-age filter.
        return self._recovery_time_state(item) == 'history'

    def _recovery_time_state(self, item: NewsItem) -> str:
        cutoff=self.notification_recovery_cutoff_utc
        if cutoff is None:return 'eligible'
        if item.source_updated_at_utc is not None:
            return 'history' if item.source_updated_at_utc < cutoff else 'eligible'
        if (item.provider_metadata or {}).get('published_time_precision')=='date':
            # A date with unknown timezone is an interval, never a midnight instant.
            day=item.published_at_utc.replace(hour=0,minute=0,second=0,microsecond=0)
            earliest=day-timedelta(hours=14)
            latest=day+timedelta(days=1,hours=12)
            if latest<=cutoff:return 'history'
            if earliest>=cutoff:return 'eligible'
            return 'unknown'
        return 'history' if item.published_at_utc < cutoff else 'eligible'

    def _resolved_recovery_time_gaps(self, items: list[NewsItem]) -> set[str]:
        if self.notification_recovery_cutoff_utc is None:return set()
        available={item.id:item for item in items}
        resolved=set()
        with self.store.connect() as db:
            rows=db.execute("SELECT article_id,decision_json FROM article_state WHERE decision_action='REVIEW_PENDING'").fetchall()
        for row in rows:
            try:reason=json.loads(row['decision_json'] or '{}').get('reason_if_not_pushed') or ''
            except (TypeError,ValueError):continue
            item=available.get(row['article_id'])
            if reason.startswith('recovery_cutoff_time_unknown:') and item and self._recovery_time_state(item)!='unknown':
                resolved.add(item.id)
        return resolved

    async def scan_once(self, *, limit: int | None = None, deliver_callback=None, max_ai_evaluations: int | None = None) -> dict[str, int | str]:
        started = perf_counter()
        session = safe_news_session(
            self.clock(), timezone_name=self.display_timezone
        )
        items = (
            list_all_news_items_for_alerts(self.news_db_path)
            if limit is None
            else list_news_items(self.news_db_path, limit=limit)
        )
        if self.notification_recovery_cutoff_utc is not None and not self.store.baseline_complete():
            self.store.establish_baseline([])
        if not self.store.baseline_complete():
            return {
                "baseline": self.store.establish_baseline(
                    list_all_news_items_for_alerts(self.news_db_path)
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
                "session": session,
            }
        evaluated = 0
        queued = 0
        candidates = 0
        rule_critical = 0
        suppressed = 0
        would_send = 0
        deduped = 0
        versions = self.store.article_versions()
        resolved_time_gaps=self._resolved_recovery_time_gaps(items)
        history = [item for item in items if item.id not in versions and self._recovery_history(item)]
        if history:
            self.store.establish_baseline(history)
        for item in items:
            if item.id in resolved_time_gaps and self._recovery_history(item):
                self.store.record_decision(item=item,
                    decision=AlertDecision(action='SILENT',reason_if_not_pushed='before_fixed_recovery_start:precise_time_resolved'),
                    event_id=self.store.event_id_for_article(item.id),message_text=None,
                    destination=destination_key(self.telegram_chat_id),enqueue=False,
                    ai_started_at=None,ai_finished_at=None,
                    evaluation_started_at=self.clock(),evaluation_finished_at=self.clock())
        if self.event_evidence_enabled:
            self._scan_evidence = items
        pending = [item for item in items if (versions.get(item.id) != item.content_version() or item.id in resolved_time_gaps) and not self._recovery_history(item)]
        pending.sort(key=lambda item: (item.provider_metadata.get("mnr_collection_mode") not in {"startup_catchup","historical_backfill"}, item.source_updated_at_utc or item.published_at_utc,
                                       item.persisted_at_utc or item.fetched_at_utc), reverse=True)
        fast = {}
        def priority_order():
            deferred = []
            from app.alerts.breaking_evidence import extract_event
            for candidate in pending:
                evidence = extract_event(candidate)
                fast[candidate.id] = bool(evidence and evidence.eligible and self._assess_rules(candidate).is_critical)
                if fast[candidate.id]:
                    yield candidate
                else:
                    deferred.append(candidate)
            yield from deferred
        ai_evaluations = 0
        for item in priority_order():
            if (max_ai_evaluations is not None and ai_evaluations >= max_ai_evaluations
                    and self.decisions.available and not fast.get(item.id, False)):
                continue
            item = await self._prepare_item_for_evaluation(item)
            outcome = await self.evaluate_item(item)
            ai_evaluations += int(outcome.ai_evaluated)
            outbox_id = self.persist_outcome(item, outcome)
            outbox_status = (
                self.store.outbox_status(outbox_id) if outbox_id is not None else None
            )
            if outbox_id is not None and deliver_callback is not None:
                await deliver_callback()
            evaluated += 1
            candidates += int(outcome.rule.is_candidate)
            rule_critical += int(outcome.rule.is_critical)
            novelty_status = outcome.novelty.status if outcome.novelty else "not_applicable"
            suppressed += int(novelty_status in {"stale", "commentary"})
            deduped += int(novelty_status == "duplicate")
            if outbox_id is not None:
                would_send += 1
            elif outcome.decision.action in {"BREAKING", "MATERIAL_UPDATE"}:
                deduped += 1
            queued += int(outbox_status == "pending" and self.alert_mode == "live")
        observation_count = count_news_observations(self.news_db_path)
        reviewed=await self._review_new_local_evidence(items) if self.event_evidence_enabled else 0
        self._scan_evidence=None
        if evaluated or observation_count != self._last_observation_count:
            self.store.merge_observation_sources(
                list_news_observation_sources(self.news_db_path)
            )
            self._last_observation_count = observation_count
        return {
            "baseline": 0,
            "news_received": evaluated,
            "candidates": candidates,
            "rule_critical": rule_critical,
            "suppressed_as_old_or_commentary": suppressed,
            "would_send": would_send,
            "deduped": deduped,
            "processing_latency_ms": int(round((perf_counter() - started) * 1000)),
            "evaluated": evaluated,
            "queued": queued,
            "pending_reviewed": reviewed,
            "session": session,
        }

    async def process_item(self, item: NewsItem) -> str | None:
        item = await self._prepare_item_for_evaluation(item)
        outcome = await self.evaluate_item(item)
        return self.persist_outcome(item, outcome)

    async def _prepare_item_for_evaluation(self, item: NewsItem) -> NewsItem:
        if item.provider != "moomoo" or (item.raw_text or "").strip():
            return item
        from app.alerts.breaking_evidence import extract_event
        from app.services.moomoo_body import enrich_title_only

        fact = extract_event(item)
        if fact and fact.eligible:
            return item
        if not self._context_symbols(item) and not self._assess_rules(item).is_critical:
            return item
        try:
            recovered = await enrich_title_only(item, self.news_db_path)
            if recovered.raw_text and save_verified_moomoo_body(self.news_db_path, item, recovered):
                return recovered
            metadata = recovered.provider_metadata
            if recovered.raw_text:
                probe = dict(metadata.get("mnr_content_probe", {}))
                if probe.get("evidence_level") == "full" and not probe.get("text_truncated"):
                    probe["content_status"] = "source_version_not_current"
                metadata = {**metadata, "mnr_content_probe": probe}
            return item.model_copy(update={"provider_metadata": metadata})
        except Exception as exc:
            logging.getLogger(__name__).warning("Moomoo source verification failed: %s", type(exc).__name__)
            return item.model_copy(update={"provider_metadata": {
                **item.provider_metadata,
                "mnr_content_probe": {"url": item.url, "content_status": "probe_failed",
                                      "evidence_level": "none"},
            }})

    def _context_symbols(self, item: NewsItem) -> list[str]:
        context = self.policy.rules.watchlist.symbol_details if self.policy else self.decisions.symbol_context
        assessed = self._assess_rules(item).candidate_symbols
        hints = list(dict.fromkeys([*item.query_symbols, *assessed]))
        matched = explicitly_mentioned_symbols(item, hints, symbol_context=context)
        return list(dict.fromkeys([*item.related_symbols, *(s for s in hints if s.upper() in matched)]))

    async def review_pending_once(self, *, article_ids: Iterable[str] | None = None,
                                  limit: int = 20) -> list[tuple[NewsItem, PolicyOutcome]]:
        """Bounded read-only re-evaluation, including unchanged source versions.

        Callers may inspect or persist results explicitly in an isolated replay.
        This entry never resets versions, enqueues messages or invokes a sender.
        """
        if not 1 <= limit <= 100:
            raise ValueError('pending_review_limit_must_be_1_to_100')
        if self.decisions.available:
            raise ValueError('pending_review_requires_free_rule_mode')
        selected = list(dict.fromkeys(article_ids)) if article_ids is not None else None
        if selected is not None and len(selected)>100:
            raise ValueError('pending_review_id_limit_is_100')
        if selected == []:
            return []
        with self.store.connect() as conn:
            where = ' AND article_id IN ('+','.join('?' for _ in selected)+')' if selected is not None else ''
            rows = conn.execute("SELECT article_id FROM article_state WHERE decision_action='REVIEW_PENDING'"+where+
                                ' ORDER BY evaluation_finished_at_utc,article_id LIMIT ?', [*(selected or []),limit]).fetchall()
        ids = [row['article_id'] for row in rows]
        items = list_news_items_by_ids(self.news_db_path, ids)
        return [(item, await self.evaluate_item(item)) for item in items]

    async def evaluate_item(self, item: NewsItem) -> PolicyOutcome:
        # Per-article reviewer memory; never let a previous article's verdict leak in.
        self._last_review = {}
        ai_started = self.clock()
        context_symbols = self._context_symbols(item)
        # Tiering: no candidate symbol -> cheap screen first (industry / macro rows).
        # Editorial shapes (buy/sell questions, "why is it moving", gossip) never claim a
        # fact, so they can never gain evidence; dismissing them here keeps the review
        # backlog for rows that are genuinely missing proof.
        try:
            from app.alerts.non_event import classify_non_event
            from app.alerts.decision import review_pending
            non_event = classify_non_event(item.title, item.raw_text)
            if non_event:
                dismissed = review_pending(f'non_event:{non_event}').model_copy(
                    update={'action': 'SILENT',
                            'reason_if_not_pushed': f'non_event:{non_event}'})
                return PolicyOutcome(decision=dismissed, rule=RuleAssessment(candidate_symbols=()),
                                     ai_evaluated=False, novelty=None,
                                     evaluation_started_at=self.clock(),
                                     evaluation_finished_at=self.clock())
        except Exception:
            logging.getLogger(__name__).info('non-event filter skipped; full evaluation continues')
        try:
            if self.decisions.available and not context_symbols:
                from app.alerts.decision import build_decision_payload, review_pending
                watch = self.policy.rules.watchlist.symbol_details if self.policy else self.decisions.symbol_context
                screen_payload = build_decision_payload(item, previous_facts=[], symbol_context=watch)
                screen = await self.decisions.screen(screen_payload)
                if screen is not None and str(screen.get('action', '')).upper() != 'BREAKING':
                    screened = review_pending('screen_not_material').model_copy(
                        update={'action': 'SILENT', 'reason_if_not_pushed': 'screen:no_candidate_symbol'})
                    return PolicyOutcome(decision=screened, rule=RuleAssessment(candidate_symbols=()),
                                         ai_evaluated=True, novelty=None,
                                         evaluation_started_at=self.clock(), evaluation_finished_at=self.clock())
        except Exception:
            logging.getLogger(__name__).info('screen pass skipped; full evaluation continues')
        previous = self.store.previous_facts(context_symbols, limit=5)
        # NOTE 2026-11-16: the title-only screen layer was removed. It silently dropped
        # 32 candidates in 4h before the model ever saw them - exactly the rule-based
        # filtering the product must not do. Every candidate now reaches the model.
        if self.policy is not None:
            assessment = self._assess_rules(item)
            novelty = None
            if assessment.is_critical:
                provisional = self.policy.rules.fallback_decision(
                    item, assessment, ai_reason="novelty_precheck"
                )
                event_id = self._resolve_rule_event_id(item, assessment, provisional)
                self._resolved_event_ids[(item.id, item.content_version())] = event_id
                prior_story = self._prior_story_evidence(
                    item=item,
                    assessment=assessment,
                    event_id=event_id,
                )
                novelty = self.novelty_gate.assess(
                    item,
                    is_rule_critical=True,
                    prior_story=prior_story,
                    observed_at=item.persisted_at_utc or item.fetched_at_utc or ai_started,
                )
                # "Previously disclosed" describes the plan; today's completion
                # can be a new stage. Retain the original Story identity/dedup.
                from app.alerts.breaking_evidence import extract_event, fact_identity
                from app.alerts.novelty import NoveltyAssessment
                fact = extract_event(item)
                if fact and fact.eligible:
                    previous_items = list_news_items_by_ids(
                        self.news_db_path, [p.article_id for p in prior_story
                            if p.article_id != item.id or not self.store.article_needs_evaluation(item)])
                    previous_events = [f for old in previous_items if (f := extract_event(old)) and f.eligible]
                    if any(fact_identity(fact) == fact_identity(old) for old in previous_events):
                        novelty = NoveltyAssessment("duplicate", "same_source_bound_event_facts",
                                                    novelty.material_fact_keys, ())
                    elif fact.kind == "company_acquisition" and any(
                        old.kind == fact.kind and old.actors == fact.actors and old.stage != fact.stage
                        for old in previous_events
                    ) and novelty.status not in {"stale", "too_old"}:
                        stage_key = "status:acquisition_" + fact.stage
                        novelty = NoveltyAssessment("material_update", "source_bound_acquisition_stage_changed",
                            tuple(dict.fromkeys([*novelty.material_fact_keys, stage_key])), (stage_key,))
                    elif novelty.status in {"commentary", "duplicate"} and fact.stage == "completed":
                        stage_key = "status:offering_completed"
                        prior_completed = any(stage_key in p.material_fact_keys for p in prior_story) or any(
                            old.kind == fact.kind and old.stage == "completed" for old in previous_events)
                        if not prior_completed:
                            novelty = NoveltyAssessment(
                                "material_update" if prior_story else "new_fact",
                                "source_bound_completion_is_new_stage",
                                tuple(dict.fromkeys([*novelty.material_fact_keys, stage_key])),
                                (stage_key,),
                            )
                later_reason = self._known_later_stage(item) if fact and fact.eligible and not self.event_evidence_enabled else None
                if later_reason:
                    novelty = NoveltyAssessment("duplicate" if later_reason == "superseded_by_later_known_stage" else "review_pending", later_reason,
                                                novelty.material_fact_keys, ())
                elif (fact and fact.eligible and fact.kind == "service_outage"
                      and item.published_at_utc < self.recovery_started_at):
                    novelty = NoveltyAssessment("review_pending", "recovered_outage_current_status_unknown",
                                                novelty.material_fact_keys, ())
                if self.event_evidence_enabled:
                    from app.alerts.novelty import compare_evidence
                    state = compare_evidence(item,self._local_evidence(item),context=self.policy.rules.watchlist.symbol_details,
                                             now=self.clock(),notified_ids={p.article_id for p in prior_story})
                    if state is not None:
                        # Existing commentary suppression stays unless there is a
                        # concrete new stage/terms or known contradiction.
                        if novelty.reason=='recovered_outage_current_status_unknown':
                            novelty=replace(novelty,evidence_state=state.evidence_state)
                        elif state.status!='new_fact' or novelty.status not in {'commentary','duplicate','stale','review_pending'}:
                            novelty=state
                        else:
                            novelty=replace(novelty,evidence_state=state.evidence_state)
            outcome = await self.policy.evaluate(
                item,
                previous_facts=previous,
                assessment=assessment,
                novelty=novelty,
            )
        else:
            decision = await self.decisions.evaluate(item, previous_facts=previous)
            outcome = PolicyOutcome(
                decision=decision,
                rule=RuleAssessment(candidate_symbols=()),
                ai_evaluated=self.decisions.available,
            )
        ai_finished = self.clock()
        decision = outcome.decision
        # Freshness gate: a backfilled article can carry a new persisted_at but old
        # published_at (msg659: published 11-18, collected 11-25, shipped at 165h).
        # Anything older than the window is recorded but not pushed as breaking news.
        if decision.action in {'BREAKING', 'MATERIAL_UPDATE'} and item.published_at_utc is not None:
            age_hours = (self.clock() - item.published_at_utc).total_seconds() / 3600
            if age_hours > STALE_PUSH_HOURS:
                # A materially new stage may still ship; a recap may not. msg661 was a
                # 165h-old CNBC recap that slipped through as MATERIAL_UPDATE.
                if decision.action == 'BREAKING' or not _carries_new_stage(decision.new_fact_zh, previous):
                    # Old news must not auto-ship, but it must not be silently dropped
                    # either: park it for explicit review so a genuine backfilled event
                    # can still be recovered by a human or a later pass.
                    decision = decision.model_copy(update={
                        'action': 'REVIEW_PENDING',
                        'reason_if_not_pushed': f'stale_backfill:{int(age_hours)}h'})
                    logging.getLogger(__name__).info('stale backfill parked: %.1fh %s',
                                                     age_hours, item.title[:60])
        if decision.action in {'BREAKING', 'MATERIAL_UPDATE'} and self.decisions.available:
            try:
                duplicate = await self._ai_recent_duplicate(item, decision)
                if duplicate and decision.action == 'BREAKING':
                    decision = decision.model_copy(update={
                        'action': 'SILENT',
                        'reason_if_not_pushed': 'duplicate_event_ai:' + duplicate})
                elif duplicate and not _carries_new_stage(decision.new_fact_zh, previous):
                    # A "material update" that repeats the same event without a new figure
                    # or stage is not an update at all.
                    decision = decision.model_copy(update={
                        'action': 'SILENT',
                        'reason_if_not_pushed': 'duplicate_update_without_new_fact:' + duplicate})
            except Exception:
                logging.getLogger(__name__).info('same-event check unavailable')
        if (item.provider == "moomoo" and not (item.raw_text or "").strip()
                and decision.action in {"BREAKING", "MATERIAL_UPDATE"}):
            from app.alerts.breaking_evidence import review_breaking

            context = self.policy.rules.watchlist.symbol_details if self.policy else self.decisions.symbol_context
            decision, _ = review_breaking(item, decision, symbol_context=context)
        if (decision.action == 'BREAKING' and decision.analysis_mode == 'ai'
                and self.decisions.available and decision.reason_if_not_pushed is None):
            decision = await self._independent_review(item, decision, previous)
        if (self.decisions.available and decision.action in {'BREAKING', 'MATERIAL_UPDATE'}
                and decision.analysis_mode == 'rule_fallback'):
            # The rule decided to notify; let the model write the trader-facing copy so
            # a bond issue or a split reads like an event, not like a template.
            try:
                upgrade = await self.decisions.evaluate_with_status(
                    item, previous_facts=previous, purpose='upgrade')
                better = upgrade.decision
                if better.analysis_mode == 'ai' and better.why_it_matters_zh:
                    decision = decision.model_copy(update={
                        'new_fact_zh': better.new_fact_zh or decision.new_fact_zh,
                        'why_it_matters_zh': better.why_it_matters_zh,
                        'fact_detail_zh': better.fact_detail_zh or decision.fact_detail_zh,
                        'uncertainty_zh': better.uncertainty_zh or decision.uncertainty_zh,
                        'analysis_mode': 'ai',
                    })
            except Exception:
                logging.getLogger(__name__).warning('rule copy upgrade failed; template kept')
        if (self.event_evidence_enabled and decision.action=='REVIEW_PENDING'
                and decision.reason_if_not_pushed=='fact_gap:subject_action_object_or_stage_unresolved'):
            filing=item.filing_type or (match[1] if (match:=re.search(r'\|\s*(424B5|425|8-K|FWP)\s*:',item.title,re.I)) else None)
            if filing and not item.accession_number:
                gap='filing_identity_and_content_unverified'
            elif not item.raw_text:
                gap='source_content_missing'
            else:
                gap='source_action_or_stage_unresolved'
            probe=item.provider_metadata.get('mnr_content_probe',{})
            if (isinstance(probe,dict) and probe.get('url')==item.url
                    and probe.get('content_status')=='javascript_gate'):
                gap+=':javascript_gate'
            decision=decision.model_copy(update={'reason_if_not_pushed':'fact_gap:'+gap})
        if self.recap_guard_enabled:
            try:
                from app.alerts.discovery import apply_recap_guard
                decision = apply_recap_guard(item, decision, enabled=True)
            except Exception:
                pass
        return PolicyOutcome(
            decision=decision,
            rule=outcome.rule,
            ai_evaluated=outcome.ai_evaluated,
            novelty=outcome.novelty,
            evaluation_started_at=ai_started,
            evaluation_finished_at=ai_finished,
        )

    def persist_outcome(self, item: NewsItem, outcome: PolicyOutcome) -> str | None:
        if self._recovery_history(item):
            self.store.establish_baseline([item])
            return None
        from app.alerts.breaking_evidence import review_breaking
        context = self.policy.rules.watchlist.symbol_details if self.policy else self.decisions.symbol_context
        decision, _ = review_breaking(item, outcome.decision, symbol_context=context)
        if decision.action == 'BREAKING' and not self.decisions.available:
            # AI unavailable: fall back to the coarse company anchor.
            duplicate_of = self._recent_duplicate(item, decision)
            if duplicate_of:
                decision = decision.model_copy(update={
                    'action': 'SILENT',
                    'reason_if_not_pushed': 'duplicate_recent_event:' + duplicate_of,
                })
        # Final evidence gate: the source text must support the specific fact we are about
        # to publish. This is the check that was missing when a 0-character moomoo body
        # produced a BREAKING notice whose own fact text admitted "正文为空" (2026-11-27).
        #
        # If the gate itself breaks, the row must PARK. Failing open here would restore
        # exactly the silent bypass this gate exists to close (PM finding 2026-11-29).
        if decision.action in {'BREAKING', 'MATERIAL_UPDATE'}:
            try:
                from app.alerts.evidence_gate import source_supports_decision
                allowed, gate_reason = source_supports_decision(item, decision)
            except Exception as exc:
                allowed = False
                gate_reason = 'gate_error:' + type(exc).__name__
                logging.getLogger(__name__).warning(
                    'evidence gate failed on %s: %s', item.id[:44], type(exc).__name__)
            if not allowed:
                decision = decision.model_copy(update={
                    'action': 'REVIEW_PENDING',
                    'reason_if_not_pushed': 'evidence_gate:' + gate_reason,
                })
                logging.getLogger(__name__).info(
                    'evidence gate parked %s: %s', item.id[:44], gate_reason)
        if decision.action in {'BREAKING','MATERIAL_UPDATE'} and self._recovery_time_state(item)=='unknown':
            # Do not widen the user's one-time history exclusion, or falsely archive
            # a potentially new fact. A precise source update can resolve this gap.
            # A date-only source cannot prove the publication instant; if the row was
            # first collected after the approved recovery boundary, ship it as a lead
            # and label the date uncertainty instead of parking it forever.
            collected_after_cutoff = (
                self.notification_recovery_cutoff_utc is not None
                and item.persisted_at_utc is not None
                and item.persisted_at_utc >= self.notification_recovery_cutoff_utc
            )
            if collected_after_cutoff:
                extra = '来源只给出日期、未给出具体发布时间；具体时刻以原文为准。'
                uncertainty = (decision.uncertainty_zh + ' ' + extra).strip() if decision.uncertainty_zh else extra
                decision = decision.model_copy(update={'uncertainty_zh': uncertainty})
            else:
                decision=decision.model_copy(update={'action':'REVIEW_PENDING',
                    'reason_if_not_pushed':'recovery_cutoff_time_unknown:source_date_has_no_publication_instant'})
        evaluation_finished = outcome.evaluation_finished_at or self.clock()
        evaluation_started = outcome.evaluation_started_at or evaluation_finished
        event_id: str | None = None
        message: str | None = None
        if decision.action in {"BREAKING", "MATERIAL_UPDATE"}:
            decision = self._apply_copy_gate(item, decision)
        if decision.action in {"BREAKING", "MATERIAL_UPDATE"}:
            event_id = (
                self.store.event_id_for_article(item.id)
                if decision.action == "MATERIAL_UPDATE"
                else None
            ) or self._resolved_event_ids.get(
                (item.id, item.content_version())
            ) or build_event_id(item, decision)
            message = format_alert_message(
                item,
                decision,
                observed_at=item.fetched_at_utc,
                display_timezone=self.display_timezone,
            )
        elif outcome.rule.is_critical and outcome.novelty is not None and self.policy is not None:
            # Even suppressed reprints/commentary belong to a deterministic
            # story. Persist that relation so later articles compare against
            # every observed fact, not only facts that generated an outbox row.
            provisional = self.policy.rules.fallback_decision(
                item, outcome.rule, ai_reason="novelty_observation"
            )
            event_id = self._resolved_event_ids.get(
                (item.id, item.content_version())
            ) or build_event_id(item, provisional)
        try:
            review_info = getattr(self, '_last_review', None) or {}
            # review.verdict already carries the NOT_EXECUTED: prefix when the model did
            # not produce a readable verdict, so downstream reads one unambiguous string.
            self.store.record_judgement(
                article_id=item.id, action=decision.action,
                analysis_mode=decision.analysis_mode, new_fact=decision.new_fact_zh or '',
                event_key=event_id,
                review_verdict=review_info.get('verdict'),
                review_issues=review_info.get('issues') or [])
            self.store.record_verification(
                article_id=item.id,
                subject='/'.join(decision.primary_symbols or []),
                role=str(decision.event_type or ''),
                stage=str(decision.status_label or ''),
                amount='', unit='',
                basis=('confirmed' if decision.status_label == '已确认' else 'second_hand'),
                evidence_quote=decision.new_fact_zh or '',
                published_at_utc=item.published_at_utc.isoformat() if item.published_at_utc else None,
                first_seen_at_utc=(item.persisted_at_utc.isoformat() if item.persisted_at_utc else None),
                story_id=event_id)
        except Exception:
            logging.getLogger(__name__).info('judgement memory write skipped')
        can_send = (
            self.store.market_effective_mode(self.alert_mode) == "live"
            and self.telegram_sender is not None
        )
        return self.store.record_decision(
            item=item,
            decision=decision,
            event_id=event_id,
            message_text=message,
            destination=destination_key(self.telegram_chat_id),
            enqueue=can_send,
            ai_started_at=evaluation_started if outcome.ai_evaluated else None,
            ai_finished_at=evaluation_finished if outcome.ai_evaluated else None,
            evaluation_started_at=evaluation_started,
            evaluation_finished_at=evaluation_finished,
            novelty=outcome.novelty,
            muted_tickers=self.muted_tickers,
        )

    async def _independent_review(self, item: NewsItem, decision: AlertDecision,
                                  previous: list[str]) -> AlertDecision:
        """Second model pass may only correct the send decision, never the sender chain."""
        adapter = getattr(self.decisions, 'adapter', None)
        key = getattr(adapter, 'key', None)
        if key is None:
            return decision
        try:
            from app.alerts.independent_review import review_decision
            review = await review_decision(
                api_key=key, item=item,
                budget_authorizer=getattr(self.decisions, 'budget_authorizer', None),
                decision_text={'action': decision.action, 'symbols': decision.primary_symbols,
                               'new_fact': decision.new_fact_zh,
                               'why': decision.why_it_matters_zh,
                               'detail': decision.fact_detail_zh},
                previous_facts=previous,
                on_call=self._record_ai_call)
            summary = '; '.join(f"{issue.field}:{issue.problem[:40]}" for issue in review.issues[:2])
            # Record WHETHER the review ran and WHAT it concluded as two separate facts.
            # A verdict of "support" alone cannot distinguish "the model agreed" from "the
            # call was truncated / refused and a fallback filled the field"
            # (PM finding 2026-11-29: five live rows showed truncated + support at the
            # same second).
            self._last_review = {
                'executed': review.executed,
                'outcome': review.outcome,
                'verdict': review.stored_verdict(),
                'issues': [issue.model_dump() for issue in review.issues],
                'duplicate_of': review.duplicate_of,
                'fallback_reason': review.outcome if not review.executed else None,
            }
            if review.verdict == 'downgrade':
                return decision.model_copy(update={
                    'action': 'SILENT',
                    'reason_if_not_pushed': 'independent_review_downgrade:' + (summary or 'material_issue')})
            if review.verdict == 'needs_evidence':
                return decision.model_copy(update={
                    'action': 'REVIEW_PENDING',
                    'reason_if_not_pushed': 'independent_review_needs_evidence:' + (summary or 'unverifiable')})
            return decision
        except Exception:
            # The reviewer never produced a verdict; say so instead of leaving a blank that
            # later reads like "support".
            from app.alerts.independent_review import ReviewResult
            self._last_review = {'executed': False,
                                 'outcome': 'exception',
                                 'verdict': 'NOT_EXECUTED:exception',
                                 'issues': [],
                                 'duplicate_of': 'review_exception',
                                 'fallback_reason': 'review_exception'}
            logging.getLogger(__name__).info('independent review unavailable; first pass kept')
            return decision

    def _record_ai_call(self, record: dict) -> None:
        """One ai_call_log row per model call; accounting must not break the worker."""
        try:
            record = dict(record)
            record.pop("detail", None)
            self.store.record_ai_call(**record)
        except Exception:
            logging.getLogger(__name__).info('ai call accounting skipped')

    def _apply_copy_gate(self, item: NewsItem, decision: AlertDecision) -> AlertDecision:
        """Repair notice copy before queueing; style must not drop a real event.

        Order: pass -> strip filler and re-render -> short sourced fact (rule template)
        -> REVIEW_PENDING only when even a short fact notice cannot be built.
        """
        if decision.action not in {"BREAKING", "MATERIAL_UPDATE"}:
            return decision
        if decision.analysis_mode != "ai":
            return decision
        from app.alerts.notice_guard import notice_quality_error, strip_filler

        def render(candidate: AlertDecision) -> str | None:
            try:
                return format_alert_message(item, candidate, observed_at=item.fetched_at_utc,
                                            display_timezone=self.display_timezone)
            except Exception:
                return None

        message = render(decision)
        if message is not None and notice_quality_error(
                message, analysis_mode=decision.analysis_mode) is None:
            return decision
        repaired = decision.model_copy(update={
            "new_fact_zh": strip_filler(decision.new_fact_zh),
            "why_it_matters_zh": strip_filler(decision.why_it_matters_zh),
            "fact_detail_zh": strip_filler(decision.fact_detail_zh),
            "uncertainty_zh": strip_filler(decision.uncertainty_zh),
        })
        repaired_message = render(repaired)
        if repaired_message is not None and notice_quality_error(
                repaired_message, analysis_mode="ai") is None:
            return repaired
        from app.alerts.breaking_evidence import extract_event
        fact = extract_event(item)
        if fact is not None and fact.eligible and (repaired.new_fact_zh or fact.headline):
            fallback = repaired.model_copy(update={
                "analysis_mode": "rule_fallback",
                "why_it_matters_zh": "",
                "fact_detail_zh": "",
            })
            fallback_message = render(fallback)
            if fallback_message is not None and notice_quality_error(
                    fallback_message, analysis_mode="rule_fallback") is None:
                logging.getLogger(__name__).info('copy gate: short fact fallback used')
                return fallback
        reason = notice_quality_error(repaired_message or message or "",
                                      analysis_mode="ai") or "unknown"
        logging.getLogger(__name__).info('copy gate: not repairable %s', reason)
        return repaired.model_copy(update={
            "action": "REVIEW_PENDING",
            "reason_if_not_pushed": "quality_not_repairable:" + reason,
        })

    async def _ai_recent_duplicate(self, item: NewsItem, decision: AlertDecision) -> str | None:
        """Ask the model whether this fact repeats an event already sent to the user.

        Company-anchored string matching either misses the same event written differently
        or suppresses a genuinely different event from the same company; the model reads
        both written facts instead.
        """
        symbols = set(decision.primary_symbols or ())
        if not symbols:
            return None
        adapter = getattr(self.decisions, 'adapter', None)
        if adapter is None or not hasattr(adapter, 'same_event'):
            return None
        cutoff = (self.clock() - timedelta(hours=24)).isoformat()
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT id, decision_json FROM outbox WHERE channel='telegram' "
                # delivery_unknown means the message may already be visible to the user;
                # excluding it let NVDA notify six times in one morning.
                "AND status IN ('accepted', 'pending', 'sending', 'delivery_unknown') "
                "AND created_at_utc>=?",
                (cutoff,)).fetchall()
        priors = []
        for row in rows:
            try:
                prior = json.loads(row['decision_json'] or '{}')
            except (TypeError, ValueError):
                continue
            if not (symbols & set(prior.get('primary_symbols') or ())):
                continue
            fact = (prior.get('new_fact_zh') or '').strip()
            if fact:
                priors.append((str(row['id']), fact))
        if not priors:
            return None
        new_text = decision.new_fact_zh or item.title
        # NOTE 2026-11-18: the extra same_event model call was removed to cut AI spend.
        # The reviewer already answers "is this a repeat?" in its own call; this function
        # now only provides the deterministic action-word backstop.
        for row_id, fact in priors:
            if _shared_action(new_text, fact):
                return row_id[:12]
        return None

    def _recent_duplicate(self, item: NewsItem, decision: AlertDecision) -> str | None:
        """One BREAKING per company per 12h.

        Headline similarity across providers is unreliable (same event scores 0.27-0.33),
        so use the company as the event anchor. A genuine follow-up arrives as
        MATERIAL_UPDATE, which the caller exempts.
        """
        symbols = set(decision.primary_symbols or ())
        if not symbols:
            return None
        cutoff = (self.clock() - timedelta(hours=12)).isoformat()
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT id, decision_json FROM outbox WHERE channel='telegram' "
                # Same reason as _ai_recent_duplicate: an unknown receipt is still a
                # notification the user may have seen.
                "AND status IN ('accepted', 'pending', 'sending', 'delivery_unknown') "
                "AND created_at_utc>=?",
                (cutoff,)).fetchall()
        for row in rows:
            try:
                prior = json.loads(row['decision_json'] or '{}')
            except (TypeError, ValueError):
                continue
            if symbols & set(prior.get('primary_symbols') or ()):
                return str(row['id'])[:12]
        return None

    def _prior_story_evidence(
        self,
        *,
        item: NewsItem,
        assessment: RuleAssessment,
        event_id: str,
    ) -> list[PriorStoryEvidence]:
        # Seeing or grouping an article is not evidence that its facts were
        # notified. Only the original outbox reservation/receipt owns dedup.
        return list(self.store.novelty_context(event_id))

    def _resolve_rule_event_id(
        self,
        item: NewsItem,
        assessment: RuleAssessment,
        decision: AlertDecision,
    ) -> str:
        """Reuse a processed Story across PT/ET midnight without a session gate."""
        existing = self.store.event_id_for_article(item.id)
        if existing:
            return existing
        default = build_event_id(item, decision)
        if assessment.matched_rule is None or assessment.primary_symbol is None:
            return default
        symbol = str(assessment.primary_symbol)
        family = story_family(assessment.matched_rule.rule_id)
        if self.event_evidence_enabled:
            from app.alerts.breaking_evidence import extract_event
            from app.alerts.novelty import event_family
            current_fact=extract_event(item)
            if current_fact and current_fact.eligible:family=event_family(current_fact)
        since = item.published_at_utc - timedelta(hours=48)
        observed = list_news_items(self.news_db_path, symbol=symbol, since=since, limit=200)
        validated = list_news_items_by_ids(self.news_db_path, self.store.story_article_ids_for_symbol(symbol, limit=None))
        candidates = {candidate.id: candidate for candidate in [*observed, *validated]}
        for candidate in sorted(candidates.values(), key=lambda value: value.published_at_utc, reverse=True):
            if candidate.id == item.id:
                continue
            if candidate.published_at_utc > self.clock():
                continue
            candidate_event_id = self.store.event_id_for_article(candidate.id)
            if not candidate_event_id:
                continue
            prior_assessment = self._assess_rules(candidate)
            prior_family=story_family(prior_assessment.matched_rule.rule_id) if prior_assessment.matched_rule else None
            if self.event_evidence_enabled:
                previous_fact=extract_event(candidate)
                if previous_fact and previous_fact.eligible:prior_family=event_family(previous_fact)
            if (
                not prior_assessment.is_critical
                or prior_assessment.primary_symbol != symbol
                or prior_assessment.matched_rule is None
                or prior_family != family
            ):
                continue
            from app.alerts.novelty import same_event, available_at
            context=self.policy.rules.watchlist.symbol_details if self.policy else {}
            if self.event_evidence_enabled and available_at(candidate)>self.clock():
                continue
            if (same_event(item,candidate,context) if self.event_evidence_enabled else
                    _same_rule_story(item, candidate, symbol_context=context)):
                return candidate_event_id
        return default

    def _local_evidence(self, item: NewsItem) -> list[NewsItem]:
        from app.alerts.novelty import available_at
        pool=self._scan_evidence if self._scan_evidence is not None else list_all_news_items_for_alerts(self.news_db_path,read_only=True)
        assessment=self._assess_rules(item)
        symbols=set(assessment.candidate_symbols)
        context=self.policy.rules.watchlist.symbol_details if self.policy else {}
        names=[]
        for symbol in symbols:
            detail=context.get(symbol,{})
            aliases=detail.get('aliases',[])
            if isinstance(aliases,str): aliases=[aliases]
            names.extend(str(v) for v in [symbol,detail.get('company'),*aliases] if v)
        return [other for other in pool if other.id!=item.id and available_at(other)<=self.clock()
                and (symbols.intersection(other.related_symbols) or any(
                    re.search(r'(?<!\w)'+re.escape(name)+r'(?!\w)',other.title+' '+(other.raw_text or ''),re.I) for name in names))]

    async def _review_new_local_evidence(self, items: list[NewsItem]) -> int:
        """Bounded historical audit; only NEW NewsItems own automatic notices."""
        if self.decisions.available or self.policy is None:
            return 0
        from app.alerts.breaking_evidence import extract_event
        from app.alerts.novelty import same_event,event_roles,event_atoms,event_branch
        count=0
        ids=self.store.pending_review_ids(limit=100)
        candidates={item.id:item for item in list_news_items_by_ids(self.news_db_path,ids)}
        last_checked=None
        for article_id in ids:
            item=candidates.get(article_id)
            if item is None:
                last_checked=article_id
                continue
            assessment=self._assess_rules(item)
            linked=self._exact_official_evidence(item,assessment)
            if linked is not None:
                fingerprint=hashlib.sha256(('exact_official:'+linked.id+':'+linked.content_version()).encode()).hexdigest()
                last_checked=article_id
                if self.store.claim_pending_review(item,fingerprint):
                    self.store.finish_pending_review(item,fingerprint,result='resolved_by_evidence',
                        reason=json.dumps(dict(evidence_id=linked.id,evidence_content_version=linked.content_version(),accession=linked.accession_number,
                            resolution='exact_original_already_processed_not_a_delivery_receipt',
                            next_trigger='new_article_version'),ensure_ascii=False))
                    count+=1
                    if count>=3:
                        break
                continue
            if not assessment.is_critical:
                last_checked=article_id
                continue
            fact=extract_event(item)
            context=self.policy.rules.watchlist.symbol_details
            existing=self.store.event_id_for_article(item.id)
            related=[]
            for other in self._local_evidence(item):
                other_fact=extract_event(other)
                if not other_fact or not other_fact.eligible:
                    continue
                if ((fact and fact.eligible and same_event(item,other,context)) or
                        (not (fact and fact.eligible) and existing and self.store.event_id_for_article(other.id)==existing)):
                    related.append(other)
            last_checked=article_id
            # A parser fix can complete an old material candidate once. Later
            # reviews need a different acquired source/version fingerprint.
            if not related and not (fact and fact.eligible):
                continue
            signatures={}
            for evidence in [item,*related]:
                parsed=extract_event(evidence)
                if parsed and parsed.eligible:
                    key=json.dumps(dict(roles=event_roles(parsed,context),branch=event_branch(parsed),
                        official=evidence.official_source is True),sort_keys=True)
                    signatures.setdefault(key,set()).update(event_atoms(parsed))
            fingerprint=hashlib.sha256(json.dumps(sorted((k,sorted(v)) for k,v in signatures.items())).encode()).hexdigest()
            if not self.store.claim_pending_review(item,fingerprint):
                continue
            try:
                outcome=await self.evaluate_item(item)
                action=outcome.decision.action
                result=('awaiting_explicit_history_review' if action in {'BREAKING','MATERIAL_UPDATE'} else
                        'waiting_new_evidence' if action=='REVIEW_PENDING' else 'ignored')
                self.store.finish_pending_review(item,fingerprint,result=result,
                    reason=json.dumps(dict(decision=outcome.decision.model_dump(),
                        gap=outcome.decision.reason_if_not_pushed or (outcome.novelty.reason if outcome.novelty else ''),
                        evidence_state=outcome.novelty.evidence_state if outcome.novelty else None,
                        next_trigger='explicit_history_review' if result=='awaiting_explicit_history_review' else 'new_material_evidence_or_version'),ensure_ascii=False))
            except Exception:
                self.store.finish_pending_review(item,fingerprint,result='waiting_for_new_evidence',reason='local_review_failed_no_automatic_repeat')
                # Review failure cannot abort new-news processing/delivery.
            count+=1
            if count>=3:
                break
        if last_checked is not None:
            self.store.advance_pending_review_cursor(last_checked)
        return count

    def _exact_official_evidence(self, item: NewsItem, assessment: RuleAssessment) -> NewsItem | None:
        """Resolve an index only with exact document identity, never ticker/form/date."""
        accession=item.accession_number or ''
        if not re.fullmatch(r'\d{10}-\d{2}-\d{6}',accession):
            return None
        form=item.filing_type or (match[1].upper() if (match:=re.search(r'\|\s*(424B5|425|FWP)\s*:',item.title,re.I)) else '')
        if item.raw_text or form not in {'424B5','425','FWP'}:
            return None  # An index is not a completed review of every 8-K claim.
        from app.alerts.breaking_evidence import extract_event,actor_symbols
        context=self.policy.rules.watchlist.symbol_details
        for other in self._local_evidence(item):
            url=urlsplit(other.url or '')
            if (other.accession_number!=accession or other.filing_type!=form or other.official_source is not True
                    or url.scheme!='https' or url.hostname!='www.sec.gov'
                    or not re.match(r'^/Archives/edgar/data/\d+/'+accession.replace('-','')+r'/',url.path)):
                continue
            fact=extract_event(other)
            if not fact or not fact.eligible or not set(assessment.candidate_symbols).intersection(actor_symbols(fact,context)):
                continue
            with self.store.connect() as db:
                state=db.execute('SELECT content_version,decision_action FROM article_state WHERE article_id=?',(other.id,)).fetchone()
            if state and state['content_version']==other.content_version() and state['decision_action'] in {'BREAKING','MATERIAL_UPDATE','SILENT'}:
                return other
        return None

    def _known_later_stage(self, item: NewsItem) -> str | None:
        from app.alerts.breaking_evidence import extract_event
        fact = extract_event(item)
        if not fact or not fact.eligible or self.policy is None:
            return None
        assessment = self._assess_rules(item)
        if assessment.primary_symbol is None:
            return None
        symbol = str(assessment.primary_symbol)
        known = self.store.story_article_ids_for_symbol(symbol, limit=None)
        candidates = list_news_items_by_ids(self.news_db_path, known)
        candidates.extend(list_all_news_items_for_alerts(self.news_db_path, read_only=True))
        context = self.policy.rules.watchlist.symbol_details
        for candidate in candidates:
            candidate_time=candidate.source_updated_at_utc or candidate.published_at_utc
            item_time=item.source_updated_at_utc or item.published_at_utc
            if candidate.id == item.id or candidate_time > self.clock():
                continue
            other = extract_event(candidate)
            if fact.kind == 'issuer_offering' and other and other.eligible and other.kind == fact.kind:
                from app.alerts.breaking_evidence import actor_symbols, money_zh
                same_url = bool(item.url and item.url==candidate.url)
                same_terms = (bool(fact.money) and tuple(map(money_zh,fact.money))==tuple(map(money_zh,other.money))
                              and actor_symbols(fact,context)==actor_symbols(other,context)
                              and ('债券' in fact.headline)==('债券' in other.headline))
                if not (same_url or same_terms) or candidate_time<=item_time:
                    continue
                rank = {'announced_planned':0,'launched':1,'priced':2,'completed':3}
                if fact.stage in rank and other.stage in rank:
                    if rank[other.stage] > rank[fact.stage]:
                        return 'superseded_by_later_known_stage'
                    # A later recap of a plan cannot demote an existing completion.
                    continue
            if (fact.kind == 'company_acquisition' and other and other.eligible
                    and other.kind == fact.kind and _same_rule_story(item,candidate,symbol_context=context)):
                rank = {'reported_talks':0,'reported_agreement':1,'definitive_agreement':2,'approved':3,'completed':4}
                if fact.stage in rank and other.stage in rank and rank[other.stage] > rank[fact.stage]:
                    return 'superseded_by_later_known_stage'
                if other.stage in rank and fact.stage in rank:
                    continue
            if candidate_time <= item_time:
                continue
            if (fact.kind == "service_outage" and other and other.eligible
                    and other.kind == "service_recovery" and other.actors == fact.actors):
                return "same_operator_recovery_scope_requires_review"
            if (other and other.eligible and other.stage != fact.stage
                    and _same_rule_story(item, candidate, symbol_context=context)):
                return "superseded_by_later_known_stage"
        return None

    def _assess_rules(self, item: NewsItem) -> RuleAssessment:
        if self.policy is None:
            return RuleAssessment(candidate_symbols=())
        key = (item.id, item.content_version())
        cached = self._rule_cache.get(key)
        if cached is not None:
            return cached
        assessment = self.policy.rules.assess(item)
        self._rule_cache[key] = assessment
        return assessment

    async def deliver_digest_once(self, *, enabled: bool, timezone_name: str) -> dict:
        if not enabled or self.alert_mode != "live" or self.telegram_sender is None:
            return {"status": "disabled"}
        item, reason = self.store._claim_digest(
            timezone_name=timezone_name, destination=destination_key(self.telegram_chat_id),
            muted_tickers=self.muted_tickers,
        )
        if item is None:
            return {"status": "empty" if reason == "empty" else "blocked", "reason": reason}
        # Recheck immediately before invoking the existing sender.
        if self.store.market_kill_switch_active():
            reason = "kill_switch"
        elif self.store.market_canary_status()["mode"]:
            reason = "digest_requires_continuous"
        else:
            with self.store.connect() as conn:
                metadata = self.store._digest_metadata(item.decision_json)
                if self.store._meta_value(conn, "disabled_destination:" + item.destination_key) is not None:
                    reason = "disabled_destination"
                elif set(normalize_tickers(metadata["primary_symbols"])) & (
                    self.store._muted_tickers_from_conn(conn) | set(self.muted_tickers)
                ):
                    reason = "muted_ticker"
                else:
                    reason = ("digest_source_already_alerted" if
                        set(metadata["source_ids"]) & self.store._digest_excluded_ids(conn, major_only=True) else "")
        if reason:
            self.store.resolve_blocked_market_attempt(item, reason)
            return {"status": "blocked", "reason": reason, "outbox_id": item.id}
        try:
            result = await self.telegram_sender.send_text(
                item.message_text, message_thread_id=self.telegram_thread_id, reply_to_message_id=None,
            )
        except Exception as exc:
            from app.alerts.telegram import SendResult, DeliveryStatus
            result = SendResult(DeliveryStatus.DELIVERY_UNKNOWN, error=type(exc).__name__)
        self.store.complete_delivery(item, result)
        return {"status": result.status.value, "outbox_id": item.id, "receipts": len(result.receipts)}

    async def deliver_due_once(self) -> dict[str, Any]:
        if self.alert_mode != "live" or self.telegram_sender is None:
            return {"status": "disabled"}
        if self.store.market_kill_switch_active():
            return {
                "status": "blocked",
                "reason": "kill_switch",
                "effective_mode": "shadow",
            }
        if self.store.market_effective_mode(self.alert_mode) != "live":
            return {"status": "blocked", "reason": "canary_spent", "effective_mode": "shadow"}
        item = self.store.claim_due()
        if item is None:
            return {"status": "empty"}
        text = item.message_text
        error = self._delivery_evidence_error(item)
        if error:
            self.store.resolve_blocked_market_attempt(item, "breaking_evidence:" + error)
            return {"status": "blocked", "reason": "breaking_evidence:" + error, "outbox_id": item.id}
        if item.operation == "send" and item.status_before_claim == "delivery_unknown":
            text = f"【投递确认丢失后的补发 · {item.event_id[-8:]}】\n\n{text}"
        if item.operation == "edit":
            if item.target_message_id is None:
                self.store.resolve_blocked_market_attempt(item, "invalid_edit_target")
                return {"status": "invalid_edit_target", "outbox_id": item.id}
        if len(split_telegram_text(text)) != 1:
            self.store.resolve_blocked_market_attempt(item, "market_text_requires_multiple_messages")
            return {"status": "blocked", "reason": "market_text_requires_multiple_messages", "outbox_id": item.id}
        gate = self.store.authorize_market_attempt(
            item,
            configured_mode=self.alert_mode,
            daily_limit=self.market_daily_limit,
            muted_tickers=self.muted_tickers,
        )
        if not gate.allowed:
            self.store.resolve_blocked_market_attempt(item, gate.reason or "blocked")
            return {
                "status": "blocked",
                "reason": gate.reason,
                "outbox_id": item.id,
                "effective_mode": gate.effective_mode,
                "daily_attempts": gate.daily_attempts,
            }
        if item.operation == "edit":
            result = await self.telegram_sender.edit_text(item.target_message_id, text)
        else:
            result = await self.telegram_sender.send_text(
                text,
                message_thread_id=self.telegram_thread_id,
                reply_to_message_id=item.reply_to_message_id,
            )
        self.store.complete_delivery(item, result)
        return {
            "status": result.status.value,
            "outbox_id": item.id,
            "operation": item.operation,
            "receipts": len(result.receipts),
            "effective_mode": gate.effective_mode,
            "daily_attempts": gate.daily_attempts,
        }

    def _delivery_evidence_error(self, queued: OutboxItem) -> str | None:
        """Rebind even old pending/edit text to the exact recorded article version."""
        if not queued.event_id.startswith("evt:"):
            return "non_market_event_on_market_exit"
        try:
            from app.alerts.breaking_evidence import review_breaking, queued_message_error
            decision = AlertDecision.model_validate_json(queued.decision_json or "{}")
            if len(decision.evidence_ids) != 1:
                return "single_source_binding_required"
            articles = list_news_items_by_ids(self.news_db_path, decision.evidence_ids)
            if len(articles) != 1:
                return "source_unavailable"
            source = articles[0]
            with self.store.connect() as conn:
                recorded = conn.execute("SELECT content_version FROM article_state WHERE article_id=?", (source.id,)).fetchone()
            if recorded is None or recorded["content_version"] != source.content_version():
                return "source_version_changed_or_unrecorded"
            context = self.policy.rules.watchlist.symbol_details if self.policy else self.decisions.symbol_context
            checked, fact = review_breaking(source, decision, symbol_context=context)
            if checked.action not in {"BREAKING", "MATERIAL_UPDATE"}:
                return checked.reason_if_not_pushed or "source_contract_failed"
            later_reason = self._known_later_stage(source)
            if later_reason:
                return later_reason
            if fact and fact.kind == "service_outage" and source.published_at_utc < self.recovery_started_at:
                return "recovered_outage_current_status_unknown"
            from app.alerts.notice_guard import notice_quality_error
            quality = notice_quality_error(queued.message_text or "", analysis_mode=checked.analysis_mode)
            if quality:
                return "quality:" + quality
            return queued_message_error(source, checked, queued.message_text)
        except Exception:
            return "source_or_decision_binding_unavailable"

    async def enrich_rule_fallbacks_once(self, *, limit: int = 20) -> dict[str, int | str]:
        if not self.decisions.available:
            return {"status": "ai_disabled", "checked": 0, "queued_edits": 0}
        pending = self.store.fallback_events_pending_ai(limit=limit)
        if not pending:
            return {"status": "empty", "checked": 0, "queued_edits": 0}
        article_ids = [str(row["primary_article_id"]) for row in pending]
        articles = {
            item.id: item for item in list_news_items_by_ids(self.news_db_path, article_ids)
        }
        checked = 0
        queued = 0
        for row in pending:
            event_id = str(row["event_id"])
            expected_revision = int(row["material_revision"])
            item = articles.get(str(row["primary_article_id"]))
            if item is None:
                self.store.mark_ai_update_checked(event_id, "failed", expected_revision=expected_revision)
                continue
            assessment = self._assess_rules(item) if self.policy else None
            ai_item = item.model_copy(update={"related_symbols": list(dict.fromkeys([
                *item.related_symbols, *(assessment.candidate_symbols if assessment else ())]))})
            ai_result = await self.decisions.evaluate_with_status(
                ai_item,
                previous_facts=self.store.previous_facts(item.related_symbols),
                purpose='recheck',
            )
            decision = ai_result.decision
            current = list_news_items_by_ids(self.news_db_path, [item.id])
            if not current or current[0].content_version() != item.content_version():
                continue
            from app.alerts.breaking_evidence import review_breaking
            context = self.policy.rules.watchlist.symbol_details if self.policy else self.decisions.symbol_context
            decision, _ = review_breaking(item, decision, symbol_context=context)
            checked += int(ai_result.attempted)
            if not ai_result.attempted or decision.action == "REVIEW_PENDING":
                # Keep the fallback pending so a restored provider can enrich
                # it later; an unavailable/broken AI result is not evidence
                # that there is no material increment.
                continue
            if (
                decision.action not in {"BREAKING", "MATERIAL_UPDATE"}
                or not decision.material_change_from_previous
            ):
                self.store.mark_ai_update_checked(event_id, "no_material_change", expected_revision=expected_revision)
                continue
            message = format_alert_message(
                item,
                decision,
                observed_at=item.persisted_at_utc or item.fetched_at_utc,
                display_timezone=self.display_timezone,
            )
            outbox_id = self.store.queue_ai_enrichment_edit(
                item=item,
                decision=decision,
                event_id=event_id,
                message_text=message,
                destination=destination_key(self.telegram_chat_id),
                enqueue=(
                    self.store.market_effective_mode(self.alert_mode) == "live"
                    and self.telegram_sender is not None
                ),
                muted_tickers=self.muted_tickers,
                expected_revision=expected_revision,
            )
            queued += int(outbox_id is not None)
        return {"status": "ok", "checked": checked, "queued_edits": queued}





