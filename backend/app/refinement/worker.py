import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.config import Settings
from backend.app.db.models import (
    CalibrationSuite,
    EvaluationRun,
    OptimizationStudy,
    Project,
    PromptCandidate,
    RefinementJob,
    RunCase,
)
from backend.app.evaluations.schemas import ErrorInfo, RunManifest
from backend.app.refinement.calibration import LABELS, observe, observed_cost
from backend.app.refinement.generation import generate_prompts
from backend.app.refinement.schemas import CalibrationManifest, RoundManifest

logger = logging.getLogger("evalforge.refinement")
LEASE = timedelta(minutes=3)


async def active_job(session: AsyncSession, job_id: UUID) -> RefinementJob | None:
    return await session.scalar(
        select(RefinementJob)
        .where(
            RefinementJob.id == job_id,
            RefinementJob.status == "running",
            RefinementJob.lease_expires_at > func.now(),
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    )


async def claim_job(session: AsyncSession) -> UUID | None:
    async with session.begin():
        interrupted = ErrorInfo(code="refinement_interrupted", message="The worker lease expired.")
        await session.execute(
            update(RefinementJob)
            .where(
                RefinementJob.status == "running",
                RefinementJob.lease_expires_at <= func.now(),
            )
            .values(
                status="failed",
                lease_expires_at=None,
                finished_at=func.now(),
                error=interrupted.model_dump(),
            )
        )
        job = await session.scalar(
            select(RefinementJob)
            .where(
                RefinementJob.status == "queued",
            )
            .order_by(RefinementJob.created_at, RefinementJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return None
        job.status = "running"
        job.lease_expires_at = datetime.now(UTC) + LEASE
        return job.id


def finish(job: RefinementJob, error: ErrorInfo | None = None) -> None:
    job.status = "failed" if error else "completed"
    job.error = error.model_dump() if error else None
    job.lease_expires_at = None
    job.finished_at = datetime.now(UTC)


async def run_calibration(
    session: AsyncSession, settings: Settings, job_id: UUID, suite_id: UUID
) -> None:
    async with session.begin():
        job = await session.get_one(RefinementJob, job_id)
        suite = await session.get_one(CalibrationSuite, suite_id)
        project = await session.get_one(Project, suite.project_id)
        labels = LABELS.validate_python(suite.examples)
        config = CalibrationManifest.model_validate(job.manifest)
    spent = Decimal(0)
    for index, label in enumerate(labels):
        result = await observe(settings, project.organization_id, config, label, index)
        async with session.begin():
            current = await active_job(session, job_id)
            if current is None:
                return
            current.results = [*current.results, result.model_dump(mode="json")]
            cost = observed_cost(result)
            if cost is None:
                finish(
                    current,
                    ErrorInfo(
                        code="calibration_cost_unavailable",
                        message="A judge call did not report enough usage to enforce the budget.",
                    ),
                )
                return
            spent += cost
            if spent > config.max_cost_usd:
                finish(
                    current,
                    ErrorInfo(
                        code="calibration_budget_exhausted",
                        message="The judge exceeded the calibration cost limit.",
                    ),
                )
                return
            current.lease_expires_at = datetime.now(UTC) + LEASE
    async with session.begin():
        if current := await active_job(session, job_id):
            finish(current)


async def previous_development_feedback(
    session: AsyncSession, study_id: UUID
) -> list[dict[str, Any]]:
    candidates = await session.scalars(
        select(PromptCandidate)
        .where(PromptCandidate.study_id == study_id)
        .order_by(PromptCandidate.created_at, PromptCandidate.id)
    )
    previous = []
    for candidate in candidates:
        counts: dict[str, int] = {}
        if candidate.development_run_id is not None:
            rows = await session.execute(
                select(RunCase.status, func.count())
                .where(RunCase.run_id == candidate.development_run_id)
                .group_by(RunCase.status)
            )
            counts = {status: count for status, count in rows}
        previous.append({"prompt": candidate.prompt, "development_case_counts": counts})
    return previous


async def run_generation(
    session: AsyncSession, settings: Settings, job_id: UUID, study_id: UUID
) -> None:
    async with session.begin():
        job = await session.get_one(RefinementJob, job_id)
        study = await session.get_one(OptimizationStudy, study_id)
        baseline = await session.get_one(EvaluationRun, study.development_run_id)
        target = RunManifest.model_validate(baseline.manifest).target
        project = await session.get_one(Project, study.project_id)
        config = RoundManifest.model_validate(job.manifest)
        previous = await previous_development_feedback(session, study.id)
        iteration = await session.scalar(
            select(func.count())
            .select_from(RefinementJob)
            .where(RefinementJob.study_id == study.id)
        )
        source = study.source

    candidates, metrics, error = await generate_prompts(
        settings,
        project.organization_id,
        config,
        target,
        source,
        previous,
        iteration or 1,
    )
    async with session.begin():
        current = await active_job(session, job_id)
        if current is None:
            return
        current.metrics = metrics.model_dump(mode="json")
        for item in candidates:
            session.add(
                PromptCandidate(
                    study_id=study_id,
                    generation_id=job_id,
                    prompt=item.prompt,
                    rationale=item.rationale,
                    source_case_ids=item.source_case_ids,
                )
            )
        finish(current, error)


async def drain_refinement(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> bool:
    async with sessions() as session:
        job_id = await claim_job(session)
        if job_id is None:
            return False
        try:
            async with session.begin():
                job = await session.get_one(RefinementJob, job_id)
            if job.suite_id is not None:
                await run_calibration(session, settings, job_id, job.suite_id)
            else:
                assert job.study_id is not None
                await run_generation(session, settings, job_id, job.study_id)
        except Exception as exc:
            logger.error(
                "refinement.failed", extra={"job_id": str(job_id), "error_type": type(exc).__name__}
            )
            async with session.begin():
                if current := await active_job(session, job_id):
                    finish(
                        current,
                        ErrorInfo(
                            code="refinement_failed", message="The worker could not finish the job."
                        ),
                    )
    return True
