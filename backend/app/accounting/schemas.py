from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

ZERO = Decimal(0)
CallStatus = Literal["reserved", "dispatched", "settled", "unsettled", "released", "reconciled"]
CallPurpose = Literal["target", "judge", "calibration", "optimizer", "draft"]
CallBasis = Literal["zero_price", "context_limit", "request_estimate", "unpriced", "legacy"]
# A reservation can stand in for an unknown charge only when it is a true upper bound.
HARD_BASES = frozenset({"zero_price", "context_limit"})
ACTIVE = ("reserved", "dispatched")
KNOWN = ("settled", "reconciled")


def add_tokens(left: int | None, right: int | None) -> int | None:
    return None if left is None or right is None else left + right


class CostTotals(BaseModel):
    """Charges of a set of calls, split by how certain each charge is.

    Every call contributes to exactly one of the known, reserved, unsettled, or unknown groups.
    Released calls were never sent and contribute nothing.
    """

    calls: int = 0
    known_usd: Decimal = ZERO
    known_calls: int = 0
    reserved_usd: Decimal = ZERO
    reserved_calls: int = 0
    unsettled_usd: Decimal = ZERO
    unsettled_calls: int = 0
    unknown_calls: int = 0
    exceeded_calls: int = 0
    exceeded_usd: Decimal = ZERO
    input_tokens: int | None = 0
    output_tokens: int | None = 0

    @property
    def committed_usd(self) -> Decimal:
        """Spending that a budget must assume has happened or may still happen."""
        return self.known_usd + self.reserved_usd + self.unsettled_usd

    def __add__(self, other: Self) -> Self:
        return type(self)(
            calls=self.calls + other.calls,
            known_usd=self.known_usd + other.known_usd,
            known_calls=self.known_calls + other.known_calls,
            reserved_usd=self.reserved_usd + other.reserved_usd,
            reserved_calls=self.reserved_calls + other.reserved_calls,
            unsettled_usd=self.unsettled_usd + other.unsettled_usd,
            unsettled_calls=self.unsettled_calls + other.unsettled_calls,
            unknown_calls=self.unknown_calls + other.unknown_calls,
            exceeded_calls=self.exceeded_calls + other.exceeded_calls,
            exceeded_usd=self.exceeded_usd + other.exceeded_usd,
            input_tokens=add_tokens(self.input_tokens, other.input_tokens),
            output_tokens=add_tokens(self.output_tokens, other.output_tokens),
        )


class ProviderCallRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    operation_key: str
    project_id: UUID
    study_id: UUID | None
    run_id: UUID | None
    case_id: str | None
    repeat: int | None
    attempt_number: int | None
    refinement_job_id: UUID | None
    purpose: CallPurpose
    provider: str
    model_id: str | None
    endpoint_id: str | None
    pricing: dict[str, Any] | None
    basis: CallBasis
    max_input_tokens: int | None
    max_output_tokens: int | None
    reserved_cost_usd: Decimal | None
    actual_cost_usd: Decimal | None
    input_tokens: int | None
    output_tokens: int | None
    status: CallStatus
    unsettled_reason: str | None
    provider_request_id: str | None
    worker_id: str | None
    revision: int
    created_at: datetime
    dispatched_at: datetime | None
    finished_at: datetime | None


class ReconciliationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    provider_call_id: UUID
    previous_status: CallStatus
    previous_actual_cost_usd: Decimal | None
    reserved_cost_usd: Decimal | None
    actual_cost_usd: Decimal
    input_tokens: int | None
    output_tokens: int | None
    evidence: str
    credential_id: str
    request_id: str | None
    created_at: datetime


class ProviderCallDetail(ProviderCallRead):
    reconciliations: list[ReconciliationRead]


Evidence = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
# Provider charges are recorded as stated, so the precision exceeds the eight places of budgets.
ActualCost = Annotated[Decimal, Field(ge=0, le=10000, decimal_places=12, allow_inf_nan=False)]


class ReconciliationFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actual_cost_usd: ActualCost
    evidence: Evidence
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)

    @field_validator("evidence")
    @classmethod
    def validate_evidence(cls, value: str) -> str:
        if "\0" in value:
            raise ValueError("Evidence cannot contain a null character")
        return value


class ReconciliationCreate(ReconciliationFields):
    # The revision that was reviewed. Any later settlement, recovery, or reconciliation changes it.
    revision: int = Field(ge=0)


class LegacyReconciliationCreate(ReconciliationFields):
    """Record the charge of a call made before the ledger existed, from provider evidence."""

    purpose: Literal["target", "judge", "optimizer"]
    run_id: UUID | None = None
    case_id: str | None = Field(default=None, min_length=1, max_length=80)
    repeat: int | None = Field(default=None, ge=1)
    attempt_number: int | None = Field(default=None, ge=1)
    refinement_job_id: UUID | None = None

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        attempt = (self.run_id, self.case_id, self.repeat, self.attempt_number)
        if self.purpose == "optimizer":
            if self.refinement_job_id is None or any(value is not None for value in attempt):
                raise ValueError("An optimizer call is identified by its refinement job only")
        elif self.refinement_job_id is not None or any(value is None for value in attempt):
            raise ValueError("A target or judge call is identified by run, case, repeat, attempt")
        return self
