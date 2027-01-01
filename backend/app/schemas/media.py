"""Pydantic schemas for MediaAsset import and API responses."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class MediaImportRequest(BaseModel):
    """Payload for importing a local media file into a project."""

    source_path: str = Field(..., min_length=1, max_length=1024)


class MediaAssetResponse(BaseModel):
    """Serialized media asset metadata (never exposes absolute server paths)."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    original_filename: str
    stored_filename: str
    relative_path: str
    thumbnail_relative_path: str | None
    mime_type: str | None
    file_size: int
    duration_seconds: float | None
    width: int | None
    height: int | None
    frame_rate: float | None
    video_codec: str | None
    audio_codec: str | None
    has_video: bool
    has_audio: bool
    status: str
    error_code: str | None
    error_message: str | None
    metadata_json: dict[str, Any]
    imported_at: datetime
    last_probed_at: datetime | None
    updated_at: datetime


class MediaAssetListResponse(BaseModel):
    """Paginated list of media assets for a project."""

    items: list[MediaAssetResponse]
    total: int
    limit: int
    offset: int
