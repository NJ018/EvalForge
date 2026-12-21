"""Store calibration and bounded prompt optimization evidence."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007_refinement"
down_revision = "0006_case_reviews"
branch_labels = None
depends_on = None


def created_at() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    op.add_column("target_revisions", sa.Column("system_prompt", sa.Text()))
    op.add_column(
        "target_revisions",
        sa.Column("constraints", postgresql.JSONB(), nullable=False, server_default="[]"),
    )
    op.create_table(
        "calibration_suites",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("examples", postgresql.JSONB(), nullable=False),
        created_at(),
    )
    op.create_index("ix_calibration_suites_project_id", "calibration_suites", ["project_id"])
    op.create_table(
        "optimization_studies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column(
            "development_run_id", sa.Uuid(), sa.ForeignKey("evaluation_runs.id"), nullable=False
        ),
        sa.Column(
            "held_out_version_id", sa.Uuid(), sa.ForeignKey("dataset_versions.id"), nullable=False
        ),
        sa.Column("options", postgresql.JSONB(), nullable=False),
        sa.Column("source", postgresql.JSONB(), nullable=False),
        sa.Column("selection", postgresql.JSONB()),
        sa.Column("approval", postgresql.JSONB()),
        sa.Column("held_out_baseline_id", sa.Uuid(), sa.ForeignKey("evaluation_runs.id")),
        sa.Column("held_out_candidate_id", sa.Uuid(), sa.ForeignKey("evaluation_runs.id")),
        sa.Column("promoted_revision_id", sa.Uuid(), sa.ForeignKey("target_revisions.id")),
        created_at(),
    )
    op.create_index("ix_optimization_studies_project_id", "optimization_studies", ["project_id"])
    op.create_index(
        "ix_optimization_studies_held_out_version_id",
        "optimization_studies",
        ["held_out_version_id"],
    )
    op.create_table(
        "refinement_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("suite_id", sa.Uuid(), sa.ForeignKey("calibration_suites.id")),
        sa.Column("study_id", sa.Uuid(), sa.ForeignKey("optimization_studies.id")),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("manifest", postgresql.JSONB(), nullable=False),
        sa.Column("results", postgresql.JSONB(), nullable=False),
        sa.Column("error", postgresql.JSONB()),
        sa.Column("metrics", postgresql.JSONB()),
        created_at(),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "(suite_id IS NULL) <> (study_id IS NULL)", name="ck_refinement_job_parent"
        ),
    )
    op.create_index("ix_refinement_jobs_queue", "refinement_jobs", ["status", "created_at"])
    op.create_index("ix_refinement_jobs_suite_id", "refinement_jobs", ["suite_id"])
    op.create_index("ix_refinement_jobs_study_id", "refinement_jobs", ["study_id"])
    op.create_table(
        "prompt_candidates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("study_id", sa.Uuid(), sa.ForeignKey("optimization_studies.id"), nullable=False),
        sa.Column("generation_id", sa.Uuid(), sa.ForeignKey("refinement_jobs.id"), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("source_case_ids", postgresql.JSONB(), nullable=False),
        sa.Column("development_run_id", sa.Uuid(), sa.ForeignKey("evaluation_runs.id")),
        created_at(),
    )
    op.create_index("ix_prompt_candidates_study_id", "prompt_candidates", ["study_id"])


def downgrade() -> None:
    for table in (
        "prompt_candidates",
        "refinement_jobs",
        "optimization_studies",
        "calibration_suites",
    ):
        op.drop_table(table)
    op.drop_column("target_revisions", "constraints")
    op.drop_column("target_revisions", "system_prompt")
