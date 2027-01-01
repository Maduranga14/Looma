"""Health and local capability response schemas."""

from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Liveness, database connectivity, and schema readiness status."""

    status: Literal["ok", "degraded"]
    app_name: str
    version: str
    database: Literal["ok", "error"]
    schema_status: Literal["ready", "uninitialized"]


class CapabilitiesResponse(BaseModel):
    """Local environment and media processing capabilities."""

    platform: str
    python_version: str
    ffmpeg_available: bool
    ffprobe_available: bool
    ffmpeg_path: str | None = None
    ffprobe_path: str | None = None
