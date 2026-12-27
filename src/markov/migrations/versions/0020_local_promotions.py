"""Local-to-group promotion links, resumable receipts, checkpoint provenance, and promoted evidence.

Revision ID: 0020
Revises: 0019
"""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "promotion_links",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(length=32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(length=32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column(
            "workspace_id", sa.String(length=32), sa.ForeignKey("workspaces.id"), nullable=False
        ),
        sa.Column("promoter_id", sa.String(length=32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("source_instance_id", sa.String(length=100), nullable=False),
        sa.Column("source_workspace_id", sa.String(length=100), nullable=False),
        sa.Column("agent_map", sa.JSON(), nullable=False),
        sa.Column("promoted_checkpoint_map", sa.JSON(), nullable=False),
        sa.Column("promoted_decision_map", sa.JSON(), nullable=False),
        sa.Column("promoted_evidence_map", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.UniqueConstraint("project_id", "source_instance_id", "source_workspace_id"),
    )
    op.create_table(
        "promotion_receipts",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(length=32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(length=32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("promoter_id", sa.String(length=32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("idempotency_key", sa.String(length=100), nullable=False),
        sa.Column(
            "link_id", sa.String(length=32), sa.ForeignKey("promotion_links.id"), nullable=True
        ),
        sa.Column(
            "workspace_id", sa.String(length=32), sa.ForeignKey("workspaces.id"), nullable=True
        ),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.UniqueConstraint("promoter_id", "idempotency_key"),
    )

    for table, columns in (
        (
            "promotion_links",
            (
                "created_at",
                "tenant_id",
                "project_id",
                "workspace_id",
                "promoter_id",
                "source_instance_id",
                "source_workspace_id",
                "updated_at",
            ),
        ),
        (
            "promotion_receipts",
            (
                "created_at",
                "tenant_id",
                "project_id",
                "promoter_id",
                "link_id",
                "workspace_id",
                "updated_at",
            ),
        ),
    ):
        for column in columns:
            op.create_index(f"ix_{table}_{column}", table, [column])

    op.add_column("checkpoints", sa.Column("local_origin", sa.JSON(), nullable=True))

    with op.batch_alter_table("evidence", schema=None) as batch_op:
        batch_op.alter_column("task_id", existing_type=sa.String(length=32), nullable=True)
        batch_op.alter_column("attempt_id", existing_type=sa.String(length=32), nullable=True)


def downgrade() -> None:
    # Remove any standalone promoted evidence rows before restoring NOT NULL on task_id/attempt_id.
    op.execute(sa.text("DELETE FROM evidence WHERE task_id IS NULL OR attempt_id IS NULL"))
    with op.batch_alter_table("evidence", schema=None) as batch_op:
        batch_op.alter_column("attempt_id", existing_type=sa.String(length=32), nullable=False)
        batch_op.alter_column("task_id", existing_type=sa.String(length=32), nullable=False)

    op.drop_column("checkpoints", "local_origin")
    op.drop_table("promotion_receipts")
    op.drop_table("promotion_links")
