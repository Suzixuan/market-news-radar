"""WebSocket：/ws/quotes（Phase 1）。

envelope：{"type":"quote"|"move_event"|"provider_status","data":{...}}
- 连接后先推送 provider_status 与当前最新行情快照。
- 慢客户端由 WsHub 有界队列/drop 策略保护；一个客户端断开不影响生产者与其他客户端。
"""

from __future__ import annotations

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter()


@router.websocket("/ws/quotes")
async def ws_quotes(websocket: WebSocket) -> None:
    await websocket.accept()
    app = websocket.app
    hub = app.state.hub
    pipeline = app.state.pipeline

    token = await hub.subscribe(websocket)
    try:
        # 快照：先 provider 状态，再当前行情
        hub.enqueue(token, {"type": "provider_status", "data": pipeline.status.as_json()})
        for _symbol, quote, _updated in pipeline.latest_snapshot():
            if quote is not None:
                hub.enqueue(token, {"type": "quote", "data": quote.as_json()})
        # 持续接收直到客户端断开（客户端不发内容，仅用于探测关闭）
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        await hub.unsubscribe(token)
