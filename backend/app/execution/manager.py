"""Managed background job execution engine lifecycle and concurrency coordinator."""

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from app.execution.cancellation import JobCancellationToken, JobCancelledError
from app.execution.context import JobExecutionContext
from app.execution.dispatcher import JobDispatcher
from app.execution.registry import AsyncJobWorker, RegisteredWorker, SyncJobWorker, WorkerRegistry
from app.models.job import Job, JobStatus
from app.schemas.events import JobEvent
from app.services.job_service import (
    InvalidJobTransitionError,
    JobNotFoundError,
    JobService,
)
from app.services.worker_protocol import JobEventPublisher

logger = logging.getLogger(__name__)


@dataclass
class _ActiveExecution:
    task: asyncio.Task[None]
    token: JobCancellationToken


class JobExecutionManager:
    """Owns background job dispatching, bounded concurrency, and graceful shutdown.

    Single-process ownership note:
        Concurrency limits and active execution tracking apply to the current
        backend process only. Synchronous/blocking workers run inside a dedicated
        ``ThreadPoolExecutor``; cancelling an asyncio wrapper task does not
        terminate an OS thread, so ``_draining_sync_jobs`` retains ownership
        until the synchronous worker actually returns.
    """

    def __init__(
        self,
        *,
        job_service: JobService,
        worker_registry: WorkerRegistry,
        event_publisher: JobEventPublisher | None = None,
        max_concurrency: int = 1,
        poll_interval_seconds: float = 0.5,
        shutdown_timeout_seconds: float = 5.0,
    ) -> None:
        self._job_service = job_service
        self._worker_registry = worker_registry
        self._event_publisher = event_publisher
        self._max_concurrency = max_concurrency
        self._poll_interval_seconds = poll_interval_seconds
        self._shutdown_timeout_seconds = shutdown_timeout_seconds

        self._dispatcher = JobDispatcher(
            job_service=job_service,
            worker_registry=worker_registry,
        )
        self._active: dict[str, _ActiveExecution] = {}
        self._draining_sync_jobs: set[str] = set()
        self._executor: ThreadPoolExecutor | None = None
        self._dispatch_task: asyncio.Task[None] | None = None
        self._wake_event: asyncio.Event | None = None
        self._stop_requested = False
        self._running = False

    @property
    def is_running(self) -> bool:
        """Return True if the execution manager loop is active."""
        return self._running

    @property
    def active_job_ids(self) -> set[str]:
        """Return all job IDs currently executing or draining in this process."""
        return set(self._active.keys()) | set(self._draining_sync_jobs)

    @property
    def draining_sync_job_ids(self) -> set[str]:
        """Return job IDs whose synchronous worker threads are still running."""
        return set(self._draining_sync_jobs)

    async def start(self) -> None:
        """Initialize the dedicated worker executor and start the dispatch loop."""
        if self._running:
            return
        if self._draining_sync_jobs:
            raise RuntimeError(
                "Cannot start JobExecutionManager while synchronous worker threads "
                "from a previous run are still active."
            )
        self._stop_requested = False
        self._wake_event = asyncio.Event()
        self._executor = ThreadPoolExecutor(
            max_workers=self._max_concurrency,
            thread_name_prefix="looma-worker",
        )
        self._running = True
        self._dispatch_task = asyncio.create_task(
            self._dispatch_loop(),
            name="looma-job-dispatcher",
        )
        logger.info(
            "JobExecutionManager started (max_concurrency=%d, poll_interval=%.2fs)",
            self._max_concurrency,
            self._poll_interval_seconds,
        )
        self.notify_new_job()

    def notify_new_job(self) -> None:
        """Wake the dispatcher immediately when a new job is queued."""
        if self._wake_event is not None and not self._stop_requested:
            self._wake_event.set()

    def notify_cancellation(self, job_id: str) -> bool:
        """Signal cooperative cancellation to an active worker if running in-process."""
        active = self._active.get(job_id)
        if active is None:
            return False
        logger.info("Cancellation requested for active job_id=%s", job_id)
        active.token.cancel()
        return True

    async def stop(self) -> None:
        """Stop dispatching, request persistent cancellation, and await graceful shutdown."""
        if not self._running:
            return

        logger.info("JobExecutionManager stopping (active_jobs=%d)", len(self._active))
        self._stop_requested = True
        if self._wake_event is not None:
            self._wake_event.set()

        if self._dispatch_task is not None:
            try:
                await asyncio.wait_for(self._dispatch_task, timeout=2.0)
            except TimeoutError:
                self._dispatch_task.cancel()
                await asyncio.gather(self._dispatch_task, return_exceptions=True)
            self._dispatch_task = None

        # Transition active jobs to cancelling in SQLite and signal cooperative tokens
        shutdown_events: list[JobEvent] = []
        for job_id, active in list(self._active.items()):
            logger.info("Signalling cooperative shutdown to job_id=%s", job_id)
            try:
                _, cancel_event = self._job_service.request_cancellation(job_id)
                shutdown_events.append(cancel_event)
            except (InvalidJobTransitionError, JobNotFoundError):
                pass
            active.token.cancel()

        for evt in shutdown_events:
            await self._publish_event(evt)

        active_tasks = [entry.task for entry in self._active.values()]
        if active_tasks:
            done, pending = await asyncio.wait(
                active_tasks,
                timeout=self._shutdown_timeout_seconds,
            )
            if pending:
                logger.warning(
                    "Unexpected shutdown timeout: %d active job(s) did not finish within %.2fs; "
                    "leaving persisted state for startup recovery.",
                    len(pending),
                    self._shutdown_timeout_seconds,
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            else:
                logger.info("Graceful shutdown completed for %d active job(s).", len(done))

        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

        self._running = False
        logger.info(
            "JobExecutionManager stopped (draining_sync_threads=%d).",
            len(self._draining_sync_jobs),
        )

    async def _publish_event(self, event: JobEvent) -> None:
        if self._event_publisher is not None:
            await self._event_publisher.publish(event)

    async def _dispatch_loop(self) -> None:
        while not self._stop_requested:
            if self._wake_event is not None:
                self._wake_event.clear()

            try:
                await self._dispatch_once()
            except Exception:
                logger.exception("Unhandled error in job dispatch loop.")

            if self._stop_requested or self._wake_event is None:
                break

            if self._wake_event.is_set():
                continue

            try:
                await asyncio.wait_for(
                    self._wake_event.wait(),
                    timeout=self._poll_interval_seconds,
                )
            except TimeoutError:
                continue

    async def _dispatch_once(self) -> None:
        if self._stop_requested:
            return

        occupied_ids = self.active_job_ids
        available_slots = self._max_concurrency - len(occupied_ids)
        if available_slots <= 0:
            return

        claimed, pending_events = self._dispatcher.discover_and_claim(
            max_claims=available_slots,
            active_job_ids=occupied_ids,
        )

        # Register active executions and tokens synchronously BEFORE any await yields.
        events_to_publish: list[JobEvent] = list(pending_events)
        for job, worker, started_event in claimed:
            if job.id in self._active or job.id in self._draining_sync_jobs:
                continue
            token = JobCancellationToken()
            task = asyncio.create_task(
                self._run_job(job, worker, token),
                name=f"looma-job-{job.id}",
            )
            self._active[job.id] = _ActiveExecution(task=task, token=token)
            events_to_publish.append(started_event)

        for event in events_to_publish:
            await self._publish_event(event)

    async def _run_job(
        self,
        job: Job,
        worker: RegisteredWorker,
        token: JobCancellationToken,
    ) -> None:
        loop = asyncio.get_running_loop()
        context = JobExecutionContext(
            job_id=job.id,
            project_id=job.project_id,
            job_type=job.job_type,
            input_data=job.input_data,
            cancellation_token=token,
            job_service=self._job_service,
            event_publisher=self._event_publisher,
            loop=loop,
        )

        try:
            # Verify cancellation did not arrive between start_job() and _active registration.
            try:
                latest = self._job_service.get_job(job.id)
                if latest.status == JobStatus.CANCELLING.value:
                    token.cancel()
            except JobNotFoundError:
                return

            if token.is_cancelled:
                await self._finalize_cancelled(job.id)
                return

            logger.info("Job execution started job_id=%s job_type=%s", job.id, job.job_type)
            result_data = await self._invoke_worker(job.id, worker, context, loop)
            if token.is_cancelled and not context.output_published:
                await self._finalize_cancelled(job.id)
            else:
                await self._finalize_completed(job.id, result_data)
        except JobCancelledError:
            await self._finalize_cancelled(job.id)
        except asyncio.CancelledError:
            logger.warning("Job task cancelled during shutdown job_id=%s", job.id)
            raise
        except Exception:
            logger.exception("Worker exception for job_id=%s", job.id)
            await self._finalize_failed(job.id)
        finally:
            self._active.pop(job.id, None)
            if not self._stop_requested:
                self.notify_new_job()

    async def _invoke_worker(
        self,
        job_id: str,
        worker: RegisteredWorker,
        context: JobExecutionContext,
        loop: asyncio.AbstractEventLoop,
    ) -> dict[str, Any] | None:
        if isinstance(worker, AsyncJobWorker):
            return await worker.execute(context)
        if isinstance(worker, SyncJobWorker):
            if self._executor is None:
                raise RuntimeError("Worker executor is not initialized.")
            self._draining_sync_jobs.add(job_id)

            def _run_sync() -> dict[str, Any] | None:
                try:
                    return worker.execute_sync(context)
                finally:
                    self._draining_sync_jobs.discard(job_id)

            return await loop.run_in_executor(self._executor, _run_sync)
        raise TypeError(f"Unsupported worker interface: {type(worker).__name__}")

    async def _finalize_completed(
        self, job_id: str, result_data: dict[str, Any] | None
    ) -> None:
        try:
            _, event = self._job_service.complete_job(job_id, result_data=result_data)
            logger.info("Job completed job_id=%s", job_id)
            await self._publish_event(event)
        except (InvalidJobTransitionError, JobNotFoundError):
            logger.warning("Could not mark job_id=%s completed due to state conflict.", job_id)

    async def _finalize_cancelled(self, job_id: str) -> None:
        try:
            _, event = self._job_service.finalize_cancellation(job_id)
            logger.info("Job cancelled job_id=%s", job_id)
            await self._publish_event(event)
        except InvalidJobTransitionError:
            logger.debug("Job job_id=%s not in cancelling state during finalization.", job_id)
        except JobNotFoundError:
            pass

    async def _finalize_failed(self, job_id: str) -> None:
        try:
            _, event = self._job_service.fail_job(
                job_id,
                error_code="WORKER_EXECUTION_ERROR",
                error_message="Job execution failed due to an internal worker error.",
            )
            logger.info("Job failed job_id=%s", job_id)
            await self._publish_event(event)
        except (InvalidJobTransitionError, JobNotFoundError):
            logger.warning("Could not mark job_id=%s failed due to state conflict.", job_id)
