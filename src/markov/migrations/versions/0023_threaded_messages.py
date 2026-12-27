"""Threaded discussion messages: parent_message_id foreign key, request_id index, and cycle-safe backfill.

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


def _break_cycles() -> None:
    """Detect and deterministically break any multi-message cycles in backfilled parent links."""
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, parent_message_id FROM messages "
            "WHERE parent_message_id IS NOT NULL "
            "ORDER BY created_at ASC, id ASC"
        )
    ).fetchall()
    parent_by_id: dict[str, str | None] = {str(row[0]): str(row[1]) for row in rows}
    broken_ids: list[str] = []
    # 0 = unvisited, 1 = visiting (on current stack), 2 = verified acyclic
    state: dict[str, int] = {}
    for start_id in list(parent_by_id):
        if state.get(start_id) == 2:
            continue
        path: list[str] = []
        path_index: dict[str, int] = {}
        cursor: str | None = start_id
        while cursor is not None and cursor in parent_by_id:
            st = state.get(cursor, 0)
            if st == 2:
                break
            if st == 1:
                cycle_members = path[path_index[cursor] :]
                breaker = min(cycle_members)
                parent_by_id[breaker] = None
                broken_ids.append(breaker)
                break
            state[cursor] = 1
            path_index[cursor] = len(path)
            path.append(cursor)
            cursor = parent_by_id[cursor]
        for node_id in path:
            state[node_id] = 2
    for msg_id in broken_ids:
        bind.execute(
            sa.text("UPDATE messages SET parent_message_id = NULL WHERE id = :id"),
            {"id": msg_id},
        )


def upgrade() -> None:
    _add_fk_column("messages", "parent_message_id", "messages")
    op.create_index("ix_messages_parent_message_id", "messages", ["parent_message_id"])
    op.create_index("ix_messages_request_id", "messages", ["request_id"])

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
    _break_cycles()


def downgrade() -> None:
    # Preserve newly threaded parentage in legacy reply_to when reply_to is empty
    # so a 0023 -> 0022 -> 0023 round-trip retains thread links.
    op.execute(
        sa.text(
            "UPDATE messages SET reply_to = parent_message_id "
            "WHERE reply_to IS NULL AND parent_message_id IS NOT NULL"
        )
    )
    op.drop_index("ix_messages_request_id", table_name="messages")
    op.drop_index("ix_messages_parent_message_id", table_name="messages")
    _drop_fk_column("messages", "parent_message_id")
