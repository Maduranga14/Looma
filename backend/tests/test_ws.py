"""Tests for WebSocket event stream, authentication, validation, and cleanup."""

from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.ws.manager import ConnectionManager


def _ws_manager(client: TestClient) -> ConnectionManager:
    return cast(FastAPI, client.app).state.ws_manager


def test_websocket_connection_ping_and_cleanup(client: TestClient) -> None:
    manager = _ws_manager(client)
    assert manager.active_count == 0

    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json() == {"type": "connection.established"}
        assert manager.active_count == 1

        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}

    assert manager.active_count == 0


def test_websocket_handles_malformed_messages_gracefully(client: TestClient) -> None:
    manager = _ws_manager(client)

    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json() == {"type": "connection.established"}

        # Invalid JSON
        ws.send_text("{not-valid-json")
        err1 = ws.receive_json()
        assert err1["type"] == "error"

        # Valid JSON array instead of object
        ws.send_text("[1, 2, 3]")
        err2 = ws.receive_json()
        assert err2["type"] == "error"

        # Valid JSON string instead of object
        ws.send_text('"ping"')
        err3 = ws.receive_json()
        assert err3["type"] == "error"

        # Connection remains alive and responsive
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
        assert manager.active_count == 1

    assert manager.active_count == 0


def test_websocket_auth_enforced(auth_client: tuple[TestClient, str]) -> None:
    client, token = auth_client
    manager = _ws_manager(client)

    # Missing token rejected before registration
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/events"):
            pass
    assert manager.active_count == 0

    # Invalid token rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/ws/events", headers={"Authorization": "Bearer wrong-token"}
        ):
            pass
    assert manager.active_count == 0

    # Query-string token is no longer accepted
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/events?token={token}"):
            pass
    assert manager.active_count == 0

    # Valid Authorization: Bearer header succeeds
    with client.websocket_connect(
        "/ws/events", headers={"Authorization": f"Bearer {token}"}
    ) as ws:
        assert ws.receive_json() == {"type": "connection.established"}
        assert manager.active_count == 1

    assert manager.active_count == 0


@pytest.mark.anyio
async def test_connection_manager_broadcast_and_pruning() -> None:
    class _FakeWebSocket:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.accepted = False
            self.sent: list[dict] = []

        async def accept(self) -> None:
            self.accepted = True

        async def send_json(self, data: dict) -> None:
            if self.fail:
                raise RuntimeError("socket closed")
            self.sent.append(data)

    manager = ConnectionManager()
    healthy = _FakeWebSocket(fail=False)
    stale = _FakeWebSocket(fail=True)

    await manager.connect(healthy)  # type: ignore[arg-type]
    await manager.connect(stale)  # type: ignore[arg-type]
    assert manager.active_count == 2

    await manager.broadcast({"type": "job.progress", "progress": 50})
    assert healthy.sent == [{"type": "job.progress", "progress": 50}]
    assert manager.active_count == 1
