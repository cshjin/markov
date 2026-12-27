"""Project skills: immutable versions and agent bindings.

Revision ID: 0014
Revises: 0013
"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def scoped() -> list[sa.Column]:
    return [
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "skills",
        *scoped(),
        sa.Column("owner_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("handle", sa.String(40), nullable=False),
        sa.Column("title", sa.String(180), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.UniqueConstraint("project_id", "handle"),
    )
    op.create_table(
        "skill_versions",
        *scoped(),
        sa.Column("skill_id", sa.String(32), sa.ForeignKey("skills.id"), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("author_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("supersedes_id", sa.String(32), sa.ForeignKey("skill_versions.id")),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("files", sa.JSON(), nullable=False),
        sa.Column("provenance", sa.JSON(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.UniqueConstraint("skill_id", "sequence"),
    )
    op.create_table(
        "agent_skills",
        *scoped(),
        sa.Column("agent_id", sa.String(32), sa.ForeignKey("agents.id"), nullable=False),
        sa.Column("skill_id", sa.String(32), sa.ForeignKey("skills.id"), nullable=False),
        sa.Column("version_id", sa.String(32), sa.ForeignKey("skill_versions.id")),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("bound_by", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.UniqueConstraint("agent_id", "skill_id"),
    )
    for table, columns in (
        ("skills", ("created_at", "tenant_id", "project_id", "owner_id")),
        ("skill_versions", ("created_at", "tenant_id", "project_id", "skill_id")),
        ("agent_skills", ("created_at", "tenant_id", "project_id", "agent_id", "skill_id")),
    ):
        for column in columns:
            op.create_index(f"ix_{table}_{column}", table, [column])


def downgrade() -> None:
    op.drop_table("agent_skills")
    op.drop_table("skill_versions")
    op.drop_table("skills")
