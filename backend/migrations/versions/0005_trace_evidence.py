"""Store append-only evidence batches for versioned case attempts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_trace_evidence"
down_revision = "0004_run_controls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trace_batches",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.String(80), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("repeat", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("batch_id", sa.String(80), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("complete", sa.Boolean(), nullable=False),
        sa.Column("events", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("run_id", "case_id", "number", "repeat", "revision"),
        sa.UniqueConstraint("run_id", "case_id", "number", "repeat", "batch_id"),
        sa.ForeignKeyConstraint(
            ["run_id", "case_id", "number", "repeat"],
            [
                "case_attempts.run_id",
                "case_attempts.case_id",
                "case_attempts.number",
                "case_attempts.repeat",
            ],
            ondelete="CASCADE",
        ),
    )


def downgrade() -> None:
    op.drop_table("trace_batches")
