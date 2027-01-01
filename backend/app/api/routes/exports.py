"""Versioned ExportArtifact API endpoints."""

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import get_execution_manager, get_export_service, get_ws_manager
from app.core.security import require_api_token
from app.execution.manager import JobExecutionManager
from app.media.export_service import (
    ExportNotFoundError,
    ExportService,
    ExportValidationError,
)
from app.media.import_service import MediaAssetInUseError, MediaAssetNotFoundError
from app.media.storage import MediaFileLockedError
from app.schemas.export import (
    ExportArtifactResponse,
    ExportCreateRequest,
    ExportCreateResponse,
    ExportListResponse,
)
from app.schemas.job import JobResponse
from app.services.job_service import ProjectNotFoundError
from app.ws.manager import ConnectionManager

router = APIRouter(
    prefix="/api/v1",
    tags=["exports"],
    dependencies=[Depends(require_api_token)],
)


@router.post(
    "/projects/{project_id}/exports",
    response_model=ExportCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_project_export(
    project_id: str,
    payload: ExportCreateRequest,
    export_service: ExportService = Depends(get_export_service),
    ws_manager: ConnectionManager = Depends(get_ws_manager),
    execution_manager: JobExecutionManager = Depends(get_execution_manager),
) -> ExportCreateResponse:
    """Atomically create an ExportArtifact and queued export Job."""
    try:
        artifact, job, event = export_service.create_export_and_job(
            project_id=project_id,
            source_asset_id=payload.source_asset_id,
            aspect_ratio=payload.aspect_ratio,
            scaling_mode=payload.scaling_mode,
            width=payload.width,
            height=payload.height,
            start_seconds=payload.start_seconds,
            end_seconds=payload.end_seconds,
        )
    except (ProjectNotFoundError, MediaAssetNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ExportValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    await ws_manager.broadcast(event.model_dump(mode="json"))
    execution_manager.notify_new_job()
    return ExportCreateResponse(
        export=ExportArtifactResponse.model_validate(artifact),
        job=JobResponse.model_validate(job),
    )


@router.get("/projects/{project_id}/exports", response_model=ExportListResponse)
def list_project_exports(
    project_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    export_service: ExportService = Depends(get_export_service),
) -> ExportListResponse:
    """List paginated export artifacts belonging to a project."""
    try:
        items, total = export_service.list_project_exports(
            project_id=project_id, limit=limit, offset=offset
        )
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
        ) from exc

    return ExportListResponse(
        items=[ExportArtifactResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/exports/{export_id}", response_model=ExportArtifactResponse)
def get_export(
    export_id: str,
    project_id: str | None = Query(default=None),
    export_service: ExportService = Depends(get_export_service),
) -> ExportArtifactResponse:
    """Retrieve an export artifact by ID, optionally scoped to project_id."""
    try:
        artifact = export_service.get_export(export_id=export_id, project_id=project_id)
    except ExportNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Export artifact not found."
        ) from exc

    return ExportArtifactResponse.model_validate(artifact)


@router.delete("/exports/{export_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_export(
    export_id: str,
    export_service: ExportService = Depends(get_export_service),
) -> None:
    """Safely delete an export artifact using quarantine-then-commit-then-purge."""
    try:
        await anyio.to_thread.run_sync(export_service.delete_export, export_id)
    except ExportNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Export artifact not found."
        ) from exc
    except (MediaAssetInUseError, MediaFileLockedError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
