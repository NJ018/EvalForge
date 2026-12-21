from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Response

from backend.app.api.evaluations import ScopedRun, compatible_baseline, run_detail
from backend.app.api.projects import Session
from backend.app.core.errors import ApiError
from backend.app.core.operations import audit_event
from backend.app.db.models import CaseReview, EvaluationRun, RunCase
from backend.app.evaluations.schemas import (
    TERMINAL_RUNS,
    CaseRead,
    DatasetCase,
    RegressionSource,
    RunDetail,
    RunManifest,
    parse_dataset,
)
from backend.app.reporting.report import generate_report, markdown_report, sanitized_report
from backend.app.reporting.schemas import (
    CaseReviewRead,
    DraftUpdate,
    EvidenceRevision,
    GateStatus,
    ReviewUpdate,
    RunReport,
)

router = APIRouter(prefix="/api/v1/runs/{run_id}", tags=["reports and release gates"])
REVIEW_PATH = "/cases/{case_id}/review"


async def report_details(
    session: Session, run: EvaluationRun, baseline_id: UUID | None
) -> tuple[RunDetail, RunDetail | None]:
    manifest = RunManifest.model_validate(run.manifest)
    requested = baseline_id or manifest.baseline_run_id
    if baseline_id is not None and run.status != "completed":
        raise ApiError(
            409, "incomplete_candidate", "The candidate must be completed before comparison."
        )
    if requested == run.id:
        raise ApiError(
            422, "baseline_required", "Choose a different completed run as the baseline."
        )
    current = await run_detail(run, session)
    if requested is None or current.status != "completed":
        return current, None
    baseline = await compatible_baseline(session, run.project_id, manifest, requested)
    return current, await run_detail(baseline, session)


@router.get("/report")
async def run_report(
    run: ScopedRun, session: Session, baseline_run_id: UUID | None = None
) -> RunReport:
    current, baseline = await report_details(session, run, baseline_run_id)
    return generate_report(current, baseline)


@router.get("/report/export")
async def export_report(
    run: ScopedRun,
    session: Session,
    format: Literal["json", "markdown"] = "json",
    baseline_run_id: UUID | None = None,
) -> Response:
    current, baseline = await report_details(session, run, baseline_run_id)
    sanitized = sanitized_report(generate_report(current, baseline), current)
    if format == "markdown":
        body, media_type, extension = markdown_report(sanitized), "text/markdown", "md"
    else:
        body, media_type, extension = sanitized.model_dump_json(), "application/json", "json"
    return Response(
        body,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="evalforge-report-{run.id}.{extension}"'
        },
    )


@router.get("/gate")
async def read_gate(run: ScopedRun, session: Session) -> GateStatus:
    if run.status not in TERMINAL_RUNS:
        return GateStatus(run_id=run.id, status=run.status, verdict="pending")
    detail = await run_detail(run, session)
    return GateStatus(
        run_id=run.id,
        status=detail.status,
        verdict=detail.result.verdict,
        reasons=detail.result.reasons,
    )


async def require_case(session: Session, run_id: UUID, case_id: str, *, lock: bool = False) -> None:
    if await session.get(RunCase, (run_id, case_id), with_for_update=lock) is None:
        raise ApiError(404, "case_not_found", "Case not found in this run.")


async def failed_case(session: Session, run: EvaluationRun, case_id: str) -> CaseRead:
    await require_case(session, run.id, case_id, lock=True)
    if run.status not in TERMINAL_RUNS:
        raise ApiError(
            409, "review_run_active", "Wait for the run to finish before reviewing a failure."
        )
    detail = await run_detail(run, session)
    case = next(item for item in detail.cases if item.case.id == case_id)
    if case.status not in {"fail", "error"}:
        raise ApiError(409, "case_not_failed", "This case has no failed result to review.")
    return case


def read_review_row(review: CaseReview) -> CaseReviewRead:
    return CaseReviewRead.model_validate(review, from_attributes=True)


def require_revision(review: CaseReview | None, expected: int) -> None:
    if expected != (review.revision if review else 0):
        raise ApiError(409, "review_conflict", "The review has changed. Reload it before editing.")


def reviewed_revisions(case: CaseRead) -> list[EvidenceRevision]:
    return [
        EvidenceRevision(repeat=item.repeat, attempt=item.number, revision=item.trace_revision)
        for item in case.evidence
        if item.trace_revision is not None
    ]


@router.get(REVIEW_PATH)
async def get_review(run: ScopedRun, case_id: str, session: Session) -> CaseReviewRead | None:
    await require_case(session, run.id, case_id)
    review = await session.get(CaseReview, (run.id, case_id))
    return read_review_row(review) if review is not None else None


@router.post(REVIEW_PATH)
async def review_case(
    run: ScopedRun, case_id: str, payload: ReviewUpdate, session: Session
) -> CaseReviewRead:
    current = await failed_case(session, run, case_id)
    review = await session.get(CaseReview, (run.id, case_id))
    require_revision(review, payload.expected_revision)
    if review is None:
        review = CaseReview(run_id=run.id, case_id=case_id, revision=0)
        session.add(review)
    review.revision += 1
    review.decision = payload.decision
    review.note = payload.note
    review.case_status = current.status
    review.evidence_revisions = [item.model_dump() for item in reviewed_revisions(current)]
    review.updated_at = datetime.now(UTC)
    audit_event(session, "review.saved", run.project_id, run.id)
    await session.commit()
    return read_review_row(review)


@router.post("/cases/{case_id}/regression-draft")
async def save_regression_draft(
    run: ScopedRun, case_id: str, payload: DraftUpdate, session: Session
) -> CaseReviewRead:
    current = await failed_case(session, run, case_id)
    review = await session.get(CaseReview, (run.id, case_id))
    if review is None or review.decision != "confirmed":
        raise ApiError(
            409, "review_required", "Confirm the failure before creating or editing its draft."
        )
    require_revision(review, payload.expected_revision)
    if review.case_status != current.status or review.evidence_revisions != [
        item.model_dump() for item in reviewed_revisions(current)
    ]:
        raise ApiError(
            409,
            "review_evidence_changed",
            "Review the current evidence and confirm the failure again.",
        )
    if payload.jsonl is None:
        if review.regression_draft is not None:
            return read_review_row(review)
        draft = current.case.model_copy(update={"id": f"reg-{uuid4().hex}"})
    else:
        if review.regression_draft is None:
            raise ApiError(409, "draft_required", "Create the regression draft before editing it.")
        parsed = parse_dataset(payload.jsonl)
        if len(parsed) != 1 or parsed[0].id != review.regression_draft["id"]:
            raise ApiError(
                422,
                "invalid_regression_case",
                "Keep the original draft case ID and supply one case.",
            )
        draft = parsed[0]
    draft.regression_source = RegressionSource(run_id=run.id, case_id=case_id)
    review.regression_draft = DatasetCase.model_validate(draft.model_dump(mode="json")).model_dump(
        mode="json"
    )
    review.revision += 1
    review.updated_at = datetime.now(UTC)
    audit_event(session, "regression_draft.saved", run.project_id, run.id)
    await session.commit()
    return read_review_row(review)
