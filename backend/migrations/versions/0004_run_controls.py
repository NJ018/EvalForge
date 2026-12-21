"""Track fenced worker leases, repeated attempts, grading and call metrics."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_run_controls"
down_revision = "0003_http_targets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("evaluation_runs", sa.Column("lease_token", sa.Uuid()))
    op.add_column(
        "case_attempts", sa.Column("repeat", sa.Integer(), server_default="1", nullable=False)
    )
    op.add_column("case_attempts", sa.Column("trace_id", sa.String(120)))
    op.add_column("case_attempts", sa.Column("metrics", postgresql.JSONB()))
    op.add_column("case_attempts", sa.Column("judge_started_at", sa.DateTime(timezone=True)))
    op.add_column("case_attempts", sa.Column("grades", postgresql.JSONB()))
    op.drop_constraint("case_attempts_pkey", "case_attempts", type_="primary")
    op.create_primary_key(
        "case_attempts_pkey", "case_attempts", ["run_id", "case_id", "number", "repeat"]
    )
    op.alter_column("case_attempts", "repeat", server_default=None)
    op.execute("""
        UPDATE case_attempts AS attempt SET grades = result.grades
        FROM run_cases AS result
        WHERE (attempt.run_id, attempt.case_id) = (result.run_id, result.case_id)
        AND result.status IN ('pass', 'fail', 'error')
    """)
    op.execute("""
        UPDATE case_attempts AS attempt SET judge_started_at = attempt.finished_at
        FROM evaluation_runs AS run
        WHERE run.id = attempt.run_id AND run.status = 'running'
        AND run.manifest -> 'judge' <> 'null'::jsonb AND attempt.status = 'succeeded'
        AND attempt.grades IS NULL
    """)


def downgrade() -> None:
    op.drop_constraint("case_attempts_pkey", "case_attempts", type_="primary")
    op.create_primary_key("case_attempts_pkey", "case_attempts", ["run_id", "case_id", "number"])
    for column in ("grades", "judge_started_at", "metrics", "trace_id", "repeat"):
        op.drop_column("case_attempts", column)
    op.drop_column("evaluation_runs", "lease_token")
