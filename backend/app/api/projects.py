from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.errors import ApiError
from backend.app.core.operations import audit_event, project_quota
from backend.app.core.security import Principal, require_admin, require_principal
from backend.app.db.models import Organization, Project
from backend.app.db.session import get_session

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])
Actor = Annotated[Principal, Depends(require_principal)]
Admin = Annotated[Principal, Depends(require_admin)]
Session = Annotated[AsyncSession, Depends(get_session)]


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""

    @field_validator("name", "description")
    @classmethod
    def validate_text(cls, value: str) -> str:
        if "\0" in value:
            raise ValueError("Project text cannot contain a null character")
        value.encode("utf-8")
        return value


class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str
    created_at: datetime


@router.post("", response_model=ProjectRead, status_code=201)
async def create_project(
    payload: ProjectCreate, actor: Actor, session: Session, request: Request
) -> Project:
    organization = insert(Organization).values(id=actor.organization_id).on_conflict_do_nothing()
    await session.execute(organization)
    await project_quota(
        session, actor.organization_id, request.app.state.settings.organization_limits.projects
    )
    project = Project(
        name=payload.name,
        description=payload.description,
        organization_id=actor.organization_id,
    )
    session.add(project)
    await session.flush()
    audit_event(session, "project.created", project.id)
    await session.commit()
    return project


@router.get("", response_model=list[ProjectRead])
async def list_projects(actor: Actor, session: Session) -> list[Project]:
    query = (
        select(Project)
        .where(Project.organization_id == actor.organization_id)
        .order_by(Project.created_at.desc(), Project.id)
    )
    return list(await session.scalars(query))


@router.get("/{project_id}", response_model=ProjectRead)
async def get_project(project_id: UUID, actor: Actor, session: Session) -> Project:
    query = (
        select(Project)
        .where(Project.id == project_id, Project.organization_id == actor.organization_id)
        .with_for_update(of=Project, key_share=True, read=True)
    )
    project = await session.scalar(query)
    if project is None:
        raise ApiError(404, "project_not_found", "Project not found.")
    return project
