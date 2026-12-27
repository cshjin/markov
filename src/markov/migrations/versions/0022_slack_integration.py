"""Slack app v1 integration: link codes, identities, channel bindings, deliveries, and thread links.

Revision ID: 0022
Revises: 0021
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "slack_link_codes",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("user_id", sa.String(length=32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("expires_at", sa.Float(), nullable=False),
        sa.Column("consumed_at", sa.Float(), nullable=True),
    )
    op.create_table(
        "slack_identities",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("user_id", sa.String(length=32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("slack_team_id", sa.String(length=64), nullable=False),
        sa.Column("slack_user_id", sa.String(length=64), nullable=False),
        sa.Column("slack_username", sa.String(length=128), nullable=False),
        sa.UniqueConstraint("slack_team_id", "slack_user_id"),
    )
    op.create_table(
        "slack_channel_bindings",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(length=32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(length=32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column(
            "workspace_id", sa.String(length=32), sa.ForeignKey("workspaces.id"), nullable=False
        ),
        sa.Column("slack_team_id", sa.String(length=64), nullable=False),
        sa.Column("slack_channel_id", sa.String(length=64), nullable=False),
        sa.Column("channel_name", sa.String(length=128), nullable=False),
        sa.Column(
            "rich_previews",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("created_by", sa.String(length=32), sa.ForeignKey("users.id"), nullable=False),
        sa.UniqueConstraint("slack_team_id", "slack_channel_id"),
    )
    op.create_table(
        "slack_deliveries",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("dedup_key", sa.String(length=160), nullable=False, unique=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("response_summary", sa.Text(), nullable=False),
    )
    op.create_table(
        "slack_thread_links",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(length=32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(length=32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column(
            "workspace_id", sa.String(length=32), sa.ForeignKey("workspaces.id"), nullable=False
        ),
        sa.Column(
            "request_id", sa.String(length=32), sa.ForeignKey("work_requests.id"), nullable=True
        ),
        sa.Column("task_id", sa.String(length=32), sa.ForeignKey("tasks.id"), nullable=True),
        sa.Column(
            "approval_id", sa.String(length=32), sa.ForeignKey("approvals.id"), nullable=True
        ),
        sa.Column("slack_team_id", sa.String(length=64), nullable=False),
        sa.Column("slack_channel_id", sa.String(length=64), nullable=False),
        sa.Column("slack_thread_ts", sa.String(length=64), nullable=False),
        sa.Column("last_notified_status", sa.String(length=32), nullable=True),
        sa.Column("claim_token", sa.String(length=32), nullable=True),
        sa.Column("claim_expires_at", sa.Float(), nullable=True),
    )

    for table, columns in (
        ("slack_link_codes", ("created_at", "user_id")),
        ("slack_identities", ("created_at", "user_id")),
        (
            "slack_channel_bindings",
            ("created_at", "tenant_id", "project_id", "workspace_id"),
        ),
        ("slack_deliveries", ("created_at",)),
        (
            "slack_thread_links",
            (
                "created_at",
                "tenant_id",
                "project_id",
                "workspace_id",
                "request_id",
                "task_id",
                "approval_id",
                "claim_expires_at",
            ),
        ),
    ):
        for column in columns:
            op.create_index(f"ix_{table}_{column}", table, [column])

    op.create_index(
        "ix_slack_thread_links_channel_thread",
        "slack_thread_links",
        ["slack_team_id", "slack_channel_id", "slack_thread_ts"],
    )


def downgrade() -> None:
    op.drop_table("slack_thread_links")
    op.drop_table("slack_deliveries")
    op.drop_table("slack_channel_bindings")
    op.drop_table("slack_identities")
    op.drop_table("slack_link_codes")
