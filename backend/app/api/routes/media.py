"""Versioned MediaAsset API endpoints."""

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.deps import get_media_import_service
from app.core.security import require_api_token
from app.media.import_service import (
    MediaAssetInUseError,
    MediaAssetNotFoundError,
    MediaImportService,
)
from app.media.storage import InvalidMediaPathError, MediaFileLockedError, MediaSourceError
from app.schemas.media import (
    MediaAssetListResponse,
    MediaAssetResponse,
    MediaImportRequest,
)
from app.services.job_service import ProjectNotFoundError

router = APIRouter(
    prefix="/api/v1",
    tags=["media"],
    dependencies=[Depends(require_api_token)],
)


@router.post(
    "/projects/{project_id}/media/import",
    response_model=MediaAssetResponse,
    status_code=status.HTTP_201_CREATED,
)
async def import_project_media(
    project_id: str,
    payload: MediaImportRequest,
    media_service: MediaImportService = Depends(get_media_import_service),
) -> MediaAssetResponse:
    """Import a local media file into managed project storage without blocking the loop."""
    try:
        asset = await anyio.to_thread.run_sync(
            media_service.import_local_file,
            project_id,
            payload.source_path,
        )
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
        ) from exc
    except (InvalidMediaPathError, MediaSourceError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    return MediaAssetResponse.model_validate(asset)


@router.get("/projects/{project_id}/media", response_model=MediaAssetListResponse)
def list_project_media(
    project_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    media_service: MediaImportService = Depends(get_media_import_service),
) -> MediaAssetListResponse:
    """List paginated media assets belonging to a project."""
    try:
        items, total = media_service.list_project_media(
            project_id=project_id, limit=limit, offset=offset
        )
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Project not found."
        ) from exc

    return MediaAssetListResponse(
        items=[MediaAssetResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/media/{asset_id}", response_model=MediaAssetResponse)
def get_media_asset(
    asset_id: str,
    project_id: str | None = Query(default=None),
    media_service: MediaImportService = Depends(get_media_import_service),
) -> MediaAssetResponse:
    """Retrieve a media asset by ID, optionally scoped to a specific project."""
    try:
        asset = media_service.get_media_asset(asset_id=asset_id, project_id=project_id)
    except MediaAssetNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Media asset not found."
        ) from exc

    return MediaAssetResponse.model_validate(asset)


@router.delete("/media/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_media_asset(
    asset_id: str,
    media_service: MediaImportService = Depends(get_media_import_service),
) -> None:
    """Delete a media asset record and its managed files safely."""
    try:
        await anyio.to_thread.run_sync(media_service.delete_media_asset, asset_id)
    except MediaAssetNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Media asset not found."
        ) from exc
    except (MediaAssetInUseError, MediaFileLockedError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
