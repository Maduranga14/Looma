"""WebSocket connection manager for real-time event broadcasting."""

import logging
from typing import Any

from fastapi import WebSocket

from app.schemas.events import JobEvent

logger = logging.getLogger(__name__)


class ConnectionManager:
    """Tracks active WebSocket clients and broadcasts best-effort JSON notifications.

    WebSocket events are notifications, not durable delivery guarantees; REST
    endpoints remain the authoritative source of truth.
    """

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()

    @property
    def active_count(self) -> int:
        """Return the number of active WebSocket connections."""
        return len(self._connections)

    async def connect(self, websocket: WebSocket) -> None:
        """Accept and register a WebSocket connection."""
        await websocket.accept()
        self._connections.add(websocket)
        logger.debug("WebSocket connected (active=%d)", self.active_count)

    def disconnect(self, websocket: WebSocket) -> None:
        """Unregister a WebSocket connection."""
        self._connections.discard(websocket)
        logger.debug("WebSocket disconnected (active=%d)", self.active_count)

    async def broadcast(self, event: dict[str, Any]) -> None:
        """Send a JSON event to all connected clients, pruning dead sockets."""
        stale: list[WebSocket] = []
        for connection in list(self._connections):
            try:
                await connection.send_json(event)
            except Exception:
                stale.append(connection)
        for connection in stale:
            self.disconnect(connection)

    async def publish(self, event: JobEvent) -> None:
        """Publish a persisted JobEvent to all connected clients (best-effort)."""
        await self.broadcast(event.model_dump(mode="json"))
