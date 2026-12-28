"""REFINE: seam softening and palette/lighting harmonization of the latest composite."""

from io import BytesIO

from apps.api.db import models as db_models
from apps.api.services.artifact_store import LocalArtifactStore
from apps.worker.fake_adapters import render_placeholder_png
from apps.worker.handlers.composite import render_final_composite
from apps.worker.imaging import image_to_png_bytes, open_image, refine_image
from apps.worker.jobdata import extract_scene_spec, job_input, to_float
from PIL import Image
from sqlalchemy import desc, select
from sqlalchemy.orm import Session


def latest_scene_artifact_for_job_types(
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


def refine_strength(scene_spec: dict[str, object] | None) -> float:
    if not isinstance(scene_spec, dict):
        return 0.25
    settings = scene_spec.get("settings")
    if not isinstance(settings, dict):
        return 0.25
    defaults = settings.get("defaults")
    if not isinstance(defaults, dict):
        return 0.25
    return min(1.0, max(0.0, to_float(defaults.get("refine_strength"), 0.25)))


def style_harmonization_settings(scene_spec: dict[str, object] | None) -> tuple[str, str, float]:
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
        max(0.0, to_float(defaults.get("harmonization_strength"), 0.6)),
    )
    return palette_preset, lighting_profile, harmonization_strength


def render_refinement_pass(
    db: Session,
    job: db_models.Job,
    store: LocalArtifactStore,
) -> tuple[bytes, int, int, dict[str, object]]:
    scene_spec = extract_scene_spec(job)
    input_payload = job_input(job)
    source_artifact_id = input_payload.get("source_artifact_id")
    if not isinstance(source_artifact_id, str) or not source_artifact_id:
        # Refine the latest composite, never a previous refine: re-refining compounded
        # blur and tint on every run.
        source_artifact_id = latest_scene_artifact_for_job_types(
            db,
            job.scene_id,
            ["ZONE_RENDER", "FINAL_COMPOSITE"],
        )

    strength = refine_strength(scene_spec)
    palette_preset, lighting_profile, harmonization_strength = style_harmonization_settings(
        scene_spec
    )
    source_image: Image.Image | None = None

    if source_artifact_id:
        stored_artifact = store.get(source_artifact_id)
        if stored_artifact is not None:
            with open_image(stored_artifact.file_path) as source:
                source_image = source.convert("RGBA")

    if source_image is None:
        if scene_spec is not None:
            fallback_png, width, height, _ = render_final_composite(db, job, store)
            with open_image(BytesIO(fallback_png)) as fallback:
                source_image = fallback.convert("RGBA")
            source_artifact_id = "generated_fallback_composite"
        else:
            fallback = render_placeholder_png(
                job_type="FINAL_COMPOSITE", scene_id=job.scene_id, job_id=job.id
            )
            with open_image(BytesIO(fallback.png_bytes)) as fallback_image:
                source_image = fallback_image.convert("RGBA")
            source_artifact_id = "generated_fallback_placeholder"

    refined = refine_image(
        source_image,
        strength=strength,
        palette_preset=palette_preset,
        lighting_profile=lighting_profile,
        harmonization_strength=harmonization_strength,
    )

    return (
        image_to_png_bytes(refined),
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
