"""Agent card fields, message attachments, and a monotonic event cursor.

Revision ID: 0013
Revises: 0012
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("agents", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("tagline", sa.String(length=140), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("capabilities", sa.JSON(), nullable=False, server_default=sa.text("'[]'"))
        )
    with op.batch_alter_table("messages", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("attachment_ids", sa.JSON(), nullable=False, server_default=sa.text("'[]'"))
        )
    with op.batch_alter_table("events", schema=None) as batch_op:
        batch_op.add_column(sa.Column("seq", sa.Integer(), nullable=True))
    # Backfill a stable order for existing rows before making seq mandatory.
    bind = op.get_bind()
    rows = bind.execute(sa.text("select id from events order by created_at, id")).fetchall()
    for index, row in enumerate(rows, start=1):
        bind.execute(
            sa.text("update events set seq = :seq where id = :id"), {"seq": index, "id": row[0]}
        )
    with op.batch_alter_table("events", schema=None) as batch_op:
        batch_op.alter_column("seq", existing_type=sa.Integer(), nullable=False)
        batch_op.create_index("ix_events_seq", ["seq"], unique=True)
    op.create_table(
        "event_seq",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("value", sa.Integer(), nullable=False),
    )
    bind.execute(
        sa.text("insert into event_seq (id, value) values (1, :value)"), {"value": len(rows)}
    )
    op.create_table(
        "message_attachments",
        sa.Column("workspace_id", sa.String(length=32), nullable=False),
        sa.Column("message_id", sa.String(length=32), nullable=True),
        sa.Column("uploader_id", sa.String(length=32), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=120), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("bound_at", sa.Float(), nullable=True),
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("project_id", sa.String(length=32), nullable=False),
        sa.Column("tenant_id", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.ForeignKeyConstraint(["message_id"], ["messages.id"]),
        sa.ForeignKeyConstraint(["uploader_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["tenant_id"], ["teams.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("message_attachments", schema=None) as batch_op:
        batch_op.create_index("ix_message_attachments_created_at", ["created_at"], unique=False)
        batch_op.create_index("ix_message_attachments_workspace_id", ["workspace_id"], unique=False)
        batch_op.create_index("ix_message_attachments_uploader_id", ["uploader_id"], unique=False)
        batch_op.create_index("ix_message_attachments_tenant_id", ["tenant_id"], unique=False)
        batch_op.create_index("ix_message_attachments_project_id", ["project_id"], unique=False)
        batch_op.create_index("ix_message_attachments_message", ["message_id"], unique=False)


def downgrade() -> None:
    op.drop_table("message_attachments")
    op.drop_table("event_seq")
    with op.batch_alter_table("events", schema=None) as batch_op:
        batch_op.drop_index("ix_events_seq")
        batch_op.drop_column("seq")
    with op.batch_alter_table("messages", schema=None) as batch_op:
        batch_op.drop_column("attachment_ids")
    with op.batch_alter_table("agents", schema=None) as batch_op:
        batch_op.drop_column("capabilities")
        batch_op.drop_column("tagline")
