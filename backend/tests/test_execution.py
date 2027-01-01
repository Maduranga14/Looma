"""Comprehensive tests for the Phase 0.5 managed job execution engine."""

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.db.base import Base
from app.execution.cancellation import JobCancelledError
from app.execution.context import JobExecutionContext
from app.execution.dispatcher import JobDispatcher
from app.execution.manager import JobExecutionManager
from app.execution.registry import WorkerRegistry
from app.main import create_app
from app.models.job import JobStatus
from app.models.project import Project
from app.services.job_service import InvalidJobProgressError, JobService


def _poll_until(predicate: Any, timeout: float = 3.0) -> None:
    """Wait deterministically in short steps until predicate() is truthy."""
    deadline = threading.Event()
    elapsed = 0.0
    step = 0.02
    while not predicate():
        if elapsed >= timeout:
            raise TimeoutError("Timed out waiting for condition.")
        deadline.wait(step)
        elapsed += step


def test_execution_config_validation() -> None:
    with pytest.raises(ValidationError):
        Settings(
            environment="test",
            allow_unauthenticated=True,
            job_max_concurrency=0,
            _env_file=None,  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        Settings(
            environment="test",
            allow_unauthenticated=True,
            job_poll_interval_seconds=0.0,
            _env_file=None,  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        Settings(
            environment="test",
            allow_unauthenticated=True,
            job_shutdown_timeout_seconds=-1.0,
            _env_file=None,  # type: ignore[call-arg]
        )


def test_normal_async_and_sync_worker_execution_and_progress(tmp_path: Path) -> None:
    class _SyncTranscodeWorker:
        def __init__(self) -> None:
            self.worker_thread_name: str | None = None

        def execute_sync(self, context: JobExecutionContext) -> dict[str, Any]:
            self.worker_thread_name = threading.current_thread().name
            assert context.input_data == {"clip": "a.mp4"}
            context.report_stage("probing")
            context.report_progress(50, stage="encoding")
            context.report_progress(90)
            return {"output": "done.mp4"}

    class _AsyncCaptionWorker:
        async def execute(self, context: JobExecutionContext) -> dict[str, Any]:
            await context.areport_stage("aligning")
            await context.areport_progress(75, stage="rendering")
            return {"captions": 12}

    sync_worker = _SyncTranscodeWorker()
    registry = WorkerRegistry()
    registry.register("transcode", sync_worker)
    registry.register("caption", _AsyncCaptionWorker())

    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'exec.db'}",
        job_execution_enabled=True,
        job_max_concurrency=1,
        job_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings, worker_registry=registry)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as client:
        proj_id = client.post("/api/v1/projects", json={"name": "Exec Proj"}).json()["id"]
        j1 = client.post(
            f"/api/v1/projects/{proj_id}/jobs",
            json={"job_type": "transcode", "input_data": {"clip": "a.mp4"}},
        ).json()["id"]
        j2 = client.post(
            f"/api/v1/projects/{proj_id}/jobs",
            json={"job_type": "caption"},
        ).json()["id"]

        _poll_until(lambda: client.get(f"/api/v1/jobs/{j1}").json()["status"] == "completed")
        _poll_until(lambda: client.get(f"/api/v1/jobs/{j2}").json()["status"] == "completed")

        r1 = client.get(f"/api/v1/jobs/{j1}").json()
        assert r1["progress"] == 100
        assert r1["result_data"] == {"output": "done.mp4"}
        assert r1["current_stage"] == "encoding"
        assert sync_worker.worker_thread_name is not None
        assert sync_worker.worker_thread_name.startswith("looma-worker")

        r2 = client.get(f"/api/v1/jobs/{j2}").json()
        assert r2["progress"] == 100
        assert r2["result_data"] == {"captions": 12}


def test_progress_monotonicity_enforced_in_context(tmp_path: Path) -> None:
    observed_error: list[Exception] = []

    class _BadProgressWorker:
        def execute_sync(self, context: JobExecutionContext) -> dict[str, Any]:
            context.report_progress(80)
            try:
                context.report_progress(20)
            except InvalidJobProgressError as exc:
                observed_error.append(exc)
            return {"ok": True}

    registry = WorkerRegistry()
    registry.register("transcode", _BadProgressWorker())

    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'prog.db'}",
        job_execution_enabled=True,
        job_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings, worker_registry=registry)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as client:
        proj_id = client.post("/api/v1/projects", json={"name": "Prog Proj"}).json()["id"]
        job_id = client.post(
            f"/api/v1/projects/{proj_id}/jobs", json={"job_type": "transcode"}
        ).json()["id"]

        _poll_until(lambda: client.get(f"/api/v1/jobs/{job_id}").json()["status"] == "completed")
        assert len(observed_error) == 1


def test_max_concurrency_respected_and_failed_claim_never_executes(tmp_path: Path) -> None:
    lock = threading.Lock()
    active_count = 0
    max_observed = 0
    first_entered = threading.Event()
    release_first = threading.Event()

    class _BlockingWorker:
        def execute_sync(self, context: JobExecutionContext) -> dict[str, Any]:
            nonlocal active_count, max_observed
            with lock:
                active_count += 1
                max_observed = max(max_observed, active_count)
            if not first_entered.is_set():
                first_entered.set()
                release_first.wait(timeout=3.0)
            with lock:
                active_count -= 1
            return {"job": context.job_id}

    registry = WorkerRegistry()
    registry.register("transcode", _BlockingWorker())

    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'conc.db'}",
        job_execution_enabled=True,
        job_max_concurrency=1,
        job_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings, worker_registry=registry)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as client:
        proj_id = client.post("/api/v1/projects", json={"name": "Conc"}).json()["id"]
        j1 = client.post(
            f"/api/v1/projects/{proj_id}/jobs", json={"job_type": "transcode"}
        ).json()["id"]
        j2 = client.post(
            f"/api/v1/projects/{proj_id}/jobs", json={"job_type": "transcode"}
        ).json()["id"]

        assert first_entered.wait(timeout=3.0)
        # While j1 is blocked inside worker, j2 must remain queued due to max_concurrency=1
        assert client.get(f"/api/v1/jobs/{j2}").json()["status"] == "queued"
        release_first.set()

        _poll_until(lambda: client.get(f"/api/v1/jobs/{j1}").json()["status"] == "completed")
        _poll_until(lambda: client.get(f"/api/v1/jobs/{j2}").json()["status"] == "completed")
        assert max_observed == 1


@pytest.mark.anyio
async def test_failed_claim_never_invokes_worker(tmp_path: Path) -> None:
    invoked = False

    class _SpyWorker:
        async def execute(self, context: JobExecutionContext) -> dict[str, Any]:
            nonlocal invoked
            invoked = True
            return {}

    from app.db.session import create_db_engine, create_session_factory

    engine = create_db_engine(f"sqlite:///{tmp_path / 'claim.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    svc = JobService(sf)

    try:
        with sf() as db:
            proj = Project(name="Claim")
            db.add(proj)
            db.commit()
            proj_id = proj.id

        job, _ = svc.create_job(proj_id, "transcode")
        # Cancel job before dispatcher runs
        svc.request_cancellation(job.id)

        registry = WorkerRegistry()
        registry.register("transcode", _SpyWorker())
        dispatcher = JobDispatcher(job_service=svc, worker_registry=registry)
        claimed, _ = dispatcher.discover_and_claim(max_claims=1, active_job_ids=set())
        assert claimed == []
        assert invoked is False
    finally:
        engine.dispose()


def test_cooperative_cancellation_of_running_worker(tmp_path: Path) -> None:
    entered = threading.Event()

    class _CancellableWorker:
        def execute_sync(self, context: JobExecutionContext) -> dict[str, Any]:
            entered.set()
            while not context.is_cancelled:
                context.cancellation_token.wait(timeout=0.05)
            raise JobCancelledError()

    registry = WorkerRegistry()
    registry.register("export", _CancellableWorker())

    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'cancel.db'}",
        job_execution_enabled=True,
        job_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings, worker_registry=registry)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as client:
        proj_id = client.post("/api/v1/projects", json={"name": "Cancel Proj"}).json()["id"]
        job_id = client.post(
            f"/api/v1/projects/{proj_id}/jobs", json={"job_type": "export"}
        ).json()["id"]

        assert entered.wait(timeout=3.0)
        cancel_resp = client.post(f"/api/v1/jobs/{job_id}/cancel")
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["status"] in {"cancelling", "cancelled"}

        _poll_until(lambda: client.get(f"/api/v1/jobs/{job_id}").json()["status"] == "cancelled")
        # Repeated cancellation returns 409 safely
        assert client.post(f"/api/v1/jobs/{job_id}/cancel").status_code == 409


def test_worker_exception_persists_safe_failure_and_dispatcher_continues(tmp_path: Path) -> None:
    class _FlakyWorker:
        def execute_sync(self, context: JobExecutionContext) -> dict[str, Any]:
            if context.input_data.get("fail"):
                raise RuntimeError("secret_db_path=C:/Users/private/secret.mp4")
            return {"ok": True}

    registry = WorkerRegistry()
    registry.register("transcribe", _FlakyWorker())

    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'err.db'}",
        job_execution_enabled=True,
        job_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings, worker_registry=registry)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as client:
        proj_id = client.post("/api/v1/projects", json={"name": "Err Proj"}).json()["id"]
        j_fail = client.post(
            f"/api/v1/projects/{proj_id}/jobs",
            json={"job_type": "transcribe", "input_data": {"fail": True}},
        ).json()["id"]
        j_ok = client.post(
            f"/api/v1/projects/{proj_id}/jobs",
            json={"job_type": "transcribe", "input_data": {"fail": False}},
        ).json()["id"]

        _poll_until(lambda: client.get(f"/api/v1/jobs/{j_fail}").json()["status"] == "failed")
        _poll_until(lambda: client.get(f"/api/v1/jobs/{j_ok}").json()["status"] == "completed")

        failed_body = client.get(f"/api/v1/jobs/{j_fail}").json()
        assert failed_body["error_code"] == "WORKER_EXECUTION_ERROR"
        assert "secret_db_path" not in (failed_body["error_message"] or "")
        assert "RuntimeError" not in (failed_body["error_message"] or "")


def test_unsupported_job_type_fails_instead_of_remaining_queued(tmp_path: Path) -> None:
    registry = WorkerRegistry()  # No workers registered

    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'unsup.db'}",
        job_execution_enabled=True,
        job_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings, worker_registry=registry)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as client:
        proj_id = client.post("/api/v1/projects", json={"name": "Unsup Proj"}).json()["id"]
        job_id = client.post(
            f"/api/v1/projects/{proj_id}/jobs", json={"job_type": "reframe"}
        ).json()["id"]

        _poll_until(lambda: client.get(f"/api/v1/jobs/{job_id}").json()["status"] == "failed")
        body = client.get(f"/api/v1/jobs/{job_id}").json()
        assert body["error_code"] == "UNSUPPORTED_JOB_TYPE"


def test_queued_job_survives_restart_and_runs_on_startup(tmp_path: Path) -> None:
    db_path = tmp_path / "restart.db"
    settings_off = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{db_path}",
        job_execution_enabled=False,
    )
    app1 = create_app(settings=settings_off)
    Base.metadata.create_all(bind=app1.state.engine)
    with TestClient(app1) as c1:
        proj_id = c1.post("/api/v1/projects", json={"name": "Restart"}).json()["id"]
        job_id = c1.post(
            f"/api/v1/projects/{proj_id}/jobs", json={"job_type": "caption"}
        ).json()["id"]
        assert c1.get(f"/api/v1/jobs/{job_id}").json()["status"] == "queued"

    class _SimpleWorker:
        async def execute(self, context: JobExecutionContext) -> dict[str, Any]:
            return {"resumed": True}

    registry = WorkerRegistry()
    registry.register("caption", _SimpleWorker())
    settings_on = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{db_path}",
        job_execution_enabled=True,
        job_poll_interval_seconds=0.05,
    )
    app2 = create_app(settings=settings_on, worker_registry=registry)
    with TestClient(app2) as c2:
        _poll_until(lambda: c2.get(f"/api/v1/jobs/{job_id}").json()["status"] == "completed")
        assert c2.get(f"/api/v1/jobs/{job_id}").json()["result_data"] == {"resumed": True}


@pytest.mark.anyio
async def test_graceful_shutdown_timeout_preserves_unfinished_job_for_recovery(
    tmp_path: Path,
) -> None:
    entered = asyncio.Event()

    class _HungAsyncWorker:
        async def execute(self, context: JobExecutionContext) -> dict[str, Any]:
            entered.set()
            # Intentionally ignore cancellation token to exercise shutdown timeout
            await asyncio.sleep(10.0)
            return {}

    from app.db.session import create_db_engine, create_session_factory

    engine = create_db_engine(f"sqlite:///{tmp_path / 'shutdown.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    svc = JobService(sf)

    try:
        with sf() as db:
            proj = Project(name="Shutdown")
            db.add(proj)
            db.commit()
            proj_id = proj.id

        job, _ = svc.create_job(proj_id, "export")
        registry = WorkerRegistry()
        registry.register("export", _HungAsyncWorker())
        manager = JobExecutionManager(
            job_service=svc,
            worker_registry=registry,
            max_concurrency=1,
            poll_interval_seconds=0.05,
            shutdown_timeout_seconds=0.1,
        )
        await manager.start()
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        await manager.stop()

        # Must NOT be falsely marked completed; remains cancelling for startup recovery
        assert svc.get_job(job.id).status == JobStatus.CANCELLING.value

        # Startup recovery marks it failed with INTERRUPTED_BY_SHUTDOWN
        recovered = svc.recover_interrupted_jobs()
        assert recovered == [job.id]
        assert svc.get_job(job.id).error_code == "INTERRUPTED_BY_SHUTDOWN"
    finally:
        engine.dispose()
