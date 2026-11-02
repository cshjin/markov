"""Enforce single-fleet membership for installations already on the fleet revision.

Revision ID: 0003
Revises: cf757bf8f0d0
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "cf757bf8f0d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Fail on conflicting historical memberships rather than deleting user data.
    op.create_index("ix_fleet_members_single_agent", "fleet_members", ["agent_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_fleet_members_single_agent", table_name="fleet_members")
