"""Comprehensive tests for Phase 0.6 Media Infrastructure Foundation."""

import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_db_engine, create_session_factory
from app.execution.cancellation import JobCancellationToken, JobCancelledError
from app.main import create_app
from app.media.import_service import (
    InvalidMediaStateError,
    MediaAssetNotFoundError,
    MediaImportService,
)
from app.media.probe import MediaProbeError, parse_ffprobe_output
from app.media.storage import (
    InvalidMediaPathError,
    LocalMediaStorage,
    MediaSourceError,
    sanitize_original_filename,
)
from app.media.thumbnail import ThumbnailGenerationError, ThumbnailService
from app.media.tools import (
    MediaToolExecutionError,
    MediaToolRunner,
    MediaToolTimeoutError,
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


def _make_fake_python_tool(tmp_path: Path, name: str, script_body: str) -> str:
    """Create a cross-platform fake executable wrapper (.bat on Windows, .sh on POSIX)."""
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
# 1. Storage & Path Security Tests
# ==============================================================================


def test_sanitize_original_filename() -> None:
    assert sanitize_original_filename("../../etc/passwd") == "passwd"
    assert sanitize_original_filename(r"C:\Users\bob\clip.mp4") == "clip.mp4"
    assert sanitize_original_filename("..") == "unnamed_media"


def test_storage_rejects_path_traversal_and_symlinks(tmp_path: Path) -> None:
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=1024 * 1024)

    for bad in ("../secret.mp4", "originals/../../x.mp4", "/abs/path.mp4", r"a\b.mp4", "a\x00b"):
        with pytest.raises(InvalidMediaPathError):
            storage.resolve_managed_path(bad)

    # Symlink source rejection (skip if OS denies symlink creation without admin)
    target = tmp_path / "real.mp4"
    target.write_bytes(b"data")
    link = tmp_path / "link.mp4"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("Symlink creation not permitted in this environment.")

    with pytest.raises(InvalidMediaPathError):
        storage.validate_source_file(str(link), {".mp4"})


def test_storage_missing_empty_and_oversized_source(tmp_path: Path) -> None:
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=100)

    with pytest.raises(MediaSourceError, match="does not exist"):
        storage.validate_source_file(str(tmp_path / "missing.mp4"), {".mp4"})

    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    with pytest.raises(MediaSourceError, match="empty"):
        storage.validate_source_file(str(empty), {".mp4"})

    big = tmp_path / "big.mp4"
    big.write_bytes(b"x" * 101)
    with pytest.raises(MediaSourceError, match="maximum allowed size"):
        storage.validate_source_file(str(big), {".mp4"})

    bad_ext = tmp_path / "notes.txt"
    bad_ext.write_bytes(b"hello")
    with pytest.raises(MediaSourceError, match="Unsupported media file extension"):
        storage.validate_source_file(str(bad_ext), {".mp4"})


def test_storage_streaming_copy_and_temp_cleanup_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=5 * 1024 * 1024)
    large_src = tmp_path / "large.mp4"
    # 2.5 MiB spans multiple 1 MiB chunks
    large_src.write_bytes(b"A" * (2 * 1024 * 1024 + 512 * 1024))

    stored_name, rel_path, size = storage.stage_and_store_file(
        source_path=large_src, project_id="proj-1", extension=".mp4"
    )
    assert size == large_src.stat().st_size
    assert storage.resolve_managed_path(rel_path).is_file()
    assert list((storage.root_dir / "tmp").iterdir()) == []

    # Simulate failure during os.replace -> tmp file must be cleaned up
    def _fail_replace(_src: Any, _dst: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("os.replace", _fail_replace)
    with pytest.raises(OSError):
        storage.stage_and_store_file(
            source_path=large_src, project_id="proj-1", extension=".mp4"
        )
    assert list((storage.root_dir / "tmp").iterdir()) == []


# ==============================================================================
# 2. Database Constraints, Cascade, Import & Concurrency Tests
# ==============================================================================


def test_media_asset_constraints_cascade_and_state_validation(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=1024 * 1024)
    svc = MediaImportService(
        session_factory=sf, storage=storage, allowed_extensions={".mp4"}
    )

    try:
        with sf() as db:
            proj = Project(name="Media Proj")
            db.add(proj)
            db.commit()
            proj_id = proj.id

            # Invalid status rejected by CHECK constraint
            bad_asset = MediaAsset(
                project_id=proj_id,
                original_filename="a.mp4",
                stored_filename="a.mp4",
                relative_path="originals/p/a.mp4",
                file_size=10,
                status="bogus",
            )
            db.add(bad_asset)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

        src = tmp_path / "clip.mp4"
        src.write_bytes(b"video-bytes")

        # Duplicate imports produce two distinct assets with unique stored filenames
        a1 = svc.import_local_file(proj_id, str(src))
        a2 = svc.import_local_file(proj_id, str(src))
        assert a1.id != a2.id
        assert a1.stored_filename != a2.stored_filename
        assert a1.status == MediaStatus.IMPORTED.value

        # Invalid state transition: imported -> ready directly is not allowed
        with pytest.raises(InvalidMediaStateError):
            svc.transition_status(a1.id, MediaStatus.READY)

        # Cascade deletion removes MediaAsset rows when Project is deleted
        with sf() as db:
            p = db.get(Project, proj_id)
            assert p is not None
            db.delete(p)
            db.commit()
        with pytest.raises(MediaAssetNotFoundError):
            svc.get_media_asset(a1.id)
    finally:
        engine.dispose()


def test_concurrent_imports_and_db_failure_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'conc_import.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=1024 * 1024)
    svc = MediaImportService(
        session_factory=sf, storage=storage, allowed_extensions={".mp4"}
    )

    try:
        with sf() as db:
            proj = Project(name="Conc Import")
            db.add(proj)
            db.commit()
            proj_id = proj.id

        src = tmp_path / "sample.mp4"
        src.write_bytes(b"0123456789")

        barrier = threading.Barrier(4)

        def _do_import(_idx: int) -> str:
            barrier.wait(timeout=5)
            return svc.import_local_file(proj_id, str(src)).id

        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(_do_import, range(4)))
        assert len(set(ids)) == 4

        # Simulate DB failure after file staging -> managed file must be cleaned up
        orig_sf = svc._session_factory
        call_count = 0

        def _failing_sf() -> Any:
            nonlocal call_count
            call_count += 1
            session = orig_sf()
            if call_count == 2:
                monkeypatch.setattr(
                    session, "commit", lambda: (_ for _ in ()).throw(RuntimeError("db fail"))
                )
            return session

        monkeypatch.setattr(svc, "_session_factory", _failing_sf)
        before_files = set((storage.root_dir / "originals" / proj_id).iterdir())
        with pytest.raises(RuntimeError, match="db fail"):
            svc.import_local_file(proj_id, str(src))
        after_files = set((storage.root_dir / "originals" / proj_id).iterdir())
        assert before_files == after_files
    finally:
        engine.dispose()


# ==============================================================================
# 3. FFmpeg / FFprobe Tooling, Probing & Thumbnail Tests
# ==============================================================================


def test_tool_runner_missing_timeout_nonzero_and_cancellation(tmp_path: Path) -> None:
    runner = MediaToolRunner(
        ffmpeg_path=str(tmp_path / "missing_ffmpeg"),
        ffprobe_path=str(tmp_path / "missing_ffprobe"),
    )
    with pytest.raises(MediaToolUnavailableError):
        runner.require_ffmpeg()
    with pytest.raises(MediaToolUnavailableError):
        runner.require_ffprobe()

    # Non-zero exit
    fail_exe = _make_fake_python_tool(tmp_path, "fail_tool", "import sys; sys.exit(2)")
    with pytest.raises(MediaToolExecutionError):
        runner.run(fail_exe, [])

    # Timeout
    slow_exe = _make_fake_python_tool(tmp_path, "slow_tool", "import time; time.sleep(5)")
    with pytest.raises(MediaToolTimeoutError):
        runner.run(slow_exe, [], timeout_seconds=0.15)

    # Cooperative cancellation terminates running subprocess
    token = JobCancellationToken()
    timer = threading.Timer(0.1, token.cancel)
    timer.start()
    try:
        with pytest.raises(JobCancelledError):
            runner.run(slow_exe, [], timeout_seconds=5.0, cancellation_token=token)
    finally:
        timer.cancel()


def test_parse_ffprobe_output_edge_cases() -> None:
    with pytest.raises(MediaProbeError, match="malformed JSON"):
        parse_ffprobe_output("{not-json")

    with pytest.raises(MediaProbeError, match="no readable streams"):
        parse_ffprobe_output(json.dumps({"streams": [], "format": {}}))

    # Variable / zero frame rate (0/0) and missing audio stream
    valid = parse_ffprobe_output(
        json.dumps(
            {
                "streams": [
                    {
                        "codec_type": "video",
                        "codec_name": "h264",
                        "width": 1080,
                        "height": 1920,
                        "avg_frame_rate": "0/0",
                        "r_frame_rate": "30000/1001",
                    }
                ],
                "format": {"duration": "12.5", "format_name": "mp4", "bit_rate": "1500000"},
            }
        )
    )
    assert valid.has_video is True
    assert valid.has_audio is False
    assert valid.width == 1080
    assert valid.height == 1920
    assert valid.frame_rate == pytest.approx(29.97, rel=1e-2)
    assert valid.duration_seconds == 12.5

    # Invalid negative duration is ignored safely
    audio_only = parse_ffprobe_output(
        json.dumps(
            {
                "streams": [{"codec_type": "audio", "codec_name": "aac"}],
                "format": {"duration": "-5.0"},
            }
        )
    )
    assert audio_only.has_video is False
    assert audio_only.has_audio is True
    assert audio_only.duration_seconds is None


def test_thumbnail_service_success_short_video_and_errors(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'thumb.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    storage = LocalMediaStorage(tmp_path / "media", max_file_size_bytes=1024 * 1024)
    import_svc = MediaImportService(
        session_factory=sf, storage=storage, allowed_extensions={".mp4", ".mp3"}
    )

    try:
        with sf() as db:
            proj = Project(name="Thumb Proj")
            db.add(proj)
            db.commit()
            proj_id = proj.id

        vid_src = tmp_path / "short.mp4"
        vid_src.write_bytes(b"video")
        aud_src = tmp_path / "audio.mp3"
        aud_src.write_bytes(b"audio")

        vid_asset = import_svc.import_local_file(proj_id, str(vid_src))
        import_svc.transition_status(vid_asset.id, MediaStatus.PROBING)
        import_svc.transition_status(
            vid_asset.id,
            MediaStatus.READY,
            values={"has_video": True, "duration_seconds": 0.4},
        )

        aud_asset = import_svc.import_local_file(proj_id, str(aud_src))
        import_svc.transition_status(aud_asset.id, MediaStatus.PROBING)
        import_svc.transition_status(
            aud_asset.id,
            MediaStatus.READY,
            values={"has_audio": True, "has_video": False},
        )

        # Fake ffmpeg that writes a valid JPEG and records -ss timestamp
        good_ffmpeg = _make_fake_python_tool(
            tmp_path,
            "good_ffmpeg",
            (
                "import sys\n"
                "out = sys.argv[-1]\n"
                "with open(out, 'wb') as f:\n"
                "    f.write(b'\\xff\\xd8\\xff\\xe0fake-jpeg-data')\n"
            ),
        )
        thumb_svc = ThumbnailService(
            import_service=import_svc,
            tool_runner=MediaToolRunner(ffmpeg_path=good_ffmpeg),
            default_timestamp_seconds=1.0,
        )

        # Audio-only asset fails with NO_VIDEO_STREAM
        with pytest.raises(ThumbnailGenerationError, match="without a video stream"):
            thumb_svc.generate_thumbnail(aud_asset.id)

        # Short video succeeds and persists relative thumbnail path
        rel_thumb = thumb_svc.generate_thumbnail(vid_asset.id)
        assert rel_thumb.startswith(f"thumbnails/{proj_id}/")
        assert storage.resolve_managed_path(rel_thumb).is_file()

        # Invalid non-JPEG output leaves original asset READY
        bad_ffmpeg = _make_fake_python_tool(
            tmp_path,
            "bad_ffmpeg",
            "import sys\nwith open(sys.argv[-1], 'wb') as f:\n    f.write(b'NOT-A-JPEG')\n",
        )
        bad_thumb_svc = ThumbnailService(
            import_service=import_svc,
            tool_runner=MediaToolRunner(ffmpeg_path=bad_ffmpeg),
        )
        with pytest.raises(ThumbnailGenerationError, match="not a valid JPEG"):
            bad_thumb_svc.generate_thumbnail(vid_asset.id)
        assert import_svc.get_media_asset(vid_asset.id).status == MediaStatus.READY.value
    finally:
        engine.dispose()


# ==============================================================================
# 4. API & Job Execution Integration Tests
# ==============================================================================


def test_media_api_endpoints_auth_scoping_and_safe_deletion(tmp_path: Path) -> None:
    token = "media-secret-token"
    settings = Settings(
        environment="production",
        api_token=token,
        database_url=f"sqlite:///{tmp_path / 'api_media.db'}",
        media_storage_dir=tmp_path / "managed_media",
        job_execution_enabled=False,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)
    headers = {"Authorization": f"Bearer {token}"}

    source_file = tmp_path / "user_source.mp4"
    source_file.write_bytes(b"original-user-video")

    with TestClient(app) as client:
        # Unauthenticated rejected
        assert (
            client.post(
                "/api/v1/projects/p1/media/import", json={"source_path": str(source_file)}
            ).status_code
            == 401
        )

        proj_id = client.post(
            "/api/v1/projects", json={"name": "Media API"}, headers=headers
        ).json()["id"]
        other_proj_id = client.post(
            "/api/v1/projects", json={"name": "Other"}, headers=headers
        ).json()["id"]

        imp = client.post(
            f"/api/v1/projects/{proj_id}/media/import",
            json={"source_path": str(source_file)},
            headers=headers,
        )
        assert imp.status_code == 201
        body = imp.json()
        asset_id = body["id"]
        assert body["original_filename"] == "user_source.mp4"
        assert str(tmp_path) not in body["relative_path"]
        assert body["relative_path"].startswith(f"originals/{proj_id}/")

        # List & Get & Project scoping
        listed = client.get(f"/api/v1/projects/{proj_id}/media", headers=headers).json()
        assert listed["total"] == 1
        assert client.get(f"/api/v1/media/{asset_id}", headers=headers).status_code == 200
        assert (
            client.get(
                f"/api/v1/media/{asset_id}?project_id={other_proj_id}", headers=headers
            ).status_code
            == 404
        )

        # Delete removes managed file but NEVER deletes user's original source file
        assert client.delete(f"/api/v1/media/{asset_id}", headers=headers).status_code == 204
        assert client.get(f"/api/v1/media/{asset_id}", headers=headers).status_code == 404
        assert source_file.is_file()


def test_media_probe_and_thumbnail_jobs_execute_end_to_end(tmp_path: Path) -> None:
    fake_ffprobe = _make_fake_python_tool(
        tmp_path,
        "ffprobe_ok",
        (
            "import json\n"
            "print(json.dumps({\n"
            "  'streams': [\n"
            "    {'codec_type': 'video', 'codec_name': 'h264', 'width': 1080, 'height': 1920, "
            "'avg_frame_rate': '30/1'},\n"
            "    {'codec_type': 'audio', 'codec_name': 'aac'}\n"
            "  ],\n"
            "  'format': {'duration': '5.0', 'format_name': 'mp4'}\n"
            "}))\n"
        ),
    )
    fake_ffmpeg = _make_fake_python_tool(
        tmp_path,
        "ffmpeg_ok",
        (
            "import sys\n"
            "with open(sys.argv[-1], 'wb') as f:\n"
            "    f.write(b'\\xff\\xd8\\xff\\xe0thumb-bytes')\n"
        ),
    )

    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'e2e_media.db'}",
        media_storage_dir=tmp_path / "e2e_storage",
        ffmpeg_path=fake_ffmpeg,
        ffprobe_path=fake_ffprobe,
        job_execution_enabled=True,
        job_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    source_file = tmp_path / "clip.mp4"
    source_file.write_bytes(b"fake-mp4-bytes")

    with TestClient(app) as client:
        proj_id = client.post("/api/v1/projects", json={"name": "E2E Media"}).json()["id"]
        asset_id = client.post(
            f"/api/v1/projects/{proj_id}/media/import",
            json={"source_path": str(source_file)},
        ).json()["id"]

        # Submit media_probe job
        probe_job_id = client.post(
            f"/api/v1/projects/{proj_id}/jobs",
            json={"job_type": "media_probe", "input_data": {"asset_id": asset_id}},
        ).json()["id"]
        _poll_until(
            lambda: client.get(f"/api/v1/jobs/{probe_job_id}").json()["status"] == "completed"
        )

        probed_asset = client.get(f"/api/v1/media/{asset_id}").json()
        assert probed_asset["status"] == "ready"
        assert probed_asset["width"] == 1080
        assert probed_asset["height"] == 1920
        assert probed_asset["has_video"] is True
        assert probed_asset["has_audio"] is True

        # Submit thumbnail_generation job
        thumb_job_id = client.post(
            f"/api/v1/projects/{proj_id}/jobs",
            json={"job_type": "thumbnail_generation", "input_data": {"asset_id": asset_id}},
        ).json()["id"]
        _poll_until(
            lambda: client.get(f"/api/v1/jobs/{thumb_job_id}").json()["status"] == "completed"
        )

        final_asset = client.get(f"/api/v1/media/{asset_id}").json()
        assert final_asset["thumbnail_relative_path"] is not None
        assert final_asset["thumbnail_relative_path"].startswith(f"thumbnails/{proj_id}/")
