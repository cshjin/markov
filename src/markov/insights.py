"""Authorized workbench insights: grouped inbox digest, per-agent audit, and project outcomes.

Every exploration-scoped record is filtered strictly through `policy.py` (`project_access`,
`agent_access`, `workspace_access`, `visible_projects`, `active_project_member_ids`). Restricted
explorations the caller cannot open contribute neither entries nor counters, and global
`Event.seq` values are kept internal behind opaque authorized cursors. Runner credentials
are never queried or included.
"""

import base64
import json
import math
import re
import statistics
import time
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import ColumnElement, func, or_, select, true
from sqlalchemy.orm import Session

from markov.config import Settings
from markov.errors import Problem, not_found
from markov.models import (
    Agent,
    Approval,
    Attempt,
    Campaign,
    Event,
    Evidence,
    InboxItem,
    Membership,
    Project,
    ProjectMember,
    Runner,
    StandingRequestFiring,
    Task,
    Workspace,
)
from markov.policy import (
    active_project_member_ids,
    agent_access,
    project_access,
    visible_projects,
    workspace_access,
)
from markov.snapshots import redact_secrets
from markov.tasks import TERMINAL
from markov.views import record

DIGEST_BUCKETS = ("needs_approval", "needs_decision", "awaiting_review", "fyi")

FAILURE_CLASSES = (
    "model_budget",
    "model_error",
    "incomplete_ledger",
    "acp_policy_violation",
    "acp_unsafe_inputs",
    "acp_inputs_too_large",
    "acp_auth_required",
    "lease_reconciled",
    "cancelled",
    "validation_failed",
    "other",
)

# SQLite's default SQLITE_MAX_VARIABLE_NUMBER is 999. Keep any single IN/NOT IN list
# strictly bounded and never repeat workspace lists across subqueries.
_MAX_IN_BIND = 400
_MAX_WS_SQL_BIND = 200
_MAX_SAFE_INT = 2**53
_MAX_SAFE_COST_USD = Decimal("1000000000000")  # $1e12 ceiling keeps Decimal & JS math exact
_HEX_ID = re.compile(r"^[0-9a-f]{32}$")

# Keys allowed in sanitized audit timeline `details`. Secret/credential/instruction keys
# are never exposed in audit entries.
_SAFE_AUDIT_DETAIL_KEYS = frozenset(
    {
        "agent_id",
        "approval_id",
        "artifact_id",
        "attempt_id",
        "boundaries",
        "bridge_id",
        "changed",
        "checkpoint_id",
        "context_sharing",
        "drift_at_publication",
        "drift_at_review",
        "drift_at_stop",
        "epoch",
        "evidence_id",
        "firing_id",
        "fleet_id",
        "manifest_sha256",
        "message_id",
        "missing_objection_ids",
        "model_profile",
        "note",
        "notice",
        "objection_id",
        "outcome",
        "parent_task_id",
        "paused",
        "paused_agents",
        "policy",
        "profile",
        "project_id",
        "raised_objections",
        "reason",
        "request_id",
        "review_status",
        "revoked_runners",
        "runner_id",
        "runtime_kind",
        "severity",
        "skill_ids",
        "source_task_id",
        "standing_request_id",
        "standing_request_version_id",
        "status",
        "task_id",
        "task_version",
    }
)

_SENSITIVE_KEY_FRAGMENTS = (
    "token",
    "secret",
    "password",
    "credential",
    "authorization",
    "cookie",
    "private",
    "api_key",
    "apikey",
    "instructions",
    "env",
)


_SAFE_NESTED_METRIC_KEYS = frozenset({"max_output_tokens", "input_tokens", "output_tokens"})


@dataclass(frozen=True)
class _TaskRow:
    id: str
    workspace_id: str
    agent_id: str
    status: str
    review_status: str
    error: str | None
    finished_at: float | None
    validation_status: str | None


def _chunks(items: Sequence[str], size: int = _MAX_IN_BIND) -> list[list[str]]:
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


def _encode_cursor(event_id: str) -> str:
    payload = json.dumps({"v": 1, "id": event_id}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> str:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, TypeError) as exc:
        raise Problem(422, "INVALID_CURSOR", "The audit pagination cursor is invalid.") from exc
    if (
        not isinstance(parsed, dict)
        or parsed.get("v") != 1
        or not isinstance(parsed.get("id"), str)
        or not _HEX_ID.fullmatch(parsed["id"])
    ):
        raise Problem(422, "INVALID_CURSOR", "The audit pagination cursor is invalid.")
    return parsed["id"]


def _project_workspace_partition(
    db: Session, user_id: str, project_id: str
) -> tuple[Project, dict[str, str], list[str]]:
    """Authorize project access once and partition workspaces into visible titles and hidden IDs."""
    project = project_access(db, user_id, project_id)
    visible_titles: dict[str, str] = {}
    hidden_ids: list[str] = []
    for row in db.execute(
        select(
            Workspace.id,
            Workspace.title,
            Workspace.visibility,
            Workspace.owner_id,
            Workspace.member_ids,
        ).where(Workspace.project_id == project.id)
    ):
        members = row.member_ids if isinstance(row.member_ids, list) else []
        if row.visibility == "project" or row.owner_id == user_id or user_id in members:
            visible_titles[row.id] = row.title
        else:
            hidden_ids.append(row.id)
    return project, visible_titles, hidden_ids


def _workspace_sql_filter(
    column: Any,
    visible_ids: Sequence[str],
    hidden_ids: Sequence[str],
    *,
    include_null: bool,
) -> ColumnElement[bool] | None:
    """Build a strictly bounded-parameter SQL filter for visible workspaces.

    Uses at most `_MAX_WS_SQL_BIND` (200) bind parameters so queries stay well under
    SQLite's 999-variable limit; callers always verify `workspace_id in visible_ws` in Python.
    Returns None when include_null is False and no workspaces are visible (callers short-circuit).
    """
    if not visible_ids:
        return column.is_(None) if include_null else None
    if not hidden_ids:
        return true() if include_null else column.is_not(None)
    if len(hidden_ids) <= _MAX_WS_SQL_BIND and len(hidden_ids) <= len(visible_ids):
        clause = column.not_in(hidden_ids)
        return or_(column.is_(None), clause) if include_null else (column.is_not(None) & clause)
    if len(visible_ids) <= _MAX_WS_SQL_BIND:
        clause = column.in_(visible_ids)
        return or_(column.is_(None), clause) if include_null else clause
    # >200 visible AND >200 hidden workspaces: emit 0 workspace bind params and filter via O(1) set.
    return true() if include_null else column.is_not(None)


def _sanitize_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 4:
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_secrets(value)[:500]
    if isinstance(value, list):
        return [_sanitize_value(item, depth=depth + 1) for item in value[:30]]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                continue
            low = k.casefold()
            if low not in _SAFE_NESTED_METRIC_KEYS and any(
                fragment in low for fragment in _SENSITIVE_KEY_FRAGMENTS
            ):
                continue
            cleaned[k] = _sanitize_value(v, depth=depth + 1)
        return cleaned
    return None


def _sanitize_audit_details(refs: dict[str, Any]) -> dict[str, Any]:
    details: dict[str, Any] = {}
    for key, value in refs.items():
        if key not in _SAFE_AUDIT_DETAIL_KEYS or value is None:
            continue
        details[key] = _sanitize_value(value)
    return details


def _task_counts(tasks: Sequence[Task | _TaskRow]) -> dict[str, int]:
    succeeded = 0
    accepted = 0
    changes_requested = 0
    awaiting_review = 0
    failed = 0
    cancelled = 0
    reconciling = 0
    active = 0
    for task in tasks:
        if task.status == "succeeded":
            succeeded += 1
            if task.review_status == "accepted":
                accepted += 1
            elif task.review_status == "changes_requested":
                changes_requested += 1
            else:
                awaiting_review += 1
        elif task.status == "failed":
            failed += 1
        elif task.status == "cancelled":
            cancelled += 1
        elif task.status == "reconciling":
            reconciling += 1
        else:
            active += 1
    return {
        "total": len(tasks),
        "succeeded": succeeded,
        "accepted": accepted,
        "changes_requested": changes_requested,
        "awaiting_review": awaiting_review,
        "failed": failed,
        "cancelled": cancelled,
        "reconciling": reconciling,
        "active": active,
    }


def _digest_bucket_payload(
    items: list[dict[str, Any]],
    *,
    selected: bool,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    total = len(items)
    if not selected:
        has_more = total > 0
        return {
            "count": total,
            "offset": 0,
            "items": [],
            "truncated": has_more,
            "has_more": has_more,
            "next_offset": 0 if has_more else None,
        }
    sliced = items[offset : offset + limit]
    has_more = (offset + len(sliced)) < total
    return {
        "count": total,
        "offset": offset,
        "items": sliced,
        "truncated": has_more,
        "has_more": has_more,
        "next_offset": (offset + len(sliced)) if has_more else None,
    }


def inbox_digest(
    db: Session,
    user_id: str,
    *,
    project_id: str | None = None,
    bucket: str | None = None,
    offset: int = 0,
    limit: int = 25,
) -> dict[str, Any]:
    """Grouped 'Today'-style digest of open/unresolved authorized inbox items."""
    if project_id is not None:
        _, visible_ws_titles, _ = _project_workspace_partition(db, user_id, project_id)
        visible_project_ids = {project_id}
    else:
        visible_project_ids = {p.id for p in visible_projects(db, user_id)}
        visible_ws_titles = {}
        if visible_project_ids:
            visible_projects_subq = (
                select(Project.id)
                .join(ProjectMember, ProjectMember.project_id == Project.id)
                .join(Membership, Membership.tenant_id == Project.tenant_id)
                .where(
                    ProjectMember.user_id == user_id,
                    ProjectMember.active.is_(True),
                    Membership.user_id == user_id,
                    Membership.active.is_(True),
                )
            )
            for row in db.execute(
                select(
                    Workspace.id,
                    Workspace.title,
                    Workspace.visibility,
                    Workspace.owner_id,
                    Workspace.member_ids,
                ).where(Workspace.project_id.in_(visible_projects_subq))
            ):
                members = row.member_ids if isinstance(row.member_ids, list) else []
                if row.visibility == "project" or row.owner_id == user_id or user_id in members:
                    visible_ws_titles[row.id] = row.title

    if not visible_project_ids:
        empty_bucket = _digest_bucket_payload([], selected=True, offset=offset, limit=limit)
        return {
            "needs_approval": dict(empty_bucket),
            "needs_decision": dict(empty_bucket),
            "awaiting_review": dict(empty_bucket),
            "fyi": dict(empty_bucket),
            "totals": {"open": 0, "actionable": 0, "unread": 0},
        }

    # SQL subquery keeps bind parameters O(1) regardless of how many agents a person owns.
    owned_agents_subq = select(Agent.id).where(Agent.owner_id == user_id)
    recipient_filter: Any = (
        (InboxItem.recipient_kind == "human") & (InboxItem.recipient_id == user_id)
    ) | ((InboxItem.recipient_kind == "agent") & (InboxItem.recipient_id.in_(owned_agents_subq)))
    query = select(InboxItem).where(InboxItem.resolved_at.is_(None), recipient_filter)
    if project_id is not None:
        query = query.where(InboxItem.project_id == project_id)

    authorized: list[InboxItem] = []
    for item in db.scalars(query.order_by(InboxItem.created_at.desc(), InboxItem.id.desc())):
        if item.project_id not in visible_project_ids:
            continue
        if item.workspace_id and item.workspace_id not in visible_ws_titles:
            continue
        authorized.append(item)

    result_task_ids = sorted(
        {
            str(item.refs["task_id"])
            for item in authorized
            if item.kind in {"result", "result_review"}
            and isinstance(item.refs, dict)
            and isinstance(item.refs.get("task_id"), str)
            and item.refs["task_id"]
        }
    )
    task_status_by_id: dict[str, tuple[str, str, str]] = {}
    if result_task_ids:
        for chunk in _chunks(result_task_ids):
            for task_row in db.execute(
                select(Task.id, Task.workspace_id, Task.status, Task.review_status).where(
                    Task.id.in_(chunk)
                )
            ):
                if task_row.workspace_id in visible_ws_titles:
                    task_status_by_id[task_row.id] = (
                        task_row.workspace_id,
                        task_row.status,
                        task_row.review_status,
                    )

    approval_ids = sorted(
        {
            str(item.refs["approval_id"])
            for item in authorized
            if item.kind == "approval"
            and isinstance(item.refs, dict)
            and isinstance(item.refs.get("approval_id"), str)
            and item.refs["approval_id"]
        }
    )
    approval_task_ids = sorted(
        {
            str(item.refs["task_id"])
            for item in authorized
            if item.kind == "approval"
            and isinstance(item.refs, dict)
            and isinstance(item.refs.get("task_id"), str)
            and item.refs["task_id"]
        }
    )
    campaign_ids = sorted(
        {
            str(item.refs["campaign_id"])
            for item in authorized
            if item.kind == "approval"
            and isinstance(item.refs, dict)
            and isinstance(item.refs.get("campaign_id"), str)
            and item.refs["campaign_id"]
        }
    )
    approval_by_id: dict[str, tuple[str, str, float]] = {}
    approval_by_task_id: dict[str, tuple[str, str, float]] = {}
    if approval_ids:
        for chunk in _chunks(approval_ids):
            for approval_row in db.execute(
                select(
                    Approval.id,
                    Approval.task_id,
                    Approval.workspace_id,
                    Approval.status,
                    Approval.expires_at,
                ).where(Approval.id.in_(chunk))
            ):
                if approval_row.workspace_id in visible_ws_titles:
                    approval_tuple = (
                        approval_row.workspace_id,
                        approval_row.status,
                        float(approval_row.expires_at),
                    )
                    approval_by_id[approval_row.id] = approval_tuple
                    approval_by_task_id[approval_row.task_id] = approval_tuple
    missing_approval_task_ids = [tid for tid in approval_task_ids if tid not in approval_by_task_id]
    if missing_approval_task_ids:
        for chunk in _chunks(missing_approval_task_ids):
            for approval_row in db.execute(
                select(
                    Approval.id,
                    Approval.task_id,
                    Approval.workspace_id,
                    Approval.status,
                    Approval.expires_at,
                ).where(Approval.task_id.in_(chunk))
            ):
                if approval_row.workspace_id in visible_ws_titles:
                    approval_tuple = (
                        approval_row.workspace_id,
                        approval_row.status,
                        float(approval_row.expires_at),
                    )
                    approval_by_id[approval_row.id] = approval_tuple
                    approval_by_task_id[approval_row.task_id] = approval_tuple
    campaign_by_id: dict[str, tuple[str, str, float]] = {}
    if campaign_ids:
        for chunk in _chunks(campaign_ids):
            for campaign_row in db.execute(
                select(
                    Campaign.id,
                    Campaign.workspace_id,
                    Campaign.status,
                    Campaign.expires_at,
                ).where(Campaign.id.in_(chunk))
            ):
                if campaign_row.workspace_id in visible_ws_titles:
                    campaign_by_id[campaign_row.id] = (
                        campaign_row.workspace_id,
                        campaign_row.status,
                        float(campaign_row.expires_at),
                    )

    now = time.time()
    grouped: dict[str, list[dict[str, Any]]] = {name: [] for name in DIGEST_BUCKETS}
    unread = 0
    for item in authorized:
        if item.read_at is None:
            unread += 1
        refs = item.refs if isinstance(item.refs, dict) else {}
        task_id = refs.get("task_id") if isinstance(refs.get("task_id"), str) else None
        task_info = task_status_by_id.get(task_id) if task_id else None
        if task_info is not None and item.workspace_id and task_info[0] != item.workspace_id:
            task_info = None

        if item.kind == "approval":
            approval_id = (
                refs.get("approval_id") if isinstance(refs.get("approval_id"), str) else None
            )
            approval_info = approval_by_id.get(approval_id) if approval_id else None
            if approval_info is None and task_id:
                approval_info = approval_by_task_id.get(task_id)
            if (
                approval_info is not None
                and item.workspace_id
                and approval_info[0] != item.workspace_id
            ):
                approval_info = None
            campaign_id = (
                refs.get("campaign_id") if isinstance(refs.get("campaign_id"), str) else None
            )
            campaign_info = campaign_by_id.get(campaign_id) if campaign_id else None
            if (
                campaign_info is not None
                and item.workspace_id
                and campaign_info[0] != item.workspace_id
            ):
                campaign_info = None
            if approval_info is not None:
                item_bucket = (
                    "needs_approval"
                    if approval_info[1] == "pending" and approval_info[2] > now
                    else "fyi"
                )
            elif campaign_info is not None:
                item_bucket = (
                    "needs_approval"
                    if campaign_info[1] == "proposed" and campaign_info[2] > now
                    else "fyi"
                )
            else:
                item_bucket = "needs_approval"
        elif item.kind in {"human_request", "blocked"}:
            item_bucket = "needs_decision"
        elif item.kind == "result_review":
            if task_info is not None and (
                task_info[1] != "succeeded" or task_info[2] != "unreviewed"
            ):
                item_bucket = "fyi"
            else:
                item_bucket = "awaiting_review"
        elif item.kind == "result":
            if (
                task_info is not None
                and task_info[1] == "succeeded"
                and task_info[2] == "unreviewed"
            ):
                item_bucket = "awaiting_review"
            else:
                item_bucket = "fyi"
        else:
            item_bucket = "fyi"

        grouped[item_bucket].append(
            {
                **record(item),
                "workspace_title": (
                    visible_ws_titles.get(item.workspace_id) if item.workspace_id else None
                ),
            }
        )

    actionable = (
        len(grouped["needs_approval"])
        + len(grouped["needs_decision"])
        + len(grouped["awaiting_review"])
    )
    return {
        name: _digest_bucket_payload(
            grouped[name],
            selected=(bucket is None or bucket == name),
            offset=offset,
            limit=limit,
        )
        for name in DIGEST_BUCKETS
    } | {
        "totals": {
            "open": len(authorized),
            "actionable": actionable,
            "unread": unread,
        },
    }


def _event_belongs_to_agent(
    *,
    agent_id: str,
    runner_ids: set[str],
    visible_task_ids: set[str],
    workspace_id: str | None,
    actor_kind: str,
    actor_id: str,
    kind: str,
    refs: dict[str, Any],
) -> bool:
    ev_task_id = refs.get("task_id") if isinstance(refs.get("task_id"), str) else None
    ev_source_task_id = (
        refs.get("source_task_id") if isinstance(refs.get("source_task_id"), str) else None
    )
    ev_runner_id = refs.get("runner_id") if isinstance(refs.get("runner_id"), str) else None
    ev_agent_id = refs.get("agent_id") if isinstance(refs.get("agent_id"), str) else None
    return (
        (actor_kind in {"agent", "system"} and actor_id == agent_id)
        or ev_agent_id == agent_id
        or (workspace_id is None and kind == "project.kill_switch_activated")
        or (ev_runner_id is not None and ev_runner_id in runner_ids)
        or (workspace_id is not None and ev_task_id is not None and ev_task_id in visible_task_ids)
        or (
            workspace_id is not None
            and kind == "task.continuation_skipped"
            and ev_source_task_id is not None
            and ev_source_task_id in visible_task_ids
        )
    )


def agent_audit(
    db: Session,
    user_id: str,
    agent_id: str,
    settings: Settings,
    *,
    limit: int = 50,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Authorized audit timeline for one agent identity, strictly filtered by workspace audience."""
    agent = agent_access(db, user_id, agent_id)
    _, visible_ws, hidden_ws_ids = _project_workspace_partition(db, user_id, agent.project_id)
    visible_ws_ids = list(visible_ws)

    now = time.time()
    runner_rows = list(
        db.execute(
            select(
                Runner.id,
                Runner.name,
                Runner.platform,
                Runner.adapter,
                Runner.status,
                Runner.last_seen,
            )
            .where(Runner.agent_id == agent.id)
            .order_by(Runner.created_at)
        )
    )
    runner_ids = {row.id for row in runner_rows}
    safe_runners = [
        {
            "id": row.id,
            "name": row.name,
            "platform": row.platform,
            "adapter": row.adapter,
            "status": row.status,
            "online": (
                row.status == "active" and (now - row.last_seen) <= settings.runner_offline_seconds
            ),
            "profile": "shared_only"
            if row.adapter in {"hosted", "openai", "opencode"}
            else "owner_managed",
            "last_seen": row.last_seen,
        }
        for row in runner_rows
    ]

    task_ws_filter = _workspace_sql_filter(
        Task.workspace_id, visible_ws_ids, hidden_ws_ids, include_null=False
    )
    visible_tasks: list[_TaskRow] = []
    if task_ws_filter is not None:
        for row in db.execute(
            select(
                Task.id,
                Task.workspace_id,
                Task.agent_id,
                Task.status,
                Task.review_status,
            ).where(
                Task.project_id == agent.project_id,
                Task.agent_id == agent.id,
                task_ws_filter,
            )
        ):
            if row.workspace_id in visible_ws:
                visible_tasks.append(
                    _TaskRow(
                        id=row.id,
                        workspace_id=row.workspace_id,
                        agent_id=row.agent_id,
                        status=row.status,
                        review_status=row.review_status,
                        error=None,
                        finished_at=None,
                        validation_status=None,
                    )
                )
    visible_task_ids = {t.id for t in visible_tasks}

    # Subqueries carry zero workspace bind parameters so combining them in SQL never
    # approaches SQLite's 999-variable ceiling; outer scope_filter + Python set enforce visibility.
    agent_task_subq = select(Task.id).where(
        Task.project_id == agent.project_id,
        Task.agent_id == agent.id,
    )
    agent_runner_subq = select(Runner.id).where(Runner.agent_id == agent.id)

    # Validate opaque pagination cursor strictly against current authorization & agent scope.
    anchor_seq: int | None = None
    if cursor is not None:
        anchor_id = _decode_cursor(cursor)
        anchor = db.execute(
            select(
                Event.id,
                Event.seq,
                Event.project_id,
                Event.workspace_id,
                Event.actor_kind,
                Event.actor_id,
                Event.kind,
                Event.refs,
            ).where(Event.id == anchor_id)
        ).one_or_none()
        if (
            anchor is None
            or anchor.seq <= 0
            or anchor.project_id != agent.project_id
            or (anchor.workspace_id is not None and anchor.workspace_id not in visible_ws)
            or not _event_belongs_to_agent(
                agent_id=agent.id,
                runner_ids=runner_ids,
                visible_task_ids=visible_task_ids,
                workspace_id=anchor.workspace_id,
                actor_kind=anchor.actor_kind,
                actor_id=anchor.actor_id,
                kind=anchor.kind,
                refs=anchor.refs if isinstance(anchor.refs, dict) else {},
            )
        ):
            raise Problem(
                422,
                "INVALID_CURSOR",
                "The audit pagination cursor is invalid or no longer authorized.",
            )
        anchor_seq = int(anchor.seq)

    event_ws_only = _workspace_sql_filter(
        Event.workspace_id, visible_ws_ids, hidden_ws_ids, include_null=False
    )
    # Count committed approval.requested events so re-requested expired approvals are counted.
    if event_ws_only is not None and visible_task_ids:
        approvals_requested = sum(
            1
            for ws_id in db.scalars(
                select(Event.workspace_id).where(
                    Event.project_id == agent.project_id,
                    Event.seq > 0,
                    Event.kind == "approval.requested",
                    event_ws_only,
                    or_(
                        (Event.actor_kind == "agent") & (Event.actor_id == agent.id),
                        Event.refs["task_id"].as_string().in_(agent_task_subq),
                    ),
                )
            )
            if ws_id in visible_ws
        )
    else:
        approvals_requested = 0

    firing_ws_filter = _workspace_sql_filter(
        StandingRequestFiring.workspace_id, visible_ws_ids, hidden_ws_ids, include_null=False
    )
    if firing_ws_filter is not None and visible_task_ids:
        standing_firings = sum(
            1
            for ws_id in db.scalars(
                select(StandingRequestFiring.workspace_id).where(
                    StandingRequestFiring.project_id == agent.project_id,
                    StandingRequestFiring.outcome == "fired",
                    firing_ws_filter,
                    StandingRequestFiring.task_id.in_(agent_task_subq),
                )
            )
            if ws_id in visible_ws
        )
    else:
        standing_firings = 0

    # Distinct visible explorations where this agent worked (as lead or peer seat).
    worked_ws_ids = {t.workspace_id for t in visible_tasks}
    if event_ws_only is not None:
        for ws_id in db.scalars(
            select(Event.workspace_id)
            .where(
                Event.project_id == agent.project_id,
                Event.seq > 0,
                event_ws_only,
                Event.actor_kind == "agent",
                Event.actor_id == agent.id,
            )
            .distinct()
        ):
            if ws_id and ws_id in visible_ws:
                worked_ws_ids.add(ws_id)

    scope_filter = _workspace_sql_filter(
        Event.workspace_id, visible_ws_ids, hidden_ws_ids, include_null=True
    )
    assert scope_filter is not None

    agent_match_clauses: list[ColumnElement[bool]] = [
        Event.actor_kind.in_(["agent", "system"]) & (Event.actor_id == agent.id),
        Event.refs["agent_id"].as_string() == agent.id,
        Event.workspace_id.is_(None) & (Event.kind == "project.kill_switch_activated"),
        Event.refs["runner_id"].as_string().in_(agent_runner_subq),
    ]
    if visible_task_ids:
        agent_match_clauses.extend(
            [
                Event.workspace_id.is_not(None)
                & Event.refs["task_id"].as_string().in_(agent_task_subq),
                Event.workspace_id.is_not(None)
                & (Event.kind == "task.continuation_skipped")
                & Event.refs["source_task_id"].as_string().in_(agent_task_subq),
            ]
        )
    agent_sql_filter = or_(*agent_match_clauses)

    matched: list[dict[str, Any]] = []
    scan_before = anchor_seq
    # One SQL query handles every normal project; loop only continues if >200 hidden & >200 visible
    # workspaces caused Python post-filtering to drop restricted rows.
    batch_size = limit + 1
    while len(matched) <= limit:
        batch_query = select(
            Event.id,
            Event.seq,
            Event.kind,
            Event.created_at,
            Event.summary,
            Event.workspace_id,
            Event.actor_kind,
            Event.actor_id,
            Event.refs,
        ).where(
            Event.project_id == agent.project_id,
            Event.seq > 0,
            scope_filter,
            agent_sql_filter,
        )
        if scan_before is not None:
            batch_query = batch_query.where(Event.seq < scan_before)
        batch = list(
            db.execute(
                batch_query.order_by(
                    Event.seq.desc(), Event.created_at.desc(), Event.id.desc()
                ).limit(batch_size)
            )
        )
        if not batch:
            break
        for ev in batch:
            if ev.workspace_id is not None and ev.workspace_id not in visible_ws:
                continue
            refs = ev.refs if isinstance(ev.refs, dict) else {}
            if not _event_belongs_to_agent(
                agent_id=agent.id,
                runner_ids=runner_ids,
                visible_task_ids=visible_task_ids,
                workspace_id=ev.workspace_id,
                actor_kind=ev.actor_kind,
                actor_id=ev.actor_id,
                kind=ev.kind,
                refs=refs,
            ):
                continue
            ev_task_id = refs.get("task_id") if isinstance(refs.get("task_id"), str) else None
            ev_runner_id = refs.get("runner_id") if isinstance(refs.get("runner_id"), str) else None
            matched.append(
                {
                    "id": ev.id,
                    "kind": ev.kind,
                    "at": ev.created_at,
                    "summary": redact_secrets(ev.summary),
                    "workspace_id": ev.workspace_id,
                    "workspace_title": (
                        visible_ws.get(ev.workspace_id) if ev.workspace_id is not None else None
                    ),
                    "task_id": ev_task_id if ev.workspace_id is not None else None,
                    "runner_id": ev_runner_id,
                    "actor_kind": ev.actor_kind,
                    "actor_id": ev.actor_id,
                    "details": _sanitize_audit_details(refs),
                }
            )
            if len(matched) > limit:
                break
        if len(batch) < batch_size:
            break
        scan_before = int(batch[-1].seq)
        batch_size = max(batch_size, 200)

    has_more = len(matched) > limit
    entries = matched[:limit]
    next_cursor = _encode_cursor(entries[-1]["id"]) if has_more and entries else None

    return {
        "agent": {
            "id": agent.id,
            "project_id": agent.project_id,
            "owner_id": agent.owner_id,
            "name": agent.name,
            "handle": agent.handle,
            "execution_mode": agent.execution_mode,
            "policy": agent.policy,
            "paused": agent.paused,
            "runners": safe_runners,
        },
        "summary": {
            "visible_explorations": len(worked_ws_ids),
            "tasks": _task_counts(visible_tasks),
            "runners": {
                "total": len(safe_runners),
                "active": sum(1 for r in safe_runners if r["status"] == "active"),
                "revoked": sum(1 for r in safe_runners if r["status"] == "revoked"),
                "online": sum(1 for r in safe_runners if r["online"]),
            },
            "approvals_requested": approvals_requested,
            "standing_firings": standing_firings,
        },
        "entries": entries,
        "has_more": has_more,
        "next_cursor": next_cursor,
    }


def classify_failure(
    task: Task | _TaskRow,
    *,
    reason: str | None = None,
    reconciled: bool = False,
    evidence_rows: Sequence[Evidence] | None = None,
    evidence_details: Sequence[dict[str, Any]] | None = None,
) -> str | None:
    """Deterministically classify a task into a canonical failure class, or None if clean."""
    if task.status == "succeeded":
        if isinstance(task, _TaskRow):
            val_status = task.validation_status
        else:
            result = task.result if isinstance(task.result, dict) else {}
            val_status = (
                result.get("validation_status")
                if isinstance(result.get("validation_status"), str)
                else None
            )
        if val_status == "failed":
            return "validation_failed"
        return None
    if task.status == "cancelled":
        return "lease_reconciled" if reconciled else "cancelled"
    if task.status != "failed":
        return None

    ev_reason: str | None = reason
    ev_error_code: str | None = None
    detail_items: list[dict[str, Any]] = list(evidence_details or [])
    for row in evidence_rows or []:
        if isinstance(row.details, dict):
            detail_items.append(row.details)
    for details in detail_items:
        if not ev_reason and isinstance(details.get("reason"), str):
            ev_reason = details["reason"]
        if not ev_error_code and isinstance(details.get("error_code"), str):
            ev_error_code = details["error_code"]

    if ev_reason == "incomplete_ledger" or ev_error_code == "INCOMPLETE_LEDGER":
        return "incomplete_ledger"
    if ev_reason in {
        "acp_policy_violation",
        "acp_unsafe_inputs",
        "acp_inputs_too_large",
        "acp_auth_required",
    }:
        return ev_reason
    if ev_reason == "validation_failed" or ev_error_code == "VALIDATION_FAILED":
        return "validation_failed"
    if ev_reason == "model_budget" or ev_error_code == "BUDGET_EXCEEDED":
        return "model_budget"
    if ev_reason == "model_error":
        return "model_error"
    if reconciled:
        return "lease_reconciled"

    err = (task.error or "").casefold()
    if any(
        needle in err
        for needle in (
            "exhausted the output budget",
            "context budget",
            "output budget",
            "token budget",
            "markov_model_max_tokens",
            "markov_context_max_chars",
            "maximum runtime was reached",
            "budget_exceeded",
        )
    ):
        return "model_budget"
    if any(
        needle in err
        for needle in (
            "incomplete_ledger",
            "no usable disposition",
            "usable disposition",
        )
    ):
        return "incomplete_ledger"
    if "acp policy violation" in err or "acp_policy_violation" in err:
        return "acp_policy_violation"
    if "unsafe acp inputs" in err or "acp_unsafe_inputs" in err:
        return "acp_unsafe_inputs"
    if "exceeded acp limit" in err or "acp_inputs_too_large" in err:
        return "acp_inputs_too_large"
    if "acp agent requires sign-in" in err or "acp_auth_required" in err:
        return "acp_auth_required"
    if any(
        needle in err
        for needle in (
            "model endpoint returned http",
            "model request timed out",
            "could not reach the configured model endpoint",
            "invalid openai-compatible response",
            "model returned no answer",
            "model error",
            "provider error",
            "rate limit",
        )
    ):
        return "model_error"
    return "other"


def _safe_nonneg_int(value: Any) -> int | None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0 or value > _MAX_SAFE_INT:
        return None
    return value


def _safe_nonneg_cost_decimal(value: Any) -> Decimal | None:
    """Parse a finite, non-negative cost within `_MAX_SAFE_COST_USD`, or None if invalid."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        as_float = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(as_float) or as_float < 0.0:
        return None
    try:
        dec = Decimal(str(as_float))
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec < Decimal("0") or dec > _MAX_SAFE_COST_USD:
        return None
    return dec


def _compute_usage(
    tasks: Sequence[Task | _TaskRow],
    evidence_by_task: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    evaluated = [t for t in tasks if t.status in {"succeeded", "failed"}]
    if not evaluated:
        return {
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
            "incomplete_usage": False,
            "unreported_tasks": 0,
        }

    total_in = 0
    total_out = 0
    total_cost = Decimal("0")
    any_in = False
    any_out = False
    any_cost = False
    unreported = 0
    overflowed = False

    for task in evaluated:
        rows = evidence_by_task.get(task.id, [])
        task_in: int | None = None
        task_out: int | None = None
        task_cost: Decimal | None = None
        task_invalid = False
        for details in rows:
            raw_in = details.get("input_tokens")
            raw_out = details.get("output_tokens")
            raw_cost = details.get("cost_usd")
            if raw_in is not None:
                parsed_in = _safe_nonneg_int(raw_in)
                if parsed_in is None:
                    task_invalid = True
                else:
                    task_in = (task_in or 0) + parsed_in
            if raw_out is not None:
                parsed_out = _safe_nonneg_int(raw_out)
                if parsed_out is None:
                    task_invalid = True
                else:
                    task_out = (task_out or 0) + parsed_out
            if raw_cost is not None:
                parsed_cost = _safe_nonneg_cost_decimal(raw_cost)
                if parsed_cost is None:
                    task_invalid = True
                else:
                    next_cost = (task_cost or Decimal("0")) + parsed_cost
                    if next_cost > _MAX_SAFE_COST_USD:
                        task_invalid = True
                        overflowed = True
                        task_cost = None
                    else:
                        task_cost = next_cost
        if task_in is not None:
            total_in += task_in
            any_in = True
        if task_out is not None:
            total_out += task_out
            any_out = True
        if task_cost is not None:
            next_total = total_cost + task_cost
            if next_total > _MAX_SAFE_COST_USD:
                overflowed = True
            else:
                total_cost = next_total
                any_cost = True
        if task_invalid or task_in is None or task_out is None or task_cost is None:
            unreported += 1

    incomplete = unreported > 0 or overflowed
    final_cost: float | None = None
    if any_cost and not overflowed and total_cost.is_finite() and total_cost <= _MAX_SAFE_COST_USD:
        candidate = float(total_cost)
        if incomplete and Decimal(str(candidate)) > total_cost:
            # Never overstate a lower-bound sum when JSON float formatting rounds upward.
            candidate = math.nextafter(candidate, 0.0)
        final_cost = candidate

    return {
        "input_tokens": total_in if any_in else None,
        "output_tokens": total_out if any_out else None,
        "cost_usd": final_cost,
        "incomplete_usage": incomplete,
        "unreported_tasks": unreported,
    }


def _aggregate_outcome_metrics(
    tasks: Sequence[Task | _TaskRow],
    *,
    attempts_by_task: dict[str, int],
    first_review_at: dict[str, float],
    failure_reasons: dict[str, str],
    reconciled_ids: set[str],
    evidence_by_task: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    counts = _task_counts(tasks)
    finished = [t for t in tasks if t.status in TERMINAL]
    attempts_per_task = (
        round(sum(attempts_by_task.get(t.id, 0) for t in finished) / len(finished), 2)
        if finished
        else None
    )

    decision_deltas: list[float] = []
    for task in tasks:
        if (
            task.status == "succeeded"
            and task.review_status in {"accepted", "changes_requested"}
            and task.finished_at is not None
            and task.id in first_review_at
        ):
            decision_deltas.append(max(0.0, first_review_at[task.id] - task.finished_at))
    median_ttd = round(statistics.median(decision_deltas), 2) if decision_deltas else None

    failure_classes = {name: 0 for name in FAILURE_CLASSES}
    for task in tasks:
        cls = classify_failure(
            task,
            reason=failure_reasons.get(task.id),
            reconciled=task.id in reconciled_ids,
            evidence_details=evidence_by_task.get(task.id),
        )
        if cls is not None:
            failure_classes[cls] += 1

    usage = _compute_usage(tasks, evidence_by_task)
    return {
        "tasks": counts,
        "attempts_per_task": attempts_per_task,
        "median_time_to_decision_seconds": median_ttd,
        "failure_classes": failure_classes,
        "usage": usage,
    }


def project_outcomes(
    db: Session,
    user_id: str,
    project_id: str,
    *,
    days: int = 30,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Per-project outcomes ledger (outcomes before volume), strictly over visible explorations."""
    if workspace_id is not None:
        project = project_access(db, user_id, project_id)
        workspace = workspace_access(db, user_id, workspace_id)
        if (workspace.project_id, workspace.tenant_id) != (project.id, project.tenant_id):
            raise not_found()
        visible_ws = {workspace.id: workspace.title}
        hidden_ws_ids: list[str] = []
        ws_filter: ColumnElement[bool] | None = Task.workspace_id == workspace.id
    else:
        project, visible_ws, hidden_ws_ids = _project_workspace_partition(db, user_id, project_id)
        ws_filter = _workspace_sql_filter(
            Task.workspace_id, list(visible_ws), hidden_ws_ids, include_null=False
        )

    cutoff = time.time() - days * 86400

    # Shared policy helper guarantees exact 1:1 parity between `can_audit` and `agent_access`.
    auditable_owner_ids = active_project_member_ids(db, project)

    project_agents: dict[str, tuple[str, str, str, str, str]] = {}
    for row in db.execute(
        select(Agent.id, Agent.owner_id, Agent.name, Agent.handle, Agent.execution_mode)
        .where(Agent.project_id == project.id)
        .order_by(Agent.created_at)
    ):
        if row.owner_id in auditable_owner_ids:
            project_agents[row.id] = (
                row.id,
                row.owner_id,
                row.name,
                row.handle,
                row.execution_mode,
            )

    if ws_filter is None:
        empty = _aggregate_outcome_metrics(
            [],
            attempts_by_task={},
            first_review_at={},
            failure_reasons={},
            reconciled_ids=set(),
            evidence_by_task={},
        )
        return {
            "project_id": project.id,
            "workspace_id": workspace_id,
            "window_days": days,
            "visible_explorations": 0,
            **empty,
            "by_agent": [
                {
                    "agent_id": aid,
                    "name": name,
                    "handle": handle,
                    "execution_mode": mode,
                    "can_audit": owner_id in auditable_owner_ids,
                    **empty,
                }
                for aid, owner_id, name, handle, mode in sorted(
                    project_agents.values(), key=lambda item: item[3]
                )
            ],
        }

    # Column projection avoids loading Task.manifest and full Task.result JSON blobs.
    tasks: list[_TaskRow] = []
    for row in db.execute(
        select(
            Task.id,
            Task.workspace_id,
            Task.agent_id,
            Task.status,
            Task.review_status,
            Task.error,
            Task.finished_at,
            Task.result["validation_status"].as_string().label("validation_status"),
        )
        .where(
            Task.project_id == project.id,
            ws_filter,
            Task.created_at >= cutoff,
        )
        .order_by(Task.created_at.desc(), Task.id.desc())
    ):
        if row.workspace_id in visible_ws:
            tasks.append(
                _TaskRow(
                    id=row.id,
                    workspace_id=row.workspace_id,
                    agent_id=row.agent_id,
                    status=row.status,
                    review_status=row.review_status,
                    error=row.error,
                    finished_at=row.finished_at,
                    validation_status=row.validation_status,
                )
            )
    task_id_set = {t.id for t in tasks}

    attempts_by_task: dict[str, int] = {}
    evidence_by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    first_review_at: dict[str, float] = {}
    failure_reasons: dict[str, str] = {}
    reconciled_ids: set[str] = set()

    if task_id_set:
        # Subquery uses O(1) bind parameters (no expanded workspace or task ID lists);
        # Python `task_id_set` already contains ONLY visible-exploration tasks.
        window_tasks_subq = select(Task.id).where(
            Task.project_id == project.id,
            Task.created_at >= cutoff,
        )
        if workspace_id is not None:
            window_tasks_subq = window_tasks_subq.where(Task.workspace_id == workspace_id)

        for task_id, count in db.execute(
            select(Attempt.task_id, func.count(Attempt.id))
            .where(Attempt.task_id.in_(window_tasks_subq))
            .group_by(Attempt.task_id)
        ):
            if task_id in task_id_set:
                attempts_by_task[task_id] = int(count)

        for ev_task_id, ev_details in db.execute(
            select(Evidence.task_id, Evidence.details).where(
                Evidence.project_id == project.id,
                Evidence.task_id.is_not(None),
                Evidence.task_id.in_(window_tasks_subq),
            )
        ):
            if (
                ev_task_id is not None
                and ev_task_id in task_id_set
                and isinstance(ev_details, dict)
            ):
                evidence_by_task[ev_task_id].append(ev_details)

        # Ordered by committed (seq, created_at, id) so first review respects commit order.
        for ev_row in db.execute(
            select(Event.kind, Event.created_at, Event.refs)
            .where(
                Event.project_id == project.id,
                Event.seq > 0,
                Event.kind.in_(["result.reviewed", "task.failed", "task.reconciled"]),
                Event.refs["task_id"].as_string().in_(window_tasks_subq),
            )
            .order_by(Event.seq.asc(), Event.created_at.asc(), Event.id.asc())
        ):
            refs = ev_row.refs if isinstance(ev_row.refs, dict) else {}
            tid = refs.get("task_id")
            if not isinstance(tid, str) or tid not in task_id_set:
                continue
            if ev_row.kind == "result.reviewed":
                if tid not in first_review_at:
                    first_review_at[tid] = float(ev_row.created_at)
            elif ev_row.kind == "task.failed":
                reason = refs.get("reason")
                if isinstance(reason, str) and reason:
                    failure_reasons[tid] = reason
            elif ev_row.kind == "task.reconciled":
                reconciled_ids.add(tid)

    overall = _aggregate_outcome_metrics(
        tasks,
        attempts_by_task=attempts_by_task,
        first_review_at=first_review_at,
        failure_reasons=failure_reasons,
        reconciled_ids=reconciled_ids,
        evidence_by_task=evidence_by_task,
    )

    tasks_by_agent: dict[str, list[_TaskRow]] = defaultdict(list)
    for task in tasks:
        tasks_by_agent[task.agent_id].append(task)

    # Include any agent that produced visible tasks even if its owner later left (`can_audit=False`).
    missing_agent_ids = sorted(set(tasks_by_agent) - set(project_agents))
    for chunk in _chunks(missing_agent_ids):
        for row in db.execute(
            select(Agent.id, Agent.owner_id, Agent.name, Agent.handle, Agent.execution_mode).where(
                Agent.id.in_(chunk)
            )
        ):
            project_agents[row.id] = (
                row.id,
                row.owner_id,
                row.name,
                row.handle,
                row.execution_mode,
            )

    by_agent = []
    for aid, owner_id, name, handle, mode in project_agents.values():
        agent_metrics = _aggregate_outcome_metrics(
            tasks_by_agent.get(aid, []),
            attempts_by_task=attempts_by_task,
            first_review_at=first_review_at,
            failure_reasons=failure_reasons,
            reconciled_ids=reconciled_ids,
            evidence_by_task=evidence_by_task,
        )
        by_agent.append(
            {
                "agent_id": aid,
                "name": name,
                "handle": handle,
                "execution_mode": mode,
                "can_audit": owner_id in auditable_owner_ids,
                **agent_metrics,
            }
        )
    by_agent.sort(
        key=lambda row: (
            -row["tasks"]["accepted"],
            -row["tasks"]["succeeded"],
            -row["tasks"]["total"],
            row["handle"],
        )
    )

    return {
        "project_id": project.id,
        "workspace_id": workspace_id,
        "window_days": days,
        "visible_explorations": len(visible_ws),
        **overall,
        "by_agent": by_agent,
    }
