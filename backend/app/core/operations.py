from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import Request
from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import Settings
from backend.app.core.errors import ApiError
from backend.app.core.security import Principal
from backend.app.db.models import (
    AuditEvent,
    CalibrationSuite,
    EvaluationRun,
    OptimizationStudy,
    Organization,
    Project,
    RefinementJob,
)

SERVICE_HEARTBEAT = "evalforge:dispatcher:heartbeat"
DISPATCH_INTERVAL = 2.0
HEARTBEAT_LIFETIME = 120
ACTIVE_RUNS = ("queued", "running", "cancelling")
ACTIVE_REFINEMENTS = ("queued", "running")


def refinement_ids(projects: Select[tuple[UUID]]) -> Select[tuple[UUID]]:
    return select(RefinementJob.id).where(
        or_(
            RefinementJob.suite_id.in_(
                select(CalibrationSuite.id).where(CalibrationSuite.project_id.in_(projects))
            ),
            RefinementJob.study_id.in_(
                select(OptimizationStudy.id).where(OptimizationStudy.project_id.in_(projects))
            ),
        )
    )


def audit_event(
    session: AsyncSession,
    action: str,
    project_id: UUID,
    resource_id: UUID | None = None,
    *,
    worker_organization_id: UUID | None = None,
) -> None:
    if worker_organization_id is None:
        request: Request = session.info["request"]
        actor: Principal = request.state.principal
        fields = {
            "organization_id": actor.organization_id,
            "credential_id": actor.credential_id,
            "request_id": request.state.request_id,
        }
    else:
        fields = {"organization_id": worker_organization_id, "credential_id": "maintenance"}
    session.add(AuditEvent(**fields, action=action, project_id=project_id, resource_id=resource_id))


async def lock_organization(session: AsyncSession, organization_id: UUID) -> None:
    await session.execute(
        select(Organization.id)
        .where(Organization.id == organization_id)
        .with_for_update(key_share=True)
    )


async def project_quota(session: AsyncSession, organization_id: UUID, limit: int) -> None:
    await lock_organization(session, organization_id)
    count = await session.scalar(
        select(func.count()).select_from(Project).where(Project.organization_id == organization_id)
    )
    if count is not None and count >= limit:
        raise ApiError(429, "project_quota_reached", "The organization reached its project limit.")


async def active_work(session: AsyncSession, projects: Select[tuple[UUID]]) -> tuple[int, int]:
    runs = await session.scalar(
        select(func.count())
        .select_from(EvaluationRun)
        .where(EvaluationRun.project_id.in_(projects), EvaluationRun.status.in_(ACTIVE_RUNS))
    )
    refinements = await session.scalar(
        select(func.count()).select_from(
            refinement_ids(projects).where(RefinementJob.status.in_(ACTIVE_REFINEMENTS)).subquery()
        )
    )
    return runs or 0, refinements or 0


async def work_quota(session: AsyncSession, project_id: UUID, slots: int = 1) -> None:
    request: Request = session.info["request"]
    settings: Settings = request.app.state.settings
    organization_id, purge_after = (
        await session.execute(
            select(Project.organization_id, Project.purge_after).where(Project.id == project_id)
        )
    ).one()
    require_project_available(purge_after)
    await lock_organization(session, organization_id)
    projects = select(Project.id).where(Project.organization_id == organization_id)
    if sum(await active_work(session, projects)) + slots > settings.organization_limits.active_jobs:
        raise ApiError(
            429,
            "work_quota_reached",
            "Wait for active organization work to finish before queuing more.",
        )


async def reserve_draft_call(session: AsyncSession, project: Project) -> None:
    request: Request = session.info["request"]
    settings: Settings = request.app.state.settings
    require_project_available(project.purge_after)
    await lock_organization(session, project.organization_id)
    count = await session.scalar(
        select(func.count())
        .select_from(AuditEvent)
        .where(
            AuditEvent.organization_id == project.organization_id,
            AuditEvent.action == "draft.requested",
            AuditEvent.created_at >= datetime.now(UTC) - timedelta(minutes=1),
        )
    )
    if count is not None and count >= settings.organization_limits.draft_calls_per_minute:
        raise ApiError(
            429, "draft_quota_reached", "The organization reached its draft request limit."
        )
    audit_event(session, "draft.requested", project.id)
    await session.commit()


def require_project_available(purge_after: datetime | None) -> None:
    if purge_after is not None and purge_after <= datetime.now(UTC):
        raise ApiError(
            409, "project_retention_due", "The project reached its scheduled retention deadline."
        )
