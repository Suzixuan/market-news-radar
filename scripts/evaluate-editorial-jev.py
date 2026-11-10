"""Explicit, bounded Jev shadow evaluation. Never runs from app startup or CI."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import load_relations, load_watchlist  # noqa: E402
from app.models.news import NewsItem  # noqa: E402
from app.services.editorial import EditorialService  # noqa: E402
from app.services.editorial_jev import (  # noqa: E402
    INPUT_PRICE_PER_MTOK_USD,
    EditorialJevAdapter,
    JevBudget,
    JsonResultCache,
)


def read_key(path: Path) -> str:
    if not path.is_file():
        raise SystemExit("Credential file does not exist")
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, value = stripped.split("=", 1)
        if name.strip() in {"MNR_JEV_API_KEY", "TYPESAFE_API_KEY", "JEV_API_KEY"}:
            secret = value.strip().strip('"').strip("'")
            if secret:
                return secret
    raise SystemExit("No approved Jev credential variable is present")


def load_ledger(path: Path, limits: dict) -> JevBudget:
    stored = {}
    if path.exists():
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise SystemExit("Budget ledger is unreadable; refusing to reset it implicitly")
    return JevBudget(
        sample_limit=limits["samples"],
        attempt_limit=limits["attempts"],
        question_limit=limits["questions"],
        input_char_limit=limits["input_chars"],
        cost_limit_usd=limits["cost_usd"],
        samples=set(stored.get("samples") or []),
        attempts=int(stored.get("attempts") or 0),
        questions=int(stored.get("questions") or 0),
        input_chars=int(stored.get("input_chars") or 0),
        input_tokens=int(stored.get("input_tokens") or 0),
        output_tokens=int(stored.get("output_tokens") or 0),
    )


def save_ledger(path: Path, budget: JevBudget) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    value = {
        "schema": "mnr-editorial-jev-budget-v1",
        "samples": sorted(budget.samples),
        "attempts": budget.attempts,
        "questions": budget.questions,
        "input_chars": budget.input_chars,
        "input_tokens": budget.input_tokens,
        "output_tokens": budget.output_tokens,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def rule_selected(payload: dict, article_id: str, target_symbol: str) -> bool:
    return any(
        article_id in story.get("article_ids", [])
        and any(relation.get("symbol") == target_symbol for relation in story.get("relations", []))
        for story in payload.get("stories", [])
    )


async def evaluate(args) -> dict:
    if not args.allow_external:
        raise SystemExit("Real evaluation requires the explicit --allow-external flag")
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    snapshot = json.loads(args.snapshot.read_text(encoding="utf-8"))
    cases = manifest.get("cases") if isinstance(manifest, dict) else None
    if not isinstance(cases, list) or not cases:
        raise SystemExit("Manifest must contain a non-empty cases list")
    if len(cases) > args.sample_limit:
        raise SystemExit("Manifest exceeds the authorized sample limit")

    articles = {
        article_id: NewsItem.model_validate(row)
        for article_id, row in snapshot.get("articles", {}).items()
    }
    watchlist = load_watchlist(ROOT / "config")
    rules = EditorialService(watchlist, load_relations(ROOT / "config"))
    limits = {
        "samples": args.sample_limit,
        "attempts": args.attempt_limit,
        "questions": args.question_limit,
        "input_chars": args.input_char_limit,
        "cost_usd": args.cost_limit_usd,
    }
    budget = load_ledger(args.ledger, limits)
    adapter = EditorialJevAdapter(
        mode="shadow",
        external_eval_allowed=True,
        api_key=read_key(args.credential_file),
        model=args.model,
        timeout_seconds=args.timeout,
        retry_limit=args.retry_limit,
        budget=budget,
        cache=JsonResultCache(args.cache),
    )
    results = []
    for case in cases:
        article_id = str(case.get("article_id") or "")
        target = str(case.get("target_symbol") or "").strip().upper()
        if article_id not in articles or not target:
            raise SystemExit(f"Invalid manifest case: {article_id or '<missing>'}/{target or '<missing>'}")
        item = articles[article_id]
        detail = watchlist.symbol_details.get(target, {})
        company_name = str(case.get("company_name") or detail.get("company") or target)
        aliases = list(case.get("aliases") or detail.get("aliases") or [])
        start = time.perf_counter()
        result = await adapter.evaluate(
            item,
            target_symbol=target,
            company_name=company_name,
            aliases=aliases,
            topic=case.get("topic"),
        )
        elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
        save_ledger(args.ledger, budget)
        classification = rules.relevance.classify(item, target)
        suggested = (
            result.get("status") == "evaluated"
            and result.get("role_choice") in {"PRIMARY_SUBJECT", "EXPLICIT_BUSINESS_LINK"}
            and result.get("support_status") == "supported"
            and result.get("selected_segment_id") != "NONE"
        )
        expected = case.get("expected") if isinstance(case.get("expected"), dict) else {}
        acceptable_segments = set(expected.get("acceptable_segments") or [])
        semantic_check = None
        if expected:
            semantic_check = {
                "role_match": result.get("role_choice") == expected.get("role"),
                "segment_match": (
                    result.get("selected_segment_id") in acceptable_segments
                    if acceptable_segments else None
                ),
                "human_note": case.get("human_note"),
            }
        results.append({
            "article_id": article_id,
            "target_symbol": target,
            "original_title": item.title,
            "original_summary": item.raw_text,
            "provider": item.provider,
            "provider_related_symbols": item.related_symbols,
            "rule": {
                "classification": classification.classification,
                "reason": classification.reason,
                "selected": rule_selected(snapshot, article_id, target),
            },
            "jev": result,
            "shadow_suggested_selected": suggested,
            "human_check": semantic_check,
            "elapsed_ms": elapsed_ms,
        })

    evaluated = [row for row in results if row["jev"].get("status") == "evaluated"]
    completed_http = [
        row for row in results
        if row["jev"].get("status") in {"evaluated", "abstained"}
        and not row["jev"].get("cache_hit")
    ]
    usage_complete = all(isinstance(row["jev"].get("usage"), dict) for row in completed_http)
    checks = [row["human_check"] for row in results if row.get("human_check")]
    report = {
        "schema": "mnr-editorial-jev-shadow-v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_snapshot": str(args.snapshot.resolve()),
        "source_version": snapshot.get("version"),
        "mode": "shadow",
        "formal_selection_changed": False,
        "requested_model": args.model,
        "limits": limits | {"concurrency": 1, "timeout_seconds": args.timeout, "retry_limit": args.retry_limit},
        "usage": {
            "sample_pairs": len(budget.samples),
            "http_attempts": budget.attempts,
            "questions": budget.questions,
            "input_chars_ceiling": budget.input_chars,
            "input_tokens_reported": budget.input_tokens,
            "output_tokens_reported": budget.output_tokens,
            "reported_usage_complete_for_this_report": usage_complete,
            "estimated_input_cost_usd_from_reported_usage": round(
                budget.input_tokens * INPUT_PRICE_PER_MTOK_USD / 1_000_000, 8
            ),
            "conservative_input_cost_ceiling_usd": round(budget.estimated_cost_usd, 8),
            "cache_hits_this_report": sum(bool(row["jev"].get("cache_hit")) for row in results),
        },
        "summary": {
            "cases": len(results),
            "evaluated": len(evaluated),
            "abstained_or_failed": len(results) - len(evaluated),
            "human_role_matches": sum(check.get("role_match") is True for check in checks),
            "human_segment_matches": sum(check.get("segment_match") is True for check in checks),
            "recommendation": "insufficient_sample_do_not_enable",
            "note": "This bounded diagnostic sample cannot establish net improvement; Jev remains off for formal selection.",
        },
        "cases": results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temp = args.output.with_suffix(args.output.suffix + ".tmp")
    temp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(args.output)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--credential-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / ".run/editorial-jev/latest-report.json")
    parser.add_argument("--cache", type=Path, default=ROOT / ".run/editorial-jev/cache.json")
    parser.add_argument("--ledger", type=Path, default=ROOT / ".run/editorial-jev/budget-ledger.json")
    parser.add_argument("--allow-external", action="store_true")
    parser.add_argument("--model", default="jev-1.13.0")
    parser.add_argument("--sample-limit", type=int, default=6)
    parser.add_argument("--attempt-limit", type=int, default=6)
    parser.add_argument("--question-limit", type=int, default=18)
    parser.add_argument("--input-char-limit", type=int, default=30_000)
    parser.add_argument("--cost-limit-usd", type=float, default=0.01)
    parser.add_argument("--timeout", type=float, default=8.0)
    parser.add_argument("--retry-limit", type=int, choices=(0, 1), default=0)
    args = parser.parse_args()
    if not (1 <= args.sample_limit <= 60 and 1 <= args.attempt_limit <= 120):
        parser.error("sample/attempt limits exceed the project guardrails")
    if not (1 <= args.question_limit <= 240 and 1 <= args.timeout <= 8):
        parser.error("question/timeout limits exceed the project guardrails")
    if not (0 < args.cost_limit_usd <= 0.01):
        parser.error("this task authorizes at most USD 0.01")
    report = asyncio.run(evaluate(args))
    print(json.dumps({"output": str(args.output), "summary": report["summary"], "usage": report["usage"]}))


if __name__ == "__main__":
    main()
