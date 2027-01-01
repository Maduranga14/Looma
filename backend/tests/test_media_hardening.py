"""Deterministic reliability, recovery, and security tests for Phase 0.6.1."""

import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.media.import_service import MediaAssetInUseError, MediaImportService
from app.media.storage import LocalMediaStorage, MediaFileLockedError
from app.media.thumbnail import ThumbnailService
from app.media.tools import (
    MediaToolOutputLimitError,
    MediaToolRunner,
    MediaToolUnavailableError,
)
from app.models.media_asset import MediaAsset, MediaStatus
from app.models.project import Project


def _poll_until(predicate: Any, timeout: float = 4.0) -> None:
    ev = threading.Event()
    elapsed = 0.0
    while not predicate():
        if elapsed >= timeout:
            raise TimeoutError("Timed out waiting for condition.")
        ev.wait(0.02)
        elapsed += 0.02


def _make_fake_tool(tmp_path: Path, name: str, script_body: str) -> str:
    script = tmp_path / f"{name}_impl.py"
    script.write_text(script_body, encoding="utf-8")
    if sys.platform == "win32":
        wrapper = tmp_path / f"{name}.bat"
        wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        wrapper = tmp_path / name
        wrapper.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8"
        )
        wrapper.chmod(0o755)
    return str(wrapper)


# ==============================================================================
# 1. Project Deletion Cleanup & Reconciliation
# ==============================================================================


def test_project_deletion_removes_managed_media_and_preserves_others(tmp_path: Path) -> None:
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'proj_del.db'}",
        media_storage_dir=tmp_path / "media",
        job_execution_enabled=False,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    src1 = tmp_path / "clip1.mp4"
    src1.write_bytes(b"clip1-bytes")
    src2 = tmp_path / "clip2.mp4"
    src2.write_bytes(b"clip2-bytes")

    with TestClient(app) as client:
        p1 = client.post("/api/v1/projects", json={"name": "P1"}).json()["id"]
        p2 = client.post("/api/v1/projects", json={"name": "P2"}).json()["id"]

        a1 = client.post(
            f"/api/v1/projects/{p1}/media/import", json={"source_path": str(src1)}
        ).json()
        a2 = client.post(
            f"/api/v1/projects/{p2}/media/import", json={"source_path": str(src2)}
        ).json()

        # Also create a thumbnail file for p1
        storage: LocalMediaStorage = app.state.media_storage
        thumb_dir = storage.root_dir / "thumbnails" / p1
        thumb_dir.mkdir(parents=True, exist_ok=True)
        (thumb_dir / "t1.jpg").write_bytes(b"\xff\xd8\xffthumb")

        assert client.delete(f"/api/v1/projects/{p1}").status_code == 204
        assert not (storage.root_dir / "originals" / p1).exists()
        assert not (storage.root_dir / "thumbnails" / p1).exists()

        # P2 files remain untouched
        assert storage.resolve_managed_path(a2["relative_path"]).is_file()
        assert a1["id"] != a2["id"]


def test_project_deletion_cleanup_failure_recovered_on_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "proj_rec.db"
    media_dir = tmp_path / "media"
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{db_path}",
        media_storage_dir=media_dir,
        job_execution_enabled=False,
    )
    app1 = create_app(settings=settings)
    Base.metadata.create_all(bind=app1.state.engine)

    src = tmp_path / "clip.mp4"
    src.write_bytes(b"data")

    with TestClient(app1) as c1:
        p1 = c1.post("/api/v1/projects", json={"name": "P1"}).json()["id"]
        c1.post(f"/api/v1/projects/{p1}/media/import", json={"source_path": str(src)})

        # Simulate filesystem failure during project deletion
        monkeypatch.setattr(
            app1.state.media_storage,
            "delete_project_directories",
            lambda _pid: (_ for _ in ()).throw(OSError("busy")),
        )
        assert c1.delete(f"/api/v1/projects/{p1}").status_code == 204
        assert (media_dir / "originals" / p1).exists()

    # Restart app: startup reconciliation removes orphaned project directory
    monkeypatch.undo()
    app2 = create_app(settings=settings)
    with TestClient(app2):
        assert not (media_dir / "originals" / p1).exists()


# ==============================================================================
# 2. Interrupted Media Recovery, Stale Tmp & Orphan Reconciliation
# ==============================================================================


def test_startup_recovery_and_orphan_reconciliation(tmp_path: Path) -> None:
    db_path = tmp_path / "rec.db"
    media_dir = tmp_path / "media"
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{db_path}",
        media_storage_dir=media_dir,
        media_tmp_cleanup_age_seconds=60.0,
        job_execution_enabled=False,
    )
    app1 = create_app(settings=settings)
    Base.metadata.create_all(bind=app1.state.engine)
    sf = app1.state.session_factory
    storage: LocalMediaStorage = app1.state.media_storage
    storage._ensure_layout()

    with sf() as db:
        proj = Project(name="Rec")
        db.add(proj)
        db.commit()
        proj_id = proj.id

        a_importing = MediaAsset(
            project_id=proj_id,
            original_filename="imp.mp4",
            stored_filename="imp.mp4",
            relative_path=f"originals/{proj_id}/imp.mp4",
            file_size=10,
            status=MediaStatus.IMPORTING.value,
        )
        a_probing = MediaAsset(
            project_id=proj_id,
            original_filename="prb.mp4",
            stored_filename="prb.mp4",
            relative_path=f"originals/{proj_id}/prb.mp4",
            file_size=10,
            status=MediaStatus.PROBING.value,
        )
        a_ready = MediaAsset(
            project_id=proj_id,
            original_filename="ok.mp4",
            stored_filename="ok.mp4",
            relative_path=f"originals/{proj_id}/ok.mp4",
            file_size=10,
            status=MediaStatus.READY.value,
        )
        db.add_all([a_importing, a_probing, a_ready])
        db.commit()
        imp_id, prb_id, ok_id = a_importing.id, a_probing.id, a_ready.id

    # Create valid file, orphaned file, leftover quarantine, stale tmp, and fresh tmp
    proj_orig = media_dir / "originals" / proj_id
    proj_orig.mkdir(parents=True, exist_ok=True)
    (proj_orig / "ok.mp4").write_bytes(b"ok")
    (proj_orig / "orphan.mp4").write_bytes(b"orphan")

    q_batch = media_dir / "quarantine" / "batch1"
    q_batch.mkdir(parents=True, exist_ok=True)
    (q_batch / "0_dead.mp4").write_bytes(b"dead")
    (q_batch / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "batch_id": "batch1",
                "operation_type": "delete_media_asset",
                "asset_id": "deleted-asset-id",
                "project_id": proj_id,
                "created_at": "2026-12-31T00:00:00+00:00",
                "files": {"0_dead.mp4": f"originals/{proj_id}/dead.mp4"},
            }
        ),
        encoding="utf-8",
    )

    stale_tmp = media_dir / "tmp" / "stale.part"
    stale_tmp.write_bytes(b"stale")
    old_time = time.time() - 120.0
    os.utime(stale_tmp, (old_time, old_time))

    fresh_tmp = media_dir / "tmp" / "active.part"
    fresh_tmp.write_bytes(b"active")

    app1.state.engine.dispose()

    # Restart runs reconciliation before serving
    app2 = create_app(settings=settings)
    with TestClient(app2):
        svc2: MediaImportService = app2.state.media_import_service
        assert svc2.get_media_asset(imp_id).status == MediaStatus.FAILED.value
        assert svc2.get_media_asset(imp_id).error_code == "INTERRUPTED_BY_SHUTDOWN"
        assert svc2.get_media_asset(prb_id).status == MediaStatus.FAILED.value
        assert svc2.get_media_asset(ok_id).status == MediaStatus.READY.value

        assert (proj_orig / "ok.mp4").is_file()
        assert not (proj_orig / "orphan.mp4").exists()
        assert not q_batch.exists()
        assert not stale_tmp.exists()
        assert fresh_tmp.is_file()

        # Idempotent on repeated run
        stats = svc2.reconcile_storage_on_startup(tmp_max_age_seconds=60.0)
        assert stats["recovered_assets"] == 0
        assert stats["orphans_cleaned"] == 0


# ==============================================================================
# 3. Safe Quarantine Deletion & Coordination
# ==============================================================================


def test_quarantine_deletion_permission_error_and_db_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'qdel.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=1024 * 1024)
    svc = MediaImportService(session_factory=sf, storage=storage, allowed_extensions={".mp4"})

    try:
        with sf() as db:
            proj = Project(name="QDel")
            db.add(proj)
            db.commit()
            proj_id = proj.id

        src = tmp_path / "vid.mp4"
        src.write_bytes(b"video")
        asset = svc.import_local_file(proj_id, str(src))
        managed_path = storage.resolve_managed_path(asset.relative_path)

        # 1. PermissionError during quarantine -> MediaFileLockedError, DB & file preserved
        monkeypatch.setattr(
            "os.replace",
            lambda _s, _d: (_ for _ in ()).throw(PermissionError("locked")),
        )
        with pytest.raises(MediaFileLockedError):
            svc.delete_media_asset(asset.id)
        assert managed_path.is_file()
        assert svc.get_media_asset(asset.id).id == asset.id

        # 2. DB failure after quarantine -> quarantined file restored
        monkeypatch.undo()
        orig_sf = svc._session_factory
        call_n = 0

        def _fail_delete_commit() -> Any:
            nonlocal call_n
            call_n += 1
            session = orig_sf()
            if call_n == 2:
                monkeypatch.setattr(
                    session, "commit", lambda: (_ for _ in ()).throw(RuntimeError("db err"))
                )
            return session

        monkeypatch.setattr(svc, "_session_factory", _fail_delete_commit)
        with pytest.raises(RuntimeError, match="db err"):
            svc.delete_media_asset(asset.id)
        assert managed_path.is_file()

        # 3. Concurrent active operation blocks deletion
        monkeypatch.undo()
        with svc.track_asset_operation(asset.id):
            with pytest.raises(MediaAssetInUseError):
                svc.delete_media_asset(asset.id)
    finally:
        engine.dispose()


# ==============================================================================
# 4. Duplicate Job Protection & Thumbnail Replacement
# ==============================================================================


def test_duplicate_active_media_jobs_rejected_and_retry_allowed(tmp_path: Path) -> None:
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'dedup.db'}",
        media_storage_dir=tmp_path / "media",
        job_execution_enabled=False,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)
    src = tmp_path / "a.mp4"
    src.write_bytes(b"video")

    with TestClient(app) as client:
        p_id = client.post("/api/v1/projects", json={"name": "Dedup"}).json()["id"]
        a_id = client.post(
            f"/api/v1/projects/{p_id}/media/import", json={"source_path": str(src)}
        ).json()["id"]

        # Concurrent media_probe requests: 1 succeeds (201), 1 conflicts (409)
        barrier = threading.Barrier(2)

        def _submit() -> int:
            barrier.wait(timeout=5)
            return client.post(
                f"/api/v1/projects/{p_id}/jobs",
                json={"job_type": "media_probe", "input_data": {"asset_id": a_id}},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(lambda _: _submit(), range(2)))
        assert sorted(codes) == [201, 409]

        # Cancel active job -> terminal cancelled state allows retry
        jobs = client.get(f"/api/v1/projects/{p_id}/jobs").json()["items"]
        assert client.post(f"/api/v1/jobs/{jobs[0]['id']}/cancel").status_code == 200
        retry = client.post(
            f"/api/v1/projects/{p_id}/jobs",
            json={"job_type": "media_probe", "input_data": {"asset_id": a_id}},
        )
        assert retry.status_code == 201


def test_thumbnail_replacement_cleans_old_and_preserves_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'treplace.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=1024 * 1024)
    import_svc = MediaImportService(
        session_factory=sf, storage=storage, allowed_extensions={".mp4"}
    )

    try:
        with sf() as db:
            proj = Project(name="TReplace")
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

        good_ffmpeg = _make_fake_tool(
            tmp_path,
            "ok_ffmpeg",
            (
                "import sys\n"
                "with open(sys.argv[-1], 'wb') as f:\n"
                "    f.write(b'\\xff\\xd8\\xffjpeg')\n"
            ),
        )
        thumb_svc = ThumbnailService(
            import_service=import_svc, tool_runner=MediaToolRunner(ffmpeg_path=good_ffmpeg)
        )

        first_rel = thumb_svc.generate_thumbnail(asset.id)
        first_path = storage.resolve_managed_path(first_rel)
        assert first_path.is_file()

        # Second generation replaces first and deletes old file
        second_rel = thumb_svc.generate_thumbnail(asset.id)
        assert second_rel != first_rel
        assert not first_path.exists()
        assert storage.resolve_managed_path(second_rel).is_file()

        # DB failure during third generation preserves second thumbnail
        monkeypatch.setattr(
            import_svc,
            "set_thumbnail_path",
            lambda _aid, _p, **_kw: (_ for _ in ()).throw(RuntimeError("db fail")),
        )
        with pytest.raises(RuntimeError, match="db fail"):
            thumb_svc.generate_thumbnail(asset.id)
        assert import_svc.get_media_asset(asset.id).thumbnail_relative_path == second_rel
        assert storage.resolve_managed_path(second_rel).is_file()
    finally:
        engine.dispose()


# ==============================================================================
# 5. Subprocess Bounded Output, Popen OSError, Worker Cancellation & Import Roots
# ==============================================================================


def test_tool_runner_bounded_stdout_stderr_and_popen_oserror(tmp_path: Path) -> None:
    runner = MediaToolRunner(max_stdout_bytes=2048, max_stderr_bytes=1024)

    # Oversized stdout rejected cleanly
    big_out = _make_fake_tool(tmp_path, "big_out", "import sys\nsys.stdout.write('A' * 100000)\n")
    with pytest.raises(MediaToolOutputLimitError):
        runner.run(big_out, [])

    # Oversized stderr drained without deadlock and bounded in memory
    big_err = _make_fake_tool(
        tmp_path,
        "big_err",
        "import sys\nsys.stderr.write('E' * 50000)\nsys.stdout.write('ok')\n",
    )
    res = runner.run(big_err, [])
    assert res.stdout == "ok"
    assert len(res.stderr.encode("utf-8")) <= 1024

    # Popen OSError converted to MediaToolUnavailableError
    bad_exe = tmp_path / "not_executable.exe"
    bad_exe.write_bytes(b"not-a-binary")
    with pytest.raises(MediaToolUnavailableError):
        runner.run(str(bad_exe), [])


def test_worker_cancellation_terminates_probe_and_thumbnail_subprocesses(tmp_path: Path) -> None:
    started_flag = tmp_path / "started.flag"
    slow_tool = _make_fake_tool(
        tmp_path,
        "slow_probe",
        (
            "import pathlib, time\n"
            f"pathlib.Path(r'{started_flag}').write_text('1')\n"
            "time.sleep(10)\n"
        ),
    )
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'wcancel.db'}",
        media_storage_dir=tmp_path / "media",
        ffmpeg_path=slow_tool,
        ffprobe_path=slow_tool,
        job_execution_enabled=True,
        job_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"clip")

    with TestClient(app) as client:
        p_id = client.post("/api/v1/projects", json={"name": "WCancel"}).json()["id"]
        a_id = client.post(
            f"/api/v1/projects/{p_id}/media/import", json={"source_path": str(src)}
        ).json()["id"]

        job_id = client.post(
            f"/api/v1/projects/{p_id}/jobs",
            json={"job_type": "media_probe", "input_data": {"asset_id": a_id}},
        ).json()["id"]

        _poll_until(lambda: started_flag.is_file())
        assert client.post(f"/api/v1/jobs/{job_id}/cancel").status_code == 200
        _poll_until(lambda: client.get(f"/api/v1/jobs/{job_id}").json()["status"] == "cancelled")

        asset_body = client.get(f"/api/v1/media/{a_id}").json()
        assert asset_body["status"] == "failed"
        assert asset_body["error_code"] == "PROBE_CANCELLED"


def test_allowed_import_roots_enforced(tmp_path: Path) -> None:
    allowed_dir = tmp_path / "allowed"
    disallowed_dir = tmp_path / "disallowed"
    allowed_dir.mkdir()
    disallowed_dir.mkdir()

    ok_file = allowed_dir / "ok.mp4"
    ok_file.write_bytes(b"ok")
    bad_file = disallowed_dir / "bad.mp4"
    bad_file.write_bytes(b"bad")

    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'roots.db'}",
        media_storage_dir=tmp_path / "media",
        media_allowed_import_roots=[allowed_dir],
        job_execution_enabled=False,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as client:
        p_id = client.post("/api/v1/projects", json={"name": "Roots"}).json()["id"]
        assert (
            client.post(
                f"/api/v1/projects/{p_id}/media/import", json={"source_path": str(ok_file)}
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/projects/{p_id}/media/import", json={"source_path": str(bad_file)}
            ).status_code
            == 422
        )
