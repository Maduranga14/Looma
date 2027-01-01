"""Health and local capability endpoints."""

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.config import Settings, get_settings
from app.core.security import require_api_token
from app.schemas.health import CapabilitiesResponse, HealthResponse
from app.services.capabilities import get_capabilities

router = APIRouter(tags=["system"])


@router.get("/health", response_model=HealthResponse)
def health_check(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HealthResponse | JSONResponse:
    """Report backend liveness, SQLite connectivity, and schema readiness."""
    db.execute(text("SELECT 1"))

    bind = db.get_bind()
    inspector = inspect(bind)
    schema_ready = (
        inspector.has_table("projects")
        and inspector.has_table("jobs")
        and inspector.has_table("media_assets")
        and inspector.has_table("export_artifacts")
    )
    if not schema_ready:
        degraded = HealthResponse(
            status="degraded",
            app_name=settings.app_name,
            version=settings.app_version,
            database="ok",
            schema_status="uninitialized",
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=degraded.model_dump(),
        )

    return HealthResponse(
        status="ok",
        app_name=settings.app_name,
        version=settings.app_version,
        database="ok",
        schema_status="ready",
    )


@router.get(
    "/api/v1/capabilities",
    response_model=CapabilitiesResponse,
    dependencies=[Depends(require_api_token)],
)
def read_capabilities(settings: Settings = Depends(get_settings)) -> CapabilitiesResponse:
    """Report local runtime and FFmpeg tool availability."""
    return get_capabilities(
        configured_ffmpeg=settings.ffmpeg_path,
        configured_ffprobe=settings.ffprobe_path,
    )
