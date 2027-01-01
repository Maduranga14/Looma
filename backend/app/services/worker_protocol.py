"""Worker execution boundary interfaces.

Defines abstract protocols for future managed worker processes (FFmpeg, AI, etc.)
without coupling the job service or API layer to any media or AI provider.
"""

from typing import Any, Protocol

from app.schemas.events import JobEvent


class JobEventPublisher(Protocol):
    """Publishes persisted job events to connected clients (or an IPC bridge)."""

    async def publish(self, event: JobEvent) -> None:
        """Publish a job lifecycle/progress event."""
        ...


class JobWorker(Protocol):
    """Contract for future managed worker processes executing queued jobs."""

    def execute_job(self, job_id: str, job_type: str, input_data: dict[str, Any]) -> None:
        """Execute a claimed job outside the API event loop."""
        ...

    def request_stop(self, job_id: str) -> None:
        """Signal an in-flight worker to cancel the specified job."""
        ...
