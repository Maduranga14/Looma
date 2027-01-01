"""Worker protocols and type-keyed WorkerRegistry."""

from typing import Any, Protocol, runtime_checkable

from app.execution.context import JobExecutionContext


@runtime_checkable
class AsyncJobWorker(Protocol):
    """Asynchronous job worker executed on the asyncio orchestration loop."""

    async def execute(self, context: JobExecutionContext) -> dict[str, Any] | None:
        """Execute the job asynchronously and return optional result data."""
        ...


@runtime_checkable
class SyncJobWorker(Protocol):
    """Synchronous/blocking job worker executed in a dedicated worker executor."""

    def execute_sync(self, context: JobExecutionContext) -> dict[str, Any] | None:
        """Execute the blocking job and return optional result data."""
        ...


RegisteredWorker = AsyncJobWorker | SyncJobWorker


class WorkerRegistry:
    """Maps supported job_type identifiers to registered worker implementations."""

    def __init__(self) -> None:
        self._workers: dict[str, RegisteredWorker] = {}

    def register(
        self,
        job_type: str,
        worker: RegisteredWorker,
        *,
        overwrite: bool = False,
    ) -> None:
        """Register a worker for job_type, rejecting duplicates unless overwrite=True."""
        if not job_type or not job_type.strip():
            raise ValueError("job_type must be a non-empty string.")
        if job_type in self._workers and not overwrite:
            raise ValueError(f"Worker already registered for job_type '{job_type}'.")
        self._workers[job_type] = worker

    def get(self, job_type: str) -> RegisteredWorker | None:
        """Return the registered worker for job_type, or None if unsupported."""
        return self._workers.get(job_type)

    def is_supported(self, job_type: str) -> bool:
        """Return True if a worker is registered for job_type."""
        return job_type in self._workers

    def supported_types(self) -> list[str]:
        """Return a sorted list of registered job types."""
        return sorted(self._workers.keys())
