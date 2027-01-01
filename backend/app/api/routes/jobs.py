"""Versioned Job management API endpoints."""

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import get_execution_manager, get_job_service, get_ws_manager
from app.core.security import require_api_token
from app.execution.manager import JobExecutionManager
from app.schemas.job import JobCreate, JobListResponse, JobResponse
from app.services.job_service import (
    DuplicateActiveJobError,
    InvalidJobTransitionError,
    JobNotFoundError,
    JobService,
    ProjectNotFoundError,
)
from app.ws.manager import ConnectionManager

router = APIRouter(
    prefix="/api/v1",
    tags=["jobs"],
    dependencies=[Depends(require_api_token)],
)


@router.post(
    "/projects/{project_id}/jobs",
    response_model=JobResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_project_job(
    project_id: str,
    payload: JobCreate,
    job_service: JobService = Depends(get_job_service),
    ws_manager: ConnectionManager = Depends(get_ws_manager),
    execution_manager: JobExecutionManager = Depends(get_execution_manager),
) -> JobResponse:
    """Create a new persistent job for a project and broadcast job.created."""
    try:
        job, event = job_service.create_job(
            project_id=project_id,
            job_type=payload.job_type,
            input_data=payload.input_data,
        )
    except DuplicateActiveJobError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
        ) from exc

    await ws_manager.broadcast(event.model_dump(mode="json"))
    execution_manager.notify_new_job()
    return JobResponse.model_validate(job)


@router.get("/projects/{project_id}/jobs", response_model=JobListResponse)
def list_project_jobs(
    project_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    job_service: JobService = Depends(get_job_service),
) -> JobListResponse:
    """List paginated jobs belonging to a project."""
    try:
        items, total = job_service.list_project_jobs(
            project_id=project_id, limit=limit, offset=offset
        )
    except DuplicateActiveJobError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
        ) from exc

    return JobListResponse(
        items=[JobResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/jobs/{job_id}", response_model=JobResponse)
def get_job(
    job_id: str,
    project_id: str | None = Query(default=None),
    job_service: JobService = Depends(get_job_service),
) -> JobResponse:
    """Retrieve a job by ID, optionally scoped to a specific project."""
    try:
        job = job_service.get_job(job_id=job_id, project_id=project_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc

    return JobResponse.model_validate(job)


@router.post("/jobs/{job_id}/cancel", response_model=JobResponse)
async def cancel_job(
    job_id: str,
    job_service: JobService = Depends(get_job_service),
    ws_manager: ConnectionManager = Depends(get_ws_manager),
    execution_manager: JobExecutionManager = Depends(get_execution_manager),
) -> JobResponse:
    """Request cancellation of a queued or running job."""
    try:
        job, event = job_service.request_cancellation(job_id=job_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.") from exc
    except InvalidJobTransitionError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    await ws_manager.broadcast(event.model_dump(mode="json"))
    execution_manager.notify_cancellation(job_id)
    return JobResponse.model_validate(job)
