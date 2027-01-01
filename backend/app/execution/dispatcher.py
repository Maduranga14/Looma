"""Job discovery and atomic claiming dispatcher."""

import logging

from app.execution.registry import RegisteredWorker, WorkerRegistry
from app.models.job import Job
from app.schemas.events import JobEvent
from app.services.job_service import (
    InvalidJobTransitionError,
    JobNotFoundError,
    JobService,
)

logger = logging.getLogger(__name__)


class JobDispatcher:
    """Discovers queued jobs and atomically claims them via JobService.

    Single-process ownership note:
        Active job tracking and claiming assume a single backend process owns
        job execution. Multi-process worker coordination is not implemented in
        this phase.
    """

    def __init__(
        self,
        *,
        job_service: JobService,
        worker_registry: WorkerRegistry,
    ) -> None:
        self._job_service = job_service
        self._worker_registry = worker_registry

    def discover_and_claim(
        self,
        *,
        max_claims: int,
        active_job_ids: set[str],
    ) -> tuple[list[tuple[Job, RegisteredWorker, JobEvent]], list[JobEvent]]:
        """Discover queued jobs, fail unsupported types, and atomically claim up to max_claims.

        Performs no async yields so JobExecutionManager can register active
        tokens before any started events are published.
        """
        if max_claims <= 0:
            return [], []

        queued_jobs = self._job_service.list_queued_jobs(limit=max(max_claims * 2, 10))
        claimed: list[tuple[Job, RegisteredWorker, JobEvent]] = []
        pending_events: list[JobEvent] = []

        for candidate in queued_jobs:
            if len(claimed) >= max_claims:
                break
            if candidate.id in active_job_ids:
                continue

            logger.debug(
                "Job discovered job_id=%s job_type=%s", candidate.id, candidate.job_type
            )
            worker = self._worker_registry.get(candidate.job_type)

            try:
                started_job, started_event = self._job_service.start_job(candidate.id)
            except (InvalidJobTransitionError, JobNotFoundError):
                # Another caller claimed or cancelled the job first; never execute worker.
                continue

            if worker is None:
                logger.warning(
                    "Unsupported job_type=%s for job_id=%s; marking failed.",
                    candidate.job_type,
                    candidate.id,
                )
                pending_events.append(started_event)
                try:
                    _, failed_event = self._job_service.fail_job(
                        candidate.id,
                        error_code="UNSUPPORTED_JOB_TYPE",
                        error_message=(
                            f"No worker registered for job type '{candidate.job_type}'."
                        ),
                    )
                    pending_events.append(failed_event)
                except (InvalidJobTransitionError, JobNotFoundError):
                    pass
                continue

            logger.info(
                "Job claimed job_id=%s job_type=%s worker=%s",
                started_job.id,
                started_job.job_type,
                type(worker).__name__,
            )
            claimed.append((started_job, worker, started_event))

        return claimed, pending_events
