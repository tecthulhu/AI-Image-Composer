from datetime import UTC, datetime

from apps.api.db import models as db_models
from apps.api.dependencies import get_db_session
from apps.api.models.crud import ProjectCreate, ProjectRead
from apps.api.serializers import generate_id, project_read
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

router = APIRouter()


@router.post("/projects", response_model=ProjectRead, tags=["projects"])
def create_project(payload: ProjectCreate, db: Session = Depends(get_db_session)) -> ProjectRead:
    project = db_models.Project(
        id=generate_id("proj"),
        name=payload.name,
        description=payload.description,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return project_read(project)


@router.get("/projects", response_model=list[ProjectRead], tags=["projects"])
def list_projects(
    include_archived: bool = Query(default=False),
    db: Session = Depends(get_db_session),
) -> list[ProjectRead]:
    stmt = select(db_models.Project).order_by(desc(db_models.Project.created_at))
    if not include_archived:
        stmt = stmt.where(db_models.Project.archived_at.is_(None))
    projects = db.execute(stmt).scalars().all()
    return [project_read(project) for project in projects]


@router.post("/projects/{project_id}/archive", response_model=ProjectRead, tags=["projects"])
def archive_project(project_id: str, db: Session = Depends(get_db_session)) -> ProjectRead:
    project = db.get(db_models.Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")

    if project.archived_at is None:
        project.archived_at = datetime.now(UTC)
        db.commit()
        db.refresh(project)

    return project_read(project)


@router.post("/projects/{project_id}/unarchive", response_model=ProjectRead, tags=["projects"])
def unarchive_project(project_id: str, db: Session = Depends(get_db_session)) -> ProjectRead:
    project = db.get(db_models.Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")

    if project.archived_at is not None:
        project.archived_at = None
        db.commit()
        db.refresh(project)

    return project_read(project)
