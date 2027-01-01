"""Local system and media tool capability detection."""

import platform
import sys

from app.media.tools import resolve_executable
from app.schemas.health import CapabilitiesResponse


def get_capabilities(
    configured_ffmpeg: str | None = None,
    configured_ffprobe: str | None = None,
) -> CapabilitiesResponse:
    """Detect available local media tooling without assuming GPU hardware."""
    ffmpeg_path = resolve_executable(configured_ffmpeg, "ffmpeg")
    ffprobe_path = resolve_executable(configured_ffprobe, "ffprobe")
    return CapabilitiesResponse(
        platform=platform.system(),
        python_version=sys.version.split()[0],
        ffmpeg_available=ffmpeg_path is not None,
        ffprobe_available=ffprobe_path is not None,
        ffmpeg_path=ffmpeg_path,
        ffprobe_path=ffprobe_path,
    )
