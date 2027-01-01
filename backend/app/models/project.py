"""Project ORM model."""

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

if TYPE_CHECKING:
    from app.models.export_artifact import ExportArtifact
    from app.models.job import Job
    from app.models.media_asset import MediaAsset


def _utc_now() -> datetime:
    return datetime.now(UTC)


class Project(Base):
    """Represents a short-form video production project."""

    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_platform: Mapped[str] = mapped_column(
        String(50), nullable=False, default="youtube_shorts"
    )
    aspect_ratio: Mapped[str] = mapped_column(String(20), nullable=False, default="9:16")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    jobs: Mapped[list["Job"]] = relationship(
        "Job",
        back_populates="project",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    media_assets: Mapped[list["MediaAsset"]] = relationship(
        "MediaAsset",
        back_populates="project",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    export_artifacts: Mapped[list["ExportArtifact"]] = relationship(
        "ExportArtifact",
        back_populates="project",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
