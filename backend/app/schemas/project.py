"""Pydantic schemas for Project CRUD operations."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TargetPlatform = Literal["youtube_shorts", "instagram_reels", "tiktok"]
SupportedAspectRatio = Literal["9:16", "16:9", "1:1", "4:5"]


class ProjectCreate(BaseModel):
    """Payload for creating a new Looma project."""

    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    target_platform: TargetPlatform = "youtube_shorts"
    aspect_ratio: SupportedAspectRatio = "9:16"

    @field_validator("name")
    @classmethod
    def _validate_non_empty_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Project name must not be empty or whitespace-only.")
        return stripped


class ProjectResponse(BaseModel):
    """Serialized project representation."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str | None
    target_platform: str
    aspect_ratio: str
    created_at: datetime
    updated_at: datetime
