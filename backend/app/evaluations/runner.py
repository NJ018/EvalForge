import asyncio
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from random import uniform
from time import perf_counter
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.config import Settings
from backend.app.db.models import CaseAttempt, DatasetVersion, EvaluationRun, Project, RunCase
from backend.app.evaluations.grading import exact_match, grade_with_judge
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
        organization_id: UUID,
        manifest: RunManifest,
    ) -> None:
        self.session = session
        self.settings = settings
        self.run_id = run_id
        self.lease = lease
        self.organization_id = organization_id
        self.manifest = manifest
        self.known_cost = Decimal(0)
        self.unknown_cost = False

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

    def record_cost(self, metrics: CallMetrics | None) -> None:
        if metrics is None or metrics.estimated_cost_usd is None:
            self.unknown_cost = True
        else:
            self.known_cost += metrics.estimated_cost_usd

    def load_cost(self, attempts: list[CaseAttempt]) -> None:
        for attempt in attempts:
            if attempt.status != "running":
                self.record_cost(
                    CallMetrics.model_validate(attempt.metrics) if attempt.metrics else None
                )
            if attempt.grades is not None and attempt.judge_started_at is not None:
                judge = next(
                    (
                        Grade.model_validate(item)
                        for item in attempt.grades
                        if item["grader_version_id"] == RUBRIC_JUDGE
                    ),
                    None,
                )
                if judge is not None and judge.metrics is not None:
                    self.record_cost(judge.metrics)

    def budget_error(self, run: EvaluationRun, *, finished: bool = False) -> ErrorInfo | None:
        budget = self.manifest.budget
        if budget.max_duration_seconds is not None and run.started_at is not None:
            if datetime.now(UTC) >= run.started_at + timedelta(seconds=budget.max_duration_seconds):
                return ErrorInfo(
                    code="time_budget_exhausted", message="The run reached its time limit."
                )
        if budget.max_cost_usd is not None:
            if self.unknown_cost:
                return ErrorInfo(
                    code="cost_unavailable",
                    message="A call did not report enough usage to enforce the cost limit.",
                )
            limit = budget.max_cost_usd
            if self.known_cost > limit or (self.known_cost == limit and not finished):
                return ErrorInfo(
                    code="cost_budget_exhausted", message="The run reached its cost limit."
                )
        return None

    async def allow_call(self) -> bool:
        run = await self.locked_run()
        if run is None:
            return False
        if run.status == "cancelling":
            await finish_run(self.session, run, "cancelled")
            return False
        if error := self.budget_error(run):
            await finish_run(self.session, run, "budget_exhausted", error)
            return False
        run.lease_expires_at = datetime.now(UTC) + CASE_LEASE
        return True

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
        async with self.session.begin():
            if not await self.allow_call():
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

        started = perf_counter()
        response: ModelResponse | HttpTargetResponse | None = None
        error = None
        http_status = None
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
                assert target.model_id is not None
                response = await model_gateway(
                    self.settings, self.organization_id, target.model_id
                ).generate(
                    ModelRequest(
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
                )
        except GatewayError as exc:
            error = ErrorInfo(code=exc.code, message=str(exc))
            if isinstance(exc, HttpTargetError):
                http_status = exc.status_code

        model_response = response if isinstance(response, ModelResponse) else None
        metrics = call_metrics(started, model_response, target.model_id, self.manifest.model_prices)
        async with self.session.begin():
            if await self.locked_run() is None:
                return None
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
        self.record_cost(metrics)
        return attempt

    async def recover_attempt(self, attempt: CaseAttempt) -> bool:
        async with self.session.begin():
            if await self.locked_run() is None:
                return False
            attempt.status = "error"
            attempt.finished_at = datetime.now(UTC)
            attempt.error = INTERRUPTED.model_dump()
        self.record_cost(None)
        return True

    async def grade_attempt(self, case: DatasetCase, attempt: CaseAttempt) -> list[Grade] | None:
        grades = (
            [exact_match(attempt.output, case.expected.reference_answer)]
            if case.evidence is None or case.evidence.require_exact_match
            else []
        )
        judge = self.manifest.judge
        if judge is not None:
            if attempt.judge_started_at is not None:
                grades.append(interrupted_judge(self.manifest, INTERRUPTED))
            elif attempt.output and attempt.output.strip():
                async with self.session.begin():
                    if not await self.allow_call():
                        return None
                    attempt.judge_started_at = datetime.now(UTC)
                grades.append(
                    await grade_with_judge(
                        self.settings,
                        self.organization_id,
                        judge,
                        self.manifest.execution,
                        case,
                        attempt.output,
                        self.manifest.model_prices,
                    )
                )
            else:
                grades.append(
                    Grade(
                        grader_version_id=RUBRIC_JUDGE,
                        status="insufficient_evidence",
                        reason="The judge requires a nonblank target output.",
                    )
                )
            if grades[-1].metrics is not None:
                self.record_cost(grades[-1].metrics)
        async with self.session.begin():
            if await self.locked_run() is None:
                return None
            attempt.grades = [grade.model_dump(mode="json") for grade in grades]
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
            elif error := self.budget_error(run, finished=True):
                await finish_run(self.session, run, "budget_exhausted", error)
            else:
                await finish_run(self.session, run, "completed")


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
                execution = RunExecution(
                    session,
                    settings,
                    run_id,
                    lease,
                    project.organization_id,
                    RunManifest.model_validate(run.manifest),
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
                execution.load_cost(attempts)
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
