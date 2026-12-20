"""Scene spec persistence: the autosaved draft, explicit versions, write validation."""

import copy
from datetime import UTC, datetime

from apps.api.db import models as db_models
from apps.api.models.scenespec import SceneSpec, reference_errors
from apps.api.serializers import generate_id
from fastapi import HTTPException
from sqlalchemy import desc, select, update
from sqlalchemy.orm import Session


def get_scene_or_404(db: Session, scene_id: str) -> db_models.Scene:
    scene = db.get(db_models.Scene, scene_id)
    if scene is None:
        raise HTTPException(status_code=404, detail="Scene not found")
    return scene


def get_latest_scene_version(db: Session, scene_id: str) -> db_models.SceneVersion | None:
    stmt = (
        select(db_models.SceneVersion)
        .where(db_models.SceneVersion.scene_id == scene_id)
        .order_by(desc(db_models.SceneVersion.version_number))
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none()


def store_scene_version(
    db: Session, scene_id: str, payload: dict
) -> tuple[db_models.SceneVersion, dict]:
    """Snapshot ``payload`` as the scene's next version. Returns (version, snapshot).

    The number comes from an atomic increment of scenes.latest_version_number (a row
    lock on Postgres), so concurrent saves never pick the same number. ``payload`` is
    deep-copied: callers' dicts (and previously stored JSON) are never mutated.
    """
    version_number = db.execute(
        update(db_models.Scene)
        .where(db_models.Scene.id == scene_id)
        .values(latest_version_number=db_models.Scene.latest_version_number + 1)
        .returning(db_models.Scene.latest_version_number)
    ).scalar_one()

    snapshot = copy.deepcopy(payload)
    history = snapshot.get("history")
    if not isinstance(history, dict):
        history = {}
        snapshot["history"] = history
    history["scene_version"] = version_number

    scene_version = db_models.SceneVersion(
        id=generate_id("sv"),
        scene_id=scene_id,
        version_number=version_number,
        scene_spec_json=snapshot,
    )
    db.add(scene_version)
    return scene_version, snapshot


def current_scene_spec(db: Session, scene: db_models.Scene) -> dict | None:
    """The working spec: the autosaved draft, else the latest saved version."""
    if scene.draft_spec_json is not None:
        return scene.draft_spec_json
    latest = get_latest_scene_version(db, scene.id)
    return None if latest is None else latest.scene_spec_json


def validated_spec_payload(scene_spec: SceneSpec, scene_id: str) -> dict:
    """Write-time checks shared by every endpoint that stores a spec."""
    if scene_spec.scene.id != scene_id:
        raise HTTPException(
            status_code=400,
            detail="scene_id in path must match scene.id in payload",
        )
    errors = reference_errors(scene_spec)
    if errors:
        raise HTTPException(status_code=422, detail="; ".join(errors[:20]))
    payload = scene_spec.model_dump(mode="json")
    payload["scene"]["updated_at"] = datetime.now(UTC).isoformat()
    return payload


def apply_draft(scene: db_models.Scene, payload: dict) -> None:
    """Make ``payload`` the scene's working spec and sync the denormalized columns."""
    scene.draft_spec_json = payload
    scene.title = payload["scene"]["title"]
    scene.overarching_prompt = payload["scene"].get("overarching_prompt") or ""
    scene.style_preset = payload["scene"].get("style_preset") or "default"
    scene.updated_at = datetime.now(UTC)


def initial_scene_spec(scene: db_models.Scene) -> dict:
    initial = SceneSpec.model_validate(
        {
            "schema_version": "0.1.0",
            "scene": {
                "id": scene.id,
                "title": scene.title,
                "overarching_prompt": scene.overarching_prompt,
                "negative_prompt": "",
                "style_preset": scene.style_preset,
            },
            "layers": [
                {
                    "id": generate_id("layer"),
                    "type": "BACKGROUND",
                    "name": "Background",
                    "order": 1,
                    "visible": True,
                    "locked": False,
                    "metadata": {},
                },
                {
                    "id": generate_id("layer"),
                    "type": "OBJECT",
                    "name": "Objects",
                    "order": 2,
                    "visible": True,
                    "locked": False,
                    "metadata": {},
                },
                {
                    "id": generate_id("layer"),
                    "type": "COMPOSITE",
                    "name": "Composite",
                    "order": 3,
                    "visible": True,
                    "locked": False,
                    "metadata": {},
                },
            ],
            "objects": [],
            "relations": [],
            "artifacts": [],
            "jobs": [],
            "zones": [],
            "constraints": [],
            "settings": {
                "units": "px",
                "canvas": {"width": 820, "height": 520, "background_color": "transparent"},
                "defaults": {
                    "seed_policy": scene.seed_policy,
                    "sampler": "default",
                    "steps": 30,
                    "cfg_scale": 7.0,
                    "refine_strength": 0.25,
                    "palette_preset": "balanced_warm",
                    "lighting_profile": "soft_indoor",
                    "harmonization_strength": 0.6,
                },
                "models": {
                    "sketch_adapter": "fake_sketch_v1",
                    "object_render_adapter": "fake_object_v1",
                    "composite_adapter": "simple_alpha_v1",
                    "zone_adapter": "simple_zone_v1",
                },
            },
            "history": {"scene_version": 0, "notes": ""},
        }
    )
    return initial.model_dump(mode="json")
