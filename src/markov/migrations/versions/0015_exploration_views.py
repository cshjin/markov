"""Exploration brief: each person's last-viewed marker per exploration.

Revision ID: 0015
Revises: 0014
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "exploration_views",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("workspace_id", sa.String(32), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("user_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("viewed_at", sa.Float(), nullable=False),
        sa.UniqueConstraint("workspace_id", "user_id"),
    )
    for column in ("created_at", "tenant_id", "project_id", "workspace_id", "user_id"):
        op.create_index(f"ix_exploration_views_{column}", "exploration_views", [column])


def downgrade() -> None:
    op.drop_table("exploration_views")
