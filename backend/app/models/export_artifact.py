"""ExportArtifact ORM model for rendered short-form video outputs."""

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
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


class ExportStatus(StrEnum):
    """Supported persistent export artifact lifecycle states."""

    PENDING = "pending"
    RENDERING = "rendering"
    READY = "ready"
    FAILED = "failed"
    CANCELLED = "cancelled"


VALID_EXPORT_TRANSITIONS: dict[ExportStatus, frozenset[ExportStatus]] = {
    ExportStatus.PENDING: frozenset(
        {ExportStatus.RENDERING, ExportStatus.CANCELLED, ExportStatus.FAILED}
    ),
    ExportStatus.RENDERING: frozenset(
        {ExportStatus.READY, ExportStatus.FAILED, ExportStatus.CANCELLED}
    ),
    ExportStatus.READY: frozenset(),
    ExportStatus.FAILED: frozenset(),
    ExportStatus.CANCELLED: frozenset(),
}


class ExportArtifact(Base):
    """Represents a rendered short-form video export artifact."""

    __tablename__ = "export_artifacts"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'rendering', 'ready', 'failed', 'cancelled')",
            name="valid_status",
        ),
        CheckConstraint("width > 0 AND height > 0", name="positive_dimensions"),
        CheckConstraint(
            "start_seconds >= 0.0 AND (end_seconds IS NULL OR end_seconds > start_seconds)",
            name="valid_trim",
        ),
        CheckConstraint("file_size >= 0", name="non_negative_size"),
        Index("ix_export_artifacts_project_created", "project_id", "created_at"),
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
    source_asset_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("media_assets.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    job_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("jobs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    relative_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    format: Mapped[str] = mapped_column(String(20), nullable=False, default="mp4")
    aspect_ratio: Mapped[str] = mapped_column(String(20), nullable=False, default="9:16")
    scaling_mode: Mapped[str] = mapped_column(String(20), nullable=False, default="crop")
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    start_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    end_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default=ExportStatus.PENDING.value,
        index=True,
    )
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    project: Mapped["Project"] = relationship("Project", back_populates="export_artifacts")
