"""Restricted execution context passed to job workers."""

import asyncio
import logging
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from app.execution.cancellation import JobCancellationToken
from app.schemas.events import JobEvent
from app.services.job_service import JobService
from app.services.worker_protocol import JobEventPublisher

logger = logging.getLogger(__name__)


class JobExecutionContext:
    """Provides job metadata, cancellation access, and safe progress reporting.

    Deliberately does not expose SQLAlchemy sessions or session factories.
    """

    def __init__(
        self,
        *,
        job_id: str,
        project_id: str,
        job_type: str,
        input_data: Mapping[str, Any],
        cancellation_token: JobCancellationToken,
        job_service: JobService,
        event_publisher: JobEventPublisher | None = None,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        self._job_id = job_id
        self._project_id = project_id
        self._job_type = job_type
        self._input_data = deepcopy(dict(input_data))
        self._cancellation_token = cancellation_token
        self._job_service = job_service
        self._event_publisher = event_publisher
        self._loop = loop
        self._output_published = False

    @property
    def job_id(self) -> str:
        """Return the active job ID."""
        return self._job_id

    @property
    def project_id(self) -> str:
        """Return the owning project ID."""
        return self._project_id

    @property
    def job_type(self) -> str:
        """Return the job type."""
        return self._job_type

    @property
    def input_data(self) -> dict[str, Any]:
        """Return a defensive copy of the job input data."""
        return deepcopy(self._input_data)

    @property
    def cancellation_token(self) -> JobCancellationToken:
        """Return the cooperative cancellation token for this execution."""
        return self._cancellation_token

    @property
    def is_cancelled(self) -> bool:
        """Return True if cancellation was requested."""
        return self._cancellation_token.is_cancelled

    @property
    def output_published(self) -> bool:
        """Return True if the worker atomically committed its output before any cancel."""
        return self._output_published

    def mark_output_published(self) -> None:
        """Record that the worker atomically published its output."""
        self._output_published = True

    def _schedule_publish(self, event: JobEvent) -> None:
        if self._event_publisher is None or self._loop is None or self._loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(self._event_publisher.publish(event), self._loop)
        except Exception:
            logger.debug("Failed to schedule WebSocket event for job_id=%s", self._job_id)

    def report_progress(self, progress: int, stage: str | None = None) -> None:
        """Synchronously persist progress (0-100) and schedule best-effort notification."""
        _, event = self._job_service.update_progress(
            self._job_id, progress=progress, stage=stage
        )
        self._schedule_publish(event)

    def report_stage(self, stage: str) -> None:
        """Synchronously persist stage update and schedule best-effort notification."""
        _, event = self._job_service.update_stage(self._job_id, stage=stage)
        self._schedule_publish(event)

    async def areport_progress(self, progress: int, stage: str | None = None) -> None:
        """Persist progress (0-100) and publish best-effort notification from async workers."""
        _, event = self._job_service.update_progress(
            self._job_id, progress=progress, stage=stage
        )
        if self._event_publisher is not None:
            await self._event_publisher.publish(event)

    async def areport_stage(self, stage: str) -> None:
        """Persist stage update and publish best-effort notification from async workers."""
        _, event = self._job_service.update_stage(self._job_id, stage=stage)
        if self._event_publisher is not None:
            await self._event_publisher.publish(event)
