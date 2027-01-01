"""Managed job workers for media probing and thumbnail generation."""

from typing import Any

from app.execution.context import JobExecutionContext
from app.media.export_service import ExportService
from app.media.probe import MediaProbeService
from app.media.thumbnail import ThumbnailService
from app.services.job_service import InvalidJobTransitionError


class MediaProbeWorker:
    """SyncJobWorker executing FFprobe inspection via MediaProbeService."""

    def __init__(self, probe_service: MediaProbeService) -> None:
        self._probe_service = probe_service

    def execute_sync(self, context: JobExecutionContext) -> dict[str, Any]:
        asset_id = context.input_data.get("asset_id")
        if not isinstance(asset_id, str) or not asset_id.strip():
            raise ValueError("Missing required 'asset_id' in media_probe job input_data.")

        context.cancellation_token.raise_if_cancelled()
        context.report_progress(15, stage="validating_media")
        context.cancellation_token.raise_if_cancelled()

        context.report_progress(40, stage="probing_streams")
        asset = self._probe_service.probe_asset(
            asset_id.strip(),
            cancellation_token=context.cancellation_token,
        )
        context.cancellation_token.raise_if_cancelled()

        context.report_progress(95, stage="finalizing")
        return {
            "asset_id": asset.id,
            "status": asset.status,
            "has_video": asset.has_video,
            "has_audio": asset.has_audio,
            "duration_seconds": asset.duration_seconds,
        }


class ThumbnailGenerationWorker:
    """SyncJobWorker executing FFmpeg thumbnail generation via ThumbnailService."""

    def __init__(self, thumbnail_service: ThumbnailService) -> None:
        self._thumbnail_service = thumbnail_service

    def execute_sync(self, context: JobExecutionContext) -> dict[str, Any]:
        asset_id = context.input_data.get("asset_id")
        if not isinstance(asset_id, str) or not asset_id.strip():
            raise ValueError(
                "Missing required 'asset_id' in thumbnail_generation job input_data."
            )

        context.cancellation_token.raise_if_cancelled()
        context.report_progress(20, stage="preparing_thumbnail")
        context.cancellation_token.raise_if_cancelled()

        context.report_progress(50, stage="rendering_thumbnail")
        rel_path = self._thumbnail_service.generate_thumbnail(
            asset_id.strip(),
            cancellation_token=context.cancellation_token,
            job_id=context.job_id,
        )
        # Publication committed atomically while job was running; a subsequent cancel
        # must not turn this already-published operation into cancelled.
        context.mark_output_published()

        try:
            context.report_progress(95, stage="finalizing")
        except InvalidJobTransitionError:
            pass
        return {
            "asset_id": asset_id.strip(),
            "thumbnail_relative_path": rel_path,
        }


class ExportWorker:
    """SyncJobWorker executing CPU-baseline FFmpeg export via ExportService."""

    def __init__(self, export_service: ExportService) -> None:
        self._export_service = export_service

    def execute_sync(self, context: JobExecutionContext) -> dict[str, Any]:
        export_id = context.input_data.get("export_id")
        if not isinstance(export_id, str) or not export_id.strip():
            raise ValueError("Missing required 'export_id' in export job input_data.")

        def _on_progress(pct: int, stage: str) -> None:
            try:
                context.report_progress(pct, stage=stage)
            except InvalidJobTransitionError:
                pass

        context.cancellation_token.raise_if_cancelled()
        artifact = self._export_service.render_export(
            export_id.strip(),
            cancellation_token=context.cancellation_token,
            job_id=context.job_id,
            on_progress=_on_progress,
        )
        # Publication committed atomically while job was running
        context.mark_output_published()

        try:
            context.report_progress(95, stage="finalizing")
        except InvalidJobTransitionError:
            pass

        return {
            "export_id": artifact.id,
            "relative_path": artifact.relative_path,
            "duration_seconds": artifact.duration_seconds,
            "file_size": artifact.file_size,
        }
