"""Add target_asset_id and partial unique index for active media job deduplication.

Revision ID: 0004_add_job_dedup_index
Revises: 0003_create_media_assets
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0004_add_job_dedup_index"
down_revision: str | Sequence[str] | None = "0003_create_media_assets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("jobs") as batch_op:
        batch_op.add_column(sa.Column("target_asset_id", sa.String(length=36), nullable=True))

    op.create_index(
        "uq_jobs_active_asset_job_type",
        "jobs",
        ["target_asset_id", "job_type"],
        unique=True,
        sqlite_where=sa.text(
            "target_asset_id IS NOT NULL AND status IN ('queued', 'running', 'cancelling')"
        ),
    )


def downgrade() -> None:
    op.drop_index("uq_jobs_active_asset_job_type", table_name="jobs")
    with op.batch_alter_table("jobs") as batch_op:
        batch_op.drop_column("target_asset_id")
