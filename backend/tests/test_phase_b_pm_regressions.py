import asyncio
from datetime import timedelta

import httpx

from test_phase_b_news_coverage import (
    NOW, StubSymbolProvider, _advancing_clock, _news, _service,
)
from app.db.database import list_news_items_by_ids, upsert_news_items
from app.providers.finnhub_news import FinnhubNewsProvider


def test_finnhub_filters_exact_window_before_budget_and_sorts_latest():
    def handler(request):
        return httpx.Response(200, json=[{
            "id": index, "datetime": int(moment.timestamp()),
            "headline": f"Article {index}", "source": "fixture",
            "url": f"https://example.invalid/{index}", "related": "INTC",
        } for index, moment in [
            (1, NOW - timedelta(hours=25)), (2, NOW - timedelta(hours=2)),
            (3, NOW - timedelta(minutes=5)), (4, NOW + timedelta(hours=1)),
        ]])

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = FinnhubNewsProvider(api_key="fixture", client=client)
            return await provider.fetch_symbols(
                ["INTC"], since=NOW-timedelta(hours=24), until=NOW, max_items=1,
            )
    assert [item.id for item in asyncio.run(run())] == ["finnhub:3"]


def test_primary_uses_successful_window_end_minus_overlap(tmp_path):
    clock, advance = _advancing_clock()
    primary = StubSymbolProvider(name="alpaca")
    service, _, _ = _service(tmp_path, symbols=["NVDA"], primary=primary, clock=clock)
    asyncio.run(service.sync_once())
    advance(60)
    asyncio.run(service.sync_once())
    assert primary.calls[0]["since"] == NOW - timedelta(hours=24)
    assert primary.calls[1]["since"] == NOW - timedelta(minutes=service.config.sync_overlap_minutes)


def test_persistence_keeps_three_relations_in_one_batch_and_old_identity(tmp_path):
    service, db, _ = _service(tmp_path, symbols=["NVDA", "INTC", "AMD"])
    base = _news("shared", "NVDA", published=NOW-timedelta(days=4))
    upsert_news_items(db, [base])
    service._persist([
        base.model_copy(update={"related_symbols": ["INTC"]}),
        base.model_copy(update={"related_symbols": ["AMD"]}),
    ], since=NOW-timedelta(days=3))
    stored = list_news_items_by_ids(db, ["shared"])[0]
    assert stored.related_symbols == ["AMD", "INTC", "NVDA"]
    assert stored.title == base.title
