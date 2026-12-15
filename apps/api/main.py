import copy
import hashlib
import json
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

from apps.api.db import models as db_models
from apps.api.dependencies import get_db_session
from apps.api.models.artifact_store import ArtifactRecord
from apps.api.models.constraints import RelationConflictRead
from apps.api.models.crud import (
    ProjectCreate,
    ProjectRead,
    SceneCreate,
    SceneRead,
    SceneVersionCreateResponse,
    SceneVersionRead,
)
from apps.api.models.jobs import JobCreate, JobRead
from apps.api.models.scenespec import ArtifactType, SceneSpec, reference_errors
from apps.api.security.secrets import assert_runtime_secrets
from apps.api.services.artifact_store import ArtifactIntegrityError, LocalArtifactStore
from apps.api.services.prompt_compiler import compile_prompt_for_job
from apps.api.services.rate_limiter import RateLimiter
from apps.api.services.relation_conflicts import detect_relation_conflicts
from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError
from sqlalchemy import desc, select, update
from sqlalchemy.orm import Session
from starlette.responses import Response


def _configure_api_logger() -> logging.Logger:
    level_name = os.getenv("AIIC_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    root_logger = logging.getLogger()
    if not root_logger.handlers:
        logging.basicConfig(
            level=level,
            format="%(asctime)s level=%(levelname)s service=api event=%(message)s",
        )
    logger = logging.getLogger("aiic.api")
    logger.setLevel(level)
    return logger


api_logger = _configure_api_logger()


@asynccontextmanager
async def _app_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    assert_runtime_secrets()
    env_name = os.getenv("AIIC_ENV", "development").strip().lower()
    api_logger.info("runtime_security_validated env=%s", env_name)
    yield


app = FastAPI(title="AI Image Composer API", version="0.1.0", lifespan=_app_lifespan)
artifact_store = LocalArtifactStore.from_env()
rate_limiter = RateLimiter.from_env()


def reset_rate_limiter_state() -> None:
    rate_limiter.reset()


def _default_job_max_attempts() -> int:
    try:
        return min(10, max(1, int(os.getenv("AIIC_JOB_MAX_ATTEMPTS", "3"))))
    except ValueError:
        return 3


DEFAULT_JOB_MAX_ATTEMPTS = _default_job_max_attempts()


def _max_upload_bytes() -> int:
    try:
        return max(1, int(os.getenv("AIIC_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024))))
    except ValueError:
        return 25 * 1024 * 1024


MAX_UPLOAD_BYTES = _max_upload_bytes()
_CONTENT_TYPE_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]{0,62}/[a-z0-9][a-z0-9.+-]{0,62}$")


def _safe_content_type(content_type: str | None) -> str | None:
    """Keep a client-supplied content type only if it is a plain, well-formed MIME type."""
    if not content_type:
        return None
    value = content_type.split(";", 1)[0].strip().lower()
    return value if _CONTENT_TYPE_RE.match(value) else None


def _generate_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        # SQLite drops tzinfo; every stored timestamp is UTC (never local time).
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _project_read(project: db_models.Project) -> ProjectRead:
    return ProjectRead(
        id=project.id,
        name=project.name,
        description=project.description,
        created_at=_iso(project.created_at),
        archived_at=_iso(project.archived_at),
    )


def _scene_read(scene: db_models.Scene) -> SceneRead:
    return SceneRead(
        id=scene.id,
        project_id=scene.project_id,
        title=scene.title,
        overarching_prompt=scene.overarching_prompt,
        style_preset=scene.style_preset,
        seed_policy=scene.seed_policy,
        created_at=_iso(scene.created_at),
        updated_at=_iso(scene.updated_at),
    )


def _scene_version_read(scene_version: db_models.SceneVersion) -> SceneVersionRead:
    return SceneVersionRead(
        id=scene_version.id,
        scene_id=scene_version.scene_id,
        version_number=scene_version.version_number,
        created_at=_iso(scene_version.created_at),
    )


def _job_read(job: db_models.Job) -> JobRead:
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
        started_at=_iso(job.started_at),
        finished_at=_iso(job.finished_at),
        created_at=_iso(job.created_at),
        attempts=job.attempts or 0,
        max_attempts=job.max_attempts or DEFAULT_JOB_MAX_ATTEMPTS,
        available_at=_iso(job.available_at),
        depends_on_job_ids=job.depends_on_job_ids or [],
    )


def _get_scene_or_404(db: Session, scene_id: str) -> db_models.Scene:
    scene = db.get(db_models.Scene, scene_id)
    if scene is None:
        raise HTTPException(status_code=404, detail="Scene not found")
    return scene


def _get_latest_scene_version(db: Session, scene_id: str) -> db_models.SceneVersion | None:
    stmt = (
        select(db_models.SceneVersion)
        .where(db_models.SceneVersion.scene_id == scene_id)
        .order_by(desc(db_models.SceneVersion.version_number))
        .limit(1)
    )
    return db.execute(stmt).scalar_one_or_none()


def _store_scene_version(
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
        id=_generate_id("sv"),
        scene_id=scene_id,
        version_number=version_number,
        scene_spec_json=snapshot,
    )
    db.add(scene_version)
    return scene_version, snapshot


def _current_scene_spec(db: Session, scene: db_models.Scene) -> dict | None:
    """The working spec: the autosaved draft, else the latest saved version."""
    if scene.draft_spec_json is not None:
        return scene.draft_spec_json
    latest = _get_latest_scene_version(db, scene.id)
    return None if latest is None else latest.scene_spec_json


def _validated_spec_payload(scene_spec: SceneSpec, scene_id: str) -> dict:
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


def _apply_draft(scene: db_models.Scene, payload: dict) -> None:
    """Make ``payload`` the scene's working spec and sync the denormalized columns."""
    scene.draft_spec_json = payload
    scene.title = payload["scene"]["title"]
    scene.overarching_prompt = payload["scene"].get("overarching_prompt") or ""
    scene.style_preset = payload["scene"].get("style_preset") or "default"
    scene.updated_at = datetime.now(UTC)


def _initial_scene_spec(scene: db_models.Scene) -> dict:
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
                    "id": _generate_id("layer"),
                    "type": "BACKGROUND",
                    "name": "Background",
                    "order": 1,
                    "visible": True,
                    "locked": False,
                    "metadata": {},
                },
                {
                    "id": _generate_id("layer"),
                    "type": "OBJECT",
                    "name": "Objects",
                    "order": 2,
                    "visible": True,
                    "locked": False,
                    "metadata": {},
                },
                {
                    "id": _generate_id("layer"),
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


def _job_input_hash(scene_id: str, job_type: str, payload: dict[str, object]) -> str:
    normalized_payload = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(f"{scene_id}:{job_type}:{normalized_payload}".encode()).hexdigest()
    return f"sha256:{digest}"


def _request_id(request: Request) -> str:
    header_value = request.headers.get("x-request-id")
    if isinstance(header_value, str):
        candidate = header_value.strip()
        if candidate:
            return candidate[:128]
    return f"req_{uuid4().hex[:16]}"


@app.middleware("http")
async def enforce_rate_limit(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    request_id = _request_id(request)
    started_at = time.perf_counter()
    method = request.method
    path = request.url.path
    client_host = request.client.host if request.client else "unknown"
    decision = rate_limiter.evaluate(client_id=client_host, path=path)
    if not decision.allowed:
        headers = {
            "X-RateLimit-Limit": str(decision.limit),
            "X-RateLimit-Remaining": "0",
            "X-Request-ID": request_id,
        }
        if decision.retry_after_seconds is not None:
            headers["Retry-After"] = str(decision.retry_after_seconds)
        duration_ms = int((time.perf_counter() - started_at) * 1000)
        api_logger.warning(
            "request_blocked method=%s path=%s status=%s client=%s request_id=%s duration_ms=%s",
            method,
            path,
            429,
            client_host,
            request_id,
            duration_ms,
        )
        return JSONResponse(
            status_code=429,
            content={"detail": "Rate limit exceeded. Please retry later."},
            headers=headers,
        )

    try:
        response = await call_next(request)
    except Exception:
        duration_ms = int((time.perf_counter() - started_at) * 1000)
        api_logger.exception(
            "request_error method=%s path=%s client=%s request_id=%s duration_ms=%s",
            method,
            path,
            client_host,
            request_id,
            duration_ms,
        )
        raise

    response.headers["X-Request-ID"] = request_id
    if rate_limiter.enabled and not rate_limiter.is_exempt(request.url.path):
        response.headers["X-RateLimit-Limit"] = str(decision.limit)
        response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
    duration_ms = int((time.perf_counter() - started_at) * 1000)
    api_logger.info(
        "request_complete method=%s path=%s status=%s client=%s request_id=%s duration_ms=%s",
        method,
        path,
        response.status_code,
        client_host,
        request_id,
        duration_ms,
    )
    return response


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "api"}


@app.post("/projects", response_model=ProjectRead, tags=["projects"])
def create_project(payload: ProjectCreate, db: Session = Depends(get_db_session)) -> ProjectRead:
    project = db_models.Project(
        id=_generate_id("proj"),
        name=payload.name,
        description=payload.description,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return _project_read(project)


@app.get("/projects", response_model=list[ProjectRead], tags=["projects"])
def list_projects(
    include_archived: bool = Query(default=False),
    db: Session = Depends(get_db_session),
) -> list[ProjectRead]:
    stmt = select(db_models.Project).order_by(desc(db_models.Project.created_at))
    if not include_archived:
        stmt = stmt.where(db_models.Project.archived_at.is_(None))
    projects = db.execute(stmt).scalars().all()
    return [_project_read(project) for project in projects]


@app.post("/scenes", response_model=SceneRead, tags=["scenes"])
def create_scene(payload: SceneCreate, db: Session = Depends(get_db_session)) -> SceneRead:
    project = db.get(db_models.Project, payload.project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    if project.archived_at is not None:
        raise HTTPException(status_code=409, detail="Project is archived")

    scene = db_models.Scene(
        id=_generate_id("scene"),
        project_id=payload.project_id,
        title=payload.title,
        overarching_prompt=payload.overarching_prompt,
        style_preset=payload.style_preset,
        seed_policy=payload.seed_policy,
    )
    db.add(scene)
    db.flush()

    # Scene, version 1 and the draft commit together: no scene without a spec.
    _, snapshot = _store_scene_version(db=db, scene_id=scene.id, payload=_initial_scene_spec(scene))
    scene.draft_spec_json = snapshot
    db.commit()
    db.refresh(scene)

    return _scene_read(scene)


@app.post("/projects/{project_id}/archive", response_model=ProjectRead, tags=["projects"])
def archive_project(project_id: str, db: Session = Depends(get_db_session)) -> ProjectRead:
    project = db.get(db_models.Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")

    if project.archived_at is None:
        project.archived_at = datetime.now(UTC)
        db.commit()
        db.refresh(project)

    return _project_read(project)


@app.post("/projects/{project_id}/unarchive", response_model=ProjectRead, tags=["projects"])
def unarchive_project(project_id: str, db: Session = Depends(get_db_session)) -> ProjectRead:
    project = db.get(db_models.Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")

    if project.archived_at is not None:
        project.archived_at = None
        db.commit()
        db.refresh(project)

    return _project_read(project)


@app.get("/scenes", response_model=list[SceneRead], tags=["scenes"])
def list_scenes(
    project_id: str | None = Query(default=None),
    db: Session = Depends(get_db_session),
) -> list[SceneRead]:
    stmt = select(db_models.Scene)
    if project_id is not None:
        stmt = stmt.where(db_models.Scene.project_id == project_id)
    stmt = stmt.order_by(desc(db_models.Scene.updated_at))

    scenes = db.execute(stmt).scalars().all()
    return [_scene_read(scene) for scene in scenes]


@app.get("/scenes/{scene_id}", response_model=SceneRead, tags=["scenes"])
def get_scene(scene_id: str, db: Session = Depends(get_db_session)) -> SceneRead:
    scene = _get_scene_or_404(db, scene_id)
    return _scene_read(scene)


@app.put("/scenes/{scene_id}/spec", response_model=SceneSpec, tags=["scenes"])
def upsert_scene_spec(
    scene_id: str,
    scene_spec: SceneSpec,
    db: Session = Depends(get_db_session),
) -> SceneSpec:
    """Autosave the working draft. Does not create a version (see POST /versions)."""
    scene = _get_scene_or_404(db, scene_id)
    payload = _validated_spec_payload(scene_spec, scene_id)
    _apply_draft(scene, payload)
    db.commit()

    return SceneSpec.model_validate(payload)


@app.get("/scenes/{scene_id}/spec", response_model=SceneSpec, tags=["scenes"])
def get_scene_spec(scene_id: str, db: Session = Depends(get_db_session)) -> SceneSpec:
    scene = _get_scene_or_404(db, scene_id)

    current = _current_scene_spec(db, scene)
    if current is None:
        raise HTTPException(status_code=404, detail="SceneSpec not found")

    return SceneSpec.model_validate(current)


@app.post("/scenes/{scene_id}/versions", response_model=SceneVersionCreateResponse, tags=["scenes"])
def create_scene_version(
    scene_id: str,
    scene_spec: SceneSpec | None = Body(default=None),
    db: Session = Depends(get_db_session),
) -> SceneVersionCreateResponse:
    """Save a version: of the given spec, or (no body) of the current working spec."""
    scene = _get_scene_or_404(db, scene_id)

    if scene_spec is None:
        payload = _current_scene_spec(db, scene)
        if payload is None:
            raise HTTPException(status_code=404, detail="No SceneSpec exists to version")
    else:
        payload = _validated_spec_payload(scene_spec, scene_id)

    version, snapshot = _store_scene_version(db=db, scene_id=scene_id, payload=payload)
    # The working draft becomes the snapshot (same content, history at the new version).
    _apply_draft(scene, copy.deepcopy(snapshot))
    db.commit()
    db.refresh(version)

    return SceneVersionCreateResponse(
        version=_scene_version_read(version),
        scene_spec=SceneSpec.model_validate(snapshot),
    )


@app.get("/scenes/{scene_id}/versions", response_model=list[SceneVersionRead], tags=["scenes"])
def list_scene_versions(
    scene_id: str, db: Session = Depends(get_db_session)
) -> list[SceneVersionRead]:
    _get_scene_or_404(db, scene_id)

    stmt = (
        select(db_models.SceneVersion)
        .where(db_models.SceneVersion.scene_id == scene_id)
        .order_by(desc(db_models.SceneVersion.version_number))
    )
    versions = db.execute(stmt).scalars().all()
    return [_scene_version_read(version) for version in versions]


@app.get(
    "/scenes/{scene_id}/versions/{version_number}",
    response_model=SceneSpec,
    tags=["scenes"],
)
def get_scene_version(
    scene_id: str,
    version_number: int,
    db: Session = Depends(get_db_session),
) -> SceneSpec:
    _get_scene_or_404(db, scene_id)

    stmt = select(db_models.SceneVersion).where(
        db_models.SceneVersion.scene_id == scene_id,
        db_models.SceneVersion.version_number == version_number,
    )
    version = db.execute(stmt).scalar_one_or_none()
    if version is None:
        raise HTTPException(status_code=404, detail="Scene version not found")

    return SceneSpec.model_validate(version.scene_spec_json)


@app.post(
    "/scenes/{scene_id}/relation-conflicts",
    response_model=list[RelationConflictRead],
    tags=["scenes"],
)
def get_relation_conflicts(
    scene_id: str,
    scene_spec: SceneSpec | None = Body(default=None),
    db: Session = Depends(get_db_session),
) -> list[RelationConflictRead]:
    scene = _get_scene_or_404(db, scene_id)

    if scene_spec is not None and scene_spec.scene.id != scene_id:
        raise HTTPException(
            status_code=400,
            detail="scene_id in path must match scene.id in payload",
        )

    if scene_spec is None:
        payload = _current_scene_spec(db, scene)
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


@app.post("/jobs", response_model=JobRead, tags=["jobs"])
def create_job(payload: JobCreate, db: Session = Depends(get_db_session)) -> JobRead:
    scene = _get_scene_or_404(db, payload.scene_id)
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
        scene_spec_payload = _validated_spec_payload(job_spec, payload.scene_id)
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
        id=_generate_id("job"),
        scene_id=payload.scene_id,
        job_type=payload.job_type.value,
        status="QUEUED",
        priority=payload.priority,
        input_hash=_job_input_hash(payload.scene_id, payload.job_type.value, input_payload),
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
    return _job_read(job)


@app.get("/jobs", response_model=list[JobRead], tags=["jobs"])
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
    return [_job_read(job) for job in jobs]


@app.get("/jobs/{job_id}", response_model=JobRead, tags=["jobs"])
def get_job(job_id: str, db: Session = Depends(get_db_session)) -> JobRead:
    job = db.get(db_models.Job, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return _job_read(job)


@app.post("/jobs/{job_id}/cancel", response_model=JobRead, tags=["jobs"])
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
    return _job_read(job)


@app.post("/artifacts/upload", response_model=ArtifactRecord, tags=["artifacts"])
async def upload_artifact(
    file: UploadFile = File(...),
    scene_id: str | None = Form(default=None),
    artifact_type: ArtifactType = Form(default=ArtifactType.IMAGE),
    subtype: str | None = Form(default=None, max_length=64),
    db: Session = Depends(get_db_session),
) -> ArtifactRecord:
    if scene_id is not None:
        _get_scene_or_404(db, scene_id)

    # Read in chunks so an oversized upload is rejected without buffering all of it.
    chunks: list[bytes] = []
    received = 0
    while chunk := await file.read(1024 * 1024):
        received += len(chunk)
        if received > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Upload exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB limit",
            )
        chunks.append(chunk)
    payload = b"".join(chunks)
    if not payload:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    return artifact_store.create(
        data=payload,
        filename=file.filename,
        content_type=_safe_content_type(file.content_type),
        scene_id=scene_id,
        artifact_type=artifact_type.value,
        subtype=subtype,
    )


@app.get("/artifacts/{artifact_id}/meta", response_model=ArtifactRecord, tags=["artifacts"])
def get_artifact_metadata(artifact_id: str) -> ArtifactRecord:
    metadata = artifact_store.get_metadata(artifact_id)
    if metadata is None:
        raise HTTPException(status_code=404, detail="Artifact metadata not found")
    return metadata


@app.get("/artifacts/{artifact_id}", tags=["artifacts"])
def get_artifact_file(artifact_id: str) -> FileResponse:
    try:
        stored_artifact = artifact_store.get(artifact_id)
    except ArtifactIntegrityError as exc:
        api_logger.error("artifact_integrity_error artifact_id=%s error=%s", artifact_id, exc)
        raise HTTPException(
            status_code=409, detail="Artifact failed integrity verification"
        ) from exc
    if stored_artifact is None:
        raise HTTPException(status_code=404, detail="Artifact not found")

    return FileResponse(
        path=stored_artifact.file_path,
        media_type=stored_artifact.metadata.content_type or "application/octet-stream",
        filename=stored_artifact.metadata.filename,
        headers={"X-Content-Type-Options": "nosniff"},
    )
