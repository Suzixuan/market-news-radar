"""Free offline demonstration only. No credential loading or real network mode."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import hashlib
import json
from pathlib import Path

import httpx

from app.catchup.coordinator import CatchupCoordinator
from app.catchup.runtime import research_sync
from app.catchup.store import CatchupStore
from app.providers.alpaca_news import AlpacaNewsProvider
from app.providers.finnhub_news import FinnhubNewsProvider


async def run_fixture(fixture_path: Path, workspace: Path, *, max_requests=100,
                      formal_snapshot_path=None, formal_epoch=""):
    raw = fixture_path.read_bytes()
    fixture = json.loads(raw)
    if fixture.get("fixture_only") is not True:
        raise ValueError("only explicitly marked mock fixture input accepted")
    start = datetime.fromisoformat(fixture["start"])
    end = datetime.fromisoformat(fixture["end"])
    now = datetime.fromisoformat(fixture["as_of"])
    store = CatchupStore(workspace)
    store.bind_mode("MOCK")
    fingerprint = hashlib.sha256(raw).hexdigest()
    with store.connect() as db:
        prior = db.execute("SELECT value FROM meta WHERE key='fixture_sha256'").fetchone()
        if prior and prior[0] != fingerprint:
            raise ValueError("changed fixture; use a separate workspace")
        db.execute("INSERT OR IGNORE INTO meta VALUES('fixture_sha256',?)", (fingerprint,))
    wire = []
    def handler(request):
        provider = "alpaca" if request.url.host == "data.alpaca.markets" else "finnhub"
        params = dict(request.url.params)
        wire.append({"mock": True, "provider": provider, "params": params})
        if provider == "alpaca":
            key = params.get("page_token", "")
            payload = fixture["alpaca_pages"].get(key)
            if payload is None:
                return httpx.Response(400, json={})
        else:
            payload = fixture.get("finnhub", {}).get(params["symbol"], [])
        return httpx.Response(200, json=payload)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        providers = {
            "alpaca": AlpacaNewsProvider(api_key_id="mock", api_secret_key="mock",
                                         client=client, clock=lambda: now),
            "finnhub": FinnhubNewsProvider(api_key="mock", client=client, clock=lambda: now)}
        symbols = sorted({s for targets in fixture["scopes"].values()
                          for target in targets for s in target.split(",") if s != "*"})
        sync = research_sync(store, symbols=symbols, clock=lambda: now)
        job = store.plan(fixture["scopes"], initial_since=start, until=end)
        coordinator = CatchupCoordinator(store, sync, providers, clock=lambda: now)
        remaining = max_requests
        while remaining:
            before = len(wire)
            coverage = await coordinator.tick(job, max_requests=min(4, remaining))
            used = len(wire) - before
            remaining -= max(used, 1)
            if coverage["status"] != "RUNNING" or not store.due(job, now):
                break
        from app.catchup.digest import build_digest, render_digest
        from app.catchup.runtime import read_formal_snapshot
        items, known = store.research_inputs(job, as_of=now)
        formal = (read_formal_snapshot(formal_snapshot_path, replay_epoch=formal_epoch)
                  if formal_snapshot_path else None)
        result = build_digest(items, coverage=coverage, as_of=now,
                              config_dir=Path(__file__).resolve().parents[3] / "config",
                              known_at=known, formal_snapshot=formal)
        body = "阶段A：以下新闻均为显式 MOCK，非真实报道或真实 Provider 补采。\n\n" + render_digest(result)
        digest_path = store.save_digest(job, body, now)
        receipt = {"fixture_only": True, "fixture_sha256": fingerprint,
                   "coverage": coverage, "unique_article_identities": len(items),
                   "mock_http_requests_this_run": len(wire), "mock_wire": wire,
                   "real_provider_requests": 0, "paid_ai_calls": 0,
                   "real_telegram_sends": 0, "digest_path": str(digest_path)}
        (store.root / "fixture-receipt.json").write_text(
            json.dumps(receipt, indent=2, ensure_ascii=False, default=str), encoding="utf8")
        (store.root / "analysis.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False, default=str), encoding="utf8")
        return receipt


def main():
    parser = argparse.ArgumentParser(description="Local-only catchup demo or saved-analysis reading")
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fixture", type=Path)
    mode.add_argument('--render-analysis',type=Path)
    mode.add_argument('--engine-analysis',type=Path)
    mode.add_argument('--research-feedback',type=Path)
    mode.add_argument('--review-intelligence',type=Path)
    parser.add_argument('--review-evidence',type=Path)
    parser.add_argument('--review-targets',type=Path)
    parser.add_argument('--prior-feed',type=Path)
    parser.add_argument('--previous-feed',type=Path)
    parser.add_argument('--exclude-stories',type=Path)
    parser.add_argument('--cached-triage',type=Path)
    parser.add_argument('--cached-model-input',type=Path)
    parser.add_argument('--cached-research',type=Path)
    parser.add_argument('--feedback-log',type=Path)
    parser.add_argument('--archived-context',type=Path)
    parser.add_argument('--evidence-index',type=Path)
    parser.add_argument('--saved-story-count',type=int)
    parser.add_argument('--review-scope',type=Path)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--max-requests", type=int, default=100)
    parser.add_argument("--formal-snapshot", type=Path)
    parser.add_argument("--replay-epoch", default="")
    args = parser.parse_args()
    if args.review_intelligence:
        from app.catchup.fact_review import review_intelligence,write_review_bundle
        from datetime import timezone
        read=lambda path:json.loads(path.read_text(encoding='utf-8-sig'))
        if not args.review_targets:parser.error('--review-targets is required for bounded fact review')
        targets=read(args.review_targets)
        feed=review_intelligence(read(args.review_intelligence),reviewed_at=datetime.now(timezone.utc).isoformat(),
            target_story_ids=targets['story_ids'],pending_story_ids=targets.get('pending_story_ids',[]),
            provided_evidence=read(args.review_evidence) if args.review_evidence else (),
            prior_feed=read(args.prior_feed) if args.prior_feed else None,
            previous_review=read(args.previous_feed) if args.previous_feed else None)
        write_review_bundle(feed,args.workspace)
        print(json.dumps({'review_coverage':feed['review_coverage'],'new_ai_calls':0,'notifications':0},ensure_ascii=False))
        return
    if args.research_feedback:
        from app.catchup.intelligence import append_research_event
        event=json.loads(args.research_feedback.read_text(encoding='utf-8-sig'))
        appended=append_research_event(args.workspace/'research_events.jsonl',event)
        print(json.dumps({'appended':appended,'new_ai_calls':0,'notifications':0}))
        return
    if args.engine_analysis:
        from app.catchup.intelligence import build_intelligence,write_intelligence,read_research_events
        from datetime import timezone
        read=lambda path:json.loads(path.read_text(encoding='utf-8-sig'))
        excluded=read(args.exclude_stories)['story_ids'] if args.exclude_stories else []
        feed=build_intelligence(read(args.engine_analysis),evaluated_at=datetime.now(timezone.utc).isoformat(),
            previous=read(args.previous_feed) if args.previous_feed else None,
            cached_triage=read(args.cached_triage) if args.cached_triage else None,
            model_input=read(args.cached_model_input) if args.cached_model_input else None,
            cached_research=read(args.cached_research) if args.cached_research else None,
            feedback_events=read_research_events(args.feedback_log) if args.feedback_log else (),
            excluded_story_ids=excluded)
        write_intelligence(feed,args.workspace)
        print(json.dumps({'counts':feed['counts'],'new_ai_calls':0,'notifications':0},ensure_ascii=False))
        return
    if args.render_analysis:
        from app.catchup.user_digest import write_user_bundle
        result=json.loads(args.render_analysis.read_text(encoding='utf-8-sig'))
        context=json.loads(args.archived_context.read_text(encoding='utf-8-sig')) if args.archived_context else []
        evidence=json.loads(args.evidence_index.read_text(encoding='utf-8-sig')) if args.evidence_index else []
        scope=None
        if args.review_scope:
            record=json.loads(args.review_scope.read_text(encoding='utf-8-sig'))
            if record.get('source_analysis_sha256') != hashlib.sha256(args.render_analysis.read_bytes()).hexdigest():
                parser.error('review scope must bind this exact saved analysis')
            scope=record['reviewed_article_ids']
        evidence.append({'path':str(args.render_analysis.resolve()),
                         'sha256':hashlib.sha256(args.render_analysis.read_bytes()).hexdigest(),
                         'role':'input_analysis_for_this_render'})
        receipt=write_user_bundle(result,args.workspace,config_dir=Path(__file__).resolve().parents[3]/'config',
                                  archived_context=context,saved_story_count=args.saved_story_count,evidence_index=evidence,
                                  reviewed_article_ids=scope)
        print(json.dumps(receipt,ensure_ascii=True))
        return
    if not 1 <= args.max_requests <= 1000:
        parser.error("bounded --max-requests required (1..1000)")
    receipt = asyncio.run(run_fixture(args.fixture, args.workspace,
                                     max_requests=args.max_requests,
                                     formal_snapshot_path=args.formal_snapshot,
                                     formal_epoch=args.replay_epoch))
    print(json.dumps({k: receipt[k] for k in (
        "fixture_only", "mock_http_requests_this_run", "real_provider_requests",
        "paid_ai_calls", "real_telegram_sends", "digest_path")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
