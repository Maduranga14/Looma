"""Media import, safe deletion, coordination, and startup reconciliation service."""

import logging
import mimetypes
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, NoReturn

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.execution.cancellation import JobCancelledError
from app.media.storage import (
    InvalidMediaPathError,
    LocalMediaStorage,
    sanitize_original_filename,
)
from app.models.export_artifact import ExportArtifact, ExportStatus
from app.models.job import Job, JobStatus
from app.models.media_asset import VALID_MEDIA_TRANSITIONS, MediaAsset, MediaStatus
from app.models.project import Project
from app.services.job_service import ProjectNotFoundError

logger = logging.getLogger(__name__)


class MediaAssetNotFoundError(Exception):
    """Raised when a MediaAsset does not exist or does not belong to the project."""


class InvalidMediaStateError(Exception):
    """Raised when a requested MediaAsset state transition is invalid."""


class MediaAssetInUseError(Exception):
    """Raised when a project or asset cannot be deleted due to active operations."""


def _is_foreign_key_error(exc: IntegrityError) -> bool:
    message = str(exc.orig).lower() if exc.orig is not None else str(exc).lower()
    return "foreign key constraint failed" in message


def _begin_immediate(db: Session) -> None:
    """Acquire a SQLite write lock before any SELECT/read in the transaction."""
    conn = db.connection()
    if conn.dialect.name == "sqlite":
        conn.exec_driver_sql("BEGIN IMMEDIATE")


class MediaImportService:
    """Handles local media import, retrieval, safe quarantine deletion, and recovery."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        storage: LocalMediaStorage,
        allowed_extensions: set[str],
    ) -> None:
        self._session_factory = session_factory
        self._storage = storage
        self._allowed_extensions = {ext.lower() for ext in allowed_extensions}
        self._coord_lock = threading.Lock()
        self._active_project_imports: dict[str, int] = {}
        self._active_asset_ops: dict[str, int] = {}
        self._active_project_ops: dict[str, int] = {}
        self._deleting_projects: set[str] = set()

    @property
    def storage(self) -> LocalMediaStorage:
        """Return the underlying LocalMediaStorage."""
        return self._storage

    @contextmanager
    def track_project_import(self, project_id: str) -> Iterator[None]:
        """Track an active import for project_id to coordinate with project deletion."""
        with self._coord_lock:
            if project_id in self._deleting_projects:
                raise ProjectNotFoundError(f"Project '{project_id}' is being deleted.")
            self._active_project_imports[project_id] = (
                self._active_project_imports.get(project_id, 0) + 1
            )
        try:
            yield
        finally:
            with self._coord_lock:
                count = self._active_project_imports.get(project_id, 1) - 1
                if count <= 0:
                    self._active_project_imports.pop(project_id, None)
                else:
                    self._active_project_imports[project_id] = count

    @contextmanager
    def track_asset_operation(
        self, asset_id: str, project_id: str | None = None
    ) -> Iterator[None]:
        """Track an active probe/thumbnail operation for asset_id and its project."""
        with self._coord_lock:
            if project_id is not None and project_id in self._deleting_projects:
                raise MediaAssetInUseError(
                    f"Project '{project_id}' is currently being deleted."
                )
            self._active_asset_ops[asset_id] = self._active_asset_ops.get(asset_id, 0) + 1
            if project_id is not None:
                self._active_project_ops[project_id] = (
                    self._active_project_ops.get(project_id, 0) + 1
                )
        try:
            yield
        finally:
            with self._coord_lock:
                count = self._active_asset_ops.get(asset_id, 1) - 1
                if count <= 0:
                    self._active_asset_ops.pop(asset_id, None)
                else:
                    self._active_asset_ops[asset_id] = count
                if project_id is not None:
                    p_count = self._active_project_ops.get(project_id, 1) - 1
                    if p_count <= 0:
                        self._active_project_ops.pop(project_id, None)
                    else:
                        self._active_project_ops[project_id] = p_count

    def _get_asset_or_raise(self, db: Session, asset_id: str) -> MediaAsset:
        asset = db.get(MediaAsset, asset_id)
        if asset is None:
            raise MediaAssetNotFoundError(f"MediaAsset '{asset_id}' not found.")
        return asset

    def _raise_state_conflict(self, db: Session, asset_id: str, target: MediaStatus) -> NoReturn:
        asset = self._get_asset_or_raise(db, asset_id)
        raise InvalidMediaStateError(
            f"Cannot transition media asset from '{asset.status}' to '{target.value}'."
        )

    def import_local_file(self, project_id: str, source_path_str: str) -> MediaAsset:
        """Validate, stream-copy, and persist a local media file into managed storage."""
        with self.track_project_import(project_id):
            with self._session_factory() as db:
                if db.get(Project, project_id) is None:
                    raise ProjectNotFoundError(f"Project '{project_id}' not found.")

            validated_source = self._storage.validate_source_file(
                source_path_str, self._allowed_extensions
            )
            original_filename = sanitize_original_filename(validated_source.name)
            mime_type, _ = mimetypes.guess_type(validated_source.name)

            stored_filename, relative_path, file_size = self._storage.stage_and_store_file(
                source_path=validated_source,
                project_id=project_id,
                extension=validated_source.suffix,
            )

            with self._session_factory() as db:
                try:
                    asset = MediaAsset(
                        project_id=project_id,
                        original_filename=original_filename,
                        stored_filename=stored_filename,
                        relative_path=relative_path,
                        mime_type=mime_type,
                        file_size=file_size,
                        status=MediaStatus.IMPORTED.value,
                    )
                    db.add(asset)
                    db.commit()
                    db.refresh(asset)
                    logger.info(
                        "Media imported asset_id=%s project_id=%s size=%d",
                        asset.id,
                        project_id,
                        file_size,
                    )
                    return asset
                except IntegrityError as exc:
                    db.rollback()
                    self._storage.delete_managed_file(relative_path)
                    if _is_foreign_key_error(exc):
                        raise ProjectNotFoundError(f"Project '{project_id}' not found.") from exc
                    raise
                except Exception:
                    db.rollback()
                    self._storage.delete_managed_file(relative_path)
                    raise

    def get_media_asset(self, asset_id: str, project_id: str | None = None) -> MediaAsset:
        """Retrieve a MediaAsset by ID, optionally scoped to project_id."""
        with self._session_factory() as db:
            asset = self._get_asset_or_raise(db, asset_id)
            if project_id is not None and asset.project_id != project_id:
                raise MediaAssetNotFoundError(
                    f"MediaAsset '{asset_id}' not found in project '{project_id}'."
                )
            return asset

    def list_project_media(
        self,
        project_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[MediaAsset], int]:
        """List paginated MediaAssets for an existing project."""
        with self._session_factory() as db:
            if db.get(Project, project_id) is None:
                raise ProjectNotFoundError(f"Project '{project_id}' not found.")

            total_stmt = (
                select(func.count())
                .select_from(MediaAsset)
                .where(MediaAsset.project_id == project_id)
            )
            total = int(db.scalar(total_stmt) or 0)

            stmt = (
                select(MediaAsset)
                .where(MediaAsset.project_id == project_id)
                .order_by(MediaAsset.imported_at.desc())
                .limit(limit)
                .offset(offset)
            )
            items = list(db.scalars(stmt).all())
            return items, total

    def delete_media_asset(self, asset_id: str) -> None:
        """Safely delete a MediaAsset using quarantine-then-commit-then-purge."""
        with self._coord_lock:
            if self._active_asset_ops.get(asset_id, 0) > 0:
                raise MediaAssetInUseError(
                    f"MediaAsset '{asset_id}' is currently being processed."
                )

        with self._session_factory() as db:
            asset = self._get_asset_or_raise(db, asset_id)
            active_jobs = db.scalar(
                select(func.count())
                .select_from(Job)
                .where(
                    Job.target_asset_id == asset_id,
                    Job.status.in_(
                        [
                            JobStatus.QUEUED.value,
                            JobStatus.RUNNING.value,
                            JobStatus.CANCELLING.value,
                        ]
                    ),
                )
            )
            if active_jobs and int(active_jobs) > 0:
                raise MediaAssetInUseError(
                    f"MediaAsset '{asset_id}' has active or queued jobs."
                )
            rel_path = asset.relative_path
            thumb_path = asset.thumbnail_relative_path
            proj_id = asset.project_id

        batch_dir = self._storage.quarantine_asset_files(
            asset_id=asset_id,
            project_id=proj_id,
            relative_paths=[rel_path, thumb_path],
        )

        with self._session_factory() as db:
            try:
                asset_to_delete = self._get_asset_or_raise(db, asset_id)
                db.delete(asset_to_delete)
                db.commit()
            except Exception:
                db.rollback()
                self._storage.restore_quarantine_batch(batch_dir)
                raise

        remaining = self._storage.purge_quarantine_batch(batch_dir)
        if remaining:
            logger.warning(
                "Media deleted in DB but %d quarantined file(s) deferred to reconciliation "
                "for asset_id=%s",
                len(remaining),
                asset_id,
            )
        logger.info("Media deleted asset_id=%s", asset_id)

    def delete_project_with_media(self, project_id: str) -> None:
        """Delete a Project in an immediate write transaction and clean up managed media."""
        with self._coord_lock:
            if (
                self._active_project_imports.get(project_id, 0) > 0
                or self._active_project_ops.get(project_id, 0) > 0
            ):
                raise MediaAssetInUseError(
                    f"Project '{project_id}' has an active media operation in progress."
                )
            self._deleting_projects.add(project_id)

        try:
            with self._session_factory() as db:
                try:
                    _begin_immediate(db)
                    project = db.get(Project, project_id)
                    if project is None:
                        raise ProjectNotFoundError(f"Project '{project_id}' not found.")

                    active_jobs = db.scalar(
                        select(func.count())
                        .select_from(Job)
                        .where(
                            Job.project_id == project_id,
                            or_(
                                Job.status.in_(
                                    [
                                        JobStatus.RUNNING.value,
                                        JobStatus.CANCELLING.value,
                                    ]
                                ),
                                (Job.status == JobStatus.QUEUED.value)
                                & (
                                    (Job.target_asset_id.is_not(None))
                                    | (Job.job_type == "export")
                                ),
                            ),
                        )
                    )
                    if active_jobs and int(active_jobs) > 0:
                        raise MediaAssetInUseError(
                            f"Project '{project_id}' has active or queued media jobs."
                        )

                    active_media = db.scalar(
                        select(func.count())
                        .select_from(MediaAsset)
                        .where(
                            MediaAsset.project_id == project_id,
                            MediaAsset.status.in_(
                                [
                                    MediaStatus.IMPORTING.value,
                                    MediaStatus.PROBING.value,
                                ]
                            ),
                        )
                    )
                    if active_media and int(active_media) > 0:
                        raise MediaAssetInUseError(
                            f"Project '{project_id}' has media assets currently processing."
                        )

                    active_exports = db.scalar(
                        select(func.count())
                        .select_from(ExportArtifact)
                        .where(
                            ExportArtifact.project_id == project_id,
                            ExportArtifact.status.in_(
                                [
                                    ExportStatus.PENDING.value,
                                    ExportStatus.RENDERING.value,
                                ]
                            ),
                        )
                    )
                    if active_exports and int(active_exports) > 0:
                        raise MediaAssetInUseError(
                            f"Project '{project_id}' has pending or rendering exports."
                        )

                    db.delete(project)
                    db.commit()
                except Exception:
                    db.rollback()
                    raise
        finally:
            with self._coord_lock:
                self._deleting_projects.discard(project_id)

        try:
            self._storage.delete_project_directories(project_id)
        except (OSError, InvalidMediaPathError):
            logger.warning(
                "Project %s deleted in DB; filesystem cleanup deferred to reconciliation.",
                project_id,
            )

    def transition_status(
        self,
        asset_id: str,
        target: MediaStatus,
        *,
        values: dict[str, Any] | None = None,
    ) -> MediaAsset:
        """Atomically transition MediaAsset status according to VALID_MEDIA_TRANSITIONS."""
        allowed_from = [
            src.value for src, targets in VALID_MEDIA_TRANSITIONS.items() if target in targets
        ]
        update_values: dict[str, Any] = {"status": target.value}
        if values:
            update_values.update(values)

        with self._session_factory() as db:
            try:
                stmt = (
                    update(MediaAsset)
                    .where(MediaAsset.id == asset_id, MediaAsset.status.in_(allowed_from))
                    .values(**update_values)
                    .returning(MediaAsset)
                    .execution_options(populate_existing=True)
                )
                asset = db.execute(stmt).scalar_one_or_none()
                if asset is None:
                    db.rollback()
                    self._raise_state_conflict(db, asset_id, target)
                db.commit()
                return asset
            except Exception:
                db.rollback()
                raise

    def set_thumbnail_path(
        self,
        asset_id: str,
        thumbnail_relative_path: str,
        *,
        job_id: str | None = None,
    ) -> str | None:
        """Atomically persist a new thumbnail path (if job_id is still running) and return old.

        Linearization point:
            When ``job_id`` is provided, ``BEGIN IMMEDIATE`` + conditional
            ``UPDATE ... WHERE EXISTS (SELECT 1 FROM jobs WHERE id = :job_id AND
            status = 'running')`` serializes publication against
            ``JobService.request_cancellation()``.
        """
        with self._session_factory() as db:
            try:
                _begin_immediate(db)
                existing = self._get_asset_or_raise(db, asset_id)
                old_thumb = existing.thumbnail_relative_path

                conditions = [MediaAsset.id == asset_id]
                if job_id is not None:
                    conditions.append(
                        exists().where(
                            Job.id == job_id,
                            Job.status == JobStatus.RUNNING.value,
                        )
                    )

                stmt = (
                    update(MediaAsset)
                    .where(*conditions)
                    .values(thumbnail_relative_path=thumbnail_relative_path)
                    .returning(MediaAsset)
                    .execution_options(populate_existing=True)
                )
                updated = db.execute(stmt).scalar_one_or_none()
                if updated is None:
                    db.rollback()
                    if job_id is not None:
                        raise JobCancelledError(
                            "Thumbnail publication rejected because job is no longer running."
                        )
                    raise MediaAssetNotFoundError(f"MediaAsset '{asset_id}' not found.")
                db.commit()
                return old_thumb
            except Exception:
                db.rollback()
                raise

    def mark_probing_failed(
        self, asset_id: str, error_code: str, error_message: str
    ) -> MediaAsset:
        """Transition a probing/imported asset to failed with safe diagnostics."""
        allowed = [
            MediaStatus.IMPORTING.value,
            MediaStatus.IMPORTED.value,
            MediaStatus.PROBING.value,
        ]
        with self._session_factory() as db:
            try:
                stmt = (
                    update(MediaAsset)
                    .where(MediaAsset.id == asset_id, MediaAsset.status.in_(allowed))
                    .values(
                        status=MediaStatus.FAILED.value,
                        error_code=error_code,
                        error_message=error_message,
                    )
                    .returning(MediaAsset)
                    .execution_options(populate_existing=True)
                )
                asset = db.execute(stmt).scalar_one_or_none()
                if asset is None:
                    db.rollback()
                    self._raise_state_conflict(db, asset_id, MediaStatus.FAILED)
                db.commit()
                return asset
            except Exception:
                db.rollback()
                raise

    def recover_interrupted_media(self) -> list[str]:
        """Atomically mark MediaAssets stuck in importing or probing as failed."""
        interrupted_states = [MediaStatus.IMPORTING.value, MediaStatus.PROBING.value]
        with self._session_factory() as db:
            try:
                stmt = (
                    update(MediaAsset)
                    .where(MediaAsset.status.in_(interrupted_states))
                    .values(
                        status=MediaStatus.FAILED.value,
                        error_code="INTERRUPTED_BY_SHUTDOWN",
                        error_message=(
                            "Media operation was interrupted by shutdown and marked failed "
                            "during startup recovery."
                        ),
                    )
                    .returning(MediaAsset.id)
                )
                recovered_ids = list(db.scalars(stmt).all())
                db.commit()
                if recovered_ids:
                    logger.warning(
                        "Recovered %d interrupted media asset(s) on startup.",
                        len(recovered_ids),
                    )
                return recovered_ids
            except Exception:
                db.rollback()
                raise

    def reconcile_storage_on_startup(self, tmp_max_age_seconds: float = 3600.0) -> dict[str, int]:
        """Recover interrupted media rows and reconcile quarantine, tmp, and orphan files."""
        recovered = self.recover_interrupted_media()

        with self._session_factory() as db:
            existing_asset_ids = set(db.scalars(select(MediaAsset.id)).all())
            existing_export_ids = set(db.scalars(select(ExportArtifact.id)).all())

        quarantine_stats = self._storage.reconcile_quarantine(
            existing_asset_ids, existing_export_ids
        )
        tmp_cleaned = self._storage.cleanup_stale_tmp(tmp_max_age_seconds)

        with self._session_factory() as db:
            project_ids = set(db.scalars(select(Project.id)).all())
            assets = db.execute(
                select(MediaAsset.relative_path, MediaAsset.thumbnail_relative_path)
            ).all()
            export_paths = db.scalars(
                select(ExportArtifact.relative_path).where(
                    ExportArtifact.relative_path.is_not(None)
                )
            ).all()
            valid_paths: set[str] = set()
            for rel_path, thumb_path in assets:
                if rel_path:
                    valid_paths.add(rel_path)
                if thumb_path:
                    valid_paths.add(thumb_path)
            for exp_path in export_paths:
                if exp_path:
                    valid_paths.add(exp_path)

        orphans_cleaned = self._storage.reconcile_orphans(
            existing_project_ids=project_ids,
            valid_relative_paths=valid_paths,
        )
        return {
            "recovered_assets": len(recovered),
            "quarantine_restored": quarantine_stats["restored"],
            "quarantine_purged": quarantine_stats["purged"],
            "quarantine_preserved": quarantine_stats["preserved_invalid"],
            "tmp_cleaned": tmp_cleaned,
            "orphans_cleaned": orphans_cleaned,
        }
