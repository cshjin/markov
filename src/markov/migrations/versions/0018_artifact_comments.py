"""Anchored artifact comments and work request source_comment_id provenance.

Revision ID: 0018
Revises: 0017
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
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
    op.create_table(
        "artifact_comments",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("workspace_id", sa.String(32), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("checkpoint_id", sa.String(32), sa.ForeignKey("checkpoints.id"), nullable=True),
        sa.Column(
            "artifact_id", sa.String(32), sa.ForeignKey("artifact_versions.id"), nullable=False
        ),
        sa.Column("author_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("line_start", sa.Integer(), nullable=True),
        sa.Column("line_end", sa.Integer(), nullable=True),
        sa.Column("quote", sa.String(500), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("resolved_by", sa.String(32), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("resolved_at", sa.Float(), nullable=True),
        sa.Column("idempotency_key", sa.String(100), nullable=True),
        sa.Column("payload_sha256", sa.String(64), nullable=True),
        sa.UniqueConstraint("author_id", "idempotency_key"),
    )
    for column in (
        "created_at",
        "tenant_id",
        "project_id",
        "workspace_id",
        "checkpoint_id",
        "artifact_id",
        "author_id",
    ):
        op.create_index(f"ix_artifact_comments_{column}", "artifact_comments", [column])
    op.create_index(
        "ix_artifact_comments_artifact_created",
        "artifact_comments",
        ["artifact_id", "created_at"],
    )

    _add_fk_column("work_requests", "source_comment_id", "artifact_comments")
    op.create_index("ix_work_requests_source_comment_id", "work_requests", ["source_comment_id"])


def downgrade() -> None:
    op.drop_index("ix_work_requests_source_comment_id", table_name="work_requests")
    _drop_fk_column("work_requests", "source_comment_id")
    op.drop_table("artifact_comments")
