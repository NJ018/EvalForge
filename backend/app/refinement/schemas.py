from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, model_validator

from backend.app.core.config import ModelPricing
from backend.app.evaluations.schemas import (
    CallMetrics,
    ErrorInfo,
    JudgeConfig,
    ModelId,
    Name,
    Prompt,
    RunMetrics,
    RunStatus,
    StrictModel,
    validate_policy_text,
)
from backend.app.evidence.schemas import Identifier

Money = Annotated[Decimal, Field(gt=0, le=10000, decimal_places=8)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=6000)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
JobStatus = Literal["queued", "running", "completed", "failed"]
Preference = Literal["left", "right", "tie"]


class Sample(StrictModel):
    id: Identifier
    question: Text
    reference: Text | None = None


class PointLabel(Sample):
    kind: Literal["point"]
    answer: Text
    human_pass: bool
    human_score: float | None = Field(default=None, ge=0, le=1)


class PairLabel(Sample):
    kind: Literal["pair"]
    left_answer: Text
    right_answer: Text
    human_preference: Preference


CalibrationLabel = Annotated[PointLabel | PairLabel, Field(discriminator="kind")]


class SuiteCreate(StrictModel):
    name: Name
    examples: list[CalibrationLabel] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def validate_examples(self) -> Self:
        validate_policy_text(self.model_dump(mode="json"))
        if len({item.id for item in self.examples}) != len(self.examples):
            raise ValueError("Calibration example IDs must be distinct")
        return self


class SuiteRead(SuiteCreate):
    id: UUID
    created_at: datetime


class CalibrationCreate(StrictModel):
    judge: JudgeConfig
    max_cost_usd: Money = Decimal("1")


class PriceLimit(StrictModel):
    pricing: ModelPricing | None = None
    max_context_tokens: int = 0
    max_output_tokens: int | None = None


class CalibrationManifest(CalibrationCreate):
    grader_version: Literal["rubric_judge.v1"] = "rubric_judge.v1"
    pairwise_version: Literal["pairwise_judge.v1"] = "pairwise_judge.v1"
    prices: dict[str, PriceLimit]


class PairJudgment(StrictModel):
    preference: Literal["first", "second", "tie", "abstain"]
    reason: Note


class PairOrder(StrictModel):
    first: Literal["left", "right"]
    preference: Preference | None = None
    reason: str
    reported_model_id: str | None = None
    metrics: CallMetrics | None = None
    error: ErrorInfo | None = None


class CalibrationObservation(StrictModel):
    example_id: str
    point_pass: bool | None = None
    point_score: float | None = None
    point_reason: str | None = None
    reported_model_id: str | None = None
    metrics: CallMetrics | None = None
    orders: list[PairOrder] = Field(default_factory=list)


class Agreement(BaseModel):
    pointwise_planned: int
    pointwise_graded: int
    pointwise_agreement: float | None
    cohen_kappa: float | None
    scored_examples: int
    mean_absolute_error: float | None
    pairwise_planned: int
    complete_pairs: int
    compared_orders: int
    pairwise_agreement: float | None
    swap_disagreement: float | None
    decisive_orders: int
    first_position_preference: float | None
    first_position_excess: float | None
    disagreement_ids: list[str]
    summary: list[str]


class CalibrationRead(BaseModel):
    id: UUID
    status: JobStatus
    created_at: datetime
    judge: JudgeConfig
    grader_version: str
    pairwise_version: str
    max_cost_usd: Decimal
    observations: list[CalibrationObservation]
    agreement: Agreement
    error: ErrorInfo | None
    spend: SpendRead | None = None


class StudyCreate(StrictModel):
    development_run_id: UUID
    held_out_version_id: UUID
    failure_case_ids: list[Identifier] = Field(min_length=1, max_length=6)
    optimizer_model_id: ModelId
    max_rounds: int = Field(default=2, ge=1, le=3)
    max_candidates: int = Field(default=4, ge=1, le=6)
    max_cost_usd: Money = Decimal("2")


class FrozenStudy(StudyCreate):
    prices: dict[str, PriceLimit]


class CandidateDraft(StrictModel):
    prompt: Prompt
    rationale: Note
    source_case_ids: list[Identifier] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def validate_text(self) -> Self:
        validate_policy_text(self.model_dump(mode="json"))
        return self


class CandidateBatch(StrictModel):
    candidates: list[CandidateDraft] = Field(min_length=1, max_length=6)


class RoundCreate(StrictModel):
    count: int = Field(default=2, ge=1, le=6)


class RoundManifest(RoundCreate):
    optimizer_model_id: ModelId
    prices: dict[str, PriceLimit]


class RunScore(BaseModel):
    id: UUID
    status: RunStatus
    verdict: Literal["pending", "pass", "blocked"]
    pass_rate: float
    planned_repeats: int
    fully_graded_repeats: int
    metrics: RunMetrics


class ComparisonRead(BaseModel):
    baseline: RunScore
    candidate: RunScore
    regressions: list[str]
    improvements: list[str]
    changed_case_ids: list[str]


class SelectionRequest(StrictModel):
    candidate_id: UUID
    note: Note

    @model_validator(mode="after")
    def validate_note(self) -> Self:
        validate_policy_text(self.note)
        return self


class ApprovalRequest(StrictModel):
    note: Note

    @model_validator(mode="after")
    def validate_note(self) -> Self:
        validate_policy_text(self.note)
        return self


class SelectionRecord(SelectionRequest):
    development: ComparisonRead
    source_case_ids: list[str]
    selected_at: datetime


class ApprovalRecord(ApprovalRequest):
    candidate_id: UUID
    held_out: ComparisonRead
    approved_at: datetime


class CandidateRead(CandidateDraft):
    id: UUID
    generation_id: UUID
    diff: str
    development: RunScore | None


class JobRead(BaseModel):
    id: UUID
    status: JobStatus
    created_at: datetime
    error: ErrorInfo | None
    metrics: CallMetrics | None


class StudySummary(BaseModel):
    id: UUID
    development_run_id: UUID
    held_out_version_id: UUID
    optimizer_model_id: str
    created_at: datetime


class SpendRead(BaseModel):
    known_cost_usd: Decimal
    # Reservations of calls that may still be in flight.
    reserved_cost_usd: Decimal = Decimal(0)
    # Calls whose charge is undetermined, counted at their reserved maximum.
    unsettled_cost_usd: Decimal = Decimal(0)
    unsettled_cost_calls: int = 0
    # Calls whose charge is undetermined and has no reliable upper bound.
    unknown_cost_calls: int = 0
    exceeded_reservation_calls: int = 0
    cost_unavailable: bool
    remaining_usd: Decimal = Field(
        description=(
            "A calculation, not a spending balance: the limit minus known, reserved, and "
            "unsettled charges. Calls of unknown cost are left out, so it can be positive while "
            "nothing may be spent. Use available_budget_usd."
        ),
        json_schema_extra={"deprecated": True},
    )
    available_budget_usd: Decimal | None = Field(
        default=None,
        description=(
            "What new work may reserve: the limit minus known, reserved, and unsettled charges. "
            "Null while any charge is unknown, because then no amount is known to be available."
        ),
    )


class StudyRead(StudySummary):
    baseline_prompt: str | None
    constraints: list[str]
    failure_case_ids: list[str]
    max_rounds: int
    max_candidates: int
    max_cost_usd: Decimal
    spend: SpendRead
    rounds: list[JobRead]
    candidates: list[CandidateRead]
    selection: SelectionRecord | None
    approval: ApprovalRecord | None
    held_out_baseline: RunScore | None
    held_out_candidate: RunScore | None
    held_out_comparison: ComparisonRead | None
    promoted_revision_id: UUID | None
