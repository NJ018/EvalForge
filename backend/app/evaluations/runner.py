import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.core.config import Settings
from backend.app.db.models import CaseAttempt, DatasetVersion, EvaluationRun, Project, RunCase
from backend.app.evaluations.grading import exact_match, grade_with_judge
from backend.app.evaluations.http_target import (
    HttpTargetError,
    HttpTargetResponse,
    execute_http_target,
)
from backend.app.evaluations.schemas import (
    RUBRIC_JUDGE,
    CaseStatus,
    DatasetCase,
    ErrorInfo,
    Grade,
    RunManifest,
)
from backend.app.gateway.base import GatewayError, ModelRequest, ModelResponse
from backend.app.gateway.routing import model_gateway

logger = logging.getLogger("evalforge.runner")
CASE_LEASE = timedelta(minutes=3)


async def claim_next(session: AsyncSession) -> UUID | None:
    async with session.begin():
        expired = await session.scalars(
            select(EvaluationRun)
            .where(EvaluationRun.status == "running", EvaluationRun.lease_expires_at <= func.now())
            .limit(20)
            .with_for_update(skip_locked=True)
        )
        for expired_run in expired:
            await fail_run(
                session,
                expired_run,
                ErrorInfo(code="worker_interrupted", message="The worker lease expired."),
            )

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
        run.status = "running"
        run.started_at = now
        run.lease_expires_at = now + CASE_LEASE
        return run.id


async def fail_run(session: AsyncSession, run: EvaluationRun, error: ErrorInfo) -> None:
    now = datetime.now(UTC)
    run.status = "failed"
    run.finished_at = now
    run.lease_expires_at = None
    run.error = error.model_dump()
    cases = await session.scalars(
        select(RunCase).where(RunCase.run_id == run.id, RunCase.status == "running")
    )
    for case in cases:
        case.status = "error"
        attempt = await session.get_one(CaseAttempt, (run.id, case.case_id, 1))
        if attempt.status == "running":
            attempt.status = "error"
            attempt.error = run.error
            attempt.finished_at = now
        elif (judge := RunManifest.model_validate(run.manifest).judge) is not None:
            interrupted = Grade(
                grader_version_id=RUBRIC_JUDGE,
                status="grader_error",
                reason=error.message,
                requested_model_id=judge.model_id,
                error=error,
            )
            case.grades = [*case.grades, interrupted.model_dump()]


async def active_run(session: AsyncSession, run_id: UUID) -> EvaluationRun | None:
    return await session.scalar(
        select(EvaluationRun)
        .where(
            EvaluationRun.id == run_id,
            EvaluationRun.status == "running",
            EvaluationRun.lease_expires_at > func.now(),
        )
        .with_for_update()
    )


async def start_case(
    session: AsyncSession, run_id: UUID, case_id: str, model_id: str | None
) -> bool:
    async with session.begin():
        run = await active_run(session, run_id)
        if run is None:
            return False
        now = datetime.now(UTC)
        run.lease_expires_at = now + CASE_LEASE
        case = await session.get_one(RunCase, (run_id, case_id))
        case.status = "running"
        session.add(
            CaseAttempt(
                run_id=run_id,
                case_id=case_id,
                number=1,
                status="running",
                requested_model_id=model_id,
                started_at=now,
            )
        )
        return True


async def record_target(
    session: AsyncSession,
    run_id: UUID,
    case: DatasetCase,
    response: ModelResponse | HttpTargetResponse | None,
    error: ErrorInfo | None,
    http_status: int | None,
) -> Grade | None:
    async with session.begin():
        if await active_run(session, run_id) is None:
            return None
        result = await session.get_one(RunCase, (run_id, case.id))
        attempt = await session.get_one(CaseAttempt, (run_id, case.id, 1))
        attempt.finished_at = datetime.now(UTC)
        attempt.http_status = http_status
        grade = exact_match(response.text if response else None, case.expected.reference_answer)
        result.grades = [grade.model_dump()]
        if response is not None:
            attempt.status = "succeeded"
            attempt.output = response.text
            if isinstance(response, ModelResponse):
                attempt.reported_model_id = response.model_id
        else:
            attempt.status = "error"
            attempt.error = error.model_dump() if error else None
        return grade


def case_status(grades: list[Grade]) -> CaseStatus:
    if any(grade.status != "graded" for grade in grades):
        return "error"
    if any(grade.passed is False for grade in grades):
        return "fail"
    return "pass"


async def evaluate_case(
    session: AsyncSession,
    settings: Settings,
    run_id: UUID,
    organization_id: UUID,
    manifest: RunManifest,
    case: DatasetCase,
) -> bool:
    model_id = manifest.target.model_id
    if not await start_case(session, run_id, case.id, model_id):
        return False

    response: ModelResponse | HttpTargetResponse | None = None
    error = None
    http_status = None
    try:
        if manifest.target.http is not None:
            response = await execute_http_target(
                settings, organization_id, manifest.target.http, run_id, case
            )
            http_status = response.status_code
        else:
            assert model_id is not None
            response = await model_gateway(settings, organization_id, model_id).generate(
                ModelRequest(
                    model_id=model_id,
                    messages=case.input.messages,
                    timeout_seconds=manifest.execution.timeout_seconds,
                    max_output_tokens=manifest.execution.max_output_tokens,
                )
            )
    except GatewayError as exc:
        error = ErrorInfo(code=exc.code, message=str(exc))
        if isinstance(exc, HttpTargetError):
            http_status = exc.status_code

    exact = await record_target(session, run_id, case, response, error, http_status)
    if exact is None:
        return False
    grades = [exact]
    if manifest.judge is not None:
        grades.append(
            await grade_with_judge(
                settings,
                organization_id,
                manifest.judge,
                manifest.execution,
                case,
                response.text if response else None,
            )
        )

    async with session.begin():
        if await active_run(session, run_id) is None:
            return False
        result = await session.get_one(RunCase, (run_id, case.id))
        result.grades = [grade.model_dump() for grade in grades]
        result.status = case_status(grades)
        return True


async def drain_next(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> bool:
    async with sessions() as session:
        run_id = await claim_next(session)
        if run_id is None:
            return False

        try:
            async with session.begin():
                run = await session.get_one(EvaluationRun, run_id)
                project = await session.get_one(Project, run.project_id)
                dataset = await session.get_one(DatasetVersion, run.dataset_version_id)
                organization_id = project.organization_id
                manifest = RunManifest.model_validate(run.manifest)
                cases = [DatasetCase.model_validate(case) for case in dataset.cases]
            for case in cases:
                if not await evaluate_case(
                    session, settings, run_id, organization_id, manifest, case
                ):
                    return True
            async with session.begin():
                current = await active_run(session, run_id)
                if current is not None:
                    current.status = "completed"
                    current.finished_at = datetime.now(UTC)
                    current.lease_expires_at = None
        except Exception as exc:
            logger.error(
                "run.failed", extra={"run_id": str(run_id), "error_type": type(exc).__name__}
            )
            async with session.begin():
                current = await active_run(session, run_id)
                if current is not None:
                    await fail_run(
                        session,
                        current,
                        ErrorInfo(
                            code="run_execution_error",
                            message="The worker could not finish the run.",
                        ),
                    )
    return True
