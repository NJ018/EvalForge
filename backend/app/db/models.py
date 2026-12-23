from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from backend.app.evaluations.schemas import AttemptStatus, CaseStatus, RunStatus


class Base(DeclarativeBase):
    pass


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[UUID] = mapped_column(primary_key=True)


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(1000), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_org_time", "organization_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"))
    credential_id: Mapped[str] = mapped_column(String(80))
    request_id: Mapped[str | None] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(60))
    project_id: Mapped[UUID | None]
    resource_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Target(Base):
    __tablename__ = "targets"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))


class TargetRevision(Base):
    __tablename__ = "target_revisions"
    __table_args__ = (
        UniqueConstraint("target_id", "version"),
        CheckConstraint(
            "(model_id IS NULL) <> (http_config IS NULL)", name="ck_target_revisions_one_adapter"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    target_id: Mapped[UUID] = mapped_column(ForeignKey("targets.id"))
    version: Mapped[int]
    model_id: Mapped[str | None] = mapped_column(String(180))
    http_config: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    system_prompt: Mapped[str | None] = mapped_column(Text)
    constraints: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")


class Dataset(Base):
    __tablename__ = "datasets"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))


class DatasetVersion(Base):
    __tablename__ = "dataset_versions"
    __table_args__ = (UniqueConstraint("dataset_id", "version"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    dataset_id: Mapped[UUID] = mapped_column(ForeignKey("datasets.id"))
    version: Mapped[int]
    case_count: Mapped[int]
    cases: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)


class EvaluationRun(Base):
    __tablename__ = "evaluation_runs"
    __table_args__ = (Index("ix_evaluation_runs_queue", "status", "created_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    target_revision_id: Mapped[UUID] = mapped_column(ForeignKey("target_revisions.id"))
    dataset_version_id: Mapped[UUID] = mapped_column(ForeignKey("dataset_versions.id"))
    rerun_of_id: Mapped[UUID | None] = mapped_column(ForeignKey("evaluation_runs.id"))
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[RunStatus] = mapped_column(String(16), default="queued")
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[UUID | None]


class RunCase(Base):
    __tablename__ = "run_cases"

    run_id: Mapped[UUID] = mapped_column(ForeignKey("evaluation_runs.id"), primary_key=True)
    case_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    status: Mapped[CaseStatus] = mapped_column(String(16), default="pending")
    grades: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)


class CaseReview(Base):
    __tablename__ = "case_reviews"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "case_id"], ["run_cases.run_id", "run_cases.case_id"], ondelete="CASCADE"
        ),
    )

    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    case_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    revision: Mapped[int]
    decision: Mapped[str] = mapped_column(String(20))
    note: Mapped[str] = mapped_column(Text)
    case_status: Mapped[CaseStatus] = mapped_column(String(16))
    evidence_revisions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    regression_draft: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CaseAttempt(Base):
    __tablename__ = "case_attempts"
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "case_id"], ["run_cases.run_id", "run_cases.case_id"]),
    )

    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    case_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    repeat: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[AttemptStatus] = mapped_column(String(16))
    requested_model_id: Mapped[str | None] = mapped_column(String(180))
    reported_model_id: Mapped[str | None] = mapped_column(Text)
    http_status: Mapped[int | None]
    trace_id: Mapped[str | None] = mapped_column(String(120))
    output: Mapped[str | None] = mapped_column(Text)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    judge_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    grades: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))


class TraceBatch(Base):
    __tablename__ = "trace_batches"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "case_id", "number", "repeat"],
            [
                "case_attempts.run_id",
                "case_attempts.case_id",
                "case_attempts.number",
                "case_attempts.repeat",
            ],
            ondelete="CASCADE",
        ),
        UniqueConstraint("run_id", "case_id", "number", "repeat", "batch_id"),
    )

    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    case_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    repeat: Mapped[int] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[str] = mapped_column(String(80))
    schema_version: Mapped[int]
    complete: Mapped[bool]
    events: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CalibrationSuite(Base):
    __tablename__ = "calibration_suites"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    examples: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OptimizationStudy(Base):
    __tablename__ = "optimization_studies"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    development_run_id: Mapped[UUID] = mapped_column(ForeignKey("evaluation_runs.id"))
    held_out_version_id: Mapped[UUID] = mapped_column(ForeignKey("dataset_versions.id"), index=True)
    options: Mapped[dict[str, Any]] = mapped_column(JSONB)
    source: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    selection: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    approval: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    held_out_baseline_id: Mapped[UUID | None] = mapped_column(ForeignKey("evaluation_runs.id"))
    held_out_candidate_id: Mapped[UUID | None] = mapped_column(ForeignKey("evaluation_runs.id"))
    promoted_revision_id: Mapped[UUID | None] = mapped_column(ForeignKey("target_revisions.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RefinementJob(Base):
    __tablename__ = "refinement_jobs"
    __table_args__ = (
        CheckConstraint(
            "(suite_id IS NULL) <> (study_id IS NULL)", name="ck_refinement_job_parent"
        ),
        Index("ix_refinement_jobs_queue", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    suite_id: Mapped[UUID | None] = mapped_column(ForeignKey("calibration_suites.id"), index=True)
    study_id: Mapped[UUID | None] = mapped_column(ForeignKey("optimization_studies.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB)
    results: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when a worker claims the job. Jobs finished before the provider-call ledger keep NULL.
    lease_token: Mapped[UUID | None]
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PromptCandidate(Base):
    __tablename__ = "prompt_candidates"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    study_id: Mapped[UUID] = mapped_column(ForeignKey("optimization_studies.id"), index=True)
    generation_id: Mapped[UUID] = mapped_column(ForeignKey("refinement_jobs.id"))
    prompt: Mapped[str] = mapped_column(Text)
    rationale: Mapped[str] = mapped_column(Text)
    source_case_ids: Mapped[list[str]] = mapped_column(JSONB)
    development_run_id: Mapped[UUID | None] = mapped_column(ForeignKey("evaluation_runs.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


CALL_STATUSES = ("reserved", "dispatched", "settled", "unsettled", "released", "reconciled")
CALL_PURPOSES = ("target", "judge", "calibration", "optimizer", "draft")
CALL_BASES = ("zero_price", "context_limit", "request_estimate", "unpriced", "legacy")


def one_of(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class ProviderCall(Base):
    """One potentially billable external call, recorded before it is dispatched."""

    __tablename__ = "provider_calls"
    __table_args__ = (
        CheckConstraint(one_of("status", CALL_STATUSES), name="ck_provider_calls_status"),
        CheckConstraint(one_of("purpose", CALL_PURPOSES), name="ck_provider_calls_purpose"),
        CheckConstraint(one_of("basis", CALL_BASES), name="ck_provider_calls_basis"),
        CheckConstraint(
            "(actual_cost_usd IS NOT NULL) = (status IN ('settled', 'reconciled'))",
            name="ck_provider_calls_actual",
        ),
        CheckConstraint(
            "(reserved_cost_usd IS NULL) = (basis IN ('unpriced', 'legacy'))",
            name="ck_provider_calls_reserved",
        ),
        CheckConstraint(
            "reserved_cost_usd >= 0 AND actual_cost_usd >= 0", name="ck_provider_calls_nonnegative"
        ),
        CheckConstraint(
            "status NOT IN ('dispatched', 'settled', 'unsettled') OR dispatched_at IS NOT NULL",
            name="ck_provider_calls_dispatched",
        ),
        CheckConstraint(
            "status <> 'reserved' OR dispatched_at IS NULL", name="ck_provider_calls_reserved_only"
        ),
        CheckConstraint(
            "num_nonnulls(run_id, refinement_job_id) <= 1", name="ck_provider_calls_owner"
        ),
        CheckConstraint(
            "num_nulls(run_id, case_id, repeat, attempt_number) IN (0, 4)",
            name="ck_provider_calls_attempt",
        ),
        ForeignKeyConstraint(
            ["run_id", "case_id", "attempt_number", "repeat"],
            [
                "case_attempts.run_id",
                "case_attempts.case_id",
                "case_attempts.number",
                "case_attempts.repeat",
            ],
        ),
        Index("ix_provider_calls_project_time", "project_id", "created_at"),
        Index(
            "ix_provider_calls_active_lease",
            "lease_expires_at",
            postgresql_where=text("status IN ('reserved', 'dispatched')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    operation_key: Mapped[str] = mapped_column(String(240), unique=True)
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"))
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"))
    study_id: Mapped[UUID | None] = mapped_column(ForeignKey("optimization_studies.id"), index=True)
    run_id: Mapped[UUID | None] = mapped_column(ForeignKey("evaluation_runs.id"), index=True)
    case_id: Mapped[str | None] = mapped_column(String(80))
    repeat: Mapped[int | None]
    attempt_number: Mapped[int | None]
    refinement_job_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("refinement_jobs.id"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(16))
    provider: Mapped[str] = mapped_column(String(16))
    model_id: Mapped[str | None] = mapped_column(String(180))
    endpoint_id: Mapped[str | None] = mapped_column(String(80))
    pricing: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    basis: Mapped[str] = mapped_column(String(16))
    max_input_tokens: Mapped[int | None]
    max_output_tokens: Mapped[int | None]
    reserved_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric)
    actual_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric)
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    status: Mapped[str] = mapped_column(String(16))
    unsettled_reason: Mapped[str | None] = mapped_column(String(60))
    provider_request_id: Mapped[str | None] = mapped_column(String(200))
    worker_id: Mapped[str | None] = mapped_column(String(120))
    lease_token: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revision: Mapped[int] = mapped_column(default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProviderCallReconciliation(Base):
    """An append-only correction of a call's recorded charge by an administrator."""

    __tablename__ = "provider_call_reconciliations"
    __table_args__ = (
        CheckConstraint("actual_cost_usd >= 0", name="ck_reconciliations_nonnegative"),
        CheckConstraint(one_of("previous_status", CALL_STATUSES), name="ck_reconciliations_status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    provider_call_id: Mapped[UUID] = mapped_column(ForeignKey("provider_calls.id"), index=True)
    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id"))
    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), index=True)
    previous_status: Mapped[str] = mapped_column(String(16))
    previous_actual_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric)
    reserved_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric)
    actual_cost_usd: Mapped[Decimal] = mapped_column(Numeric)
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    evidence: Mapped[str] = mapped_column(Text)
    credential_id: Mapped[str] = mapped_column(String(80))
    request_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
