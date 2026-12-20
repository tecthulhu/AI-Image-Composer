import os
import re

from apps.api.dependencies import get_artifact_store, get_db_session
from apps.api.models.artifact_store import ArtifactRecord
from apps.api.models.scenespec import ArtifactType
from apps.api.observability import api_logger
from apps.api.services.artifact_store import ArtifactIntegrityError, LocalArtifactStore
from apps.api.services.scene_specs import get_scene_or_404
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

router = APIRouter()


def _max_upload_bytes() -> int:
    try:
        return max(1, int(os.getenv("AIIC_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024))))
    except ValueError:
        return 25 * 1024 * 1024


MAX_UPLOAD_BYTES = _max_upload_bytes()


_CONTENT_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]{0,62}/[a-z0-9][a-z0-9.+-]{0,62}$")


def _safe_content_type(content_type: str | None) -> str | None:
    """Keep a client-supplied content type only if it is a plain, well-formed MIME type."""
    if not content_type:
        return None
    value = content_type.split(";", 1)[0].strip().lower()
    return value if _CONTENT_TYPE_RE.match(value) else None


@router.post("/artifacts/upload", response_model=ArtifactRecord, tags=["artifacts"])
async def upload_artifact(
    file: UploadFile = File(...),
    scene_id: str | None = Form(default=None),
    artifact_type: ArtifactType = Form(default=ArtifactType.IMAGE),
    subtype: str | None = Form(default=None, max_length=64),
    db: Session = Depends(get_db_session),
    store: LocalArtifactStore = Depends(get_artifact_store),
) -> ArtifactRecord:
    if scene_id is not None:
        get_scene_or_404(db, scene_id)

    # Read in chunks so an oversized upload is rejected without buffering all of it.
    chunks: list[bytes] = []
    received = 0
    while chunk := await file.read(1024 * 1024):
        received += len(chunk)
        if received > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Upload exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB limit",
            )
        chunks.append(chunk)
    payload = b"".join(chunks)
    if not payload:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    return store.create(
        data=payload,
        filename=file.filename,
        content_type=_safe_content_type(file.content_type),
        scene_id=scene_id,
        artifact_type=artifact_type.value,
        subtype=subtype,
    )


@router.get("/artifacts/{artifact_id}/meta", response_model=ArtifactRecord, tags=["artifacts"])
def get_artifact_metadata(
    artifact_id: str, store: LocalArtifactStore = Depends(get_artifact_store)
) -> ArtifactRecord:
    metadata = store.get_metadata(artifact_id)
    if metadata is None:
        raise HTTPException(status_code=404, detail="Artifact metadata not found")
    return metadata


@router.get("/artifacts/{artifact_id}", tags=["artifacts"])
def get_artifact_file(
    artifact_id: str, store: LocalArtifactStore = Depends(get_artifact_store)
) -> FileResponse:
    try:
        stored_artifact = store.get(artifact_id)
    except ArtifactIntegrityError as exc:
        api_logger.error("artifact_integrity_error artifact_id=%s error=%s", artifact_id, exc)
        raise HTTPException(
            status_code=409, detail="Artifact failed integrity verification"
        ) from exc
    if stored_artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")

    return FileResponse(
        path=stored_artifact.file_path,
        media_type=stored_artifact.metadata.content_type or "application/octet-stream",
        filename=stored_artifact.metadata.filename,
        headers={"X-Content-Type-Options": "nosniff"},
    )
