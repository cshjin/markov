"""Instant audited agent suspension and project emergency kill switch.

Every governance mutation runs in one atomic database transaction and follows the
globally acyclic lock order across all Markov writers (including PostgreSQL
implicit FOR KEY SHARE foreign-key locks on child inserts):

    Project (FOR NO KEY UPDATE) ->
    StandingRequest (by id) -> Campaign (by id) -> Pairing (by id) ->
    Agent (by id) -> Runner (by id) -> Credential / Enrollment (by id) ->
    Task (by id) -> Approval -> Workspace (FK) -> EventSeq (at commit)

This order never acquires StandingRequestQuota or ProjectStandingCounter and never
inverts locks with StandingEvaluator (Quota -> StandingRequest -> Fleet -> Agent),
create/resume_standing_request (Project -> ProjectCounter -> StandingRequest),
enroll_runner (Agent -> Enrollment), create_pairing (Agent -> Runner -> Workspace),
create_campaign (Pairing -> Workspace), claim_task / lock_runner_identity
(Fleet -> Agent -> Runner -> Task -> Workspace), approve_task (Task -> Approval),
or research_execution / facility_jobs (Campaign -> Pairing -> Runner -> Run).

Enforcement is always project-wide (including restricted explorations), while
receipts report caller-visible counts for workspace-scoped effects, omit agent
historical task stats, and project-scoped audit events carry strictly
project-level refs so restricted explorations never leak.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.config import Settings
from markov.errors import Problem
from markov.events import emit
from markov.models import (
    Agent,
    Approval,
    Campaign,
    Credential,
    Enrollment,
    Pairing,
    Project,
    Runner,
    StandingRequest,
    StandingRequestVersion,
    Task,
    WorkRequest,
    Workspace,
)
from markov.objections import secondary_agent_ids
from markov.policy import (
    active_project_member_ids,
    active_workspace_member,
    agent_suspend_access,
    can_see_workspace,
    lock_project_no_key_update,
    project_kill_switch_access,
    standing_named_agent_ids,
)
from markov.schemas import AgentSuspendRequest, ProjectKillSwitchRequest
from markov.session_bridge import disconnect_agent_bridges
from markov.snapshots import redact_diagnostic_text
from markov.tasks import close_inbox, standing_event_refs
from markov.views import agent_view


def _sanitize_reason(raw: str) -> str:
    """Strip credentials, auth headers, PEM blocks, ANSI escapes, and control characters."""
    cleaned = redact_diagnostic_text(raw, single_line=True)[:500]
    if not cleaned:
        raise Problem(422, "INVALID_REASON", "Provide a non-empty plain-text audit reason.")
    return cleaned


def _caller_can_see(db: Session, user_id: str, workspace_id: str, cache: dict[str, bool]) -> bool:
    if workspace_id not in cache:
        cache[workspace_id] = can_see_workspace(db, user_id, workspace_id)
    return cache[workspace_id]


def _lock_active_standing_requests(db: Session, project: Project) -> list[StandingRequest]:
    return list(
        db.scalars(
            select(StandingRequest)
            .where(
                StandingRequest.project_id == project.id,
                StandingRequest.tenant_id == project.tenant_id,
                StandingRequest.status == "active",
            )
            .order_by(StandingRequest.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


def _lock_active_campaigns(db: Session, project: Project) -> list[Campaign]:
    return list(
        db.scalars(
            select(Campaign)
            .where(
                Campaign.project_id == project.id,
                Campaign.tenant_id == project.tenant_id,
                Campaign.status == "active",
            )
            .order_by(Campaign.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


def _lock_active_pairings(db: Session, project: Project) -> list[Pairing]:
    return list(
        db.scalars(
            select(Pairing)
            .where(
                Pairing.project_id == project.id,
                Pairing.tenant_id == project.tenant_id,
                Pairing.status == "active",
            )
            .order_by(Pairing.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


def _revoke_runners(
    db: Session,
    project: Project,
    *,
    agent_id: str | None,
    now: float,
) -> int:
    """Revoke every non-revoked external runner (active or paused), its credentials, and unused enrollments."""
    runner_query = select(Runner).where(
        Runner.project_id == project.id,
        Runner.tenant_id == project.tenant_id,
        Runner.adapter != "hosted",
        Runner.status != "revoked",
    )
    if agent_id is not None:
        runner_query = runner_query.where(Runner.agent_id == agent_id)
    runners = list(
        db.scalars(
            runner_query.order_by(Runner.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    runner_ids = [runner.id for runner in runners]
    for runner in runners:
        runner.status = "revoked"
    if runner_ids:
        for credential in db.scalars(
            select(Credential)
            .where(Credential.runner_id.in_(runner_ids), Credential.revoked_at.is_(None))
            .order_by(Credential.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ):
            credential.revoked_at = now
    enrollment_query = select(Enrollment).where(
        Enrollment.project_id == project.id,
        Enrollment.tenant_id == project.tenant_id,
        Enrollment.used.is_(False),
    )
    if agent_id is not None:
        enrollment_query = enrollment_query.where(Enrollment.agent_id == agent_id)
    for enrollment in db.scalars(
        enrollment_query.order_by(Enrollment.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ):
        enrollment.used = True
    return len(runners)


def _stop_active_tasks(
    db: Session,
    project: Project,
    user_id: str,
    *,
    agent_id: str | None,
    stop_label: str,
    clean_reason: str,
    cancel_note: str,
    now: float,
    visible_ws: dict[str, bool],
) -> tuple[int, int]:
    """Stop active tasks project-wide (lead or secondary seat); return caller-visible counts."""
    tasks = list(
        db.scalars(
            select(Task)
            .where(
                Task.project_id == project.id,
                Task.tenant_id == project.tenant_id,
                Task.status.in_(["queued", "approval_required", "running"]),
            )
            .order_by(Task.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    visible_cancelled = 0
    visible_cancellation_requested = 0
    workspaces: dict[str, Workspace | None] = {}

    for task in tasks:
        if (
            agent_id is not None
            and task.agent_id != agent_id
            and agent_id not in secondary_agent_ids(task)
        ):
            continue
        if task.workspace_id not in workspaces:
            workspaces[task.workspace_id] = db.get(Workspace, task.workspace_id)
        workspace = workspaces[task.workspace_id]
        caller_visible = _caller_can_see(db, user_id, task.workspace_id, visible_ws)

        if task.status in {"queued", "approval_required"}:
            approval = db.scalar(
                select(Approval)
                .where(Approval.task_id == task.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if approval is not None and approval.status == "pending":
                approval.status = "cancelled"
                approval.note = cancel_note[:4000]
                approval.decided_at = now
            task.status = "cancelled"
            task.error = cancel_note[:2000]
            task.finished_at = now
            task.version += 1
            work_request = db.get(WorkRequest, task.request_id)
            if work_request is not None:
                work_request.status = "cancelled"
            close_inbox(db, task.id, task.workspace_id)
            if workspace is not None:
                emit(
                    db,
                    workspace,
                    "task.cancelled",
                    f"Cancelled ({stop_label}): {task.title}",
                    user_id,
                    refs={
                        "task_id": task.id,
                        **({"parent_task_id": task.parent_task_id} if task.parent_task_id else {}),
                        "reason": clean_reason,
                        **standing_event_refs(task),
                    },
                )
            if caller_visible:
                visible_cancelled += 1
        elif task.status == "running":
            # Preserve running attempts and reconciliation invariants: never silently delete
            # attempts or invent a terminal outcome while a runner lease is still live.
            task.status = "cancellation_requested"
            task.version += 1
            if workspace is not None:
                emit(
                    db,
                    workspace,
                    "task.cancellation_requested",
                    f"Cancellation requested ({stop_label}): {task.title}",
                    user_id,
                    refs={
                        "task_id": task.id,
                        "reason": clean_reason,
                        **standing_event_refs(task),
                    },
                )
            if caller_visible:
                visible_cancellation_requested += 1

    return visible_cancelled, visible_cancellation_requested


def _pause_standing_requests(
    db: Session,
    rules: list[StandingRequest],
    user_id: str,
    *,
    paused_reason: str,
    now: float,
    visible_ws: dict[str, bool],
    named_agent_id: str | None = None,
) -> int:
    """Pause matching active standing requests project-wide; return caller-visible count."""
    visible_paused = 0
    workspaces: dict[str, Workspace | None] = {}
    for rule in rules:
        if rule.status != "active":
            continue
        if named_agent_id is not None:
            version = (
                db.get(StandingRequestVersion, rule.current_version_id)
                if rule.current_version_id
                else None
            )
            if named_agent_id not in standing_named_agent_ids(
                version.template if version else None
            ):
                continue
        rule.status = "paused"
        rule.paused_reason = paused_reason
        rule.version += 1
        rule.updated_at = now
        if rule.workspace_id not in workspaces:
            workspaces[rule.workspace_id] = db.get(Workspace, rule.workspace_id)
        workspace = workspaces[rule.workspace_id]
        if workspace is not None:
            notify = (
                [("human", rule.creator_id)]
                if rule.creator_id != user_id
                and active_workspace_member(db, rule.creator_id, workspace.id)
                else []
            )
            emit(
                db,
                workspace,
                "standing_request.paused",
                f"Paused standing request ({paused_reason})",
                user_id,
                refs={"standing_request_id": rule.id, "reason": paused_reason},
                notify=notify,
                inbox_kind="update",
            )
        if _caller_can_see(db, user_id, rule.workspace_id, visible_ws):
            visible_paused += 1
    return visible_paused


def _pause_pairings_and_campaigns(
    db: Session,
    campaigns: list[Campaign],
    pairings: list[Pairing],
    user_id: str,
    *,
    clean_reason: str,
    now: float,
    visible_ws: dict[str, bool],
) -> int:
    """Pause all active pairings and any active campaigns bound to them; return caller-visible pairing count."""
    visible_paused_pairings = 0
    paused_pairing_ids: set[str] = set()
    workspaces: dict[str, Workspace | None] = {}

    for pairing in pairings:
        if pairing.status != "active":
            continue
        pairing.status = "paused"
        pairing.version += 1
        pairing.stop_requested_at = now
        pairing.stop_acknowledged_at = None
        paused_pairing_ids.add(pairing.id)
        if pairing.workspace_id not in workspaces:
            workspaces[pairing.workspace_id] = db.get(Workspace, pairing.workspace_id)
        workspace = workspaces[pairing.workspace_id]
        if workspace is not None:
            emit(
                db,
                workspace,
                "pairing.paused",
                "Pairing paused (project emergency stop)",
                user_id,
                refs={"pairing_id": pairing.id, "version": pairing.version, "reason": clean_reason},
            )
        if _caller_can_see(db, user_id, pairing.workspace_id, visible_ws):
            visible_paused_pairings += 1

    if paused_pairing_ids:
        for campaign in campaigns:
            if campaign.status != "active" or campaign.pairing_id not in paused_pairing_ids:
                continue
            campaign.status = "paused"
            campaign.version += 1
            if campaign.workspace_id not in workspaces:
                workspaces[campaign.workspace_id] = db.get(Workspace, campaign.workspace_id)
            workspace = workspaces[campaign.workspace_id]
            if workspace is not None:
                emit(
                    db,
                    workspace,
                    "research.campaign.paused",
                    f"Campaign paused (project emergency stop): {campaign.title}",
                    user_id,
                    refs={
                        "campaign_id": campaign.id,
                        "running_jobs_cancelled": False,
                        "reason": clean_reason,
                    },
                )

    return visible_paused_pairings


def suspend_agent(
    db: Session,
    user_id: str,
    agent_id: str,
    data: AgentSuspendRequest,
    settings: Settings,
    *,
    client_header: str | None = None,
) -> dict[str, Any]:
    """Atomically suspend one agent, revoke runners, stop active tasks, and pause standing rules."""
    agent, project = agent_suspend_access(db, user_id, agent_id, client_header=client_header)
    clean_reason = _sanitize_reason(data.reason)
    visible_ws: dict[str, bool] = {}

    # 1. Serialize against concurrent standing-request creation/resumption, pairing creation,
    #    and campaign approval via Level-1 Project FOR NO KEY UPDATE lock.
    lock_project_no_key_update(db, project.id)

    # 2. Lock active standing requests BEFORE Agent so we never invert StandingEvaluator's lock order.
    locked_rules = (
        _lock_active_standing_requests(db, project) if data.pause_standing_requests else []
    )

    # 2. Lock the Agent row.
    locked_agent = db.scalar(
        select(Agent)
        .where(Agent.id == agent.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert locked_agent is not None
    now = time.time()
    locked_agent.paused = True

    # 3. Lock & revoke non-hosted runners (active or paused), credentials, and unused enrollments.
    revoked_runners = (
        _revoke_runners(db, project, agent_id=locked_agent.id, now=now)
        if data.revoke_runners
        else 0
    )
    disconnect_agent_bridges(db, agent_id=locked_agent.id, now=now)

    # 4. Lock & stop active tasks where this agent is lead OR a secondary collaboration seat.
    stop_note = f"Agent @{locked_agent.handle} suspended: {clean_reason}"
    cancelled_tasks, cancellation_requested_tasks = (
        _stop_active_tasks(
            db,
            project,
            user_id,
            agent_id=locked_agent.id,
            stop_label=f"agent @{locked_agent.handle} suspended",
            clean_reason=clean_reason,
            cancel_note=stop_note,
            now=now,
            visible_ws=visible_ws,
        )
        if data.cancel_active_tasks
        else (0, 0)
    )

    # 5. Pause active standing requests naming this agent (target, challenger, gap-finder, roundtable).
    paused_standing_requests = (
        _pause_standing_requests(
            db,
            locked_rules,
            user_id,
            paused_reason=stop_note,
            now=now,
            visible_ws=visible_ws,
            named_agent_id=locked_agent.id,
        )
        if data.pause_standing_requests
        else 0
    )

    # 6. Emit project-scoped audited event with strictly project-level refs (zero workspace leakage).
    notify = (
        [("human", locked_agent.owner_id)]
        if locked_agent.owner_id != user_id
        and locked_agent.owner_id in active_project_member_ids(db, project)
        else []
    )
    event = emit(
        db,
        project,
        "agent.suspended",
        f"Suspended @{locked_agent.handle}: {clean_reason}",
        user_id,
        refs={
            "agent_id": locked_agent.id,
            "reason": clean_reason,
            "revoked_runners": revoked_runners,
        },
        notify=notify,
        inbox_kind="update",
    )

    return {
        "agent": agent_view(db, locked_agent, user_id, settings, stats=False),
        "reason": clean_reason,
        "revoked_runners": revoked_runners,
        "cancelled_tasks": cancelled_tasks,
        "cancellation_requested_tasks": cancellation_requested_tasks,
        "paused_standing_requests": paused_standing_requests,
        "event_id": event.id,
    }


def activate_project_kill_switch(
    db: Session,
    user_id: str,
    project_id: str,
    data: ProjectKillSwitchRequest,
    *,
    client_header: str | None = None,
) -> dict[str, Any]:
    """Atomically halt all agents, runners, active tasks, standing requests, pairings, and campaigns."""
    project = project_kill_switch_access(db, user_id, project_id, client_header=client_header)
    clean_reason = _sanitize_reason(data.reason)
    visible_ws: dict[str, bool] = {}

    # 1. Serialize against concurrent agent/standing-request creation without blocking FK checks.
    lock_project_no_key_update(db, project.id)

    # 2. Lock active standing requests BEFORE Campaign/Pairing/Agent.
    locked_rules = (
        _lock_active_standing_requests(db, project) if data.pause_standing_requests else []
    )

    # 3. Lock active campaigns BEFORE pairings, and pairings BEFORE runners
    #    (matches research_execution's Campaign -> Pairing -> Runner lock order).
    locked_campaigns = _lock_active_campaigns(db, project) if data.pause_pairings else []
    locked_pairings = _lock_active_pairings(db, project) if data.pause_pairings else []

    # 4. Lock all agents in deterministic ID order.
    agents = list(
        db.scalars(
            select(Agent)
            .where(Agent.project_id == project.id, Agent.tenant_id == project.tenant_id)
            .order_by(Agent.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    now = time.time()
    paused_agents = 0
    for agent in agents:
        if not agent.paused:
            agent.paused = True
            paused_agents += 1

    # 5. Lock & revoke all non-hosted, non-revoked runners, credentials, and unused enrollments.
    revoked_runners = (
        _revoke_runners(db, project, agent_id=None, now=now) if data.revoke_runners else 0
    )
    disconnect_agent_bridges(db, project_id=project.id, now=now)

    # 6. Lock & stop all active tasks in the project.
    stop_note = f"Project emergency stop: {clean_reason}"
    cancelled_tasks, cancellation_requested_tasks = (
        _stop_active_tasks(
            db,
            project,
            user_id,
            agent_id=None,
            stop_label="project emergency stop",
            clean_reason=clean_reason,
            cancel_note=stop_note,
            now=now,
            visible_ws=visible_ws,
        )
        if data.cancel_active_tasks
        else (0, 0)
    )

    # 7. Pause all active standing requests, active pairings, and campaigns bound to paused pairings.
    paused_standing_requests = (
        _pause_standing_requests(
            db,
            locked_rules,
            user_id,
            paused_reason=stop_note,
            now=now,
            visible_ws=visible_ws,
        )
        if data.pause_standing_requests
        else 0
    )
    paused_pairings = (
        _pause_pairings_and_campaigns(
            db,
            locked_campaigns,
            locked_pairings,
            user_id,
            clean_reason=clean_reason,
            now=now,
            visible_ws=visible_ws,
        )
        if data.pause_pairings
        else 0
    )

    # 8. Emit project-scoped audited event with strictly project-level refs (zero workspace leakage).
    notify = [
        ("human", member_id)
        for member_id in sorted(active_project_member_ids(db, project) - {user_id})
    ]
    event = emit(
        db,
        project,
        "project.kill_switch_activated",
        f"Project emergency stop activated: {clean_reason}",
        user_id,
        refs={
            "project_id": project.id,
            "reason": clean_reason,
            "paused_agents": paused_agents,
            "revoked_runners": revoked_runners,
        },
        notify=notify,
        inbox_kind="update",
    )

    return {
        "project_id": project.id,
        "reason": clean_reason,
        "paused_agents": paused_agents,
        "revoked_runners": revoked_runners,
        "cancelled_tasks": cancelled_tasks,
        "cancellation_requested_tasks": cancellation_requested_tasks,
        "paused_standing_requests": paused_standing_requests,
        "paused_pairings": paused_pairings,
        "event_id": event.id,
    }
