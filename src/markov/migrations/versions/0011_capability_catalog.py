"""Versioned project capability descriptors; discovery is separate from execution."""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "capability_versions",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("author_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("key", sa.String(80), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("previous_id", sa.String(32), sa.ForeignKey("capability_versions.id")),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.UniqueConstraint("project_id", "key", "version"),
    )
    for column in ("created_at", "tenant_id", "project_id"):
        op.create_index(f"ix_capability_versions_{column}", "capability_versions", [column])


def downgrade() -> None:
    op.drop_table("capability_versions")
