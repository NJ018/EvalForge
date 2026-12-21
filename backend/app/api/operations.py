from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict
from redis.exceptions import RedisError
from sqlalchemy import and_, func, or_, select

from backend.app.api.evaluations import ScopedProject
from backend.app.api.projects import Admin, Session
from backend.app.core.errors import ApiError
from backend.app.core.operations import (
    SERVICE_HEARTBEAT,
    active_work,
    audit_event,
    refinement_ids,
)
from backend.app.db.maintenance import purge_project
from backend.app.db.models import AuditEvent, CaseAttempt, EvaluationRun, Project, RefinementJob

router = APIRouter(prefix="/api/v1", tags=["operations"])
TARGET_OUTAGE_CODES = (
    "model_timeout",
    "provider_transient",
    "provider_error",
    "http_target_timeout",
    "http_target_error",
)


class Retention(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purge_after: AwareDatetime | None


class AuditRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    credential_id: str
    request_id: str | None
    action: str
    project_id: UUID | None
    resource_id: UUID | None
    created_at: datetime


class OperationsStatus(BaseModel):
    status: Literal["ok", "degraded"]
    dispatcher_recent: bool
    active_evaluations: int
    active_refinements: int
    oldest_queued_at: datetime | None
    expired_leases: int
    recent_worker_failures: int
    recent_target_failures: int
    alerts: list[str]


@router.get("/projects/{project_id}/retention")
async def read_retention(project: ScopedProject, admin: Admin) -> Retention:
    return Retention(purge_after=project.purge_after)


async def lock_project(project_id: UUID, admin: Admin, session: Session) -> Project:
    project = await session.scalar(
        select(Project)
        .where(Project.id == project_id, Project.organization_id == admin.organization_id)
        .with_for_update()
    )
    if project is None:
        raise ApiError(404, "project_not_found", "Project not found.")
    return project


@router.put("/projects/{project_id}/retention")
async def set_retention(
    project_id: UUID, payload: Retention, admin: Admin, session: Session
) -> Retention:
    project = await lock_project(project_id, admin, session)
    if payload.purge_after is not None and payload.purge_after <= datetime.now(UTC):
        raise ApiError(422, "invalid_retention_date", "Choose a future project expiry time.")
    if project.purge_after != payload.purge_after:
        project.purge_after = payload.purge_after
        audit_event(session, "retention.changed", project.id)
        await session.commit()
    return Retention(purge_after=project.purge_after)


@router.delete("/projects/{project_id}", status_code=204)
async def delete_project(project_id: UUID, admin: Admin, session: Session) -> Response:
    project = await lock_project(project_id, admin, session)
    if not await purge_project(session, project, expired=False):
        raise ApiError(
            409, "project_has_active_work", "Finish or cancel active work before deletion."
        )
    await session.commit()
    return Response(status_code=204)


@router.get("/operations/audit")
async def list_audit(
    admin: Admin,
    session: Session,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: AwareDatetime | None = None,
    before_id: UUID | None = None,
) -> list[AuditRead]:
    query = select(AuditEvent).where(AuditEvent.organization_id == admin.organization_id)
    if before is not None:
        boundary = AuditEvent.created_at < before
        if before_id is not None:
            boundary = or_(
                boundary, and_(AuditEvent.created_at == before, AuditEvent.id < before_id)
            )
        query = query.where(boundary)
    elif before_id is not None:
        raise ApiError(422, "audit_cursor_incomplete", "Provide both audit cursor fields.")
    events = await session.scalars(
        query.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(limit)
    )
    return [AuditRead.model_validate(event) for event in events]


@router.get("/operations/status")
async def status(admin: Admin, session: Session, request: Request) -> OperationsStatus:
    projects = select(Project.id).where(Project.organization_id == admin.organization_id)
    runs = select(EvaluationRun).where(EvaluationRun.project_id.in_(projects)).subquery()
    jobs = select(RefinementJob).where(RefinementJob.id.in_(refinement_ids(projects))).subquery()
    now = datetime.now(UTC)
    recent = now - timedelta(hours=1)
    oldest, expired, failures = None, 0, 0
    for workload, closed_at in ((runs, runs.c.finished_at), (jobs, jobs.c.finished_at)):
        stats = (
            await session.execute(
                select(
                    func.min(workload.c.created_at).filter(workload.c.status == "queued"),
                    func.count().filter(workload.c.lease_expires_at <= now),
                    func.count().filter(workload.c.status == "failed", closed_at >= recent),
                )
            )
        ).one()
        if stats[0] is not None and (oldest is None or stats[0] < oldest):
            oldest = stats[0]
        expired += stats[1]
        failures += stats[2]

    target_failures = (
        await session.scalar(
            select(func.count())
            .select_from(CaseAttempt)
            .where(
                CaseAttempt.run_id.in_(select(runs.c.id)),
                CaseAttempt.finished_at >= recent,
                CaseAttempt.error.is_not(None),
                or_(
                    CaseAttempt.error["code"].astext.in_(TARGET_OUTAGE_CODES),
                    CaseAttempt.http_status.in_((429, 500, 502, 503, 504)),
                ),
            )
        )
        or 0
    )

    try:
        dispatcher = bool(await request.app.state.redis.exists(SERVICE_HEARTBEAT))
    except RedisError, OSError, TimeoutError:
        dispatcher = False
    alert_age = timedelta(seconds=request.app.state.settings.queue_alert_seconds)
    alerts = []
    if not dispatcher:
        alerts.append("dispatcher_heartbeat_missing")
    if oldest and oldest <= now - alert_age:
        alerts.append("queue_delay")
    if expired:
        alerts.append("worker_lease_expired")
    if failures:
        alerts.append("recent_worker_failure")
    if target_failures >= 3:
        alerts.append("repeated_target_failures")
    active_evaluations, active_refinements = await active_work(session, projects)
    return OperationsStatus(
        status="degraded" if alerts else "ok",
        dispatcher_recent=dispatcher,
        active_evaluations=active_evaluations,
        active_refinements=active_refinements,
        oldest_queued_at=oldest,
        expired_leases=expired,
        recent_worker_failures=failures,
        recent_target_failures=target_failures,
        alerts=alerts,
    )
