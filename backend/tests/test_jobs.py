"""Tests for persistent Job lifecycle, API endpoints, WS events, and recovery."""

from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app
from app.models.job import JobStatus
from app.services.job_service import (
    InvalidJobProgressError,
    InvalidJobTransitionError,
    JobService,
)
from app.ws.manager import ConnectionManager


def _job_service(client: TestClient) -> JobService:
    return cast(FastAPI, client.app).state.job_service


def _ws_manager(client: TestClient) -> ConnectionManager:
    return cast(FastAPI, client.app).state.ws_manager


def _create_project(client: TestClient, name: str = "Test Project") -> str:
    resp = client.post("/api/v1/projects", json={"name": name})
    assert resp.status_code == 201
    return str(resp.json()["id"])


def test_job_api_crud_and_pagination(client: TestClient) -> None:
    project_id = _create_project(client)

    # Create two jobs
    r1 = client.post(
        f"/api/v1/projects/{project_id}/jobs",
        json={"job_type": "transcode", "input_data": {"source": "clip1.mp4"}},
    )
    r2 = client.post(
        f"/api/v1/projects/{project_id}/jobs",
        json={"job_type": "transcribe", "input_data": {"language": "en"}},
    )
    assert r1.status_code == 201
    assert r2.status_code == 201
    job1_id = r1.json()["id"]
    assert r1.json()["status"] == "queued"
    assert r1.json()["progress"] == 0

    # List with pagination
    list_resp = client.get(f"/api/v1/projects/{project_id}/jobs?limit=1&offset=0")
    assert list_resp.status_code == 200
    body = list_resp.json()
    assert body["total"] == 2
    assert len(body["items"]) == 1

    # Get by ID
    get_resp = client.get(f"/api/v1/jobs/{job1_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == job1_id

    # Cross-project scoping rejects unrelated project_id
    other_project = _create_project(client, name="Other Project")
    scoped_resp = client.get(f"/api/v1/jobs/{job1_id}?project_id={other_project}")
    assert scoped_resp.status_code == 404


def test_job_api_invalid_project_and_job_type(client: TestClient) -> None:
    assert (
        client.post(
            "/api/v1/projects/nonexistent/jobs",
            json={"job_type": "transcode"},
        ).status_code
        == 404
    )
    assert client.get("/api/v1/projects/nonexistent/jobs").status_code == 404
    assert client.get("/api/v1/jobs/nonexistent").status_code == 404
    assert client.post("/api/v1/jobs/nonexistent/cancel").status_code == 404

    project_id = _create_project(client)
    bad_type = client.post(
        f"/api/v1/projects/{project_id}/jobs",
        json={"job_type": "unknown_type"},
    )
    assert bad_type.status_code == 422


def test_job_endpoints_require_auth(auth_client: tuple[TestClient, str]) -> None:
    client, token = auth_client
    headers = {"Authorization": f"Bearer {token}"}
    proj_resp = client.post("/api/v1/projects", json={"name": "Auth Proj"}, headers=headers)
    project_id = proj_resp.json()["id"]

    assert (
        client.post(f"/api/v1/projects/{project_id}/jobs", json={"job_type": "export"}).status_code
        == 401
    )
    assert client.get(f"/api/v1/projects/{project_id}/jobs").status_code == 401
    assert client.get("/api/v1/jobs/some-id").status_code == 401
    assert client.post("/api/v1/jobs/some-id/cancel").status_code == 401


def test_job_lifecycle_valid_and_invalid_transitions(client: TestClient) -> None:
    project_id = _create_project(client)
    svc = _job_service(client)

    # queued -> running -> progress -> stage -> completed
    job, _ = svc.create_job(project_id, "reframe", {"ratio": "9:16"})
    job, started_evt = svc.start_job(job.id, stage="probing")
    assert job.status == JobStatus.RUNNING.value
    assert job.started_at is not None
    assert started_evt.type == "job.started"

    job, prog_evt = svc.update_progress(job.id, 45, stage="reframing")
    assert job.progress == 45
    assert job.current_stage == "reframing"
    assert prog_evt.type == "job.progress"

    job, stage_evt = svc.update_stage(job.id, "encoding")
    assert job.current_stage == "encoding"
    assert stage_evt.progress == 45

    # Progress bounds & monotonicity
    with pytest.raises(InvalidJobProgressError):
        svc.update_progress(job.id, -1)
    with pytest.raises(InvalidJobProgressError):
        svc.update_progress(job.id, 101)
    with pytest.raises(InvalidJobProgressError):
        svc.update_progress(job.id, 30)

    job, comp_evt = svc.complete_job(job.id, result_data={"output": "out.mp4"})
    assert job.status == JobStatus.COMPLETED.value
    assert job.progress == 100
    assert job.completed_at is not None
    assert comp_evt.type == "job.completed"

    # Terminal immutability
    with pytest.raises(InvalidJobTransitionError):
        svc.start_job(job.id)
    with pytest.raises(InvalidJobTransitionError):
        svc.update_progress(job.id, 100)
    with pytest.raises(InvalidJobTransitionError):
        svc.fail_job(job.id, "ERR", "nope")
    with pytest.raises(InvalidJobTransitionError):
        svc.request_cancellation(job.id)


def test_job_failure_and_cancellation_transitions(client: TestClient) -> None:
    project_id = _create_project(client)
    svc = _job_service(client)

    # running -> failed
    j_fail, _ = svc.create_job(project_id, "transcribe")
    svc.start_job(j_fail.id)
    j_fail, fail_evt = svc.fail_job(j_fail.id, "E_AUDIO", "No audio stream")
    assert j_fail.status == JobStatus.FAILED.value
    assert j_fail.error_code == "E_AUDIO"
    assert j_fail.error_message == "No audio stream"
    assert fail_evt.type == "job.failed"

    with pytest.raises(InvalidJobTransitionError):
        svc.start_job(j_fail.id)

    # queued -> cancelled via API
    j_q = client.post(
        f"/api/v1/projects/{project_id}/jobs", json={"job_type": "caption"}
    ).json()
    cancel_q = client.post(f"/api/v1/jobs/{j_q['id']}/cancel")
    assert cancel_q.status_code == 200
    assert cancel_q.json()["status"] == "cancelled"

    # Terminal job cancel via API returns 409
    assert client.post(f"/api/v1/jobs/{j_q['id']}/cancel").status_code == 409

    # running -> cancelling -> cancelled
    j_run, _ = svc.create_job(project_id, "export")
    svc.start_job(j_run.id)
    cancel_req = client.post(f"/api/v1/jobs/{j_run.id}/cancel")
    assert cancel_req.status_code == 200
    assert cancel_req.json()["status"] == "cancelling"

    j_cancelled, cancelled_evt = svc.finalize_cancellation(j_run.id)
    assert j_cancelled.status == JobStatus.CANCELLED.value
    assert cancelled_evt.type == "job.cancelled"

    # cancelling -> completed when genuine completion occurs before interruption
    j_race, _ = svc.create_job(project_id, "export")
    svc.start_job(j_race.id)
    svc.request_cancellation(j_race.id)
    j_race, _ = svc.complete_job(j_race.id, {"ok": True})
    assert j_race.status == JobStatus.COMPLETED.value


def test_project_deletion_cascades_to_jobs(client: TestClient) -> None:
    project_id = _create_project(client)
    job_resp = client.post(
        f"/api/v1/projects/{project_id}/jobs", json={"job_type": "transcode"}
    )
    job_id = job_resp.json()["id"]

    del_resp = client.delete(f"/api/v1/projects/{project_id}")
    assert del_resp.status_code == 204
    assert client.get(f"/api/v1/jobs/{job_id}").status_code == 404


def test_websocket_job_events_and_disconnect_resilience(client: TestClient) -> None:
    project_id = _create_project(client)
    manager = _ws_manager(client)

    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json() == {"type": "connection.established"}

        # Creating job persists and broadcasts job.created without input_data
        resp = client.post(
            f"/api/v1/projects/{project_id}/jobs",
            json={"job_type": "transcode", "input_data": {"secret_path": "C:/private.mp4"}},
        )
        assert resp.status_code == 201
        job_id = resp.json()["id"]

        event = ws.receive_json()
        assert event["type"] == "job.created"
        assert event["job_id"] == job_id
        assert event["project_id"] == project_id
        assert event["status"] == "queued"
        assert event["progress"] == 0
        assert "input_data" not in event
        assert "secret_path" not in str(event)

    # Disconnected client must not prevent job persistence or cancellation
    assert manager.active_count == 0
    cancel_resp = client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"


def test_interrupted_job_recovery_and_idempotency(tmp_path: Path) -> None:
    db_path = tmp_path / "recovery.db"
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{db_path}",
        job_execution_enabled=False,
    )

    # Seed DB with queued, running, cancelling, and completed jobs
    app1 = create_app(settings=settings)
    Base.metadata.create_all(bind=app1.state.engine)
    svc1: JobService = app1.state.job_service

    with app1.state.session_factory() as db:
        from app.models.project import Project

        proj = Project(name="Recovery Project")
        db.add(proj)
        db.commit()
        proj_id = proj.id

    j_queued, _ = svc1.create_job(proj_id, "transcode")
    j_running, _ = svc1.create_job(proj_id, "reframe")
    svc1.start_job(j_running.id)
    j_cancelling, _ = svc1.create_job(proj_id, "export")
    svc1.start_job(j_cancelling.id)
    svc1.request_cancellation(j_cancelling.id)
    j_done, _ = svc1.create_job(proj_id, "caption")
    svc1.start_job(j_done.id)
    svc1.complete_job(j_done.id)
    app1.state.engine.dispose()

    # Restart app: lifespan runs recover_interrupted_jobs()
    app2 = create_app(settings=settings)
    with TestClient(app2) as client2:
        svc2: JobService = app2.state.job_service

        assert svc2.get_job(j_queued.id).status == JobStatus.QUEUED.value
        assert svc2.get_job(j_done.id).status == JobStatus.COMPLETED.value

        recovered_run = svc2.get_job(j_running.id)
        assert recovered_run.status == JobStatus.FAILED.value
        assert recovered_run.error_code == "INTERRUPTED_BY_SHUTDOWN"
        assert "running" in (recovered_run.error_message or "")

        recovered_cancel = svc2.get_job(j_cancelling.id)
        assert recovered_cancel.status == JobStatus.FAILED.value
        assert recovered_cancel.error_code == "INTERRUPTED_BY_SHUTDOWN"
        assert "cancelling" in (recovered_cancel.error_message or "")

        # Idempotent on repeated invocation
        assert svc2.recover_interrupted_jobs() == []
        assert client2.get("/health").status_code == 200
