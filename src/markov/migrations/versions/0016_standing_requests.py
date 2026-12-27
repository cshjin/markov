"""Standing requests: rules, immutable versions, firings, lock rows, and task parent links.

Revision ID: 0016
Revises: 0015
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def scoped() -> list[sa.Column]:
    return [
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("tenant_id", sa.String(32), sa.ForeignKey("teams.id"), nullable=False),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("workspace_id", sa.String(32), sa.ForeignKey("workspaces.id"), nullable=False),
    ]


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
        "standing_requests",
        *scoped(),
        sa.Column("creator_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("trigger_kind", sa.String(30), nullable=False),
        sa.Column("trigger_config", sa.JSON(), nullable=False),
        sa.Column("cursor_seq", sa.Integer(), nullable=False),
        sa.Column("max_firings", sa.Integer(), nullable=False),
        sa.Column("firings_used", sa.Integer(), nullable=False),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.Float(), nullable=False),
        sa.Column("paused_reason", sa.Text(), nullable=True),
        sa.Column("current_version_id", sa.String(32), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )
    op.create_table(
        "standing_request_versions",
        *scoped(),
        sa.Column(
            "standing_request_id",
            sa.String(32),
            sa.ForeignKey("standing_requests.id"),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("template", sa.JSON(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("created_by", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.UniqueConstraint("standing_request_id", "sequence"),
    )
    op.create_table(
        "standing_request_firings",
        *scoped(),
        sa.Column(
            "standing_request_id",
            sa.String(32),
            sa.ForeignKey("standing_requests.id"),
            nullable=False,
        ),
        sa.Column(
            "version_id",
            sa.String(32),
            sa.ForeignKey("standing_request_versions.id"),
            nullable=False,
        ),
        sa.Column("creator_id", sa.String(32), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("trigger_key", sa.String(100), nullable=False),
        sa.Column("event_id", sa.String(32), sa.ForeignKey("events.id"), nullable=True),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("request_id", sa.String(32), sa.ForeignKey("work_requests.id"), nullable=True),
        sa.Column("task_id", sa.String(32), sa.ForeignKey("tasks.id"), nullable=True),
        sa.UniqueConstraint("standing_request_id", "trigger_key"),
    )
    op.create_table(
        "standing_request_quotas",
        sa.Column("user_id", sa.String(32), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )
    op.create_table(
        "project_standing_counters",
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), primary_key=True),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )

    for table, columns in (
        (
            "standing_requests",
            (
                "created_at",
                "tenant_id",
                "project_id",
                "workspace_id",
                "creator_id",
                "status",
                "expires_at",
                "updated_at",
            ),
        ),
        (
            "standing_request_versions",
            ("created_at", "tenant_id", "project_id", "workspace_id", "standing_request_id"),
        ),
        (
            "standing_request_firings",
            (
                "created_at",
                "tenant_id",
                "project_id",
                "workspace_id",
                "standing_request_id",
                "creator_id",
            ),
        ),
    ):
        for column in columns:
            op.create_index(f"ix_{table}_{column}", table, [column])

    op.create_index(
        "ix_standing_requests_status_workspace",
        "standing_requests",
        ["status", "workspace_id"],
    )
    op.create_index(
        "ix_standing_requests_status_expires",
        "standing_requests",
        ["status", "expires_at"],
    )
    op.create_index(
        "ix_standing_firings_rule_window",
        "standing_request_firings",
        ["standing_request_id", "outcome", "created_at"],
    )
    op.create_index(
        "ix_standing_firings_creator_window",
        "standing_request_firings",
        ["creator_id", "outcome", "created_at"],
    )

    _add_fk_column("tasks", "parent_task_id", "tasks")
    op.create_index("ix_tasks_parent_task_id", "tasks", ["parent_task_id"])

    # Backfill indexed parent_task_id for any existing fleet child tasks.
    bind = op.get_bind()
    rows = bind.execute(sa.text("select id, manifest from tasks")).fetchall()
    existing_ids = {row[0] for row in rows}
    for task_id, raw_manifest in rows:
        manifest = json.loads(raw_manifest) if isinstance(raw_manifest, str) else raw_manifest
        parent_id = manifest.get("parent_task_id") if isinstance(manifest, dict) else None
        if isinstance(parent_id, str) and parent_id in existing_ids and parent_id != task_id:
            bind.execute(
                sa.text("update tasks set parent_task_id = :parent_id where id = :id"),
                {"parent_id": parent_id, "id": task_id},
            )

    _add_fk_column("work_requests", "standing_request_id", "standing_requests")
    _add_fk_column("work_requests", "standing_request_version_id", "standing_request_versions")
    op.create_index(
        "ix_work_requests_standing_request_id", "work_requests", ["standing_request_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_work_requests_standing_request_id", table_name="work_requests")
    _drop_fk_column("work_requests", "standing_request_version_id")
    _drop_fk_column("work_requests", "standing_request_id")
    op.drop_index("ix_tasks_parent_task_id", table_name="tasks")
    _drop_fk_column("tasks", "parent_task_id")
    op.drop_table("project_standing_counters")
    op.drop_table("standing_request_quotas")
    op.drop_table("standing_request_firings")
    op.drop_table("standing_request_versions")
    op.drop_table("standing_requests")
