"""Deterministic concurrency tests for Phase 0.6.3 publication & project deletion."""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_db_engine, create_session_factory
from app.execution.cancellation import JobCancelledError
from app.execution.dispatcher import JobDispatcher
from app.execution.registry import WorkerRegistry
from app.main import create_app
from app.media.import_service import MediaAssetInUseError, MediaImportService
from app.media.storage import LocalMediaStorage
from app.media.thumbnail import ThumbnailService
from app.media.tools import MediaToolRunner
from app.models.job import JobStatus
from app.models.media_asset import MediaStatus
from app.models.project import Project
from app.services.job_service import JobService, ProjectNotFoundError


def _poll_until(predicate: Any, timeout: float = 4.0) -> None:
    ev = threading.Event()
    elapsed = 0.0
    while not predicate():
        if elapsed >= timeout:
            raise TimeoutError("Timed out waiting for condition.")
        ev.wait(0.02)
        elapsed += 0.02


def _make_fake_ffmpeg(tmp_path: Path) -> str:
    script = tmp_path / "ok_ffmpeg_impl.py"
    script.write_text(
        "import sys\n"
        "with open(sys.argv[-1], 'wb') as f:\n"
        "    f.write(b'\\xff\\xd8\\xffnew-thumb')\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        wrapper = tmp_path / "ok_ffmpeg.bat"
        wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        wrapper = tmp_path / "ok_ffmpeg"
        wrapper.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8"
        )
        wrapper.chmod(0o755)
    return str(wrapper)


# ==============================================================================
# 1. Atomic Thumbnail Publication & Cancellation Tests
# ==============================================================================


def test_thumbnail_cancel_before_publication_preserves_old_and_cancels_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'thumb_cancel_first.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=1024 * 1024)
    import_svc = MediaImportService(
        session_factory=sf, storage=storage, allowed_extensions={".mp4"}
    )
    job_svc = JobService(sf)

    try:
        with sf() as db:
            proj = Project(name="ThumbCancelFirst")
            db.add(proj)
            db.commit()
            proj_id = proj.id

        src = tmp_path / "v.mp4"
        src.write_bytes(b"v")
        asset = import_svc.import_local_file(proj_id, str(src))
        import_svc.transition_status(asset.id, MediaStatus.PROBING)
        import_svc.transition_status(
            asset.id, MediaStatus.READY, values={"has_video": True, "duration_seconds": 3.0}
        )

        _, old_final, old_rel = storage.allocate_thumbnail_paths(proj_id, asset.id)
        old_final.write_bytes(b"\xff\xd8\xffold-thumb")
        import_svc.set_thumbnail_path(asset.id, old_rel)

        job, _ = job_svc.create_job(proj_id, "thumbnail_generation", {"asset_id": asset.id})
        job_svc.start_job(job.id)

        runner = MediaToolRunner(ffmpeg_path=_make_fake_ffmpeg(tmp_path))
        thumb_svc = ThumbnailService(import_service=import_svc, tool_runner=runner)

        # Cancel job in DB right before set_thumbnail_path() runs (without setting token yet)
        orig_set = import_svc.set_thumbnail_path

        def _cancel_then_set(*args: Any, **kwargs: Any) -> Any:
            job_svc.request_cancellation(job.id)
            return orig_set(*args, **kwargs)

        monkeypatch.setattr(import_svc, "set_thumbnail_path", _cancel_then_set)

        with pytest.raises(JobCancelledError):
            thumb_svc.generate_thumbnail(asset.id, job_id=job.id)

        # New thumbnail cleaned up, old thumbnail preserved, job can finalize cancelled
        assert import_svc.get_media_asset(asset.id).thumbnail_relative_path == old_rel
        assert old_final.read_bytes() == b"\xff\xd8\xffold-thumb"
        assert list((storage.root_dir / "thumbnails" / proj_id).iterdir()) == [old_final]

        final_job, _ = job_svc.finalize_cancellation(job.id)
        assert final_job.status == JobStatus.CANCELLED.value
    finally:
        engine.dispose()


def test_thumbnail_publication_wins_over_late_cancellation_and_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ffmpeg = _make_fake_ffmpeg(tmp_path)
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'thumb_pub_wins.db'}",
        media_storage_dir=tmp_path / "media",
        ffmpeg_path=fake_ffmpeg,
        job_execution_enabled=True,
        job_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    src = tmp_path / "v.mp4"
    src.write_bytes(b"v")

    with TestClient(app) as client:
        p_id = client.post("/api/v1/projects", json={"name": "PubWins"}).json()["id"]
        a_id = client.post(
            f"/api/v1/projects/{p_id}/media/import", json={"source_path": str(src)}
        ).json()["id"]

        import_svc: MediaImportService = app.state.media_import_service
        storage: LocalMediaStorage = app.state.media_storage
        import_svc.transition_status(a_id, MediaStatus.PROBING)
        import_svc.transition_status(
            a_id, MediaStatus.READY, values={"has_video": True, "duration_seconds": 3.0}
        )

        _, old_final, old_rel = storage.allocate_thumbnail_paths(p_id, a_id)
        old_final.write_bytes(b"\xff\xd8\xffold-thumb")
        import_svc.set_thumbnail_path(a_id, old_rel)

        # Hook set_thumbnail_path so cancellation arrives IMMEDIATELY AFTER publication commits
        orig_set = import_svc.set_thumbnail_path
        published_rel_holder: list[str] = []

        def _set_then_cancel(
            asset_id: str, rel_path: str, *, job_id: str | None = None
        ) -> str | None:
            old = orig_set(asset_id, rel_path, job_id=job_id)
            published_rel_holder.append(rel_path)
            if job_id is not None:
                app.state.job_service.request_cancellation(job_id)
                app.state.execution_manager.notify_cancellation(job_id)
            return old

        monkeypatch.setattr(import_svc, "set_thumbnail_path", _set_then_cancel)

        job_id = client.post(
            f"/api/v1/projects/{p_id}/jobs",
            json={"job_type": "thumbnail_generation", "input_data": {"asset_id": a_id}},
        ).json()["id"]

        _poll_until(lambda: client.get(f"/api/v1/jobs/{job_id}").json()["status"] == "completed")
        asset_body = client.get(f"/api/v1/media/{a_id}").json()
        assert asset_body["thumbnail_relative_path"] == published_rel_holder[0]
        assert not old_final.exists()
        assert storage.resolve_managed_path(published_rel_holder[0]).is_file()


def test_thumbnail_db_publication_failure_preserves_old_thumbnail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'thumb_dbfail.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=1024 * 1024)
    import_svc = MediaImportService(
        session_factory=sf, storage=storage, allowed_extensions={".mp4"}
    )

    try:
        with sf() as db:
            proj = Project(name="ThumbDBFail")
            db.add(proj)
            db.commit()
            proj_id = proj.id

        src = tmp_path / "v.mp4"
        src.write_bytes(b"v")
        asset = import_svc.import_local_file(proj_id, str(src))
        import_svc.transition_status(asset.id, MediaStatus.PROBING)
        import_svc.transition_status(
            asset.id, MediaStatus.READY, values={"has_video": True, "duration_seconds": 3.0}
        )

        _, old_final, old_rel = storage.allocate_thumbnail_paths(proj_id, asset.id)
        old_final.write_bytes(b"\xff\xd8\xffold-thumb")
        import_svc.set_thumbnail_path(asset.id, old_rel)

        thumb_svc = ThumbnailService(
            import_service=import_svc,
            tool_runner=MediaToolRunner(ffmpeg_path=_make_fake_ffmpeg(tmp_path)),
        )
        monkeypatch.setattr(
            import_svc,
            "set_thumbnail_path",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                OperationalError("UPDATE", {}, Exception("db error"))
            ),
        )

        with pytest.raises(OperationalError):
            thumb_svc.generate_thumbnail(asset.id)

        assert import_svc.get_media_asset(asset.id).thumbnail_relative_path == old_rel
        assert old_final.read_bytes() == b"\xff\xd8\xffold-thumb"
        assert list((storage.root_dir / "thumbnails" / proj_id).iterdir()) == [old_final]
    finally:
        engine.dispose()


# ==============================================================================
# 2. Project Deletion Serialization Tests
# ==============================================================================


def test_project_deletion_vs_concurrent_media_create_job(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'proj_vs_create.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=1024 * 1024)
    import_svc = MediaImportService(
        session_factory=sf, storage=storage, allowed_extensions={".mp4"}
    )
    job_svc = JobService(sf)

    try:
        for _ in range(10):
            with sf() as db:
                proj = Project(name="RaceProj")
                db.add(proj)
                db.commit()
                proj_id = proj.id

            src = tmp_path / "v.mp4"
            src.write_bytes(b"v")
            asset = import_svc.import_local_file(proj_id, str(src))
            barrier = threading.Barrier(2)

            def _delete(pid: str = proj_id, b: threading.Barrier = barrier) -> str:
                b.wait(timeout=5)
                try:
                    import_svc.delete_project_with_media(pid)
                    return "deleted"
                except MediaAssetInUseError:
                    return "conflict"

            def _create(
                pid: str = proj_id, aid: str = asset.id, b: threading.Barrier = barrier
            ) -> str:
                b.wait(timeout=5)
                try:
                    job_svc.create_job(pid, "media_probe", {"asset_id": aid})
                    return "created"
                except ProjectNotFoundError:
                    return "not_found"

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_del = pool.submit(_delete)
                f_crt = pool.submit(_create)
                r_del = f_del.result()
                r_crt = f_crt.result()

            if r_del == "deleted":
                assert r_crt == "not_found"
            else:
                assert r_del == "conflict"
                assert r_crt == "created"
    finally:
        engine.dispose()


def test_project_deletion_vs_dispatcher_claim(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'proj_vs_disp.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=1024 * 1024)
    import_svc = MediaImportService(
        session_factory=sf, storage=storage, allowed_extensions={".mp4"}
    )
    job_svc = JobService(sf)

    class _DummyWorker:
        def execute_sync(self, context: Any) -> dict[str, Any]:
            return {}

    registry = WorkerRegistry()
    registry.register("transcode", _DummyWorker())
    dispatcher = JobDispatcher(job_service=job_svc, worker_registry=registry)

    try:
        for _ in range(10):
            with sf() as db:
                proj = Project(name="DispRace")
                db.add(proj)
                db.commit()
                proj_id = proj.id

            # Use non-media queued job so project deletion is allowed unless dispatcher claims first
            job_svc.create_job(proj_id, "transcode")
            barrier = threading.Barrier(2)

            def _delete(pid: str = proj_id, b: threading.Barrier = barrier) -> str:
                b.wait(timeout=5)
                try:
                    import_svc.delete_project_with_media(pid)
                    return "deleted"
                except MediaAssetInUseError:
                    return "conflict"

            def _dispatch(b: threading.Barrier = barrier) -> int:
                b.wait(timeout=5)
                claimed, _ = dispatcher.discover_and_claim(max_claims=1, active_job_ids=set())
                return len(claimed)

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_del = pool.submit(_delete)
                f_dsp = pool.submit(_dispatch)
                r_del = f_del.result()
                r_dsp = f_dsp.result()

            if r_del == "deleted":
                assert r_dsp == 0
            else:
                assert r_del == "conflict"
                assert r_dsp == 1
    finally:
        engine.dispose()


def test_active_media_op_blocks_deletion_and_deletion_blocks_new_ops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'op_coord.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=1024 * 1024)
    import_svc = MediaImportService(
        session_factory=sf, storage=storage, allowed_extensions={".mp4"}
    )

    try:
        with sf() as db:
            proj = Project(name="Coord")
            db.add(proj)
            db.commit()
            proj_id = proj.id

        src = tmp_path / "v.mp4"
        src.write_bytes(b"v")
        asset = import_svc.import_local_file(proj_id, str(src))

        # 1. Active media operation blocks project deletion
        with import_svc.track_asset_operation(asset.id, project_id=proj_id):
            with pytest.raises(MediaAssetInUseError):
                import_svc.delete_project_with_media(proj_id)

        # 2. While project deletion is in critical section, new import/op is rejected
        in_critical = threading.Event()
        release_critical = threading.Event()
        orig_delete_dirs = storage.delete_project_directories

        # Pause inside DB transaction (before commit) using a hook on _get_asset_or_raise/scalar
        orig_sf = import_svc._session_factory

        def _pausing_sf() -> Any:
            session = orig_sf()
            orig_commit = session.commit

            def _pause_before_commit() -> None:
                in_critical.set()
                release_critical.wait(timeout=5)
                orig_commit()

            monkeypatch.setattr(session, "commit", _pause_before_commit)
            return session

        monkeypatch.setattr(import_svc, "_session_factory", _pausing_sf)

        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(import_svc.delete_project_with_media, proj_id)
            assert in_critical.wait(timeout=3.0)

            with pytest.raises(ProjectNotFoundError):
                with import_svc.track_project_import(proj_id):
                    pass

            with pytest.raises(MediaAssetInUseError):
                with import_svc.track_asset_operation(asset.id, project_id=proj_id):
                    pass

            release_critical.set()
            fut.result(timeout=5)
        assert callable(orig_delete_dirs)
    finally:
        release_critical.set()
        engine.dispose()
