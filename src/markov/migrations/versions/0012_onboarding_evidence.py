"""Record credentials issued through device login, and index tasks by requester.

Credentials issued before this revision are backfilled when an approved device code
of the same person carries the same name, which is how device login named them.
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # In place on SQLite as well: rebuilding a referenced table is not an option.
    op.add_column(
        "credentials",
        sa.Column("device_login", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    credentials = sa.table(
        "credentials",
        sa.column("user_id", sa.String),
        sa.column("kind", sa.String),
        sa.column("name", sa.String),
        sa.column("device_login", sa.Boolean),
    )
    codes = sa.table(
        "device_codes",
        sa.column("user_id", sa.String),
        sa.column("name", sa.String),
        sa.column("consumed", sa.Boolean),
    )
    op.execute(
        credentials.update()
        .where(
            credentials.c.kind == "api",
            sa.exists().where(
                codes.c.user_id == credentials.c.user_id,
                codes.c.name == credentials.c.name,
                codes.c.consumed.is_(True),
            ),
        )
        .values(device_login=True)
    )
    op.create_index("ix_tasks_requester", "tasks", ["project_id", "requester_id"])


def downgrade() -> None:
    op.drop_index("ix_tasks_requester", table_name="tasks")
    op.drop_column("credentials", "device_login")
