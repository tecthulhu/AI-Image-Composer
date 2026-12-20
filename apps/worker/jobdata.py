"""Reading job input and scene-spec payloads (plain dicts from the job row)."""

from apps.api.db import models as db_models
from apps.api.models.scenespec import MAX_CANVAS_SIDE


def to_float(value: object, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def to_int(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def append_job_log(job: db_models.Job, message: str) -> None:
    logs = list(job.logs_json or [])
    logs.append(message)
    job.logs_json = logs


def extract_scene_spec(job: db_models.Job) -> dict[str, object] | None:
    payload = job.input_json or {}
    if not isinstance(payload, dict):
        return None
    scene_spec = payload.get("scene_spec")
    if not isinstance(scene_spec, dict):
        return None
    return scene_spec


def job_input(job: db_models.Job) -> dict[str, object]:
    payload = job.input_json
    if isinstance(payload, dict):
        return payload
    return {}


def target_object_id(input_payload: object) -> str | None:
    if not isinstance(input_payload, dict):
        return None
    value = input_payload.get("target_object_id")
    if isinstance(value, str) and value:
        return value
    return None


def resolve_canvas_size(scene_spec: dict[str, object]) -> tuple[int, int]:
    default_width = 820
    default_height = 520

    settings = scene_spec.get("settings")
    if not isinstance(settings, dict):
        return default_width, default_height

    canvas = settings.get("canvas")
    if not isinstance(canvas, dict):
        return default_width, default_height

    # The API bounds stored specs; clamp again so the worker never trusts raw input.
    width = min(MAX_CANVAS_SIDE, max(1, to_int(canvas.get("width"), default_width)))
    height = min(MAX_CANVAS_SIDE, max(1, to_int(canvas.get("height"), default_height)))
    return width, height


def ordered_visible_objects(scene_spec: dict[str, object]) -> list[dict[str, object]]:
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
        visible_layer_order[layer_id] = to_float(layer.get("order"), 0)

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
                to_float(transform.get("z_index"), 0),
                {
                    "id": object_id,
                    "x": to_float(transform.get("x"), 0),
                    "y": to_float(transform.get("y"), 0),
                    "scale_x": max(0.05, to_float(transform.get("scale_x"), 1)),
                    "scale_y": max(0.05, to_float(transform.get("scale_y"), 1)),
                    "rotation_deg": to_float(transform.get("rotation_deg"), 0),
                    "width": max(1, to_int(transform.get("width"), 120)),
                    "height": max(1, to_int(transform.get("height"), 84)),
                },
            )
        )

    sortable.sort(key=lambda entry: (entry[0], entry[1]))
    return [entry[2] for entry in sortable]


def zone_relation_ids(scene_spec: dict[str, object], object_ids: set[str]) -> list[str]:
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
