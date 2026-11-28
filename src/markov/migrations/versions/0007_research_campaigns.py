"""Atomic campaign approval and unit-separated reservations."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "campaigns",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("workspace_id", sa.String(32), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("requester_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("owner_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("pairing_id", sa.String(32), sa.ForeignKey("pairings.id"), nullable=False),
        sa.Column("title", sa.String(180), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("approved_by", sa.String(32), sa.ForeignKey("users.id")),
        sa.Column("approved_at", sa.Float()),
        sa.Column("expires_at", sa.Float(), nullable=False),
    )
    op.create_table(
        "budget_reservations",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("workspace_id", sa.String(32), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("campaign_id", sa.String(32), sa.ForeignKey("campaigns.id"), nullable=False),
        sa.Column(
            "run_id", sa.String(32), sa.ForeignKey("research_runs.id"), nullable=False, unique=True
        ),
        sa.Column("estimates", sa.JSON(), nullable=False),
        sa.Column("actual", sa.JSON()),
        sa.Column("status", sa.String(20), nullable=False),
    )
    for table in ("campaigns", "budget_reservations"):
        for column in ("created_at", "tenant_id", "project_id", "workspace_id"):
            op.create_index(f"ix_{table}_{column}", table, [column])
    op.create_index("ix_campaigns_pairing_id", "campaigns", ["pairing_id"])
    op.create_index("ix_budget_reservations_campaign_id", "budget_reservations", ["campaign_id"])


def downgrade() -> None:
    op.drop_table("budget_reservations")
    op.drop_table("campaigns")
