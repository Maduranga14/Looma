"""Tests for Project CRUD endpoints and input validation."""

import pytest
from fastapi.testclient import TestClient


def test_project_crud_lifecycle(client: TestClient) -> None:
    # Create (with surrounding whitespace trimmed)
    create_resp = client.post(
        "/api/v1/projects",
        json={
            "name": "  Morning Routine Short  ",
            "description": "Vertical cut for YouTube Shorts",
            "target_platform": "youtube_shorts",
            "aspect_ratio": "9:16",
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert created["name"] == "Morning Routine Short"
    assert created["target_platform"] == "youtube_shorts"
    project_id = created["id"]

    # List
    list_resp = client.get("/api/v1/projects")
    assert list_resp.status_code == 200
    projects = list_resp.json()
    assert len(projects) == 1
    assert projects[0]["id"] == project_id

    # Get single
    get_resp = client.get(f"/api/v1/projects/{project_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == project_id

    # Delete
    del_resp = client.delete(f"/api/v1/projects/{project_id}")
    assert del_resp.status_code == 204

    # Confirm deleted & deleting again returns 404
    assert client.get(f"/api/v1/projects/{project_id}").status_code == 404
    assert client.delete(f"/api/v1/projects/{project_id}").status_code == 404


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
def test_create_project_rejects_empty_or_whitespace_name(client: TestClient, name: str) -> None:
    resp = client.post("/api/v1/projects", json={"name": name})
    assert resp.status_code == 422


@pytest.mark.parametrize("aspect_ratio", ["invalid", "0:0", "21:9", "abc:def"])
def test_create_project_rejects_unsupported_aspect_ratio(
    client: TestClient, aspect_ratio: str
) -> None:
    resp = client.post(
        "/api/v1/projects",
        json={"name": "Valid Name", "aspect_ratio": aspect_ratio},
    )
    assert resp.status_code == 422


def test_create_project_rejects_invalid_target_platform(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/projects",
        json={"name": "Valid Name", "target_platform": "vimeo"},
    )
    assert resp.status_code == 422
