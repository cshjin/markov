"""Frozen delegation, atomic claims, lease fencing, and explicit reconciliation."""

import json
import time
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from markov.acp_contract import (
    ACP_MAX_EVIDENCE_BYTES,
    ACP_MAX_FILE_BYTES,
    ACP_MAX_FILE_PATH_CHARS,
    ACP_MAX_FILES,
    ACP_MAX_TOTAL_FILE_BYTES,
    ACP_OPERATIONS,
    is_result_summary_input,
    matches_write_pattern,
    redact_recursive,
    validate_json_depth,
)
from markov.boundaries import (
    boundary_operation_for_request,
    check_acp_network_allowed,
    check_operation_allowed,
    check_path_allowed,
    check_secondary_seat_eligibility,
    check_section_edit_allowed,
    check_standing_requests_allowed,
    parse_boundaries,
    resolve_effective_boundaries,
    secondary_seat_boundary_violation,
    task_boundary_violation,
)
from markov.config import Settings, UnknownModelProfileError
from markov.db import persist
from markov.drift import drift_snapshot, drift_summary, task_drift
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.fleets import effective_policy, pool_inputs, pool_ref, requires_approval
from markov.models import (
    Agent,
    Approval,
    ArtifactVersion,
    Attempt,
    Checkpoint,
    Decision,
    Event,
    Evidence,
    Fleet,
    InboxItem,
    Message,
    ResearchPublication,
    Runner,
    SessionBridge,
    StandingRequestVersion,
    Task,
    WorkRequest,
    Workspace,
    new_id,
)
from markov.objections import (
    allowed_sources,
    carry_objections,
    dispute_events_for,
    dispute_view,
    inherited_source_tasks,
    redacted,
    sanitize_failure_diagnostic,
    secondary_agent_ids,
    validate_ledger,
)
from markov.policy import (
    active_runner,
    agent_access,
    agent_auto_accepts,
    can_see_workspace,
    fleet_member_access,
    fleet_workspace_access,
    has_active_session_bridge,
    lock_claim_identity,
    lock_runner_identity,
    workspace_access,
)
from markov.reviews import latest_review
from markov.schemas import RequestCreate, ResultPayload
from markov.section_edits import (
    freeze_section_target,
    prior_proposed_edit_summary,
    validate_and_redact_proposed_edit,
    verify_frozen_section_target,
)
from markov.security import canonical_hash, sha256
from markov.snapshots import (
    redact_secrets,
    redact_secrets_preserving_lines,
    safe_path,
    split_artifact_lines,
)

TERMINAL = {"succeeded", "failed", "cancelled"}
ACTIVE = {"queued", "running", "approval_required", "cancellation_requested", "reconciling"}
EXECUTION_LOCK_OPERATIONS = ("recipe", "acp_execute")
CODE_SUFFIXES = {".py", ".js", ".ts", ".tsx", ".rs", ".go", ".c", ".cpp", ".sh"}


def _acp_profile_unready_error(profile: dict[str, Any]) -> Problem:
    status = profile.get("status")
    name = profile.get("name", "profile")
    if status == "auth_required":
        return Problem(
            422,
            "CAPABILITY_UNAVAILABLE",
            f"ACP profile '{name}' requires sign-in on its runner computer before claiming work.",
        )
    if status == "changed":
        return Problem(
            422,
            "CAPABILITY_UNAVAILABLE",
            f"ACP profile '{name}' changed on its runner. Re-enroll the agent before requesting work.",
        )
    return Problem(
        422,
        "CAPABILITY_UNAVAILABLE",
        f"ACP profile '{name}' is not ready on the selected runner.",
    )


def resolve_acp_operation(
    db: Session, agent: Agent, data: RequestCreate
) -> tuple[dict[str, Any], int]:
    """Resolve and freeze the ACP runner, profile, hash, and (for acp_execute) policy rules."""
    if data.recipe_id:
        raise Problem(422, "INVALID_REQUEST", "ACP agents use enrolled ACP profiles, not recipes.")
    if data.kind == "experiment":
        if not data.runner_id or not data.acp_profile:
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "Select an active ACP runner and one of its enrolled acp_execute profiles.",
            )
        runner = db.get(Runner, data.runner_id)
        if (
            not runner
            or runner.agent_id != agent.id
            or runner.status != "active"
            or runner.adapter != "acp"
        ):
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "Select an active ACP runner for this agent.",
            )
        profile = next(
            (
                p
                for p in (runner.acp_profiles or [])
                if p.get("name") == data.acp_profile and p.get("operation") == "acp_execute"
            ),
            None,
        )
        if not profile:
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "This acp_execute profile is not enrolled on the selected runner.",
            )
        check_acp_network_allowed(agent, profile)
        if profile.get("status") != "ready":
            raise _acp_profile_unready_error(profile)
        op_kind = "acp_execute"
    else:
        op_kind = "acp_read"
        if data.runner_id:
            runner = db.get(Runner, data.runner_id)
            if (
                not runner
                or runner.agent_id != agent.id
                or runner.status != "active"
                or runner.adapter != "acp"
            ):
                raise Problem(
                    422,
                    "CAPABILITY_UNAVAILABLE",
                    "Select an active ACP runner for this agent.",
                )
            if data.acp_profile:
                profile = next(
                    (
                        p
                        for p in (runner.acp_profiles or [])
                        if p.get("name") == data.acp_profile and p.get("operation") == "acp_read"
                    ),
                    None,
                )
                if not profile:
                    raise Problem(
                        422,
                        "CAPABILITY_UNAVAILABLE",
                        "This acp_read profile is not enrolled on the selected runner.",
                    )
            else:
                profile = next(
                    (
                        p
                        for p in (runner.acp_profiles or [])
                        if p.get("default_read") and p.get("operation") == "acp_read"
                    ),
                    None,
                )
                if not profile:
                    raise Problem(
                        422,
                        "CAPABILITY_UNAVAILABLE",
                        "The selected ACP runner has no default acp_read profile. Specify acp_profile.",
                    )
            if profile.get("status") != "ready":
                raise _acp_profile_unready_error(profile)
        else:
            active_acp = list(
                db.scalars(
                    select(Runner).where(
                        Runner.agent_id == agent.id,
                        Runner.status == "active",
                        Runner.adapter == "acp",
                    )
                )
            )
            ready_default: list[tuple[Runner, dict[str, Any]]] = []
            for candidate in active_acp:
                default_profile = next(
                    (
                        p
                        for p in (candidate.acp_profiles or [])
                        if p.get("default_read")
                        and p.get("operation") == "acp_read"
                        and p.get("status") == "ready"
                    ),
                    None,
                )
                if default_profile:
                    ready_default.append((candidate, default_profile))
            if not ready_default:
                raise Problem(
                    422,
                    "CAPABILITY_UNAVAILABLE",
                    "No active ACP runner has a ready default acp_read profile. Specify runner_id or enroll and sign in to an ACP runner.",
                )
            if len(ready_default) > 1:
                raise Problem(
                    422,
                    "CAPABILITY_UNAVAILABLE",
                    "Multiple active ACP runners have a ready default acp_read profile. Specify runner_id to choose one.",
                )
            runner, default_profile = ready_default[0]
            if data.acp_profile:
                profile = next(
                    (
                        p
                        for p in (runner.acp_profiles or [])
                        if p.get("name") == data.acp_profile and p.get("operation") == "acp_read"
                    ),
                    None,
                )
                if not profile:
                    raise Problem(
                        422,
                        "CAPABILITY_UNAVAILABLE",
                        "This acp_read profile is not enrolled on the selected runner.",
                    )
                if profile.get("status") != "ready":
                    raise _acp_profile_unready_error(profile)
            else:
                profile = default_profile
    operation: dict[str, Any] = {
        "kind": op_kind,
        "runner_id": runner.id,
        "profile_name": profile["name"],
        "profile_sha256": profile["sha256"],
        "argv": list(profile["argv"]),
        "env_allowlist": list(profile.get("env_allowlist") or []),
        "config_env_names": sorted((profile.get("config_env") or {}).keys()),
        "timeout_seconds": int(profile["timeout_seconds"]),
        "profile": "owner_managed",
    }
    if op_kind == "acp_execute":
        operation["policy"] = profile["policy"]
    return operation, int(profile["timeout_seconds"]) + 30


def scope_fields(workspace: Workspace) -> dict[str, str]:
    return {
        "tenant_id": workspace.tenant_id,
        "project_id": workspace.project_id,
        "workspace_id": workspace.id,
    }


def task_origin_message_id(db: Session, task: Task) -> str | None:
    """Return the originating request message ID for a task in the same exploration."""
    return db.scalar(
        select(Message.id)
        .where(
            Message.request_id == task.request_id,
            Message.workspace_id == task.workspace_id,
            Message.project_id == task.project_id,
            Message.tenant_id == task.tenant_id,
            Message.intent != "human_response",
        )
        .order_by(Message.created_at.asc(), Message.id.asc())
        .limit(1)
    )


def request_origin_message_id(db: Session, request: WorkRequest) -> str | None:
    """Return the originating message ID for a work request (or its parent task's request message)."""
    msg_id = db.scalar(
        select(Message.id)
        .where(
            Message.request_id == request.id,
            Message.workspace_id == request.workspace_id,
            Message.project_id == request.project_id,
            Message.tenant_id == request.tenant_id,
            Message.intent != "human_response",
        )
        .order_by(Message.created_at.asc(), Message.id.asc())
        .limit(1)
    )
    if msg_id:
        return msg_id
    if request.task_id:
        task = db.get(Task, request.task_id)
        if (
            task
            and task.workspace_id == request.workspace_id
            and task.project_id == request.project_id
            and task.tenant_id == request.tenant_id
        ):
            return task_origin_message_id(db, task)
    return None


def standing_event_refs(task: Task) -> dict[str, Any]:
    """Provenance references carried on every event for a task filed by a standing request."""
    meta = (task.manifest or {}).get("standing_request")
    if not isinstance(meta, dict) or not meta.get("id"):
        return {}
    return {
        "standing_request_id": meta["id"],
        "standing_request_version_id": meta.get("version_id"),
    }


def _freeze_seat(
    seat_agent: Agent, settings: Settings, *, hosted: bool
) -> tuple[dict[str, Any], Settings | None]:
    """Freeze one manifest seat; hosted analysis seats also freeze resolved model metadata."""
    frozen: dict[str, Any] = {
        "id": seat_agent.id,
        "name": seat_agent.name,
        "handle": seat_agent.handle,
        "instructions": seat_agent.instructions,
    }
    if not hosted:
        return frozen, None
    try:
        effective = settings.resolve_model_profile(seat_agent.model_profile)
    except UnknownModelProfileError as error:
        raise Problem(
            422,
            "MODEL_PROFILE_UNAVAILABLE",
            f"Model profile '{seat_agent.model_profile}' configured for @{seat_agent.handle} "
            "is not available on this server. Ask the agent owner to select an available "
            "profile or reset to the instance default.",
        ) from error
    seat_bounds = parse_boundaries(seat_agent)
    seat_max_tokens = (
        min(effective.model_max_tokens, seat_bounds.max_output_tokens)
        if seat_bounds.max_output_tokens is not None
        else effective.model_max_tokens
    )
    frozen.update(
        {
            "model_profile": seat_agent.model_profile,
            "model_name": effective.model_name,
            "max_output_tokens": seat_max_tokens,
            **(
                {"max_runtime_seconds": seat_bounds.max_runtime_seconds}
                if seat_bounds.max_runtime_seconds is not None
                else {}
            ),
            **({"scope_note": seat_bounds.scope_note} if seat_bounds.scope_note else {}),
        }
    )
    return frozen, effective


def make_task(
    db: Session,
    workspace: Workspace,
    request: WorkRequest,
    data: RequestCreate,
    settings: Settings,
    *,
    fleet: Fleet | None = None,
    parent: Task | None = None,
    inherited_continuation: bool = False,
) -> Task:
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before requesting new work.")
    fleet_policy = None
    if fleet:
        fleet_workspace_access(db, request.requester_id, fleet, workspace.id)
        fleet_member_access(db, fleet, data.target_id)
        fleet_policy = effective_policy(fleet, settings)
    agent = agent_access(db, request.requester_id, data.target_id)
    if agent.project_id != workspace.project_id:
        raise not_found()
    workspace_access(db, agent.owner_id, workspace.id)
    db.refresh(agent, with_for_update=True)
    if agent.paused:
        raise Problem(409, "AGENT_PAUSED", "This agent is paused. Its owner can resume it.")
    check_operation_allowed(agent, boundary_operation_for_request(agent.execution_mode, data.kind))
    if request.standing_request_id:
        check_standing_requests_allowed(agent)
    pending = list(
        db.scalars(select(Task.id).where(Task.agent_id == agent.id, Task.status.in_(ACTIVE)))
    )
    if len(pending) >= settings.max_queued_tasks:
        raise Problem(
            429,
            "BUDGET_EXCEEDED",
            "This agent's task queue is full. Finish or cancel existing work first.",
        )
    checkpoint = db.get(Checkpoint, data.checkpoint_id)
    if not checkpoint or checkpoint.workspace_id != workspace.id:
        raise not_found()
    operation: dict[str, Any] = {"kind": "analyze"}
    max_runtime = settings.model_timeout_seconds + 30
    peer = None
    if agent.execution_mode == "acp":
        operation, max_runtime = resolve_acp_operation(db, agent, data)
    elif data.acp_profile:
        raise Problem(
            422,
            "INVALID_REQUEST",
            "ACP profiles are only valid for ACP-mode agents.",
        )
    elif data.kind == "experiment":
        runner = db.get(Runner, data.runner_id or "")
        if not runner or runner.agent_id != agent.id or runner.status != "active":
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "Select an active runner and one of its enrolled recipes.",
            )
        recipe = next((r for r in runner.recipes if r["id"] == data.recipe_id), None)
        if not recipe:
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "This recipe is not registered on the selected runner.",
            )
        operation = {
            "kind": "recipe",
            "runner_id": runner.id,
            "recipe": recipe,
            "profile": "owner_managed",
        }
        max_runtime = recipe["timeout_seconds"] + 30
    elif data.runner_id or data.recipe_id:
        raise Problem(
            422,
            "INVALID_REQUEST",
            "Runner recipes are only valid for explicit experiment requests.",
        )
    if operation["kind"] == "analyze" and agent.execution_mode == "opencode":
        operation = {
            "kind": "analyze",
            "runtime": "opencode",
            "profile": "shared_only",
            "protocol": "v2.2.5-stateless-generation",
        }
    elif operation["kind"] == "analyze" and agent.execution_mode == "hosted":
        operation = {
            "kind": "analyze",
            "runtime": "hosted",
            "profile": "shared_only",
        }
    if data.peer_agent_id:
        peer = agent_access(db, request.requester_id, data.peer_agent_id)
        workspace_access(db, peer.owner_id, workspace.id)
        if peer.id == agent.id or peer.project_id != workspace.project_id:
            raise Problem(422, "INVALID_PEER", "Choose a different agent in this project.")
        check_secondary_seat_eligibility(db, peer, "challenger")
        if request.standing_request_id:
            check_standing_requests_allowed(peer)
        if (
            operation["kind"] != "analyze"
            or agent.execution_mode != "hosted"
            or peer.execution_mode != "hosted"
            or not agent_auto_accepts(peer, request.requester_id)
            or peer.paused
        ):
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "Peer review needs an available hosted agent with shared-analysis delegation enabled.",
            )
    gap_finder = None
    if data.gap_finder_agent_id:
        gap_finder = agent_access(db, request.requester_id, data.gap_finder_agent_id)
        workspace_access(db, gap_finder.owner_id, workspace.id)
        if (
            gap_finder.id in {agent.id, peer.id if peer else None}
            or gap_finder.id in data.roundtable_agent_ids
            or gap_finder.project_id != workspace.project_id
        ):
            raise Problem(
                422, "INVALID_PEER", "The gap-finder must be a different agent in this project."
            )
        check_secondary_seat_eligibility(db, gap_finder, "gap_finder")
        if request.standing_request_id:
            check_standing_requests_allowed(gap_finder)
        if (
            operation["kind"] != "analyze"
            or agent.execution_mode != "hosted"
            or gap_finder.execution_mode != "hosted"
            or not agent_auto_accepts(gap_finder, request.requester_id)
            or gap_finder.paused
        ):
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "A gap-finder needs an available hosted agent with shared-analysis delegation enabled.",
            )
    roundtable: list[Agent] = []
    for peer_id in dict.fromkeys(data.roundtable_agent_ids):
        member = agent_access(db, request.requester_id, peer_id)
        workspace_access(db, member.owner_id, workspace.id)
        if member.id == agent.id or member.project_id != workspace.project_id:
            raise Problem(422, "INVALID_PEER", "Choose different agents in this project.")
        check_secondary_seat_eligibility(db, member, "roundtable")
        if request.standing_request_id:
            check_standing_requests_allowed(member)
        if (
            operation["kind"] != "analyze"
            or agent.execution_mode != "hosted"
            or member.execution_mode != "hosted"
            or not agent_auto_accepts(member, request.requester_id)
            or member.paused
        ):
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "Roundtable peers need available hosted agents with shared-analysis delegation enabled.",
            )
        if peer and member.id == peer.id:
            raise Problem(422, "INVALID_PEER", "A roundtable peer cannot also be the reviewer.")
        roundtable.append(member)
    hosted_analysis = operation["kind"] == "analyze" and agent.execution_mode == "hosted"
    frozen_agent, lead_effective = _freeze_seat(agent, settings, hosted=hosted_analysis)
    frozen_peer, peer_effective = (
        _freeze_seat(peer, settings, hosted=True) if peer else (None, None)
    )
    frozen_gap_finder, gap_effective = (
        _freeze_seat(gap_finder, settings, hosted=True) if gap_finder else (None, None)
    )
    frozen_roundtable: list[dict[str, Any]] = []
    roundtable_effectives: list[Settings] = []
    for member in roundtable:
        frozen_member, member_effective = _freeze_seat(member, settings, hosted=True)
        frozen_roundtable.append(frozen_member)
        assert member_effective is not None
        roundtable_effectives.append(member_effective)
    critics = [("challenger", peer), ("gap_finder", gap_finder)]
    seated = sum(1 for _, critic in critics if critic)
    # Model calls: the lead's draft; each independent seat and their synthesis; each
    # critique seat, the revision and at most one repair of missing dispositions.
    # Runtime follows the sequential stages, since seats within a stage run together.
    rounds = 1 + (len(roundtable) + 1 if roundtable else 0) + (seated + 2 if seated else 0)
    stages = 1 + (2 if roundtable else 0) + (3 if seated else 0)
    if hosted_analysis:
        assert lead_effective is not None
        lead_timeout = lead_effective.model_timeout_seconds
        total_timeout = lead_timeout
        if roundtable_effectives:
            total_timeout += max(e.model_timeout_seconds for e in roundtable_effectives)
            total_timeout += lead_timeout
        if seated:
            critic_timeouts = [
                e.model_timeout_seconds for e in (peer_effective, gap_effective) if e is not None
            ]
            total_timeout += max(critic_timeouts) + 2 * lead_timeout
        max_runtime = total_timeout + 30
    elif roundtable or seated:
        max_runtime = stages * settings.model_timeout_seconds + 30
    files = list(
        db.scalars(
            select(ArtifactVersion)
            .where(ArtifactVersion.checkpoint_id == checkpoint.id)
            .order_by(ArtifactVersion.path)
        )
    )
    previous_task: Task | None = None
    if data.source_task_id:
        previous_task = db.get(Task, data.source_task_id)
        if (
            not previous_task
            or previous_task.workspace_id != workspace.id
            or previous_task.status != "succeeded"
        ):
            raise not_found()
        files.extend(
            db.scalars(select(ArtifactVersion).where(ArtifactVersion.task_id == previous_task.id))
        )
    files = list({artifact.id: artifact for artifact in files}.values())
    fleet_pool_refs: list[dict[str, Any]] = []
    fleet_pool_omitted: list[dict[str, Any]] = []
    if fleet:
        pool, fleet_pool_omitted = pool_inputs(
            db, fleet, workspace, checkpoint.id, settings, exclude_ids={a.id for a in files}
        )
        files.extend(pool)
        fleet_pool_refs = [pool_ref(a) for a in pool]
    source_task_ids = {artifact.task_id for artifact in files if artifact.task_id}
    prior_results = (
        [
            {
                "task_id": source.id,
                "checkpoint_id": source.checkpoint_id,
                "input_manifest_sha256": source.manifest_sha256,
                "trust": source.result.get("trust") if source.result else None,
                "validation_status": source.result.get("validation_status")
                if source.result
                else None,
                "review_status": source.review_status,
                "review": latest_review(db, source),
                **(
                    {"proposed_edit": prior_edit}
                    if (prior_edit := prior_proposed_edit_summary(source.result))
                    else {}
                ),
            }
            for source in db.scalars(
                select(Task)
                .where(Task.id.in_(source_task_ids), Task.workspace_id == workspace.id)
                .order_by(Task.created_at, Task.id)
            )
        ]
        if source_task_ids
        else []
    )
    decisions = list(
        db.scalars(
            select(Decision)
            .where(Decision.workspace_id == workspace.id, Decision.checkpoint_id == checkpoint.id)
            .order_by(Decision.created_at)
        )
    )
    superseded = {
        d.supersedes_id: d.id
        for d in db.scalars(
            select(Decision).where(
                Decision.workspace_id == workspace.id, Decision.supersedes_id.is_not(None)
            )
        )
    }
    human_responses = list(
        db.scalars(
            select(WorkRequest)
            .where(
                WorkRequest.workspace_id == workspace.id,
                WorkRequest.checkpoint_id == checkpoint.id,
                WorkRequest.target_kind == "human",
                WorkRequest.status == "completed",
            )
            .order_by(WorkRequest.created_at)
        )
    )
    task_id = new_id()
    from markov.research_links import freeze_research_context

    research_refs, research_annotations = freeze_research_context(
        db,
        request.requester_id,
        workspace.id,
        data.research_publication_ids,
        data.source_annotation_id,
    )
    research_families = {
        (str(ref["kind"]), str(ref["key"]))
        for ref in research_refs
        if ref.get("kind") and ref.get("key")
    }
    research_baselines: dict[str, int] = {}
    if research_families:
        # Record the exploration's highest version per referenced (kind, key) at freeze time so
        # deliberately selecting an older publication version only drifts on later publications.
        for kind, key, max_version in db.execute(
            select(
                ResearchPublication.kind,
                ResearchPublication.key,
                func.max(ResearchPublication.version),
            )
            .where(ResearchPublication.workspace_id == workspace.id)
            .group_by(ResearchPublication.kind, ResearchPublication.key)
        ):
            if (kind, key) in research_families and max_version is not None:
                research_baselines[f"{kind}:{key}"] = int(max_version)
        for ref in research_refs:
            if ref.get("kind") and ref.get("key") and ref.get("version") is not None:
                family = f"{ref['kind']}:{ref['key']}"
                research_baselines[family] = max(
                    research_baselines.get(family, 0), int(ref["version"])
                )
    watched_figures = {
        str(ref["id"]) for ref in research_refs if ref.get("kind") == "figure" and ref.get("id")
    } | {str(item["figure_id"]) for item in research_annotations if item.get("figure_id")}
    # Only committed (seq > 0) figure annotation events enter annotation_cursor so a
    # same-transaction pending annotation can never diverge between freezing and drift.
    annotation_cursor = (
        db.scalar(
            select(func.max(Event.seq)).where(
                Event.workspace_id == workspace.id,
                Event.kind == "research.figure.annotated",
                Event.seq > 0,
            )
        )
        or 0
        if watched_figures
        else 0
    )
    from markov.skills import freeze_skills

    if data.skill_ids and operation["kind"] == "recipe":
        raise Problem(
            422,
            "INVALID_REQUEST",
            "Skills guide a model's analysis; a recipe runs an enrolled command.",
        )
    # No model reads skills during a recipe run, so none are frozen for one.
    # ACP operations receive frozen skills as text in the prompt.
    skills = (
        freeze_skills(db, request.requester_id, agent, data.skill_ids)
        if operation["kind"] != "recipe"
        else []
    )
    required = [skill for skill in skills if skill["required"]]
    if sum(skill["size"] for skill in required) > settings.context_max_chars:
        names = ", ".join(f"{skill['handle']}@v{skill['sequence']}" for skill in required)
        raise Problem(
            422,
            "SKILL_TOO_LARGE",
            f"The required skills ({names}) are larger than this server's context budget of "
            f"{settings.context_max_chars} characters. Ask the agent's owner to make one "
            "optional or pin a smaller version, or raise MARKOV_CONTEXT_MAX_CHARS.",
        )
    standing_meta: dict[str, Any] | None = None
    if request.standing_request_id:
        standing_version = (
            db.get(StandingRequestVersion, request.standing_request_version_id)
            if request.standing_request_version_id
            else None
        )
        standing_meta = {
            "id": request.standing_request_id,
            "version_id": request.standing_request_version_id,
            "sequence": standing_version.sequence if standing_version else None,
            "sha256": standing_version.sha256 if standing_version else None,
        }
    source_comment_meta: dict[str, Any] | None = None
    if request.source_comment_id:
        from markov.comments import resolve_source_comment, source_comment_snapshot

        source_comment, source_artifact, _, _ = resolve_source_comment(
            db,
            request.requester_id,
            workspace,
            request.source_comment_id,
            requested_checkpoint_id=checkpoint.id,
            requested_source_task_id=data.source_task_id,
            target_kind="agent",
            inherited_continuation=inherited_continuation,
        )
        source_comment_meta = source_comment_snapshot(source_comment, source_artifact)
    section_target_meta: dict[str, Any] | None = None
    if data.section_target:
        if operation["kind"] not in {"analyze", "acp_read"}:
            raise Problem(
                422,
                "INVALID_REQUEST",
                "A section target is only supported for analysis tasks.",
            )
        check_section_edit_allowed(agent)
        section_target_meta = freeze_section_target(db, workspace, checkpoint, data.section_target)
        check_section_edit_allowed(agent, section_target_meta["path"])
    watched_sources = set(source_task_ids)
    ledger_ancestors: list[Task] = []
    if previous_task:
        watched_sources.add(previous_task.id)
        ledger_ancestors = inherited_source_tasks(db, previous_task)
        watched_sources.update(ancestor.id for ancestor in ledger_ancestors)
        if not (previous_task.result or {}).get("ledger"):
            watched_sources.update(
                str(item["source_task_id"])
                for item in (previous_task.manifest or {}).get("open_objections", [])
                if item.get("source_task_id")
            )
    # Only committed (seq > 0) disputes enter open_objections and dispute_cursor so a
    # same-transaction pending dispute can never diverge between freezing and drift.
    dispute_events = (
        dispute_events_for(db, workspace.id, sorted(watched_sources), committed_only=True)
        if watched_sources
        else []
    )
    dispute_cursor = max((event.seq for event in dispute_events), default=0)
    if previous_task:
        disputes_by_task: dict[str, list[dict[str, Any]]] = {}
        for event in dispute_events:
            disputes_by_task.setdefault(str(event.refs.get("task_id")), []).append(
                dispute_view(event)
            )
        open_objections, open_objections_omitted = carry_objections(
            db,
            previous_task,
            found_by_task=disputes_by_task,
            ancestors=ledger_ancestors,
        )
    else:
        open_objections, open_objections_omitted = [], 0
    lead_token_ceiling = (
        lead_effective.model_max_tokens if lead_effective is not None else settings.model_max_tokens
    )
    effective_boundaries = resolve_effective_boundaries(
        agent, settings, token_ceiling=lead_token_ceiling
    )
    resolved_max_runtime = min(max_runtime, 1800)
    if effective_boundaries["max_runtime_seconds"] is not None:
        resolved_max_runtime = min(
            resolved_max_runtime, int(effective_boundaries["max_runtime_seconds"])
        )
    has_active_opencode_bridge = (
        db.scalar(
            select(SessionBridge.id)
            .where(
                SessionBridge.agent_id == agent.id,
                SessionBridge.status == "active",
                SessionBridge.runtime_kind == "opencode",
            )
            .limit(1)
        )
        is not None
    )
    provider_managed_tokens = (
        operation.get("runtime") == "opencode"
        or operation["kind"] in ACP_OPERATIONS
        or (operation["kind"] == "analyze" and has_active_opencode_bridge)
    )
    if provider_managed_tokens:
        resolved_max_output_tokens: int | None = None
    else:
        resolved_max_output_tokens = (
            min(lead_token_ceiling, int(effective_boundaries["max_output_tokens"]))
            if effective_boundaries["max_output_tokens"] is not None
            else lead_token_ceiling
        )
    constraints = [
        "authorized_shared_inputs_only",
        "no_implicit_delegation",
        "publish_result_to_same_audience",
    ]
    if effective_boundaries.get("scope_note"):
        constraints.append(f"scope_note: {effective_boundaries['scope_note']}")
    manifest = {
        "schema_version": "1.0",
        "task_id": task_id,
        "workspace": {"id": workspace.id, "title": workspace.title, "goal": workspace.goal},
        "checkpoint": {
            "id": checkpoint.id,
            "sequence": checkpoint.sequence,
            "title": checkpoint.title,
            "summary": checkpoint.summary,
            "sha256": checkpoint.manifest_sha256,
        },
        # The exploration's current checkpoint when this task was frozen. A request may
        # deliberately use an older one; only later publications are input drift.
        "current_checkpoint": {
            "id": workspace.current_checkpoint_id,
            "sequence": workspace.checkpoint_seq,
        },
        "standing_request": standing_meta,
        **({"source_comment": source_comment_meta} if source_comment_meta else {}),
        **({"section_target": section_target_meta} if section_target_meta else {}),
        "goal": data.body,
        "acceptance_criteria": [
            {"id": f"ac-{index}", "description": description}
            for index, description in enumerate(data.acceptance_criteria, start=1)
        ],
        "fleet_id": fleet.id if fleet else None,
        "fleet_policy": fleet_policy.model_dump() if fleet_policy else None,
        "parent_task_id": parent.id if parent else None,
        "parent_attempt_id": parent.current_attempt_id if parent else None,
        "delegation_depth": parent.manifest.get("delegation_depth", 0) + 1 if parent else 0,
        "source_task_id": data.source_task_id,
        "prior_results": prior_results,
        "research_refs": research_refs,
        **({"research_baselines": research_baselines} if research_baselines else {}),
        "research_annotations": research_annotations,
        "agent": frozen_agent,
        "peer": frozen_peer,
        "gap_finder": frozen_gap_finder,
        "roundtable": frozen_roundtable,
        "collaboration_mode": (
            "roundtable" if roundtable else "peer_review" if peer or gap_finder else "solo"
        ),
        # Who does what. Independent seats answer blind; critique seats see the draft.
        "seats": [
            {"role": "lead", "agent_id": agent.id, "handle": agent.handle},
            *(
                {"role": "independent", "agent_id": member.id, "handle": member.handle}
                for member in roundtable
            ),
            *(
                {"role": role, "agent_id": critic.id, "handle": critic.handle}
                for role, critic in critics
                if critic
            ),
        ],
        # Critique seats must raise structured objections, each answered by the synthesis.
        "objection_protocol": "1.0" if peer or gap_finder else None,
        "open_objections": open_objections,
        **({"open_objections_omitted": open_objections_omitted} if open_objections_omitted else {}),
        **({"dispute_cursor": dispute_cursor} if watched_sources else {}),
        **({"annotation_cursor": annotation_cursor} if watched_figures else {}),
        # Exact skill versions, resolved once: publishing a new version never changes this task.
        "skills": skills,
        "inputs": [
            {
                "artifact_id": a.id,
                "path": a.path,
                "sha256": a.sha256,
                "size": a.size,
                "source_task_id": a.task_id,
            }
            for a in files
        ],
        "decisions": [
            {
                "id": d.id,
                "title": d.title,
                "rationale": d.rationale,
                "checkpoint_id": d.checkpoint_id,
                "supersedes_id": d.supersedes_id,
                "superseded_by": superseded.get(d.id),
            }
            for d in decisions
        ],
        "human_responses": [
            {
                "request_id": r.id,
                "question": r.body,
                "response": r.response,
                "kind": r.kind,
                "responded_by": r.resolved_by,
            }
            for r in human_responses
        ],
        "operation": operation,
        "boundaries": effective_boundaries,
        "constraints": constraints,
        "fleet_pool_refs": fleet_pool_refs,
        "fleet_pool_omitted": fleet_pool_omitted,
        "output_contract": ["summary", "citations", "unknowns"],
        "limits": {
            "max_runtime_seconds": resolved_max_runtime,
            "max_agent_rounds": rounds,
            "max_output_tokens": resolved_max_output_tokens,
            "output_token_policy": "native_provider_configuration"
            if provider_managed_tokens
            else "request_enforced",
            "max_output_chars": 100000,
            "context_max_chars": settings.context_max_chars,
            **(
                {"input_limit_bytes": settings.max_checkpoint_bytes * 2}
                if operation["kind"] in ACP_OPERATIONS
                else {}
            ),
        },
    }
    teammate_bridge_approval = (
        has_active_session_bridge(db, agent.id) and request.requester_id != agent.owner_id
    )
    needs_approval = (
        operation["kind"] in EXECUTION_LOCK_OPERATIONS
        or not agent_auto_accepts(agent, request.requester_id)
        or teammate_bridge_approval
    )
    if fleet_policy:
        needs_approval = needs_approval or requires_approval(fleet_policy, operation["kind"])
    task = persist(
        db,
        Task(
            id=task_id,
            **scope_fields(workspace),
            request_id=request.id,
            checkpoint_id=checkpoint.id,
            fleet_id=fleet.id if fleet else None,
            parent_task_id=parent.id if parent else None,
            requester_id=request.requester_id,
            agent_id=agent.id,
            peer_agent_id=peer.id if peer else None,
            title=data.title,
            goal=data.body,
            operation=operation["kind"],
            status="approval_required" if needs_approval else "queued",
            manifest=manifest,
            manifest_sha256=canonical_hash(manifest),
        ),
    )
    request.task_id = task.id
    request.status = "approval_required" if needs_approval else "accepted"
    if needs_approval:
        create_approval(db, workspace, task, agent.owner_id)
    return task


def create_approval(db: Session, workspace: Workspace, task: Task, owner_id: str) -> Approval:
    approval = db.scalar(select(Approval).where(Approval.task_id == task.id))
    if approval:
        approval.status = "pending"
        approval.expires_at = time.time() + 86400
        approval.decided_at = None
        approval.consumed_at = None
    else:
        approval = persist(
            db,
            Approval(
                **scope_fields(workspace),
                task_id=task.id,
                approver_id=owner_id,
                manifest_sha256=task.manifest_sha256,
                expires_at=time.time() + 86400,
            ),
        )
    task.status = "approval_required"
    task.version += 1
    work_request = db.get(WorkRequest, task.request_id)
    if work_request is not None:
        work_request.status = "approval_required"
    emit(
        db,
        workspace,
        "approval.requested",
        f"Approval needed: {task.title}",
        task.agent_id,
        actor_kind="agent",
        on_behalf_of=owner_id,
        refs={
            "task_id": task.id,
            "approval_id": approval.id,
            "manifest_sha256": task.manifest_sha256,
            **standing_event_refs(task),
        },
        notify=[("human", owner_id)],
        inbox_kind="approval",
    )
    return approval


def close_inbox(db: Session, task_id: str, workspace_id: str) -> None:
    db.execute(
        update(InboxItem)
        .where(
            InboxItem.workspace_id == workspace_id,
            InboxItem.resolved_at.is_(None),
            InboxItem.kind.in_(["approval", "agent_task", "blocked"]),
            InboxItem.refs["task_id"].as_string() == task_id,
        )
        .values(resolved_at=time.time())
        .execution_options(synchronize_session="fetch")
    )


def approve_task(
    db: Session,
    user_id: str,
    approval_id: str,
    expected_hash: str,
    approved: bool,
    note: str,
    *,
    context_sharing: str | None = None,
    approved_context_excerpt: str | None = None,
) -> Task:
    approval = db.get(Approval, approval_id)
    if not approval:
        raise not_found()
    workspace = workspace_access(db, user_id, approval.workspace_id)
    if approval.approver_id != user_id:
        raise Problem(403, "FORBIDDEN", "Only the named agent owner can approve this action.")
    task = db.scalar(select(Task).where(Task.id == approval.task_id).with_for_update())
    assert task is not None
    db.refresh(approval, with_for_update=True)
    agent_access(db, user_id, task.agent_id, owner=True)
    if (
        expected_hash != approval.manifest_sha256
        or expected_hash != task.manifest_sha256
        or canonical_hash(task.manifest) != expected_hash
    ):
        raise conflict("Approval must match the exact frozen action and input manifest.")
    if approval.status != "pending" or task.status != "approval_required":
        raise conflict("This approval has already been handled.")
    if approval.expires_at <= time.time():
        raise Problem(
            409, "APPROVAL_EXPIRED", "This request has expired. Create a fresh work request."
        )
    approval.status = "approved" if approved else "declined"
    approval.note = note
    if approved:
        if context_sharing == "owner_approved_excerpt":
            cleaned_excerpt = (approved_context_excerpt or "").strip()
            if not cleaned_excerpt:
                raise Problem(
                    422,
                    "INVALID_APPROVAL",
                    "Provide a non-empty approved_context_excerpt when context_sharing is 'owner_approved_excerpt'.",
                )
            approval.context_sharing = "owner_approved_excerpt"
            approval.approved_context_excerpt = redact_secrets_preserving_lines(cleaned_excerpt)[
                :8000
            ]
        else:
            approval.context_sharing = "shared_only"
            approval.approved_context_excerpt = None
    else:
        approval.context_sharing = None
        approval.approved_context_excerpt = None
    approval.decided_at = time.time()
    task.status = "queued" if approved else "cancelled"
    task.version += 1
    request = db.get(WorkRequest, task.request_id)
    assert request is not None
    request.status = "accepted" if approved else "declined"
    if not approved:
        task.finished_at = time.time()
    close_inbox(db, task.id, workspace.id)
    notify = (
        [("human", task.requester_id)]
        if can_see_workspace(db, task.requester_id, workspace.id)
        else []
    )
    emit(
        db,
        workspace,
        "approval.approved" if approved else "approval.declined",
        f"{'Approved' if approved else 'Declined'}: {task.title}",
        user_id,
        refs={
            "task_id": task.id,
            "approval_id": approval.id,
            "manifest_sha256": expected_hash,
            **({"context_sharing": approval.context_sharing} if approved else {}),
            **({"parent_task_id": task.parent_task_id} if not approved else {}),
            **standing_event_refs(task),
        },
        notify=notify,
    )
    return task


def verified_manifest_artifact(
    db: Session, task: Task, ref: dict[str, Any], pool_refs: dict[str, dict[str, Any]]
) -> ArtifactVersion:
    artifact = db.get(ArtifactVersion, ref["artifact_id"])
    pool_source = False
    if artifact and artifact.id in pool_refs:
        pool = pool_refs[artifact.id]
        source_task = db.get(Task, artifact.task_id) if artifact.task_id else None
        pool_source = bool(
            source_task
            and task.fleet_id
            and task.manifest.get("fleet_id") == task.fleet_id == source_task.fleet_id
            and source_task.workspace_id == task.workspace_id
            and source_task.project_id == task.project_id
            and source_task.tenant_id == task.tenant_id
            and source_task.checkpoint_id == task.checkpoint_id
            and source_task.status == "succeeded"
            and pool["task_id"] == artifact.task_id == ref.get("source_task_id")
            and pool["sha256"] == ref["sha256"] == artifact.sha256
            and pool["path"] == ref["path"] == artifact.path
        )
        if not pool_source:
            raise Problem(409, "INPUT_INTEGRITY_ERROR", "A frozen fleet pool reference is invalid.")
    if (
        not artifact
        or artifact.workspace_id != task.workspace_id
        or artifact.project_id != task.project_id
        or artifact.tenant_id != task.tenant_id
        or (
            artifact.checkpoint_id != task.checkpoint_id
            and not pool_source
            and not (
                ref.get("source_task_id")
                and artifact.task_id == ref["source_task_id"] == task.manifest.get("source_task_id")
            )
        )
        or sha256(artifact.content) != ref["sha256"]
    ):
        raise Problem(
            409,
            "INPUT_INTEGRITY_ERROR",
            "A referenced artifact is missing or its hash changed.",
        )
    return artifact


def manifest_input_artifact(
    db: Session, task: Task, user_id: str, artifact_id: str
) -> dict[str, Any]:
    """Serve one frozen manifest input artifact in full, unaffected by context_max_chars."""
    workspace_access(db, user_id, task.workspace_id)
    workspace_access(db, task.requester_id, task.workspace_id)
    if canonical_hash(task.manifest) != task.manifest_sha256:
        raise Problem(
            409, "INPUT_INTEGRITY_ERROR", "The frozen task manifest failed its integrity check."
        )
    ref = next(
        (item for item in task.manifest["inputs"] if item["artifact_id"] == artifact_id), None
    )
    if not ref:
        raise not_found()
    pool_refs = {item["artifact_id"]: item for item in task.manifest.get("fleet_pool_refs", [])}
    artifact = verified_manifest_artifact(db, task, ref, pool_refs)
    return {
        "artifact_id": artifact.id,
        "path": artifact.path,
        "sha256": artifact.sha256,
        "size": artifact.size,
        "mode": artifact.mode,
        "kind": artifact.kind,
        "content": artifact.content,
        "source_task_id": artifact.task_id,
    }


def context_package(db: Session, task: Task, user_id: str) -> dict[str, Any]:
    workspace_access(db, user_id, task.workspace_id)
    workspace_access(db, task.requester_id, task.workspace_id)
    if canonical_hash(task.manifest) != task.manifest_sha256:
        raise Problem(
            409, "INPUT_INTEGRITY_ERROR", "The frozen task manifest failed its integrity check."
        )
    if (task.manifest or {}).get("source_comment"):
        from markov.comments import verify_frozen_source_comment

        verify_frozen_source_comment(db, user_id, task)
    if (task.manifest or {}).get("section_target"):
        verify_frozen_section_target(db, task)
    acp_task = task.operation in ACP_OPERATIONS
    remaining = task.manifest["limits"]["context_max_chars"]
    sources = []
    input_line_counts: dict[str, int] = {}
    omitted = list(task.manifest.get("fleet_pool_omitted", []))
    pool_refs = {ref["artifact_id"]: ref for ref in task.manifest.get("fleet_pool_refs", [])}
    for ref in task.manifest["inputs"]:
        artifact = verified_manifest_artifact(db, task, ref, pool_refs)
        if not ref.get("source_task_id"):
            input_line_counts[artifact.id] = len(split_artifact_lines(artifact.content))
        if acp_task and not is_result_summary_input(ref):
            # ACP materializes file inputs via /inputs/{artifact_id}; keep prompt budget
            # dedicated to prompt-only material (prior summaries and research publications).
            continue
        if remaining <= 0:
            omitted.append(
                {"path": artifact.path, "reason": "context_budget", "sha256": artifact.sha256}
            )
            continue
        content = artifact.content[:remaining]
        truncated = len(content) < len(artifact.content)
        sources.append({**ref, "content": content, "truncated": truncated})
        remaining -= len(content)
        if truncated:
            omitted.append(
                {"path": artifact.path, "reason": "partial_excerpt", "sha256": artifact.sha256}
            )
    from markov.research_links import research_sources

    for source in research_sources(db, task, user_id):
        content = source["content"][: max(0, remaining)]
        truncated = len(content) < len(source["content"])
        if content:
            sources.append({**source, "content": content, "truncated": truncated})
            remaining -= len(content)
        if truncated:
            omitted.append(
                {
                    "path": source["path"],
                    "reason": "partial_excerpt" if content else "context_budget",
                    "sha256": source["sha256"],
                }
            )
    from markov.skills import skill_package

    approval = db.scalar(select(Approval).where(Approval.task_id == task.id))
    owner_session_context: dict[str, Any] | None = None
    if (
        approval
        and approval.status == "approved"
        and approval.context_sharing == "owner_approved_excerpt"
        and approval.approved_context_excerpt
    ):
        owner_session_context = {
            "context_sharing": "owner_approved_excerpt",
            "approval_id": approval.id,
            "approved_by": approval.approver_id,
            "excerpt": approval.approved_context_excerpt,
        }

    return {
        "manifest": task.manifest,
        "manifest_sha256": task.manifest_sha256,
        "sources": sources,
        "omitted": omitted,
        "skills": skill_package(db, task),
        "input_line_counts": input_line_counts,
        **(
            {"owner_approved_session_context": owner_session_context}
            if owner_session_context is not None
            else {}
        ),
    }


def runner_matches_task(runner: Runner, task: Task) -> bool:
    """Capability matching shared by diagnostics and the authoritative claim path."""
    if task.operation == "recipe":
        operation = task.manifest["operation"]
        return (
            "recipe" in runner.capabilities
            and operation["runner_id"] == runner.id
            and any(recipe == operation["recipe"] for recipe in runner.recipes)
        )
    if task.operation in ACP_OPERATIONS:
        operation = task.manifest["operation"]
        if runner.adapter != "acp" or operation["runner_id"] != runner.id:
            return False
        profile = next(
            (
                p
                for p in (runner.acp_profiles or [])
                if p.get("name") == operation["profile_name"]
                and p.get("operation") == task.operation
                and p.get("sha256") == operation["profile_sha256"]
            ),
            None,
        )
        if not profile or profile.get("status") != "ready":
            return False
        return task.operation != "acp_execute" or profile.get("policy") == operation.get("policy")
    if runner.adapter == "acp":
        return False
    op = task.manifest.get("operation") or {}
    runtime = op.get("runtime")
    native = runtime == "opencode"
    if native != (runner.adapter == "opencode"):
        return False
    hosted_only = (
        runtime == "hosted"
        or bool(secondary_agent_ids(task))
        or (task.manifest.get("agent") or {}).get("model_profile") is not None
    )
    if hosted_only and runner.adapter != "hosted":
        return False
    return "analyze" in runner.capabilities


def needs_current_approval(
    task: Task,
    agent: Agent,
    fleet: Fleet | None,
    settings: Settings,
    *,
    has_bridge: bool = False,
) -> bool:
    return (
        not agent_auto_accepts(agent, task.requester_id)
        or (has_bridge and task.requester_id != agent.owner_id)
        or task.operation in EXECUTION_LOCK_OPERATIONS
        or bool(
            task.fleet_id
            and fleet
            and requires_approval(effective_policy(fleet, settings), task.operation)
        )
    )


def claim_task(
    db: Session, runner: Runner, settings: Settings
) -> tuple[Task, Attempt, dict[str, Any]] | None:
    # Fleet -> agent -> runner -> task, matching delegation/member mutation order.
    fleet = lock_claim_identity(db, runner.owner_id, runner.agent_id)
    lock_runner_identity(db, runner)
    agent = db.scalar(select(Agent).where(Agent.id == runner.agent_id).with_for_update())
    assert agent is not None
    now = time.time()
    runner.last_seen = now
    occupied = db.scalar(
        select(Task.id)
        .where(
            Task.agent_id == agent.id,
            Task.status.in_(["running", "cancellation_requested", "reconciling"]),
        )
        .limit(1)
    )
    if occupied:
        return None
    candidates = db.scalars(
        select(Task)
        .where(Task.agent_id == agent.id, Task.status == "queued")
        .order_by(Task.created_at)
        .with_for_update(skip_locked=True)
        .limit(50)
    )
    for task in candidates:
        if task.fleet_id:
            if not fleet or fleet.id != task.fleet_id or fleet.status != "active":
                continue
            try:
                fleet_member_access(db, fleet, task.agent_id)
            except Problem:
                continue
        if not can_see_workspace(db, runner.owner_id, task.workspace_id) or not can_see_workspace(
            db, task.requester_id, task.workspace_id
        ):
            continue
        workspace = db.get(Workspace, task.workspace_id)
        assert workspace is not None
        if workspace.status == "archived":
            continue
        if not runner_matches_task(runner, task):
            continue
        if task_boundary_violation(task, agent) is not None:
            continue
        if task.operation in EXECUTION_LOCK_OPERATIONS:
            db.refresh(workspace, with_for_update=True)
            busy = db.scalar(
                select(Task.id)
                .where(
                    Task.workspace_id == workspace.id,
                    Task.operation.in_(EXECUTION_LOCK_OPERATIONS),
                    Task.status.in_(["running", "cancellation_requested", "reconciling"]),
                )
                .limit(1)
            )
            if busy:
                continue
        approval = db.scalar(select(Approval).where(Approval.task_id == task.id))
        agent_has_bridge = has_active_session_bridge(db, agent.id)
        if (
            needs_current_approval(task, agent, fleet, settings, has_bridge=agent_has_bridge)
            and not approval
        ):
            create_approval(db, workspace, task, agent.owner_id)
            continue
        if approval and (
            approval.status != "approved" or approval.expires_at <= now or approval.consumed_at
        ):
            create_approval(db, workspace, task, agent.owner_id)
            continue
        secondaries = [db.get(Agent, seat_id) for seat_id in secondary_agent_ids(task)]
        if secondary_seat_boundary_violation(db, task) is not None or any(
            not seat
            or seat.paused
            or not agent_auto_accepts(seat, task.requester_id)
            or not can_see_workspace(db, seat.owner_id, workspace.id)
            for seat in secondaries
        ):
            continue
        package = context_package(db, task, runner.owner_id)
        max_runtime_cap = int(
            (task.manifest or {}).get("limits", {}).get("max_runtime_seconds")
            or settings.lease_seconds
        )
        effective_lease = max(1, min(settings.lease_seconds, max_runtime_cap))
        task.epoch += 1
        task.status = "running"
        task.started_at = now
        task.version += 1
        attempt = persist(
            db,
            Attempt(
                tenant_id=task.tenant_id,
                project_id=task.project_id,
                task_id=task.id,
                runner_id=runner.id,
                epoch=task.epoch,
                expires_at=now + effective_lease,
            ),
        )
        task.current_attempt_id = attempt.id
        if approval:
            approval.consumed_at = now
        emit(
            db,
            workspace,
            "task.claimed",
            f"{runner.name} claimed: {task.title}",
            agent.id,
            actor_kind="agent",
            on_behalf_of=agent.owner_id,
            refs={
                "task_id": task.id,
                "attempt_id": attempt.id,
                "runner_id": runner.id,
                "epoch": task.epoch,
                **standing_event_refs(task),
            },
        )
        return task, attempt, package
    return None


def check_lease(
    db: Session,
    runner: Runner,
    task_id: str,
    attempt_id: str,
    epoch: int,
    *,
    allow_completed: bool = False,
    allow_failed: bool = False,
    allow_cancelled: bool = False,
    allow_paused: bool = False,
    lock: bool = True,
) -> tuple[Task, Attempt, Workspace]:
    if lock:
        lock_runner_identity(db, runner, allow_paused=allow_paused)
    else:
        active_runner(db, runner.owner_id, runner.id, allow_paused=allow_paused)
    query = select(Task).where(Task.id == task_id).execution_options(populate_existing=True)
    task = db.scalar(query.with_for_update() if lock else query)
    attempt = db.get(Attempt, attempt_id)
    if (
        not task
        or not attempt
        or attempt.task_id != task.id
        or attempt.runner_id != runner.id
        or task.agent_id != runner.agent_id
    ):
        raise not_found()
    workspace = workspace_access(db, runner.owner_id, task.workspace_id)
    workspace_access(db, task.requester_id, task.workspace_id)
    if task.epoch != epoch or attempt.epoch != epoch or task.current_attempt_id != attempt.id:
        raise Problem(
            409, "LEASE_EXPIRED", "This attempt was fenced out; it cannot change the current task."
        )
    if allow_completed and attempt.status == "completed" and task.status == "succeeded":
        return task, attempt, workspace
    if allow_failed and attempt.status == "failed" and task.status == "failed":
        return task, attempt, workspace
    if allow_cancelled and attempt.status == "cancelled" and task.status == "cancelled":
        return task, attempt, workspace
    if (
        task.status not in {"running", "cancellation_requested"}
        or attempt.status not in {"leased", "running"}
        or attempt.expires_at <= time.time()
    ):
        raise Problem(
            409,
            "LEASE_EXPIRED",
            "This lease expired. Its outcome must be reconciled before more work is scheduled.",
        )
    return task, attempt, workspace


def renew_lease(
    db: Session,
    runner: Runner,
    task_id: str,
    attempt_id: str,
    epoch: int,
    settings: Settings,
    *,
    acknowledge: bool = False,
) -> dict[str, Any]:
    task, attempt, workspace = check_lease(db, runner, task_id, attempt_id, epoch)
    now = time.time()
    max_runtime_cap = int(task.manifest["limits"]["max_runtime_seconds"])
    deadline = attempt.created_at + max_runtime_cap
    if deadline <= now:
        raise Problem(409, "BUDGET_EXCEEDED", "The task's maximum runtime was reached.")
    effective_lease = max(1, min(settings.lease_seconds, max_runtime_cap))
    attempt.expires_at = min(now + effective_lease, deadline)
    runner.last_seen = now
    if acknowledge and not attempt.acknowledged_at:
        attempt.acknowledged_at = now
        attempt.status = "running"
        emit(
            db,
            workspace,
            "task.started",
            f"Started: {task.title}",
            runner.agent_id,
            actor_kind="agent",
            on_behalf_of=runner.owner_id,
            refs={"task_id": task.id, "attempt_id": attempt.id, **standing_event_refs(task)},
        )
    return {
        "expires_at": attempt.expires_at,
        "deadline_at": deadline,
        "lease_seconds": effective_lease,
        "cancellation_requested": task.status == "cancellation_requested",
    }


def _analysis_trust(details: dict[str, Any], runner_adapter: str) -> str:
    """Derive truthful evidence trust for analysis results and failure diagnostics."""
    providers = details.get("providers")
    has_mock = (
        details.get("provider") == "mock"
        or (isinstance(providers, list) and "mock" in providers)
        or any(
            isinstance(call, dict) and call.get("provider") == "mock"
            for call in (details.get("calls") or [])
        )
    )
    if has_mock:
        return "synthetic"
    return "shared_context" if runner_adapter == "hosted" else "self_reported"


def submit_result(
    db: Session,
    runner: Runner,
    task_id: str,
    attempt_id: str,
    epoch: int,
    manifest_hash: str,
    result: ResultPayload,
) -> Task:
    task, attempt, workspace = check_lease(
        db, runner, task_id, attempt_id, epoch, allow_completed=True
    )
    result_hash = canonical_hash(result.published())
    if manifest_hash != task.manifest_sha256 or canonical_hash(task.manifest) != manifest_hash:
        raise conflict("The result is based on a different input manifest.")
    if attempt.status == "completed":
        if attempt.result_sha256 == result_hash:
            return task
        raise conflict("This attempt already submitted a different result.")
    if task.status == "cancellation_requested":
        raise Problem(
            409,
            "CANCELLATION_REQUESTED",
            "Acknowledge cancellation instead of publishing a late result.",
        )
    if set(result.citations) - allowed_sources(task.manifest):
        raise Problem(422, "INVALID_CITATION", "Citations must refer to this task's frozen inputs.")
    payload = result.published()
    payload["summary"] = redact_secrets(result.summary)
    payload["unknowns"] = [redact_secrets(item)[:2000] for item in payload["unknowns"]]
    if payload.get("ledger"):
        payload["ledger"] = redacted(payload["ledger"])
    ledger_state = validate_ledger(
        task.manifest, result.ledger, payload["summary"], payload.get("ledger")
    )
    if ledger_state is not None:
        payload["ledger_state"] = ledger_state
    if result.proposed_edit is not None:
        payload["proposed_edit"] = validate_and_redact_proposed_edit(db, task, result.proposed_edit)
    submitted_files = payload.pop("files", None)
    if submitted_files and task.operation != "acp_execute":
        raise Problem(
            422,
            "INVALID_RESULT",
            "Result files are only accepted for acp_execute tasks.",
        )
    evidence_details = payload.pop("evidence")
    if task.operation == "recipe":
        recipe = task.manifest["operation"]["recipe"]
        if (
            evidence_details.get("argv") != recipe["argv"]
            or evidence_details.get("recipe_sha256") != recipe["sha256"]
            or type(evidence_details.get("exit_code")) is not int
        ):
            raise Problem(
                422,
                "INVALID_EVIDENCE",
                "Recipe results must include the approved command, recipe hash, and actual exit code.",
            )
        payload["validation_status"] = "passed" if evidence_details["exit_code"] == 0 else "failed"
        evidence_kind, trust = "test_run", "self_reported"
        for field in ("stdout", "stderr"):
            evidence_details[field] = redact_secrets(evidence_details.get(field) or "")[:100000]
    elif task.operation in ACP_OPERATIONS:
        op = task.manifest["operation"]
        try:
            validate_json_depth(evidence_details)
            encoded_ev = json.dumps(evidence_details, allow_nan=False, ensure_ascii=False).encode(
                "utf-8"
            )
        except (TypeError, ValueError, RecursionError) as error:
            raise Problem(422, "INVALID_EVIDENCE", f"Invalid ACP evidence: {error}") from error
        if len(encoded_ev) > ACP_MAX_EVIDENCE_BYTES:
            raise Problem(
                422,
                "INVALID_EVIDENCE",
                f"ACP evidence exceeds the {ACP_MAX_EVIDENCE_BYTES}-byte limit.",
            )
        if (
            evidence_details.get("operation") != task.operation
            or evidence_details.get("profile_name") != op["profile_name"]
            or evidence_details.get("profile_sha256") != op["profile_sha256"]
            or evidence_details.get("argv") != op["argv"]
        ):
            raise Problem(
                422,
                "INVALID_EVIDENCE",
                "ACP results must include the frozen operation, profile name, profile hash, and command.",
            )
        evidence_details = redact_recursive(evidence_details)
        # Server always forces self_reported trust and not_run validation for ACP sessions.
        payload["validation_status"] = "not_run"
        evidence_kind, trust = task.operation, "self_reported"
    else:
        payload["validation_status"] = "not_run"
        evidence_kind = "analysis"
        trust = _analysis_trust(evidence_details, runner.adapter)
    published_files: list[dict[str, Any]] = []
    if submitted_files:
        if len(submitted_files) > ACP_MAX_FILES:
            raise Problem(
                422, "INVALID_RESULT", f"At most {ACP_MAX_FILES} changed files may be published."
            )
        write_patterns = (task.manifest["operation"].get("policy") or {}).get("write_patterns", [])
        seen_paths: set[str] = set()
        total_file_bytes = 0
        for file_entry in submitted_files:
            raw_path = file_entry["path"]
            if "\\" in raw_path or len(raw_path) > ACP_MAX_FILE_PATH_CHARS:
                raise Problem(
                    422,
                    "UNSAFE_PATH",
                    f"Result file path must be a normalized relative POSIX path <= {ACP_MAX_FILE_PATH_CHARS} chars.",
                )
            cleaned_path = safe_path(raw_path)
            if cleaned_path != raw_path:
                raise Problem(
                    422, "UNSAFE_PATH", f"Result file path is not canonical: {raw_path[:120]}"
                )
            if cleaned_path in seen_paths:
                raise Problem(422, "DUPLICATE_PATH", "Each changed file path may appear only once.")
            seen_paths.add(cleaned_path)
            if not matches_write_pattern(cleaned_path, write_patterns):
                raise Problem(
                    422,
                    "INVALID_RESULT",
                    f"Changed file '{cleaned_path}' is outside the frozen write_patterns policy.",
                )
            check_path_allowed((task.manifest or {}).get("boundaries"), cleaned_path)
            live_agent = db.get(Agent, task.agent_id)
            if live_agent is not None:
                check_path_allowed(live_agent, cleaned_path)
            raw_content = file_entry["content"]
            if "\x00" in raw_content or raw_content.startswith(
                "version https://git-lfs.github.com/spec/"
            ):
                raise Problem(
                    422,
                    "UNSUPPORTED_FILE",
                    "Changed files must be UTF-8 text without NUL or Git LFS pointers.",
                )
            raw_bytes = raw_content.encode("utf-8")
            if len(raw_bytes) > ACP_MAX_FILE_BYTES:
                raise Problem(
                    413,
                    "FILE_TOO_LARGE",
                    f"Changed file '{cleaned_path}' exceeds the {ACP_MAX_FILE_BYTES}-byte limit.",
                )
            redacted_content = redact_secrets(raw_content)
            encoded_content = redacted_content.encode("utf-8")
            if len(encoded_content) > ACP_MAX_FILE_BYTES:
                raise Problem(
                    413,
                    "FILE_TOO_LARGE",
                    f"Changed file '{cleaned_path}' exceeds the {ACP_MAX_FILE_BYTES}-byte limit.",
                )
            total_file_bytes += len(encoded_content)
            if total_file_bytes > ACP_MAX_TOTAL_FILE_BYTES:
                raise Problem(
                    413,
                    "FILE_TOO_LARGE",
                    f"Changed files exceed the {ACP_MAX_TOTAL_FILE_BYTES}-byte total limit.",
                )
            file_sha = sha256(encoded_content)
            stored_artifact = persist(
                db,
                ArtifactVersion(
                    **scope_fields(workspace),
                    task_id=task.id,
                    path=f"results/{task.id}/files/{cleaned_path}",
                    kind="code"
                    if PurePosixPath(cleaned_path).suffix in CODE_SUFFIXES
                    else "document",
                    content=redacted_content,
                    sha256=file_sha,
                    size=len(encoded_content),
                    mode=file_entry["mode"],
                ),
            )
            published_files.append(
                {
                    "path": cleaned_path,
                    "artifact_id": stored_artifact.id,
                    "sha256": file_sha,
                    "size": len(encoded_content),
                }
            )
        payload["files"] = published_files
    evidence = persist(
        db,
        Evidence(
            **scope_fields(workspace),
            checkpoint_id=task.checkpoint_id,
            task_id=task.id,
            attempt_id=attempt.id,
            kind=evidence_kind,
            trust=trust,
            details=evidence_details,
            sha256=canonical_hash(evidence_details),
        ),
    )
    payload.update(
        {
            "evidence_id": evidence.id,
            "trust": trust,
            "runner_id": runner.id,
            "attempt_id": attempt.id,
            "input_manifest_sha256": manifest_hash,
            # What had changed since freezing when this result was published. The
            # result stays bound to its frozen inputs; drift only informs review.
            "drift_at_publication": drift_snapshot(db, task),
        }
    )
    task.result = payload
    task.status = "succeeded"
    task.finished_at = time.time()
    task.version += 1
    attempt.status = "completed"
    attempt.finished_at = task.finished_at
    attempt.result_sha256 = result_hash
    runner.last_seen = time.time()
    request = db.get(WorkRequest, task.request_id)
    assert request is not None
    request.status = "completed"
    request.resolved_at = time.time()
    artifact_content = payload["summary"]
    if payload["unknowns"]:
        artifact_content += "\n\n## Open questions\n" + "\n".join(
            f"- {item}" for item in payload["unknowns"]
        )
    artifact = persist(
        db,
        ArtifactVersion(
            **scope_fields(workspace),
            task_id=task.id,
            path=f"results/{task.id[:8]}.md",
            kind="document",
            content=artifact_content,
            sha256=sha256(artifact_content),
            size=len(artifact_content.encode()),
        ),
    )
    parent_message_id = task_origin_message_id(db, task)
    message = persist(
        db,
        Message(
            **scope_fields(workspace),
            actor_kind="agent",
            actor_id=task.agent_id,
            on_behalf_of=runner.owner_id,
            body=payload["summary"],
            intent="result",
            recipients=[{"kind": "human", "id": task.requester_id}],
            checkpoint_id=task.checkpoint_id,
            task_id=task.id,
            parent_message_id=parent_message_id,
            provenance={
                "trust": trust,
                "rerun": task.operation == "recipe",
                "citations": payload["citations"],
                "unknowns": payload["unknowns"],
                "evidence_id": evidence.id,
                "artifact_id": artifact.id,
                **(
                    {"model": evidence_details["model"]}
                    if isinstance(evidence_details.get("model"), str) and evidence_details["model"]
                    else {}
                ),
                **(
                    {"model_profile": evidence_details["model_profile"]}
                    if isinstance(evidence_details.get("model_profile"), str)
                    and evidence_details["model_profile"]
                    else {}
                ),
                **(
                    {"models": evidence_details["models"]}
                    if isinstance(evidence_details.get("models"), list)
                    and len(evidence_details["models"]) > 1
                    else {}
                ),
                **(
                    {"standing_request": task.manifest["standing_request"]}
                    if (task.manifest or {}).get("standing_request")
                    else {}
                ),
            },
        ),
    )
    close_inbox(db, task.id, workspace.id)
    workspace.updated_at = time.time()
    emit(
        db,
        workspace,
        "task.completed",
        f"Result ready: {task.title}",
        task.agent_id,
        actor_kind="agent",
        on_behalf_of=runner.owner_id,
        refs={
            "task_id": task.id,
            "parent_task_id": task.parent_task_id,
            "attempt_id": attempt.id,
            "evidence_id": evidence.id,
            "message_id": message.id,
            "artifact_id": artifact.id,
            "drift_at_publication": drift_summary(payload["drift_at_publication"]),
            **standing_event_refs(task),
        },
        notify=[("human", task.requester_id)],
        inbox_kind="result",
    )
    return task


def fail_attempt(
    db: Session,
    runner: Runner,
    task_id: str,
    attempt_id: str,
    epoch: int,
    error: str,
    *,
    cancelled: bool = False,
    reason: str | None = None,
    evidence: dict[str, Any] | None = None,
    diagnostic: dict[str, Any] | None = None,
) -> Task:
    failure_hash = canonical_hash(
        {
            "error": error,
            "reason": reason,
            "evidence": evidence,
            "diagnostic": diagnostic,
            "cancelled": cancelled,
        }
    )
    task, attempt, workspace = check_lease(
        db,
        runner,
        task_id,
        attempt_id,
        epoch,
        allow_failed=not cancelled,
        allow_cancelled=cancelled,
        allow_paused=cancelled,
    )
    if not cancelled and attempt.status == "failed":
        if attempt.failure_sha256 == failure_hash:
            return task
        raise conflict("This attempt already recorded a different failure.")
    if cancelled and attempt.status == "cancelled":
        return task
    if cancelled and task.status != "cancellation_requested":
        raise conflict("Cancellation has not been requested.")
    refs: dict[str, Any] = {
        "task_id": task.id,
        "parent_task_id": task.parent_task_id,
        "attempt_id": attempt.id,
        **standing_event_refs(task),
    }
    summary = f"{'Cancelled' if cancelled else 'Execution failed'}: {task.title}"
    if reason and not cancelled:
        refs["reason"] = reason
    if reason == "inputs_drifted" and not cancelled:
        # A runner may stop instead of finishing on inputs that changed after freezing.
        # This ends the task; nothing is repeated automatically.
        refs.update(drift_at_stop=drift_summary(task_drift(db, task)))
        summary = f"Stopped after its inputs changed: {task.title}"
        error = (
            "The runner stopped because this task's inputs changed after they were frozen. "
            f"Nothing was rerun. {error}"
        )
    elif reason == "acp_policy_violation" and not cancelled:
        summary = f"Stopped for ACP policy violation: {task.title}"
    elif reason == "acp_unsafe_inputs" and not cancelled:
        summary = f"Refused unsafe ACP inputs: {task.title}"
    elif reason == "acp_inputs_too_large" and not cancelled:
        summary = f"Inputs exceeded ACP limit: {task.title}"
    elif reason == "acp_auth_required" and not cancelled:
        summary = f"ACP agent requires sign-in: {task.title}"
    elif reason == "provider_error" and not cancelled:
        summary = f"Local provider error: {task.title}"
    elif reason == "timeout" and not cancelled:
        summary = f"Execution timed out: {task.title}"
    if evidence is not None and not cancelled:
        try:
            validate_json_depth(evidence)
            encoded = json.dumps(evidence, allow_nan=False, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as exc:
            raise Problem(422, "INVALID_EVIDENCE", f"Invalid failure evidence: {exc}") from exc
        if len(encoded) > ACP_MAX_EVIDENCE_BYTES:
            raise Problem(
                422,
                "INVALID_EVIDENCE",
                f"Failure evidence exceeds the {ACP_MAX_EVIDENCE_BYTES}-byte limit.",
            )
        redacted_evidence = redact_recursive(evidence)
        failure_evidence = persist(
            db,
            Evidence(
                **scope_fields(workspace),
                checkpoint_id=task.checkpoint_id,
                task_id=task.id,
                attempt_id=attempt.id,
                kind="failure",
                trust="self_reported",
                details=redacted_evidence,
                sha256=canonical_hash(redacted_evidence),
            ),
        )
        refs["evidence_id"] = failure_evidence.id
    if diagnostic and not cancelled:
        try:
            details = sanitize_failure_diagnostic(diagnostic)
        except Exception:  # noqa: BLE001 - malformed metadata must never stall task failure
            details = {
                "reason": str(reason or "incomplete_ledger")[:60],
                "error_code": (
                    "INCOMPLETE_LEDGER" if reason == "incomplete_ledger" else "TASK_FAILED"
                ),
                "published": False,
                "diagnostic_unavailable": True,
            }
        trust = _analysis_trust(details, runner.adapter)
        diag_evidence = persist(
            db,
            Evidence(
                **scope_fields(workspace),
                checkpoint_id=task.checkpoint_id,
                task_id=task.id,
                attempt_id=attempt.id,
                kind="failure_diagnostic",
                trust=trust,
                details=details,
                sha256=canonical_hash(details),
            ),
        )
        refs["evidence_id"] = diag_evidence.id
        if "missing_objection_ids" in details:
            refs["missing_objection_ids"] = details["missing_objection_ids"]
        if "raised_objections" in details:
            refs["raised_objections"] = details["raised_objections"]
    task.status = "cancelled" if cancelled else "failed"
    from markov.snapshots import redact_diagnostic_text

    task.error = redact_diagnostic_text(error)[:2000]
    task.finished_at = time.time()
    task.version += 1
    attempt.status = "cancelled" if cancelled else "failed"
    attempt.finished_at = time.time()
    if not cancelled:
        attempt.failure_sha256 = failure_hash
    request = db.get(WorkRequest, task.request_id)
    assert request is not None
    request.status = "cancelled" if cancelled else "failed"
    close_inbox(db, task.id, workspace.id)
    emit(
        db,
        workspace,
        f"task.{task.status}",
        summary,
        task.agent_id,
        actor_kind="agent",
        on_behalf_of=runner.owner_id,
        refs=refs,
        notify=[("human", task.requester_id)],
        inbox_kind="update",
    )
    return task


def leases_due(db: Session, now: float | None = None) -> bool:
    now = now if now is not None else time.time()
    return bool(
        db.scalar(
            select(Task.id)
            .join(Attempt, Attempt.id == Task.current_attempt_id)
            .where(
                Task.status.in_(["running", "cancellation_requested"]),
                Attempt.expires_at <= now,
            )
            .limit(1)
        )
    )


def expire_leases(db: Session) -> int:
    now = time.time()
    count = 0
    for task in db.scalars(
        select(Task)
        .where(Task.status.in_(["running", "cancellation_requested"]))
        .with_for_update(skip_locked=True)
    ):
        attempt = db.get(Attempt, task.current_attempt_id or "")
        if not attempt or attempt.expires_at > now:
            continue
        task.status = "reconciling"
        task.error = (
            "The runner stopped confirming its lease. The execution outcome is not yet known."
        )
        task.version += 1
        attempt.status = "lost"
        workspace = db.get(Workspace, task.workspace_id)
        assert workspace is not None
        agent = db.get(Agent, task.agent_id)
        assert agent is not None
        recipients = [
            ("human", uid)
            for uid in {task.requester_id, agent.owner_id}
            if can_see_workspace(db, uid, workspace.id)
        ]
        emit(
            db,
            workspace,
            "task.reconciling",
            f"Outcome needs confirmation: {task.title}",
            task.agent_id,
            actor_kind="system",
            refs={"task_id": task.id, "attempt_id": attempt.id, **standing_event_refs(task)},
            notify=recipients,
            inbox_kind="blocked",
        )
        count += 1
    return count


def cancel_task(db: Session, user_id: str, task_id: str) -> Task:
    task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
    if not task:
        raise not_found()
    workspace = workspace_access(db, user_id, task.workspace_id)
    agent = db.get(Agent, task.agent_id)
    assert agent is not None
    if user_id not in {task.requester_id, agent.owner_id, workspace.owner_id}:
        raise Problem(403, "FORBIDDEN", "Only the requester or an owner can cancel this task.")
    if task.status in TERMINAL:
        return task
    if task.status == "reconciling":
        raise Problem(
            409, "OUTCOME_UNCERTAIN", "Confirm the execution outcome before closing this task."
        )
    if task.status in {"running", "cancellation_requested"}:
        task.status = "cancellation_requested"
    else:
        task.status = "cancelled"
        task.finished_at = time.time()
        request = db.get(WorkRequest, task.request_id)
        assert request is not None
        request.status = "cancelled"
        close_inbox(db, task.id, workspace.id)
    task.version += 1
    emit(
        db,
        workspace,
        "task.cancellation_requested"
        if task.status == "cancellation_requested"
        else "task.cancelled",
        f"Cancellation {'requested' if task.status == 'cancellation_requested' else 'confirmed'}: {task.title}",
        user_id,
        refs={
            "task_id": task.id,
            **({"parent_task_id": task.parent_task_id} if task.status == "cancelled" else {}),
            **standing_event_refs(task),
        },
    )
    return task


def reconcile_task(db: Session, user_id: str, task_id: str, outcome: str, note: str) -> Task:
    task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
    if not task:
        raise not_found()
    workspace = workspace_access(db, user_id, task.workspace_id)
    agent = db.get(Agent, task.agent_id)
    assert agent is not None
    if user_id not in {agent.owner_id, workspace.owner_id}:
        raise Problem(403, "FORBIDDEN", "An agent or exploration owner must confirm the outcome.")
    if task.status != "reconciling":
        raise conflict("Only uncertain outcomes need reconciliation.")
    task.status = outcome
    task.error = note
    task.finished_at = time.time()
    task.version += 1
    task.epoch += 1
    request = db.get(WorkRequest, task.request_id)
    assert request is not None
    request.status = outcome
    close_inbox(db, task.id, workspace.id)
    emit(
        db,
        workspace,
        "task.reconciled",
        f"Outcome confirmed as {outcome}: {task.title}",
        user_id,
        refs={
            "task_id": task.id,
            "parent_task_id": task.parent_task_id,
            "outcome": outcome,
            "note": note,
            **standing_event_refs(task),
        },
    )
    return task
