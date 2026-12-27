"""First-class server-enforced agent boundary validation, freezing, and runtime checks."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from markov.acp_contract import matches_write_pattern
from markov.config import Settings
from markov.errors import Problem
from markov.models import Agent, Task
from markov.objections import secondary_agent_ids
from markov.policy import has_active_session_bridge
from markov.schemas import AgentBoundaries, AgentOperation
from markov.snapshots import redact_secrets

DEFAULT_BOUNDARIES = AgentBoundaries()
DEFAULT_BOUNDARIES_DICT = DEFAULT_BOUNDARIES.model_dump()
INSTANCE_MAX_RUNTIME_SECONDS = 1800


def parse_boundaries(source: Agent | dict[str, Any] | None) -> AgentBoundaries:
    """Parse stored or frozen boundaries safely, defaulting legacy `{}` rows."""
    raw = source.boundaries if isinstance(source, Agent) else source
    if not raw:
        return DEFAULT_BOUNDARIES
    try:
        return AgentBoundaries.model_validate(raw)
    except ValidationError as error:
        raise Problem(
            409,
            "AGENT_BOUNDARY_INVALID",
            "This agent has invalid stored boundary settings. Ask its owner to update them.",
        ) from error


def boundaries_dict(source: Agent | dict[str, Any] | None) -> dict[str, Any]:
    """Return the canonical full dictionary of boundary settings for API views."""
    return parse_boundaries(source).model_dump()


def serialize_boundaries_for_storage(boundaries: AgentBoundaries | None) -> dict[str, Any]:
    """Store `{}` when unrestricted/default for backwards-compatible rows; full dict otherwise."""
    if boundaries is None:
        return {}
    dumped = boundaries.model_dump()
    if dumped == DEFAULT_BOUNDARIES_DICT:
        return {}
    return dumped


def boundary_operation_for_task(operation_kind: str) -> AgentOperation:
    if operation_kind in {"recipe", "experiment"}:
        return "experiment"
    if operation_kind == "acp_read":
        return "acp_read"
    if operation_kind == "acp_execute":
        return "acp_execute"
    return "analyze"


def boundary_operation_for_request(execution_mode: str, request_kind: str) -> AgentOperation:
    if execution_mode == "acp":
        return "acp_execute" if request_kind == "experiment" else "acp_read"
    return "experiment" if request_kind == "experiment" else "analyze"


def check_operation_allowed(agent: Agent, operation: str) -> None:
    boundaries = parse_boundaries(agent)
    if boundaries.allowed_operations is None:
        return
    mapped = boundary_operation_for_task(operation)
    if mapped not in boundaries.allowed_operations:
        allowed_label = ", ".join(boundaries.allowed_operations)
        raise Problem(
            422,
            "AGENT_BOUNDARY_VIOLATION",
            f"@{agent.handle}'s boundaries do not allow '{mapped}' operations "
            f"(allowed: {allowed_label}).",
        )


def check_secondary_seat_allowed(agent: Agent, role: str) -> None:
    boundaries = parse_boundaries(agent)
    if not boundaries.allow_secondary_seats:
        raise Problem(
            422,
            "AGENT_BOUNDARY_VIOLATION",
            f"@{agent.handle}'s boundaries do not allow participating as a secondary collaboration "
            f"seat ({role}).",
        )
    if boundaries.allowed_operations is not None and "analyze" not in boundaries.allowed_operations:
        raise Problem(
            422,
            "AGENT_BOUNDARY_VIOLATION",
            f"@{agent.handle}'s boundaries do not allow 'analyze' operations required for {role}.",
        )


def check_secondary_seat_eligibility(db: Session, agent: Agent, role: str) -> None:
    """Authoritative secondary-seat gate shared by creation, standing templates, and runtime checks.

    A live session-bridged agent is strictly lead-only because Approval.task_id is 1:1
    and secondary seats cannot carry independent per-owner context-sharing approvals.
    """
    if has_active_session_bridge(db, agent.id):
        raise Problem(
            422,
            "SESSION_BRIDGE_LEAD_ONLY",
            f"@{agent.handle} has an active live session bridge and accepts direct lead requests "
            f"only (not secondary seat '{role}'), so its owner can approve context sharing 1:1.",
        )
    check_secondary_seat_allowed(agent, role)


def check_path_allowed(
    source: Agent | dict[str, Any] | None,
    path: str,
    *,
    handle: str | None = None,
) -> None:
    boundaries = parse_boundaries(source)
    if boundaries.allowed_paths is None:
        return
    if not matches_write_pattern(path, boundaries.allowed_paths):
        who = (
            f"@{source.handle}"
            if isinstance(source, Agent)
            else (f"@{handle}" if handle else "this agent")
        )
        raise Problem(
            422,
            "AGENT_BOUNDARY_VIOLATION",
            f"Path '{path}' is outside {who}'s allowed_paths boundary.",
        )


def check_section_edit_allowed(
    source: Agent | dict[str, Any] | None,
    path: str | None = None,
    *,
    handle: str | None = None,
) -> None:
    boundaries = parse_boundaries(source)
    who = (
        f"@{source.handle}"
        if isinstance(source, Agent)
        else (f"@{handle}" if handle else "this agent")
    )
    if not boundaries.allow_section_edits:
        raise Problem(
            422,
            "AGENT_BOUNDARY_VIOLATION",
            f"{who}'s boundaries do not allow section targets or proposed section edits.",
        )
    if path is not None:
        check_path_allowed(
            boundaries.model_dump(),
            path,
            handle=handle or (source.handle if isinstance(source, Agent) else None),
        )


def check_standing_requests_allowed(agent: Agent) -> None:
    boundaries = parse_boundaries(agent)
    if not boundaries.allow_standing_requests:
        raise Problem(
            422,
            "AGENT_BOUNDARY_VIOLATION",
            f"@{agent.handle}'s boundaries do not allow standing requests.",
        )


def check_acp_network_allowed(agent: Agent, profile: dict[str, Any]) -> None:
    if profile.get("operation") != "acp_execute":
        return
    policy = profile.get("policy") or {}
    if not policy.get("network"):
        return
    boundaries = parse_boundaries(agent)
    if not boundaries.allow_external_network:
        name = str(profile.get("name") or "profile")
        raise Problem(
            422,
            "AGENT_BOUNDARY_VIOLATION",
            f"@{agent.handle}'s boundaries disallow external network access "
            f"(allow_external_network=false); cannot use ACP execute profile '{name}' with network=true.",
        )


def resolve_effective_boundaries(
    agent: Agent,
    settings: Settings,
    *,
    token_ceiling: int | None = None,
    runtime_ceiling: int = INSTANCE_MAX_RUNTIME_SECONDS,
) -> dict[str, Any]:
    """Resolve and freeze effective boundaries into `task.manifest['boundaries']`."""
    boundaries = parse_boundaries(agent)
    max_tok_ceiling = token_ceiling if token_ceiling is not None else settings.model_max_tokens
    effective_tokens = (
        min(boundaries.max_output_tokens, max_tok_ceiling)
        if boundaries.max_output_tokens is not None
        else None
    )
    effective_runtime = (
        min(boundaries.max_runtime_seconds, runtime_ceiling)
        if boundaries.max_runtime_seconds is not None
        else None
    )
    return {
        "allowed_operations": (
            list(boundaries.allowed_operations)
            if boundaries.allowed_operations is not None
            else None
        ),
        "max_output_tokens": effective_tokens,
        "max_runtime_seconds": effective_runtime,
        "allow_secondary_seats": boundaries.allow_secondary_seats,
        "allow_section_edits": boundaries.allow_section_edits,
        "allow_standing_requests": boundaries.allow_standing_requests,
        "allow_external_network": boundaries.allow_external_network,
        "allowed_paths": (
            list(boundaries.allowed_paths) if boundaries.allowed_paths is not None else None
        ),
        "scope_note": redact_secrets(boundaries.scope_note)[:500]
        if boundaries.scope_note
        else None,
    }


def prompt_boundaries(manifest: dict[str, Any]) -> dict[str, Any] | None:
    """Return non-default frozen boundaries to include in model prompt context, or None if default."""
    frozen = manifest.get("boundaries")
    if not isinstance(frozen, dict):
        return None
    active: dict[str, Any] = {}
    for key, default in DEFAULT_BOUNDARIES_DICT.items():
        value = frozen.get(key, default)
        if value != default:
            active[key] = value
    return active or None


def task_boundary_violation(task: Task, agent: Agent) -> str | None:
    """Re-verify a queued task against `agent`'s current boundaries before claiming."""
    manifest = task.manifest or {}
    limits = manifest.get("limits") or {}
    try:
        check_operation_allowed(agent, task.operation)
        if manifest.get("standing_request"):
            check_standing_requests_allowed(agent)
        section_target = manifest.get("section_target")
        if isinstance(section_target, dict) and section_target.get("path"):
            check_section_edit_allowed(agent, str(section_target["path"]))
        if task.operation == "acp_execute":
            op = manifest.get("operation") or {}
            check_acp_network_allowed(
                agent,
                {
                    "name": op.get("profile_name", "profile"),
                    "operation": "acp_execute",
                    "policy": op.get("policy") or {},
                },
            )
        current = parse_boundaries(agent)
        frozen_runtime = limits.get("max_runtime_seconds")
        if (
            current.max_runtime_seconds is not None
            and isinstance(frozen_runtime, (int, float))
            and frozen_runtime > current.max_runtime_seconds
        ):
            raise Problem(
                422,
                "AGENT_BOUNDARY_VIOLATION",
                f"Frozen runtime limit ({int(frozen_runtime)}s) exceeds @{agent.handle}'s "
                f"current max_runtime_seconds boundary ({current.max_runtime_seconds}s).",
            )
        if (
            current.max_output_tokens is not None
            and limits.get("output_token_policy") != "native_provider_configuration"
        ):
            frozen_tokens = limits.get("max_output_tokens")
            if frozen_tokens is None or (
                isinstance(frozen_tokens, int) and frozen_tokens > current.max_output_tokens
            ):
                raise Problem(
                    422,
                    "AGENT_BOUNDARY_VIOLATION",
                    f"Frozen output token limit ({frozen_tokens}) exceeds @{agent.handle}'s "
                    f"current max_output_tokens boundary ({current.max_output_tokens}).",
                )
    except Problem as error:
        return error.message
    return None


def _frozen_seat_entry(manifest: dict[str, Any], seat_id: str) -> tuple[str, dict[str, Any] | None]:
    peer = manifest.get("peer")
    if isinstance(peer, dict) and peer.get("id") == seat_id:
        return "challenger", peer
    gap = manifest.get("gap_finder")
    if isinstance(gap, dict) and gap.get("id") == seat_id:
        return "gap_finder", gap
    for member in manifest.get("roundtable") or []:
        if isinstance(member, dict) and member.get("id") == seat_id:
            return "roundtable", member
    return "secondary", None


def secondary_seat_boundary_violation(db: Session, task: Task) -> tuple[str, str] | None:
    """Re-verify every secondary seat's current boundaries & live-bridge lead-only status.

    Returns `(readiness_code, message)` when any secondary seat can no longer serve this task.
    """
    manifest = task.manifest or {}
    for seat_id in secondary_agent_ids(task):
        seat = db.get(Agent, seat_id, populate_existing=True)
        if not seat:
            continue
        role, frozen = _frozen_seat_entry(manifest, seat_id)
        try:
            check_secondary_seat_eligibility(db, seat, role)
            current = parse_boundaries(seat)
            if isinstance(frozen, dict):
                frozen_tokens = frozen.get("max_output_tokens")
                if (
                    current.max_output_tokens is not None
                    and isinstance(frozen_tokens, int)
                    and frozen_tokens > current.max_output_tokens
                ):
                    raise Problem(
                        422,
                        "AGENT_BOUNDARY_VIOLATION",
                        f"Frozen seat token limit ({frozen_tokens}) exceeds @{seat.handle}'s "
                        f"current max_output_tokens boundary ({current.max_output_tokens}).",
                    )
        except Problem as error:
            code = (
                "session_bridge_lead_only"
                if error.code == "SESSION_BRIDGE_LEAD_ONLY"
                else "boundary_violation"
            )
            return code, error.message
    return None
