"""Deterministic concurrency and lifecycle regression tests for Phase 0.5.1."""

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError

from app.db.base import Base
from app.db.session import create_db_engine, create_session_factory
from app.execution.context import JobExecutionContext
from app.execution.manager import JobExecutionManager
from app.execution.registry import WorkerRegistry
from app.models.job import JobStatus
from app.models.project import Project
from app.services.job_service import JobService


def _setup_service(tmp_path: Path) -> tuple[JobService, str, Any]:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'exec_hardening.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    svc = JobService(sf)
    with sf() as db:
        proj = Project(name="Hardening Project")
        db.add(proj)
        db.commit()
        proj_id = proj.id
    return svc, proj_id, engine


def test_worker_registry_rejects_duplicate_unless_overwrite_true() -> None:
    class _W1:
        async def execute(self, context: JobExecutionContext) -> dict[str, Any]:
            return {"v": 1}

    class _W2:
        async def execute(self, context: JobExecutionContext) -> dict[str, Any]:
            return {"v": 2}

    registry = WorkerRegistry()
    w1, w2 = _W1(), _W2()
    registry.register("transcode", w1)

    with pytest.raises(ValueError, match="already registered"):
        registry.register("transcode", w2)
    assert registry.get("transcode") is w1

    registry.register("transcode", w2, overwrite=True)
    assert registry.get("transcode") is w2


@pytest.mark.anyio
async def test_cancellation_between_claim_and_token_registration_prevents_worker_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, proj_id, engine = _setup_service(tmp_path)
    worker_invoked = False

    class _SpyWorker:
        async def execute(self, context: JobExecutionContext) -> dict[str, Any]:
            nonlocal worker_invoked
            worker_invoked = True
            return {}

    try:
        job, _ = svc.create_job(proj_id, "transcode")
        registry = WorkerRegistry()
        registry.register("transcode", _SpyWorker())
        manager = JobExecutionManager(
            job_service=svc,
            worker_registry=registry,
            poll_interval_seconds=0.05,
        )

        orig_claim = manager._dispatcher.discover_and_claim

        def _claim_with_interleaved_cancel(*args: Any, **kwargs: Any) -> Any:
            claimed, events = orig_claim(*args, **kwargs)
            if claimed:
                # Cancel in DB before manager registers _active[job.id] and token
                svc.request_cancellation(job.id)
            return claimed, events

        monkeypatch.setattr(
            manager._dispatcher, "discover_and_claim", _claim_with_interleaved_cancel
        )

        await manager.start()
        for _ in range(100):
            if svc.get_job(job.id).status == JobStatus.CANCELLED.value:
                break
            await asyncio.sleep(0.02)
        await manager.stop()

        assert svc.get_job(job.id).status == JobStatus.CANCELLED.value
        assert worker_invoked is False
    finally:
        engine.dispose()


@pytest.mark.anyio
async def test_cancellation_after_registration_before_worker_invocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, proj_id, engine = _setup_service(tmp_path)
    worker_invoked = False

    class _SpyWorker:
        async def execute(self, context: JobExecutionContext) -> dict[str, Any]:
            nonlocal worker_invoked
            worker_invoked = True
            return {}

    try:
        job, _ = svc.create_job(proj_id, "caption")
        registry = WorkerRegistry()
        registry.register("caption", _SpyWorker())
        manager = JobExecutionManager(
            job_service=svc,
            worker_registry=registry,
            poll_interval_seconds=0.05,
        )

        orig_get_job = svc.get_job

        def _get_job_and_cancel(jid: str, project_id: str | None = None) -> Any:
            if jid == job.id and jid in manager._active:
                svc.request_cancellation(jid)
                manager.notify_cancellation(jid)
            return orig_get_job(jid, project_id=project_id)

        monkeypatch.setattr(svc, "get_job", _get_job_and_cancel)

        await manager.start()
        for _ in range(100):
            if orig_get_job(job.id).status == JobStatus.CANCELLED.value:
                break
            await asyncio.sleep(0.02)
        await manager.stop()

        assert orig_get_job(job.id).status == JobStatus.CANCELLED.value
        assert worker_invoked is False
    finally:
        engine.dispose()


@pytest.mark.anyio
async def test_sync_worker_ownership_retained_and_restart_blocked_until_thread_exits(
    tmp_path: Path,
) -> None:
    svc, proj_id, engine = _setup_service(tmp_path)
    entered = threading.Event()
    release_worker = threading.Event()
    finished = threading.Event()

    class _NonCooperativeSyncWorker:
        def execute_sync(self, context: JobExecutionContext) -> dict[str, Any]:
            entered.set()
            # Ignores cancellation token until test explicitly releases it
            release_worker.wait(timeout=5.0)
            finished.set()
            return {"done": True}

    try:
        job, _ = svc.create_job(proj_id, "export")
        registry = WorkerRegistry()
        registry.register("export", _NonCooperativeSyncWorker())
        manager = JobExecutionManager(
            job_service=svc,
            worker_registry=registry,
            max_concurrency=1,
            poll_interval_seconds=0.05,
            shutdown_timeout_seconds=0.05,
        )

        await manager.start()
        assert await asyncio.to_thread(entered.wait, 3.0)

        # Shutdown times out while sync thread is still blocked
        await manager.stop()
        assert job.id in manager.draining_sync_job_ids
        assert job.id in manager.active_job_ids
        # Job transitioned to cancelling during stop() and was not falsely completed
        assert svc.get_job(job.id).status == JobStatus.CANCELLING.value

        # Manager cannot restart while old sync worker thread is still executing
        with pytest.raises(RuntimeError, match="still active"):
            await manager.start()

        # Release the sync worker thread and verify ownership clears
        release_worker.set()
        assert await asyncio.to_thread(finished.wait, 3.0)
        for _ in range(100):
            if not manager.draining_sync_job_ids:
                break
            await asyncio.sleep(0.01)
        assert manager.draining_sync_job_ids == set()
        assert manager.active_job_ids == set()

        # Startup recovery marks the interrupted cancelling job as failed
        recovered = svc.recover_interrupted_jobs()
        assert recovered == [job.id]
        assert svc.get_job(job.id).status == JobStatus.FAILED.value
        assert svc.get_job(job.id).error_code == "INTERRUPTED_BY_SHUTDOWN"
    finally:
        release_worker.set()
        engine.dispose()


@pytest.mark.anyio
async def test_wake_event_during_dispatch_is_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, proj_id, engine = _setup_service(tmp_path)
    j1, _ = svc.create_job(proj_id, "transcode")
    j2, _ = svc.create_job(proj_id, "transcode")
    completed_events: dict[str, asyncio.Event] = {
        j1.id: asyncio.Event(),
        j2.id: asyncio.Event(),
    }

    class _FastWorker:
        async def execute(self, context: JobExecutionContext) -> dict[str, Any]:
            return {"id": context.job_id}

    try:
        registry = WorkerRegistry()
        registry.register("transcode", _FastWorker())
        # Long poll interval proves j2 is dispatched via preserved wake_event, not polling
        manager = JobExecutionManager(
            job_service=svc,
            worker_registry=registry,
            max_concurrency=1,
            poll_interval_seconds=60.0,
        )

        orig_dispatch_once = manager._dispatch_once
        notified_during_dispatch = False

        async def _dispatch_with_wake() -> None:
            nonlocal notified_during_dispatch
            await orig_dispatch_once()
            if not notified_during_dispatch:
                notified_during_dispatch = True
                manager.notify_new_job()

        monkeypatch.setattr(manager, "_dispatch_once", _dispatch_with_wake)

        await manager.start()
        for _ in range(100):
            if (
                svc.get_job(j1.id).status == JobStatus.COMPLETED.value
                and svc.get_job(j2.id).status == JobStatus.COMPLETED.value
            ):
                break
            await asyncio.sleep(0.02)
        await manager.stop()

        assert svc.get_job(j1.id).status == JobStatus.COMPLETED.value
        assert svc.get_job(j2.id).status == JobStatus.COMPLETED.value
        assert len(completed_events) == 2
    finally:
        engine.dispose()


@pytest.mark.anyio
async def test_dispatcher_recovers_after_transient_database_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc, proj_id, engine = _setup_service(tmp_path)

    class _OkWorker:
        async def execute(self, context: JobExecutionContext) -> dict[str, Any]:
            return {"recovered": True}

    try:
        job, _ = svc.create_job(proj_id, "reframe")
        registry = WorkerRegistry()
        registry.register("reframe", _OkWorker())
        manager = JobExecutionManager(
            job_service=svc,
            worker_registry=registry,
            poll_interval_seconds=0.05,
        )

        orig_list = svc.list_queued_jobs
        failed_once = False

        def _flaky_list(limit: int = 20) -> Any:
            nonlocal failed_once
            if not failed_once:
                failed_once = True
                raise OperationalError("SELECT", {}, Exception("transient lock"))
            return orig_list(limit=limit)

        monkeypatch.setattr(svc, "list_queued_jobs", _flaky_list)

        await manager.start()
        for _ in range(100):
            if svc.get_job(job.id).status == JobStatus.COMPLETED.value:
                break
            await asyncio.sleep(0.02)
        await manager.stop()

        assert failed_once is True
        assert svc.get_job(job.id).status == JobStatus.COMPLETED.value
    finally:
        engine.dispose()


@pytest.mark.anyio
async def test_worker_completion_racing_with_db_cancellation_stays_valid(
    tmp_path: Path,
) -> None:
    svc, proj_id, engine = _setup_service(tmp_path)
    entered = threading.Event()
    release = threading.Event()

    class _SyncWorker:
        def execute_sync(self, context: JobExecutionContext) -> dict[str, Any]:
            entered.set()
            release.wait(timeout=3.0)
            # Worker finishes normally without observing token.is_cancelled
            return {"completed": True}

    try:
        job, _ = svc.create_job(proj_id, "export")
        registry = WorkerRegistry()
        registry.register("export", _SyncWorker())
        manager = JobExecutionManager(
            job_service=svc,
            worker_registry=registry,
            poll_interval_seconds=0.05,
        )

        await manager.start()
        assert await asyncio.to_thread(entered.wait, 3.0)

        # Request DB cancellation without notifying token, then let worker return
        svc.request_cancellation(job.id)
        release.set()

        for _ in range(100):
            if svc.get_job(job.id).status == JobStatus.COMPLETED.value:
                break
            await asyncio.sleep(0.02)
        await manager.stop()

        assert svc.get_job(job.id).status == JobStatus.COMPLETED.value
    finally:
        release.set()
        engine.dispose()
