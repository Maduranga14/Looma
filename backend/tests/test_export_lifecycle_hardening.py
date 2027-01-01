"""Deterministic lifecycle, cancellation, and deletion tests for Phase 0.7.1."""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_db_engine, create_session_factory
from app.execution.cancellation import JobCancelledError
from app.main import create_app
from app.media.export_service import ExportRenderError, ExportService
from app.media.import_service import MediaImportService
from app.media.storage import LocalMediaStorage
from app.media.tools import MediaToolRunner
from app.models.export_artifact import ExportArtifact, ExportStatus
from app.models.job import Job, JobStatus
from app.models.media_asset import MediaStatus
from app.models.project import Project
from app.services.job_service import InvalidJobTransitionError, JobService


def _poll_until(predicate: Any, timeout: float = 5.0) -> None:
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


def _setup_ready_env(
    tmp_path: Path,
    *,
    ffmpeg_path: str | None = None,
    ffprobe_path: str | None = None,
) -> tuple[Any, Any, MediaImportService, ExportService, JobService, str, str]:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'p071.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=10 * 1024 * 1024)
    import_svc = MediaImportService(
        session_factory=sf, storage=storage, allowed_extensions={".mp4"}
    )
    runner = MediaToolRunner(
        ffmpeg_path=ffmpeg_path,
        ffprobe_path=ffprobe_path,
        default_timeout_seconds=0.2,
    )
    export_svc = ExportService(
        session_factory=sf, import_service=import_svc, tool_runner=runner
    )
    job_svc = JobService(sf)

    with sf() as db:
        proj = Project(name="P071")
        db.add(proj)
        db.commit()
        proj_id = proj.id

    src = tmp_path / "src.mp4"
    src.write_bytes(b"video-bytes")
    asset = import_svc.import_local_file(proj_id, str(src))
    import_svc.transition_status(asset.id, MediaStatus.PROBING)
    import_svc.transition_status(
        asset.id,
        MediaStatus.READY,
        values={"has_video": True, "has_audio": False, "duration_seconds": 5.0},
    )
    return engine, sf, import_svc, export_svc, job_svc, proj_id, asset.id


# ==============================================================================
# A. Queued Export Cancellation (Atomic + Concurrent + No-Artifact Safe)
# ==============================================================================


def test_queued_export_cancellation_updates_artifact_and_allows_delete(tmp_path: Path) -> None:
    engine, _sf, _imp, export_svc, job_svc, proj_id, asset_id = _setup_ready_env(tmp_path)
    try:
        art1, job1, _ = export_svc.create_export_and_job(
            project_id=proj_id, source_asset_id=asset_id
        )
        # Concurrent cancellation requests: exactly one succeeds
        barrier = threading.Barrier(2)

        def _cancel() -> str:
            barrier.wait(timeout=5)
            try:
                job_svc.request_cancellation(job1.id)
                return "cancelled"
            except InvalidJobTransitionError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: _cancel(), range(2)))

        assert sorted(outcomes) == ["cancelled", "conflict"]
        assert job_svc.get_job(job1.id).status == JobStatus.CANCELLED.value
        assert export_svc.get_export(art1.id).status == ExportStatus.CANCELLED.value

        # Cancelled artifact can now be deleted cleanly
        export_svc.delete_export(art1.id)

        # Queued export job with NO linked ExportArtifact cancels safely
        orphan_job, _ = job_svc.create_job(proj_id, "export", {})
        cancelled_orphan, _ = job_svc.request_cancellation(orphan_job.id)
        assert cancelled_orphan.status == JobStatus.CANCELLED.value
    finally:
        engine.dispose()


# ==============================================================================
# B, C, D. Stale Pending Export Reconciliation & Idempotency
# ==============================================================================


def test_recover_interrupted_exports_reconciles_pending_states_idempotently(
    tmp_path: Path,
) -> None:
    engine, sf, _imp, export_svc, job_svc, proj_id, asset_id = _setup_ready_env(tmp_path)
    try:
        # 1. Pending artifact linked to a FAILED job -> becomes FAILED
        art_failed, job_failed, _ = export_svc.create_export_and_job(
            project_id=proj_id, source_asset_id=asset_id
        )
        job_svc.start_job(job_failed.id)
        job_svc.fail_job(job_failed.id, "E_TEST", "Simulated failure")

        # 2. Pending artifact with MISSING job (job deleted -> job_id=None via ON DELETE SET NULL)
        art_missing, job_missing, _ = export_svc.create_export_and_job(
            project_id=proj_id, source_asset_id=asset_id
        )
        with sf() as db:
            j_row = db.get(Job, job_missing.id)
            assert j_row is not None
            db.delete(j_row)
            db.commit()
        assert export_svc.get_export(art_missing.id).job_id is None

        # 3. Pending artifact linked to a still-QUEUED job -> remains PENDING
        art_valid, _job_valid, _ = export_svc.create_export_and_job(
            project_id=proj_id, source_asset_id=asset_id
        )

        # 4. Rendering artifact -> becomes FAILED (INTERRUPTED_BY_SHUTDOWN)
        art_rendering, _job_rend, _ = export_svc.create_export_and_job(
            project_id=proj_id, source_asset_id=asset_id
        )
        export_svc._transition_to_rendering(art_rendering.id)

        recovered = export_svc.recover_interrupted_exports()
        assert set(recovered) == {art_failed.id, art_missing.id, art_rendering.id}

        assert export_svc.get_export(art_failed.id).status == ExportStatus.FAILED.value
        assert export_svc.get_export(art_missing.id).status == ExportStatus.FAILED.value
        assert export_svc.get_export(art_missing.id).error_code == "JOB_MISSING"
        assert export_svc.get_export(art_rendering.id).status == ExportStatus.FAILED.value
        assert export_svc.get_export(art_rendering.id).error_code == "INTERRUPTED_BY_SHUTDOWN"
        assert export_svc.get_export(art_valid.id).status == ExportStatus.PENDING.value

        # Idempotent on repeated execution
        assert export_svc.recover_interrupted_exports() == []
        assert export_svc.get_export(art_valid.id).status == ExportStatus.PENDING.value
    finally:
        engine.dispose()


# ==============================================================================
# E, F, G, I. Project Deletion & Pending/Rendering Export Deletion Guards
# ==============================================================================


def test_project_and_export_deletion_protection_and_exports_dir_cleanup(tmp_path: Path) -> None:
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'p071_del.db'}",
        media_storage_dir=tmp_path / "media",
        job_execution_enabled=False,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)
    import_svc: MediaImportService = app.state.media_import_service
    export_svc: ExportService = app.state.export_service
    storage: LocalMediaStorage = app.state.media_storage

    src = tmp_path / "v.mp4"
    src.write_bytes(b"video")

    with TestClient(app) as client:
        p1 = client.post("/api/v1/projects", json={"name": "DelProt"}).json()["id"]
        asset = import_svc.import_local_file(p1, str(src))
        import_svc.transition_status(asset.id, MediaStatus.PROBING)
        import_svc.transition_status(
            asset.id, MediaStatus.READY, values={"has_video": True, "duration_seconds": 5.0}
        )

        created = client.post(
            f"/api/v1/projects/{p1}/exports", json={"source_asset_id": asset.id}
        ).json()
        exp_id = created["export"]["id"]
        job_id = created["job"]["id"]

        # E & G: Queued export job + pending artifact block project deletion and export deletion
        assert client.delete(f"/api/v1/projects/{p1}").status_code == 409
        assert client.delete(f"/api/v1/exports/{exp_id}").status_code == 409
        assert client.get(f"/api/v1/exports/{exp_id}").status_code == 200
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 200

        # F: Rendering artifact blocks both project deletion and export deletion
        export_svc._transition_to_rendering(exp_id)
        assert client.delete(f"/api/v1/projects/{p1}").status_code == 409
        assert client.delete(f"/api/v1/exports/{exp_id}").status_code == 409

        # Mark ready and place a file in exports/<p1>/ -> project deletion cleans exports/<p1>/
        _, final_path, rel_path = storage.allocate_export_paths(p1, exp_id)
        final_path.write_bytes(b"mp4-data")
        export_svc._publish_ready(
            export_id=exp_id,
            relative_path=rel_path,
            duration_seconds=5.0,
            file_size=8,
            job_id=None,
        )
        # Cancel/complete job so no active job remains
        app.state.job_service.start_job(job_id)
        app.state.job_service.complete_job(job_id)

        assert client.delete(f"/api/v1/projects/{p1}").status_code == 204
        assert not (storage.root_dir / "exports" / p1).exists()


# ==============================================================================
# H. Deterministic Publication / Cancellation Ordering Tests
# ==============================================================================


def test_export_cancel_before_publish_rejects_publication_and_cleans_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ffmpeg = _make_fake_tool(
        tmp_path,
        "ok_ff",
        "import sys\nwith open(sys.argv[-1], 'wb') as f:\n    f.write(b'mp4')\n",
    )
    fake_ffprobe = _make_fake_tool(
        tmp_path,
        "ok_fp",
        (
            "import json\n"
            "print(json.dumps({'streams':[{'codec_type':'video'}],"
            "'format':{'duration':'5.0'}}))\n"
        ),
    )
    engine, _sf, imp_svc, export_svc, job_svc, proj_id, asset_id = _setup_ready_env(
        tmp_path, ffmpeg_path=fake_ffmpeg, ffprobe_path=fake_ffprobe
    )
    try:
        art, job, _ = export_svc.create_export_and_job(
            project_id=proj_id, source_asset_id=asset_id
        )
        job_svc.start_job(job.id)

        orig_pub = export_svc._publish_ready

        def _cancel_before_publish(**kwargs: Any) -> ExportArtifact:
            job_svc.request_cancellation(job.id)
            return orig_pub(**kwargs)

        monkeypatch.setattr(export_svc, "_publish_ready", _cancel_before_publish)

        with pytest.raises(JobCancelledError):
            export_svc.render_export(art.id, job_id=job.id)

        assert export_svc.get_export(art.id).status == ExportStatus.CANCELLED.value
        assert not (imp_svc.storage.root_dir / "exports" / proj_id / f"{art.id}.mp4").exists()
        assert list((imp_svc.storage.root_dir / "tmp").iterdir()) == []

        final_job, _ = job_svc.finalize_cancellation(job.id)
        assert final_job.status == JobStatus.CANCELLED.value
    finally:
        engine.dispose()


def test_export_publish_before_cancel_wins_and_job_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ffmpeg = _make_fake_tool(
        tmp_path,
        "ok_ff2",
        "import sys\nwith open(sys.argv[-1], 'wb') as f:\n    f.write(b'mp4-ok')\n",
    )
    fake_ffprobe = _make_fake_tool(
        tmp_path,
        "ok_fp2",
        (
            "import json\n"
            "print(json.dumps({'streams':[{'codec_type':'video'}],"
            "'format':{'duration':'5.0'}}))\n"
        ),
    )
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'exp_pub_wins.db'}",
        media_storage_dir=tmp_path / "media",
        ffmpeg_path=fake_ffmpeg,
        ffprobe_path=fake_ffprobe,
        job_execution_enabled=True,
        job_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    src = tmp_path / "v.mp4"
    src.write_bytes(b"video")

    with TestClient(app) as client:
        p1 = client.post("/api/v1/projects", json={"name": "ExpPubWins"}).json()["id"]
        imp_svc: MediaImportService = app.state.media_import_service
        asset = imp_svc.import_local_file(p1, str(src))
        imp_svc.transition_status(asset.id, MediaStatus.PROBING)
        imp_svc.transition_status(
            asset.id, MediaStatus.READY, values={"has_video": True, "duration_seconds": 5.0}
        )

        export_svc: ExportService = app.state.export_service
        orig_pub = export_svc._publish_ready

        def _publish_then_cancel(**kwargs: Any) -> ExportArtifact:
            published = orig_pub(**kwargs)
            jid = kwargs.get("job_id")
            if jid is not None:
                app.state.job_service.request_cancellation(jid)
                app.state.execution_manager.notify_cancellation(jid)
            return published

        monkeypatch.setattr(export_svc, "_publish_ready", _publish_then_cancel)

        res = client.post(
            f"/api/v1/projects/{p1}/exports", json={"source_asset_id": asset.id}
        ).json()
        exp_id = res["export"]["id"]
        job_id = res["job"]["id"]

        _poll_until(lambda: client.get(f"/api/v1/jobs/{job_id}").json()["status"] == "completed")
        exp_body = client.get(f"/api/v1/exports/{exp_id}").json()
        assert exp_body["status"] == "ready"
        assert imp_svc.storage.resolve_managed_path(exp_body["relative_path"]).is_file()


# ==============================================================================
# I. FFmpeg Timeout During render_export()
# ==============================================================================


def test_export_ffmpeg_timeout_terminates_process_and_marks_failed(tmp_path: Path) -> None:
    slow_ffmpeg = _make_fake_tool(
        tmp_path,
        "timeout_ff",
        (
            "import sys, time\n"
            "with open(sys.argv[-1], 'wb') as f:\n"
            "    f.write(b'part')\n"
            "time.sleep(10)\n"
        ),
    )
    engine, _sf, imp_svc, export_svc, job_svc, proj_id, asset_id = _setup_ready_env(
        tmp_path, ffmpeg_path=slow_ffmpeg, ffprobe_path=slow_ffmpeg
    )
    try:
        art, job, _ = export_svc.create_export_and_job(
            project_id=proj_id, source_asset_id=asset_id
        )
        job_svc.start_job(job.id)

        with pytest.raises(ExportRenderError, match="timed out"):
            export_svc.render_export(art.id, job_id=job.id)

        assert export_svc.get_export(art.id).status == ExportStatus.FAILED.value
        assert list((imp_svc.storage.root_dir / "tmp").iterdir()) == []
        assert not (imp_svc.storage.root_dir / "exports" / proj_id / f"{art.id}.mp4").exists()
    finally:
        engine.dispose()
