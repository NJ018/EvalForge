"""Provider-call ledger: read access for the project, reconciliation for administrators."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request
from sqlalchemy import select

from backend.app.accounting import ledger
from backend.app.accounting.schemas import (
    CallStatus,
    LegacyReconciliationCreate,
    ProviderCallDetail,
    ProviderCallRead,
    ReconciliationCreate,
    ReconciliationFields,
    ReconciliationRead,
)
from backend.app.api.evaluations import ScopedProject
from backend.app.api.projects import Admin, Session
from backend.app.core.errors import ApiError
from backend.app.core.operations import audit_event
from backend.app.db.models import (
    CaseAttempt,
    EvaluationRun,
    OptimizationStudy,
    Project,
    ProviderCall,
    ProviderCallReconciliation,
    RefinementJob,
)
from backend.app.evaluations.schemas import TERMINAL_RUNS, AttemptRead, CallMetrics, RunManifest
from backend.app.gateway.mock import MOCK_MODEL
from backend.app.refinement.schemas import RoundManifest

router = APIRouter(prefix="/api/v1/projects/{project_id}/provider-calls", tags=["costs"])
# Only finished calls are corrected. Active calls still belong to the worker that sent them, and
# released calls were proven never to leave EvalForge.
RECONCILABLE = ("settled", "unsettled", "reconciled")


@router.get("")
async def list_calls(
    project: ScopedProject,
    session: Session,
    run_id: UUID | None = None,
    study_id: UUID | None = None,
    job_id: UUID | None = None,
    status: CallStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[ProviderCallRead]:
    query = select(ProviderCall).where(ProviderCall.project_id == project.id)
    if run_id is not None:
        query = query.where(ProviderCall.run_id == run_id)
    if study_id is not None:
        query = query.where(ProviderCall.study_id == study_id)
    if job_id is not None:
        query = query.where(ProviderCall.refinement_job_id == job_id)
    if status is not None:
        query = query.where(ProviderCall.status == status)
    rows = await session.scalars(
        query.order_by(ProviderCall.created_at.desc(), ProviderCall.id.desc()).limit(limit)
    )
    return [ProviderCallRead.model_validate(row) for row in rows]


async def call_detail(session: Session, row: ProviderCall) -> ProviderCallDetail:
    records = await session.scalars(
        select(ProviderCallReconciliation)
        .where(ProviderCallReconciliation.provider_call_id == row.id)
        .order_by(ProviderCallReconciliation.created_at, ProviderCallReconciliation.id)
    )
    return ProviderCallDetail(
        **ProviderCallRead.model_validate(row).model_dump(),
        reconciliations=[ReconciliationRead.model_validate(item) for item in records],
    )


async def project_call(
    session: Session, project: Project, call_id: UUID, *, lock: bool = False
) -> ProviderCall:
    query = select(ProviderCall).where(
        ProviderCall.id == call_id,
        ProviderCall.project_id == project.id,
        ProviderCall.organization_id == project.organization_id,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = await session.scalar(query)
    if row is None:
        raise ApiError(404, "provider_call_not_found", "Provider call not found.")
    return row


@router.get("/{call_id}")
async def read_call(call_id: UUID, project: ScopedProject, session: Session) -> ProviderCallDetail:
    return await call_detail(session, await project_call(session, project, call_id))


def record(
    session: Session,
    request: Request,
    actor: Admin,
    row: ProviderCall,
    previous: tuple[str, Decimal | None],
    payload: ReconciliationFields,
) -> None:
    """Append the audit record. The previous values stay readable after the call changes."""
    session.add(
        ProviderCallReconciliation(
            provider_call_id=row.id,
            organization_id=row.organization_id,
            project_id=row.project_id,
            previous_status=previous[0],
            previous_actual_cost_usd=previous[1],
            reserved_cost_usd=row.reserved_cost_usd,
            actual_cost_usd=payload.actual_cost_usd,
            input_tokens=payload.input_tokens,
            output_tokens=payload.output_tokens,
            evidence=payload.evidence,
            credential_id=actor.credential_id,
            request_id=request.state.request_id,
        )
    )


def apply(row: ProviderCall, payload: ReconciliationFields) -> None:
    row.status = "reconciled"
    row.actual_cost_usd = payload.actual_cost_usd
    row.input_tokens = payload.input_tokens
    row.output_tokens = payload.output_tokens
    row.lease_expires_at = None
    row.finished_at = row.finished_at or datetime.now(UTC)
    row.revision += 1


@router.post("/{call_id}/reconciliations", status_code=201)
async def reconcile_call(
    call_id: UUID,
    payload: ReconciliationCreate,
    project: ScopedProject,
    session: Session,
    request: Request,
    actor: Admin,
) -> ProviderCallDetail:
    row = await project_call(session, project, call_id, lock=True)
    if row.status not in RECONCILABLE:
        raise ApiError(
            409,
            "call_not_reconcilable",
            "Only finished calls can be reconciled. Active calls settle or expire first.",
        )
    if row.revision != payload.revision:
        raise ApiError(
            409, "reconciliation_conflict", "The call changed. Reload it and review the new values."
        )
    record(session, request, actor, row, (row.status, row.actual_cost_usd), payload)
    apply(row, payload)
    audit_event(session, "provider_call.reconciled", project.id, row.id)
    await session.commit()
    return await call_detail(session, row)


def source_fields(model_id: str | None, endpoint_id: str | None) -> dict[str, str | None]:
    if endpoint_id is not None:
        return {"provider": "http", "model_id": None, "endpoint_id": endpoint_id}
    assert model_id is not None
    provider = "mock" if model_id == MOCK_MODEL else model_id.partition("/")[0][:16]
    return {"provider": provider, "model_id": model_id, "endpoint_id": None}


async def legacy_optimizer(
    session: Session, project: Project, payload: LegacyReconciliationCreate
) -> ProviderCall:
    job = await session.scalar(
        select(RefinementJob)
        .join(OptimizationStudy, OptimizationStudy.id == RefinementJob.study_id)
        .where(
            RefinementJob.id == payload.refinement_job_id,
            OptimizationStudy.project_id == project.id,
        )
        .with_for_update(of=RefinementJob)
    )
    if job is None or job.study_id is None:
        raise ApiError(404, "refinement_job_not_found", "Optimizer job not found.")
    if job.lease_token is not None or job.status in {"queued", "running"}:
        raise ApiError(
            409,
            "call_not_legacy",
            "This job records its calls in the ledger. Reconcile its provider calls directly.",
        )
    if await session.scalar(
        select(ProviderCall.id).where(ProviderCall.refinement_job_id == job.id)
    ):
        raise ApiError(409, "call_already_reconciled", "This legacy call was already reconciled.")
    metrics = CallMetrics.model_validate(job.metrics) if job.metrics else None
    if metrics is not None and metrics.estimated_cost_usd is not None:
        raise ApiError(409, "cost_already_known", "This legacy call already has a known cost.")
    config = RoundManifest.model_validate(job.manifest)
    return ProviderCall(
        operation_key=f"legacy:optimizer:{job.id}",
        organization_id=project.organization_id,
        project_id=project.id,
        study_id=job.study_id,
        refinement_job_id=job.id,
        purpose="optimizer",
        **source_fields(config.optimizer_model_id, None),
    )


async def legacy_attempt(
    session: Session, project: Project, payload: LegacyReconciliationCreate
) -> ProviderCall:
    run = await session.scalar(
        select(EvaluationRun)
        .where(EvaluationRun.id == payload.run_id, EvaluationRun.project_id == project.id)
        .with_for_update()
    )
    if run is None:
        raise ApiError(404, "run_not_found", "Run not found.")
    if run.status not in TERMINAL_RUNS:
        raise ApiError(409, "run_active", "Reconcile legacy calls after the run finishes.")
    attempt = await session.scalar(
        select(CaseAttempt).where(
            CaseAttempt.run_id == run.id,
            CaseAttempt.case_id == payload.case_id,
            CaseAttempt.repeat == payload.repeat,
            CaseAttempt.number == payload.attempt_number,
        )
    )
    if attempt is None:
        raise ApiError(404, "attempt_not_found", "Attempt not found.")
    key = (attempt.case_id, attempt.repeat, attempt.number, payload.purpose)
    covered = {
        (case_id, repeat, number, purpose)
        for case_id, repeat, number, purpose in await session.execute(
            select(
                ProviderCall.case_id,
                ProviderCall.repeat,
                ProviderCall.attempt_number,
                ProviderCall.purpose,
            ).where(ProviderCall.run_id == run.id)
        )
    }
    if key in covered:
        raise ApiError(
            409,
            "call_not_legacy",
            "This call has a ledger record. Reconcile that provider call directly.",
        )
    # Only the requested purpose counts: mark the other purpose of this attempt as covered.
    other = "judge" if payload.purpose == "target" else "target"
    totals = ledger.legacy_attempt_totals(
        attempt.case_id,
        [AttemptRead.model_validate(attempt)],
        covered | {(attempt.case_id, attempt.repeat, attempt.number, other)},
    )
    if not totals.unknown_calls:
        raise ApiError(409, "cost_already_known", "This legacy call has no unknown cost.")
    manifest = RunManifest.model_validate(run.manifest)
    trial = manifest.prompt_trial
    if payload.purpose == "target":
        http = manifest.target.http
        source = source_fields(manifest.target.model_id, http.endpoint_id if http else None)
    else:
        assert manifest.judge is not None
        source = source_fields(manifest.judge.model_id, None)
    return ProviderCall(
        operation_key=(
            f"legacy:run:{run.id}:{attempt.case_id}:{attempt.repeat}:{attempt.number}:"
            f"{payload.purpose}"
        ),
        organization_id=project.organization_id,
        project_id=project.id,
        # Study trial calls count against the study budget, like their ledger rows do.
        study_id=trial.study_id if trial is not None else None,
        run_id=run.id,
        case_id=attempt.case_id,
        repeat=attempt.repeat,
        attempt_number=attempt.number,
        purpose=payload.purpose,
        **source,
    )


@router.post("/legacy-reconciliations", status_code=201)
async def reconcile_legacy_call(
    payload: LegacyReconciliationCreate,
    project: ScopedProject,
    session: Session,
    request: Request,
    actor: Admin,
) -> ProviderCallDetail:
    """Record the charge of a call made before the ledger, which EvalForge never priced."""
    if payload.purpose == "optimizer":
        row = await legacy_optimizer(session, project, payload)
    else:
        row = await legacy_attempt(session, project, payload)
    row.id = uuid4()
    row.basis = "legacy"
    row.revision = 0
    apply(row, payload)
    session.add(row)
    await session.flush()
    # A legacy call's charge was unknown, which the record keeps as its previous state.
    record(session, request, actor, row, ("unsettled", None), payload)
    audit_event(session, "provider_call.legacy_reconciled", project.id, row.id)
    await session.commit()
    return await call_detail(session, row)
