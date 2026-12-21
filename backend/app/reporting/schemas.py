from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from backend.app.evaluations.schemas import (
    MAX_JSONL_BYTES,
    CaseStatus,
    DatasetCase,
    ReleaseResult,
    RunMetrics,
    RunStatus,
    StrictModel,
    validate_db_text,
)

FailureCategory = Literal[
    "dataset",
    "target",
    "format",
    "retrieval",
    "grounding",
    "tool",
    "quality",
    "safety",
    "grading",
    "infrastructure",
]
ReviewDecision = Literal["needs_review", "confirmed", "dismissed"]


class FindingEvidence(BaseModel):
    case_id: str | None = None
    repeat: int | None = None
    attempt: int | None = None
    check_id: str | None = None
    trace_revision: int | None = None
    event_id: str | None = None
    chunk_id: str | None = None


class FailureFinding(BaseModel):
    code: str
    category: FailureCategory
    observation: str
    severity: Literal["standard", "critical"]
    affected_case_ids: list[str]
    evidence: list[FindingEvidence]
    hypothesis: str | None = None
    confidence: Literal["limited", "moderate"] | None = None
    suggested_experiment: str | None = None


class CaseCounts(BaseModel):
    total: int
    passed: int
    failed: int
    errors: int
    skipped: int
    pending: int
    running: int


class ReportChange(BaseModel):
    case_id: str
    baseline_status: CaseStatus
    candidate_status: CaseStatus


class ReportComparison(BaseModel):
    baseline_run_id: UUID
    baseline_pass_rate: float
    pass_rate_delta: float
    grading_coverage_delta: float | None
    cost_delta_usd: Decimal | None
    latency_delta_ms: float | None
    input_tokens_delta: int | None
    output_tokens_delta: int | None
    changed_cases: list[ReportChange]
    regressed_case_ids: list[str]
    improved_case_ids: list[str]
    new_critical_failure_ids: list[str]
    resolved_critical_failure_ids: list[str]


class RunReport(BaseModel):
    version: Literal[1] = 1
    run_id: UUID
    status: RunStatus
    cases: CaseCounts
    release: ReleaseResult
    metrics: RunMetrics
    findings: list[FailureFinding]
    comparison: ReportComparison | None = None


class GateStatus(BaseModel):
    run_id: UUID
    status: RunStatus
    verdict: Literal["pending", "pass", "blocked"]
    reasons: list[str] = Field(default_factory=list)


class EvidenceRevision(BaseModel):
    repeat: int
    attempt: int
    revision: int


class CaseReviewRead(BaseModel):
    case_id: str
    revision: int
    decision: ReviewDecision
    note: str
    case_status: CaseStatus
    evidence_revisions: list[EvidenceRevision]
    regression_draft: DatasetCase | None
    updated_at: datetime


class ReviewUpdate(StrictModel):
    expected_revision: int = Field(ge=0)
    decision: ReviewDecision
    note: str = Field(default="", max_length=2000)

    @field_validator("note")
    @classmethod
    def validate_note(cls, value: str) -> str:
        return validate_db_text(value.strip())


class DraftUpdate(StrictModel):
    expected_revision: int = Field(ge=1)
    jsonl: str | None = Field(default=None, min_length=1, max_length=MAX_JSONL_BYTES)
