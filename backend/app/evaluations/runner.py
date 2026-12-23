import asyncio
import logging
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from random import uniform
from time import perf_counter
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.accounting import ledger
from backend.app.accounting.ledger import CallRefused, Meter, Outcome, Owner, Plan, metering
from backend.app.accounting.schemas import ZERO, CostTotals
from backend.app.core.config import Settings
from backend.app.db.models import (
    CaseAttempt,
    DatasetVersion,
    EvaluationRun,
    OptimizationStudy,
    Project,
    ProviderCall,
    RunCase,
)
from backend.app.evaluations.grading import exact_match, grade_with_judge, judge_request
from backend.app.evaluations.http_target import (
    HttpTargetError,
    HttpTargetResponse,
    approved_endpoint,
    execute_http_target,
)
from backend.app.evaluations.metrics import call_metrics
from backend.app.evaluations.schemas import (
    RUBRIC_JUDGE,
    CallMetrics,
    CaseStatus,
    DatasetCase,
    ErrorInfo,
    Grade,
    RunManifest,
    RunStatus,
)
from backend.app.evidence.fixtures import fixture_trace
from backend.app.evidence.service import TraceRedactor, append_trace
from backend.app.gateway.base import GatewayError, Message, ModelRequest, ModelResponse
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.gateway.routing import model_gateway

logger = logging.getLogger("evalforge.runner")
CASE_LEASE = timedelta(minutes=3)
INTERRUPTED = ErrorInfo(
    code="worker_interrupted", message="The worker lost its lease before recording an outcome."
)


def interrupted_judge(manifest: RunManifest, error: ErrorInfo) -> Grade:
    assert manifest.judge is not None
    return Grade(
        grader_version_id=RUBRIC_JUDGE,
        status="grader_error",
        reason=error.message,
        requested_model_id=manifest.judge.model_id,
        error=error,
        metrics=CallMetrics(),
    )


async def finish_run(
    session: AsyncSession, run: EvaluationRun, status: RunStatus, error: ErrorInfo | None = None
) -> None:
    now = datetime.now(UTC)
    run.status = status
    run.finished_at = now
    run.error = error.model_dump() if error else None
    run.lease_token = None
    run.lease_expires_at = None
    # Calls still in flight keep their reservation as an unsettled charge.
    await ledger.recover(session, ProviderCall.run_id == run.id, f"run_{status}")
    if status == "completed":
        return

    attempts = await session.scalars(
        select(CaseAttempt).where(CaseAttempt.run_id == run.id, CaseAttempt.grades.is_(None))
    )
    for attempt in attempts:
        if attempt.status == "running":
            attempt.status = "error"
            attempt.error = INTERRUPTED.model_dump()
            attempt.finished_at = now
        if attempt.judge_started_at is not None:
            manifest = RunManifest.model_validate(run.manifest)
            attempt.grades = [
                interrupted_judge(manifest, INTERRUPTED).model_dump(mode="json"),
            ]
    await session.execute(
        update(RunCase)
        .where(RunCase.run_id == run.id, RunCase.status.in_(("pending", "running")))
        .values(status="error" if status == "failed" else "skipped")
    )


async def claim_next(session: AsyncSession) -> tuple[UUID, UUID] | None:
    async with session.begin():
        expired = await session.scalars(
            select(EvaluationRun)
            .where(
                EvaluationRun.status.in_(("running", "cancelling")),
                or_(
                    EvaluationRun.lease_expires_at.is_(None),
                    EvaluationRun.lease_expires_at <= func.now(),
                ),
            )
            .limit(20)
            .with_for_update(skip_locked=True)
        )
        for expired_run in expired:
            if expired_run.status == "cancelling":
                await finish_run(session, expired_run, "cancelled")
            else:
                expired_run.status = "queued"
                expired_run.lease_token = None
                expired_run.lease_expires_at = None
                # The previous worker's lease is fenced from here on. Its unsent reservations
                # are released and its sent calls stay charged at their reservation.
                await ledger.recover(session, ProviderCall.run_id == expired_run.id, "worker_lost")

        run = await session.scalar(
            select(EvaluationRun)
            .where(EvaluationRun.status == "queued")
            .order_by(EvaluationRun.created_at, EvaluationRun.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if run is None:
            return None
        now = datetime.now(UTC)
        lease = uuid4()
        run.status = "running"
        run.started_at = run.started_at or now
        run.lease_expires_at = now + CASE_LEASE
        run.lease_token = lease
        return run.id, lease


def grade_status(grades: list[Grade]) -> CaseStatus:
    if any(grade.status != "graded" or grade.passed is None for grade in grades):
        return "error"
    return "pass" if all(grade.passed for grade in grades) else "fail"


def retryable(attempt: CaseAttempt) -> bool:
    if attempt.status != "error" or attempt.error is None:
        return False
    return (
        attempt.error["code"]
        in {
            "model_timeout",
            "provider_transient",
            "http_target_timeout",
            "http_target_error",
            "worker_interrupted",
        }
        or attempt.error["code"] == "http_target_status"
        and attempt.http_status in {408, 429, 500, 502, 503, 504}
    )


class RunExecution:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        run_id: UUID,
        lease: UUID,
        project: Project,
        manifest: RunManifest,
        context_limits: dict[str, int] | None = None,
        legacy: CostTotals | None = None,
    ) -> None:
        self.session = session
        self.settings = settings
        self.run_id = run_id
        self.lease = lease
        self.organization_id = project.organization_id
        self.project_id = project.id
        self.manifest = manifest
        # Study trials freeze context limits, which bound the reservations of requests that fit.
        self.context_limits = context_limits or {}
        # Charges of attempts recorded before the provider-call ledger existed.
        self.legacy = legacy or CostTotals()

    async def locked_run(self) -> EvaluationRun | None:
        return await self.session.scalar(
            select(EvaluationRun)
            .where(
                EvaluationRun.id == self.run_id,
                EvaluationRun.lease_token == self.lease,
                EvaluationRun.lease_expires_at > func.now(),
                EvaluationRun.status.in_(("running", "cancelling")),
            )
            .execution_options(populate_existing=True)
            .with_for_update()
        )

    def plan(self, request: ModelRequest) -> Plan:
        return ledger.model_plan(
            request,
            self.manifest.model_prices.get(request.model_id),
            self.context_limits.get(request.model_id),
        )

    def owner(self, purpose: str, case_id: str, repeat: int, number: int) -> Owner:
        trial = self.manifest.prompt_trial
        return Owner(
            organization_id=self.organization_id,
            project_id=self.project_id,
            purpose="judge" if purpose == "judge" else "target",
            study_id=trial.study_id if trial is not None else None,
            run_id=self.run_id,
            case_id=case_id,
            repeat=repeat,
            attempt_number=number,
        )

    async def reserve(
        self, purpose: str, case_id: str, repeat: int, number: int, plan: Plan
    ) -> UUID:
        key = f"run:{self.run_id}:{case_id}:{repeat}:{number}:{purpose}"
        return await ledger.reserve(
            self.session, key, self.owner(purpose, case_id, repeat, number), plan, self.lease
        )

    async def budget_error(
        self, run: EvaluationRun, reserved: Decimal | None, *, finished: bool = False
    ) -> ErrorInfo | None:
        budget = self.manifest.budget
        if budget.max_duration_seconds is not None and run.started_at is not None:
            if datetime.now(UTC) >= run.started_at + timedelta(seconds=budget.max_duration_seconds):
                return ErrorInfo(
                    code="time_budget_exhausted", message="The run reached its time limit."
                )
        if budget.max_cost_usd is not None:
            # The run row is locked, so no other worker can reserve against this budget now.
            totals = await ledger.scope_totals(self.session, ProviderCall.run_id == self.run_id)
            totals += self.legacy
            if totals.unknown_calls or (not finished and reserved is None):
                return ErrorInfo(
                    code="cost_unavailable",
                    message="A call did not report enough usage to enforce the cost limit.",
                )
            committed = totals.committed_usd
            limit = budget.max_cost_usd
            exhausted = committed > limit
            if not finished and reserved is not None:
                # A fully committed run admits nothing more, not even a zero-cost call.
                exhausted = exhausted or committed >= limit or committed + reserved > limit
            if exhausted:
                return ErrorInfo(
                    code="cost_budget_exhausted", message="The run reached its cost limit."
                )
        return None

    async def admit(self, reserved: Decimal | None) -> EvaluationRun | None:
        """Inside a transaction, stop the run if needed or extend its lease for one more call."""
        run = await self.locked_run()
        if run is None:
            return None
        if run.status == "cancelling":
            await finish_run(self.session, run, "cancelled")
            return None
        if error := await self.budget_error(run, reserved):
            await finish_run(self.session, run, "budget_exhausted", error)
            return None
        run.lease_expires_at = datetime.now(UTC) + CASE_LEASE
        return run

    async def dispatch(self, call_id: UUID, timeout_seconds: int) -> bool:
        """Commit the dispatched state before any request leaves the worker."""
        async with self.session.begin():
            if await self.locked_run() is not None and await ledger.mark_dispatched(
                self.session, call_id, self.lease, timeout_seconds
            ):
                return True
            await ledger.release(self.session, call_id, self.lease, "dispatch_refused")
            return False

    async def settle_late(self, settle: list[tuple[UUID, Outcome]]) -> None:
        """Record the charge of this worker's own calls after its lease was fenced."""
        async with self.session.begin():
            for call_id, outcome in settle:
                await ledger.settle(self.session, call_id, self.lease, outcome)

    def can_retry(self, attempt: CaseAttempt) -> bool:
        if attempt.number >= self.manifest.execution.max_attempts or not retryable(attempt):
            return False
        http = self.manifest.target.http
        if http is None:
            return True
        endpoint = approved_endpoint(self.settings, self.organization_id, http)
        return http.supports_idempotency and endpoint is not None and endpoint.supports_idempotency

    async def execute_target(
        self, case: DatasetCase, repeat: int, number: int
    ) -> CaseAttempt | None:
        target = self.manifest.target
        trial = self.manifest.prompt_trial
        system_prompt = trial.system_prompt if trial is not None else target.system_prompt
        instructions = [system_prompt] if system_prompt else []
        if target.constraints:
            instructions.append("Required constraints\n" + "\n".join(target.constraints))
        request = None
        if target.http is not None:
            plan = ledger.http_plan(target.http.endpoint_id)
            timeout_seconds = target.http.timeout_seconds
        else:
            assert target.model_id is not None
            request = ModelRequest(
                model_id=target.model_id,
                messages=[
                    Message(role="system", content="\n\n".join(instructions)),
                    *case.input.messages,
                ]
                if instructions
                else case.input.messages,
                timeout_seconds=self.manifest.execution.timeout_seconds,
                max_output_tokens=self.manifest.execution.max_output_tokens,
            )
            plan = self.plan(request)
            timeout_seconds = request.timeout_seconds
        async with self.session.begin():
            if await self.admit(plan.reserved) is None:
                return None
            result = await self.session.get_one(RunCase, (self.run_id, case.id))
            result.status = "running"
            attempt = CaseAttempt(
                run_id=self.run_id,
                case_id=case.id,
                repeat=repeat,
                number=number,
                status="running",
                requested_model_id=target.model_id,
                started_at=datetime.now(UTC),
            )
            self.session.add(attempt)
            await self.session.flush()
            call_id = await self.reserve("target", case.id, repeat, number, plan)

        started = perf_counter()
        response: ModelResponse | HttpTargetResponse | None = None
        error = None
        http_status = None
        sent = True
        gateway = None
        if request is not None:
            try:
                gateway = model_gateway(self.settings, self.organization_id, request.model_id)
            except GatewayError as exc:
                error = ErrorInfo(code=exc.code, message=str(exc))
                sent = exc.sent
        if error is None:
            if not await self.dispatch(call_id, timeout_seconds):
                return None
            try:
                if target.http is not None:
                    response = await execute_http_target(
                        self.settings,
                        self.organization_id,
                        target.http,
                        self.run_id,
                        case,
                        repeat,
                        number,
                    )
                    http_status = response.status_code
                else:
                    assert gateway is not None and request is not None
                    response = await gateway.generate(request)
            except GatewayError as exc:
                error = ErrorInfo(code=exc.code, message=str(exc))
                sent = exc.sent
                if isinstance(exc, HttpTargetError):
                    http_status = exc.status_code

        model_response = response if isinstance(response, ModelResponse) else None
        metrics = call_metrics(started, model_response, target.model_id, self.manifest.model_prices)
        outcome = Outcome(
            response=model_response,
            error_code=error.code if error else None,
            sent=sent,
            request_id=response.trace_id if isinstance(response, HttpTargetResponse) else None,
        )
        async with self.session.begin():
            fenced = await self.locked_run() is None
            if not fenced:
                attempt.finished_at = datetime.now(UTC)
                attempt.metrics = metrics.model_dump(mode="json")
                attempt.status = "succeeded" if response else "error"
                attempt.output = response.text if response else None
                attempt.reported_model_id = model_response.model_id if model_response else None
                attempt.http_status = http_status
                attempt.trace_id = (
                    response.trace_id if isinstance(response, HttpTargetResponse) else None
                )
                attempt.error = error.model_dump() if error else None
                # The charge and the result commit together.
                await ledger.settle(self.session, call_id, self.lease, outcome)
                if (
                    model_response
                    and target.model_id == MOCK_MODEL
                    and not instructions
                    and len(case.input.messages) == 1
                ):
                    message = case.input.messages[0]
                    batch = fixture_trace(message.content) if message.role == "user" else None
                    if batch is not None:
                        await append_trace(
                            self.session,
                            (self.run_id, case.id, number, repeat),
                            batch,
                            TraceRedactor(self.settings, self.organization_id),
                        )
        if fenced:
            await self.settle_late([(call_id, outcome)])
            return None
        return attempt

    async def recover_attempt(self, attempt: CaseAttempt) -> bool:
        async with self.session.begin():
            if await self.locked_run() is None:
                return False
            # Normally recovered when the run was reclaimed. A sent call is never assumed free.
            await ledger.recover(
                self.session,
                (ProviderCall.run_id == self.run_id)
                & (ProviderCall.case_id == attempt.case_id)
                & (ProviderCall.repeat == attempt.repeat)
                & (ProviderCall.attempt_number == attempt.number)
                & (ProviderCall.lease_token != self.lease),
                "worker_lost",
            )
            attempt.status = "error"
            attempt.finished_at = datetime.now(UTC)
            attempt.error = INTERRUPTED.model_dump()
        return True

    async def grade_attempt(self, case: DatasetCase, attempt: CaseAttempt) -> list[Grade] | None:
        grades = (
            [exact_match(attempt.output, case.expected.reference_answer)]
            if case.evidence is None or case.evidence.require_exact_match
            else []
        )
        judge = self.manifest.judge
        meter: JudgeMeter | None = None
        if judge is not None:
            if attempt.judge_started_at is not None:
                grades.append(interrupted_judge(self.manifest, INTERRUPTED))
            elif attempt.output and attempt.output.strip():
                request = judge_request(judge, self.manifest.execution, case, attempt.output)
                plan = self.plan(request) if request is not None else None
                async with self.session.begin():
                    if await self.admit(plan.reserved if plan else ZERO) is None:
                        return None
                    attempt.judge_started_at = datetime.now(UTC)
                    if plan is not None:
                        call_id = await self.reserve(
                            "judge", case.id, attempt.repeat, attempt.number, plan
                        )
                        meter = JudgeMeter(self, call_id)
                try:
                    with metering(meter) if meter is not None else nullcontext():
                        grade = await grade_with_judge(
                            self.settings,
                            self.organization_id,
                            judge,
                            self.manifest.execution,
                            case,
                            attempt.output,
                            self.manifest.model_prices,
                        )
                except CallRefused:
                    return None
                grades.append(grade)
            else:
                grades.append(
                    Grade(
                        grader_version_id=RUBRIC_JUDGE,
                        status="insufficient_evidence",
                        reason="The judge requires a nonblank target output.",
                    )
                )
        async with self.session.begin():
            fenced = await self.locked_run() is None
            if not fenced:
                attempt.grades = [grade.model_dump(mode="json") for grade in grades]
                if meter is not None:
                    await meter.close(self.session)
        if fenced:
            if meter is not None:
                await self.settle_late(meter.pending)
            return None
        return grades

    async def evaluate_case(
        self, case: DatasetCase, prior_attempts: dict[tuple[str, int], CaseAttempt]
    ) -> bool:
        outcomes: list[CaseStatus] = []
        for repeat in range(1, self.manifest.execution.repeats_per_case + 1):
            attempt = prior_attempts.get((case.id, repeat))
            if attempt is not None and attempt.status == "running":
                if not await self.recover_attempt(attempt):
                    return False
            if attempt is None:
                attempt = await self.execute_target(case, repeat, 1)
            while attempt is not None and attempt.grades is None and self.can_retry(attempt):
                await asyncio.sleep(uniform(0.1, 0.3) * 2 ** (attempt.number - 1))
                attempt = await self.execute_target(case, repeat, attempt.number + 1)
            if attempt is None:
                return False
            grades = (
                [Grade.model_validate(grade) for grade in attempt.grades]
                if attempt.grades is not None
                else await self.grade_attempt(case, attempt)
            )
            if grades is None:
                return False
            outcomes.append(grade_status(grades) if attempt.status == "succeeded" else "error")
            if repeat == 1:
                async with self.session.begin():
                    if await self.locked_run() is None:
                        return False
                    result = await self.session.get_one(RunCase, (self.run_id, case.id))
                    result.grades = [grade.model_dump(mode="json") for grade in grades]

        async with self.session.begin():
            if await self.locked_run() is None:
                return False
            result = await self.session.get_one(RunCase, (self.run_id, case.id))
            result.status = (
                "error" if "error" in outcomes else "fail" if "fail" in outcomes else "pass"
            )
        return True

    async def finish(self) -> None:
        async with self.session.begin():
            run = await self.locked_run()
            if run is None:
                return
            if run.status == "cancelling":
                await finish_run(self.session, run, "cancelled")
            elif error := await self.budget_error(run, ZERO, finished=True):
                await finish_run(self.session, run, "budget_exhausted", error)
            else:
                await finish_run(self.session, run, "completed")


class JudgeMeter(Meter):
    """Dispatches the single judge call that the runner already reserved."""

    def __init__(self, execution: RunExecution, call_id: UUID) -> None:
        super().__init__()
        self.execution = execution
        self.call_id = call_id
        self.opened = False

    async def open(self, request: ModelRequest) -> UUID:
        if self.opened:
            raise RuntimeError("A judge reservation covers one call.")
        self.opened = True
        if not await self.execution.dispatch(self.call_id, request.timeout_seconds):
            raise CallRefused
        return self.call_id

    async def close(self, session: AsyncSession) -> None:
        """Settle the call, or release the reservation when the judge never sent it."""
        if self.pending:
            await self.settle_pending(session, self.execution.lease)
        elif not self.opened:
            await ledger.release(session, self.call_id, self.execution.lease, "not_dispatched")


async def trial_context_limits(session: AsyncSession, manifest: RunManifest) -> dict[str, int]:
    """Study trials reserve with the context limits frozen when the study was created."""
    if manifest.prompt_trial is None:
        return {}
    study = await session.get_one(OptimizationStudy, manifest.prompt_trial.study_id)
    prices = study.options.get("prices", {})
    return {
        model: limit["max_context_tokens"]
        for model, limit in prices.items()
        if limit.get("pricing") is not None and limit.get("max_context_tokens")
    }


async def drain_next(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> bool:
    async with sessions() as session:
        claimed = await claim_next(session)
        if claimed is None:
            return False
        run_id, lease = claimed
        try:
            async with session.begin():
                run = await session.get_one(EvaluationRun, run_id)
                project = await session.get_one(Project, run.project_id)
                dataset = await session.get_one(DatasetVersion, run.dataset_version_id)
                manifest = RunManifest.model_validate(run.manifest)
                execution = RunExecution(
                    session,
                    settings,
                    run_id,
                    lease,
                    project,
                    manifest,
                    await trial_context_limits(session, manifest),
                    await ledger.run_legacy_totals(session, run_id),
                )
                completed = set(
                    await session.scalars(
                        select(RunCase.case_id).where(
                            RunCase.run_id == run_id, RunCase.status.in_(("pass", "fail", "error"))
                        )
                    )
                )
                attempts = list(
                    await session.scalars(
                        select(CaseAttempt)
                        .where(CaseAttempt.run_id == run_id)
                        .order_by(CaseAttempt.number)
                    )
                )
                latest = {(attempt.case_id, attempt.repeat): attempt for attempt in attempts}
            for raw_case in dataset.cases:
                if raw_case["id"] not in completed and not await execution.evaluate_case(
                    DatasetCase.model_validate(raw_case), latest
                ):
                    return True
            await execution.finish()
        except Exception as exc:
            logger.error(
                "run.failed", extra={"run_id": str(run_id), "error_type": type(exc).__name__}
            )
            async with session.begin():
                current = await session.scalar(
                    select(EvaluationRun)
                    .where(EvaluationRun.id == run_id, EvaluationRun.lease_token == lease)
                    .execution_options(populate_existing=True)
                    .with_for_update()
                )
                if current is not None:
                    if current.status == "cancelling":
                        await finish_run(session, current, "cancelled")
                    else:
                        await finish_run(
                            session,
                            current,
                            "failed",
                            ErrorInfo(
                                code="run_execution_error",
                                message="The worker could not finish the run.",
                            ),
                        )
    return True
