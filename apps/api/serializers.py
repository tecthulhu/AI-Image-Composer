"""ORM row -> API response model conversions, and id/timestamp helpers."""

from datetime import UTC, datetime
from uuid import uuid4

from apps.api.db import models as db_models
from apps.api.models.crud import ProjectRead, SceneRead, SceneVersionRead
from apps.api.models.jobs import JobRead
from apps.api.settings import DEFAULT_JOB_MAX_ATTEMPTS


def generate_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        # SQLite drops tzinfo; every stored timestamp is UTC (never local time).
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def project_read(project: db_models.Project) -> ProjectRead:
    return ProjectRead(
        id=project.id,
        name=project.name,
        description=project.description,
        created_at=iso(project.created_at),
        archived_at=iso(project.archived_at),
    )


def scene_read(scene: db_models.Scene) -> SceneRead:
    return SceneRead(
        id=scene.id,
        project_id=scene.project_id,
        title=scene.title,
        overarching_prompt=scene.overarching_prompt,
        style_preset=scene.style_preset,
        seed_policy=scene.seed_policy,
        created_at=iso(scene.created_at),
        updated_at=iso(scene.updated_at),
    )


def scene_version_read(scene_version: db_models.SceneVersion) -> SceneVersionRead:
    return SceneVersionRead(
        id=scene_version.id,
        scene_id=scene_version.scene_id,
        version_number=scene_version.version_number,
        created_at=iso(scene_version.created_at),
    )


def job_read(job: db_models.Job) -> JobRead:
    return JobRead(
        id=job.id,
        scene_id=job.scene_id,
        job_type=job.job_type,
        status=job.status,
        priority=job.priority,
        input_hash=job.input_hash,
        input=job.input_json or {},
        output_artifact_ids=job.output_artifact_ids or [],
        logs=job.logs_json or [],
        error=job.error,
        started_at=iso(job.started_at),
        finished_at=iso(job.finished_at),
        created_at=iso(job.created_at),
        attempts=job.attempts or 0,
        max_attempts=job.max_attempts or DEFAULT_JOB_MAX_ATTEMPTS,
        available_at=iso(job.available_at),
        depends_on_job_ids=job.depends_on_job_ids or [],
    )
