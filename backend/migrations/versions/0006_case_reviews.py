"""Persist failure decisions and reviewable regression drafts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006_case_reviews"
down_revision = "0005_trace_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "case_reviews",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.String(80), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("case_status", sa.String(16), nullable=False),
        sa.Column("evidence_revisions", postgresql.JSONB(), nullable=False),
        sa.Column("regression_draft", postgresql.JSONB(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("run_id", "case_id"),
        sa.ForeignKeyConstraint(
            ["run_id", "case_id"], ["run_cases.run_id", "run_cases.case_id"], ondelete="CASCADE"
        ),
    )


def downgrade() -> None:
    op.drop_table("case_reviews")
