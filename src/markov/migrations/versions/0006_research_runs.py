"""Separate scientific runs, attempts and result provenance from task execution."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "research_runs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("workspace_id", sa.String(32), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column(
            "spec_id", sa.String(32), sa.ForeignKey("research_publications.id"), nullable=False
        ),
        sa.Column("requester_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("title", sa.String(180), nullable=False),
        sa.Column("idempotency_key", sa.String(100), nullable=False),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("current_attempt_id", sa.String(32)),
        sa.Column("result_id", sa.String(32), sa.ForeignKey("research_publications.id")),
        sa.UniqueConstraint("requester_id", "idempotency_key"),
    )
    op.create_table(
        "run_attempts",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("workspace_id", sa.String(32), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("run_id", sa.String(32), sa.ForeignKey("research_runs.id"), nullable=False),
        sa.Column(
            "spec_id", sa.String(32), sa.ForeignKey("research_publications.id"), nullable=False
        ),
        sa.Column("runner_id", sa.String(32), sa.ForeignKey("runners.id")),
        sa.Column("pairing_id", sa.String(32), sa.ForeignKey("pairings.id")),
        sa.Column("epoch", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("origin", sa.String(30), nullable=False),
        sa.Column("execution_status", sa.String(30), nullable=False),
        sa.Column("collection_status", sa.String(30), nullable=False),
        sa.Column("parse_status", sa.String(30), nullable=False),
        sa.Column("validity_status", sa.String(30), nullable=False),
        sa.Column("review_status", sa.String(30), nullable=False),
        sa.Column("lease_expires_at", sa.Float()),
        sa.Column("finished_at", sa.Float()),
        sa.Column("result_id", sa.String(32), sa.ForeignKey("research_publications.id")),
        sa.Column("result_sha256", sa.String(64)),
        sa.UniqueConstraint("run_id", "epoch"),
    )
    for table in ("research_runs", "run_attempts"):
        for column in ("created_at", "tenant_id", "project_id", "workspace_id"):
            op.create_index(f"ix_{table}_{column}", table, [column])
    op.create_index("ix_research_runs_spec_id", "research_runs", ["spec_id"])
    op.create_index("ix_run_attempts_run_id", "run_attempts", ["run_id"])


def downgrade() -> None:
    op.drop_table("run_attempts")
    op.drop_table("research_runs")
