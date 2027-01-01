"""MediaAsset ORM model for persistent media metadata."""

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.project import Project


def _utc_now() -> datetime:
    return datetime.now(UTC)


class MediaStatus(StrEnum):
    """Supported persistent media asset lifecycle states."""

    IMPORTING = "importing"
    IMPORTED = "imported"
    PROBING = "probing"
    READY = "ready"
    FAILED = "failed"


VALID_MEDIA_TRANSITIONS: dict[MediaStatus, frozenset[MediaStatus]] = {
    MediaStatus.IMPORTING: frozenset({MediaStatus.IMPORTED, MediaStatus.FAILED}),
    MediaStatus.IMPORTED: frozenset({MediaStatus.PROBING, MediaStatus.FAILED}),
    MediaStatus.PROBING: frozenset({MediaStatus.READY, MediaStatus.FAILED}),
    MediaStatus.READY: frozenset({MediaStatus.PROBING}),
    MediaStatus.FAILED: frozenset({MediaStatus.PROBING}),
}


class MediaAsset(Base):
    """Represents an imported media file and its probed technical metadata."""

    __tablename__ = "media_assets"
    __table_args__ = (
        CheckConstraint("file_size >= 0", name="non_negative_size"),
        CheckConstraint(
            "status IN ('importing', 'imported', 'probing', 'ready', 'failed')",
            name="valid_status",
        ),
        Index("ix_media_assets_project_imported", "project_id", "imported_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    project_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    stored_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    relative_path: Mapped[str] = mapped_column(String(500), nullable=False)
    thumbnail_relative_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    frame_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    video_codec: Mapped[str | None] = mapped_column(String(100), nullable=True)
    audio_codec: Mapped[str | None] = mapped_column(String(100), nullable=True)
    has_video: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_audio: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default=MediaStatus.IMPORTING.value,
        index=True,
    )
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, index=True
    )
    last_probed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    project: Mapped["Project"] = relationship("Project", back_populates="media_assets")
