import asyncio

from app.providers.errors import ProviderError
from test_phase_b_news_coverage import StubSymbolProvider, _advancing_clock, _news, _service
from app.db.database import list_news_items


def test_failed_ticker_does_not_drop_success_or_starve_tail(tmp_path):
    clock, advance = _advancing_clock()
    provider = StubSymbolProvider(
        errors={"BAD": ProviderError("fixture failure", reason_code="provider_error")},
        per_symbol={"GOOD": [_news("good", "GOOD")]},
    )
    service, db, _ = _service(tmp_path, symbols=["BAD", "GOOD", "TAIL"], supplement=provider, clock=clock)
    asyncio.run(service.sync_once())
    assert [c["symbols"] for c in provider.calls] == [["BAD"], ["GOOD"]]
    assert "BAD" not in service.coverage_last_checked()
    assert "GOOD" in service.coverage_last_checked()
    assert len(list_news_items(db)) == 1
    advance(3600)
    asyncio.run(service.sync_once())
    assert "TAIL" in service.coverage_last_checked()
