"""Authorized workbench insights: grouped inbox digest, per-agent audit, and project outcomes.

Every exploration-scoped record is filtered strictly through `policy.py` (`project_access`,
`agent_access`, `workspace_access`, `visible_workspaces`, `can_see_workspace`). Restricted
explorations the caller cannot open contribute neither entries nor counters. Runner credentials
are never queried or included.
"""

import math
import statistics
import time
from collections import defaultdict
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from markov.config import Settings
from markov.errors import Problem, not_found
from markov.models import (
    Agent,
    Approval,
    Attempt,
    Event,
    Evidence,
    InboxItem,
    ProjectMember,
    Runner,
    StandingRequestFiring,
    Task,
    User,
    Workspace,
)
from markov.policy import (
    agent_access,
    can_see_workspace,
    project_access,
    visible_workspaces,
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

# Keys allowed in sanitized audit timeline `details`. Secret/credential/instruction keys
# are never exposed in audit entries.
_SAFE_AUDIT_DETAIL_KEYS = frozenset(
    {
        "agent_id",
        "approval_id",
        "artifact_id",
        "attempt_id",
        "changed",
        "checkpoint_id",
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
        "note",
        "notice",
        "objection_id",
        "outcome",
        "parent_task_id",
        "paused",
        "policy",
        "profile",
        "raised_objections",
        "reason",
        "request_id",
        "review_status",
        "runner_id",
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


def _sanitize_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 4:
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return redact_secrets(value)[:500]
    if isinstance(value, list):
        return [_sanitize_value(item, depth=depth + 1) for item in value[:20]]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                continue
            low = k.casefold()
            if any(fragment in low for fragment in _SENSITIVE_KEY_FRAGMENTS):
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


def _task_counts(tasks: list[Task]) -> dict[str, int]:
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


def inbox_digest(
    db: Session,
    user_id: str,
    *,
    project_id: str | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    """Grouped 'Today'-style digest of open/unresolved authorized inbox items."""
    if project_id is not None:
        project_access(db, user_id, project_id)

    owned_agents = list(db.scalars(select(Agent.id).where(Agent.owner_id == user_id)))
    recipient_filter: Any = (InboxItem.recipient_kind == "human") & (
        InboxItem.recipient_id == user_id
    )
    if owned_agents:
        recipient_filter = recipient_filter | (
            (InboxItem.recipient_kind == "agent") & (InboxItem.recipient_id.in_(owned_agents))
        )
    query = select(InboxItem).where(InboxItem.resolved_at.is_(None), recipient_filter)
    if project_id is not None:
        query = query.where(InboxItem.project_id == project_id)

    project_ok: dict[str, bool] = {}
    workspace_ok: dict[str, bool] = {}
    authorized: list[InboxItem] = []

    for item in db.scalars(query.order_by(InboxItem.created_at.desc(), InboxItem.id.desc())):
        if item.project_id not in project_ok:
            try:
                project_access(db, user_id, item.project_id)
                project_ok[item.project_id] = True
            except Problem:
                project_ok[item.project_id] = False
        if not project_ok[item.project_id]:
            continue
        if item.workspace_id:
            if item.workspace_id not in workspace_ok:
                workspace_ok[item.workspace_id] = can_see_workspace(db, user_id, item.workspace_id)
            if not workspace_ok[item.workspace_id]:
                continue
        authorized.append(item)

    authorized_ws_ids = sorted({item.workspace_id for item in authorized if item.workspace_id})
    ws_titles = (
        {
            row.id: row.title
            for row in db.execute(
                select(Workspace.id, Workspace.title).where(Workspace.id.in_(authorized_ws_ids))
            )
        }
        if authorized_ws_ids
        else {}
    )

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
    tasks_by_id: dict[str, Task] = (
        {
            task.id: task
            for task in db.scalars(
                select(Task).where(
                    Task.id.in_(result_task_ids),
                    Task.workspace_id.in_(authorized_ws_ids),
                )
            )
        }
        if result_task_ids and authorized_ws_ids
        else {}
    )

    grouped: dict[str, list[dict[str, Any]]] = {bucket: [] for bucket in DIGEST_BUCKETS}
    unread = 0
    for item in authorized:
        if item.read_at is None:
            unread += 1
        refs = item.refs if isinstance(item.refs, dict) else {}
        task_id = refs.get("task_id") if isinstance(refs.get("task_id"), str) else None
        task = tasks_by_id.get(task_id) if task_id else None
        if task and item.workspace_id and task.workspace_id != item.workspace_id:
            task = None

        if item.kind == "approval":
            bucket = "needs_approval"
        elif item.kind in {"human_request", "blocked"}:
            bucket = "needs_decision"
        elif item.kind == "result_review":
            if task is not None and (
                task.status != "succeeded" or task.review_status != "unreviewed"
            ):
                bucket = "fyi"
            else:
                bucket = "awaiting_review"
        elif item.kind == "result":
            if (
                task is not None
                and task.status == "succeeded"
                and task.review_status == "unreviewed"
            ):
                bucket = "awaiting_review"
            else:
                bucket = "fyi"
        else:
            bucket = "fyi"

        grouped[bucket].append(
            {
                **record(item),
                "workspace_title": ws_titles.get(item.workspace_id) if item.workspace_id else None,
            }
        )

    actionable = (
        len(grouped["needs_approval"])
        + len(grouped["needs_decision"])
        + len(grouped["awaiting_review"])
    )
    return {
        "needs_approval": {
            "count": len(grouped["needs_approval"]),
            "items": grouped["needs_approval"][:limit],
            "truncated": len(grouped["needs_approval"]) > limit,
        },
        "needs_decision": {
            "count": len(grouped["needs_decision"]),
            "items": grouped["needs_decision"][:limit],
            "truncated": len(grouped["needs_decision"]) > limit,
        },
        "awaiting_review": {
            "count": len(grouped["awaiting_review"]),
            "items": grouped["awaiting_review"][:limit],
            "truncated": len(grouped["awaiting_review"]) > limit,
        },
        "fyi": {
            "count": len(grouped["fyi"]),
            "items": grouped["fyi"][:limit],
            "truncated": len(grouped["fyi"]) > limit,
        },
        "totals": {
            "open": len(authorized),
            "actionable": actionable,
            "unread": unread,
        },
    }


def agent_audit(
    db: Session,
    user_id: str,
    agent_id: str,
    settings: Settings,
    *,
    limit: int = 50,
    before_seq: int | None = None,
) -> dict[str, Any]:
    """Authorized audit timeline for one agent identity, strictly filtered by workspace audience."""
    agent = agent_access(db, user_id, agent_id)
    visible = visible_workspaces(db, user_id, agent.project_id)
    visible_ws = {w.id: w for w in visible}
    visible_ws_ids = list(visible_ws)

    runners = {
        r.id: r
        for r in db.scalars(
            select(Runner).where(Runner.agent_id == agent.id).order_by(Runner.created_at)
        )
    }
    now = time.time()
    safe_runners = [
        {
            "id": r.id,
            "name": r.name,
            "platform": r.platform,
            "adapter": r.adapter,
            "status": r.status,
            "online": (
                r.status == "active" and (now - r.last_seen) <= settings.runner_offline_seconds
            ),
            "profile": "shared_only"
            if r.adapter in {"hosted", "openai", "opencode"}
            else "owner_managed",
            "last_seen": r.last_seen,
        }
        for r in runners.values()
    ]

    if visible_ws_ids:
        raw_tasks = list(
            db.scalars(
                select(Task).where(
                    Task.project_id == agent.project_id,
                    Task.workspace_id.in_(visible_ws_ids),
                    Task.agent_id == agent.id,
                )
            )
        )
        visible_tasks = [t for t in raw_tasks if can_see_workspace(db, user_id, t.workspace_id)]
    else:
        visible_tasks = []
    visible_task_ids = {t.id for t in visible_tasks}

    approvals_requested = (
        int(
            db.scalar(
                select(func.count())
                .select_from(Approval)
                .where(
                    Approval.workspace_id.in_(visible_ws_ids),
                    Approval.task_id.in_(visible_task_ids),
                )
            )
            or 0
        )
        if visible_ws_ids and visible_task_ids
        else 0
    )
    standing_firings = (
        int(
            db.scalar(
                select(func.count())
                .select_from(StandingRequestFiring)
                .where(
                    StandingRequestFiring.workspace_id.in_(visible_ws_ids),
                    StandingRequestFiring.task_id.in_(visible_task_ids),
                    StandingRequestFiring.outcome == "fired",
                )
            )
            or 0
        )
        if visible_ws_ids and visible_task_ids
        else 0
    )

    # Distinct visible explorations where this agent worked (as lead or peer seat).
    worked_ws_ids = {t.workspace_id for t in visible_tasks}
    if visible_ws_ids:
        acted_ws = db.scalars(
            select(Event.workspace_id)
            .where(
                Event.project_id == agent.project_id,
                Event.workspace_id.in_(visible_ws_ids),
                Event.actor_kind == "agent",
                Event.actor_id == agent.id,
            )
            .distinct()
        )
        for ws_id in acted_ws:
            if ws_id and can_see_workspace(db, user_id, ws_id):
                worked_ws_ids.add(ws_id)

    scope_filter: Any = Event.workspace_id.is_(None)
    if visible_ws_ids:
        scope_filter = or_(Event.workspace_id.is_(None), Event.workspace_id.in_(visible_ws_ids))

    matched: list[dict[str, Any]] = []
    scan_before = before_seq
    batch_size = 500
    while len(matched) <= limit:
        batch_query = select(Event).where(
            Event.project_id == agent.project_id,
            Event.seq > 0,
            scope_filter,
        )
        if scan_before is not None:
            batch_query = batch_query.where(Event.seq < scan_before)
        batch = list(
            db.scalars(
                batch_query.order_by(
                    Event.seq.desc(), Event.created_at.desc(), Event.id.desc()
                ).limit(batch_size)
            )
        )
        if not batch:
            break
        for ev in batch:
            if ev.workspace_id is not None and not can_see_workspace(db, user_id, ev.workspace_id):
                continue
            refs = ev.refs if isinstance(ev.refs, dict) else {}
            ev_task_id = refs.get("task_id") if isinstance(refs.get("task_id"), str) else None
            ev_source_task_id = (
                refs.get("source_task_id") if isinstance(refs.get("source_task_id"), str) else None
            )
            ev_runner_id = refs.get("runner_id") if isinstance(refs.get("runner_id"), str) else None
            ev_agent_id = refs.get("agent_id") if isinstance(refs.get("agent_id"), str) else None

            belongs = (
                (ev.actor_kind in {"agent", "system"} and ev.actor_id == agent.id)
                or ev_agent_id == agent.id
                or (ev_runner_id is not None and ev_runner_id in runners)
                or (
                    ev.workspace_id is not None
                    and ev_task_id is not None
                    and ev_task_id in visible_task_ids
                )
                or (
                    ev.workspace_id is not None
                    and ev.kind == "task.continuation_skipped"
                    and ev_source_task_id is not None
                    and ev_source_task_id in visible_task_ids
                )
            )
            if not belongs:
                continue

            matched.append(
                {
                    "id": ev.id,
                    "seq": ev.seq,
                    "kind": ev.kind,
                    "at": ev.created_at,
                    "summary": redact_secrets(ev.summary),
                    "workspace_id": ev.workspace_id,
                    "workspace_title": (
                        visible_ws[ev.workspace_id].title if ev.workspace_id in visible_ws else None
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
        scan_before = batch[-1].seq

    has_more = len(matched) > limit
    entries = matched[:limit]
    next_before_seq = entries[-1]["seq"] if has_more and entries else None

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
        "next_before_seq": next_before_seq,
    }


def classify_failure(
    task: Task,
    *,
    reason: str | None = None,
    reconciled: bool = False,
    evidence_rows: list[Evidence] | None = None,
) -> str | None:
    """Deterministically classify a task into a canonical failure class, or None if clean."""
    if task.status == "succeeded":
        result = task.result if isinstance(task.result, dict) else {}
        if result.get("validation_status") == "failed":
            return "validation_failed"
        return None
    if task.status == "cancelled":
        return "lease_reconciled" if reconciled else "cancelled"
    if task.status != "failed":
        return None

    ev_reason: str | None = reason
    ev_error_code: str | None = None
    for row in evidence_rows or []:
        details = row.details if isinstance(row.details, dict) else {}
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


def _compute_usage(
    tasks: list[Task], evidence_by_task: dict[str, list[Evidence]]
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
    total_cost = 0.0
    any_in = False
    any_out = False
    any_cost = False
    unreported = 0

    for task in evaluated:
        rows = evidence_by_task.get(task.id, [])
        task_in: int | None = None
        task_out: int | None = None
        task_cost: float | None = None
        for row in rows:
            details = row.details if isinstance(row.details, dict) else {}
            raw_in = details.get("input_tokens")
            raw_out = details.get("output_tokens")
            raw_cost = details.get("cost_usd")
            if isinstance(raw_in, int) and not isinstance(raw_in, bool) and raw_in >= 0:
                task_in = (task_in or 0) + raw_in
            if isinstance(raw_out, int) and not isinstance(raw_out, bool) and raw_out >= 0:
                task_out = (task_out or 0) + raw_out
            if (
                isinstance(raw_cost, (int, float))
                and not isinstance(raw_cost, bool)
                and math.isfinite(raw_cost)
                and raw_cost >= 0
            ):
                task_cost = (task_cost or 0.0) + float(raw_cost)
        if task_in is not None:
            total_in += task_in
            any_in = True
        if task_out is not None:
            total_out += task_out
            any_out = True
        if task_cost is not None:
            total_cost += task_cost
            any_cost = True
        if task_in is None or task_out is None or task_cost is None:
            unreported += 1

    return {
        "input_tokens": total_in if any_in else None,
        "output_tokens": total_out if any_out else None,
        "cost_usd": round(total_cost, 6) if any_cost else None,
        "incomplete_usage": unreported > 0,
        "unreported_tasks": unreported,
    }


def _aggregate_outcome_metrics(
    tasks: list[Task],
    *,
    attempts_by_task: dict[str, int],
    first_review_at: dict[str, float],
    failure_reasons: dict[str, str],
    reconciled_ids: set[str],
    evidence_by_task: dict[str, list[Evidence]],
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
            evidence_rows=evidence_by_task.get(task.id),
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
    project = project_access(db, user_id, project_id)
    if workspace_id is not None:
        workspace = workspace_access(db, user_id, workspace_id)
        if (workspace.project_id, workspace.tenant_id) != (project.id, project.tenant_id):
            raise not_found()
        visible_ws_ids = [workspace.id]
    else:
        visible_ws_ids = [w.id for w in visible_workspaces(db, user_id, project.id)]

    cutoff = time.time() - days * 86400

    # Active project agents (owner is still an active member) so zero-task agents still appear cleanly.
    active_member_ids = set(
        db.scalars(
            select(ProjectMember.user_id)
            .join(User, User.id == ProjectMember.user_id)
            .where(
                ProjectMember.project_id == project.id,
                ProjectMember.active.is_(True),
                User.active.is_(True),
            )
        )
    )
    project_agents = {
        a.id: a
        for a in db.scalars(
            select(Agent).where(Agent.project_id == project.id).order_by(Agent.created_at)
        )
        if a.owner_id in active_member_ids
    }

    if not visible_ws_ids:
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
                    "agent_id": a.id,
                    "name": a.name,
                    "handle": a.handle,
                    "execution_mode": a.execution_mode,
                    **empty,
                }
                for a in sorted(project_agents.values(), key=lambda item: item.handle)
            ],
        }

    tasks = list(
        db.scalars(
            select(Task)
            .where(
                Task.project_id == project.id,
                Task.workspace_id.in_(visible_ws_ids),
                Task.created_at >= cutoff,
            )
            .order_by(Task.created_at.desc(), Task.id.desc())
        )
    )
    task_ids = [t.id for t in tasks]

    attempts_by_task: dict[str, int] = {}
    evidence_by_task: dict[str, list[Evidence]] = defaultdict(list)
    first_review_at: dict[str, float] = {}
    failure_reasons: dict[str, str] = {}
    reconciled_ids: set[str] = set()

    if task_ids:
        for task_id, count in db.execute(
            select(Attempt.task_id, func.count(Attempt.id))
            .where(Attempt.task_id.in_(task_ids))
            .group_by(Attempt.task_id)
        ):
            attempts_by_task[task_id] = int(count)

        for ev_row in db.scalars(
            select(Evidence).where(
                Evidence.workspace_id.in_(visible_ws_ids),
                Evidence.task_id.in_(task_ids),
            )
        ):
            evidence_by_task[ev_row.task_id].append(ev_row)

        task_id_set = set(task_ids)
        for event in db.scalars(
            select(Event)
            .where(
                Event.project_id == project.id,
                Event.workspace_id.in_(visible_ws_ids),
                Event.kind.in_(["result.reviewed", "task.failed", "task.reconciled"]),
            )
            .order_by(Event.seq.asc(), Event.created_at.asc(), Event.id.asc())
        ):
            refs = event.refs if isinstance(event.refs, dict) else {}
            tid = refs.get("task_id")
            if not isinstance(tid, str) or tid not in task_id_set:
                continue
            if event.kind == "result.reviewed":
                if tid not in first_review_at or event.created_at < first_review_at[tid]:
                    first_review_at[tid] = event.created_at
            elif event.kind == "task.failed":
                reason = refs.get("reason")
                if isinstance(reason, str) and reason:
                    failure_reasons[tid] = reason
            elif event.kind == "task.reconciled":
                reconciled_ids.add(tid)

    overall = _aggregate_outcome_metrics(
        tasks,
        attempts_by_task=attempts_by_task,
        first_review_at=first_review_at,
        failure_reasons=failure_reasons,
        reconciled_ids=reconciled_ids,
        evidence_by_task=evidence_by_task,
    )

    tasks_by_agent: dict[str, list[Task]] = defaultdict(list)
    for task in tasks:
        tasks_by_agent[task.agent_id].append(task)

    # Include any agent that produced visible tasks even if its owner later left.
    missing_agent_ids = set(tasks_by_agent) - set(project_agents)
    if missing_agent_ids:
        for extra in db.scalars(select(Agent).where(Agent.id.in_(missing_agent_ids))):
            project_agents[extra.id] = extra

    by_agent = []
    for aid, agent_row in project_agents.items():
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
                "agent_id": agent_row.id,
                "name": agent_row.name,
                "handle": agent_row.handle,
                "execution_mode": agent_row.execution_mode,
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
        "visible_explorations": len(visible_ws_ids),
        **overall,
        "by_agent": by_agent,
    }
