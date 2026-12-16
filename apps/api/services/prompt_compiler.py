from dataclasses import dataclass


@dataclass
class CompiledPrompt:
    text: str
    negative: str
    relation_hints: list[str]


def _text(value: object) -> str:
    if isinstance(value, str):
        return value.strip()
    return ""


# Scene settings are internal knobs; diffusion models respond to plain descriptions.
STYLE_WORDS = {
    "cinematic": "cinematic",
    "photoreal": "photorealistic",
    "illustration": "digital illustration",
    "comic": "comic book style",
    "watercolor": "watercolor painting",
    "pixel_art": "pixel art",
}
PALETTE_WORDS = {
    "balanced_warm": "warm balanced colors",
    "vibrant_pop": "vibrant saturated colors",
    "muted_cinematic": "muted cinematic colors",
    "pastel_soft": "soft pastel colors",
    "nocturne_cool": "cool night tones",
}
LIGHTING_WORDS = {
    "soft_indoor": "soft indoor lighting",
    "golden_hour": "golden hour light",
    "studio_even": "even studio lighting",
    "night_neon": "neon night lighting",
}


def _style_context(scene_spec: dict[str, object], style_preset: str) -> str:
    """Natural-language style description from the style preset and scene defaults.

    (harmonization_strength is a post-processing knob for the refine pass, not a
    prompt concept, so it is not included.)
    """
    settings = scene_spec.get("settings")
    defaults = settings.get("defaults") if isinstance(settings, dict) else None
    defaults_dict = defaults if isinstance(defaults, dict) else {}

    palette = _text(defaults_dict.get("palette_preset"))
    lighting = _text(defaults_dict.get("lighting_profile"))
    words = [
        STYLE_WORDS.get(style_preset, ""),
        PALETTE_WORDS.get(palette, ""),
        LIGHTING_WORDS.get(lighting, ""),
    ]
    return ", ".join(word for word in words if word)


def _other_object_names(
    object_lookup: dict[str, dict[str, object]], target_id: str | None, own_text: str
) -> list[str]:
    """Names of the scene's other objects not mentioned in the target's own prompt.

    Added to an isolated render's negative prompt so other subjects don't leak in.
    """
    own = own_text.lower()
    names: list[str] = []
    for object_id, payload in object_lookup.items():
        name = _text(payload.get("name"))
        if object_id != target_id and name and name.lower() not in own:
            names.append(name.lower())
    return names


def _object_lookup(scene_spec: dict[str, object]) -> dict[str, dict[str, object]]:
    objects = scene_spec.get("objects")
    if not isinstance(objects, list):
        return {}

    lookup: dict[str, dict[str, object]] = {}
    for object_payload in objects:
        if not isinstance(object_payload, dict):
            continue
        object_id = object_payload.get("id")
        if isinstance(object_id, str) and object_id:
            lookup[object_id] = object_payload
    return lookup


def _relation_hints(
    scene_spec: dict[str, object],
    target_object_id: str | None,
    object_lookup: dict[str, dict[str, object]],
) -> list[str]:
    relations = scene_spec.get("relations")
    if not isinstance(relations, list):
        return []

    hints: list[str] = []
    for relation in relations:
        if not isinstance(relation, dict):
            continue
        subject_id = relation.get("subject_object_id")
        object_id = relation.get("object_object_id")
        predicate = _text(relation.get("predicate")).lower()
        if not predicate:
            continue

        if target_object_id and subject_id != target_object_id and object_id != target_object_id:
            continue

        if isinstance(subject_id, str):
            subject_name = _text(object_lookup.get(subject_id, {}).get("name")) or subject_id
        else:
            subject_name = "unknown"
        if isinstance(object_id, str):
            object_name = _text(object_lookup.get(object_id, {}).get("name")) or object_id
        else:
            object_name = "unknown"

        hints.append(f"{subject_name} {predicate} {object_name}")

    return hints


def compile_prompt_for_job(
    scene_spec: dict[str, object],
    job_type: str,
    target_object_id: str | None,
) -> CompiledPrompt:
    scene = scene_spec.get("scene") if isinstance(scene_spec.get("scene"), dict) else {}
    scene_prompt = _text(scene.get("overarching_prompt"))
    scene_negative = _text(scene.get("negative_prompt"))
    style_preset = _text(scene.get("style_preset"))
    style_context = _style_context(scene_spec, style_preset)

    object_lookup = _object_lookup(scene_spec)
    target_object = object_lookup.get(target_object_id) if target_object_id else None
    object_prompt = _text(target_object.get("prompt")) if isinstance(target_object, dict) else ""
    object_negative = (
        _text(target_object.get("negative_prompt")) if isinstance(target_object, dict) else ""
    )
    object_name = _text(target_object.get("name")) if isinstance(target_object, dict) else ""

    hints = _relation_hints(scene_spec, target_object_id, object_lookup)

    # Isolated per-object passes (wireframes and cutout renders) describe only the
    # object: leading with the scene prompt or listing relations made the model draw
    # the whole scene into every object. Relations matter at composition time, and
    # stay available to callers as relation_hints.
    extra_negative: list[str] = []
    if job_type in {"SKETCH", "OBJECT_RENDER"} and target_object_id:
        subject = object_prompt or object_name
        segments = [subject, style_context] if job_type == "OBJECT_RENDER" else [subject]
        extra_negative = _other_object_names(
            object_lookup, target_object_id, f"{object_name} {object_prompt}"
        )
    elif job_type == "SKETCH":
        segments = [scene_prompt, "full scene composition, simple shapes", style_context]
    elif job_type == "FINAL_COMPOSITE":
        segments = [scene_prompt, " ; ".join(hints), style_context]
    else:
        segments = [scene_prompt, object_prompt, style_context]

    compiled_text = ". ".join(segment for segment in segments if segment)
    compiled_negative = ", ".join(
        part for part in [scene_negative, object_negative, *extra_negative] if part
    )

    return CompiledPrompt(
        text=compiled_text,
        negative=compiled_negative,
        relation_hints=hints,
    )
