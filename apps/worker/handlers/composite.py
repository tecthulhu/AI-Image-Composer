"""FINAL_COMPOSITE: alpha-composite the latest object renders in layer order."""

from io import BytesIO

from apps.api.db import models as db_models
from apps.api.services.artifact_store import LocalArtifactStore
from apps.worker.fake_adapters import render_placeholder_png
from apps.worker.imaging import open_image, place_object
from apps.worker.jobdata import (
    append_job_log,
    extract_scene_spec,
    ordered_visible_objects,
    resolve_canvas_size,
    target_object_id,
)
from PIL import Image
from sqlalchemy import desc, select
from sqlalchemy.orm import Session


def latest_object_artifacts(db: Session, scene_id: str) -> tuple[dict[str, str], dict[str, str]]:
    stmt = (
        select(db_models.Job)
        .where(
            db_models.Job.scene_id == scene_id,
            db_models.Job.status == "SUCCEEDED",
            db_models.Job.job_type.in_(["OBJECT_RENDER", "SKETCH"]),
        )
        .order_by(desc(db_models.Job.created_at))
    )
    jobs = db.execute(stmt).scalars().all()

    latest_render_by_object: dict[str, str] = {}
    latest_sketch_by_object: dict[str, str] = {}
    for candidate in jobs:
        object_id = target_object_id(candidate.input_json)
        if object_id is None:
            continue

        outputs = candidate.output_artifact_ids or []
        artifact_id = outputs[0] if isinstance(outputs, list) and outputs else None
        if not isinstance(artifact_id, str) or not artifact_id:
            continue

        if candidate.job_type == "OBJECT_RENDER" and object_id not in latest_render_by_object:
            latest_render_by_object[object_id] = artifact_id
        elif candidate.job_type == "SKETCH" and object_id not in latest_sketch_by_object:
            latest_sketch_by_object[object_id] = artifact_id

    return latest_render_by_object, latest_sketch_by_object


def render_final_composite(
    db: Session, job: db_models.Job, store: LocalArtifactStore
) -> tuple[bytes, int, int, int]:
    scene_spec = extract_scene_spec(job)
    if scene_spec is None:
        fallback = render_placeholder_png(
            job_type=job.job_type, scene_id=job.scene_id, job_id=job.id
        )
        return fallback.png_bytes, fallback.width, fallback.height, 0

    width, height = resolve_canvas_size(scene_spec)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    artifact_store = store
    latest_render_by_object, latest_sketch_by_object = latest_object_artifacts(db, job.scene_id)
    composed_objects = 0

    for object_payload in ordered_visible_objects(scene_spec):
        object_id = object_payload.get("id")
        if not isinstance(object_id, str):
            continue

        artifact_id = latest_render_by_object.get(object_id) or latest_sketch_by_object.get(
            object_id
        )
        if artifact_id is None:
            continue

        stored_artifact = artifact_store.get(artifact_id)
        if stored_artifact is None:
            append_job_log(job, f"Skipping missing artifact {artifact_id} for object {object_id}")
            continue

        try:
            with open_image(stored_artifact.file_path) as source_image:
                rgba_image = source_image.convert("RGBA")
        except Exception as exc:
            append_job_log(job, f"Failed to decode artifact {artifact_id}: {exc}")
            continue

        place_object(canvas, rgba_image, object_payload)
        composed_objects += 1

    output = BytesIO()
    canvas.save(output, format="PNG")
    return output.getvalue(), width, height, composed_objects
