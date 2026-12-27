"""Threaded discussion messages: parent_message_id foreign key and index.

Revision ID: 0023
Revises: 0022
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def _add_fk_column(table: str, column: str, target_table: str) -> None:
    if op.get_bind().dialect.name == "sqlite":
        # Adding a nullable REFERENCES column is supported in-place; batch reconstruction
        # would drop tables referenced by live collaboration records.
        op.execute(
            sa.text(
                f"ALTER TABLE {table} ADD COLUMN {column} VARCHAR(32) "
                f"CONSTRAINT fk_{table}_{column} REFERENCES {target_table}(id)"
            )
        )
    else:
        op.add_column(table, sa.Column(column, sa.String(32), nullable=True))
        op.create_foreign_key(f"fk_{table}_{column}", table, target_table, [column], ["id"])


def _drop_fk_column(table: str, column: str) -> None:
    if op.get_bind().dialect.name != "sqlite":
        op.drop_constraint(f"fk_{table}_{column}", table, type_="foreignkey")
    op.drop_column(table, column)


def upgrade() -> None:
    _add_fk_column("messages", "parent_message_id", "messages")
    op.create_index("ix_messages_parent_message_id", "messages", ["parent_message_id"])

    # Backfill parent_message_id from legacy reply_to when the referenced parent
    # belongs to the exact same (tenant_id, project_id, workspace_id) and is not self.
    op.execute(
        sa.text(
            "UPDATE messages SET parent_message_id = reply_to "
            "WHERE reply_to IS NOT NULL AND parent_message_id IS NULL AND reply_to <> id "
            "AND EXISTS ("
            "  SELECT 1 FROM messages AS parent "
            "  WHERE parent.id = messages.reply_to "
            "    AND parent.tenant_id = messages.tenant_id "
            "    AND parent.project_id = messages.project_id "
            "    AND parent.workspace_id = messages.workspace_id"
            ")"
        )
    )


def downgrade() -> None:
    op.drop_index("ix_messages_parent_message_id", table_name="messages")
    _drop_fk_column("messages", "parent_message_id")
