import argparse
import logging
import math
import os
import signal
import threading
from enum import StrEnum
from io import BytesIO

from apps.api.db import models as db_models
from apps.api.db.session import get_session_local
from apps.api.models.scenespec import MAX_CANVAS_SIDE, MAX_OBJECT_SIDE
from apps.api.services.artifact_store import LocalArtifactStore
from apps.worker.fake_adapters import render_placeholder_png
from apps.worker.job_queue import (
    LeaseKeeper,
    QueueSettings,
    RetryableJobError,
    claim_next_job,
    complete_job,
    default_worker_id,
    fail_job,
    reap_expired_leases,
)
from apps.worker.model_adapters import resolve_adapter
from PIL import Image, ImageFilter
from sqlalchemy import desc, select
from sqlalchemy.orm import Session


def _configure_worker_logger() -> logging.Logger:
    level_name = os.getenv("AIIC_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    root_logger = logging.getLogger()
    if not root_logger.handlers:
        logging.basicConfig(
            level=level,
            format="%(asctime)s level=%(levelname)s service=worker event=%(message)s",
        )
    logger = logging.getLogger("aiic.worker")
    logger.setLevel(level)
    return logger


worker_logger = _configure_worker_logger()
WORKER_ID = default_worker_id()
_artifact_store: LocalArtifactStore | None = None
PALETTE_TINTS: dict[str, tuple[int, int, int]] = {
    "balanced_warm": (226, 189, 152),
    "vibrant_pop": (230, 176, 214),
    "muted_cinematic": (168, 174, 189),
    "pastel_soft": (221, 206, 228),
    "nocturne_cool": (132, 162, 208),
}
LIGHTING_TINTS: dict[str, tuple[int, int, int]] = {
    "soft_indoor": (245, 218, 188),
    "golden_hour": (255, 198, 142),
    "studio_even": (226, 232, 239),
    "night_neon": (153, 176, 255),
}


def get_artifact_store() -> LocalArtifactStore:
    global _artifact_store
    if _artifact_store is None:
        _artifact_store = LocalArtifactStore.from_env()
    return _artifact_store


def run_once() -> None:
    worker_logger.info("worker_heartbeat status=ok")


def _append_job_log(job: db_models.Job, message: str) -> None:
    logs = list(job.logs_json or [])
    logs.append(message)
    job.logs_json = logs


def _to_float(value: object, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _extract_scene_spec(job: db_models.Job) -> dict[str, object] | None:
    payload = job.input_json or {}
    if not isinstance(payload, dict):
        return None
    scene_spec = payload.get("scene_spec")
    if not isinstance(scene_spec, dict):
        return None
    return scene_spec


def _target_object_id(input_payload: object) -> str | None:
    if not isinstance(input_payload, dict):
        return None
    value = input_payload.get("target_object_id")
    if isinstance(value, str) and value:
        return value
    return None


def _latest_object_artifacts(db: Session, scene_id: str) -> tuple[dict[str, str], dict[str, str]]:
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
        object_id = _target_object_id(candidate.input_json)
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


def _resolve_canvas_size(scene_spec: dict[str, object]) -> tuple[int, int]:
    default_width = 820
    default_height = 520

    settings = scene_spec.get("settings")
    if not isinstance(settings, dict):
        return default_width, default_height

    canvas = settings.get("canvas")
    if not isinstance(canvas, dict):
        return default_width, default_height

    # The API bounds stored specs; clamp again so the worker never trusts raw input.
    width = min(MAX_CANVAS_SIDE, max(1, _to_int(canvas.get("width"), default_width)))
    height = min(MAX_CANVAS_SIDE, max(1, _to_int(canvas.get("height"), default_height)))
    return width, height


def _ordered_visible_objects(scene_spec: dict[str, object]) -> list[dict[str, object]]:
    layers = scene_spec.get("layers")
    objects = scene_spec.get("objects")
    if not isinstance(layers, list) or not isinstance(objects, list):
        return []

    visible_layer_order: dict[str, float] = {}
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        if layer.get("visible") is False:
            continue
        layer_id = layer.get("id")
        if not isinstance(layer_id, str) or not layer_id:
            continue
        visible_layer_order[layer_id] = _to_float(layer.get("order"), 0)

    sortable: list[tuple[float, float, dict[str, object]]] = []
    for object_payload in objects:
        if not isinstance(object_payload, dict):
            continue
        object_id = object_payload.get("id")
        layer_id = object_payload.get("layer_id")
        if not isinstance(object_id, str) or not isinstance(layer_id, str):
            continue
        if layer_id not in visible_layer_order:
            continue

        transform = object_payload.get("transform")
        if not isinstance(transform, dict):
            transform = {}

        sortable.append(
            (
                visible_layer_order[layer_id],
                _to_float(transform.get("z_index"), 0),
                {
                    "id": object_id,
                    "x": _to_float(transform.get("x"), 0),
                    "y": _to_float(transform.get("y"), 0),
                    "scale_x": max(0.05, _to_float(transform.get("scale_x"), 1)),
                    "scale_y": max(0.05, _to_float(transform.get("scale_y"), 1)),
                    "rotation_deg": _to_float(transform.get("rotation_deg"), 0),
                    "width": max(1, _to_int(transform.get("width"), 120)),
                    "height": max(1, _to_int(transform.get("height"), 84)),
                },
            )
        )

    sortable.sort(key=lambda entry: (entry[0], entry[1]))
    return [entry[2] for entry in sortable]


def _object_render_size(object_payload: dict[str, object]) -> tuple[int, int]:
    """Rendered (scaled) size of an object in canvas pixels, bounded."""
    width = _to_float(object_payload.get("width"), 120) * _to_float(
        object_payload.get("scale_x"), 1
    )
    height = _to_float(object_payload.get("height"), 84) * _to_float(
        object_payload.get("scale_y"), 1
    )
    return (
        min(MAX_OBJECT_SIDE, max(1, int(round(width)))),
        min(MAX_OBJECT_SIDE, max(1, int(round(height)))),
    )


def _object_footprint(object_payload: dict[str, object]) -> tuple[int, int, int, int]:
    """Canvas-space bounding box (x, y, w, h) of an object as rendered: scaled, then
    rotated about its center. Used both to place objects and to pick zone members."""
    width, height = _object_render_size(object_payload)
    center_x = _to_float(object_payload.get("x"), 0) + width / 2
    center_y = _to_float(object_payload.get("y"), 0) + height / 2
    theta = math.radians(_to_float(object_payload.get("rotation_deg"), 0))
    box_w = abs(width * math.cos(theta)) + abs(height * math.sin(theta))
    box_h = abs(width * math.sin(theta)) + abs(height * math.cos(theta))
    eps = 1e-6  # cos(90deg) is ~6e-17, not 0: don't let float noise round a side up
    return (
        int(math.floor(center_x - box_w / 2 + eps)),
        int(math.floor(center_y - box_h / 2 + eps)),
        max(1, int(math.ceil(box_w - eps))),
        max(1, int(math.ceil(box_h - eps))),
    )


def _composite_at(canvas: Image.Image, image: Image.Image, x: int, y: int) -> None:
    """Alpha-composite ``image`` over ``canvas`` at (x, y), clipped to the canvas.

    Uses the Porter-Duff "over" operator. ``Image.paste(img, pos, img)`` (used before)
    blends the alpha channel linearly, darkening semi-transparent edges and halving
    alpha on transparent backgrounds.
    """
    left, top = max(0, -x), max(0, -y)
    right = min(image.width, canvas.width - x)
    bottom = min(image.height, canvas.height - y)
    if right <= left or bottom <= top:
        return
    canvas.alpha_composite(image, dest=(x + left, y + top), source=(left, top, right, bottom))


def _place_object(
    canvas: Image.Image,
    rgba_image: Image.Image,
    object_payload: dict[str, object],
    origin: tuple[int, int] = (0, 0),
) -> None:
    """Scale, rotate and composite an object's artifact onto ``canvas``, whose top-left
    sits at ``origin`` in scene coordinates (non-zero for zone canvases)."""
    width, height = _object_render_size(object_payload)
    resized = rgba_image.resize((width, height), Image.Resampling.BICUBIC)
    rotation_deg = _to_float(object_payload.get("rotation_deg"), 0)
    placed = (
        resized.rotate(-rotation_deg, expand=True, resample=Image.Resampling.BICUBIC)
        if rotation_deg
        else resized
    )
    center_x = _to_float(object_payload.get("x"), 0) + width / 2
    center_y = _to_float(object_payload.get("y"), 0) + height / 2
    _composite_at(
        canvas,
        placed,
        int(round(center_x - placed.width / 2 - origin[0])),
        int(round(center_y - placed.height / 2 - origin[1])),
    )


def _render_final_composite(db: Session, job: db_models.Job) -> tuple[bytes, int, int, int]:
    scene_spec = _extract_scene_spec(job)
    if scene_spec is None:
        fallback = render_placeholder_png(
            job_type=job.job_type, scene_id=job.scene_id, job_id=job.id
        )
        return fallback.png_bytes, fallback.width, fallback.height, 0

    width, height = _resolve_canvas_size(scene_spec)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    artifact_store = get_artifact_store()
    latest_render_by_object, latest_sketch_by_object = _latest_object_artifacts(db, job.scene_id)
    composed_objects = 0

    for object_payload in _ordered_visible_objects(scene_spec):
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
            _append_job_log(job, f"Skipping missing artifact {artifact_id} for object {object_id}")
            continue

        try:
            with Image.open(stored_artifact.file_path) as source_image:
                rgba_image = source_image.convert("RGBA")
        except Exception as exc:
            _append_job_log(job, f"Failed to decode artifact {artifact_id}: {exc}")
            continue

        _place_object(canvas, rgba_image, object_payload)
        composed_objects += 1

    output = BytesIO()
    canvas.save(output, format="PNG")
    return output.getvalue(), width, height, composed_objects


def _input_payload(job: db_models.Job) -> dict[str, object]:
    payload = job.input_json
    if isinstance(payload, dict):
        return payload
    return {}


def _zone_bounds(
    zone_payload: dict[str, object], canvas_width: int, canvas_height: int
) -> tuple[int, int, int, int]:
    shape = zone_payload.get("shape")
    if not isinstance(shape, dict):
        return (0, 0, 1, 1)

    shape_type = shape.get("type")
    if shape_type == "lasso":
        points = shape.get("points")
        if isinstance(points, list):
            valid_points = [
                (_to_float(point.get("x"), 0), _to_float(point.get("y"), 0))
                for point in points
                if isinstance(point, dict)
            ]
            if len(valid_points) >= 3:
                xs = [point[0] for point in valid_points]
                ys = [point[1] for point in valid_points]
                min_x = int(max(0, min(xs)))
                min_y = int(max(0, min(ys)))
                max_x = int(min(canvas_width, max(xs)))
                max_y = int(min(canvas_height, max(ys)))
                return (
                    min_x,
                    min_y,
                    max(1, max_x - min_x),
                    max(1, max_y - min_y),
                )

    raw_x = _to_int(shape.get("x"), 0)
    raw_y = _to_int(shape.get("y"), 0)
    left = min(max(0, raw_x), max(0, canvas_width - 1))
    top = min(max(0, raw_y), max(0, canvas_height - 1))
    right = min(canvas_width, raw_x + max(1, _to_int(shape.get("width"), 1)))
    bottom = min(canvas_height, raw_y + max(1, _to_int(shape.get("height"), 1)))
    return (left, top, max(1, right - left), max(1, bottom - top))


def _intersects(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by


def _infer_zone_object_ids(
    zone_bounds: tuple[int, int, int, int],
    ordered_objects: list[dict[str, object]],
) -> list[str]:
    included: list[str] = []
    for object_payload in ordered_objects:
        object_id = object_payload.get("id")
        if not isinstance(object_id, str):
            continue
        if _intersects(zone_bounds, _object_footprint(object_payload)):
            included.append(object_id)
    return included


def _zone_relation_ids(scene_spec: dict[str, object], object_ids: set[str]) -> list[str]:
    relation_ids: list[str] = []
    relations = scene_spec.get("relations")
    if not isinstance(relations, list):
        return relation_ids

    for relation in relations:
        if not isinstance(relation, dict):
            continue
        relation_id = relation.get("id")
        subject = relation.get("subject_object_id")
        object_ref = relation.get("object_object_id")
        if (
            isinstance(relation_id, str)
            and isinstance(subject, str)
            and isinstance(object_ref, str)
            and subject in object_ids
            and object_ref in object_ids
        ):
            relation_ids.append(relation_id)

    return relation_ids


def _image_to_png_bytes(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _render_zone_composite(
    db: Session,
    job: db_models.Job,
) -> tuple[bytes, int, int, dict[str, object], list[dict[str, object]]]:
    scene_spec = _extract_scene_spec(job)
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

    width, height = _resolve_canvas_size(scene_spec)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    artifact_store = get_artifact_store()
    latest_render_by_object, latest_sketch_by_object = _latest_object_artifacts(db, job.scene_id)
    ordered_objects = _ordered_visible_objects(scene_spec)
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

        zone_x, zone_y, zone_width, zone_height = _zone_bounds(zone_payload, width, height)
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
            zone_object_ids = _infer_zone_object_ids(
                (zone_x, zone_y, zone_width, zone_height), ordered_objects
            )
        zone_object_set = set(zone_object_ids)
        relation_ids = _zone_relation_ids(scene_spec, zone_object_set)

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
                _append_job_log(
                    job, f"Zone {zone_id}: missing artifact {artifact_id} for object {object_id}"
                )
                continue

            try:
                with Image.open(stored_artifact.file_path) as source_image:
                    rgba_image = source_image.convert("RGBA")
            except Exception as exc:
                _append_job_log(
                    job, f"Zone {zone_id}: failed to decode artifact {artifact_id}: {exc}"
                )
                continue

            _place_object(zone_canvas, rgba_image, object_payload, origin=(zone_x, zone_y))
            rendered_object_count += 1

        _composite_at(canvas, zone_canvas, zone_x, zone_y)
        composed_zone_count += 1
        _append_job_log(
            job,
            (
                f"Zone {zone_name} ({zone_id}) rendered with {rendered_object_count} "
                f"object(s) and {len(relation_ids)} relation(s)"
            ),
        )

        zone_artifacts.append(
            {
                "png_bytes": _image_to_png_bytes(zone_canvas),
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
        _image_to_png_bytes(canvas),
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


def _latest_scene_artifact_for_job_types(
    db: Session,
    scene_id: str,
    job_types: list[str],
) -> str | None:
    stmt = (
        select(db_models.Job)
        .where(
            db_models.Job.scene_id == scene_id,
            db_models.Job.status == "SUCCEEDED",
            db_models.Job.job_type.in_(job_types),
        )
        .order_by(desc(db_models.Job.created_at))
    )
    jobs = db.execute(stmt).scalars().all()
    for candidate in jobs:
        outputs = candidate.output_artifact_ids or []
        artifact_id = outputs[0] if isinstance(outputs, list) and outputs else None
        if isinstance(artifact_id, str) and artifact_id:
            return artifact_id
    return None


def _refine_strength(scene_spec: dict[str, object] | None) -> float:
    if not isinstance(scene_spec, dict):
        return 0.25
    settings = scene_spec.get("settings")
    if not isinstance(settings, dict):
        return 0.25
    defaults = settings.get("defaults")
    if not isinstance(defaults, dict):
        return 0.25
    return min(1.0, max(0.0, _to_float(defaults.get("refine_strength"), 0.25)))


def _style_harmonization_settings(scene_spec: dict[str, object] | None) -> tuple[str, str, float]:
    if not isinstance(scene_spec, dict):
        return "balanced_warm", "soft_indoor", 0.6
    settings = scene_spec.get("settings")
    if not isinstance(settings, dict):
        return "balanced_warm", "soft_indoor", 0.6
    defaults = settings.get("defaults")
    if not isinstance(defaults, dict):
        return "balanced_warm", "soft_indoor", 0.6

    palette_preset = defaults.get("palette_preset")
    if not isinstance(palette_preset, str) or not palette_preset:
        palette_preset = "balanced_warm"

    lighting_profile = defaults.get("lighting_profile")
    if not isinstance(lighting_profile, str) or not lighting_profile:
        lighting_profile = "soft_indoor"

    harmonization_strength = min(
        1.0,
        max(0.0, _to_float(defaults.get("harmonization_strength"), 0.6)),
    )
    return palette_preset, lighting_profile, harmonization_strength


def _refine_image(
    source_image: Image.Image,
    *,
    strength: float,
    palette_preset: str,
    lighting_profile: str,
    harmonization_strength: float,
) -> Image.Image:
    """Seam-softening + palette/lighting harmonization pass (RGBA in, RGBA out)."""
    blur_radius = max(0.5, 2.4 * strength)
    # Blur premultiplied so transparent pixels' (black) color doesn't bleed into edges.
    softened = (
        source_image.convert("RGBa")
        .filter(ImageFilter.GaussianBlur(radius=blur_radius))
        .convert("RGBA")
    )
    blend_alpha = min(0.6, max(0.08, 0.55 * strength))
    blended = Image.blend(source_image, softened, blend_alpha)

    # Tint and sharpen color only. Blending with opaque overlays used to raise the
    # alpha of transparent areas, fogging them.
    alpha = blended.getchannel("A")
    colorized = blended.convert("RGB")
    palette_tint = PALETTE_TINTS.get(palette_preset)
    if palette_tint and harmonization_strength > 0:
        tint_overlay = Image.new("RGB", blended.size, palette_tint)
        tint_alpha = min(0.35, max(0.0, 0.08 + (0.2 * harmonization_strength)))
        colorized = Image.blend(colorized, tint_overlay, tint_alpha)

    lighting_tint = LIGHTING_TINTS.get(lighting_profile)
    if lighting_tint and harmonization_strength > 0:
        light_overlay = Image.new("RGB", blended.size, lighting_tint)
        light_alpha = min(0.2, max(0.0, 0.04 + (0.12 * harmonization_strength)))
        colorized = Image.blend(colorized, light_overlay, light_alpha)

    refined = colorized.filter(
        ImageFilter.UnsharpMask(radius=1.2, percent=max(40, int(60 + 90 * strength)), threshold=3)
    )
    refined.putalpha(alpha)
    return refined


def _render_refinement_pass(
    db: Session,
    job: db_models.Job,
) -> tuple[bytes, int, int, dict[str, object]]:
    scene_spec = _extract_scene_spec(job)
    input_payload = _input_payload(job)
    source_artifact_id = input_payload.get("source_artifact_id")
    if not isinstance(source_artifact_id, str) or not source_artifact_id:
        # Refine the latest composite, never a previous refine: re-refining compounded
        # blur and tint on every run.
        source_artifact_id = _latest_scene_artifact_for_job_types(
            db,
            job.scene_id,
            ["ZONE_RENDER", "FINAL_COMPOSITE"],
        )

    strength = _refine_strength(scene_spec)
    palette_preset, lighting_profile, harmonization_strength = _style_harmonization_settings(
        scene_spec
    )
    source_image: Image.Image | None = None

    if source_artifact_id:
        stored_artifact = get_artifact_store().get(source_artifact_id)
        if stored_artifact is not None:
            with Image.open(stored_artifact.file_path) as source:
                source_image = source.convert("RGBA")

    if source_image is None:
        if scene_spec is not None:
            fallback_png, width, height, _ = _render_final_composite(db, job)
            with Image.open(BytesIO(fallback_png)) as fallback:
                source_image = fallback.convert("RGBA")
            source_artifact_id = "generated_fallback_composite"
        else:
            fallback = render_placeholder_png(
                job_type="FINAL_COMPOSITE", scene_id=job.scene_id, job_id=job.id
            )
            with Image.open(BytesIO(fallback.png_bytes)) as fallback_image:
                source_image = fallback_image.convert("RGBA")
            source_artifact_id = "generated_fallback_placeholder"

    refined = _refine_image(
        source_image,
        strength=strength,
        palette_preset=palette_preset,
        lighting_profile=lighting_profile,
        harmonization_strength=harmonization_strength,
    )

    return (
        _image_to_png_bytes(refined),
        refined.width,
        refined.height,
        {
            "adapter": "simple_refine_v1",
            "job_id": job.id,
            "source_artifact_id": source_artifact_id,
            "refine_strength": round(strength, 2),
            "palette_preset": palette_preset,
            "lighting_profile": lighting_profile,
            "harmonization_strength": round(harmonization_strength, 2),
            "seam_reduction": "gaussian_blend_unsharp",
        },
    )


def _persist_artifact(
    db: Session,
    job: db_models.Job,
    png_bytes: bytes,
    subtype: str,
    width: int,
    height: int,
    metadata_json: dict[str, object],
) -> str:
    artifact_store = get_artifact_store()
    artifact_record = artifact_store.create(
        data=png_bytes,
        filename=f"{job.id}.png",
        content_type="image/png",
        scene_id=job.scene_id,
        artifact_type="IMAGE",
        subtype=subtype,
    )

    artifact = db_models.Artifact(
        id=artifact_record.id,
        scene_id=job.scene_id,
        type="IMAGE",
        subtype=subtype,
        uri=artifact_record.uri,
        width=width,
        height=height,
        format="png",
        metadata_json=metadata_json,
    )
    db.add(artifact)
    return artifact.id


def _load_artifact_bytes(artifact_id: str) -> bytes | None:
    """Artifact payload for renderers (e.g. a selected wireframe), checksum-verified."""
    try:
        stored = get_artifact_store().get(artifact_id)
    except Exception as exc:
        worker_logger.warning(
            "worker_artifact_load_failed artifact_id=%s error=%s", artifact_id, exc
        )
        return None
    return None if stored is None else stored.file_path.read_bytes()


def _render_model_adapter_job(
    job: db_models.Job,
) -> tuple[bytes, int, int, str, dict[str, object], bytes | None, str | None]:
    adapter = resolve_adapter(job.job_type)
    result = adapter.render(
        scene_id=job.scene_id,
        job_id=job.id,
        input_payload=job.input_json or {},
        load_artifact=_load_artifact_bytes,
    )
    metadata = {
        **result.metadata,
        "adapter": result.adapter_name,
        "job_id": job.id,
    }
    return (
        result.png_bytes,
        result.width,
        result.height,
        result.subtype,
        metadata,
        result.mask_png_bytes,
        result.mask_subtype,
    )


def _execute_job(db: Session, job: db_models.Job, written_artifact_ids: list[str]) -> list[str]:
    """Render a claimed job and stage its artifacts in ``db``. Returns output artifact ids.

    Every artifact file written is recorded in ``written_artifact_ids`` as soon as it
    exists, so the caller can delete the files if the attempt does not commit.
    """

    def persist(**kwargs: object) -> str:
        artifact_id = _persist_artifact(db=db, job=job, **kwargs)  # type: ignore[arg-type]
        written_artifact_ids.append(artifact_id)
        return artifact_id

    _append_job_log(job, f"Processing job {job.id} ({job.job_type})")

    mask_png: bytes | None = None
    mask_subtype: str | None = None
    extra_artifact_ids: list[str] = []

    if job.job_type == "FINAL_COMPOSITE":
        composite_png, width, height, composed_objects = _render_final_composite(db=db, job=job)
        subtype = "COMPOSITE"
        metadata_json: dict[str, object] = {
            "adapter": "simple_alpha_v1",
            "job_id": job.id,
            "composed_object_count": composed_objects,
        }
        _append_job_log(job, f"Composited {composed_objects} object artifact(s)")
        _append_job_log(job, "Final composite rendered via simple alpha pass")
    elif job.job_type == "ZONE_RENDER":
        (
            composite_png,
            width,
            height,
            metadata_json,
            zone_artifacts,
        ) = _render_zone_composite(db=db, job=job)
        subtype = "COMPOSITE"
        for zone_artifact in zone_artifacts:
            zone_artifact_id = persist(
                png_bytes=zone_artifact["png_bytes"],
                subtype=str(zone_artifact["subtype"]),
                width=_to_int(zone_artifact["width"], 1),
                height=_to_int(zone_artifact["height"], 1),
                metadata_json=zone_artifact["metadata"]
                if isinstance(zone_artifact["metadata"], dict)
                else {},
            )
            extra_artifact_ids.append(zone_artifact_id)
        _append_job_log(job, f"Generated {len(extra_artifact_ids)} zone artifact(s)")
        _append_job_log(job, "Zone render pipeline stitched zones into composite")
    elif job.job_type == "REFINE":
        composite_png, width, height, metadata_json = _render_refinement_pass(db=db, job=job)
        subtype = "REFINED"
        _append_job_log(
            job,
            "Refinement pass applied at strength "
            f"{metadata_json.get('refine_strength')} "
            f"(palette={metadata_json.get('palette_preset')}, "
            f"lighting={metadata_json.get('lighting_profile')}, "
            f"harmonization={metadata_json.get('harmonization_strength')})",
        )
    else:
        (
            composite_png,
            width,
            height,
            subtype,
            metadata_json,
            mask_png,
            mask_subtype,
        ) = _render_model_adapter_job(job)
        _append_job_log(job, f"Rendered via adapter {metadata_json['adapter']}")

    artifact_id = persist(
        png_bytes=composite_png,
        subtype=subtype,
        width=width,
        height=height,
        metadata_json=metadata_json,
    )
    output_artifact_ids = [artifact_id, *extra_artifact_ids]
    if mask_png and mask_subtype:
        mask_artifact_id = persist(
            png_bytes=mask_png,
            subtype=mask_subtype,
            width=width,
            height=height,
            metadata_json={
                "adapter": metadata_json.get("adapter"),
                "job_id": job.id,
                "kind": "mask",
            },
        )
        output_artifact_ids.append(mask_artifact_id)
        _append_job_log(job, f"Generated mask artifact {mask_artifact_id}")
    _append_job_log(job, f"Generated artifact {artifact_id}")
    return output_artifact_ids


class JobOutcome(StrEnum):
    IDLE = "idle"  # nothing ready to claim
    SUCCEEDED = "succeeded"
    RETRYING = "retrying"  # attempt failed, job re-queued with backoff
    FAILED = "failed"  # attempt failed, job is terminal
    LEASE_LOST = "lease_lost"  # another worker/reaper took the job; our result discarded
    ERROR = "error"  # infrastructure problem (e.g. database unavailable)


def _safe_rollback(db: Session) -> None:
    try:
        db.rollback()
    except Exception as rollback_exc:
        worker_logger.warning("worker_rollback_failed error=%s", rollback_exc)


def _discard_artifact_files(artifact_ids: list[str]) -> None:
    if not artifact_ids:
        return
    store = get_artifact_store()
    for artifact_id in artifact_ids:
        try:
            store.delete(artifact_id)
        except Exception as exc:
            worker_logger.warning(
                "worker_artifact_cleanup_failed artifact_id=%s error=%s", artifact_id, exc
            )


def process_next_job(
    *, settings: QueueSettings | None = None, worker_id: str | None = None
) -> JobOutcome:
    """Reap expired leases, then claim and process at most one job."""
    settings = settings or QueueSettings.from_env()
    worker_id = worker_id or WORKER_ID
    session_local = get_session_local()
    db = session_local()
    try:
        try:
            reaped = reap_expired_leases(db, settings=settings)
            if reaped:
                worker_logger.warning("worker_reaped_expired_leases job_ids=%s", ",".join(reaped))
            job = claim_next_job(db, worker_id=worker_id, settings=settings)
        except Exception as exc:
            _safe_rollback(db)
            worker_logger.exception("worker_claim_error error=%s", exc)
            return JobOutcome.ERROR

        if job is None:
            worker_logger.debug("worker_queue_empty")
            return JobOutcome.IDLE

        # From here the job row is only written through fenced UPDATEs (job_queue);
        # detach it so local log/field changes are never flushed implicitly.
        db.expunge(job)
        written: list[str] = []
        with LeaseKeeper(
            session_local, job_id=job.id, worker_id=worker_id, settings=settings
        ) as lease:
            try:
                output_ids = _execute_job(db, job, written)
            except Exception as exc:
                _safe_rollback(db)
                _discard_artifact_files(written)
                retryable = isinstance(exc, RetryableJobError)
                try:
                    status = fail_job(
                        db,
                        job_id=job.id,
                        worker_id=worker_id,
                        attempts=job.attempts,
                        max_attempts=job.max_attempts,
                        error=str(exc) or exc.__class__.__name__,
                        logs=list(job.logs_json or []),
                        retryable=retryable,
                        settings=settings,
                    )
                except Exception as update_exc:
                    _safe_rollback(db)
                    worker_logger.warning(
                        "worker_failed_status_update_error job_id=%s error=%s",
                        job.id,
                        update_exc,
                    )
                    return JobOutcome.ERROR
                worker_logger.warning(
                    "worker_job_error job_id=%s scene_id=%s attempt=%s/%s retryable=%s "
                    "status=%s error=%s",
                    job.id,
                    job.scene_id,
                    job.attempts,
                    job.max_attempts,
                    retryable,
                    status,
                    exc,
                    exc_info=not retryable,
                )
                if status is None:
                    return JobOutcome.LEASE_LOST
                return JobOutcome.RETRYING if status == "QUEUED" else JobOutcome.FAILED

            _append_job_log(job, "Job completed successfully")
            committed = not lease.lost.is_set() and complete_job(
                db,
                job_id=job.id,
                worker_id=worker_id,
                output_artifact_ids=output_ids,
                logs=list(job.logs_json or []),
            )
        if not committed:
            _safe_rollback(db)
            _discard_artifact_files(written)
            worker_logger.warning(
                "worker_lease_lost job_id=%s; result discarded (job was re-queued)", job.id
            )
            return JobOutcome.LEASE_LOST

        worker_logger.info("worker_job_processed job_id=%s scene_id=%s", job.id, job.scene_id)
        return JobOutcome.SUCCEEDED
    finally:
        try:
            db.close()
        except Exception as close_exc:
            worker_logger.warning("worker_session_close_failed error=%s", close_exc)


def process_one_job() -> bool:
    """Process at most one job. True only if a job ran and succeeded."""
    return process_next_job() is JobOutcome.SUCCEEDED


def run_forever(
    interval_seconds: int = 10,
    poll_jobs: bool = False,
    stop_event: threading.Event | None = None,
) -> None:
    """Poll for jobs until ``stop_event`` is set.

    Ready jobs are processed back to back; the worker sleeps only when idle. A stop
    request lets the current job finish (its lease covers it if the process is
    killed anyway) and then exits.
    """
    stop = stop_event or threading.Event()
    settings = QueueSettings.from_env()
    worker_logger.info(
        "worker_started worker_id=%s lease_seconds=%s", WORKER_ID, settings.lease_seconds
    )
    while not stop.is_set():
        run_once()
        if poll_jobs:
            while not stop.is_set():
                outcome = process_next_job(settings=settings)
                if outcome in (JobOutcome.IDLE, JobOutcome.ERROR):
                    break
        stop.wait(interval_seconds)
    worker_logger.info("worker_stopped worker_id=%s", WORKER_ID)


def _install_stop_handlers(stop: threading.Event) -> None:
    def request_stop(signum: int, _frame: object) -> None:
        worker_logger.info(
            "worker_shutdown_requested signal=%s; finishing current job",
            signal.Signals(signum).name,
        )
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AI Image Composer worker")
    parser.add_argument("--once", action="store_true", help="Run one heartbeat and exit")
    parser.add_argument(
        "--run-job-once", action="store_true", help="Claim and process one queued job"
    )
    parser.add_argument(
        "--poll-jobs", action="store_true", help="Poll for queued jobs while running"
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=10,
        help="Seconds to sleep when the queue is idle",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.once:
        run_once()
        return
    if args.run_job_once:
        process_one_job()
        return
    stop = threading.Event()
    _install_stop_handlers(stop)
    run_forever(interval_seconds=args.interval, poll_jobs=args.poll_jobs, stop_event=stop)


if __name__ == "__main__":
    main()
