"""Comprehensive tests for Phase 0.7 Core Video Processing and Export Pipeline."""

import json
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError, OperationalError

from app.core.config import Settings
from app.db.base import Base
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
from app.media.export_service import (
    ExportRenderError,
    ExportService,
    build_video_filter,
    parse_ffmpeg_progress_us,
)
from app.media.import_service import MediaImportService
from app.media.tools import MediaToolRunner
from app.models.export_artifact import ExportArtifact, ExportStatus
from app.models.media_asset import MediaStatus
from app.models.project import Project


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


def _seed_ready_asset(
    client: TestClient,
    import_svc: MediaImportService,
    tmp_path: Path,
    *,
    has_audio: bool = True,
    duration: float | None = 10.0,
) -> tuple[str, str]:
    proj_id = client.post("/api/v1/projects", json={"name": "Export Proj"}).json()["id"]
    src = tmp_path / "source.mp4"
    src.write_bytes(b"fake-video-source")
    asset = import_svc.import_local_file(proj_id, str(src))
    import_svc.transition_status(asset.id, MediaStatus.PROBING)
    import_svc.transition_status(
        asset.id,
        MediaStatus.READY,
        values={"has_video": True, "has_audio": has_audio, "duration_seconds": duration},
    )
    return proj_id, asset.id


# ==============================================================================
# 1. Model Constraints, Streaming Progress & Filter Helpers
# ==============================================================================


def test_export_artifact_model_constraints(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{tmp_path / 'exp_model.db'}")
    Base.metadata.create_all(bind=engine)
    sf = create_session_factory(engine)
    try:
        with sf() as db:
            proj = Project(name="Constraints")
            db.add(proj)
            db.commit()

            bad_status = ExportArtifact(
                project_id=proj.id, width=1080, height=1920, status="bad"
            )
            db.add(bad_status)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

            bad_trim = ExportArtifact(
                project_id=proj.id,
                width=1080,
                height=1920,
                start_seconds=5.0,
                end_seconds=2.0,
            )
            db.add(bad_trim)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
    finally:
        engine.dispose()


def test_streaming_progress_parser_and_partial_lines(tmp_path: Path) -> None:
    # Partial lines, \r lines, malformed lines, and callback exception isolation
    emitter = _make_fake_tool(
        tmp_path,
        "partial_prog",
        (
            "import sys\n"
            "sys.stdout.write('out_time_')\n"
            "sys.stdout.flush()\n"
            "sys.stdout.write('us=2500000\\nmalformed_line\\nout_time_ms=5000\\rprogress=end\\n')\n"
            "sys.stdout.flush()\n"
        ),
    )
    runner = MediaToolRunner()
    lines: list[str] = []

    def _on_line(line: str) -> None:
        lines.append(line)
        if line == "malformed_line":
            raise RuntimeError("callback error must not crash reader")

    runner.run(emitter, [], on_stdout_line=_on_line)
    assert "out_time_us=2500000" in lines
    assert "out_time_ms=5000" in lines
    assert parse_ffmpeg_progress_us("out_time_us=2500000") == 2_500_000
    assert parse_ffmpeg_progress_us("out_time_ms=5000") == 5_000_000
    assert parse_ffmpeg_progress_us("bad=abc") is None

    assert "crop=1080:1920" in build_video_filter(1080, 1920, "crop")
    assert "pad=1080:1920" in build_video_filter(1080, 1920, "pad")


# ==============================================================================
# 2. Export API Validation, Rendering (Audio / Video-Only / Pad), and Deletion
# ==============================================================================


def test_export_api_validation_errors(tmp_path: Path) -> None:
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'exp_val.db'}",
        media_storage_dir=tmp_path / "media",
        job_execution_enabled=False,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as client:
        p1, a1 = _seed_ready_asset(
            client, app.state.media_import_service, tmp_path, duration=10.0
        )
        p2 = client.post("/api/v1/projects", json={"name": "Other"}).json()["id"]

        # Asset from another project -> 404
        assert (
            client.post(
                f"/api/v1/projects/{p2}/exports", json={"source_asset_id": a1}
            ).status_code
            == 404
        )
        # Invalid trim end > duration -> 422
        assert (
            client.post(
                f"/api/v1/projects/{p1}/exports",
                json={"source_asset_id": a1, "start_seconds": 1.0, "end_seconds": 15.0},
            ).status_code
            == 422
        )
        # end <= start -> 422
        assert (
            client.post(
                f"/api/v1/projects/{p1}/exports",
                json={"source_asset_id": a1, "start_seconds": 5.0, "end_seconds": 4.0},
            ).status_code
            == 422
        )
        # Unsupported resolution for 9:16 -> 422
        assert (
            client.post(
                f"/api/v1/projects/{p1}/exports",
                json={"source_asset_id": a1, "aspect_ratio": "9:16", "width": 800, "height": 800},
            ).status_code
            == 422
        )


def test_end_to_end_export_rendering_audio_and_video_only(tmp_path: Path) -> None:
    args_log = tmp_path / "ffmpeg_args.json"
    fake_ffmpeg = _make_fake_tool(
        tmp_path,
        "ffmpeg_render",
        (
            "import json, pathlib, sys\n"
            f"pathlib.Path(r'{args_log}').write_text(json.dumps(sys.argv[1:]))\n"
            "sys.stdout.write('out_time_us=2500000\\n')\n"
            "sys.stdout.flush()\n"
            "sys.stdout.write('out_time_us=5000000\\nprogress=end\\n')\n"
            "sys.stdout.flush()\n"
            "with open(sys.argv[-1], 'wb') as f:\n"
            "    f.write(b'fake-mp4-output-bytes')\n"
        ),
    )
    fake_ffprobe = _make_fake_tool(
        tmp_path,
        "ffprobe_out",
        (
            "import json\n"
            "print(json.dumps({\n"
            "  'streams': [{'codec_type': 'video', 'codec_name': 'h264', "
            "'width': 1080, 'height': 1920}],\n"
            "  'format': {'duration': '5.0', 'format_name': 'mp4'}\n"
            "}))\n"
        ),
    )
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'exp_e2e.db'}",
        media_storage_dir=tmp_path / "media",
        ffmpeg_path=fake_ffmpeg,
        ffprobe_path=fake_ffprobe,
        job_execution_enabled=True,
        job_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as client:
        # 1. Video with audio, pad mode, trim 1.0..6.0
        p1, a1 = _seed_ready_asset(
            client, app.state.media_import_service, tmp_path, has_audio=True, duration=10.0
        )
        res1 = client.post(
            f"/api/v1/projects/{p1}/exports",
            json={
                "source_asset_id": a1,
                "aspect_ratio": "9:16",
                "scaling_mode": "pad",
                "start_seconds": 1.0,
                "end_seconds": 6.0,
            },
        )
        assert res1.status_code == 201
        exp1_id = res1.json()["export"]["id"]
        job1_id = res1.json()["job"]["id"]

        _poll_until(lambda: client.get(f"/api/v1/jobs/{job1_id}").json()["status"] == "completed")
        exp1 = client.get(f"/api/v1/exports/{exp1_id}").json()
        assert exp1["status"] == "ready"
        assert exp1["relative_path"] == f"exports/{p1}/{exp1_id}.mp4"
        assert exp1["duration_seconds"] == 5.0
        assert exp1["file_size"] > 0

        captured_args = json.loads(args_log.read_text())
        assert "-c:a" in captured_args and "aac" in captured_args
        assert any("pad=1080:1920" in arg for arg in captured_args)

        # 2. Video-only (no audio) with unknown duration -> uses -an
        p2, a2 = _seed_ready_asset(
            client, app.state.media_import_service, tmp_path, has_audio=False, duration=None
        )
        res2 = client.post(
            f"/api/v1/projects/{p2}/exports",
            json={"source_asset_id": a2, "aspect_ratio": "1:1", "width": 720, "height": 720},
        )
        assert res2.status_code == 201
        job2_id = res2.json()["job"]["id"]
        exp2_id = res2.json()["export"]["id"]
        _poll_until(lambda: client.get(f"/api/v1/jobs/{job2_id}").json()["status"] == "completed")
        assert client.get(f"/api/v1/exports/{exp2_id}").json()["status"] == "ready"
        assert "-an" in json.loads(args_log.read_text())

        # List, get, and quarantine-safe delete
        listed = client.get(f"/api/v1/projects/{p1}/exports").json()
        assert listed["total"] == 1
        assert client.delete(f"/api/v1/exports/{exp1_id}").status_code == 204
        assert client.get(f"/api/v1/exports/{exp1_id}").status_code == 404
        assert not (
            app.state.media_storage.root_dir / "exports" / p1 / f"{exp1_id}.mp4"
        ).exists()


# ==============================================================================
# 3. Cancellation, Failure Cleanup, Crash Recovery & Quarantine
# ==============================================================================


def test_export_cancellation_and_cleanup(tmp_path: Path) -> None:
    started_flag = tmp_path / "export_started.flag"
    slow_ffmpeg = _make_fake_tool(
        tmp_path,
        "slow_ffmpeg",
        (
            "import pathlib, sys, time\n"
            "with open(sys.argv[-1], 'wb') as f:\n"
            "    f.write(b'partial')\n"
            f"pathlib.Path(r'{started_flag}').write_text('1')\n"
            "time.sleep(10)\n"
        ),
    )
    settings = Settings(
        environment="test",
        allow_unauthenticated=True,
        database_url=f"sqlite:///{tmp_path / 'exp_cancel.db'}",
        media_storage_dir=tmp_path / "media",
        ffmpeg_path=slow_ffmpeg,
        ffprobe_path=slow_ffmpeg,
        job_execution_enabled=True,
        job_poll_interval_seconds=0.05,
    )
    app = create_app(settings=settings)
    Base.metadata.create_all(bind=app.state.engine)

    with TestClient(app) as client:
        p1, a1 = _seed_ready_asset(client, app.state.media_import_service, tmp_path)
        res = client.post(
            f"/api/v1/projects/{p1}/exports", json={"source_asset_id": a1}
        ).json()
        exp_id = res["export"]["id"]
        job_id = res["job"]["id"]

        _poll_until(lambda: started_flag.is_file())
        assert client.post(f"/api/v1/jobs/{job_id}/cancel").status_code == 200
        _poll_until(lambda: client.get(f"/api/v1/jobs/{job_id}").json()["status"] == "cancelled")

        exp_body = client.get(f"/api/v1/exports/{exp_id}").json()
        assert exp_body["status"] == "cancelled"
        assert exp_body["relative_path"] is None
        assert list((app.state.media_storage.root_dir / "tmp").iterdir()) == []


def test_export_crash_recovery_and_db_publication_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "exp_rec.db"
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

    with TestClient(app1) as c1:
        p1, a1 = _seed_ready_asset(c1, app1.state.media_import_service, tmp_path)
        # Seed a rendering export simulating mid-render crash
        with app1.state.session_factory() as db:
            stuck = ExportArtifact(
                project_id=p1,
                source_asset_id=a1,
                width=1080,
                height=1920,
                status=ExportStatus.RENDERING.value,
            )
            db.add(stuck)
            db.commit()
            stuck_id = stuck.id

        # Also test DB failure during _publish_ready cleans up final_path
        export_svc: ExportService = app1.state.export_service
        monkeypatch.setattr(
            export_svc,
            "_publish_ready",
            lambda **kwargs: (_ for _ in ()).throw(
                OperationalError("UPDATE", {}, Exception("db err"))
            ),
        )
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
                "'format':{'duration':'2.0'}}))\n"
            ),
        )
        export_svc._tool_runner = MediaToolRunner(
            ffmpeg_path=fake_ffmpeg, ffprobe_path=fake_ffprobe
        )
        created = c1.post(
            f"/api/v1/projects/{p1}/exports", json={"source_asset_id": a1}
        ).json()["export"]
        with pytest.raises(ExportRenderError):
            export_svc.render_export(created["id"])
        assert export_svc.get_export(created["id"]).status == ExportStatus.FAILED.value
        assert not (media_dir / "exports" / p1 / f"{created['id']}.mp4").exists()

    monkeypatch.undo()
    app2 = create_app(settings=settings)
    with TestClient(app2) as c2:
        rec = c2.get(f"/api/v1/exports/{stuck_id}").json()
        assert rec["status"] == "failed"
        assert rec["error_code"] == "INTERRUPTED_BY_SHUTDOWN"
