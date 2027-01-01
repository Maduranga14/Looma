"""FastAPI request-scoped dependencies."""

from collections.abc import Generator

from fastapi import Request
from sqlalchemy.orm import Session

from app.db.session import get_db_session
from app.execution.manager import JobExecutionManager
from app.media.export_service import ExportService
from app.media.import_service import MediaImportService
from app.services.job_service import JobService
from app.ws.manager import ConnectionManager


def get_db(request: Request) -> Generator[Session, None, None]:
    """Yield a SQLAlchemy session from the app's configured session factory."""
    yield from get_db_session(request.app.state.session_factory)


def get_ws_manager(request: Request) -> ConnectionManager:
    """Return the application's WebSocket ConnectionManager."""
    return request.app.state.ws_manager


def get_job_service(request: Request) -> JobService:
    """Return the application's JobService."""
    return request.app.state.job_service


def get_execution_manager(request: Request) -> JobExecutionManager:
    """Return the application's JobExecutionManager."""
    return request.app.state.execution_manager


def get_media_import_service(request: Request) -> MediaImportService:
    """Return the application's MediaImportService."""
    return request.app.state.media_import_service


def get_export_service(request: Request) -> ExportService:
    """Return the application's ExportService."""
    return request.app.state.export_service
