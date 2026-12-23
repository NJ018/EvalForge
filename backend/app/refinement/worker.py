import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.accounting import ledger
from backend.app.accounting.ledger import (
    BudgetRefused,
    CallRefused,
    Meter,
    Owner,
    metering,
)
from backend.app.core.config import Settings
from backend.app.db.models import (
    CalibrationSuite,
    EvaluationRun,
    OptimizationStudy,
    Project,
    PromptCandidate,
    ProviderCall,
    RefinementJob,
    RunCase,
)
from backend.app.evaluations.schemas import ErrorInfo, RunManifest
from backend.app.gateway.base import ModelRequest
from backend.app.refinement.calibration import LABELS, observe
from backend.app.refinement.generation import generate_prompts
from backend.app.refinement.schemas import (
    CalibrationManifest,
    FrozenStudy,
    PriceLimit,
    RoundManifest,
)
from backend.app.refinement.studies import study_legacy_totals

logger = logging.getLogger("evalforge.refinement")
LEASE = timedelta(minutes=3)
BudgetCheck = Callable[[AsyncSession, Decimal | None], Awaitable[None]]


async def active_job(session: AsyncSession, job_id: UUID, token: UUID) -> RefinementJob | None:
    """Lock the job only while this worker's lease is current, which fences stale workers."""
    return await session.scalar(
        select(RefinementJob)
        .where(
            RefinementJob.id == job_id,
            RefinementJob.status == "running",
            RefinementJob.lease_token == token,
            RefinementJob.lease_expires_at > func.now(),
        )
        .execution_options(populate_existing=True)
        .with_for_update()
    )


async def claim_job(session: AsyncSession) -> tuple[UUID, UUID] | None:
    async with session.begin():
        interrupted = ErrorInfo(code="refinement_interrupted", message="The worker lease expired.")
        expired = list(
            await session.scalars(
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
                .returning(RefinementJob.id)
            )
        )
        if expired:
            # Calls of an expired job stay charged until their worker or an operator settles them.
            await ledger.recover(
                session, ProviderCall.refinement_job_id.in_(expired), "worker_lost"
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
        job.lease_token = token = uuid4()
        job.lease_expires_at = datetime.now(UTC) + LEASE
        return job.id, token


async def finish(session: AsyncSession, job: RefinementJob, error: ErrorInfo | None = None) -> None:
    job.status = "failed" if error else "completed"
    job.error = error.model_dump() if error else None
    job.lease_expires_at = None
    job.finished_at = datetime.now(UTC)
    await ledger.recover(session, ProviderCall.refinement_job_id == job.id, f"job_{job.status}")


class JobMeter(Meter):
    """Reserves each refinement call against its budget before dispatch."""

    def __init__(
        self,
        session: AsyncSession,
        job_id: UUID,
        token: UUID,
        owner: Owner,
        prices: dict[str, PriceLimit],
        check: BudgetCheck,
    ) -> None:
        super().__init__()
        self.session = session
        self.job_id = job_id
        self.token = token
        self.owner = owner
        self.prices = prices
        self.check = check
        self.count = 0

    async def open(self, request: ModelRequest) -> UUID:
        limit = self.prices.get(request.model_id)
        plan = ledger.model_plan(
            request,
            limit.pricing if limit else None,
            limit.max_context_tokens if limit and limit.max_context_tokens else None,
        )
        self.count += 1
        async with self.session.begin():
            job = await active_job(self.session, self.job_id, self.token)
            if job is None:
                raise CallRefused
            await self.check(self.session, plan.reserved)
            key = f"{self.owner.purpose}:{self.job_id}:{self.count}"
            call_id = await ledger.reserve(self.session, key, self.owner, plan, self.token)
            job.lease_expires_at = datetime.now(UTC) + LEASE
        async with self.session.begin():
            dispatched = await active_job(
                self.session, self.job_id, self.token
            ) is not None and await ledger.mark_dispatched(
                self.session, call_id, self.token, request.timeout_seconds
            )
            if not dispatched:
                await ledger.release(self.session, call_id, self.token, "dispatch_refused")
        if not dispatched:
            raise CallRefused
        return call_id

    async def settle_late(self) -> None:
        """Record this worker's own charges after its lease was fenced or the job stopped."""
        async with self.session.begin():
            await self.settle_pending(self.session, self.token)


def refused(exc: BudgetRefused, exhausted: str, unavailable: str) -> ErrorInfo:
    if exc.code == "cost_unavailable":
        return ErrorInfo(
            code=unavailable,
            message="An earlier call has an unknown cost, so no more calls can be reserved.",
        )
    return ErrorInfo(
        code=exhausted,
        message="The estimated maximum cost of the next call exceeds the remaining budget.",
    )


async def run_calibration(
    session: AsyncSession, settings: Settings, job_id: UUID, token: UUID, suite_id: UUID
) -> None:
    async with session.begin():
        job = await session.get_one(RefinementJob, job_id)
        suite = await session.get_one(CalibrationSuite, suite_id)
        project = await session.get_one(Project, suite.project_id)
        labels = LABELS.validate_python(suite.examples)
        config = CalibrationManifest.model_validate(job.manifest)

    async def check(session: AsyncSession, reserved: Decimal | None) -> None:
        await ledger.check_budget(session, "job", job_id, config.max_cost_usd, reserved)

    owner = Owner(
        organization_id=project.organization_id,
        project_id=project.id,
        purpose="calibration",
        refinement_job_id=job_id,
    )
    meter = JobMeter(session, job_id, token, owner, config.prices, check)
    for index, label in enumerate(labels):
        try:
            with metering(meter):
                result = await observe(settings, project.organization_id, config, label, index)
        except BudgetRefused as exc:
            error = refused(exc, "calibration_budget_exhausted", "calibration_cost_unavailable")
            async with session.begin():
                if current := await active_job(session, job_id, token):
                    await meter.settle_pending(session, token)
                    await finish(session, current, error)
                    return
            await meter.settle_late()
            return
        except CallRefused:
            await meter.settle_late()
            return
        async with session.begin():
            current = await active_job(session, job_id, token)
            if current is not None:
                current.results = [*current.results, result.model_dump(mode="json")]
                # The observation and the charges of its calls commit together.
                await meter.settle_pending(session, token)
                totals = await ledger.scope_totals(
                    session, ProviderCall.refinement_job_id == job_id
                )
                if totals.unknown_calls:
                    await finish(
                        session,
                        current,
                        ErrorInfo(
                            code="calibration_cost_unavailable",
                            message=(
                                "A judge call did not report enough usage to enforce the budget."
                            ),
                        ),
                    )
                    return
                if totals.committed_usd > config.max_cost_usd:
                    await finish(
                        session,
                        current,
                        ErrorInfo(
                            code="calibration_budget_exhausted",
                            message="The judge exceeded the calibration cost limit.",
                        ),
                    )
                    return
                current.lease_expires_at = datetime.now(UTC) + LEASE
        if current is None:
            await meter.settle_late()
            return
    async with session.begin():
        if current := await active_job(session, job_id, token):
            await finish(session, current)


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
    session: AsyncSession, settings: Settings, job_id: UUID, token: UUID, study_id: UUID
) -> None:
    async with session.begin():
        job = await session.get_one(RefinementJob, job_id)
        study = await session.get_one(OptimizationStudy, study_id)
        baseline = await session.get_one(EvaluationRun, study.development_run_id)
        target = RunManifest.model_validate(baseline.manifest).target
        project = await session.get_one(Project, study.project_id)
        config = RoundManifest.model_validate(job.manifest)
        limit = FrozenStudy.model_validate(study.options).max_cost_usd
        previous = await previous_development_feedback(session, study.id)
        iteration = await session.scalar(
            select(func.count())
            .select_from(RefinementJob)
            .where(RefinementJob.study_id == study.id)
        )
        source = study.source

    async def check(session: AsyncSession, reserved: Decimal | None) -> None:
        # The optimizer spends from the study budget that also covers its trial runs.
        legacy = await study_legacy_totals(session, study)
        await ledger.check_budget(session, "study", study_id, limit, reserved, legacy)

    owner = Owner(
        organization_id=project.organization_id,
        project_id=project.id,
        purpose="optimizer",
        study_id=study_id,
        refinement_job_id=job_id,
    )
    meter = JobMeter(session, job_id, token, owner, config.prices, check)
    try:
        with metering(meter):
            candidates, metrics, error = await generate_prompts(
                settings,
                project.organization_id,
                config,
                target,
                source,
                previous,
                iteration or 1,
            )
    except BudgetRefused as exc:
        candidates, metrics = [], None
        error = refused(exc, "refinement_budget_insufficient", "study_cost_unavailable")
    except CallRefused:
        await meter.settle_late()
        return
    async with session.begin():
        current = await active_job(session, job_id, token)
        if current is not None:
            current.metrics = metrics.model_dump(mode="json") if metrics else None
            # The candidates and the optimizer's charge commit together.
            await meter.settle_pending(session, token)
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
            await finish(session, current, error)
    if current is None:
        await meter.settle_late()


async def drain_refinement(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> bool:
    async with sessions() as session:
        claimed = await claim_job(session)
        if claimed is None:
            return False
        job_id, token = claimed
        try:
            async with session.begin():
                job = await session.get_one(RefinementJob, job_id)
            if job.suite_id is not None:
                await run_calibration(session, settings, job_id, token, job.suite_id)
            else:
                assert job.study_id is not None
                await run_generation(session, settings, job_id, token, job.study_id)
        except Exception as exc:
            logger.error(
                "refinement.failed", extra={"job_id": str(job_id), "error_type": type(exc).__name__}
            )
            async with session.begin():
                if current := await active_job(session, job_id, token):
                    await finish(
                        session,
                        current,
                        ErrorInfo(
                            code="refinement_failed", message="The worker could not finish the job."
                        ),
                    )
    return True
