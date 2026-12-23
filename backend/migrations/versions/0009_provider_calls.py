"""Record provider calls before dispatch and keep auditable cost reconciliations.

The migration only adds tables and a nullable column. Existing runs, attempts, and refinement
jobs keep their recorded metrics. They are not copied into the ledger, so historical usage is
never fabricated and costs already stored on attempts are not counted twice.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_provider_calls"
down_revision = "0008_operations"
branch_labels = None
depends_on = None

STATUSES = "'reserved', 'dispatched', 'settled', 'unsettled', 'released', 'reconciled'"


def upgrade() -> None:
    op.add_column("refinement_jobs", sa.Column("lease_token", sa.Uuid()))
    op.create_table(
        "provider_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("operation_key", sa.String(240), nullable=False, unique=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("study_id", sa.Uuid(), sa.ForeignKey("optimization_studies.id")),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("evaluation_runs.id")),
        sa.Column("case_id", sa.String(80)),
        sa.Column("repeat", sa.Integer()),
        sa.Column("attempt_number", sa.Integer()),
        sa.Column("refinement_job_id", sa.Uuid(), sa.ForeignKey("refinement_jobs.id")),
        sa.Column("purpose", sa.String(16), nullable=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("model_id", sa.String(180)),
        sa.Column("endpoint_id", sa.String(80)),
        sa.Column("pricing", postgresql.JSONB()),
        sa.Column("basis", sa.String(16), nullable=False),
        sa.Column("max_input_tokens", sa.Integer()),
        sa.Column("max_output_tokens", sa.Integer()),
        sa.Column("reserved_cost_usd", sa.Numeric()),
        sa.Column("actual_cost_usd", sa.Numeric()),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("unsettled_reason", sa.String(60)),
        sa.Column("provider_request_id", sa.String(200)),
        sa.Column("worker_id", sa.String(120)),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("dispatched_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(f"status IN ({STATUSES})", name="ck_provider_calls_status"),
        sa.CheckConstraint(
            "purpose IN ('target', 'judge', 'calibration', 'optimizer', 'draft')",
            name="ck_provider_calls_purpose",
        ),
        sa.CheckConstraint(
            "basis IN ('zero_price', 'context_limit', 'request_estimate', 'unpriced', 'legacy')",
            name="ck_provider_calls_basis",
        ),
        sa.CheckConstraint(
            "(actual_cost_usd IS NOT NULL) = (status IN ('settled', 'reconciled'))",
            name="ck_provider_calls_actual",
        ),
        sa.CheckConstraint(
            "(reserved_cost_usd IS NULL) = (basis IN ('unpriced', 'legacy'))",
            name="ck_provider_calls_reserved",
        ),
        sa.CheckConstraint(
            "reserved_cost_usd >= 0 AND actual_cost_usd >= 0", name="ck_provider_calls_nonnegative"
        ),
        sa.CheckConstraint(
            "status NOT IN ('dispatched', 'settled', 'unsettled') OR dispatched_at IS NOT NULL",
            name="ck_provider_calls_dispatched",
        ),
        sa.CheckConstraint(
            "status <> 'reserved' OR dispatched_at IS NULL", name="ck_provider_calls_reserved_only"
        ),
        sa.CheckConstraint(
            "num_nonnulls(run_id, refinement_job_id) <= 1", name="ck_provider_calls_owner"
        ),
        sa.CheckConstraint(
            "num_nulls(run_id, case_id, repeat, attempt_number) IN (0, 4)",
            name="ck_provider_calls_attempt",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "case_id", "attempt_number", "repeat"],
            [
                "case_attempts.run_id",
                "case_attempts.case_id",
                "case_attempts.number",
                "case_attempts.repeat",
            ],
        ),
    )
    op.create_index("ix_provider_calls_study_id", "provider_calls", ["study_id"])
    op.create_index("ix_provider_calls_run_id", "provider_calls", ["run_id"])
    op.create_index("ix_provider_calls_refinement_job_id", "provider_calls", ["refinement_job_id"])
    op.create_index(
        "ix_provider_calls_project_time", "provider_calls", ["project_id", "created_at"]
    )
    op.create_index(
        "ix_provider_calls_active_lease",
        "provider_calls",
        ["lease_expires_at"],
        postgresql_where=sa.text("status IN ('reserved', 'dispatched')"),
    )
    op.create_table(
        "provider_call_reconciliations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "provider_call_id", sa.Uuid(), sa.ForeignKey("provider_calls.id"), nullable=False
        ),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("previous_status", sa.String(16), nullable=False),
        sa.Column("previous_actual_cost_usd", sa.Numeric()),
        sa.Column("reserved_cost_usd", sa.Numeric()),
        sa.Column("actual_cost_usd", sa.Numeric(), nullable=False),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("credential_id", sa.String(80), nullable=False),
        sa.Column("request_id", sa.String(32)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("actual_cost_usd >= 0", name="ck_reconciliations_nonnegative"),
        sa.CheckConstraint(f"previous_status IN ({STATUSES})", name="ck_reconciliations_status"),
    )
    op.create_index(
        "ix_provider_call_reconciliations_provider_call_id",
        "provider_call_reconciliations",
        ["provider_call_id"],
    )
    op.create_index(
        "ix_provider_call_reconciliations_project_id",
        "provider_call_reconciliations",
        ["project_id"],
    )


def downgrade() -> None:
    # Dropping the ledger removes reservations and reconciliations recorded after the upgrade.
    # Earlier attempt and job metrics are untouched.
    op.drop_table("provider_call_reconciliations")
    op.drop_table("provider_calls")
    op.drop_column("refinement_jobs", "lease_token")
