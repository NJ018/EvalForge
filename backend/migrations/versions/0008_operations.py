"""Add configurable project expiry and organization audit history."""

import sqlalchemy as sa
from alembic import op

revision = "0008_operations"
down_revision = "0007_refinement"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("purge_after", sa.DateTime(timezone=True)))
    op.create_index("ix_projects_purge_after", "projects", ["purge_after"])
    op.add_column("refinement_jobs", sa.Column("finished_at", sa.DateTime(timezone=True)))
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("credential_id", sa.String(80), nullable=False),
        sa.Column("request_id", sa.String(32)),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("project_id", sa.Uuid()),
        sa.Column("resource_id", sa.Uuid()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_audit_org_time", "audit_events", ["organization_id", "created_at"])


def downgrade() -> None:
    op.drop_table("audit_events")
    op.drop_index("ix_projects_purge_after", table_name="projects")
    op.drop_column("projects", "purge_after")
    op.drop_column("refinement_jobs", "finished_at")
