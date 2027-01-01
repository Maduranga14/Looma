"""Minimal Project CRUD endpoints with safe managed-media cleanup."""

import anyio
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_media_import_service
from app.core.security import require_api_token
from app.media.import_service import MediaAssetInUseError, MediaImportService
from app.models.project import Project
from app.schemas.project import ProjectCreate, ProjectResponse
from app.services.job_service import ProjectNotFoundError

router = APIRouter(
    prefix="/api/v1/projects",
    tags=["projects"],
    dependencies=[Depends(require_api_token)],
)


@router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
def create_project(payload: ProjectCreate, db: Session = Depends(get_db)) -> Project:
    """Create a new video production project."""
    project = Project(
        name=payload.name,
        description=payload.description,
        target_platform=payload.target_platform,
        aspect_ratio=payload.aspect_ratio,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


@router.get("", response_model=list[ProjectResponse])
def list_projects(db: Session = Depends(get_db)) -> list[Project]:
    """List all projects ordered by newest first."""
    stmt = select(Project).order_by(Project.created_at.desc())
    return list(db.scalars(stmt).all())


@router.get("/{project_id}", response_model=ProjectResponse)
def get_project(project_id: str, db: Session = Depends(get_db)) -> Project:
    """Fetch a single project by ID."""
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")
    return project


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: str,
    media_service: MediaImportService = Depends(get_media_import_service),
) -> None:
    """Delete a project, cascade its DB rows, and remove its managed media directories."""
    try:
        await anyio.to_thread.run_sync(media_service.delete_project_with_media, project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
        ) from exc
    except MediaAssetInUseError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
