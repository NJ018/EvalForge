from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from backend.app.core.config import EndpointId, ModelPricing
from backend.app.core.errors import ApiError
from backend.app.evidence.schemas import AttemptEvidence, EvidencePolicy
from backend.app.gateway.base import Message
from backend.app.gateway.routing import AvailableModel

EXACT_MATCH: Literal["exact_match.v1"] = "exact_match.v1"
RUBRIC_JUDGE: Literal["rubric_judge.v1"] = "rubric_judge.v1"
MAX_CASES = 100
MAX_JSONL_BYTES = 256_000
MAX_ATTEMPTS_PER_REPEAT = 3
MAX_REPEATS_PER_CASE = 5

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
ModelId = Annotated[str, StringConstraints(min_length=1, max_length=180)]
RunStatus = Literal[
    "queued", "running", "cancelling", "cancelled", "completed", "failed", "budget_exhausted"
]
CaseStatus = Literal["pending", "running", "pass", "fail", "error", "skipped"]
AttemptStatus = Literal["running", "succeeded", "error"]
TERMINAL_RUNS = {"completed", "failed", "cancelled", "budget_exhausted"}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


JsonField = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")]
Prompt = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
PromptConstraint = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
]
DatasetSplit = Literal["development", "calibration", "held_out"]


class HttpTargetOptions(StrictModel):
    endpoint_id: EndpointId
    messages_field: JsonField = "messages"
    case_id_field: JsonField | None = None
    response_path: str = Field(
        default="response",
        max_length=200,
        pattern=r"^[A-Za-z_][A-Za-z0-9_-]*(\.[A-Za-z_][A-Za-z0-9_-]*)*$",
    )
    timeout_seconds: int = Field(default=30, ge=1, le=60)

    @model_validator(mode="after")
    def validate_mapping(self) -> Self:
        if self.messages_field == self.case_id_field:
            raise ValueError("Messages and case ID must use distinct fields")
        return self


class HttpTargetConfig(HttpTargetOptions):
    url: HttpUrl
    supports_idempotency: bool = False


class TargetRevisionCreate(StrictModel):
    model_id: ModelId | None = None
    http: HttpTargetOptions | None = None
    system_prompt: Prompt | None = None
    constraints: list[PromptConstraint] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        if (self.model_id is None) == (self.http is None):
            raise ValueError("Choose a model or an approved HTTP endpoint")
        if self.http is not None and (self.system_prompt is not None or self.constraints):
            raise ValueError("Prompt settings require a direct-model target")
        if self.system_prompt is not None:
            validate_db_text(self.system_prompt)
        for constraint in self.constraints:
            validate_db_text(constraint)
        return self


class TargetCreate(TargetRevisionCreate):
    name: Name

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return validate_db_text(value)


class DatasetImport(StrictModel):
    jsonl: str = Field(min_length=1, max_length=MAX_JSONL_BYTES)


class DatasetCreate(DatasetImport):
    name: Name

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return validate_db_text(value)


class CaseInput(StrictModel):
    messages: list[Message] = Field(min_length=1, max_length=20)


class Expected(StrictModel):
    reference_answer: str | None = Field(default=None, max_length=8_000)
    behavior: list[Annotated[str, StringConstraints(min_length=1, max_length=500)]] = Field(
        default_factory=list, max_length=8
    )


class DatasetCase(StrictModel):
    id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")]
    title: Name
    input: CaseInput
    expected: Expected
    split: DatasetSplit = "development"
    severity: Literal["standard", "critical"] = "standard"
    tags: list[JsonField] = Field(default_factory=list, max_length=8)
    provenance: CaseProvenance | None = None
    evidence: EvidencePolicy | None = Field(default=None, exclude_if=lambda value: value is None)
    regression_source: RegressionSource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class RegressionSource(StrictModel):
    run_id: UUID
    case_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")]


class CaseProvenance(StrictModel):
    type: Literal["synthetic", "human_authored"]
    source_id: JsonField | None = None


def validate_db_text(value: str) -> str:
    if "\0" in value:
        raise ValueError("Text cannot contain a null character")
    value.encode("utf-8")
    return value


def validate_policy_text(value: object) -> None:
    if isinstance(value, str):
        validate_db_text(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            validate_policy_text(key)
            validate_policy_text(item)
    elif isinstance(value, list):
        for item in value:
            validate_policy_text(item)


def parse_dataset(jsonl: str) -> list[DatasetCase]:
    try:
        size = len(jsonl.encode("utf-8"))
    except UnicodeError:
        raise ApiError(422, "invalid_jsonl", "JSONL must be valid UTF-8 text.") from None
    if size > MAX_JSONL_BYTES:
        raise ApiError(422, "dataset_too_large", "JSONL exceeds the 256 KB limit.")

    cases: list[DatasetCase] = []
    ids: set[str] = set()
    for line_number, line in enumerate(jsonl.split("\n"), start=1):
        if not line.strip():
            continue
        if len(cases) >= MAX_CASES:
            raise ApiError(422, "dataset_too_large", "A dataset version can have up to 100 cases.")
        try:
            case = DatasetCase.model_validate_json(line)
            validate_db_text(case.title)
            validate_db_text(case.expected.reference_answer or "")
            for behavior in case.expected.behavior:
                validate_db_text(behavior)
            if case.evidence is not None:
                # JSONB cannot store escaped null bytes in dataset policy strings.
                validate_policy_text(case.evidence.model_dump(mode="json"))
        except ValidationError, ValueError:
            raise ApiError(
                422, "invalid_jsonl", f"Line {line_number} must be a valid dataset case."
            ) from None
        if case.id in ids:
            raise ApiError(422, "duplicate_case_id", f"Line {line_number} repeats a case ID.")
        ids.add(case.id)
        cases.append(case)

    if not cases:
        raise ApiError(422, "empty_dataset", "Import at least one case.")
    return cases


class TargetSnapshot(BaseModel):
    target_id: UUID
    revision_id: UUID
    name: str
    version: int
    model_id: str | None = None
    http: HttpTargetConfig | None = Field(default=None, exclude_if=lambda value: value is None)
    system_prompt: str | None = Field(default=None, exclude_if=lambda value: value is None)
    constraints: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)


class DatasetSnapshot(BaseModel):
    dataset_id: UUID
    version_id: UUID
    name: str
    version: int
    case_count: int
    splits: list[DatasetSplit] = Field(default_factory=list, exclude_if=lambda value: not value)


class JudgeConfig(StrictModel):
    model_id: ModelId
    rubric: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    pass_threshold: float = Field(default=0.7, ge=0, le=1)

    @field_validator("rubric")
    @classmethod
    def validate_rubric(cls, value: str) -> str:
        return validate_db_text(value)


class ExecutionPolicy(StrictModel):
    timeout_seconds: int = Field(default=30, ge=1, le=60)
    max_attempts: int = Field(default=1, ge=1, le=MAX_ATTEMPTS_PER_REPEAT)
    repeats_per_case: int = Field(default=1, ge=1, le=MAX_REPEATS_PER_CASE)
    fallback_enabled: Literal[False] = False
    cache_enabled: Literal[False] = False
    max_output_tokens: int = Field(default=1024, ge=1, le=4096)


class RunBudget(StrictModel):
    max_duration_seconds: int | None = Field(default=None, ge=1, le=86400)
    max_cost_usd: Decimal | None = Field(default=None, gt=0, le=10000, decimal_places=8)


class ReleasePolicy(StrictModel):
    minimum_pass_rate: float = Field(default=1, ge=0, le=1)


class RunCreate(StrictModel):
    target_revision_id: UUID
    dataset_version_id: UUID
    judge: JudgeConfig | None = None
    execution: ExecutionPolicy = Field(default_factory=ExecutionPolicy)
    budget: RunBudget = Field(default_factory=RunBudget)
    release: ReleasePolicy = Field(default_factory=ReleasePolicy)
    baseline_run_id: UUID | None = None


class PromptTrial(StrictModel):
    study_id: UUID
    candidate_id: UUID | None = None
    stage: Literal["development", "held_out"]
    system_prompt: Prompt | None = None


class RunManifest(BaseModel):
    version: Literal[1] = 1
    target: TargetSnapshot
    dataset: DatasetSnapshot
    deterministic_grader: Literal["exact_match.v1"] = EXACT_MATCH
    judge_grader: Literal["rubric_judge.v1"] | None = None
    judge: JudgeConfig | None = None
    execution: ExecutionPolicy = Field(default_factory=ExecutionPolicy)
    budget: RunBudget = Field(default_factory=RunBudget)
    release: ReleasePolicy = Field(default_factory=ReleasePolicy)
    baseline_run_id: UUID | None = None
    model_prices: dict[str, ModelPricing] = Field(default_factory=dict)
    prompt_trial: PromptTrial | None = Field(default=None, exclude_if=lambda value: value is None)


class ErrorInfo(BaseModel):
    code: str
    message: str


class CallMetrics(BaseModel):
    latency_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    estimated_cost_usd: Decimal | None = None


class Grade(BaseModel):
    grader_version_id: str
    status: Literal["graded", "insufficient_evidence", "grader_error"]
    score: float | None = None
    passed: bool | None = None
    reason: str
    evidence: str | None = None
    requested_model_id: str | None = None
    reported_model_id: str | None = None
    error: ErrorInfo | None = None
    metrics: CallMetrics | None = None


class AttemptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    number: int
    repeat: int
    status: AttemptStatus
    requested_model_id: str | None
    reported_model_id: str | None
    http_status: int | None
    trace_id: str | None
    output: str | None
    error: ErrorInfo | None
    started_at: datetime
    finished_at: datetime | None
    metrics: CallMetrics | None
    judge_started_at: datetime | None
    grades: list[Grade] | None


class CaseRead(BaseModel):
    case: DatasetCase
    status: CaseStatus
    grades: list[Grade]
    attempt: AttemptRead | None
    attempts: list[AttemptRead]
    evidence: list[AttemptEvidence] = Field(default_factory=list)


class RunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    project_id: UUID
    status: RunStatus
    manifest: RunManifest
    rerun_of_id: UUID | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: ErrorInfo | None


class RunDetail(RunRead):
    cases: list[CaseRead]
    result: ReleaseResult
    metrics: RunMetrics


class ReleaseResult(BaseModel):
    verdict: Literal["pending", "pass", "blocked"]
    reasons: list[str] = Field(default_factory=list)
    planned_repeats: int
    fully_graded_repeats: int
    planned_case_pass_rate: float
    blocked_critical_case_ids: list[str]


class RunMetrics(BaseModel):
    duration_seconds: float | None = None
    target_latency_ms_average: float | None = None
    # Calls that may have reached a provider. Calls released before dispatch are excluded.
    external_calls: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    # Set only when every call has a recorded actual charge.
    estimated_cost_usd: Decimal | None = None
    known_cost_usd: Decimal | None = None
    unknown_cost_calls: int
    # Each call is in one group: known, reserved (in flight), unsettled (held at its reserved
    # maximum), or unknown. The groups never overlap, so they can be added.
    known_cost_calls: int = 0
    reserved_cost_usd: Decimal = Decimal(0)
    reserved_calls: int = 0
    unsettled_cost_usd: Decimal = Decimal(0)
    unsettled_cost_calls: int = 0
    exceeded_reservation_calls: int = 0
    exceeded_reservation_usd: Decimal = Decimal(0)
    cost_limit_usd: Decimal | None = None
    # The cost limit minus known, reserved, and unsettled charges. None while any cost is unknown.
    available_budget_usd: Decimal | None = None


class ComparisonCase(BaseModel):
    case_id: str
    title: str
    baseline_status: CaseStatus
    candidate_status: CaseStatus
    baseline_outputs: list[str | None]
    candidate_outputs: list[str | None]


class RunComparison(BaseModel):
    baseline_run_id: UUID
    candidate_run_id: UUID
    baseline_pass_rate: float
    candidate_pass_rate: float
    changed_cases: list[ComparisonCase]


class EvaluationCatalog(BaseModel):
    model_ids: list[str]
    models: list[AvailableModel]
    http_endpoint_ids: list[str]
    targets: list[TargetSnapshot]
    datasets: list[DatasetSnapshot]
    runs: list[RunRead]
