from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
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
