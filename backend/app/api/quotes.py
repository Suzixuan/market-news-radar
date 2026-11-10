"""行情相关 REST API（Phase 1）。

- GET /api/quotes：watchlist 最新行情；无数据的 symbol 明确标记 unavailable，不伪造价格。
- GET /api/watchlist：只读返回配置中的互斥分组与展示名；不复制行情或推测分类。
- GET /api/provider-status：provider 真实状态。
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.core.time import to_utc_iso, utc_now_iso

router = APIRouter()


@router.get("/watchlist")
def watchlist_groups(request: Request) -> dict:
    config = request.app.state.watchlist_config
    groups = [
        {
            "id": group_id,
            "label": config.group_labels.get(group_id, group_id),
            "symbols": list(symbols),
        }
        for group_id, symbols in config.groups.items()
    ]
    return {"groups": groups}


@router.get("/quotes")
def list_quotes(request: Request) -> dict:
    pipeline = request.app.state.pipeline
    rows: list[dict] = []
    for symbol, quote, updated in pipeline.latest_snapshot():
        rows.append(
            {
                "symbol": symbol,
                "available": quote is not None,
                "quote": quote.as_json() if quote else None,
                "change_day_pct": quote.change_day_pct if quote else None,
                "updated_at_utc": to_utc_iso(updated),
            }
        )
    return {"generated_at_utc": utc_now_iso(), "quotes": rows}


@router.get("/provider-status")
def provider_status(request: Request) -> dict:
    pipeline = request.app.state.pipeline
    return {"provider_status": pipeline.status.as_json()}
