"""Support immutable HTTP target revisions and HTTP attempt evidence."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003_http_targets"
down_revision = "0002_evaluations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("target_revisions", sa.Column("http_config", postgresql.JSONB(), nullable=True))
    op.alter_column("target_revisions", "model_id", existing_type=sa.String(180), nullable=True)
    op.create_check_constraint(
        "ck_target_revisions_one_adapter",
        "target_revisions",
        "(model_id IS NULL) <> (http_config IS NULL)",
    )
    op.alter_column(
        "case_attempts", "requested_model_id", existing_type=sa.String(180), nullable=True
    )
    op.add_column("case_attempts", sa.Column("http_status", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.alter_column("target_revisions", "model_id", existing_type=sa.String(180), nullable=False)
    op.alter_column(
        "case_attempts", "requested_model_id", existing_type=sa.String(180), nullable=False
    )
    op.drop_column("case_attempts", "http_status")
    op.drop_constraint("ck_target_revisions_one_adapter", "target_revisions", type_="check")
    op.drop_column("target_revisions", "http_config")
