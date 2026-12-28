"""ZONE_RENDER: composite each zone's objects separately, then stitch the zones."""

from apps.api.db import models as db_models
from apps.api.services.artifact_store import LocalArtifactStore
from apps.worker.fake_adapters import render_placeholder_png
from apps.worker.handlers.composite import latest_object_artifacts
from apps.worker.imaging import (
    composite_at,
    image_to_png_bytes,
    infer_zone_object_ids,
    open_image,
    place_object,
    zone_bounds,
)
from apps.worker.jobdata import (
    append_job_log,
    extract_scene_spec,
    ordered_visible_objects,
    resolve_canvas_size,
    zone_relation_ids,
)
from PIL import Image
from sqlalchemy.orm import Session


def render_zone_composite(
    db: Session,
    job: db_models.Job,
    store: LocalArtifactStore,
) -> tuple[bytes, int, int, dict[str, object], list[dict[str, object]]]:
    scene_spec = extract_scene_spec(job)
    if scene_spec is None:
        fallback = render_placeholder_png(
            job_type=job.job_type, scene_id=job.scene_id, job_id=job.id
        )
        return (
            fallback.png_bytes,
            fallback.width,
            fallback.height,
            {"adapter": "simple_zone_v1", "job_id": job.id, "composed_zone_count": 0},
            [],
        )

    width, height = resolve_canvas_size(scene_spec)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    artifact_store = store
    latest_render_by_object, latest_sketch_by_object = latest_object_artifacts(db, job.scene_id)
    ordered_objects = ordered_visible_objects(scene_spec)
    object_by_id = {
        object_payload["id"]: object_payload
        for object_payload in ordered_objects
        if isinstance(object_payload.get("id"), str)
    }
    zones = scene_spec.get("zones")
    if not isinstance(zones, list):
        zones = []

    zone_artifacts: list[dict[str, object]] = []
    composed_zone_count = 0

    for zone_index, zone_payload in enumerate(zones):
        if not isinstance(zone_payload, dict):
            continue

        zone_id = zone_payload.get("id")
        zone_name = zone_payload.get("name")
        if not isinstance(zone_id, str):
            zone_id = f"zone_{zone_index + 1}"
        if not isinstance(zone_name, str):
            zone_name = zone_id

        zone_x, zone_y, zone_width, zone_height = zone_bounds(zone_payload, width, height)
        zone_canvas = Image.new("RGBA", (zone_width, zone_height), (0, 0, 0, 0))

        selection_mode = zone_payload.get("selection_mode")
        included_object_ids = zone_payload.get("included_object_ids")
        if selection_mode == "MANUAL" and isinstance(included_object_ids, list):
            zone_object_ids = [
                object_id
                for object_id in included_object_ids
                if isinstance(object_id, str) and object_id in object_by_id
            ]
        else:
            zone_object_ids = []
        if selection_mode != "MANUAL" or not zone_object_ids:
            zone_object_ids = infer_zone_object_ids(
                (zone_x, zone_y, zone_width, zone_height), ordered_objects
            )
        zone_object_set = set(zone_object_ids)
        relation_ids = zone_relation_ids(scene_spec, zone_object_set)

        rendered_object_count = 0
        for object_payload in ordered_objects:
            object_id = object_payload.get("id")
            if not isinstance(object_id, str) or object_id not in zone_object_set:
                continue

            artifact_id = latest_render_by_object.get(object_id) or latest_sketch_by_object.get(
                object_id
            )
            if artifact_id is None:
                continue

            stored_artifact = artifact_store.get(artifact_id)
            if stored_artifact is None:
                append_job_log(
                    job, f"Zone {zone_id}: missing artifact {artifact_id} for object {object_id}"
                )
                continue

            try:
                with open_image(stored_artifact.file_path) as source_image:
                    rgba_image = source_image.convert("RGBA")
            except Exception as exc:
                append_job_log(
                    job, f"Zone {zone_id}: failed to decode artifact {artifact_id}: {exc}"
                )
                continue

            place_object(zone_canvas, rgba_image, object_payload, origin=(zone_x, zone_y))
            rendered_object_count += 1

        composite_at(canvas, zone_canvas, zone_x, zone_y)
        composed_zone_count += 1
        append_job_log(
            job,
            (
                f"Zone {zone_name} ({zone_id}) rendered with {rendered_object_count} "
                f"object(s) and {len(relation_ids)} relation(s)"
            ),
        )

        zone_artifacts.append(
            {
                "png_bytes": image_to_png_bytes(zone_canvas),
                "width": zone_width,
                "height": zone_height,
                "subtype": "ZONE",
                "metadata": {
                    "adapter": "simple_zone_v1",
                    "job_id": job.id,
                    "zone_id": zone_id,
                    "zone_name": zone_name,
                    "selection_mode": selection_mode if isinstance(selection_mode, str) else "AUTO",
                    "included_object_ids": zone_object_ids,
                    "relation_ids": relation_ids,
                    "rendered_object_count": rendered_object_count,
                },
            }
        )

    return (
        image_to_png_bytes(canvas),
        width,
        height,
        {
            "adapter": "simple_zone_v1",
            "job_id": job.id,
            "composed_zone_count": composed_zone_count,
            "zone_artifact_count": len(zone_artifacts),
        },
        zone_artifacts,
    )
