"""Pydantic schemas for real-time WebSocket job events."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

JobEventType = Literal[
    "job.created",
    "job.started",
    "job.progress",
    "job.cancellation_requested",
    "job.completed",
    "job.failed",
    "job.cancelled",
]


class JobEvent(BaseModel):
    """Structured job lifecycle/progress event broadcast over WebSockets.

    Deliberately excludes input_data and any secrets/tokens.
    """

    type: JobEventType
    job_id: str
    project_id: str
    status: str
    stage: str | None = None
    progress: int = Field(..., ge=0, le=100)
    timestamp: datetime
