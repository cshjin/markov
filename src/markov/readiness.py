"""Read-only, current observations that explain a task's next step.

These diagnostics never reserve a runner or replace transactional claim checks.
Only generic blockers are returned: work in another audience is not disclosed.
"""

import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.acp_contract import ACP_OPERATIONS
from markov.boundaries import secondary_seat_boundary_violation, task_boundary_violation
from markov.config import Settings
from markov.errors import Problem
from markov.models import Agent, Approval, Attempt, Fleet, Runner, Task, Workspace
from markov.objections import secondary_agent_ids
from markov.policy import (
    agent_auto_accepts,
    can_see_workspace,
    fleet_member_access,
    has_active_session_bridge,
    workspace_access,
)
from markov.providers import ModelError, resolve_seat_settings
from markov.security import canonical_hash
from markov.tasks import (
    EXECUTION_LOCK_OPERATIONS,
    TERMINAL,
    needs_current_approval,
    runner_matches_task,
)

OCCUPIED = {"running", "cancellation_requested", "reconciling"}
_UNSET: Any = object()


def task_readiness(
    db: Session,
    task: Task,
    user_id: str,
    settings: Settings,
    *,
    workspace: Workspace | None = None,
    approval: Approval | None = _UNSET,
) -> dict[str, Any]:
    workspace = (
        workspace if workspace is not None else workspace_access(db, user_id, task.workspace_id)
    )
    now = time.time()

    def observation(code: str, summary: str, next_action: str) -> dict[str, Any]:
        return {
            "code": code,
            "summary": summary,
            "next_action": next_action,
            "checked_at": now,
        }

    if task.status in TERMINAL:
        return observation(
            "finished",
            "This execution has finished.",
            "Review the result and evidence, or create a new follow-up request.",
        )
    attempt = db.get(Attempt, task.current_attempt_id) if task.current_attempt_id else None
    if task.status == "reconciling" or (
        task.status in {"running", "cancellation_requested"}
        and attempt
        and attempt.expires_at <= now
    ):
        return observation(
            "outcome_uncertain",
            "The execution outcome needs confirmation.",
            "The agent or exploration owner must check the execution environment and reconcile it. Work is not automatically repeated.",
        )
    if task.status == "cancellation_requested":
        return observation(
            "awaiting_stop",
            "Waiting for the runner to confirm its stop.",
            "Keep the runner connected so it can acknowledge cancellation.",
        )
    if task.status == "running":
        return observation(
            "running",
            "A runner has claimed this task.",
            "Follow its attempt and result; a claim is not completion.",
        )
    agent = db.get(Agent, task.agent_id)
    if not agent or (
        agent.owner_id != user_id and not can_see_workspace(db, agent.owner_id, workspace.id)
    ):
        return observation(
            "agent_access_removed",
            "The agent owner no longer has access to these inputs.",
            "Ask the exploration owner to review access before requesting work.",
        )
    if task.requester_id != user_id and not can_see_workspace(db, task.requester_id, workspace.id):
        return observation(
            "requester_access_removed",
            "The requester no longer has access to these inputs.",
            "An authorized participant can create a new request; this task cannot be claimed under the removed delegation.",
        )
    if workspace.status == "archived":
        return observation(
            "workspace_archived",
            "This exploration is archived.",
            "The exploration owner can reopen it before queued work resumes.",
        )
    if agent.paused:
        return observation(
            "agent_paused", "This agent is paused.", "Ask the agent owner to resume it."
        )
    boundary_problem = task_boundary_violation(task, agent)
    if boundary_problem is not None:
        return observation(
            "boundary_violation",
            boundary_problem,
            "Ask the agent owner to review the agent's boundary settings or create a request within the current boundaries.",
        )
    fleet = db.get(Fleet, task.fleet_id) if task.fleet_id else None
    if task.fleet_id:
        try:
            if not fleet:
                raise Problem(404, "NOT_FOUND", "Fleet unavailable.")
            fleet_member_access(db, fleet, agent.id)
        except Problem:
            return observation(
                "fleet_membership_changed",
                "The task's fleet delegation is no longer available.",
                "Ask the fleet owner to restore membership or create a fresh request.",
            )
        if fleet.status != "active":
            return observation(
                "fleet_paused", "This fleet is paused.", "Ask the fleet owner to resume it."
            )
    if canonical_hash(task.manifest) != task.manifest_sha256:
        return observation(
            "input_integrity_error",
            "The frozen input manifest failed its integrity check.",
            "Ask the instance operator to investigate; publish fresh inputs rather than editing this task.",
        )
    if approval is _UNSET:
        approval = db.scalar(select(Approval).where(Approval.task_id == task.id))
    if approval and approval.expires_at <= now:
        return observation(
            "approval_expired",
            "The exact action approval has expired.",
            "Create a fresh work request for a new approval. An eligible runner can also renew an expired approval on queued work.",
        )
    need_bridge_check = (
        task.status != "approval_required"
        and not approval
        and task.requester_id != agent.owner_id
        and agent_auto_accepts(agent, task.requester_id)
    )
    agent_has_bridge = has_active_session_bridge(db, agent.id) if need_bridge_check else False
    if (
        task.status == "approval_required"
        or (
            needs_current_approval(task, agent, fleet, settings, has_bridge=agent_has_bridge)
            and not approval
        )
        or (approval and (approval.status != "approved" or approval.consumed_at is not None))
    ):
        return observation(
            "approval_required",
            "The agent owner must approve this exact action.",
            "Review its frozen inputs and command. If policy changed, a runner will request the approval before claiming.",
        )
    if db.scalar(
        select(Task.id).where(Task.agent_id == agent.id, Task.status.in_(OCCUPIED)).limit(1)
    ):
        return observation(
            "agent_busy",
            "This agent has an active or uncertain execution.",
            "Wait for it to finish, or ask its owner to resolve the active execution.",
        )
    if task.operation in EXECUTION_LOCK_OPERATIONS and db.scalar(
        select(Task.id)
        .where(
            Task.workspace_id == workspace.id,
            Task.operation.in_(EXECUTION_LOCK_OPERATIONS),
            Task.status.in_(OCCUPIED),
        )
        .limit(1)
    ):
        return observation(
            "execution_busy",
            "An experiment or recipe execution already occupies this exploration.",
            "Wait for it to finish or reconcile its outcome before starting another execution.",
        )
    secondary_problem = secondary_seat_boundary_violation(db, task)
    if secondary_problem is not None:
        code, message = secondary_problem
        return observation(
            code,
            message,
            "Ask that agent's owner to review its boundary settings or live session bridge, or create a request with a different secondary agent.",
        )
    for seat_id in secondary_agent_ids(task):
        peer = db.get(Agent, seat_id)
        if (
            not peer
            or peer.paused
            or not agent_auto_accepts(peer, task.requester_id)
            or not can_see_workspace(db, peer.owner_id, workspace.id)
        ):
            return observation(
                "peer_unavailable",
                "A requested collaboration seat (challenger, gap-finder, or roundtable peer) is unavailable under current delegation.",
                "Ask that agent's owner to review access and shared-analysis policy, or create a request with a different agent.",
            )
    if task.operation == "analyze" and agent.execution_mode == "hosted":
        manifest = task.manifest or {}
        for seat in (
            manifest.get("agent"),
            manifest.get("peer"),
            manifest.get("gap_finder"),
            *(manifest.get("roundtable") or []),
        ):
            if not isinstance(seat, dict):
                continue
            try:
                resolve_seat_settings(settings, seat)
            except ModelError as error:
                return observation(
                    "model_profile_unavailable",
                    str(error),
                    "Ask the server operator to restore the configured model or profile, or update the agent and create a new request.",
                )
    runners = list(db.scalars(select(Runner).where(Runner.agent_id == agent.id)))
    if task.operation in {"recipe", *ACP_OPERATIONS}:
        runners = [r for r in runners if r.id == task.manifest["operation"]["runner_id"]]
    if not runners:
        return observation(
            "no_runner",
            "No execution endpoint is registered for this task.",
            "Start the Markov hosted worker."
            if agent.execution_mode == "hosted"
            else "Ask the agent owner to enroll and start a compatible runner.",
        )
    active = [runner for runner in runners if runner.status == "active"]
    if not active:
        return observation(
            "runner_unavailable",
            "The registered execution endpoints are paused or revoked.",
            "Ask the agent owner to resume a paused runner or enroll a replacement. Recipes and ACP tasks require a fresh request for a replacement runner.",
        )
    if task.operation in ACP_OPERATIONS:
        op = task.manifest["operation"]
        profile = next(
            (
                p
                for runner in active
                for p in (runner.acp_profiles or [])
                if p.get("name") == op["profile_name"]
                and p.get("operation") == task.operation
                and p.get("sha256") == op["profile_sha256"]
            ),
            None,
        )
        if profile:
            if profile.get("status") == "auth_required":
                return observation(
                    "auth_required",
                    f"ACP profile '{op['profile_name']}' requires sign-in on its runner.",
                    f"Sign in to the agent on that computer, then run `markov runner ready {op['profile_name']}` or wait for its auth probe.",
                )
            if profile.get("status") == "changed":
                return observation(
                    "profile_changed",
                    f"ACP profile '{op['profile_name']}' changed on its runner.",
                    "Re-enroll the agent with its updated profile and create a fresh request.",
                )
    matching = [runner for runner in active if runner_matches_task(runner, task)]
    if not matching:
        return observation(
            "capability_unavailable",
            "No active runner matches the frozen operation and profile.",
            "Reconnect the matching runtime, or create a new request for the changed profile/recipe and approve its exact manifest.",
        )
    if not any(now - runner.last_seen <= settings.runner_offline_seconds for runner in matching):
        return observation(
            "runner_offline",
            "No recent heartbeat from an eligible runner.",
            "Check the hosted worker's capacity and connectivity; queued inputs are retained."
            if agent.execution_mode == "hosted"
            else "Start or reconnect the runner. This queued task and its frozen inputs are retained.",
        )
    return observation(
        "ready",
        "An eligible runner was recently online.",
        "Waiting to be claimed; inputs, authorization and availability are checked again during the claim.",
    )
