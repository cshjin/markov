"""Explicit facility profiles and durable submission/monitoring operations."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "runners", sa.Column("facility_profiles", sa.JSON(), nullable=False, server_default="[]")
    )
    op.create_table(
        "facility_jobs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("workspace_id", sa.String(32), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("campaign_id", sa.String(32), sa.ForeignKey("campaigns.id"), nullable=False),
        sa.Column("run_id", sa.String(32), sa.ForeignKey("research_runs.id"), nullable=False),
        sa.Column(
            "attempt_id",
            sa.String(32),
            sa.ForeignKey("run_attempts.id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("runner_id", sa.String(32), sa.ForeignKey("runners.id"), nullable=False),
        sa.Column("owner_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("operation_id", sa.String(32), nullable=False, unique=True),
        sa.Column("facility", sa.String(100), nullable=False),
        sa.Column("cluster", sa.String(100), nullable=False),
        sa.Column("account", sa.String(100), nullable=False),
        sa.Column("scheduler_id", sa.String(100)),
        sa.Column("submission_period", sa.String(20), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("raw_state", sa.String(100), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("submitted_at", sa.Float()),
        sa.Column("observed_at", sa.Float()),
        sa.Column("cancel_requested_at", sa.Float()),
        sa.Column("cancel_sent_at", sa.Float()),
        sa.Column("collection_status", sa.String(30), nullable=False),
        sa.Column("usage", sa.JSON(), nullable=False),
        sa.Column("monitoring_error", sa.Text()),
        sa.UniqueConstraint("facility", "cluster", "account", "scheduler_id", "submission_period"),
    )
    for column in (
        "created_at",
        "tenant_id",
        "project_id",
        "workspace_id",
        "campaign_id",
        "run_id",
        "runner_id",
    ):
        op.create_index(f"ix_facility_jobs_{column}", "facility_jobs", [column])


def downgrade() -> None:
    op.drop_table("facility_jobs")
    # Native DROP COLUMN avoids rebuilding a parent table referenced by credentials.
    op.drop_column("runners", "facility_profiles")
