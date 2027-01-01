"""Concurrency and reliability regression tests for JobService and Job API."""

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError, OperationalError

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.models.job import Job, JobStatus
from app.models.project import Project
from app.services.job_service import (
    InvalidJobProgressError,
    InvalidJobTransitionError,
    JobService,
)
from app.ws.manager import ConnectionManager


def _setup_file_service(tmp_path: Path) -> tuple[JobService, str, Any]:
    db_path = tmp_path / "concurrent.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(bind=engine)
    session_factory = create_session_factory(engine)
    svc = JobService(session_factory)

    with session_factory() as db:
        project = Project(name="Concurrent Project")
        db.add(project)
        db.commit()
        project_id = project.id

    return svc, project_id, engine


def test_concurrent_start_job_allows_only_one_winner(tmp_path: Path) -> None:
    svc, project_id, engine = _setup_file_service(tmp_path)
    try:
        job, _ = svc.create_job(project_id, "transcode")
        barrier = threading.Barrier(2)

        def _worker() -> str:
            barrier.wait(timeout=5)
            try:
                svc.start_job(job.id, stage="init")
                return "started"
            except InvalidJobTransitionError:
                return "rejected"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: _worker(), range(2)))

        assert results.count("started") == 1
        assert results.count("rejected") == 1
        assert svc.get_job(job.id).status == JobStatus.RUNNING.value
    finally:
        engine.dispose()


def test_concurrent_start_and_cancellation_never_revives_cancelled_job(tmp_path: Path) -> None:
    svc, project_id, engine = _setup_file_service(tmp_path)
    try:
        for _ in range(10):
            job, _ = svc.create_job(project_id, "reframe")
            barrier = threading.Barrier(2)

            def _start(jid: str = job.id, b: threading.Barrier = barrier) -> str:
                b.wait(timeout=5)
                try:
                    svc.start_job(jid)
                    return "started"
                except InvalidJobTransitionError:
                    return "start_rejected"

            def _cancel(jid: str = job.id, b: threading.Barrier = barrier) -> str:
                b.wait(timeout=5)
                try:
                    svc.request_cancellation(jid)
                    return "cancelled"
                except InvalidJobTransitionError:
                    return "cancel_rejected"

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_start = pool.submit(_start)
                f_cancel = pool.submit(_cancel)
                r_start = f_start.result()
                r_cancel = f_cancel.result()

            final_status = svc.get_job(job.id).status
            if r_cancel == "cancelled" and r_start == "start_rejected":
                assert final_status == JobStatus.CANCELLED.value
            elif r_start == "started" and r_cancel == "cancelled":
                # start_job committed first, then request_cancellation moved running -> cancelling
                assert final_status == JobStatus.CANCELLING.value
            else:
                pytest.fail(
                    f"Unexpected outcome: start={r_start}, cancel={r_cancel}, db={final_status}"
                )
    finally:
        engine.dispose()


def test_concurrent_completion_and_cancellation_never_overwrites_completed(tmp_path: Path) -> None:
    svc, project_id, engine = _setup_file_service(tmp_path)
    try:
        for _ in range(10):
            job, _ = svc.create_job(project_id, "export")
            svc.start_job(job.id)
            barrier = threading.Barrier(2)

            def _complete(jid: str = job.id, b: threading.Barrier = barrier) -> str:
                b.wait(timeout=5)
                try:
                    svc.complete_job(jid, {"ok": True})
                    return "completed"
                except InvalidJobTransitionError:
                    return "complete_rejected"

            def _cancel(jid: str = job.id, b: threading.Barrier = barrier) -> str:
                b.wait(timeout=5)
                try:
                    svc.request_cancellation(jid)
                    return "cancelling"
                except InvalidJobTransitionError:
                    return "cancel_rejected"

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_comp = pool.submit(_complete)
                f_canc = pool.submit(_cancel)
                r_comp = f_comp.result()
                r_canc = f_canc.result()

            final_job = svc.get_job(job.id)
            assert r_comp == "completed"
            assert final_job.status == JobStatus.COMPLETED.value
            assert final_job.progress == 100
            assert r_canc in {"cancelling", "cancel_rejected"}
    finally:
        engine.dispose()


def test_concurrent_progress_updates_are_monotonic(tmp_path: Path) -> None:
    svc, project_id, engine = _setup_file_service(tmp_path)
    try:
        job, _ = svc.create_job(project_id, "transcribe")
        svc.start_job(job.id)

        values = [20, 80, 40, 95, 60]
        barrier = threading.Barrier(len(values))

        def _update(val: int) -> str:
            barrier.wait(timeout=5)
            try:
                svc.update_progress(job.id, val)
                return "ok"
            except InvalidJobProgressError:
                return "regressed"

        with ThreadPoolExecutor(max_workers=len(values)) as pool:
            outcomes = list(pool.map(_update, values))

        assert "ok" in outcomes
        assert svc.get_job(job.id).progress == 95
    finally:
        engine.dispose()


def test_project_deletion_race_translates_fk_error_to_404(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "fk_race.db"
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{db_path}",
        job_execution_enabled=False,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as client:
        # Simulate race: project exists during initial check, then disappears before commit
        svc: JobService = app.state.job_service
        original_get = svc._session_factory

        class _RacingSessionFactory:
            def __call__(self) -> Any:
                session = original_get()
                orig_get_fn = session.get

                def _fake_get(entity: Any, ident: Any, *args: Any, **kwargs: Any) -> Any:
                    if entity is Project:
                        return Project(id=str(ident), name="Ghost")
                    return orig_get_fn(entity, ident, *args, **kwargs)

                monkeypatch.setattr(session, "get", _fake_get)
                return session

        monkeypatch.setattr(svc, "_session_factory", _RacingSessionFactory())

        resp = client.post(
            "/api/v1/projects/nonexistent-id/jobs",
            json={"job_type": "transcode"},
        )
        assert resp.status_code == 404

        # Unrelated IntegrityError must NOT be masked as ProjectNotFoundError
        monkeypatch.undo()
        proj_id = client.post("/api/v1/projects", json={"name": "Real"}).json()["id"]
        with pytest.raises(IntegrityError):
            svc.create_job(proj_id, cast(str, None))


def test_broadcast_failure_does_not_fail_api_and_failed_transition_emits_no_event(
    client: TestClient,
) -> None:
    project_id = client.post("/api/v1/projects", json={"name": "WS Resilience"}).json()["id"]
    manager: ConnectionManager = cast(FastAPI, client.app).state.ws_manager
    svc: JobService = cast(FastAPI, client.app).state.job_service

    class _FailingSocket:
        async def send_json(self, _data: dict[str, Any]) -> None:
            raise RuntimeError("broken pipe")

    # Register a failing socket directly in ConnectionManager
    manager._connections.add(cast(Any, _FailingSocket()))
    assert manager.active_count == 1

    # Job creation succeeds despite failing WS broadcast, and stale socket is pruned
    create_resp = client.post(
        f"/api/v1/projects/{project_id}/jobs",
        json={"job_type": "export"},
    )
    assert create_resp.status_code == 201
    job_id = create_resp.json()["id"]
    assert manager.active_count == 0
    assert svc.get_job(job_id).status == JobStatus.QUEUED.value

    # Cancel also succeeds with a failing socket
    manager._connections.add(cast(Any, _FailingSocket()))
    cancel_resp = client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"
    assert manager.active_count == 0

    # Failed transition (409 on already-cancelled job) emits NO event
    with client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json() == {"type": "connection.established"}
        conflict_resp = client.post(f"/api/v1/jobs/{job_id}/cancel")
        assert conflict_resp.status_code == 409

        # Send ping to verify no job event was queued before pong
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


def test_event_snapshot_consistency_when_subsequent_transition_interleaves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, project_id, engine = _setup_file_service(tmp_path)
    try:
        job, _ = svc.create_job(project_id, "transcode")

        # Wrap session_factory so that after start_job commits, a concurrent
        # complete_job commits before start_job returns.
        orig_factory = svc._session_factory
        complete_triggered = threading.Event()

        class _InterleavingSessionFactory:
            def __call__(self) -> Any:
                session = orig_factory()
                orig_commit = session.commit

                def _interleaved_commit() -> None:
                    orig_commit()
                    if not complete_triggered.is_set():
                        complete_triggered.set()
                        JobService(orig_factory).complete_job(job.id, {"done": True})

                monkeypatch.setattr(session, "commit", _interleaved_commit)
                return session

        monkeypatch.setattr(svc, "_session_factory", _InterleavingSessionFactory())
        started_job, started_event = svc.start_job(job.id, stage="probing")

        # Request A's returned job & event must reflect its own transition, not complete_job()
        assert started_job.status == JobStatus.RUNNING.value
        assert started_job.progress == 0
        assert started_job.current_stage == "probing"
        assert started_event.type == "job.started"
        assert started_event.status == JobStatus.RUNNING.value
        assert started_event.progress == 0
        assert started_event.stage == "probing"

        # DB itself reflects the subsequent completed transition
        monkeypatch.undo()
        assert svc.get_job(job.id).status == JobStatus.COMPLETED.value
    finally:
        engine.dispose()


def test_commit_failure_rolls_back_and_emits_no_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "commit_fail.db"
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{db_path}",
        job_execution_enabled=False,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app, raise_server_exceptions=False) as client:
        project_id = client.post("/api/v1/projects", json={"name": "Commit Fail"}).json()["id"]
        job_id = client.post(
            f"/api/v1/projects/{project_id}/jobs", json={"job_type": "export"}
        ).json()["id"]

        svc: JobService = app.state.job_service
        orig_factory = svc._session_factory

        class _FailingCommitFactory:
            def __call__(self) -> Any:
                session = orig_factory()

                def _fail_commit() -> None:
                    raise OperationalError("COMMIT", {}, Exception("disk I/O error"))

                monkeypatch.setattr(session, "commit", _fail_commit)
                return session

        with client.websocket_connect("/ws/events") as ws:
            assert ws.receive_json() == {"type": "connection.established"}

            monkeypatch.setattr(svc, "_session_factory", _FailingCommitFactory())
            resp = client.post(f"/api/v1/jobs/{job_id}/cancel")
            assert resp.status_code == 500

            # No event should have been broadcast
            ws.send_json({"type": "ping"})
            assert ws.receive_json() == {"type": "pong"}

        # Job remains queued in DB after rollback
        monkeypatch.undo()
        assert svc.get_job(job_id).status == JobStatus.QUEUED.value


def test_update_returning_refreshes_existing_identity_map_instance(tmp_path: Path) -> None:
    svc, project_id, engine = _setup_file_service(tmp_path)
    try:
        created, _ = svc.create_job(project_id, "caption")
        session_factory = create_session_factory(engine)
        with session_factory() as db:
            stale = db.get(Job, created.id)
            assert stale is not None
            assert stale.status == JobStatus.QUEUED.value

            stmt = (
                update(Job)
                .where(Job.id == created.id, Job.status == JobStatus.QUEUED.value)
                .values(status=JobStatus.RUNNING.value, current_stage="aligning")
                .returning(Job)
                .execution_options(populate_existing=True)
            )
            returned = db.execute(stmt).scalar_one()
            assert returned is stale
            assert returned.status == JobStatus.RUNNING.value
            assert returned.current_stage == "aligning"
            db.commit()
    finally:
        engine.dispose()
