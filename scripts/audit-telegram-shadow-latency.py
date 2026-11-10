"""Read-only timing audit for a Telegram shadow state database."""

from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def instant(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower), 3)


def summarize(values: list[float]) -> dict[str, float | int | None]:
    return {"n": len(values), "p50_seconds": percentile(values, .5),
            "p95_seconds": percentile(values, .95)}


def audit(state_db: Path, cutoff: datetime | None) -> dict:
    db = state_db.resolve()
    if not db.is_file():
        raise FileNotFoundError(db)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT article_id, decision_action, source_published_at_utc, "
            "provider_received_at_utc, collector_received_at_utc, persisted_at_utc, "
            "first_observed_at_utc, last_observed_at_utc, evaluation_started_at_utc, "
            "evaluation_finished_at_utc FROM article_state"
        ).fetchall()
        outbox = conn.execute(
            "SELECT status, COUNT(*) AS n, SUM(attempts) AS attempts, "
            "SUM(CASE WHEN accepted_at_utc IS NOT NULL THEN 1 ELSE 0 END) AS accepted "
            "FROM outbox GROUP BY status"
        ).fetchall()

    metrics = defaultdict(lambda: defaultdict(list))
    missing = defaultdict(Counter)
    actions = Counter()
    provider_counts = Counter()
    negative = Counter()
    included = 0
    for row in rows:
        observed = instant(row["last_observed_at_utc"])
        if cutoff and (observed is None or observed > cutoff):
            continue
        included += 1
        provider = row["article_id"].split(":", 1)[0]
        provider_counts[provider] += 1
        actions[row["decision_action"]] += 1
        times = {key: instant(row[key]) for key in (
            "source_published_at_utc", "provider_received_at_utc",
            "collector_received_at_utc", "persisted_at_utc",
            "first_observed_at_utc", "evaluation_started_at_utc",
            "evaluation_finished_at_utc",
        )}
        for key, value in times.items():
            if value is None:
                missing[provider][key] += 1
        for name, start, end in (
            ("article_age_at_collector", "source_published_at_utc", "collector_received_at_utc"),
            ("provider_to_collector", "provider_received_at_utc", "collector_received_at_utc"),
            ("collector_to_persisted", "collector_received_at_utc", "persisted_at_utc"),
            ("persisted_to_worker_seen", "persisted_at_utc", "first_observed_at_utc"),
            ("worker_seen_to_evaluation", "first_observed_at_utc", "evaluation_started_at_utc"),
            ("evaluation_duration", "evaluation_started_at_utc", "evaluation_finished_at_utc"),
        ):
            if times[start] is None or times[end] is None:
                continue
            seconds = (times[end] - times[start]).total_seconds()
            if seconds < 0:
                negative[f"{provider}:{name}"] += 1
            else:
                metrics[provider][name].append(seconds)

    return {
        "state_db": str(db),
        "cutoff_utc": cutoff.isoformat() if cutoff else None,
        "article_count": included,
        "decisions": dict(sorted(actions.items())),
        "providers": {
            provider: {
                "article_count": provider_counts[provider],
                "missing_fields": dict(sorted(missing[provider].items())),
                "timings": {key: summarize(metrics[provider][key]) for key in (
                    "article_age_at_collector", "provider_to_collector",
                    "collector_to_persisted", "persisted_to_worker_seen",
                    "worker_seen_to_evaluation", "evaluation_duration",
                )},
            }
            for provider in sorted(provider_counts)
        },
        "negative_intervals_excluded": dict(sorted(negative.items())),
        "outbox_current_state": [dict(row) for row in outbox] if cutoff is None else None,
        "notes": [
            "article_age_at_collector includes historical backfill and is not live provider latency",
            "provider_to_collector is unknown where provider_received_at_utc is missing",
            "negative intervals are excluded; timestamp precision can cause small negatives",
            "outbox_current_state is omitted for a historical cutoff because outbox rows are mutable",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state_db", type=Path)
    parser.add_argument("--cutoff-utc", help="ISO 8601 UTC cutoff against last_observed_at_utc")
    args = parser.parse_args()
    cutoff = instant(args.cutoff_utc)
    print(json.dumps(audit(args.state_db, cutoff), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
