from hmac import compare_digest
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request

from backend.app.api.evaluations import ScopedRun
from backend.app.api.projects import Actor, Session
from backend.app.core.config import Settings
from backend.app.core.errors import ApiError
from backend.app.core.operations import audit_event
from backend.app.evidence.schemas import TraceAppend, TraceRead, TraceReceipt
from backend.app.evidence.service import (
    TraceRedactor,
    append_trace,
    attempt_batches,
    trace_snapshot,
)

router = APIRouter(prefix="/api/v1", tags=["trace evidence"])
TRACE_PATH = "/runs/{run_id}/cases/{case_id}/attempts/{repeat}/{number}/trace"


@router.post(TRACE_PATH, status_code=201)
async def ingest_trace(
    run: ScopedRun,
    case_id: str,
    repeat: int,
    number: int,
    payload: TraceAppend,
    session: Session,
    request: Request,
    actor: Actor,
    verification_token: Annotated[str | None, Header(alias="X-Eval-Verification-Token")] = None,
) -> TraceReceipt:
    settings: Settings = request.app.state.settings
    if any(event.type == "state.verified" for event in payload.events):
        expected = settings.trace_verifier_tokens.get(actor.organization_id)
        if (
            expected is None
            or verification_token is None
            or not compare_digest(expected.get_secret_value().encode(), verification_token.encode())
        ):
            raise ApiError(
                403,
                "verification_required",
                "Verified state evidence requires the organization verifier credential.",
            )
    receipt = await append_trace(
        session,
        (run.id, case_id, number, repeat),
        payload,
        TraceRedactor(settings, actor.organization_id),
    )
    audit_event(session, "trace.append_requested", run.project_id, run.id)
    await session.commit()
    return receipt


@router.get(TRACE_PATH)
async def read_trace(
    run: ScopedRun,
    case_id: str,
    repeat: int,
    number: int,
    session: Session,
    revision: Annotated[int | None, Query(ge=1)] = None,
) -> TraceRead:
    batches = await attempt_batches(session, (run.id, case_id, number, repeat), revision)
    if not batches or (revision is not None and batches[-1].revision != revision):
        raise ApiError(404, "trace_not_found", "Trace revision not found.")
    return trace_snapshot(batches)
