"""FFprobe-based media inspection and metadata persistence."""

import json
import logging
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.execution.cancellation import JobCancellationToken, JobCancelledError
from app.media.import_service import MediaImportService
from app.media.tools import MediaToolError, MediaToolRunner
from app.models.media_asset import MediaAsset, MediaStatus

logger = logging.getLogger(__name__)


class MediaProbeError(Exception):
    """Raised when FFprobe output is invalid or media cannot be probed."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message


@dataclass(frozen=True)
class ProbeResult:
    """Validated technical metadata extracted from FFprobe."""

    duration_seconds: float | None
    width: int | None
    height: int | None
    frame_rate: float | None
    video_codec: str | None
    audio_codec: str | None
    has_video: bool
    has_audio: bool
    metadata_json: dict[str, Any]


def _parse_positive_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed < 0.0:
        return None
    return parsed


def _parse_positive_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _parse_frame_rate(raw_rate: Any) -> float | None:
    if not isinstance(raw_rate, str) or not raw_rate.strip():
        return None
    text = raw_rate.strip()
    if "/" in text:
        parts = text.split("/", 1)
        try:
            num = float(parts[0])
            den = float(parts[1])
        except ValueError:
            return None
        if den == 0.0 or not math.isfinite(num) or not math.isfinite(den):
            return None
        rate = num / den
    else:
        try:
            rate = float(text)
        except ValueError:
            return None
    if not math.isfinite(rate) or rate <= 0.0:
        return None
    return round(rate, 4)


def parse_ffprobe_output(raw_json: str) -> ProbeResult:
    """Parse and validate FFprobe JSON output safely."""
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise MediaProbeError("PROBE_INVALID_JSON", "FFprobe returned malformed JSON.") from exc

    if not isinstance(data, dict):
        raise MediaProbeError("PROBE_INVALID_JSON", "FFprobe output must be a JSON object.")

    streams = data.get("streams")
    if not isinstance(streams, list) or len(streams) == 0:
        raise MediaProbeError("PROBE_NO_STREAMS", "Media file contains no readable streams.")

    fmt = data.get("format")
    fmt_dict = fmt if isinstance(fmt, dict) else {}

    video_stream: dict[str, Any] | None = None
    audio_stream: dict[str, Any] | None = None
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        codec_type = stream.get("codec_type")
        if codec_type == "video" and video_stream is None:
            video_stream = stream
        elif codec_type == "audio" and audio_stream is None:
            audio_stream = stream

    has_video = video_stream is not None
    has_audio = audio_stream is not None
    if not has_video and not has_audio:
        raise MediaProbeError(
            "PROBE_UNSUPPORTED_STREAMS", "Media file contains neither video nor audio streams."
        )

    duration = _parse_positive_float(fmt_dict.get("duration"))
    if duration is None and video_stream is not None:
        duration = _parse_positive_float(video_stream.get("duration"))
    if duration is None and audio_stream is not None:
        duration = _parse_positive_float(audio_stream.get("duration"))

    width = _parse_positive_int(video_stream.get("width")) if video_stream else None
    height = _parse_positive_int(video_stream.get("height")) if video_stream else None

    frame_rate: float | None = None
    if video_stream is not None:
        frame_rate = _parse_frame_rate(video_stream.get("avg_frame_rate"))
        if frame_rate is None:
            frame_rate = _parse_frame_rate(video_stream.get("r_frame_rate"))

    video_codec = (
        str(video_stream["codec_name"])
        if video_stream and isinstance(video_stream.get("codec_name"), str)
        else None
    )
    audio_codec = (
        str(audio_stream["codec_name"])
        if audio_stream and isinstance(audio_stream.get("codec_name"), str)
        else None
    )

    sanitized_format = {
        "format_name": fmt_dict.get("format_name"),
        "bit_rate": _parse_positive_int(fmt_dict.get("bit_rate")),
        "stream_count": len(streams),
    }

    return ProbeResult(
        duration_seconds=duration,
        width=width,
        height=height,
        frame_rate=frame_rate,
        video_codec=video_codec,
        audio_codec=audio_codec,
        has_video=has_video,
        has_audio=has_audio,
        metadata_json={"format": sanitized_format},
    )


class MediaProbeService:
    """Orchestrates FFprobe inspection and persists validated MediaAsset metadata."""

    def __init__(
        self,
        *,
        import_service: MediaImportService,
        tool_runner: MediaToolRunner,
    ) -> None:
        self._import_service = import_service
        self._tool_runner = tool_runner

    def probe_asset(
        self,
        asset_id: str,
        *,
        cancellation_token: JobCancellationToken | None = None,
    ) -> MediaAsset:
        """Probe a MediaAsset with FFprobe and persist metadata or failure state."""
        asset = self._import_service.get_media_asset(asset_id)
        with self._import_service.track_asset_operation(asset_id, project_id=asset.project_id):
            asset = self._import_service.transition_status(asset_id, MediaStatus.PROBING)
            try:
                media_path = self._import_service.storage.resolve_managed_path(
                    asset.relative_path
                )
                if not media_path.is_file():
                    raise MediaProbeError(
                        "MEDIA_FILE_MISSING", "Managed media file is missing."
                    )

                ffprobe_exe = self._tool_runner.require_ffprobe()
                cmd_result = self._tool_runner.run(
                    ffprobe_exe,
                    [
                        "-v",
                        "quiet",
                        "-print_format",
                        "json",
                        "-show_format",
                        "-show_streams",
                        "-i",
                        str(media_path),
                    ],
                    cancellation_token=cancellation_token,
                )
                parsed = parse_ffprobe_output(cmd_result.stdout)
            except JobCancelledError:
                self._import_service.mark_probing_failed(
                    asset_id, "PROBE_CANCELLED", "Media probing was cancelled."
                )
                raise
            except MediaProbeError as exc:
                self._import_service.mark_probing_failed(asset_id, exc.error_code, exc.message)
                raise
            except MediaToolError as exc:
                self._import_service.mark_probing_failed(
                    asset_id, "PROBE_TOOL_ERROR", str(exc)
                )
                raise MediaProbeError("PROBE_TOOL_ERROR", str(exc)) from exc
            except Exception as exc:
                logger.exception("Unexpected error probing asset_id=%s", asset_id)
                self._import_service.mark_probing_failed(
                    asset_id,
                    "PROBE_UNEXPECTED_ERROR",
                    "Unexpected error while probing media.",
                )
                raise MediaProbeError(
                    "PROBE_UNEXPECTED_ERROR", "Unexpected error while probing media."
                ) from exc

            return self._import_service.transition_status(
                asset_id,
                MediaStatus.READY,
                values={
                    "duration_seconds": parsed.duration_seconds,
                    "width": parsed.width,
                    "height": parsed.height,
                    "frame_rate": parsed.frame_rate,
                    "video_codec": parsed.video_codec,
                    "audio_codec": parsed.audio_codec,
                    "has_video": parsed.has_video,
                    "has_audio": parsed.has_audio,
                    "metadata_json": parsed.metadata_json,
                    "error_code": None,
                    "error_message": None,
                    "last_probed_at": datetime.now(UTC),
                },
            )
