"""FFmpeg-based thumbnail generation service."""

import logging
import os
from pathlib import Path

from app.execution.cancellation import JobCancellationToken, JobCancelledError
from app.media.import_service import MediaImportService
from app.media.tools import MediaToolError, MediaToolRunner

_JPEG_MAGIC = b"\xff\xd8\xff"

logger = logging.getLogger(__name__)


class ThumbnailGenerationError(Exception):
    """Raised when thumbnail generation fails or produces invalid output."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message


def _validate_thumbnail_file(path: Path) -> None:
    if not path.is_file():
        raise ThumbnailGenerationError(
            "THUMBNAIL_MISSING_OUTPUT", "FFmpeg did not produce a thumbnail file."
        )
    if path.stat().st_size <= len(_JPEG_MAGIC):
        raise ThumbnailGenerationError(
            "THUMBNAIL_EMPTY_OUTPUT", "Generated thumbnail file is empty or truncated."
        )
    with path.open("rb") as fh:
        header = fh.read(len(_JPEG_MAGIC))
    if header != _JPEG_MAGIC:
        raise ThumbnailGenerationError(
            "THUMBNAIL_INVALID_OUTPUT", "Generated thumbnail is not a valid JPEG image."
        )


class ThumbnailService:
    """Generates JPEG thumbnails for video MediaAssets into managed storage."""

    def __init__(
        self,
        *,
        import_service: MediaImportService,
        tool_runner: MediaToolRunner,
        default_timestamp_seconds: float = 1.0,
        thumbnail_width: int = 360,
        thumbnail_height: int = 640,
    ) -> None:
        self._import_service = import_service
        self._tool_runner = tool_runner
        self._default_timestamp_seconds = default_timestamp_seconds
        self._thumbnail_width = thumbnail_width
        self._thumbnail_height = thumbnail_height

    def generate_thumbnail(
        self,
        asset_id: str,
        *,
        cancellation_token: JobCancellationToken | None = None,
        job_id: str | None = None,
    ) -> str:
        """Generate a unique JPEG thumbnail with atomic job-guarded publication."""
        asset = self._import_service.get_media_asset(asset_id)
        with self._import_service.track_asset_operation(asset_id, project_id=asset.project_id):
            asset = self._import_service.get_media_asset(asset_id)
            if not asset.has_video:
                raise ThumbnailGenerationError(
                    "NO_VIDEO_STREAM",
                    "Cannot generate thumbnail for media without a video stream.",
                )

            media_path = self._import_service.storage.resolve_managed_path(asset.relative_path)
            if not media_path.is_file():
                raise ThumbnailGenerationError(
                    "MEDIA_FILE_MISSING", "Managed media file is missing."
                )

            ts = self._default_timestamp_seconds
            if asset.duration_seconds is not None and asset.duration_seconds < ts:
                ts = max(0.0, asset.duration_seconds / 2.0)

            ffmpeg_exe = self._tool_runner.require_ffmpeg()
            tmp_path, final_path, rel_path = (
                self._import_service.storage.allocate_thumbnail_paths(asset.project_id, asset.id)
            )

            scale_filter = (
                f"scale={self._thumbnail_width}:{self._thumbnail_height}:"
                "force_original_aspect_ratio=decrease"
            )
            args = [
                "-y",
                "-ss",
                f"{ts:.3f}",
                "-i",
                str(media_path),
                "-frames:v",
                "1",
                "-vf",
                scale_filter,
                "-q:v",
                "2",
                str(tmp_path),
            ]

            try:
                self._tool_runner.run(
                    ffmpeg_exe,
                    args,
                    cancellation_token=cancellation_token,
                )
                _validate_thumbnail_file(tmp_path)
                os.replace(tmp_path, final_path)
            except MediaToolError as exc:
                raise ThumbnailGenerationError("THUMBNAIL_TOOL_ERROR", str(exc)) from exc
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass

            if cancellation_token is not None and cancellation_token.is_cancelled:
                try:
                    self._import_service.storage.delete_managed_file(rel_path)
                except OSError:
                    pass
                raise JobCancelledError("Thumbnail generation cancelled before publication.")

            try:
                old_thumb = self._import_service.set_thumbnail_path(
                    asset.id, rel_path, job_id=job_id
                )
            except Exception:
                # Preserve old thumbnail and remove newly generated file if DB commit fails
                try:
                    self._import_service.storage.delete_managed_file(rel_path)
                except OSError:
                    pass
                raise

            if old_thumb and old_thumb != rel_path:
                try:
                    self._import_service.storage.delete_managed_file(old_thumb)
                except OSError:
                    logger.warning(
                        "Failed to delete previous thumbnail for asset_id=%s; "
                        "reconciliation will clean it up.",
                        asset.id,
                    )

            return rel_path
