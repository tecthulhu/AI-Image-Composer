import hashlib
import json
from datetime import UTC, datetime

from apps.api.db import models as db_models
from apps.api.dependencies import get_db_session
from apps.api.models.jobs import JobCreate, JobRead
from apps.api.models.scenespec import SceneSpec
from apps.api.serializers import generate_id, job_read
from apps.api.services.prompt_compiler import compile_prompt_for_job
from apps.api.services.scene_specs import get_scene_or_404, validated_spec_payload
from apps.api.settings import DEFAULT_JOB_MAX_ATTEMPTS
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ValidationError
from sqlalchemy import desc, select, update
from sqlalchemy.orm import Session

router = APIRouter()


def job_input_hash(scene_id: str, job_type: str, payload: dict[str, object]) -> str:
    normalized_payload = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(f"{scene_id}:{job_type}:{normalized_payload}".encode()).hexdigest()
    return f"sha256:{digest}"


@router.post("/jobs", response_model=JobRead, tags=["jobs"])
def create_job(payload: JobCreate, db: Session = Depends(get_db_session)) -> JobRead:
    scene = get_scene_or_404(db, payload.scene_id)
    project = db.get(db_models.Project, scene.project_id)
    if project is not None and project.archived_at is not None:
        raise HTTPException(status_code=409, detail="Project is archived")

    depends_on = list(dict.fromkeys(payload.depends_on_job_ids))
    if depends_on:
        found = dict(
            db.execute(
                select(db_models.Job.id, db_models.Job.scene_id).where(
                    db_models.Job.id.in_(depends_on)
                )
            ).all()
        )
        missing = [job_id for job_id in depends_on if job_id not in found]
        if missing:
            raise HTTPException(
                status_code=422, detail=f"Unknown dependency job(s): {', '.join(missing)}"
            )
        foreign = [job_id for job_id in depends_on if found[job_id] != payload.scene_id]
        if foreign:
            raise HTTPException(
                status_code=422,
                detail=f"Dependency job(s) belong to another scene: {', '.join(foreign)}",
            )

    input_payload = dict(payload.input)
    scene_spec_payload = input_payload.get("scene_spec")
    if scene_spec_payload is not None:
        # The worker renders from this snapshot: validate it like any stored spec
        # (bounds keep a job from exhausting worker memory) and store it normalized.
        try:
            job_spec = SceneSpec.model_validate(scene_spec_payload)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"input.scene_spec is invalid: {exc.errors(include_url=False)[:5]}",
            ) from exc
        scene_spec_payload = validated_spec_payload(job_spec, payload.scene_id)
        input_payload["scene_spec"] = scene_spec_payload
    if isinstance(scene_spec_payload, dict):
        target_object_id = input_payload.get("target_object_id")
        compiled = compile_prompt_for_job(
            scene_spec=scene_spec_payload,
            job_type=payload.job_type.value,
            target_object_id=target_object_id if isinstance(target_object_id, str) else None,
        )
        metadata = input_payload.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        metadata["compiled_prompt"] = compiled.text
        metadata["compiled_negative_prompt"] = compiled.negative
        metadata["relation_hints"] = compiled.relation_hints
        input_payload["metadata"] = metadata

    job = db_models.Job(
        id=generate_id("job"),
        scene_id=payload.scene_id,
        job_type=payload.job_type.value,
        status="QUEUED",
        priority=payload.priority,
        input_hash=job_input_hash(payload.scene_id, payload.job_type.value, input_payload),
        input_json=input_payload,
        output_artifact_ids=[],
        logs_json=[],
        attempts=0,
        max_attempts=payload.max_attempts or DEFAULT_JOB_MAX_ATTEMPTS,
        depends_on_job_ids=depends_on,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job_read(job)


@router.get("/jobs", response_model=list[JobRead], tags=["jobs"])
def list_jobs(
    scene_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    db: Session = Depends(get_db_session),
) -> list[JobRead]:
    stmt = select(db_models.Job)
    if scene_id is not None:
        stmt = stmt.where(db_models.Job.scene_id == scene_id)
    if status is not None:
        stmt = stmt.where(db_models.Job.status == status)
    stmt = stmt.order_by(desc(db_models.Job.created_at))

    jobs = db.execute(stmt).scalars().all()
    return [job_read(job) for job in jobs]


@router.get("/jobs/{job_id}", response_model=JobRead, tags=["jobs"])
def get_job(job_id: str, db: Session = Depends(get_db_session)) -> JobRead:
    job = db.get(db_models.Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job_read(job)


@router.post("/jobs/{job_id}/cancel", response_model=JobRead, tags=["jobs"])
def cancel_job(job_id: str, db: Session = Depends(get_db_session)) -> JobRead:
    """Cancel a job that has not started. Running and finished jobs cannot be canceled."""
    job = db.get(db_models.Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    result = db.execute(
        update(db_models.Job)
        .where(db_models.Job.id == job_id, db_models.Job.status == "QUEUED")
        .values(
            status="CANCELED",
            finished_at=datetime.now(UTC),
            error="Canceled by request",
            logs_json=[*(job.logs_json or []), "Job canceled by request"],
        )
    )
    if result.rowcount != 1:
        db.rollback()
        db.refresh(job)
        raise HTTPException(
            status_code=409, detail=f"Only queued jobs can be canceled (job is {job.status})"
        )
    db.commit()
    db.refresh(job)
    return job_read(job)
