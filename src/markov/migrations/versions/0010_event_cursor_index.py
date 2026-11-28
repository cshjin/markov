"""Index authorization-scoped event snapshots for resumable readers."""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_events_workspace_cursor", "events", ["workspace_id", "created_at", "id"])


def downgrade() -> None:
    op.drop_index("ix_events_workspace_cursor", table_name="events")
