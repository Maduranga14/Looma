"""Create export_artifacts table.

Revision ID: 0005_create_export_artifacts
Revises: 0004_add_job_dedup_index
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0005_create_export_artifacts"
down_revision: str | Sequence[str] | None = "0004_add_job_dedup_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "export_artifacts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("source_asset_id", sa.String(length=36), nullable=True),
        sa.Column("job_id", sa.String(length=36), nullable=True),
        sa.Column("relative_path", sa.String(length=500), nullable=True),
        sa.Column("format", sa.String(length=20), nullable=False),
        sa.Column("aspect_ratio", sa.String(length=20), nullable=False),
        sa.Column("scaling_mode", sa.String(length=20), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("start_seconds", sa.Float(), nullable=False),
        sa.Column("end_seconds", sa.Float(), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("file_size", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("error_code", sa.String(length=100), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'rendering', 'ready', 'failed', 'cancelled')",
            name=op.f("ck_export_artifacts_valid_status"),
        ),
        sa.CheckConstraint(
            "width > 0 AND height > 0",
            name=op.f("ck_export_artifacts_positive_dimensions"),
        ),
        sa.CheckConstraint(
            "start_seconds >= 0.0 AND (end_seconds IS NULL OR end_seconds > start_seconds)",
            name=op.f("ck_export_artifacts_valid_trim"),
        ),
        sa.CheckConstraint(
            "file_size >= 0",
            name=op.f("ck_export_artifacts_non_negative_size"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_export_artifacts_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_asset_id"],
            ["media_assets.id"],
            name=op.f("fk_export_artifacts_source_asset_id_media_assets"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name=op.f("fk_export_artifacts_job_id_jobs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_export_artifacts")),
    )
    op.create_index(
        op.f("ix_export_artifacts_project_id"), "export_artifacts", ["project_id"], unique=False
    )
    op.create_index(
        op.f("ix_export_artifacts_source_asset_id"),
        "export_artifacts",
        ["source_asset_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_export_artifacts_job_id"), "export_artifacts", ["job_id"], unique=False
    )
    op.create_index(
        op.f("ix_export_artifacts_status"), "export_artifacts", ["status"], unique=False
    )
    op.create_index(
        op.f("ix_export_artifacts_created_at"), "export_artifacts", ["created_at"], unique=False
    )
    op.create_index(
        "ix_export_artifacts_project_created",
        "export_artifacts",
        ["project_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_export_artifacts_project_created", table_name="export_artifacts")
    op.drop_index(op.f("ix_export_artifacts_created_at"), table_name="export_artifacts")
    op.drop_index(op.f("ix_export_artifacts_status"), table_name="export_artifacts")
    op.drop_index(op.f("ix_export_artifacts_job_id"), table_name="export_artifacts")
    op.drop_index(op.f("ix_export_artifacts_source_asset_id"), table_name="export_artifacts")
    op.drop_index(op.f("ix_export_artifacts_project_id"), table_name="export_artifacts")
    op.drop_table("export_artifacts")
