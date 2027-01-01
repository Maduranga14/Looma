"""Tests for Alembic database migrations against SQLite."""

from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from alembic import command


def test_alembic_upgrade_and_downgrade(tmp_path: Path) -> None:
    backend_dir = Path(__file__).resolve().parent.parent
    db_path = tmp_path / "migrated.db"

    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")

    # Upgrade to 0001 and insert an existing project row
    command.upgrade(alembic_cfg, "0001_initial_projects")
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO projects (id, name, description, target_platform, "
                    "aspect_ratio, created_at, updated_at) "
                    "VALUES ('p1', 'Existing', NULL, 'youtube_shorts', '9:16', "
                    "'2026-12-31T00:00:00', '2026-12-31T00:00:00')"
                )
            )
    finally:
        engine.dispose()

    # Upgrade to head (0002_create_jobs) and verify existing project preserved + jobs table/indexes
    command.upgrade(alembic_cfg, "head")
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        tables = inspector.get_table_names()
        assert "projects" in tables
        assert "jobs" in tables
        assert "media_assets" in tables
        assert "export_artifacts" in tables
        assert "alembic_version" in tables

        export_indexes = {idx["name"] for idx in inspector.get_indexes("export_artifacts")}
        assert "ix_export_artifacts_project_created" in export_indexes
        assert "ix_export_artifacts_project_id" in export_indexes
        assert "ix_export_artifacts_status" in export_indexes

        media_indexes = {idx["name"] for idx in inspector.get_indexes("media_assets")}
        assert "ix_media_assets_project_imported" in media_indexes
        assert "ix_media_assets_project_id" in media_indexes
        assert "ix_media_assets_status" in media_indexes

        job_indexes = {idx["name"] for idx in inspector.get_indexes("jobs")}
        assert "ix_jobs_project_created" in job_indexes
        assert "ix_jobs_project_id" in job_indexes
        assert "ix_jobs_status" in job_indexes
        assert "uq_jobs_active_asset_job_type" in job_indexes

        with engine.connect() as conn:
            count = conn.execute(text("SELECT COUNT(*) FROM projects WHERE id = 'p1'")).scalar_one()
            assert count == 1
    finally:
        engine.dispose()

    # Downgrade to 0004 drops export_artifacts while keeping media_assets
    command.downgrade(alembic_cfg, "0004_add_job_dedup_index")
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        tables = inspect(engine).get_table_names()
        assert "media_assets" in tables
        assert "export_artifacts" not in tables
    finally:
        engine.dispose()

    # Downgrade to 0003 drops dedup index & target_asset_id while keeping media_assets
    command.downgrade(alembic_cfg, "0003_create_media_assets")
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        inspector = inspect(engine)
        assert "media_assets" in inspector.get_table_names()
        job_indexes = {idx["name"] for idx in inspector.get_indexes("jobs")}
        assert "uq_jobs_active_asset_job_type" not in job_indexes
    finally:
        engine.dispose()

    # Downgrade to 0002 preserves projects & jobs and drops media_assets
    command.downgrade(alembic_cfg, "0002_create_jobs")
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        tables = inspect(engine).get_table_names()
        assert "projects" in tables
        assert "jobs" in tables
        assert "media_assets" not in tables
    finally:
        engine.dispose()

    # Downgrade to 0001 preserves projects and drops jobs
    command.downgrade(alembic_cfg, "0001_initial_projects")
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        tables = inspect(engine).get_table_names()
        assert "projects" in tables
        assert "jobs" not in tables
    finally:
        engine.dispose()

    # Downgrade to base drops projects
    command.downgrade(alembic_cfg, "base")
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        tables = inspect(engine).get_table_names()
        assert "projects" not in tables
    finally:
        engine.dispose()
