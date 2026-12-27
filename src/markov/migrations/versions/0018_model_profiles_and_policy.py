"""Per-agent hosted model profile binding and owner_only acceptance policy.

Revision ID: 0018
Revises: 0017
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("agents", schema=None) as batch_op:
        batch_op.add_column(sa.Column("model_profile", sa.String(length=64), nullable=True))


def downgrade() -> None:
    # Pre-0018 code only checks policy == "manual" for approval; tighten owner_only
    # back to manual on rollback so teammates never gain auto-acceptance on downgrade.
    op.execute(sa.text("UPDATE agents SET policy = 'manual' WHERE policy = 'owner_only'"))
    with op.batch_alter_table("agents", schema=None) as batch_op:
        batch_op.drop_column("model_profile")
