"""Deterministic crash-recovery, quarantine, and race tests for Phase 0.6.2."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_db_engine, create_session_factory
from app.execution.cancellation import JobCancellationToken, JobCancelledError
from app.main import create_app
from app.media.import_service import MediaImportService
from app.media.storage import LocalMediaStorage
from app.media.thumbnail import ThumbnailService
from app.media.tools import MediaToolOutputLimitError, MediaToolRunner
from app.models.media_asset import MediaStatus
from app.models.project import Project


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


def test_quarantine_restores_when_db_row_exists_after_crash(tmp_path: Path) -> None:
    db_path = tmp_path / "q_restore.db"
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

    src = tmp_path / "keep_me.mp4"
    src.write_bytes(b"precious-media-bytes")

    with TestClient(app1) as c1:
        p_id = c1.post("/api/v1/projects", json={"name": "Restore"}).json()["id"]
        asset = c1.post(
            f"/api/v1/projects/{p_id}/media/import", json={"source_path": str(src)}
        ).json()
        storage: LocalMediaStorage = app1.state.media_storage

        # Simulate crash after quarantine_asset_files() moved file, BEFORE DB delete committed
        batch_dir = storage.quarantine_asset_files(
            asset_id=asset["id"],
            project_id=p_id,
            relative_paths=[asset["relative_path"]],
        )
        assert batch_dir is not None
        assert (batch_dir / "manifest.json").is_file()
        assert not storage.resolve_managed_path(asset["relative_path"]).exists()

    # Restart: DB row still exists -> startup recovery must RESTORE file, not purge!
    app2 = create_app(settings=settings)
    with TestClient(app2) as c2:
        restored_path = app2.state.media_storage.resolve_managed_path(asset["relative_path"])
        assert restored_path.is_file()
        assert restored_path.read_bytes() == b"precious-media-bytes"
        assert not batch_dir.exists()
        assert c2.get(f"/api/v1/media/{asset['id']}").status_code == 200


def test_quarantine_purges_when_db_row_deleted_after_crash(tmp_path: Path) -> None:
    db_path = tmp_path / "q_purge.db"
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

    src = tmp_path / "delete_me.mp4"
    src.write_bytes(b"delete-bytes")

    with TestClient(app1) as c1:
        p_id = c1.post("/api/v1/projects", json={"name": "Purge"}).json()["id"]
        asset = c1.post(
            f"/api/v1/projects/{p_id}/media/import", json={"source_path": str(src)}
        ).json()
        storage: LocalMediaStorage = app1.state.media_storage

        batch_dir = storage.quarantine_asset_files(
            asset_id=asset["id"],
            project_id=p_id,
            relative_paths=[asset["relative_path"]],
        )
        assert batch_dir is not None

        # Commit DB deletion, simulating crash before purge_quarantine_batch()
        with app1.state.session_factory() as db:
            asset_obj = app1.state.media_import_service.get_media_asset(asset["id"])
            row = db.get(type(asset_obj), asset["id"])
            db.delete(row)
            db.commit()

    # Restart: DB row is gone -> startup recovery purges batch
    app2 = create_app(settings=settings)
    with TestClient(app2):
        assert not batch_dir.exists()


def test_quarantine_preserves_malformed_unsafe_and_collision_batches(tmp_path: Path) -> None:
    db_path = tmp_path / "q_safe.db"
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

    src = tmp_path / "vid.mp4"
    src.write_bytes(b"original-content")

    with TestClient(app1) as c1:
        p_id = c1.post("/api/v1/projects", json={"name": "SafeQ"}).json()["id"]
        asset = c1.post(
            f"/api/v1/projects/{p_id}/media/import", json={"source_path": str(src)}
        ).json()
        storage: LocalMediaStorage = app1.state.media_storage
        q_root = storage.root_dir / "quarantine"
        q_root.mkdir(parents=True, exist_ok=True)

        # 1. Malformed manifest batch -> must NOT be purged
        malformed = q_root / "malformed_batch"
        malformed.mkdir()
        (malformed / "manifest.json").write_text("{bad-json", encoding="utf-8")
        (malformed / "0_keep.mp4").write_bytes(b"keep")

        # 2. Unsafe path traversal manifest -> must NOT be purged
        unsafe = q_root / "unsafe_batch"
        unsafe.mkdir()
        (unsafe / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "batch_id": "unsafe_batch",
                    "operation_type": "delete_media_asset",
                    "asset_id": asset["id"],
                    "project_id": p_id,
                    "files": {"0_x.mp4": "../../outside.mp4"},
                }
            ),
            encoding="utf-8",
        )
        (unsafe / "0_x.mp4").write_bytes(b"keep")

        # 3. Destination collision -> must NOT overwrite existing destination file
        collision = q_root / "collision_batch"
        collision.mkdir()
        (collision / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "batch_id": "collision_batch",
                    "operation_type": "delete_media_asset",
                    "asset_id": asset["id"],
                    "project_id": p_id,
                    "files": {"0_dup.mp4": asset["relative_path"]},
                }
            ),
            encoding="utf-8",
        )
        (collision / "0_dup.mp4").write_bytes(b"stale-quarantined-copy")

    app2 = create_app(settings=settings)
    with TestClient(app2):
        assert (malformed / "0_keep.mp4").is_file()
        assert (unsafe / "0_x.mp4").is_file()
        assert (collision / "0_dup.mp4").is_file()
        # Original file was NOT overwritten by collision batch
        resolved_orig = storage.resolve_managed_path(asset["relative_path"])
        assert resolved_orig.read_bytes() == b"original-content"


def test_partial_quarantine_restoration_and_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "q_partial.db"
    media_dir = tmp_path / "media"
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{db_path}",
        media_storage_dir=media_dir,
        job_execution_enabled=False,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    src = tmp_path / "clip.mp4"
    src.write_bytes(b"clip-bytes")

    with TestClient(app) as client:
        p_id = client.post("/api/v1/projects", json={"name": "PartialQ"}).json()["id"]
        asset = client.post(
            f"/api/v1/projects/{p_id}/media/import", json={"source_path": str(src)}
        ).json()
        storage: LocalMediaStorage = app.state.media_storage
        svc: MediaImportService = app.state.media_import_service

        # Add a thumbnail to test multi-file partial restoration
        _, thumb_final, thumb_rel = storage.allocate_thumbnail_paths(p_id, asset["id"])
        thumb_final.write_bytes(b"\xff\xd8\xffthumb")
        svc.set_thumbnail_path(asset["id"], thumb_rel)

        batch_dir = storage.quarantine_asset_files(
            asset_id=asset["id"],
            project_id=p_id,
            relative_paths=[asset["relative_path"], thumb_rel],
        )
        assert batch_dir is not None

        # Simulate PermissionError on second file during restoration
        orig_replace = __import__("os").replace
        calls = 0

        def _partial_fail_replace(s: Any, d: Any) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise PermissionError("locked")
            orig_replace(s, d)

        monkeypatch.setattr("os.replace", _partial_fail_replace)
        assert storage.restore_quarantine_batch(batch_dir) is False
        # Batch and manifest preserved because 1 file remains un-restored
        assert (batch_dir / "manifest.json").is_file()

        # Next recovery completes restoration cleanly and removes batch
        monkeypatch.undo()
        stats = svc.reconcile_storage_on_startup()
        assert stats["quarantine_restored"] == 1
        assert not batch_dir.exists()
        assert storage.resolve_managed_path(asset["relative_path"]).is_file()
        assert storage.resolve_managed_path(thumb_rel).is_file()


def test_project_deletion_blocked_by_queued_media_job_only(tmp_path: Path) -> None:
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'proj_q.db'}",
        media_storage_dir=tmp_path / "media",
        job_execution_enabled=False,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)
    src = tmp_path / "v.mp4"
    src.write_bytes(b"v")

    with TestClient(app) as client:
        p1 = client.post("/api/v1/projects", json={"name": "MediaQ"}).json()["id"]
        a1 = client.post(
            f"/api/v1/projects/{p1}/media/import", json={"source_path": str(src)}
        ).json()["id"]

        # Queued media job blocks project deletion with 409
        j_media = client.post(
            f"/api/v1/projects/{p1}/jobs",
            json={"job_type": "media_probe", "input_data": {"asset_id": a1}},
        ).json()["id"]
        assert client.delete(f"/api/v1/projects/{p1}").status_code == 409

        # Cancelling the queued media job allows deletion
        assert client.post(f"/api/v1/jobs/{j_media}/cancel").status_code == 200
        assert client.delete(f"/api/v1/projects/{p1}").status_code == 204


def test_subprocess_output_limit_terminates_still_running_process(tmp_path: Path) -> None:
    marker = tmp_path / "still_running.txt"
    # Process floods stdout then sleeps 10s; runner must terminate it promptly without waiting 10s
    flooder = _make_fake_tool(
        tmp_path,
        "flooder",
        (
            "import pathlib, sys, time\n"
            "sys.stdout.write('X' * 200000)\n"
            "sys.stdout.flush()\n"
            f"pathlib.Path(r'{marker}').write_text('slept')\n"
            "time.sleep(10)\n"
        ),
    )
    runner = MediaToolRunner(max_stdout_bytes=2048, default_timeout_seconds=10.0)
    with pytest.raises(MediaToolOutputLimitError):
        runner.run(flooder, [])


def test_thumbnail_cancellation_between_ffmpeg_and_publication_preserves_old(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'thumb_race.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=1024 * 1024)
    import_svc = MediaImportService(
        session_factory=sf, storage=storage, allowed_extensions={".mp4"}
    )

    try:
        with sf() as db:
            proj = Project(name="ThumbCancel")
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

        # Seed existing thumbnail
        _, old_final, old_rel = storage.allocate_thumbnail_paths(proj_id, asset.id)
        old_final.write_bytes(b"\xff\xd8\xffold-thumb")
        import_svc.set_thumbnail_path(asset.id, old_rel)

        good_ffmpeg = _make_fake_tool(
            tmp_path,
            "ok_ffmpeg",
            (
                "import sys\n"
                "with open(sys.argv[-1], 'wb') as f:\n"
                "    f.write(b'\\xff\\xd8\\xffnew-thumb')\n"
            ),
        )
        runner = MediaToolRunner(ffmpeg_path=good_ffmpeg)
        thumb_svc = ThumbnailService(import_service=import_svc, tool_runner=runner)

        token = JobCancellationToken()
        orig_run = runner.run

        def _run_then_cancel(*args: Any, **kwargs: Any) -> Any:
            res = orig_run(*args, **kwargs)
            # Cancel right after FFmpeg exits, before set_thumbnail_path()
            token.cancel()
            return res

        monkeypatch.setattr(runner, "run", _run_then_cancel)

        with pytest.raises(JobCancelledError):
            thumb_svc.generate_thumbnail(asset.id, cancellation_token=token)

        # Old thumbnail preserved, no new thumbnail published or orphaned
        assert import_svc.get_media_asset(asset.id).thumbnail_relative_path == old_rel
        assert old_final.read_bytes() == b"\xff\xd8\xffold-thumb"
        thumb_files = list((storage.root_dir / "thumbnails" / proj_id).iterdir())
        assert thumb_files == [old_final]
    finally:
        engine.dispose()
