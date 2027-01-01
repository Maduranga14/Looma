"""Pydantic schemas for ExportArtifact creation and responses."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.job import JobResponse

ExportAspectRatio = Literal["9:16", "16:9", "1:1", "4:5"]
ExportScalingMode = Literal["crop", "pad"]


class ExportCreateRequest(BaseModel):
    """Payload for requesting a short-form video export."""

    source_asset_id: str = Field(..., min_length=1, max_length=36)
    aspect_ratio: ExportAspectRatio = "9:16"
    scaling_mode: ExportScalingMode = "crop"
    width: int | None = Field(default=None, ge=32, le=4096)
    height: int | None = Field(default=None, ge=32, le=4096)
    start_seconds: float = Field(default=0.0, ge=0.0)
    end_seconds: float | None = Field(default=None, gt=0.0)


class ExportArtifactResponse(BaseModel):
    """Serialized export artifact representation (never exposes absolute paths)."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    source_asset_id: str | None
    job_id: str | None
    relative_path: str | None
    format: str
    aspect_ratio: str
    scaling_mode: str
    width: int
    height: int
    start_seconds: float
    end_seconds: float | None
    duration_seconds: float | None
    file_size: int
    status: str
    error_code: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


class ExportCreateResponse(BaseModel):
    """Response returned when an export and its queued job are created."""

    export: ExportArtifactResponse
    job: JobResponse


class ExportListResponse(BaseModel):
    """Paginated list of export artifacts for a project."""

    items: list[ExportArtifactResponse]
    total: int
    limit: int
    offset: int
