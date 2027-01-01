"""Tests for health, schema readiness, capabilities, and API token authentication."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.security import is_token_valid
from app.main import create_app


def test_health_endpoint_ready(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["database"] == "ok"
    assert payload["schema_status"] == "ready"
    assert payload["app_name"] == "Looma Backend"


def test_health_endpoint_uninitialized_schema(tmp_path: Path) -> None:
    db_path = tmp_path / "unmigrated.db"
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{db_path}",
    )
    app = create_app(settings=settings)
    with TestClient(app) as unmigrated_client:
        response = unmigrated_client.get("/health")
        assert response.status_code == 503
        payload = response.json()
        assert payload["status"] == "degraded"
        assert payload["database"] == "ok"
        assert payload["schema_status"] == "uninitialized"


def test_capabilities_endpoint(client: TestClient) -> None:
    response = client.get("/api/v1/capabilities")
    assert response.status_code == 200
    payload = response.json()
    assert "platform" in payload
    assert "python_version" in payload
    assert isinstance(payload["ffmpeg_available"], bool)
    assert isinstance(payload["ffprobe_available"], bool)


def test_auth_enforced_on_protected_rest_endpoints(auth_client: tuple[TestClient, str]) -> None:
    client, token = auth_client

    # Health remains accessible for liveness checks
    assert client.get("/health").status_code == 200

    # Protected endpoints reject missing, invalid, and non-ASCII tokens
    for endpoint in ("/api/v1/capabilities", "/api/v1/projects"):
        assert client.get(endpoint).status_code == 401
        assert client.get(endpoint, headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get(endpoint, headers={"Authorization": "Bearer "}).status_code == 401

    assert (
        client.post(
            "/api/v1/projects",
            json={"name": "Unauthorized"},
        ).status_code
        == 401
    )

    # Non-ASCII token comparison must fail closed without 500
    assert is_token_valid("tökén-non-ascii", token) is False

    # Valid bearer token succeeds
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/v1/capabilities", headers=headers).status_code == 200
    assert client.get("/api/v1/projects", headers=headers).status_code == 200
