"""Agent boundary settings, approval context-sharing fields, and live session bridges.

Revision ID: 0023
Revises: 0022
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("agents", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("boundaries", sa.JSON(), nullable=False, server_default=sa.text("'{}'"))
        )

    with op.batch_alter_table("approvals", schema=None) as batch_op:
        batch_op.add_column(sa.Column("context_sharing", sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column("approved_context_excerpt", sa.Text(), nullable=True))

    op.create_table(
        "session_bridges",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(length=32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(length=32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("agent_id", sa.String(length=32), sa.ForeignKey("agents.id"), nullable=False),
        sa.Column("runner_id", sa.String(length=32), sa.ForeignKey("runners.id"), nullable=True),
        sa.Column("owner_id", sa.String(length=32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("runtime_kind", sa.String(length=20), nullable=False),
        sa.Column("session_ref", sa.String(length=160), nullable=False),
        sa.Column("session_title", sa.String(length=200), nullable=False),
        sa.Column(
            "workspace_id", sa.String(length=32), sa.ForeignKey("workspaces.id"), nullable=True
        ),
        sa.Column("context_sharing_default", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("last_seen", sa.Float(), nullable=False),
    )

    for column in (
        "created_at",
        "tenant_id",
        "project_id",
        "agent_id",
        "runner_id",
        "owner_id",
        "workspace_id",
        "status",
    ):
        op.create_index(f"ix_session_bridges_{column}", "session_bridges", [column])

    op.create_index(
        "ix_session_bridges_agent_status",
        "session_bridges",
        ["agent_id", "status"],
    )


def downgrade() -> None:
    op.drop_table("session_bridges")

    with op.batch_alter_table("approvals", schema=None) as batch_op:
        batch_op.drop_column("approved_context_excerpt")
        batch_op.drop_column("context_sharing")

    with op.batch_alter_table("agents", schema=None) as batch_op:
        batch_op.drop_column("boundaries")
