"""Pydantic schemas for Job creation, responses, and pagination."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

JobType = Literal[
    "transcode",
    "reframe",
    "transcribe",
    "caption",
    "export",
    "media_probe",
    "thumbnail_generation",
]


class JobCreate(BaseModel):
    """Payload for submitting a new job under a project."""

    job_type: JobType
    input_data: dict[str, Any] = Field(default_factory=dict)


class JobResponse(BaseModel):
    """Serialized job representation."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    job_type: str
    status: str
    current_stage: str | None
    progress: int
    input_data: dict[str, Any]
    result_data: dict[str, Any] | None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    updated_at: datetime


class JobListResponse(BaseModel):
    """Paginated list of jobs for a project."""

    items: list[JobResponse]
    total: int
    limit: int
    offset: int
