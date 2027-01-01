"""WebSocket event stream endpoint."""

import json

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from app.core.security import validate_ws_token
from app.ws.manager import ConnectionManager

router = APIRouter(tags=["ws"])


@router.websocket("/ws/events")
async def websocket_events(
    websocket: WebSocket,
    authorized: bool = Depends(validate_ws_token),
) -> None:
    """Stream real-time backend events to authenticated clients."""
    if not authorized:
        return

    manager: ConnectionManager = websocket.app.state.ws_manager
    await manager.connect(websocket)
    try:
        await websocket.send_json({"type": "connection.established"})
        while True:
            raw_text = await websocket.receive_text()
            try:
                message = json.loads(raw_text)
            except json.JSONDecodeError:
                await websocket.send_json(
                    {"type": "error", "detail": "Invalid JSON payload."}
                )
                continue

            if not isinstance(message, dict) or not isinstance(message.get("type"), str):
                await websocket.send_json(
                    {
                        "type": "error",
                        "detail": "Message must be a JSON object with a string 'type'.",
                    }
                )
                continue

            if message["type"] == "ping":
                await websocket.send_json({"type": "pong"})
            else:
                await websocket.send_json(
                    {"type": "error", "detail": "Unsupported message type."}
                )
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(websocket)
