"""CPU-baseline FFmpeg export rendering, validation, and lifecycle service."""

import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.execution.cancellation import JobCancellationToken, JobCancelledError
from app.media.import_service import (
    MediaAssetInUseError,
    MediaAssetNotFoundError,
    MediaImportService,
    _begin_immediate,
)
from app.media.probe import MediaProbeError, parse_ffprobe_output
from app.media.tools import MediaToolError, MediaToolRunner
from app.models.export_artifact import ExportArtifact, ExportStatus
from app.models.job import Job, JobStatus
from app.models.media_asset import MediaAsset, MediaStatus
from app.models.project import Project
from app.schemas.events import JobEvent
from app.services.job_service import ProjectNotFoundError

logger = logging.getLogger(__name__)

ScalingMode = Literal["crop", "pad"]

SUPPORTED_EXPORT_PRESETS: dict[str, set[tuple[int, int]]] = {
    "9:16": {(1080, 1920), (720, 1280), (540, 960)},
    "16:9": {(1920, 1080), (1280, 720)},
    "1:1": {(1080, 1080), (720, 720)},
    "4:5": {(1080, 1350), (720, 900)},
}

DEFAULT_PRESET_DIMENSIONS: dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920),
    "16:9": (1920, 1080),
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
}


class ExportValidationError(Exception):
    """Raised when export parameters or source asset state are invalid."""


class ExportNotFoundError(Exception):
    """Raised when an ExportArtifact does not exist or does not belong to the project."""


class ExportRenderError(Exception):
    """Raised when FFmpeg rendering or output validation fails."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message


def build_video_filter(width: int, height: int, scaling_mode: ScalingMode) -> str:
    """Build a safe deterministic FFmpeg scale+crop or scale+pad filtergraph."""
    if scaling_mode == "crop":
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1"
        )
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
    )


def parse_ffmpeg_progress_us(line: str) -> int | None:
    """Parse out_time_us or out_time_ms from an FFmpeg -progress pipe:1 line."""
    if "=" not in line:
        return None
    key, value = line.split("=", 1)
    key = key.strip()
    value = value.strip()
    if key == "out_time_us":
        try:
            us = int(value)
            return us if us >= 0 else None
        except ValueError:
            return None
    if key == "out_time_ms":
        try:
            ms = int(value)
            return ms * 1000 if ms >= 0 else None
        except ValueError:
            return None
    return None


class ExportService:
    """Manages short-form video export creation, FFmpeg rendering, and deletion."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        import_service: MediaImportService,
        tool_runner: MediaToolRunner,
    ) -> None:
        self._session_factory = session_factory
        self._import_service = import_service
        self._tool_runner = tool_runner

    def create_export_and_job(
        self,
        *,
        project_id: str,
        source_asset_id: str,
        aspect_ratio: str = "9:16",
        scaling_mode: ScalingMode = "crop",
        width: int | None = None,
        height: int | None = None,
        start_seconds: float = 0.0,
        end_seconds: float | None = None,
    ) -> tuple[ExportArtifact, Job, JobEvent]:
        """Atomically validate inputs and create an ExportArtifact + queued export Job."""
        if aspect_ratio not in SUPPORTED_EXPORT_PRESETS:
            raise ExportValidationError(f"Unsupported aspect_ratio '{aspect_ratio}'.")

        default_w, default_h = DEFAULT_PRESET_DIMENSIONS[aspect_ratio]
        target_w = width if width is not None else default_w
        target_h = height if height is not None else default_h
        if (target_w, target_h) not in SUPPORTED_EXPORT_PRESETS[aspect_ratio]:
            raise ExportValidationError(
                f"Resolution {target_w}x{target_h} is not supported for '{aspect_ratio}'."
            )

        if start_seconds < 0.0:
            raise ExportValidationError("start_seconds must be non-negative.")
        if end_seconds is not None and end_seconds <= start_seconds:
            raise ExportValidationError("end_seconds must be greater than start_seconds.")

        with self._session_factory() as db:
            try:
                _begin_immediate(db)
                if db.get(Project, project_id) is None:
                    raise ProjectNotFoundError(f"Project '{project_id}' not found.")

                asset = db.get(MediaAsset, source_asset_id)
                if asset is None or asset.project_id != project_id:
                    raise MediaAssetNotFoundError(
                        f"MediaAsset '{source_asset_id}' not found in project '{project_id}'."
                    )
                if asset.status != MediaStatus.READY.value:
                    raise ExportValidationError(
                        f"Source media asset must be 'ready' (currently '{asset.status}')."
                    )
                if not asset.has_video:
                    raise ExportValidationError(
                        "Source media asset does not contain a video stream."
                    )
                if asset.duration_seconds is not None:
                    if start_seconds >= asset.duration_seconds:
                        raise ExportValidationError(
                            "start_seconds must be less than source media duration."
                        )
                    if end_seconds is not None and end_seconds > asset.duration_seconds:
                        raise ExportValidationError(
                            "end_seconds cannot exceed source media duration."
                        )

                export_artifact = ExportArtifact(
                    project_id=project_id,
                    source_asset_id=asset.id,
                    format="mp4",
                    aspect_ratio=aspect_ratio,
                    scaling_mode=scaling_mode,
                    width=target_w,
                    height=target_h,
                    start_seconds=start_seconds,
                    end_seconds=end_seconds,
                    status=ExportStatus.PENDING.value,
                )
                db.add(export_artifact)
                db.flush()

                job = Job(
                    project_id=project_id,
                    job_type="export",
                    status=JobStatus.QUEUED.value,
                    progress=0,
                    input_data={
                        "export_id": export_artifact.id,
                        "asset_id": asset.id,
                    },
                )
                db.add(job)
                db.flush()

                export_artifact.job_id = job.id
                event = JobEvent(
                    type="job.created",
                    job_id=job.id,
                    project_id=project_id,
                    status=job.status,
                    stage=None,
                    progress=0,
                    timestamp=datetime.now(UTC),
                )
                db.commit()
                db.refresh(export_artifact)
                db.refresh(job)
                return export_artifact, job, event
            except Exception:
                db.rollback()
                raise

    def get_export(self, export_id: str, project_id: str | None = None) -> ExportArtifact:
        """Retrieve an ExportArtifact by ID, optionally scoped to project_id."""
        with self._session_factory() as db:
            artifact = db.get(ExportArtifact, export_id)
            if artifact is None:
                raise ExportNotFoundError(f"ExportArtifact '{export_id}' not found.")
            if project_id is not None and artifact.project_id != project_id:
                raise ExportNotFoundError(
                    f"ExportArtifact '{export_id}' not found in project '{project_id}'."
                )
            return artifact

    def list_project_exports(
        self, project_id: str, limit: int = 50, offset: int = 0
    ) -> tuple[list[ExportArtifact], int]:
        """List paginated ExportArtifacts for an existing project."""
        with self._session_factory() as db:
            if db.get(Project, project_id) is None:
                raise ProjectNotFoundError(f"Project '{project_id}' not found.")

            total_stmt = (
                select(func.count())
                .select_from(ExportArtifact)
                .where(ExportArtifact.project_id == project_id)
            )
            total = int(db.scalar(total_stmt) or 0)

            stmt = (
                select(ExportArtifact)
                .where(ExportArtifact.project_id == project_id)
                .order_by(ExportArtifact.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
            return list(db.scalars(stmt).all()), total

    def delete_export(self, export_id: str) -> None:
        """Safely delete an ExportArtifact using quarantine-then-commit-then-purge."""
        with self._session_factory() as db:
            artifact = db.get(ExportArtifact, export_id)
            if artifact is None:
                raise ExportNotFoundError(f"ExportArtifact '{export_id}' not found.")
            if artifact.status in {ExportStatus.PENDING.value, ExportStatus.RENDERING.value}:
                raise MediaAssetInUseError(
                    f"ExportArtifact '{export_id}' is currently pending or rendering."
                )
            if artifact.job_id is not None:
                job = db.get(Job, artifact.job_id)
                if job is not None and job.status in {
                    JobStatus.QUEUED.value,
                    JobStatus.RUNNING.value,
                    JobStatus.CANCELLING.value,
                }:
                    raise MediaAssetInUseError(
                        f"ExportArtifact '{export_id}' has an active job."
                    )
            rel_path = artifact.relative_path
            proj_id = artifact.project_id

        batch_dir = self._import_service.storage.quarantine_export_files(
            export_id=export_id,
            project_id=proj_id,
            relative_paths=[rel_path],
        )

        with self._session_factory() as db:
            try:
                row = db.get(ExportArtifact, export_id)
                if row is None:
                    raise ExportNotFoundError(f"ExportArtifact '{export_id}' not found.")
                db.delete(row)
                db.commit()
            except Exception:
                db.rollback()
                self._import_service.storage.restore_quarantine_batch(batch_dir)
                raise

        self._import_service.storage.purge_quarantine_batch(batch_dir)

    def _transition_to_rendering(self, export_id: str) -> ExportArtifact:
        with self._session_factory() as db:
            try:
                stmt = (
                    update(ExportArtifact)
                    .where(
                        ExportArtifact.id == export_id,
                        ExportArtifact.status == ExportStatus.PENDING.value,
                    )
                    .values(status=ExportStatus.RENDERING.value)
                    .returning(ExportArtifact)
                    .execution_options(populate_existing=True)
                )
                row = db.execute(stmt).scalar_one_or_none()
                if row is None:
                    db.rollback()
                    raise ExportRenderError(
                        "EXPORT_INVALID_STATE",
                        f"ExportArtifact '{export_id}' is not in pending state.",
                    )
                db.commit()
                return row
            except Exception:
                db.rollback()
                raise

    def _mark_terminal(
        self,
        export_id: str,
        status: ExportStatus,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with self._session_factory() as db:
            try:
                stmt = (
                    update(ExportArtifact)
                    .where(
                        ExportArtifact.id == export_id,
                        ExportArtifact.status.in_(
                            [ExportStatus.PENDING.value, ExportStatus.RENDERING.value]
                        ),
                    )
                    .values(
                        status=status.value,
                        error_code=error_code,
                        error_message=error_message,
                    )
                )
                db.execute(stmt)
                db.commit()
            except Exception:
                db.rollback()

    def _publish_ready(
        self,
        *,
        export_id: str,
        relative_path: str,
        duration_seconds: float | None,
        file_size: int,
        job_id: str | None,
    ) -> ExportArtifact:
        with self._session_factory() as db:
            try:
                _begin_immediate(db)
                conditions = [
                    ExportArtifact.id == export_id,
                    ExportArtifact.status == ExportStatus.RENDERING.value,
                ]
                if job_id is not None:
                    conditions.append(
                        exists().where(
                            Job.id == job_id,
                            Job.status == JobStatus.RUNNING.value,
                        )
                    )
                stmt = (
                    update(ExportArtifact)
                    .where(*conditions)
                    .values(
                        status=ExportStatus.READY.value,
                        relative_path=relative_path,
                        duration_seconds=duration_seconds,
                        file_size=file_size,
                        error_code=None,
                        error_message=None,
                    )
                    .returning(ExportArtifact)
                    .execution_options(populate_existing=True)
                )
                row = db.execute(stmt).scalar_one_or_none()
                if row is None:
                    db.rollback()
                    if job_id is not None:
                        raise JobCancelledError(
                            "Export publication rejected because job is no longer running."
                        )
                    raise ExportNotFoundError(f"ExportArtifact '{export_id}' not found.")
                db.commit()
                return row
            except Exception:
                db.rollback()
                raise

    def render_export(
        self,
        export_id: str,
        *,
        cancellation_token: JobCancellationToken | None = None,
        job_id: str | None = None,
        on_progress: Callable[[int, str], None] | None = None,
    ) -> ExportArtifact:
        """Render an ExportArtifact via FFmpeg, validate via FFprobe, and publish atomically."""
        artifact = self.get_export(export_id)
        if artifact.source_asset_id is None:
            self._mark_terminal(
                export_id,
                ExportStatus.FAILED,
                error_code="SOURCE_ASSET_MISSING",
                error_message="Source media asset is no longer available.",
            )
            raise ExportRenderError("SOURCE_ASSET_MISSING", "Source media asset is missing.")

        source = self._import_service.get_media_asset(
            artifact.source_asset_id, project_id=artifact.project_id
        )

        with self._import_service.track_asset_operation(
            source.id, project_id=artifact.project_id
        ):
            self._transition_to_rendering(export_id)
            storage = self._import_service.storage
            tmp_path, final_path, rel_path = storage.allocate_export_paths(
                artifact.project_id, artifact.id, extension=".mp4"
            )

            try:
                source_path = storage.resolve_managed_path(source.relative_path)
                if not source_path.is_file():
                    raise ExportRenderError(
                        "SOURCE_FILE_MISSING", "Managed source media file is missing."
                    )

                ffmpeg_exe = self._tool_runner.require_ffmpeg()
                ffprobe_exe = self._tool_runner.require_ffprobe()

                expected_duration: float | None = None
                if artifact.end_seconds is not None:
                    expected_duration = artifact.end_seconds - artifact.start_seconds
                elif source.duration_seconds is not None:
                    expected_duration = max(0.0, source.duration_seconds - artifact.start_seconds)

                scaling: ScalingMode = (
                    "pad" if artifact.scaling_mode == "pad" else "crop"
                )
                vf = build_video_filter(artifact.width, artifact.height, scaling)

                args: list[str] = ["-y"]
                if artifact.start_seconds > 0.0:
                    args.extend(["-ss", f"{artifact.start_seconds:.3f}"])
                args.extend(["-i", str(source_path)])
                if artifact.end_seconds is not None:
                    trim_dur = artifact.end_seconds - artifact.start_seconds
                    args.extend(["-t", f"{trim_dur:.3f}"])

                args.extend(
                    [
                        "-vf",
                        vf,
                        "-c:v",
                        "libx264",
                        "-preset",
                        "medium",
                        "-crf",
                        "23",
                        "-pix_fmt",
                        "yuv420p",
                        "-movflags",
                        "+faststart",
                    ]
                )
                if source.has_audio:
                    args.extend(["-c:a", "aac", "-b:a", "128k"])
                else:
                    args.append("-an")

                args.extend(["-progress", "pipe:1", "-nostats", str(tmp_path)])

                last_pct = 10
                if on_progress is not None:
                    on_progress(last_pct, "rendering")

                def _handle_progress_line(line: str) -> None:
                    nonlocal last_pct
                    if on_progress is None or not expected_duration or expected_duration <= 0.0:
                        return
                    out_us = parse_ffmpeg_progress_us(line)
                    if out_us is None:
                        return
                    raw_pct = int(10 + (out_us / (expected_duration * 1_000_000.0)) * 79)
                    clamped = max(10, min(89, raw_pct))
                    if clamped >= last_pct + 5:
                        last_pct = clamped
                        on_progress(clamped, "rendering")

                self._tool_runner.run(
                    ffmpeg_exe,
                    args,
                    cancellation_token=cancellation_token,
                    on_stdout_line=_handle_progress_line,
                )

                if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
                    raise ExportRenderError(
                        "EXPORT_EMPTY_OUTPUT", "FFmpeg did not produce a valid output file."
                    )

                if on_progress is not None:
                    on_progress(92, "validating_output")

                probe_res = self._tool_runner.run(
                    ffprobe_exe,
                    [
                        "-v",
                        "quiet",
                        "-print_format",
                        "json",
                        "-show_format",
                        "-show_streams",
                        "-i",
                        str(tmp_path),
                    ],
                    cancellation_token=cancellation_token,
                )
                parsed_out = parse_ffprobe_output(probe_res.stdout)
                if not parsed_out.has_video:
                    raise ExportRenderError(
                        "EXPORT_INVALID_OUTPUT", "Rendered export contains no video stream."
                    )

                if cancellation_token is not None and cancellation_token.is_cancelled:
                    raise JobCancelledError("Export cancelled before final placement.")

                os.replace(tmp_path, final_path)
                file_size = final_path.stat().st_size
                published = self._publish_ready(
                    export_id=export_id,
                    relative_path=rel_path,
                    duration_seconds=parsed_out.duration_seconds,
                    file_size=file_size,
                    job_id=job_id,
                )
                return published
            except JobCancelledError:
                self._cleanup_render_files(tmp_path, final_path)
                self._mark_terminal(
                    export_id,
                    ExportStatus.CANCELLED,
                    error_code="EXPORT_CANCELLED",
                    error_message="Export rendering was cancelled.",
                )
                raise
            except (ExportRenderError, MediaProbeError, MediaToolError) as exc:
                self._cleanup_render_files(tmp_path, final_path)
                code = getattr(exc, "error_code", "EXPORT_TOOL_ERROR")
                msg = getattr(exc, "message", str(exc))
                self._mark_terminal(
                    export_id,
                    ExportStatus.FAILED,
                    error_code=code,
                    error_message=msg,
                )
                raise ExportRenderError(code, msg) from exc
            except Exception as exc:
                self._cleanup_render_files(tmp_path, final_path)
                logger.exception("Unexpected error rendering export_id=%s", export_id)
                self._mark_terminal(
                    export_id,
                    ExportStatus.FAILED,
                    error_code="EXPORT_UNEXPECTED_ERROR",
                    error_message="Unexpected error during export rendering.",
                )
                raise ExportRenderError(
                    "EXPORT_UNEXPECTED_ERROR", "Unexpected error during export rendering."
                ) from exc

    def _cleanup_render_files(self, tmp_path: Any, final_path: Any) -> None:
        for path in (tmp_path, final_path):
            try:
                if path.exists() and path.is_file():
                    path.unlink()
            except OSError:
                pass

    def recover_interrupted_exports(self) -> list[str]:
        """Recover rendering exports and reconcile stale pending exports idempotently."""
        with self._session_factory() as db:
            try:
                rendering_stmt = (
                    update(ExportArtifact)
                    .where(ExportArtifact.status == ExportStatus.RENDERING.value)
                    .values(
                        status=ExportStatus.FAILED.value,
                        error_code="INTERRUPTED_BY_SHUTDOWN",
                        error_message=(
                            "Export rendering was interrupted by shutdown and marked failed "
                            "during startup recovery."
                        ),
                    )
                    .returning(ExportArtifact.id)
                )
                recovered = list(db.scalars(rendering_stmt).all())

                pending_artifacts = list(
                    db.scalars(
                        select(ExportArtifact).where(
                            ExportArtifact.status == ExportStatus.PENDING.value
                        )
                    ).all()
                )
                for artifact in pending_artifacts:
                    job = db.get(Job, artifact.job_id) if artifact.job_id is not None else None
                    if job is None:
                        artifact.status = ExportStatus.FAILED.value
                        artifact.error_code = "JOB_MISSING"
                        artifact.error_message = "Linked export job record is missing."
                        recovered.append(artifact.id)
                    elif job.status == JobStatus.CANCELLED.value:
                        artifact.status = ExportStatus.CANCELLED.value
                        artifact.error_code = "EXPORT_CANCELLED"
                        artifact.error_message = "Linked export job was cancelled."
                        recovered.append(artifact.id)
                    elif job.status == JobStatus.FAILED.value:
                        artifact.status = ExportStatus.FAILED.value
                        artifact.error_code = job.error_code or "JOB_FAILED"
                        artifact.error_message = (
                            job.error_message or "Linked export job failed."
                        )
                        recovered.append(artifact.id)

                db.commit()
                return recovered
            except Exception:
                db.rollback()
                raise
