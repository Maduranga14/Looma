"""Persistent job lifecycle management service.

Concurrency model:
    State transitions and progress updates use atomic conditional SQL
    ``UPDATE ... RETURNING`` statements with ``populate_existing=True`` rather
    than read-then-write ORM mutations or post-commit reloads. Each statement
    acquires a SQLite write lock directly without a ``DEFERRED`` read-to-write
    lock upgrade, and constructs the immutable ``JobEvent`` snapshot from the
    returned row before committing.
"""

import logging
from datetime import UTC, datetime
from typing import Any, NoReturn

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.models.export_artifact import ExportArtifact, ExportStatus
from app.models.job import Job, JobStatus
from app.models.project import Project
from app.schemas.events import JobEvent, JobEventType

logger = logging.getLogger(__name__)


class JobDomainError(Exception):
    """Base exception for job domain errors."""


class ProjectNotFoundError(JobDomainError):
    """Raised when the referenced project does not exist."""


class JobNotFoundError(JobDomainError):
    """Raised when the referenced job does not exist."""


class InvalidJobTransitionError(JobDomainError):
    """Raised when a requested job state transition is not permitted."""


class InvalidJobProgressError(JobDomainError):
    """Raised when a progress update is out of bounds or decreases."""


class DuplicateActiveJobError(JobDomainError):
    """Raised when an active media job already exists for the target asset and type."""


VALID_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.QUEUED: frozenset({JobStatus.RUNNING, JobStatus.CANCELLED}),
    JobStatus.RUNNING: frozenset({JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLING}),
    JobStatus.CANCELLING: frozenset({JobStatus.CANCELLED, JobStatus.COMPLETED}),
    JobStatus.COMPLETED: frozenset(),
    JobStatus.FAILED: frozenset(),
    JobStatus.CANCELLED: frozenset(),
}

TERMINAL_STATES: frozenset[JobStatus] = frozenset(
    {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED}
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _build_event(event_type: JobEventType, job: Job) -> JobEvent:
    return JobEvent(
        type=event_type,
        job_id=job.id,
        project_id=job.project_id,
        status=job.status,
        stage=job.current_stage,
        progress=job.progress,
        timestamp=_utc_now(),
    )


def _is_foreign_key_error(exc: IntegrityError) -> bool:
    message = str(exc.orig).lower() if exc.orig is not None else str(exc).lower()
    return "foreign key constraint failed" in message


def _is_duplicate_active_job_error(exc: IntegrityError) -> bool:
    message = str(exc.orig).lower() if exc.orig is not None else str(exc).lower()
    return (
        "unique constraint failed" in message
        and ("uq_jobs_active_asset_job_type" in message or "jobs.target_asset_id" in message)
    )


def _extract_target_asset_id(job_type: str, input_data: dict[str, Any]) -> str | None:
    if job_type not in {"media_probe", "thumbnail_generation"}:
        return None
    asset_id = input_data.get("asset_id")
    if isinstance(asset_id, str) and asset_id.strip():
        return asset_id.strip()
    return None


class JobService:
    """Manages persistent job creation, atomic state transitions, and recovery."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def _get_job_or_raise(self, db: Session, job_id: str) -> Job:
        job = db.get(Job, job_id)
        if job is None:
            raise JobNotFoundError(f"Job '{job_id}' not found.")
        return job

    def _raise_transition_conflict(self, db: Session, job_id: str, target: JobStatus) -> NoReturn:
        job = self._get_job_or_raise(db, job_id)
        raise InvalidJobTransitionError(
            f"Cannot transition job from '{job.status}' to '{target.value}'."
        )

    def create_job(
        self,
        project_id: str,
        job_type: str,
        input_data: dict[str, Any] | None = None,
    ) -> tuple[Job, JobEvent]:
        """Create a new queued job for an existing project."""
        with self._session_factory() as db:
            try:
                if db.get(Project, project_id) is None:
                    raise ProjectNotFoundError(f"Project '{project_id}' not found.")

                payload_data = input_data if input_data is not None else {}
                target_asset_id = _extract_target_asset_id(job_type, payload_data)

                job = Job(
                    project_id=project_id,
                    job_type=job_type,
                    target_asset_id=target_asset_id,
                    status=JobStatus.QUEUED.value,
                    progress=0,
                    input_data=payload_data,
                )
                db.add(job)
                db.flush()
                event = _build_event("job.created", job)
                db.commit()
                return job, event
            except IntegrityError as exc:
                db.rollback()
                if _is_duplicate_active_job_error(exc):
                    raise DuplicateActiveJobError(
                        f"An active '{job_type}' job already exists for this media asset."
                    ) from exc
                if _is_foreign_key_error(exc):
                    raise ProjectNotFoundError(f"Project '{project_id}' not found.") from exc
                raise
            except Exception:
                db.rollback()
                raise

    def get_job(self, job_id: str, project_id: str | None = None) -> Job:
        """Retrieve a job by ID, optionally verifying it belongs to project_id."""
        with self._session_factory() as db:
            job = self._get_job_or_raise(db, job_id)
            if project_id is not None and job.project_id != project_id:
                raise JobNotFoundError(f"Job '{job_id}' not found in project '{project_id}'.")
            return job

    def list_project_jobs(
        self,
        project_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Job], int]:
        """List paginated jobs for an existing project ordered newest first."""
        with self._session_factory() as db:
            if db.get(Project, project_id) is None:
                raise ProjectNotFoundError(f"Project '{project_id}' not found.")

            total_stmt = select(func.count()).select_from(Job).where(Job.project_id == project_id)
            total = int(db.scalar(total_stmt) or 0)

            stmt = (
                select(Job)
                .where(Job.project_id == project_id)
                .order_by(Job.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
            items = list(db.scalars(stmt).all())
            return items, total

    def list_queued_jobs(self, limit: int = 20) -> list[Job]:
        """Return oldest queued jobs up to limit for dispatching."""
        with self._session_factory() as db:
            stmt = (
                select(Job)
                .where(Job.status == JobStatus.QUEUED.value)
                .order_by(Job.created_at.asc())
                .limit(limit)
            )
            return list(db.scalars(stmt).all())

    def start_job(self, job_id: str, stage: str | None = None) -> tuple[Job, JobEvent]:
        """Atomically transition a queued job to running."""
        now = _utc_now()
        values: dict[str, Any] = {
            "status": JobStatus.RUNNING.value,
            "started_at": now,
            "updated_at": now,
        }
        if stage is not None:
            values["current_stage"] = stage

        with self._session_factory() as db:
            try:
                stmt = (
                    update(Job)
                    .where(Job.id == job_id, Job.status == JobStatus.QUEUED.value)
                    .values(**values)
                    .returning(Job)
                    .execution_options(populate_existing=True)
                )
                job = db.execute(stmt).scalar_one_or_none()
                if job is None:
                    db.rollback()
                    self._raise_transition_conflict(db, job_id, JobStatus.RUNNING)

                event = _build_event("job.started", job)
                db.commit()
                return job, event
            except Exception:
                db.rollback()
                raise

    def update_progress(
        self,
        job_id: str,
        progress: int,
        stage: str | None = None,
    ) -> tuple[Job, JobEvent]:
        """Atomically update progress (0-100, non-decreasing) for a running job."""
        if not 0 <= progress <= 100:
            raise InvalidJobProgressError("Progress must be between 0 and 100.")

        now = _utc_now()
        values: dict[str, Any] = {"progress": progress, "updated_at": now}
        if stage is not None:
            values["current_stage"] = stage

        with self._session_factory() as db:
            try:
                stmt = (
                    update(Job)
                    .where(
                        Job.id == job_id,
                        Job.status == JobStatus.RUNNING.value,
                        Job.progress <= progress,
                    )
                    .values(**values)
                    .returning(Job)
                    .execution_options(populate_existing=True)
                )
                job = db.execute(stmt).scalar_one_or_none()
                if job is None:
                    db.rollback()
                    existing = self._get_job_or_raise(db, job_id)
                    current = JobStatus(existing.status)
                    if current != JobStatus.RUNNING:
                        raise InvalidJobTransitionError(
                            f"Cannot update progress while job is in '{current.value}' state."
                        )
                    raise InvalidJobProgressError(
                        f"Progress cannot decrease from {existing.progress} to {progress}."
                    )

                event = _build_event("job.progress", job)
                db.commit()
                return job, event
            except Exception:
                db.rollback()
                raise

    def update_stage(self, job_id: str, stage: str) -> tuple[Job, JobEvent]:
        """Atomically update the current stage of a running job."""
        now = _utc_now()
        with self._session_factory() as db:
            try:
                stmt = (
                    update(Job)
                    .where(Job.id == job_id, Job.status == JobStatus.RUNNING.value)
                    .values(current_stage=stage, updated_at=now)
                    .returning(Job)
                    .execution_options(populate_existing=True)
                )
                job = db.execute(stmt).scalar_one_or_none()
                if job is None:
                    db.rollback()
                    existing = self._get_job_or_raise(db, job_id)
                    raise InvalidJobTransitionError(
                        f"Cannot update stage while job is in '{existing.status}' state."
                    )

                event = _build_event("job.progress", job)
                db.commit()
                return job, event
            except Exception:
                db.rollback()
                raise

    def complete_job(
        self,
        job_id: str,
        result_data: dict[str, Any] | None = None,
    ) -> tuple[Job, JobEvent]:
        """Atomically mark a running or cancelling job as completed."""
        now = _utc_now()
        allowed_from = [JobStatus.RUNNING.value, JobStatus.CANCELLING.value]
        with self._session_factory() as db:
            try:
                stmt = (
                    update(Job)
                    .where(Job.id == job_id, Job.status.in_(allowed_from))
                    .values(
                        status=JobStatus.COMPLETED.value,
                        progress=100,
                        result_data=result_data,
                        completed_at=now,
                        updated_at=now,
                    )
                    .returning(Job)
                    .execution_options(populate_existing=True)
                )
                job = db.execute(stmt).scalar_one_or_none()
                if job is None:
                    db.rollback()
                    self._raise_transition_conflict(db, job_id, JobStatus.COMPLETED)

                event = _build_event("job.completed", job)
                db.commit()
                return job, event
            except Exception:
                db.rollback()
                raise

    def fail_job(
        self,
        job_id: str,
        error_code: str,
        error_message: str,
    ) -> tuple[Job, JobEvent]:
        """Atomically mark a running job as failed with diagnostic error details."""
        now = _utc_now()
        with self._session_factory() as db:
            try:
                stmt = (
                    update(Job)
                    .where(Job.id == job_id, Job.status == JobStatus.RUNNING.value)
                    .values(
                        status=JobStatus.FAILED.value,
                        error_code=error_code,
                        error_message=error_message,
                        completed_at=now,
                        updated_at=now,
                    )
                    .returning(Job)
                    .execution_options(populate_existing=True)
                )
                job = db.execute(stmt).scalar_one_or_none()
                if job is None:
                    db.rollback()
                    self._raise_transition_conflict(db, job_id, JobStatus.FAILED)

                event = _build_event("job.failed", job)
                db.commit()
                return job, event
            except Exception:
                db.rollback()
                raise

    def request_cancellation(self, job_id: str) -> tuple[Job, JobEvent]:
        """Atomically cancel a queued job or transition a running job to cancelling."""
        now = _utc_now()
        with self._session_factory() as db:
            try:
                # Attempt queued -> cancelled first
                queued_stmt = (
                    update(Job)
                    .where(Job.id == job_id, Job.status == JobStatus.QUEUED.value)
                    .values(
                        status=JobStatus.CANCELLED.value,
                        completed_at=now,
                        updated_at=now,
                    )
                    .returning(Job)
                    .execution_options(populate_existing=True)
                )
                job = db.execute(queued_stmt).scalar_one_or_none()
                if job is not None:
                    if job.job_type == "export":
                        db.execute(
                            update(ExportArtifact)
                            .where(
                                ExportArtifact.job_id == job.id,
                                ExportArtifact.status == ExportStatus.PENDING.value,
                            )
                            .values(
                                status=ExportStatus.CANCELLED.value,
                                error_code="EXPORT_CANCELLED",
                                error_message="Queued export job was cancelled.",
                            )
                        )
                    event = _build_event("job.cancelled", job)
                    db.commit()
                    return job, event

                # Attempt running -> cancelling next
                running_stmt = (
                    update(Job)
                    .where(Job.id == job_id, Job.status == JobStatus.RUNNING.value)
                    .values(
                        status=JobStatus.CANCELLING.value,
                        updated_at=now,
                    )
                    .returning(Job)
                    .execution_options(populate_existing=True)
                )
                job = db.execute(running_stmt).scalar_one_or_none()
                if job is not None:
                    event = _build_event("job.cancellation_requested", job)
                    db.commit()
                    return job, event

                db.rollback()
                existing = self._get_job_or_raise(db, job_id)
                raise InvalidJobTransitionError(
                    f"Cannot request cancellation when job is in '{existing.status}' state."
                )
            except Exception:
                db.rollback()
                raise

    def finalize_cancellation(self, job_id: str) -> tuple[Job, JobEvent]:
        """Atomically transition a cancelling job to cancelled."""
        now = _utc_now()
        with self._session_factory() as db:
            try:
                stmt = (
                    update(Job)
                    .where(Job.id == job_id, Job.status == JobStatus.CANCELLING.value)
                    .values(
                        status=JobStatus.CANCELLED.value,
                        completed_at=now,
                        updated_at=now,
                    )
                    .returning(Job)
                    .execution_options(populate_existing=True)
                )
                job = db.execute(stmt).scalar_one_or_none()
                if job is None:
                    db.rollback()
                    self._raise_transition_conflict(db, job_id, JobStatus.CANCELLED)

                event = _build_event("job.cancelled", job)
                db.commit()
                return job, event
            except Exception:
                db.rollback()
                raise

    def recover_interrupted_jobs(self) -> list[str]:
        """Mark jobs left in running or cancelling states from a prior session as failed.

        Queued jobs remain queued. Idempotent across repeated calls.
        """
        with self._session_factory() as db:
            try:
                stmt = select(Job).where(
                    Job.status.in_([JobStatus.RUNNING.value, JobStatus.CANCELLING.value])
                )
                interrupted = list(db.scalars(stmt).all())
                if not interrupted:
                    return []

                now = _utc_now()
                recovered_ids: list[str] = []
                for job in interrupted:
                    previous_status = job.status
                    job.status = JobStatus.FAILED.value
                    job.error_code = "INTERRUPTED_BY_SHUTDOWN"
                    job.error_message = (
                        f"Job was interrupted while in '{previous_status}' state "
                        "and marked failed during startup recovery."
                    )
                    job.completed_at = now
                    recovered_ids.append(job.id)

                db.commit()
                logger.warning(
                    "Recovered %d interrupted job(s) on startup.", len(recovered_ids)
                )
                return recovered_ids
            except Exception:
                db.rollback()
                raise
