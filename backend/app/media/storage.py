"""Secure local filesystem storage with manifest-backed crash-safe quarantine."""

import json
import logging
import os
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

_CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming copy
MANIFEST_FILENAME = "manifest.json"
MANIFEST_SCHEMA_VERSION = 1

logger = logging.getLogger(__name__)


class MediaStorageError(Exception):
    """Base error for local media storage operations."""


class InvalidMediaPathError(MediaStorageError):
    """Raised when a path fails traversal, symlink, or boundary validation."""


class MediaSourceError(MediaStorageError):
    """Raised when a source file is missing, empty, oversized, or invalid."""


class MediaFileLockedError(MediaStorageError):
    """Raised when a managed file cannot be moved or deleted due to an OS lock."""


def sanitize_original_filename(filename: str) -> str:
    """Return a safe display-only filename without directory components."""
    name = filename.replace("\\", "/").split("/")[-1].strip()
    if not name or name in {".", ".."}:
        return "unnamed_media"
    return name[:255]


def _validate_uuid_segment(value: str, label: str) -> str:
    cleaned = value.strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned or "\x00" in cleaned:
        raise InvalidMediaPathError(f"Invalid {label} path segment.")
    return cleaned


def _validate_quarantine_filename(name: str) -> bool:
    return (
        bool(name)
        and "/" not in name
        and "\\" not in name
        and ".." not in name
        and "\x00" not in name
    )


class LocalMediaStorage:
    """Manages local media files under a dedicated storage root.

    Layout:
        <root>/originals/<project_id>/<uuid><ext>
        <root>/thumbnails/<project_id>/<asset_id>_<rand>.jpg
        <root>/exports/<project_id>/<export_id>.mp4
        <root>/tmp/<staging_files>
        <root>/quarantine/<batch_id>/manifest.json + <files>
    """

    def __init__(
        self,
        root_dir: Path,
        max_file_size_bytes: int,
        allowed_import_roots: list[Path] | None = None,
    ) -> None:
        self._root = root_dir.resolve()
        self._max_file_size_bytes = max_file_size_bytes
        self._allowed_import_roots = [r.resolve() for r in (allowed_import_roots or [])]

    @property
    def root_dir(self) -> Path:
        """Return the resolved root directory for managed media."""
        return self._root

    def _ensure_layout(self) -> None:
        for sub in ("originals", "thumbnails", "exports", "tmp", "quarantine"):
            (self._root / sub).mkdir(parents=True, exist_ok=True)

    def resolve_managed_path(self, relative_path: str) -> Path:
        """Resolve a relative storage path strictly inside root_dir, rejecting symlinks."""
        if not relative_path or "\x00" in relative_path or "\\" in relative_path:
            raise InvalidMediaPathError("Invalid relative media path.")

        posix = PurePosixPath(relative_path)
        if posix.is_absolute() or ".." in posix.parts:
            raise InvalidMediaPathError("Path traversal is not permitted.")

        candidate = self._root.joinpath(*posix.parts)
        current = self._root
        for part in posix.parts:
            current = current / part
            if current.exists() and current.is_symlink():
                raise InvalidMediaPathError("Symlinks are not permitted in managed storage.")

        resolved = candidate.resolve()
        if not resolved.is_relative_to(self._root):
            raise InvalidMediaPathError("Resolved path escapes managed storage root.")
        return resolved

    def validate_source_file(self, source_path_str: str, allowed_extensions: set[str]) -> Path:
        """Validate a user-supplied source path without following symlinks."""
        if not source_path_str or not source_path_str.strip() or "\x00" in source_path_str:
            raise InvalidMediaPathError("Source path is empty or invalid.")

        raw = Path(source_path_str)
        if raw.is_symlink():
            raise InvalidMediaPathError("Symbolic link sources are not permitted.")
        if not raw.exists():
            raise MediaSourceError("Source media file does not exist.")
        if not raw.is_file():
            raise MediaSourceError("Source path is not a regular file.")

        resolved = raw.resolve()
        if resolved.is_symlink():
            raise InvalidMediaPathError("Symbolic link sources are not permitted.")

        if self._allowed_import_roots:
            if not any(resolved.is_relative_to(root) for root in self._allowed_import_roots):
                raise InvalidMediaPathError(
                    "Source path is outside configured allowed import roots."
                )

        ext = resolved.suffix.lower()
        if ext not in allowed_extensions:
            raise MediaSourceError(f"Unsupported media file extension '{ext or '<none>'}'.")

        size = resolved.stat().st_size
        if size <= 0:
            raise MediaSourceError("Source media file is empty.")
        if size > self._max_file_size_bytes:
            raise MediaSourceError(
                f"Source media file exceeds maximum allowed size of "
                f"{self._max_file_size_bytes} bytes."
            )
        return resolved

    def stage_and_store_file(
        self,
        *,
        source_path: Path,
        project_id: str,
        extension: str,
    ) -> tuple[str, str, int]:
        """Stream-copy source_path into tmp/ and atomically move to originals/."""
        safe_project = _validate_uuid_segment(project_id, "project_id")
        ext = extension.lower() if extension.startswith(".") else f".{extension.lower()}"

        self._ensure_layout()
        dest_dir = self._root / "originals" / safe_project
        dest_dir.mkdir(parents=True, exist_ok=True)

        stored_filename = f"{uuid.uuid4()}{ext}"
        dest_path = dest_dir / stored_filename
        tmp_path = self._root / "tmp" / f"import_{uuid.uuid4()}{ext}.part"
        relative_path = f"originals/{safe_project}/{stored_filename}"

        bytes_copied = 0
        try:
            with source_path.open("rb") as src, tmp_path.open("wb") as dst:
                while True:
                    chunk = src.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    bytes_copied += len(chunk)
                    if bytes_copied > self._max_file_size_bytes:
                        raise MediaSourceError("Source media file exceeds maximum allowed size.")
                    dst.write(chunk)
                dst.flush()
                os.fsync(dst.fileno())

            if bytes_copied <= 0:
                raise MediaSourceError("Source media file is empty.")

            os.replace(tmp_path, dest_path)
            return stored_filename, relative_path, bytes_copied
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def allocate_thumbnail_paths(self, project_id: str, asset_id: str) -> tuple[Path, Path, str]:
        """Allocate a temp staging path and final unique thumbnail path."""
        safe_project = _validate_uuid_segment(project_id, "project_id")
        safe_asset = _validate_uuid_segment(asset_id, "asset_id")
        self._ensure_layout()

        thumb_dir = self._root / "thumbnails" / safe_project
        thumb_dir.mkdir(parents=True, exist_ok=True)

        filename = f"{safe_asset}_{uuid.uuid4().hex[:8]}.jpg"
        final_path = thumb_dir / filename
        tmp_path = self._root / "tmp" / f"thumb_{uuid.uuid4().hex}.jpg"
        relative_path = f"thumbnails/{safe_project}/{filename}"
        return tmp_path, final_path, relative_path

    def allocate_export_paths(
        self, project_id: str, export_id: str, extension: str = ".mp4"
    ) -> tuple[Path, Path, str]:
        """Allocate a temp staging path and final unique export path."""
        safe_project = _validate_uuid_segment(project_id, "project_id")
        safe_export = _validate_uuid_segment(export_id, "export_id")
        ext = extension.lower() if extension.startswith(".") else f".{extension.lower()}"
        self._ensure_layout()

        export_dir = self._root / "exports" / safe_project
        export_dir.mkdir(parents=True, exist_ok=True)

        filename = f"{safe_export}{ext}"
        final_path = export_dir / filename
        tmp_path = self._root / "tmp" / f"export_{uuid.uuid4().hex}{ext}"
        relative_path = f"exports/{safe_project}/{filename}"
        return tmp_path, final_path, relative_path

    def quarantine_export_files(
        self,
        *,
        export_id: str,
        project_id: str,
        relative_paths: list[str | None],
    ) -> Path | None:
        """Write manifest.json atomically and move export files into quarantine."""
        return self._quarantine_with_manifest(
            operation_type="delete_export_artifact",
            entity_key="export_id",
            entity_id=export_id,
            project_id=project_id,
            relative_paths=relative_paths,
        )

    def quarantine_asset_files(
        self,
        *,
        asset_id: str,
        project_id: str,
        relative_paths: list[str | None],
    ) -> Path | None:
        """Write manifest.json atomically and move managed files into a quarantine batch."""
        return self._quarantine_with_manifest(
            operation_type="delete_media_asset",
            entity_key="asset_id",
            entity_id=asset_id,
            project_id=project_id,
            relative_paths=relative_paths,
        )

    def _quarantine_with_manifest(
        self,
        *,
        operation_type: str,
        entity_key: str,
        entity_id: str,
        project_id: str,
        relative_paths: list[str | None],
    ) -> Path | None:
        self._ensure_layout()
        batch_id = uuid.uuid4().hex
        batch_dir = self._root / "quarantine" / batch_id

        file_entries: list[tuple[str, Path, str]] = []
        for idx, rel_path in enumerate(relative_paths):
            if not rel_path:
                continue
            src = self.resolve_managed_path(rel_path)
            if not src.exists():
                continue
            q_name = f"{idx}_{src.name}"
            file_entries.append((q_name, src, rel_path))

        if not file_entries:
            return None

        batch_dir.mkdir(parents=True, exist_ok=True)
        manifest_payload: dict[str, Any] = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "batch_id": batch_id,
            "operation_type": operation_type,
            entity_key: entity_id,
            "project_id": project_id,
            "created_at": datetime.now(UTC).isoformat(),
            "files": {q_name: rel_path for q_name, _src, rel_path in file_entries},
        }
        manifest_tmp = batch_dir / f"{MANIFEST_FILENAME}.tmp"
        manifest_path = batch_dir / MANIFEST_FILENAME

        try:
            with manifest_tmp.open("w", encoding="utf-8") as mf:
                json.dump(manifest_payload, mf, indent=2)
                mf.flush()
                os.fsync(mf.fileno())
            os.replace(manifest_tmp, manifest_path)
        except OSError as exc:
            if manifest_tmp.exists():
                try:
                    manifest_tmp.unlink()
                except OSError:
                    pass
            self._remove_empty_batch(batch_dir)
            raise MediaFileLockedError("Unable to write quarantine manifest.") from exc

        moved: list[tuple[Path, Path]] = []
        try:
            for q_name, src, _rel in file_entries:
                q_path = batch_dir / q_name
                os.replace(src, q_path)
                moved.append((src, q_path))
            return batch_dir
        except OSError as exc:
            self._restore_pairs(moved, batch_dir)
            raise MediaFileLockedError(
                "Managed media file is locked or cannot be quarantined."
            ) from exc

    def _restore_pairs(self, moved: list[tuple[Path, Path]], batch_dir: Path) -> bool:
        """Restore moved pairs; returns True if all files restored and batch was removed."""
        all_ok = True
        for orig_path, q_path in reversed(moved):
            if not q_path.exists():
                continue
            if orig_path.exists():
                logger.warning("Cannot restore %s: destination already exists.", q_path.name)
                all_ok = False
                continue
            try:
                orig_path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(q_path, orig_path)
            except OSError:
                logger.warning("Failed to restore quarantined file %s", q_path.name)
                all_ok = False

        if all_ok:
            self._remove_empty_batch(batch_dir)
        return all_ok

    def _remove_empty_batch(self, batch_dir: Path) -> None:
        manifest_path = batch_dir / MANIFEST_FILENAME
        try:
            remaining = [
                p for p in batch_dir.iterdir() if p.name != MANIFEST_FILENAME
            ]
            if remaining:
                return
            if manifest_path.exists():
                manifest_path.unlink()
            if batch_dir.exists():
                batch_dir.rmdir()
        except OSError:
            pass

    def restore_quarantine_batch(self, batch_dir: Path | None) -> bool:
        """Restore all files in a quarantine batch using its manifest."""
        if batch_dir is None or not batch_dir.exists():
            return True
        manifest = self.read_and_validate_manifest(batch_dir)
        if manifest is None:
            return False

        pairs: list[tuple[Path, Path]] = []
        for q_name, rel_path in manifest["files"].items():
            orig_path = self.resolve_managed_path(rel_path)
            pairs.append((orig_path, batch_dir / q_name))
        return self._restore_pairs(pairs, batch_dir)

    def purge_quarantine_batch(self, batch_dir: Path | None) -> list[str]:
        """Remove quarantined files and manifest after DB commit; returns unpurged names."""
        if batch_dir is None or not batch_dir.exists():
            return []
        remaining: list[str] = []
        for entry in list(batch_dir.iterdir()):
            if entry.name == MANIFEST_FILENAME:
                continue
            if entry.is_symlink():
                remaining.append(entry.name)
                continue
            try:
                if entry.is_file():
                    entry.unlink()
                elif entry.is_dir():
                    self.safe_remove_tree(entry)
            except (OSError, InvalidMediaPathError):
                remaining.append(entry.name)

        if not remaining:
            self._remove_empty_batch(batch_dir)
        return remaining

    def read_and_validate_manifest(self, batch_dir: Path) -> dict[str, Any] | None:
        """Parse and strictly validate a quarantine batch's manifest.json."""
        manifest_path = batch_dir / MANIFEST_FILENAME
        if not manifest_path.exists() or manifest_path.is_symlink() or not manifest_path.is_file():
            return None
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

        if not isinstance(data, dict):
            return None
        if data.get("schema_version") != MANIFEST_SCHEMA_VERSION:
            return None
        op_type = data.get("operation_type")
        if op_type == "delete_media_asset":
            entity_id = data.get("asset_id")
        elif op_type == "delete_export_artifact":
            entity_id = data.get("export_id")
        else:
            return None
        project_id = data.get("project_id")
        files = data.get("files")
        if not isinstance(entity_id, str) or not entity_id.strip():
            return None
        if not isinstance(project_id, str) or not project_id.strip():
            return None
        if not isinstance(files, dict) or not files:
            return None

        for q_name, rel_path in files.items():
            if not isinstance(q_name, str) or not _validate_quarantine_filename(q_name):
                return None
            if q_name == MANIFEST_FILENAME:
                return None
            if not isinstance(rel_path, str):
                return None
            try:
                self.resolve_managed_path(rel_path)
            except InvalidMediaPathError:
                return None
        return data

    def reconcile_quarantine(
        self,
        existing_asset_ids: set[str],
        existing_export_ids: set[str] | None = None,
    ) -> dict[str, int]:
        """Database-aware quarantine reconciliation: restore existing records, purge deleted."""
        q_root = self._root / "quarantine"
        stats = {"restored": 0, "purged": 0, "preserved_invalid": 0}
        if not q_root.exists():
            return stats

        export_ids = existing_export_ids or set()
        for batch_dir in list(q_root.iterdir()):
            if batch_dir.is_symlink() or not batch_dir.is_dir():
                logger.warning("Preserving unexpected quarantine entry: %s", batch_dir.name)
                stats["preserved_invalid"] += 1
                continue

            manifest = self.read_and_validate_manifest(batch_dir)
            if manifest is None:
                logger.warning(
                    "Preserving quarantine batch %s with missing or invalid manifest.",
                    batch_dir.name,
                )
                stats["preserved_invalid"] += 1
                continue

            op_type = manifest["operation_type"]
            still_exists = (
                manifest["asset_id"] in existing_asset_ids
                if op_type == "delete_media_asset"
                else manifest["export_id"] in export_ids
            )
            if still_exists:
                if self.restore_quarantine_batch(batch_dir):
                    stats["restored"] += 1
            else:
                remaining = self.purge_quarantine_batch(batch_dir)
                if not remaining:
                    stats["purged"] += 1
        return stats

    def delete_managed_file(self, relative_path: str | None) -> None:
        """Delete a file strictly within managed storage, ignoring if already absent."""
        if not relative_path:
            return
        resolved = self.resolve_managed_path(relative_path)
        if resolved.exists() and resolved.is_file():
            resolved.unlink()

    def safe_remove_tree(self, target_dir: Path) -> None:
        """Recursively delete a directory inside root_dir without following symlinks."""
        if not target_dir.exists():
            return
        if target_dir.is_symlink():
            raise InvalidMediaPathError("Symlinks are not permitted in managed storage.")
        resolved = target_dir.resolve()
        if not resolved.is_relative_to(self._root) or resolved == self._root:
            raise InvalidMediaPathError("Refusing to remove directory outside managed root.")

        for root, dirs, files in os.walk(resolved, topdown=False, followlinks=False):
            root_path = Path(root)
            for fname in files:
                fpath = root_path / fname
                if fpath.is_symlink():
                    raise InvalidMediaPathError("Symlink encountered during cleanup.")
                fpath.unlink()
            for dname in dirs:
                dpath = root_path / dname
                if dpath.is_symlink():
                    raise InvalidMediaPathError("Symlink encountered during cleanup.")
                dpath.rmdir()
        resolved.rmdir()

    def delete_project_directories(self, project_id: str) -> None:
        """Safely remove managed originals, thumbnails, and exports directories for a project."""
        safe_project = _validate_uuid_segment(project_id, "project_id")
        for category in ("originals", "thumbnails", "exports"):
            target = self._root / category / safe_project
            if target.exists():
                self.safe_remove_tree(target)

    def cleanup_stale_tmp(self, max_age_seconds: float) -> int:
        """Remove non-symlink files in tmp/ older than max_age_seconds."""
        tmp_root = self._root / "tmp"
        if not tmp_root.exists():
            return 0
        now = time.time()
        removed = 0
        for entry in list(tmp_root.iterdir()):
            if entry.is_symlink():
                logger.warning("Skipping symlink in tmp/: %s", entry.name)
                continue
            try:
                if entry.is_file():
                    age = now - entry.stat().st_mtime
                    if age >= max_age_seconds:
                        entry.unlink()
                        removed += 1
            except OSError:
                logger.warning("Failed to remove stale tmp file %s", entry.name)
        return removed

    def reconcile_orphans(
        self,
        *,
        existing_project_ids: set[str],
        valid_relative_paths: set[str],
    ) -> int:
        """Remove orphaned project directories and orphaned managed files safely."""
        removed = 0
        for category in ("originals", "thumbnails", "exports"):
            cat_root = self._root / category
            if not cat_root.exists():
                continue
            for proj_dir in list(cat_root.iterdir()):
                if proj_dir.is_symlink():
                    logger.warning("Skipping symlink in %s/: %s", category, proj_dir.name)
                    continue
                if not proj_dir.is_dir():
                    continue
                if proj_dir.name not in existing_project_ids:
                    try:
                        self.safe_remove_tree(proj_dir)
                        removed += 1
                    except (OSError, InvalidMediaPathError):
                        logger.warning(
                            "Failed to remove orphaned project dir %s/%s",
                            category,
                            proj_dir.name,
                        )
                    continue

                for fpath in list(proj_dir.iterdir()):
                    if fpath.is_symlink():
                        logger.warning(
                            "Skipping symlink %s/%s/%s", category, proj_dir.name, fpath.name
                        )
                        continue
                    if not fpath.is_file():
                        continue
                    rel = f"{category}/{proj_dir.name}/{fpath.name}"
                    if rel not in valid_relative_paths:
                        try:
                            fpath.unlink()
                            removed += 1
                        except OSError:
                            logger.warning("Failed to remove orphaned file %s", rel)
        return removed
