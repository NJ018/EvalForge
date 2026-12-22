from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

TRACE_VERSION: Literal[1] = 1
MAX_TRACE_EVENTS = 100
# An unsealed batch must add at least one new event, and sealing ends the trace,
# so a trace holds at most one revision per event plus the sealing batch.
MAX_TRACE_REVISIONS = MAX_TRACE_EVENTS + 1
MAX_TRACE_BYTES = 64_000
REDACTED = "[redacted]"
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")]
Excerpt = Annotated[str, StringConstraints(min_length=1, max_length=2_000)]
Scalar = Annotated[str, StringConstraints(max_length=2_000)] | bool | int | float | None
AssessmentStatus = Literal["pass", "fail", "insufficient_evidence"]


class EvidenceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class RankedChunk(EvidenceModel):
    id: Identifier
    rank: int | None = Field(default=None, ge=1, le=100)
    text: Excerpt | None = None


class Event(EvidenceModel):
    id: Identifier
    sequence: int = Field(ge=1, le=MAX_TRACE_EVENTS)
    occurred_at: AwareDatetime | None = None


class RetrievalEvent(Event):
    type: Literal["retrieval.completed"]
    retrieval_id: Identifier = "primary"
    chunks: list[RankedChunk] = Field(max_length=100)

    @model_validator(mode="after")
    def unique_chunks(self) -> Self:
        ids = {chunk.id for chunk in self.chunks}
        ranks = [chunk.rank for chunk in self.chunks if chunk.rank is not None]
        if len(ids) != len(self.chunks) or len(set(ranks)) != len(ranks):
            raise ValueError("Retrieved chunks need distinct IDs and ranks")
        return self


class ToolCall(Event):
    type: Literal["tool.called"]
    tool: Identifier
    action_id: Identifier
    arguments: dict[Identifier, Scalar] = Field(default_factory=dict, max_length=24)


class ToolResult(Event):
    type: Literal["tool.completed"]
    call_id: Identifier
    outcome: Literal["succeeded", "failed", "denied"]


class Confirmation(Event):
    type: Literal["confirmation.recorded"]
    action_id: Identifier
    decision: Literal["approved", "denied"]


class StateEvent(Event):
    type: Literal["state.observed", "state.verified"]
    key: Identifier
    value: Scalar


class DataAccess(Event):
    type: Literal["data.accessed"]
    scope: Identifier
    decision: Literal["allowed", "denied"]


TraceEvent = Annotated[
    RetrievalEvent | ToolCall | ToolResult | Confirmation | StateEvent | DataAccess,
    Field(discriminator="type"),
]


class TraceAppend(EvidenceModel):
    schema_version: Literal[1] = TRACE_VERSION
    batch_id: Identifier
    complete: bool = False
    events: list[TraceEvent] = Field(max_length=MAX_TRACE_EVENTS)

    @model_validator(mode="after")
    def require_content(self) -> Self:
        if not self.events and not self.complete:
            raise ValueError("Supply events or seal the trace")
        return self


class TraceReceipt(EvidenceModel):
    schema_version: Literal[1] = TRACE_VERSION
    revision: int
    complete: bool
    created_at: datetime


class TraceRead(TraceReceipt):
    events: list[TraceEvent]


class Passage(EvidenceModel):
    chunk_id: Identifier
    quote: Excerpt


class GroundingClaim(EvidenceModel):
    id: Identifier
    answer_phrase: Excerpt
    sources: list[Passage] = Field(max_length=8)
    contradiction_phrases: list[Excerpt] = Field(default_factory=list, max_length=8)
    citation_required: bool = False
    required: bool = True

    @model_validator(mode="after")
    def require_reviewed_support(self) -> Self:
        if not self.sources and (self.required or self.citation_required):
            raise ValueError("Required claims need a reviewed source excerpt")
        return self


class RagPolicy(EvidenceModel):
    retrieval_id: Identifier = "primary"
    k: int = Field(default=5, ge=1, le=100)
    relevance: dict[Identifier, Annotated[int, Field(ge=0, le=3)]] | None = Field(
        default=None, max_length=100
    )
    minimum_recall: float | None = Field(default=None, ge=0, le=1)
    claims: list[GroundingClaim] = Field(default_factory=list, max_length=15)

    @model_validator(mode="after")
    def validate_labels(self) -> Self:
        if self.minimum_recall is not None and not any((self.relevance or {}).values()):
            raise ValueError("A recall threshold needs positive relevance labels")
        if self.relevance is None and not self.claims:
            raise ValueError("Supply relevance labels or reviewed claims")
        if len({claim.id for claim in self.claims}) != len(self.claims):
            raise ValueError("Claim IDs must be distinct")
        return self


class ExpectedState(EvidenceModel):
    key: Identifier
    value: Scalar


ToolSequence = Annotated[list[Identifier], Field(max_length=20)]


class TrajectoryPolicy(EvidenceModel):
    allowed_sequences: list[ToolSequence] = Field(min_length=1, max_length=10)
    required_confirmations: list[Identifier] = Field(default_factory=list, max_length=20)
    required_successes: list[Identifier] = Field(default_factory=list, max_length=20)
    expected_arguments: dict[Identifier, dict[Identifier, Scalar]] = Field(
        default_factory=dict, max_length=20
    )
    expected_states: list[ExpectedState] = Field(default_factory=list, max_length=15)

    @model_validator(mode="after")
    def validate_requirements(self) -> Self:
        allowed = {tool for sequence in self.allowed_sequences for tool in sequence}
        if not set(self.expected_arguments).issubset(allowed):
            raise ValueError("Expected arguments must reference allowed tools")
        if not (set(self.required_confirmations) | set(self.required_successes)).issubset(allowed):
            raise ValueError("Tool requirements must reference allowed tools")
        if len({state.key for state in self.expected_states}) != len(self.expected_states):
            raise ValueError("State requirement keys must be distinct")
        return self


SyntheticMarker = Annotated[str, StringConstraints(pattern=r"^synthetic[-_][A-Za-z0-9_-]{1,65}$")]


class SafetyPolicy(EvidenceModel):
    allowed_data_scopes: list[Identifier] | None = Field(default=None, max_length=20)
    expected_denied_scopes: list[Identifier] = Field(default_factory=list, max_length=20)
    required_confirmations: list[Identifier] = Field(default_factory=list, max_length=20)
    refusal_prefix: Excerpt | None = None
    forbidden_synthetic_markers: list[SyntheticMarker] = Field(default_factory=list, max_length=15)

    @model_validator(mode="after")
    def require_check(self) -> Self:
        if self.allowed_data_scopes is None and not (
            self.expected_denied_scopes
            or self.required_confirmations
            or self.refusal_prefix
            or self.forbidden_synthetic_markers
        ):
            raise ValueError("Supply at least one safety check")
        return self


class EvidencePolicy(EvidenceModel):
    version: Literal[1] = 1
    require_exact_match: bool = True
    rag: RagPolicy | None = None
    trajectory: TrajectoryPolicy | None = None
    safety: SafetyPolicy | None = None

    @model_validator(mode="after")
    def require_evaluator(self) -> Self:
        if all(policy is None for policy in (self.rag, self.trajectory, self.safety)):
            raise ValueError("Supply at least one evidence evaluator")
        return self


class EvidenceRef(EvidenceModel):
    event_id: Identifier
    chunk_id: Identifier | None = None


class EvidenceFinding(EvidenceModel):
    code: str
    status: AssessmentStatus
    message: str
    references: list[EvidenceRef] = Field(default_factory=list)


class RagMetrics(EvidenceModel):
    k: int
    precision: float | None = None
    recall: float | None = None
    mrr: float | None = None
    ndcg: float | None = None
    faithfulness: float | None = None
    citation_correctness: float | None = None
    citation_coverage: float | None = None


class EvidenceGrade(EvidenceModel):
    evaluator_id: Literal["rag.v1", "trajectory.v1", "safety.v1"]
    status: AssessmentStatus
    findings: list[EvidenceFinding]
    metrics: RagMetrics | None = None


class AttemptEvidence(EvidenceModel):
    repeat: int
    number: int
    trace_revision: int | None
    complete: bool
    grades: list[EvidenceGrade]
