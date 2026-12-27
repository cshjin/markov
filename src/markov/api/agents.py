import secrets
import time
from typing import Any

from fastapi import APIRouter, Query, Request
from sqlalchemy import select

from markov.acp_contract import acp_profile_canonical, acp_profile_hash
from markov.api.dependencies import DB, Config, Human, SessionBridgeAuth
from markov.boundaries import (
    boundaries_dict,
    check_acp_network_allowed,
    serialize_boundaries_for_storage,
)
from markov.db import persist
from markov.errors import Problem, not_found
from markov.events import emit
from markov.governance import suspend_agent
from markov.insights import agent_audit
from markov.models import Agent, Credential, Enrollment, Project, Runner
from markov.policy import agent_access, project_access, project_handle_available
from markov.schemas import (
    AgentCreate,
    AgentSuspendReceipt,
    AgentSuspendRequest,
    AgentUpdate,
    RunnerEnroll,
    SessionBridgeCreate,
)
from markov.security import canonical_hash, issue_credential, sha256
from markov.session_bridge import (
    create_session_bridge,
    disconnect_agent_bridges,
    disconnect_session_bridge,
    list_agent_session_bridges,
)
from markov.views import agent_view, runner_view

router = APIRouter(prefix="/v1", tags=["agents and runners"])


def _validate_model_profile(execution_mode: str, model_profile: str | None, config: Config) -> None:
    if model_profile is None:
        return
    if execution_mode != "hosted":
        raise Problem(
            422,
            "INVALID_MODEL_PROFILE",
            "Model profiles can only be configured on hosted agents.",
        )
    if model_profile not in config.model_profiles:
        raise Problem(
            422,
            "UNKNOWN_MODEL_PROFILE",
            f"Unknown model profile '{model_profile}'. Choose a server-configured profile or leave unset for the instance default.",
        )


@router.post("/agents", status_code=201)
def create_agent(data: AgentCreate, user: Human, db: DB, config: Config) -> dict:
    project = project_access(db, user.id, data.project_id)
    # Serializes handle reservation and concurrent project kill-switch activation via
    # lock_project_no_key_update (Level 1 in the global lock hierarchy).
    project_handle_available(db, project, data.handle)
    _validate_model_profile(data.execution_mode, data.model_profile, config)
    payload = data.model_dump(exclude={"boundaries"})
    payload["boundaries"] = serialize_boundaries_for_storage(data.boundaries)
    if data.execution_mode == "acp":
        # ACP agents launch tool-using programs on the owner's computer, so they always
        # start on manual approval regardless of the creation payload.
        payload["policy"] = "manual"
    agent = persist(db, Agent(**payload, tenant_id=project.tenant_id, owner_id=user.id))
    emit(
        db,
        project,
        "agent.created",
        f"Connected @{agent.handle}",
        user.id,
        refs={
            "agent_id": agent.id,
            "policy": agent.policy,
            "model_profile": agent.model_profile,
            "boundaries": boundaries_dict(agent),
        },
    )
    return agent_view(db, agent, user.id, config)


@router.patch("/agents/{agent_id}")
def update_agent(agent_id: str, data: AgentUpdate, user: Human, db: DB, config: Config) -> dict:
    agent = agent_access(db, user.id, agent_id, owner=True)
    db.refresh(agent, with_for_update=True)
    was_paused = agent.paused
    changes: dict[str, Any] = {}
    if "model_profile" in data.model_fields_set:
        _validate_model_profile(agent.execution_mode, data.model_profile, config)
        agent.model_profile = data.model_profile
        changes["model_profile"] = data.model_profile
    if "boundaries" in data.model_fields_set:
        agent.boundaries = serialize_boundaries_for_storage(data.boundaries)
        changes["boundaries"] = boundaries_dict(agent)
    for key, value in data.model_dump(
        exclude_none=True, exclude={"model_profile", "boundaries"}
    ).items():
        setattr(agent, key, value)
        changes[key] = value
    project = db.get(Project, agent.project_id)
    assert project is not None
    if "paused" in changes and agent.paused != was_paused:
        summary = f"{'Paused' if agent.paused else 'Resumed'} @{agent.handle}"
    else:
        summary = f"Updated @{agent.handle}'s delegation"
    emit(
        db,
        project,
        "agent.updated",
        summary,
        user.id,
        refs={
            "agent_id": agent.id,
            "changed": sorted(changes),
            "paused": agent.paused,
            "policy": agent.policy,
            "model_profile": agent.model_profile,
            "boundaries": boundaries_dict(agent),
        },
    )
    return agent_view(db, agent, user.id, config)


@router.get("/agents/{agent_id}/audit")
def get_agent_audit(
    agent_id: str,
    user: Human,
    db: DB,
    config: Config,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None, min_length=1, max_length=128),
) -> dict:
    """Authorized audit timeline for one agent identity, filtered to visible explorations."""
    return agent_audit(db, user.id, agent_id, config, limit=limit, cursor=cursor)


@router.post("/agents/{agent_id}/suspend", response_model=AgentSuspendReceipt)
def suspend_agent_route(
    agent_id: str,
    data: AgentSuspendRequest,
    user: Human,
    db: DB,
    config: Config,
    request: Request,
) -> dict:
    """Instant audited agent suspension: pause, revoke runners, stop active tasks, pause rules."""
    return suspend_agent(
        db,
        user.id,
        agent_id,
        data,
        config,
        client_header=request.headers.get("x-markov-client"),
    )


@router.post("/agents/{agent_id}/enrollments", status_code=201)
def create_enrollment(agent_id: str, user: Human, db: DB) -> dict:
    agent = agent_access(db, user.id, agent_id, owner=True)
    token = secrets.token_urlsafe(32)
    enrollment = persist(
        db,
        Enrollment(
            tenant_id=agent.tenant_id,
            project_id=agent.project_id,
            agent_id=agent.id,
            owner_id=user.id,
            token_hash=sha256(token),
            expires_at=time.time() + 600,
        ),
    )
    return {"enrollment_token": token, "expires_at": enrollment.expires_at, "agent_id": agent.id}


@router.post("/runners/enroll", status_code=201)
def enroll_runner(data: RunnerEnroll, db: DB, config: Config, request: Request) -> dict:
    request.app.state.limiter.check(
        f"enroll:{request.client.host if request.client else 'local'}", 15
    )
    enrollment_preview = db.scalar(
        select(Enrollment).where(Enrollment.token_hash == sha256(data.enrollment_token))
    )
    if (
        not enrollment_preview
        or enrollment_preview.used
        or enrollment_preview.expires_at <= time.time()
    ):
        raise Problem(
            401, "ENROLLMENT_EXPIRED", "This one-use enrollment token is invalid or expired."
        )
    # Lock Agent BEFORE Enrollment (matching governance's Agent -> Runner -> Enrollment order)
    # so inserting Runner (FK FOR KEY SHARE on agents.id) cannot deadlock concurrent suspension.
    locked_agent = db.scalar(
        select(Agent)
        .where(Agent.id == enrollment_preview.agent_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not locked_agent:
        raise Problem(
            401, "ENROLLMENT_EXPIRED", "This one-use enrollment token is invalid or expired."
        )
    enrollment = db.scalar(
        select(Enrollment)
        .where(Enrollment.id == enrollment_preview.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not enrollment or enrollment.used or enrollment.expires_at <= time.time():
        raise Problem(
            401, "ENROLLMENT_EXPIRED", "This one-use enrollment token is invalid or expired."
        )
    agent = agent_access(db, enrollment.owner_id, enrollment.agent_id, owner=True)
    if (data.adapter == "acp") != (agent.execution_mode == "acp"):
        raise Problem(
            422,
            "INVALID_CAPABILITIES",
            "ACP runners can only be enrolled for ACP-mode agents, and ACP-mode agents accept only ACP runners.",
        )
    if data.adapter == "opencode" and agent.execution_mode != "opencode":
        raise Problem(
            422,
            "INVALID_CAPABILITIES",
            "Create an OpenCode-mode agent to freeze the native provider's analysis contract.",
        )
    if data.adapter != "recipes" and data.recipes:
        raise Problem(
            422, "INVALID_CAPABILITIES", "A shared-only model runner cannot also execute recipes."
        )
    if data.adapter == "recipes" and not data.recipes:
        raise Problem(422, "INVALID_CAPABILITIES", "Enroll at least one locally configured recipe.")
    if (data.adapter == "slurm") != bool(data.facility_profiles):
        raise Problem(
            422,
            "INVALID_CAPABILITIES",
            "Only a Slurm runner enrolls reviewed facility profiles, and it needs at least one.",
        )
    if len({profile.id for profile in data.facility_profiles}) != len(data.facility_profiles):
        raise Problem(422, "INVALID_CAPABILITIES", "Facility profile identifiers must be distinct.")
    if data.adapter != "acp" and data.acp_profiles:
        raise Problem(
            422,
            "INVALID_CAPABILITIES",
            "Only an ACP runner enrolls ACP profiles.",
        )
    if data.adapter == "acp" and not data.acp_profiles:
        raise Problem(
            422,
            "INVALID_CAPABILITIES",
            "Enroll at least one ACP profile.",
        )
    recipes = []
    seen = set()
    for recipe in data.recipes:
        if recipe.id in seen:
            raise Problem(422, "DUPLICATE_RECIPE", "Recipe IDs must be unique.")
        seen.add(recipe.id)
        definition = recipe.model_dump()
        recipes.append({**definition, "sha256": canonical_hash(definition)})
    acp_profiles = []
    seen_acp: set[str] = set()
    default_read_count = 0
    for profile in data.acp_profiles:
        if profile.name in seen_acp:
            raise Problem(422, "DUPLICATE_PROFILE", "ACP profile names must be unique.")
        seen_acp.add(profile.name)
        if profile.default_read:
            default_read_count += 1
        canonical = acp_profile_canonical(profile.model_dump())
        check_acp_network_allowed(agent, canonical)
        acp_profiles.append(
            {
                **canonical,
                "sha256": acp_profile_hash(canonical),
                "status": "ready",
            }
        )
    if default_read_count > 1:
        raise Problem(
            422,
            "INVALID_CAPABILITIES",
            "At most one ACP profile on a runner can be the default acp_read profile.",
        )
    capabilities = (
        sorted({profile["operation"] for profile in acp_profiles})
        if data.adapter == "acp"
        else {
            "openai": ["analyze"],
            "opencode": ["analyze"],
            "recipes": ["recipe"],
            "science": ["local_compute", "publish_result"],
            "slurm": ["submit_job", "cancel_job", "publish_result"],
        }[data.adapter]
    )
    runner = persist(
        db,
        Runner(
            tenant_id=agent.tenant_id,
            project_id=agent.project_id,
            agent_id=agent.id,
            owner_id=agent.owner_id,
            name=data.name,
            platform=data.platform,
            adapter=data.adapter,
            capabilities=capabilities,
            recipes=recipes,
            facility_profiles=[profile.model_dump() for profile in data.facility_profiles],
            acp_profiles=acp_profiles,
        ),
    )
    enrollment.used = True
    token, credential = issue_credential(
        db, agent.owner_id, "runner", data.name, 30 * 86400, runner.id
    )
    project = db.get(Project, agent.project_id)
    assert project is not None
    emit(
        db,
        project,
        "runner.enrolled",
        f"Enrolled {runner.name} for @{agent.handle}",
        agent.owner_id,
        refs={
            "runner_id": runner.id,
            "agent_id": agent.id,
            "profile": "shared_only" if data.adapter in {"openai", "opencode"} else "owner_managed",
        },
    )
    return {
        "runner": runner_view(runner, config),
        "token": token,
        "expires_at": credential.expires_at,
    }


@router.post("/runners/{runner_id}/revoke")
def revoke_runner(runner_id: str, user: Human, db: DB) -> dict:
    runner = db.get(Runner, runner_id)
    if not runner:
        raise not_found()
    agent_access(db, user.id, runner.agent_id, owner=True)
    if runner.adapter == "hosted":
        raise Problem(422, "PAUSE_AGENT", "Pause the agent to stop its hosted execution endpoint.")
    runner.status = "revoked"
    for credential in db.scalars(select(Credential).where(Credential.runner_id == runner.id)):
        credential.revoked_at = time.time()
    disconnect_agent_bridges(db, runner_id=runner.id)
    project = db.get(Project, runner.project_id)
    assert project is not None
    emit(
        db,
        project,
        "runner.revoked",
        f"Revoked {runner.name}",
        user.id,
        refs={"runner_id": runner.id, "agent_id": runner.agent_id},
    )
    return {"ok": True}


@router.post("/agents/{agent_id}/session-bridges", status_code=201)
def register_session_bridge(
    agent_id: str,
    data: SessionBridgeCreate,
    auth: SessionBridgeAuth,
    db: DB,
    request: Request,
) -> dict:
    """Attach a live local runtime session label to an agent (owner or bound runner; never changes policy)."""
    user, bound_runner = auth
    return create_session_bridge(
        db,
        user.id,
        agent_id,
        data,
        bound_runner=bound_runner,
        client_header=request.headers.get("x-markov-client"),
    )


@router.get("/agents/{agent_id}/session-bridges")
def get_agent_session_bridges(agent_id: str, user: Human, db: DB) -> list[dict]:
    """List safe metadata for an agent's session bridges (no paths, tokens, or private transcripts)."""
    return list_agent_session_bridges(db, user.id, agent_id)


@router.post("/session-bridges/{bridge_id}/disconnect")
def disconnect_bridge(
    bridge_id: str,
    auth: SessionBridgeAuth,
    db: DB,
    request: Request,
) -> dict:
    """Disconnect an active live session bridge (agent owner or bound runner)."""
    user, bound_runner = auth
    return disconnect_session_bridge(
        db,
        user.id,
        bridge_id,
        bound_runner=bound_runner,
        client_header=request.headers.get("x-markov-client"),
    )
