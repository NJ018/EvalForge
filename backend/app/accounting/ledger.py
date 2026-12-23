"""Durable provider-call ledger.

Every potentially billable external call gets a row before it is dispatched. Rows only move
forward through these states:

    reserved   -> dispatched | released
    dispatched -> settled | unsettled | released (only when the client proves nothing was sent)
    unsettled  -> settled (late settlement by the dispatching worker) | reconciled
    settled    -> reconciled
    reconciled -> reconciled

Each row is charged once against every budget that covers it:

    released                 nothing, because the request never left this process
    settled, reconciled      the actual charge, recorded without rounding
    reserved, dispatched     the reserved maximum while the call may be in flight
    unsettled                the reserved maximum when it is a true upper bound, otherwise unknown

A budget admits a call only when no covered charge is unknown and the committed spending plus
the new reservation stays within the limit. The check runs under a row lock on the budget's
owner, so concurrent workers cannot spend the same remaining amount.

Every change of state or charge increments the row's revision, which reconciliation uses to
detect that a call changed after an administrator read it.

Locks are taken in one order: the budget owner (run, job, or study), then ledger rows. A
transaction that locks a ledger row first, such as reconciliation or lease expiry, never waits
for an owner afterwards, so the two orders cannot form a cycle.
"""

import json
import logging
import os
import socket
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.accounting.schemas import ACTIVE, HARD_BASES, KNOWN, ZERO, CostTotals
from backend.app.core.config import ModelPricing
from backend.app.db.models import (
    CaseAttempt,
    EvaluationRun,
    OptimizationStudy,
    ProviderCall,
    RefinementJob,
)
from backend.app.evaluations.schemas import AttemptRead, CallMetrics
from backend.app.gateway.base import GatewayError, ModelGateway, ModelRequest, ModelResponse
from backend.app.gateway.mock import MOCK_MODEL

logger = logging.getLogger("evalforge.accounting")
MILLION = 1_000_000
# A reserved row that is never dispatched is released once this lease passes.
RESERVATION_LEASE = timedelta(minutes=3)
# A dispatched row outlives its request timeout by this margin before recovery may claim it.
DISPATCH_GRACE = timedelta(minutes=2)
# Request-derived input bounds: byte-level tokenizers emit at most one token per UTF-8 byte.
# The allowances cover chat formatting and provider-added structured-output instructions.
MESSAGE_OVERHEAD_TOKENS = 32
STRUCTURED_OVERHEAD_TOKENS = 1024
WORKER_ID = f"{socket.gethostname()[:100]}:{os.getpid()}"
MOCK_PRICING = {"source": "mock", "input_usd_per_million": "0", "output_usd_per_million": "0"}
BudgetCode = Literal["cost_unavailable", "cost_budget_exhausted"]


class BudgetRefused(Exception):
    """The call was not reserved because its budget cannot cover it."""

    def __init__(self, code: BudgetCode) -> None:
        super().__init__(code)
        self.code = code


class CallRefused(Exception):
    """The owning lease was lost or the work stopped, so the call was not dispatched."""


class DuplicateCall(Exception):
    """A row already exists for this operation key."""


@dataclass(frozen=True)
class Plan:
    """What a call may cost, decided before dispatch."""

    provider: str
    model_id: str | None
    endpoint_id: str | None
    pricing: dict[str, Any] | None
    basis: Literal["zero_price", "context_limit", "request_estimate", "unpriced"]
    max_input_tokens: int | None
    max_output_tokens: int | None
    reserved: Decimal | None


@dataclass(frozen=True)
class Owner:
    """Who a call belongs to and which budgets cover it."""

    organization_id: UUID
    project_id: UUID
    purpose: Literal["target", "judge", "calibration", "optimizer", "draft"]
    study_id: UUID | None = None
    run_id: UUID | None = None
    case_id: str | None = None
    repeat: int | None = None
    attempt_number: int | None = None
    refinement_job_id: UUID | None = None


@dataclass(frozen=True)
class Outcome:
    response: ModelResponse | None = None
    error_code: str | None = None
    sent: bool = True
    # A request identifier from a non-model target, such as an HTTP trace header.
    request_id: str | None = None


def price_value(value: float) -> Decimal:
    # Registry prices are validated floats. Their shortest decimal form is the stated price.
    return Decimal(str(value))


def pricing_snapshot(price: ModelPricing) -> dict[str, Any]:
    return {
        "source": "registry",
        "effective_at": price.effective_at.isoformat(),
        "input_usd_per_million": str(price_value(price.input_usd_per_million)),
        "output_usd_per_million": str(price_value(price.output_usd_per_million)),
    }


def request_input_bound(request: ModelRequest) -> int:
    tokens = sum(
        len(message.content.encode("utf-8")) + MESSAGE_OVERHEAD_TOKENS
        for message in request.messages
    )
    if request.response_format is not None:
        schema = json.dumps(request.response_format.model_json_schema(), separators=(",", ":"))
        tokens += len(schema.encode("utf-8")) + STRUCTURED_OVERHEAD_TOKENS
    return tokens


def model_plan(
    request: ModelRequest, price: ModelPricing | None, context_limit: int | None = None
) -> Plan:
    model_id = request.model_id
    output = request.max_output_tokens
    if model_id == MOCK_MODEL:
        return Plan("mock", model_id, None, MOCK_PRICING, "zero_price", None, output, ZERO)
    provider = model_id.partition("/")[0][:16]
    if price is None:
        return Plan(provider, model_id, None, None, "unpriced", None, output, None)
    pricing = pricing_snapshot(price)
    estimate = request_input_bound(request)
    basis: Literal["context_limit", "request_estimate"] = "request_estimate"
    max_input = estimate
    if context_limit is not None:
        # The registered window is reserved either way. It is a true upper bound only when the
        # request fits inside it even at one token per byte: then the bound holds whether or not
        # the registry states the provider's full window. A request that might not fit could be
        # billed above the window, so its charge stays unknown if it is never settled.
        max_input = context_limit
        if estimate <= context_limit:
            basis = "context_limit"
    reserved = (
        Decimal(pricing["input_usd_per_million"]) * max_input
        + Decimal(pricing["output_usd_per_million"]) * output
    ) / MILLION
    return Plan(provider, model_id, None, pricing, basis, max_input, output, reserved)


def http_plan(endpoint_id: str) -> Plan:
    # EvalForge has no price for a customer endpoint, so its charge stays unknown.
    return Plan("http", None, endpoint_id, None, "unpriced", None, None, None)


def charge(
    pricing: dict[str, Any] | None, input_tokens: int | None, output_tokens: int | None
) -> Decimal | None:
    if pricing is None:
        return None
    if pricing["source"] == "mock":
        return ZERO
    if input_tokens is None or output_tokens is None:
        return None
    return (
        Decimal(pricing["input_usd_per_million"]) * input_tokens
        + Decimal(pricing["output_usd_per_million"]) * output_tokens
    ) / MILLION


def row_totals(row: ProviderCall) -> CostTotals:
    if row.status == "released":
        return CostTotals()
    tokens = {"calls": 1, "input_tokens": row.input_tokens, "output_tokens": row.output_tokens}
    if row.status in KNOWN:
        actual = row.actual_cost_usd
        assert actual is not None
        exceeded = row.reserved_cost_usd is not None and actual > row.reserved_cost_usd
        return CostTotals(
            **tokens,
            known_usd=actual,
            known_calls=1,
            exceeded_calls=int(exceeded),
            exceeded_usd=actual - row.reserved_cost_usd
            if exceeded and row.reserved_cost_usd is not None
            else ZERO,
        )
    reserved = row.reserved_cost_usd
    if row.status in ACTIVE and reserved is not None:
        return CostTotals(**tokens, reserved_usd=reserved, reserved_calls=1)
    if row.status == "unsettled" and reserved is not None and row.basis in HARD_BASES:
        return CostTotals(**tokens, unsettled_usd=reserved, unsettled_calls=1)
    return CostTotals(**tokens, unknown_calls=1)


def rows_totals(rows: Iterable[ProviderCall]) -> CostTotals:
    return sum((row_totals(row) for row in rows), CostTotals())


def metrics_totals(metrics: CallMetrics | None) -> CostTotals:
    """Charge a call recorded before the ledger existed from its stored metrics."""
    value = metrics or CallMetrics()
    tokens = {
        "calls": 1,
        "input_tokens": value.input_tokens,
        "output_tokens": value.output_tokens,
    }
    if value.estimated_cost_usd is None:
        return CostTotals(**tokens, unknown_calls=1)
    return CostTotals(**tokens, known_usd=value.estimated_cost_usd, known_calls=1)


CallKey = tuple[str | None, int | None, int | None, str]


def call_key(row: ProviderCall) -> CallKey:
    return (row.case_id, row.repeat, row.attempt_number, row.purpose)


def legacy_attempt_totals(
    case_id: str, attempts: Iterable[AttemptRead], covered: set[CallKey]
) -> CostTotals:
    """Charge the calls of attempts that have no ledger row, as the metrics recorded them."""
    totals = CostTotals()
    for attempt in attempts:
        if (case_id, attempt.repeat, attempt.number, "target") not in covered:
            totals += metrics_totals(attempt.metrics)
        if (case_id, attempt.repeat, attempt.number, "judge") in covered:
            continue
        for grade in attempt.grades or []:
            if grade.metrics is not None:
                totals += metrics_totals(grade.metrics)
            elif grade.requested_model_id is not None and attempt.judge_started_at is None:
                # Judged attempts from before persisted call metrics.
                totals += metrics_totals(None)
        if attempt.judge_started_at is not None and attempt.grades is None:
            totals += metrics_totals(None)
    return totals


def budget_error(totals: CostTotals, reserved: Decimal | None, limit: Decimal) -> BudgetCode | None:
    if totals.unknown_calls or reserved is None:
        return "cost_unavailable"
    if totals.committed_usd + reserved > limit:
        return "cost_budget_exhausted"
    return None


SCOPES: dict[str, tuple[type[EvaluationRun | RefinementJob | OptimizationStudy], Any]] = {
    "run": (EvaluationRun, ProviderCall.run_id),
    "job": (RefinementJob, ProviderCall.refinement_job_id),
    "study": (OptimizationStudy, ProviderCall.study_id),
}


async def scope_totals(session: AsyncSession, condition: ColumnElement[bool]) -> CostTotals:
    return rows_totals(await session.scalars(select(ProviderCall).where(condition)))


async def check_budget(
    session: AsyncSession,
    kind: Literal["run", "job", "study"],
    scope_id: UUID,
    limit: Decimal,
    reserved: Decimal | None,
    legacy: CostTotals | None = None,
) -> None:
    """Raise BudgetRefused unless the scope can cover the reservation.

    The owner row stays locked until the caller's transaction ends, so a reservation inserted
    in the same transaction is visible to the next check on this scope.
    """
    model, column = SCOPES[kind]
    await session.execute(select(model.id).where(model.id == scope_id).with_for_update())
    totals = await scope_totals(session, column == scope_id) + (legacy or CostTotals())
    if code := budget_error(totals, reserved, limit):
        raise BudgetRefused(code)


async def reserve(
    session: AsyncSession, key: str, owner: Owner, plan: Plan, lease_token: UUID
) -> UUID:
    """Insert a reserved row inside the caller's transaction. Budgets are checked separately."""
    call_id = await session.scalar(
        insert(ProviderCall)
        .values(
            id=uuid4(),
            operation_key=key,
            **asdict(owner),
            provider=plan.provider,
            model_id=plan.model_id,
            endpoint_id=plan.endpoint_id,
            pricing=plan.pricing,
            basis=plan.basis,
            max_input_tokens=plan.max_input_tokens,
            max_output_tokens=plan.max_output_tokens,
            reserved_cost_usd=plan.reserved,
            status="reserved",
            worker_id=WORKER_ID,
            lease_token=lease_token,
            lease_expires_at=func.now() + RESERVATION_LEASE,
        )
        .on_conflict_do_nothing(index_elements=[ProviderCall.operation_key])
        .returning(ProviderCall.id)
    )
    if call_id is None:
        raise DuplicateCall(key)
    return call_id


async def mark_dispatched(
    session: AsyncSession, call_id: UUID, lease_token: UUID, timeout_seconds: int
) -> bool:
    """Record that the request is about to leave. Commit this before any network I/O."""
    dispatched = await session.scalar(
        update(ProviderCall)
        .where(
            ProviderCall.id == call_id,
            ProviderCall.status == "reserved",
            ProviderCall.lease_token == lease_token,
        )
        .values(
            status="dispatched",
            revision=ProviderCall.revision + 1,
            dispatched_at=func.now(),
            lease_expires_at=func.now() + timedelta(seconds=timeout_seconds) + DISPATCH_GRACE,
        )
        .returning(ProviderCall.id)
    )
    return dispatched is not None


async def release(session: AsyncSession, call_id: UUID, lease_token: UUID, reason: str) -> bool:
    released = await session.scalar(
        update(ProviderCall)
        .where(
            ProviderCall.id == call_id,
            ProviderCall.status == "reserved",
            ProviderCall.lease_token == lease_token,
        )
        .values(
            status="released",
            revision=ProviderCall.revision + 1,
            unsettled_reason=reason,
            lease_expires_at=None,
            finished_at=func.now(),
        )
        .returning(ProviderCall.id)
    )
    return released is not None


def apply_outcome(row: ProviderCall, outcome: Outcome) -> None:
    now = datetime.now(UTC)
    row.revision += 1
    row.lease_expires_at = None
    row.finished_at = now
    if not outcome.sent:
        row.status = "released"
        row.unsettled_reason = outcome.error_code
        return
    response = outcome.response
    row.provider_request_id = (response.request_id if response else None) or outcome.request_id
    if response is not None:
        row.input_tokens = response.input_tokens
        row.output_tokens = response.output_tokens
    if row.basis == "zero_price":
        # The configured price is zero for every token, so the charge is known to be zero.
        if response is not None:
            row.input_tokens = row.input_tokens or 0
            row.output_tokens = row.output_tokens or 0
        row.status = "settled"
        row.actual_cost_usd = ZERO
        return
    actual = charge(row.pricing, row.input_tokens, row.output_tokens) if response else None
    if actual is None:
        row.status = "unsettled"
        row.unsettled_reason = outcome.error_code or (
            "unpriced" if row.pricing is None else "usage_unavailable"
        )
        return
    row.status = "settled"
    row.unsettled_reason = None
    row.actual_cost_usd = actual
    if row.reserved_cost_usd is not None and actual > row.reserved_cost_usd:
        # The full charge is kept. Budgets see the overrun and stop admitting calls.
        logger.warning(
            "provider_call.reservation_exceeded",
            extra={"call_id": str(row.id), "basis": row.basis},
        )


async def settle(
    session: AsyncSession, call_id: UUID, lease_token: UUID, outcome: Outcome
) -> str | None:
    """Record a call's outcome once. Returns the new status, or None when nothing changed.

    Only the worker that dispatched the call can settle it. Recovery may already have marked
    the row unsettled; its own worker can still record the real charge afterwards.
    """
    row = await session.scalar(
        select(ProviderCall)
        .where(ProviderCall.id == call_id, ProviderCall.lease_token == lease_token)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        return None
    allowed = ("reserved", "dispatched") if not outcome.sent else ("dispatched", "unsettled")
    if row.status not in allowed:
        if row.status == "reconciled" and outcome.sent:
            # An administrator recorded the charge first and that record stands. The worker's
            # observation is logged so a differing charge can be reviewed and reconciled again.
            response = outcome.response
            observed = (
                charge(row.pricing, response.input_tokens, response.output_tokens)
                if response
                else None
            )
            logger.warning(
                "provider_call.outcome_after_reconciliation",
                extra={
                    "call_id": str(row.id),
                    "observed_cost_usd": None if observed is None else str(observed),
                    "input_tokens": response.input_tokens if response else None,
                    "output_tokens": response.output_tokens if response else None,
                    "error_code": outcome.error_code,
                },
            )
        return None
    apply_outcome(row, outcome)
    return row.status


async def recover(
    session: AsyncSession,
    condition: ColumnElement[bool],
    reason: str,
    *,
    skip_locked: bool = False,
) -> int:
    """Close active rows whose worker is gone. Never assumes an unknown charge is zero."""
    rows = await session.scalars(
        select(ProviderCall)
        .where(condition, ProviderCall.status.in_(ACTIVE))
        .order_by(ProviderCall.id)
        .with_for_update(skip_locked=skip_locked)
        .execution_options(populate_existing=True)
    )
    now = datetime.now(UTC)
    count = 0
    for row in rows:
        count += 1
        row.revision += 1
        row.lease_expires_at = None
        row.finished_at = now
        if row.status == "reserved":
            row.status = "released"
        elif row.basis == "zero_price":
            row.status = "settled"
            row.actual_cost_usd = ZERO
        else:
            row.status = "unsettled"
        row.unsettled_reason = reason
    return count


async def expire_calls(session: AsyncSession) -> int:
    """Recover rows whose lease passed, such as calls from an API process that stopped."""
    async with session.begin():
        return await recover(
            session,
            ProviderCall.lease_expires_at <= func.now(),
            "lease_expired",
            skip_locked=True,
        )


async def run_legacy_totals(session: AsyncSession, run_id: UUID) -> CostTotals:
    covered = {
        (case_id, repeat, number, purpose)
        for case_id, repeat, number, purpose in await session.execute(
            select(
                ProviderCall.case_id,
                ProviderCall.repeat,
                ProviderCall.attempt_number,
                ProviderCall.purpose,
            ).where(ProviderCall.run_id == run_id)
        )
    }
    totals = CostTotals()
    for attempt in await session.scalars(select(CaseAttempt).where(CaseAttempt.run_id == run_id)):
        totals += legacy_attempt_totals(
            attempt.case_id, [AttemptRead.model_validate(attempt)], covered
        )
    return totals


class UnmeteredCall(RuntimeError):
    """A model call was attempted without a meter, so it was not sent."""


_meter: ContextVar[Meter | None] = ContextVar("provider_call_meter", default=None)
_unmetered_allowed: ContextVar[bool] = ContextVar("unmetered_calls_allowed", default=False)


@contextmanager
def unmetered_calls_for_tests() -> Iterator[None]:
    """Let tests call request builders against fake gateways without a ledger row.

    Application code never uses this. A test asserts that it does not.
    """
    token = _unmetered_allowed.set(True)
    try:
        yield
    finally:
        _unmetered_allowed.reset(token)


async def send(gateway: ModelGateway, request: ModelRequest) -> ModelResponse:
    """Call a model through the active meter, which records the call before dispatch.

    Without a meter the call is refused before anything is sent, so a new call site that
    forgets to reserve fails loudly instead of spending money the ledger cannot see.
    """
    meter = _meter.get()
    if meter is not None:
        return await meter.call(gateway, request)
    if not _unmetered_allowed.get():
        logger.error("provider_call.unmetered", extra={"model_id": request.model_id})
        raise UnmeteredCall(f"No provider-call meter is active for {request.model_id}.")
    return await gateway.generate(request)


class Meter:
    """Reserves and dispatches calls made through send() and keeps outcomes for settlement."""

    def __init__(self) -> None:
        self.pending: list[tuple[UUID, Outcome]] = []

    async def open(self, request: ModelRequest) -> UUID:
        raise NotImplementedError

    async def call(self, gateway: ModelGateway, request: ModelRequest) -> ModelResponse:
        call_id = await self.open(request)
        try:
            response = await gateway.generate(request)
        except GatewayError as exc:
            self.pending.append((call_id, Outcome(error_code=exc.code, sent=exc.sent)))
            raise
        except BaseException:
            # A cancelled or failed client call may still have reached the provider.
            self.pending.append((call_id, Outcome(error_code="request_interrupted")))
            raise
        self.pending.append((call_id, Outcome(response=response)))
        return response

    async def settle_pending(self, session: AsyncSession, lease_token: UUID) -> None:
        """Settle recorded outcomes inside the caller's transaction."""
        for call_id, outcome in self.pending:
            await settle(session, call_id, lease_token, outcome)
        self.pending.clear()


@contextmanager
def metering[M: Meter](meter: M) -> Iterator[M]:
    token = _meter.set(meter)
    try:
        yield meter
    finally:
        _meter.reset(token)
