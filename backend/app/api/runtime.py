"""M6 只读运行时状态 API（M8.1 additive）。

`GET /api/runtime-status`：向后兼容的只读接口，用于判断服务是否仍在正常工作。
M8.1 追加 `mode`、`providers[]` 与 `news.sync`（自选股新闻同步真实计数）；
既有键与空值语义不变。不返回价格、标题、正文、URL、账号、凭证、命令行或本机路径。
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.news import _provider_status_payload
from app.services.runtime_status import build_runtime_status

router = APIRouter()


@router.get("/runtime-status")
def runtime_status(request: Request) -> dict:
    """真实运行指标：mode / 行情 / 新闻 / 队列 / WebSocket / providers。"""
    status_payload = _provider_status_payload(request)
    return build_runtime_status(
        tracker=request.app.state.runtime_tracker,
        pipeline=request.app.state.pipeline,
        hub=request.app.state.hub,
        news_service=request.app.state.news_service,
        mode=status_payload.get("mode"),
        providers=status_payload.get("providers"),
        news_sync=getattr(request.app.state, "news_sync_service", None),
    )
