"""Read-only source and Story coverage snapshot; no Provider or Telegram calls."""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path


def _open_ro(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return result.astimezone(timezone.utc) if result.tzinfo else None


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(len(ordered) * fraction) - 1)], 3)


def snapshot(market_db: Path, state_db: Path | None = None) -> dict:
    with _open_ro(market_db) as conn:
        has_observations = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='news_observations'"
        ).fetchone() is not None
        if has_observations:
            rows = conn.execute(
                "SELECT provider,canonical_news_id,published_at_utc,first_seen_at_utc,"
                "provider_received_at_utc,official_source,0 AS legacy_fallback "
                "FROM news_observations UNION ALL "
                "SELECT n.provider,n.id,n.published_at_utc,n.persisted_at_utc,"
                "n.provider_received_at_utc,n.official_source,1 AS legacy_fallback "
                "FROM news_items n WHERE NOT EXISTS ("
                "SELECT 1 FROM news_observations o WHERE o.article_id=n.id)"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT provider,id AS canonical_news_id,published_at_utc,"
                "persisted_at_utc AS first_seen_at_utc,provider_received_at_utc,"
                "NULL AS official_source,1 AS legacy_fallback "
                "FROM news_items"
            ).fetchall()
    legacy_rows = sum(row["legacy_fallback"] for row in rows)
    comparison_complete = has_observations and legacy_rows == 0
    by_provider: dict[str, dict] = defaultdict(lambda: {
        "articles_received": 0, "canonical_ids": set(),
        "missing_receive_timestamp": 0, "published_to_receive_seconds": [],
        "published_to_ingest_seconds": [],
    })
    providers_by_canonical: dict[str, set[str]] = defaultdict(set)
    observations_by_canonical: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        name = row["provider"]
        stats = by_provider[name]
        stats["articles_received"] += 1
        stats["canonical_ids"].add(row["canonical_news_id"])
        providers_by_canonical[row["canonical_news_id"]].add(name)
        observations_by_canonical[row["canonical_news_id"]].append({
            "provider": name,
            "first_seen_at_utc": row["first_seen_at_utc"],
            "official_source": row["official_source"] == 1,
        })
        published = _time(row["published_at_utc"])
        received = _time(row["provider_received_at_utc"])
        ingested = _time(row["first_seen_at_utc"])
        if received is None:
            stats["missing_receive_timestamp"] += 1
        if published and received:
            stats["published_to_receive_seconds"].append((received - published).total_seconds())
        if published and ingested:
            stats["published_to_ingest_seconds"].append((ingested - published).total_seconds())
    providers = {}
    for name, stats in sorted(by_provider.items()):
        ids = stats["canonical_ids"]
        receive = stats["published_to_receive_seconds"]
        ingest = stats["published_to_ingest_seconds"]
        providers[name] = {
            "articles_received": stats["articles_received"],
            "unique_articles": len(ids),
            "provider_only": (
                sum(providers_by_canonical[identity] == {name} for identity in ids)
                if comparison_complete else None
            ),
            "missing_receive_timestamp": stats["missing_receive_timestamp"],
            "published_to_receive_p50_seconds": _percentile(receive, 0.5),
            "published_to_receive_p95_seconds": _percentile(receive, 0.95),
            "published_to_ingest_p50_seconds": _percentile(ingest, 0.5),
            "published_to_ingest_p95_seconds": _percentile(ingest, 0.95),
            "published_to_ingest_max_seconds": round(max(ingest), 3) if ingest else None,
        }
    result = {
        "source": "read_only_sqlite",
        "observation_schema_available": has_observations,
        "legacy_articles_without_observation": legacy_rows,
        "cross_provider_comparison_complete": comparison_complete,
        "articles_received": len(rows),
        "canonical_articles": len(providers_by_canonical),
        "duplicates_collapsed": len(rows) - len(providers_by_canonical) if comparison_complete else None,
        "known_duplicates_collapsed": len(rows) - len(providers_by_canonical) if has_observations else None,
        "provider_overlap": {
            str(count): sum(len(names) == count for names in providers_by_canonical.values())
            for count in range(1, 5)
        } if comparison_complete else None,
        "providers": providers,
        "note": "Published-to-ingest includes historical backfill; null receive latency means upstream receive time unavailable.",
    }
    if has_observations:
        races = []
        for canonical_id, observations in observations_by_canonical.items():
            if len({item["provider"] for item in observations}) < 2:
                continue
            ordered = sorted(observations, key=lambda item: item["first_seen_at_utc"] or "")
            first, second = ordered[0], ordered[1]
            first_time = _time(first["first_seen_at_utc"])
            second_time = _time(second["first_seen_at_utc"])
            official = next((item for item in ordered if item["official_source"]), None)
            races.append({
                "canonical_news_id": canonical_id,
                "first_provider": first["provider"],
                "first_seen_at_utc": first["first_seen_at_utc"],
                "second_provider": second["provider"],
                "second_arrival_gap_seconds": (
                    (second_time - first_time).total_seconds()
                    if first_time and second_time else None
                ),
                "official_arrival_at_utc": official["first_seen_at_utc"] if official else None,
            })
        result["source_race_examples"] = races[:10]
    if state_db and state_db.is_file():
        with _open_ro(state_db) as conn:
            result["stories_created"] = conn.execute("SELECT count(*) FROM event_state").fetchone()[0]
            result["critical_candidates"] = conn.execute(
                "SELECT count(*) FROM article_state WHERE decision_action IN ('BREAKING','MATERIAL_UPDATE')"
            ).fetchone()[0]
            result["would_send"] = conn.execute("SELECT count(*) FROM outbox").fetchone()[0]
            result["actual_delivery_attempts"] = conn.execute(
                "SELECT coalesce(sum(attempts),0) FROM outbox"
            ).fetchone()[0]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market-db", required=True, type=Path)
    parser.add_argument("--state-db", type=Path)
    args = parser.parse_args()
    print(json.dumps(snapshot(args.market_db, args.state_db), ensure_ascii=False, indent=2))
