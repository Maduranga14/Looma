"""FastAPI application factory.

Run with:
    uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import inspect

from app.api.routes import exports, health, jobs, media, projects, ws
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.session import create_db_engine, create_session_factory
from app.execution.manager import JobExecutionManager
from app.execution.registry import WorkerRegistry
from app.media.export_service import ExportService
from app.media.import_service import MediaImportService
from app.media.probe import MediaProbeService
from app.media.storage import LocalMediaStorage
from app.media.thumbnail import ThumbnailService
from app.media.tools import MediaToolRunner
from app.media.workers import ExportWorker, MediaProbeWorker, ThumbnailGenerationWorker
from app.services.job_service import JobService
from app.ws.manager import ConnectionManager


def create_app(
    settings: Settings | None = None,
    worker_registry: WorkerRegistry | None = None,
) -> FastAPI:
    """Create and configure the Looma FastAPI application."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)
    if not resolved_settings.database_url:
        raise ValueError("database_url must be resolved before creating the application.")
    if resolved_settings.media_storage_dir is None:
        raise ValueError("media_storage_dir must be resolved before creating the application.")

    engine = create_db_engine(resolved_settings.database_url)
    session_factory = create_session_factory(engine)
    ws_manager = ConnectionManager()
    job_service = JobService(session_factory)

    media_storage = LocalMediaStorage(
        root_dir=resolved_settings.media_storage_dir,
        max_file_size_bytes=resolved_settings.media_max_file_size_bytes,
        allowed_import_roots=resolved_settings.media_allowed_import_roots,
    )
    media_import_service = MediaImportService(
        session_factory=session_factory,
        storage=media_storage,
        allowed_extensions=set(resolved_settings.media_allowed_extensions),
    )
    media_tool_runner = MediaToolRunner(
        ffmpeg_path=resolved_settings.ffmpeg_path,
        ffprobe_path=resolved_settings.ffprobe_path,
        default_timeout_seconds=resolved_settings.media_subprocess_timeout_seconds,
        max_stdout_bytes=resolved_settings.media_subprocess_max_stdout_bytes,
        max_stderr_bytes=resolved_settings.media_subprocess_max_stderr_bytes,
    )
    media_probe_service = MediaProbeService(
        import_service=media_import_service,
        tool_runner=media_tool_runner,
    )
    thumbnail_service = ThumbnailService(
        import_service=media_import_service,
        tool_runner=media_tool_runner,
        default_timestamp_seconds=resolved_settings.thumbnail_timestamp_seconds,
        thumbnail_width=resolved_settings.thumbnail_width,
        thumbnail_height=resolved_settings.thumbnail_height,
    )
    export_service = ExportService(
        session_factory=session_factory,
        import_service=media_import_service,
        tool_runner=media_tool_runner,
    )

    if worker_registry is not None:
        registry = worker_registry
    else:
        registry = WorkerRegistry()
        registry.register("media_probe", MediaProbeWorker(media_probe_service))
        registry.register("thumbnail_generation", ThumbnailGenerationWorker(thumbnail_service))
        registry.register("export", ExportWorker(export_service))

    execution_manager = JobExecutionManager(
        job_service=job_service,
        worker_registry=registry,
        event_publisher=ws_manager,
        max_concurrency=resolved_settings.job_max_concurrency,
        poll_interval_seconds=resolved_settings.job_poll_interval_seconds,
        shutdown_timeout_seconds=resolved_settings.job_shutdown_timeout_seconds,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        inspector = inspect(engine)
        has_jobs_table = inspector.has_table("jobs")
        has_media_table = inspector.has_table("media_assets")
        has_exports_table = inspector.has_table("export_artifacts")
        if has_jobs_table:
            job_service.recover_interrupted_jobs()
        if has_exports_table:
            export_service.recover_interrupted_exports()
        if has_media_table:
            media_import_service.reconcile_storage_on_startup(
                tmp_max_age_seconds=resolved_settings.media_tmp_cleanup_age_seconds
            )
        if has_jobs_table and resolved_settings.job_execution_enabled:
            await execution_manager.start()
        try:
            yield
        finally:
            await execution_manager.stop()
            engine.dispose()

    app = FastAPI(
        title=resolved_settings.app_name,
        version=resolved_settings.app_version,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.ws_manager = ws_manager
    app.state.job_service = job_service
    app.state.worker_registry = registry
    app.state.execution_manager = execution_manager
    app.state.media_storage = media_storage
    app.state.media_import_service = media_import_service
    app.state.media_probe_service = media_probe_service
    app.state.thumbnail_service = thumbnail_service
    app.state.export_service = export_service

    app.dependency_overrides[get_settings] = lambda: resolved_settings

    app.include_router(health.router)
    app.include_router(projects.router)
    app.include_router(jobs.router)
    app.include_router(media.router)
    app.include_router(exports.router)
    app.include_router(ws.router)

    return app
