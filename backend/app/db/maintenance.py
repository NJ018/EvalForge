from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.operations import active_work, audit_event, refinement_ids
from backend.app.db.models import (
    AuditEvent,
    CalibrationSuite,
    CaseAttempt,
    Dataset,
    DatasetVersion,
    EvaluationRun,
    OptimizationStudy,
    Project,
    PromptCandidate,
    ProviderCall,
    ProviderCallReconciliation,
    RefinementJob,
    RunCase,
    Target,
    TargetRevision,
)


async def purge_project(session: AsyncSession, project: Project, *, expired: bool) -> bool:
    """Purge a project after its row has been locked exclusively by the caller."""
    scope = select(Project.id).where(Project.id == project.id)
    if any(await active_work(session, scope)):
        return False

    studies = select(OptimizationStudy.id).where(OptimizationStudy.project_id == project.id)
    runs = select(EvaluationRun.id).where(EvaluationRun.project_id == project.id)
    targets = select(Target.id).where(Target.project_id == project.id)
    datasets = select(Dataset.id).where(Dataset.project_id == project.id)
    # Reviews and traces cascade from case and attempt deletion respectively.
    for statement in (
        # Ledger rows reference runs, attempts, jobs, and studies, so they go first.
        delete(ProviderCallReconciliation).where(
            ProviderCallReconciliation.project_id == project.id
        ),
        delete(ProviderCall).where(ProviderCall.project_id == project.id),
        delete(PromptCandidate).where(PromptCandidate.study_id.in_(studies)),
        delete(RefinementJob).where(RefinementJob.id.in_(refinement_ids(scope))),
        delete(OptimizationStudy).where(OptimizationStudy.project_id == project.id),
        delete(CalibrationSuite).where(CalibrationSuite.project_id == project.id),
        delete(CaseAttempt).where(CaseAttempt.run_id.in_(runs)),
        delete(RunCase).where(RunCase.run_id.in_(runs)),
        delete(EvaluationRun).where(EvaluationRun.project_id == project.id),
        delete(TargetRevision).where(TargetRevision.target_id.in_(targets)),
        delete(Target).where(Target.project_id == project.id),
        delete(DatasetVersion).where(DatasetVersion.dataset_id.in_(datasets)),
        delete(Dataset).where(Dataset.project_id == project.id),
    ):
        await session.execute(statement)

    audit_event(
        session,
        "project.expired" if expired else "project.deleted",
        project.id,
        worker_organization_id=project.organization_id if expired else None,
    )
    await session.delete(project)
    return True


async def maintain_retention(session: AsyncSession, audit_days: int) -> int:
    async with session.begin():
        now = datetime.now(UTC)
        expired = list(
            await session.scalars(
                select(Project)
                .where(Project.purge_after <= now)
                .order_by(Project.purge_after, Project.id)
                .limit(20)
                .with_for_update(skip_locked=True)
            )
        )
        removed = 0
        for project in expired:
            removed += await purge_project(session, project, expired=True)
        await session.execute(
            delete(AuditEvent).where(AuditEvent.created_at < now - timedelta(days=audit_days))
        )
    return removed
