import copy

from apps.api.db import models as db_models
from apps.api.dependencies import get_db_session
from apps.api.models.constraints import RelationConflictRead
from apps.api.models.crud import (
    SceneCreate,
    SceneRead,
    SceneVersionCreateResponse,
    SceneVersionRead,
)
from apps.api.models.scenespec import SceneSpec
from apps.api.serializers import generate_id, scene_read, scene_version_read
from apps.api.services.relation_conflicts import detect_relation_conflicts
from apps.api.services.scene_specs import (
    apply_draft,
    current_scene_spec,
    get_scene_or_404,
    initial_scene_spec,
    store_scene_version,
    validated_spec_payload,
)
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

router = APIRouter()


@router.post("/scenes", response_model=SceneRead, tags=["scenes"])
def create_scene(payload: SceneCreate, db: Session = Depends(get_db_session)) -> SceneRead:
    project = db.get(db_models.Project, payload.project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    if project.archived_at is not None:
        raise HTTPException(status_code=409, detail="Project is archived")

    scene = db_models.Scene(
        id=generate_id("scene"),
        project_id=payload.project_id,
        title=payload.title,
        overarching_prompt=payload.overarching_prompt,
        style_preset=payload.style_preset,
        seed_policy=payload.seed_policy,
    )
    db.add(scene)
    db.flush()

    # Scene, version 1 and the draft commit together: no scene without a spec.
    _, snapshot = store_scene_version(db=db, scene_id=scene.id, payload=initial_scene_spec(scene))
    scene.draft_spec_json = snapshot
    db.commit()
    db.refresh(scene)

    return scene_read(scene)


@router.get("/scenes", response_model=list[SceneRead], tags=["scenes"])
def list_scenes(
    project_id: str | None = Query(default=None),
    db: Session = Depends(get_db_session),
) -> list[SceneRead]:
    stmt = select(db_models.Scene)
    if project_id is not None:
        stmt = stmt.where(db_models.Scene.project_id == project_id)
    stmt = stmt.order_by(desc(db_models.Scene.updated_at))

    scenes = db.execute(stmt).scalars().all()
    return [scene_read(scene) for scene in scenes]


@router.get("/scenes/{scene_id}", response_model=SceneRead, tags=["scenes"])
def get_scene(scene_id: str, db: Session = Depends(get_db_session)) -> SceneRead:
    scene = get_scene_or_404(db, scene_id)
    return scene_read(scene)


@router.put("/scenes/{scene_id}/spec", response_model=SceneSpec, tags=["scenes"])
def upsert_scene_spec(
    scene_id: str,
    scene_spec: SceneSpec,
    db: Session = Depends(get_db_session),
) -> SceneSpec:
    """Autosave the working draft. Does not create a version (see POST /versions)."""
    scene = get_scene_or_404(db, scene_id)
    payload = validated_spec_payload(scene_spec, scene_id)
    apply_draft(scene, payload)
    db.commit()

    return SceneSpec.model_validate(payload)


@router.get("/scenes/{scene_id}/spec", response_model=SceneSpec, tags=["scenes"])
def get_scene_spec(scene_id: str, db: Session = Depends(get_db_session)) -> SceneSpec:
    scene = get_scene_or_404(db, scene_id)

    current = current_scene_spec(db, scene)
    if current is None:
        raise HTTPException(status_code=404, detail="SceneSpec not found")

    return SceneSpec.model_validate(current)


@router.post(
    "/scenes/{scene_id}/versions", response_model=SceneVersionCreateResponse, tags=["scenes"]
)
def create_scene_version(
    scene_id: str,
    scene_spec: SceneSpec | None = Body(default=None),
    db: Session = Depends(get_db_session),
) -> SceneVersionCreateResponse:
    """Save a version: of the given spec, or (no body) of the current working spec."""
    scene = get_scene_or_404(db, scene_id)

    if scene_spec is None:
        payload = current_scene_spec(db, scene)
        if payload is None:
            raise HTTPException(status_code=404, detail="No SceneSpec exists to version")
    else:
        payload = validated_spec_payload(scene_spec, scene_id)

    version, snapshot = store_scene_version(db=db, scene_id=scene_id, payload=payload)
    # The working draft becomes the snapshot (same content, history at the new version).
    apply_draft(scene, copy.deepcopy(snapshot))
    db.commit()
    db.refresh(version)

    return SceneVersionCreateResponse(
        version=scene_version_read(version),
        scene_spec=SceneSpec.model_validate(snapshot),
    )


@router.get("/scenes/{scene_id}/versions", response_model=list[SceneVersionRead], tags=["scenes"])
def list_scene_versions(
    scene_id: str, db: Session = Depends(get_db_session)
) -> list[SceneVersionRead]:
    get_scene_or_404(db, scene_id)

    stmt = (
        select(db_models.SceneVersion)
        .where(db_models.SceneVersion.scene_id == scene_id)
        .order_by(desc(db_models.SceneVersion.version_number))
    )
    versions = db.execute(stmt).scalars().all()
    return [scene_version_read(version) for version in versions]


@router.get(
    "/scenes/{scene_id}/versions/{version_number}",
    response_model=SceneSpec,
    tags=["scenes"],
)
def get_scene_version(
    scene_id: str,
    version_number: int,
    db: Session = Depends(get_db_session),
) -> SceneSpec:
    get_scene_or_404(db, scene_id)

    stmt = select(db_models.SceneVersion).where(
        db_models.SceneVersion.scene_id == scene_id,
        db_models.SceneVersion.version_number == version_number,
    )
    version = db.execute(stmt).scalar_one_or_none()
    if version is None:
        raise HTTPException(status_code=404, detail="Scene version not found")

    return SceneSpec.model_validate(version.scene_spec_json)


@router.post(
    "/scenes/{scene_id}/relation-conflicts",
    response_model=list[RelationConflictRead],
    tags=["scenes"],
)
def get_relation_conflicts(
    scene_id: str,
    scene_spec: SceneSpec | None = Body(default=None),
    db: Session = Depends(get_db_session),
) -> list[RelationConflictRead]:
    scene = get_scene_or_404(db, scene_id)

    if scene_spec is not None and scene_spec.scene.id != scene_id:
        raise HTTPException(
            status_code=400,
            detail="scene_id in path must match scene.id in payload",
        )

    if scene_spec is None:
        payload = current_scene_spec(db, scene)
        if payload is None:
            raise HTTPException(status_code=404, detail="No SceneSpec exists to validate")
    else:
        payload = scene_spec.model_dump(mode="json")

    conflicts = detect_relation_conflicts(payload)
    return [
        RelationConflictRead(
            conflict_type=conflict.conflict_type,
            message=conflict.message,
            relation_ids=conflict.relation_ids,
            suggestions=conflict.suggestions,
        )
        for conflict in conflicts
    ]
