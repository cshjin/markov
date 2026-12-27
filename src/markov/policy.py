"""All entry points, including downloads and connector calls, use these checks."""

import json
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.errors import Problem, conflict, not_found
from markov.models import (
    Agent,
    ArtifactComment,
    ArtifactVersion,
    Campaign,
    CapabilityVersion,
    FacilityJob,
    FigureAnnotation,
    Fleet,
    FleetMember,
    Membership,
    Pairing,
    Project,
    ProjectMember,
    ResearchPublication,
    ResearchRun,
    Runner,
    SessionBridge,
    Skill,
    SkillVersion,
    SlackChannelBinding,
    SlackIdentity,
    StandingRequest,
    StandingRequestVersion,
    Team,
    User,
    WorkingCopy,
    Workspace,
)
from markov.security import canonical_hash


def research_integrity(publication: ResearchPublication) -> None:
    envelope = {
        "kind": publication.kind,
        "key": publication.key,
        "title": publication.title,
        "content": publication.content,
        "input_refs": publication.input_refs,
    }
    try:
        json.dumps(envelope, allow_nan=False)
        matches = canonical_hash(envelope) == publication.sha256
    except (ValueError, TypeError, RecursionError):
        matches = False
    if not matches:
        raise Problem(
            409,
            "INPUT_INTEGRITY_ERROR",
            "The research publication failed its content integrity check.",
        )


def capability_access(db: Session, user_id: str, identifier: str) -> CapabilityVersion:
    version = db.get(CapabilityVersion, identifier)
    if not version:
        raise not_found()
    project = project_access(db, user_id, version.project_id)
    if version.tenant_id != project.tenant_id:
        raise not_found()
    return version


def skill_access(db: Session, user_id: str, skill_id: str, *, publish: bool = False) -> Skill:
    """Project members read skills; the skill's owner or the project owner publishes versions."""
    skill = db.get(Skill, skill_id)
    if not skill:
        raise not_found()
    project = project_access(db, user_id, skill.project_id)
    if skill.tenant_id != project.tenant_id:
        raise not_found()
    if publish and skill.owner_id != user_id:
        role = db.scalar(
            select(ProjectMember.role).where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == user_id,
                ProjectMember.active.is_(True),
            )
        )
        if role != "owner":
            raise Problem(
                403,
                "FORBIDDEN",
                "Only the skill's owner or the project owner can publish a new version.",
            )
    return skill


def skill_version_access(db: Session, user_id: str, version_id: str) -> SkillVersion:
    version = db.get(SkillVersion, version_id)
    if not version:
        raise not_found()
    skill_access(db, user_id, version.skill_id)
    return version


def working_copy_access(db: Session, user_id: str, copy_id: str) -> WorkingCopy:
    copy = db.get(WorkingCopy, copy_id)
    if not copy or copy.owner_id != user_id:
        raise not_found()
    project_access(db, user_id, copy.project_id)
    return copy


def research_access(
    db: Session,
    user_id: str,
    publication_id: str,
    *,
    workspace_id: str | None = None,
    kind: str | None = None,
) -> ResearchPublication:
    publication = db.get(ResearchPublication, publication_id)
    if not publication or (kind and publication.kind != kind):
        raise not_found()
    space = workspace_access(db, user_id, publication.workspace_id)
    if (publication.project_id, publication.tenant_id) != (space.project_id, space.tenant_id):
        raise not_found()
    if workspace_id and publication.workspace_id != workspace_id:
        raise not_found()
    research_integrity(publication)
    return publication


def annotation_access(db: Session, user_id: str, annotation_id: str) -> FigureAnnotation:
    annotation = db.get(FigureAnnotation, annotation_id)
    if not annotation:
        raise not_found()
    figure = research_access(
        db, user_id, annotation.figure_id, workspace_id=annotation.workspace_id, kind="figure"
    )
    if (annotation.tenant_id, annotation.project_id) != (figure.tenant_id, figure.project_id):
        raise not_found()
    return annotation


def facility_job_access(
    db: Session, user_id: str, job_id: str, *, owner: bool = False
) -> FacilityJob:
    job = db.get(FacilityJob, job_id)
    if not job:
        raise not_found()
    space = workspace_access(db, user_id, job.workspace_id)
    if (job.project_id, job.tenant_id) != (space.project_id, space.tenant_id):
        raise not_found()
    if owner and job.owner_id != user_id:
        raise Problem(
            403, "FORBIDDEN", "Only the facility execution identity's owner can control this job."
        )
    return job


def run_access(db: Session, user_id: str, run_id: str, *, lock: bool = False) -> ResearchRun:
    query = (
        select(ResearchRun)
        .where(ResearchRun.id == run_id)
        .execution_options(populate_existing=True)
    )
    run = db.scalar(query.with_for_update() if lock else query)
    if not run:
        raise not_found()
    space = workspace_access(db, user_id, run.workspace_id)
    if (run.project_id, run.tenant_id) != (space.project_id, space.tenant_id):
        raise not_found()
    return run


def campaign_access(
    db: Session, user_id: str, campaign_id: str, *, owner: bool = False, lock: bool = False
) -> Campaign:
    query = (
        select(Campaign).where(Campaign.id == campaign_id).execution_options(populate_existing=True)
    )
    campaign = db.scalar(query.with_for_update() if lock else query)
    if not campaign:
        raise not_found()
    space = workspace_access(db, user_id, campaign.workspace_id)
    if (campaign.tenant_id, campaign.project_id) != (space.tenant_id, space.project_id):
        raise not_found()
    if owner and campaign.owner_id != user_id:
        raise Problem(
            403, "FORBIDDEN", "Only the execution owner can approve or control this campaign."
        )
    return campaign


def pairing_access(
    db: Session,
    user_id: str,
    pairing_id: str,
    *,
    owner: bool = False,
    action: str | None = None,
    lock: bool = False,
) -> Pairing:
    import time

    query = (
        select(Pairing).where(Pairing.id == pairing_id).execution_options(populate_existing=True)
    )
    pairing = db.scalar(query.with_for_update() if lock else query)
    if not pairing:
        raise not_found()
    space = workspace_access(db, user_id, pairing.workspace_id)
    if (pairing.tenant_id, pairing.project_id) != (space.tenant_id, space.project_id):
        raise not_found()
    if owner and pairing.owner_id != user_id:
        raise Problem(403, "FORBIDDEN", "Only the pairing owner can authorize this action.")
    if action:
        if canonical_hash(pairing.manifest) != pairing.manifest_sha256:
            raise Problem(
                409,
                "INPUT_INTEGRITY_ERROR",
                "The pairing authorization manifest failed its integrity check.",
            )
        workspace_access(db, pairing.owner_id, space.id)
        active_runner(db, pairing.owner_id, pairing.runner_id)
        if pairing.status != "active" or pairing.expires_at <= time.time():
            raise Problem(409, "PAIRING_INACTIVE", "This pairing is paused, revoked or expired.")
        if action not in pairing.manifest["actions"]:
            raise Problem(403, "FORBIDDEN", "This action is outside the pairing's authorization.")
    return pairing


def project_access(db: Session, user_id: str, project_id: str, *, admin: bool = False) -> Project:
    project = db.get(Project, project_id)
    if not project:
        raise not_found()
    membership = db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project.id,
            ProjectMember.tenant_id == project.tenant_id,
            ProjectMember.user_id == user_id,
            ProjectMember.active.is_(True),
        )
    )
    team_member = db.scalar(
        select(Membership).where(
            Membership.tenant_id == project.tenant_id,
            Membership.user_id == user_id,
            Membership.active.is_(True),
        )
    )
    if not membership or not team_member:
        raise not_found()
    if admin and membership.role != "owner":
        raise Problem(403, "FORBIDDEN", "Only the project owner can manage this setting.")
    return project


def workspace_access(
    db: Session, user_id: str, workspace_id: str, *, owner: bool = False
) -> Workspace:
    workspace = db.get(Workspace, workspace_id)
    if not workspace:
        raise not_found()
    project_access(db, user_id, workspace.project_id)
    if (
        workspace.visibility == "restricted"
        and user_id != workspace.owner_id
        and user_id not in workspace.member_ids
    ):
        raise not_found()
    if owner and workspace.owner_id != user_id:
        raise Problem(403, "FORBIDDEN", "Only the exploration owner can make this change.")
    return workspace


def artifact_access(
    db: Session, user_id: str, artifact_id: str
) -> tuple[ArtifactVersion, Workspace]:
    """Authorize reading or annotating an immutable artifact under its exploration's audience."""
    artifact = db.get(ArtifactVersion, artifact_id)
    if not artifact:
        raise not_found()
    workspace = workspace_access(db, user_id, artifact.workspace_id)
    if (artifact.project_id, artifact.tenant_id) != (workspace.project_id, workspace.tenant_id):
        raise not_found()
    return artifact, workspace


def artifact_comment_access(
    db: Session,
    user_id: str,
    comment_id: str,
    *,
    resolve: bool = False,
    lock: bool = False,
) -> tuple[ArtifactComment, ArtifactVersion, Workspace]:
    """Authorize reading, resolving, or promoting an anchored artifact comment."""
    query = (
        select(ArtifactComment)
        .where(ArtifactComment.id == comment_id)
        .execution_options(populate_existing=True)
    )
    comment = db.scalar(query.with_for_update() if lock else query)
    if not comment:
        raise not_found()
    workspace = workspace_access(db, user_id, comment.workspace_id)
    if (comment.project_id, comment.tenant_id) != (workspace.project_id, workspace.tenant_id):
        raise not_found()
    artifact = db.get(ArtifactVersion, comment.artifact_id)
    if (
        not artifact
        or artifact.workspace_id != workspace.id
        or (artifact.project_id, artifact.tenant_id) != (workspace.project_id, workspace.tenant_id)
    ):
        raise not_found()
    if resolve and comment.author_id != user_id and workspace.owner_id != user_id:
        raise Problem(
            403,
            "FORBIDDEN",
            "Only the comment author or the exploration owner can resolve this comment.",
        )
    return comment, artifact, workspace


def require_comment_mutation_client(client_header: str | None) -> None:
    """MCP clients may read artifact comments, never create, resolve, or promote them."""
    if (client_header or "").strip().casefold() == "mcp":
        raise Problem(
            403,
            "FORBIDDEN",
            "MCP clients can read artifact comments, not create, resolve, or promote them.",
        )


def result_reviewers(db: Session, task: Any, workspace: Workspace) -> set[str]:
    """Who may review a task's result or dispute how its objections were handled."""
    agent = db.get(Agent, task.agent_id)
    return {task.requester_id, workspace.owner_id} | ({agent.owner_id} if agent else set())


def can_see_workspace(db: Session, user_id: str, workspace_id: str) -> bool:
    try:
        workspace_access(db, user_id, workspace_id)
        return True
    except Problem:
        return False


def active_workspace_member(db: Session, user_id: str, workspace_id: str) -> bool:
    """Whether an account is currently active AND currently authorized to read the exploration."""
    user = db.get(User, user_id, populate_existing=True)
    if not user or not user.active:
        return False
    db.get(Workspace, workspace_id, populate_existing=True)
    return can_see_workspace(db, user_id, workspace_id)


def visible_projects(db: Session, user_id: str) -> list[Project]:
    return list(
        db.scalars(
            select(Project)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .join(Membership, Membership.tenant_id == Project.tenant_id)
            .where(
                ProjectMember.user_id == user_id,
                ProjectMember.active.is_(True),
                Membership.user_id == user_id,
                Membership.active.is_(True),
            )
            .order_by(Project.created_at)
        )
    )


def visible_workspaces(db: Session, user_id: str, project_id: str) -> list[Workspace]:
    project_access(db, user_id, project_id)
    return [
        w
        for w in db.scalars(
            select(Workspace)
            .where(Workspace.project_id == project_id)
            .order_by(Workspace.updated_at.desc())
        )
        if w.visibility == "project" or w.owner_id == user_id or user_id in w.member_ids
    ]


def agent_auto_accepts(agent: Agent, requester_id: str) -> bool:
    """Whether `agent`'s current acceptance policy auto-accepts shared analysis from `requester_id`.

    - "auto": any authorized exploration participant
    - "owner_only": only the agent's own owner (`requester_id == agent.owner_id`)
    - "manual": always requires exact owner approval
    Recipes and acp_execute always require exact owner approval regardless of policy.
    """
    if agent.policy == "auto":
        return True
    if agent.policy == "owner_only":
        return requester_id == agent.owner_id
    return False


def active_project_member_ids(db: Session, project: Project) -> set[str]:
    """Users with active account, team membership, and project membership in `project`."""
    return set(
        db.scalars(
            select(ProjectMember.user_id)
            .join(
                Membership,
                (Membership.tenant_id == ProjectMember.tenant_id)
                & (Membership.user_id == ProjectMember.user_id),
            )
            .join(User, User.id == ProjectMember.user_id)
            .where(
                ProjectMember.project_id == project.id,
                ProjectMember.tenant_id == project.tenant_id,
                ProjectMember.active.is_(True),
                Membership.active.is_(True),
                User.active.is_(True),
            )
        )
    )


def agent_access(db: Session, user_id: str, agent_id: str, *, owner: bool = False) -> Agent:
    agent = db.get(Agent, agent_id)
    if not agent:
        raise not_found()
    project_access(db, user_id, agent.project_id)
    owner_user = db.get(User, agent.owner_id)
    if not owner_user or not owner_user.active:
        raise not_found()
    project_access(db, agent.owner_id, agent.project_id)
    if owner and agent.owner_id != user_id:
        raise Problem(403, "FORBIDDEN", "Only this agent's owner can authorize or manage it.")
    return agent


def recipient_access(db: Session, workspace: Workspace, kind: str, principal_id: str) -> str:
    if kind == "agent":
        agent = db.get(Agent, principal_id)
        if not agent or agent.project_id != workspace.project_id:
            raise not_found()
        user_id = agent.owner_id
    else:
        user = db.get(User, principal_id)
        if not user or not user.active:
            raise not_found()
        user_id = user.id
    workspace_access(db, user_id, workspace.id)
    return user_id


def active_runner(
    db: Session, user_id: str, runner_id: str, *, allow_paused: bool = False
) -> Runner:
    runner = db.get(Runner, runner_id, populate_existing=True)
    if not runner or runner.owner_id != user_id:
        raise not_found()
    agent = agent_access(db, user_id, runner.agent_id, owner=True)
    db.refresh(agent)
    if runner.status == "revoked":
        raise Problem(403, "RUNNER_REVOKED", "This runner has been revoked.")
    if not allow_paused and (agent.paused or runner.status == "paused"):
        raise Problem(409, "AGENT_PAUSED", "This agent or runner is paused.")
    return runner


def fleet_access(
    db: Session, user_id: str, fleet_id: str, *, owner: bool = False, lock: bool = False
) -> Fleet:
    query = select(Fleet).where(Fleet.id == fleet_id).execution_options(populate_existing=True)
    fleet = db.scalar(query.with_for_update() if lock else query)
    if not fleet:
        raise not_found()
    project_access(db, user_id, fleet.project_id)
    project_access(db, fleet.owner_id, fleet.project_id)
    if owner and fleet.owner_id != user_id:
        raise Problem(403, "FORBIDDEN", "Only this fleet's owner can manage it.")
    return fleet


def fleet_member_access(db: Session, fleet: Fleet, agent_id: str) -> Agent:
    agent = agent_access(db, fleet.owner_id, agent_id, owner=True)
    if (agent.project_id, agent.tenant_id) != (fleet.project_id, fleet.tenant_id):
        raise not_found()
    if not db.scalar(
        select(FleetMember.id).where(
            FleetMember.fleet_id == fleet.id,
            FleetMember.agent_id == agent.id,
            FleetMember.project_id == fleet.project_id,
            FleetMember.tenant_id == fleet.tenant_id,
        )
    ):
        raise Problem(422, "NOT_FLEET_MEMBER", "The agent must be a current fleet member.")
    return agent


def fleet_workspace_access(db: Session, user_id: str, fleet: Fleet, workspace_id: str) -> Workspace:
    workspace = workspace_access(db, user_id, workspace_id)
    if (workspace.project_id, workspace.tenant_id) != (fleet.project_id, fleet.tenant_id):
        raise not_found()
    return workspace


def lock_project_no_key_update(db: Session, project_id: str) -> Project | None:
    """Lock a project row with PostgreSQL FOR NO KEY UPDATE.

    Serializes handle reservations and promotion link creation without conflicting
    with FOR KEY SHARE foreign-key checks taken by concurrent checkpoint/task inserts.
    """
    return db.scalar(
        select(Project)
        .where(Project.id == project_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )


def project_handle_available(
    db: Session, project: Project, handle: str, *, joining_user_id: str | None = None
) -> None:
    """Serialize the shared person/agent/fleet namespace on the project row."""
    lock_project_no_key_update(db, project.id)
    person = (
        select(User.id)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .where(
            ProjectMember.project_id == project.id,
            User.handle == handle,
        )
    )
    if joining_user_id:
        person = person.where(User.id != joining_user_id)
    if (
        db.scalar(person)
        or db.scalar(select(Agent.id).where(Agent.project_id == project.id, Agent.handle == handle))
        or db.scalar(select(Fleet.id).where(Fleet.project_id == project.id, Fleet.handle == handle))
    ):
        raise conflict("A person, agent, or fleet in this project already uses this handle.")


def lock_claim_identity(db: Session, owner_id: str, agent_id: str) -> Fleet | None:
    """Claims and hosted runner creation take fleet before identity locks."""
    fleet_id = db.scalar(select(FleetMember.fleet_id).where(FleetMember.agent_id == agent_id))
    fleet = fleet_access(db, owner_id, fleet_id, owner=True, lock=True) if fleet_id else None
    db.scalar(
        select(Agent)
        .where(Agent.id == agent_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return fleet


def lock_runner_identity(db: Session, runner: Runner, *, allow_paused: bool = False) -> None:
    """One lock order for execution writes: agent, runner, then task.

    Refresh after acquiring locks so an ORM object loaded during authentication
    cannot preserve a pre-revocation or pre-pause authorization decision.
    """
    db.scalar(
        select(Agent)
        .where(Agent.id == runner.agent_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    db.refresh(runner, with_for_update=True)
    active_runner(db, runner.owner_id, runner.id, allow_paused=allow_paused)


def require_standing_mutation_client(client_header: str | None) -> None:
    """MCP clients may read standing requests, never create or change them."""
    if (client_header or "").strip().casefold() == "mcp":
        raise Problem(
            403,
            "FORBIDDEN",
            "MCP clients can read standing requests, not create or change them.",
        )


def standing_named_agent_ids(template: dict[str, Any] | None) -> list[str]:
    """Every distinct agent ID named by a standing request template."""
    if not template:
        return []
    candidates: list[str | None] = [
        template.get("target_id"),
        template.get("peer_agent_id"),
        template.get("gap_finder_agent_id"),
        *(template.get("roundtable_agent_ids") or []),
    ]
    return list(
        dict.fromkeys(agent_id for agent_id in candidates if isinstance(agent_id, str) and agent_id)
    )


def standing_agents_access(
    db: Session, creator_id: str, workspace: Workspace, agent_ids: list[str]
) -> list[Agent]:
    """Every agent named by a standing request must belong to the creator in this project."""
    agents: list[Agent] = []
    for agent_id in dict.fromkeys(agent_ids):
        agent = agent_access(db, creator_id, agent_id, owner=True)
        if (agent.project_id, agent.tenant_id) != (workspace.project_id, workspace.tenant_id):
            raise not_found()
        workspace_access(db, agent.owner_id, workspace.id)
        agents.append(agent)
    return agents


def standing_named_agent_owners(
    db: Session, rule: StandingRequest, workspace: Workspace
) -> set[str]:
    """Current owners of any agent named by the rule's latest template version."""
    version = (
        db.get(StandingRequestVersion, rule.current_version_id) if rule.current_version_id else None
    )
    agent_ids = standing_named_agent_ids(version.template if version else None)
    if not agent_ids:
        return set()
    return {
        agent.owner_id
        for agent in db.scalars(
            select(Agent).where(
                Agent.id.in_(agent_ids),
                Agent.project_id == workspace.project_id,
                Agent.tenant_id == workspace.tenant_id,
            )
        )
    }


def standing_request_permissions(
    db: Session, user_id: str, rule: StandingRequest, workspace: Workspace
) -> dict[str, bool]:
    """Action permissions for a caller already authorized to read the exploration."""
    is_creator = rule.creator_id == user_id
    can_control = (
        is_creator
        or workspace.owner_id == user_id
        or user_id in standing_named_agent_owners(db, rule, workspace)
    )
    mutable = rule.status in {"active", "paused"}
    return {
        "can_edit": is_creator and mutable,
        "can_pause": can_control and rule.status == "active",
        "can_resume": is_creator and rule.status == "paused",
        "can_cancel": can_control and mutable,
    }


def standing_request_access(
    db: Session,
    user_id: str,
    rule_id: str,
    *,
    action: Literal["read", "edit", "pause", "cancel", "resume"] = "read",
    lock: bool = False,
) -> tuple[StandingRequest, Workspace]:
    """Authorize standing request actions; every action first requires exploration read access."""
    query = (
        select(StandingRequest)
        .where(StandingRequest.id == rule_id)
        .execution_options(populate_existing=True)
    )
    rule = db.scalar(query.with_for_update() if lock else query)
    if not rule:
        raise not_found()
    workspace = workspace_access(db, user_id, rule.workspace_id)
    if (rule.project_id, rule.tenant_id) != (workspace.project_id, workspace.tenant_id):
        raise not_found()
    if action == "read":
        return rule, workspace
    if action in {"edit", "resume"}:
        if rule.creator_id != user_id:
            raise Problem(
                403,
                "FORBIDDEN",
                "Only the standing request's creator can edit or resume it.",
            )
        return rule, workspace
    allowed = {rule.creator_id, workspace.owner_id} | standing_named_agent_owners(
        db, rule, workspace
    )
    if user_id not in allowed:
        raise Problem(
            403,
            "FORBIDDEN",
            "Only the creator, the exploration owner, or an owner of a named agent can pause or cancel this standing request.",
        )
    return rule, workspace


def require_promotion_client(client_header: str | None) -> None:
    """MCP clients cannot preview, execute, or inspect local-to-group promotions."""
    if (client_header or "").strip().casefold() == "mcp":
        raise Problem(
            403,
            "FORBIDDEN",
            "MCP clients cannot perform local-to-group promotions.",
        )


def promotion_project_access(
    db: Session, user_id: str, project_id: str, client_header: str | None
) -> Project:
    """Every promotion route requires current human project membership and refuses MCP clients."""
    project = project_access(db, user_id, project_id)
    require_promotion_client(client_header)
    return project


def promotion_workspace_access(
    db: Session,
    user_id: str,
    workspace_id: str,
    client_header: str | None,
    *,
    writable: bool = False,
) -> Workspace:
    """Authorize reading or incrementally promoting into a linked hub exploration."""
    workspace = workspace_access(db, user_id, workspace_id)
    require_promotion_client(client_header)
    if writable and workspace.status == "archived":
        raise Problem(
            409,
            "WORKSPACE_ARCHIVED",
            "Reopen this exploration before promoting additional checkpoints into it.",
        )
    return workspace


def require_section_edit_client(client_header: str | None) -> None:
    """MCP clients cannot create checkpoint drafts from proposed section edits."""
    if (client_header or "").strip().casefold() == "mcp":
        raise Problem(
            403,
            "FORBIDDEN",
            "MCP clients cannot create checkpoint drafts from proposed section edits.",
        )


def section_edit_preview_access(
    db: Session, user_id: str, task_id: str, client_header: str | None
) -> tuple[Any, Workspace]:
    """Authorize previewing a task's proposed section edit as a checkpoint draft."""
    from markov.models import Task

    task = db.get(Task, task_id)
    if not task:
        raise not_found()
    workspace = workspace_access(db, user_id, task.workspace_id)
    if (task.project_id, task.tenant_id) != (workspace.project_id, workspace.tenant_id):
        raise not_found()
    require_section_edit_client(client_header)
    return task, workspace


def promotion_agent_access(db: Session, user_id: str, project: Project, agent_id: str) -> Agent:
    """A mapped hub agent must live in the target project and belong to the promoting user."""
    agent = agent_access(db, user_id, agent_id, owner=True)
    if (agent.project_id, agent.tenant_id) != (project.id, project.tenant_id):
        raise not_found()
    return agent


def require_slack_mutation_client(client_header: str | None) -> None:
    """MCP clients may read Slack bindings/status, never link identities or mutate bindings."""
    if (client_header or "").strip().casefold() == "mcp":
        raise Problem(
            403,
            "FORBIDDEN",
            "MCP clients cannot manage Slack identity links or channel bindings.",
        )


def slack_identity_access(db: Session, user_id: str, identity_id: str) -> SlackIdentity:
    """Only the linked Markov user can inspect or unlink their own Slack identity."""
    identity = db.get(SlackIdentity, identity_id)
    if not identity or identity.user_id != user_id:
        raise not_found()
    return identity


def _is_active_project_owner(db: Session, user_id: str, workspace: Workspace) -> bool:
    role = db.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == workspace.project_id,
            ProjectMember.tenant_id == workspace.tenant_id,
            ProjectMember.user_id == user_id,
            ProjectMember.active.is_(True),
        )
    )
    return role == "owner"


def slack_workspace_bind_access(
    db: Session,
    user_id: str,
    workspace_id: str,
    client_header: str | None,
    *,
    check_archived: bool = True,
) -> Workspace:
    """Binding a Slack channel requires exploration read access, human non-MCP client,
    and either exploration-owner or project-owner authority.
    """
    workspace = workspace_access(db, user_id, workspace_id)
    require_slack_mutation_client(client_header)
    if workspace.owner_id != user_id and not _is_active_project_owner(db, user_id, workspace):
        raise Problem(
            403,
            "FORBIDDEN",
            "Only the exploration owner or project owner can manage Slack channel bindings.",
        )
    if check_archived and workspace.status == "archived":
        raise Problem(
            409,
            "WORKSPACE_ARCHIVED",
            "Reopen this exploration before binding a Slack channel.",
        )
    return workspace


def require_git_binding_client(client_header: str | None) -> None:
    """MCP clients cannot bind, edit, or clear exploration Git repository references."""
    if (client_header or "").strip().casefold() == "mcp":
        raise Problem(
            403,
            "FORBIDDEN",
            "MCP clients cannot bind or change exploration Git repositories.",
        )


def git_binding_access(
    db: Session,
    user_id: str,
    workspace_id: str,
    client_header: str | None,
) -> Workspace:
    """Authorize binding or clearing a Git repository on an exploration.

    Checks exploration read access first so outsiders and removed members receive 404.
    Refuses MCP clients (403), requires exploration owner or active project owner (403),
    and rejects archived explorations (409).
    """
    workspace = workspace_access(db, user_id, workspace_id)
    require_git_binding_client(client_header)
    if workspace.owner_id != user_id and not _is_active_project_owner(db, user_id, workspace):
        raise Problem(
            403,
            "FORBIDDEN",
            "Only the exploration owner or project owner can manage Git repository bindings.",
        )
    if workspace.status == "archived":
        raise Problem(
            409,
            "WORKSPACE_ARCHIVED",
            "Reopen this exploration before changing its Git repository binding.",
        )
    return workspace


def slack_binding_manage_access(
    db: Session,
    user_id: str,
    binding_id: str,
    client_header: str | None,
) -> tuple[SlackChannelBinding, Workspace]:
    """Removing a Slack channel binding requires exploration access and owner/project-owner role."""
    binding = db.get(SlackChannelBinding, binding_id)
    if not binding:
        raise not_found()
    workspace = workspace_access(db, user_id, binding.workspace_id)
    if (binding.tenant_id, binding.project_id) != (workspace.tenant_id, workspace.project_id):
        raise not_found()
    require_slack_mutation_client(client_header)
    if workspace.owner_id != user_id and not _is_active_project_owner(db, user_id, workspace):
        raise Problem(
            403,
            "FORBIDDEN",
            "Only the exploration owner or project owner can remove a Slack channel binding.",
        )
    return binding, workspace


def resolve_slack_user(db: Session, slack_team_id: str, slack_user_id: str) -> User:
    """Slack workspace membership alone grants zero access; require an active linked Markov user."""
    if not slack_team_id or not slack_user_id:
        raise Problem(
            403,
            "SLACK_USER_UNLINKED",
            "Link your Slack account in Markov first with /markov link <code>.",
        )
    identity = db.scalar(
        select(SlackIdentity).where(
            SlackIdentity.slack_team_id == slack_team_id,
            SlackIdentity.slack_user_id == slack_user_id,
        )
    )
    if not identity:
        raise Problem(
            403,
            "SLACK_USER_UNLINKED",
            "Link your Slack account in Markov first with /markov link <code>.",
        )
    user = db.get(User, identity.user_id, populate_existing=True)
    if not user or not user.active:
        raise Problem(403, "SLACK_USER_INACTIVE", "Your linked Markov account is inactive.")
    return user


def resolve_slack_channel_workspace(
    db: Session, user_id: str, slack_team_id: str, slack_channel_id: str
) -> tuple[SlackChannelBinding, Workspace]:
    """Resolve a bound Slack channel and re-verify the caller's current exploration access."""
    if not slack_team_id or not slack_channel_id:
        raise Problem(
            404,
            "SLACK_CHANNEL_UNBOUND",
            "This Slack channel is not bound to a Markov exploration.",
        )
    binding = db.scalar(
        select(SlackChannelBinding).where(
            SlackChannelBinding.slack_team_id == slack_team_id,
            SlackChannelBinding.slack_channel_id == slack_channel_id,
        )
    )
    if not binding:
        raise Problem(
            404,
            "SLACK_CHANNEL_UNBOUND",
            "This Slack channel is not bound to a Markov exploration. Ask an exploration or project owner to bind it in Markov.",
        )
    workspace = workspace_access(db, user_id, binding.workspace_id)
    if (binding.tenant_id, binding.project_id) != (workspace.tenant_id, workspace.project_id):
        raise not_found()
    return binding, workspace


def require_governance_mutation_client(client_header: str | None) -> None:
    """MCP clients cannot suspend agents or activate the project emergency kill switch."""
    if (client_header or "").strip().casefold() == "mcp":
        raise Problem(
            403,
            "FORBIDDEN",
            "MCP clients cannot suspend agents or activate the project emergency kill switch.",
        )


def _is_project_or_team_owner(db: Session, user_id: str, project: Project) -> bool:
    """Whether an already project-authorized caller is a project owner or the team owner."""
    if project.owner_id == user_id:
        return True
    role = db.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project.id,
            ProjectMember.tenant_id == project.tenant_id,
            ProjectMember.user_id == user_id,
            ProjectMember.active.is_(True),
        )
    )
    if role == "owner":
        return True
    team = db.get(Team, project.tenant_id)
    return bool(team and team.owner_id == user_id)


def agent_suspend_access(
    db: Session,
    user_id: str,
    agent_id: str,
    *,
    client_header: str | None = None,
) -> tuple[Agent, Project]:
    """Authorize instant agent suspension: agent owner, project owner, or team owner.

    Read access is checked first so outsiders and removed members always receive 404.
    """
    agent = agent_access(db, user_id, agent_id)
    project = project_access(db, user_id, agent.project_id)
    if agent.tenant_id != project.tenant_id:
        raise not_found()
    require_governance_mutation_client(client_header)
    if agent.owner_id != user_id and not _is_project_or_team_owner(db, user_id, project):
        raise Problem(
            403,
            "FORBIDDEN",
            "Only this agent's owner, a project owner, or the team owner can suspend it.",
        )
    return agent, project


def project_kill_switch_access(
    db: Session,
    user_id: str,
    project_id: str,
    *,
    client_header: str | None = None,
) -> Project:
    """Authorize the project emergency kill switch: project owner or team owner.

    Read access is checked first so outsiders and removed members always receive 404.
    """
    project = project_access(db, user_id, project_id)
    require_governance_mutation_client(client_header)
    if not _is_project_or_team_owner(db, user_id, project):
        raise Problem(
            403,
            "FORBIDDEN",
            "Only a project owner or the team owner can activate the emergency kill switch.",
        )
    return project


def require_session_bridge_client(client_header: str | None) -> None:
    """MCP clients cannot register or disconnect live session bridges."""
    if (client_header or "").strip().casefold() == "mcp":
        raise Problem(
            403,
            "FORBIDDEN",
            "MCP clients cannot attach or disconnect live session bridges.",
        )


def has_active_session_bridge(db: Session, agent_id: str) -> bool:
    """Whether `agent_id` currently has an active linked local runtime session."""
    return (
        db.scalar(
            select(SessionBridge.id)
            .where(SessionBridge.agent_id == agent_id, SessionBridge.status == "active")
            .limit(1)
        )
        is not None
    )


def session_bridge_access(
    db: Session,
    user_id: str,
    bridge_id: str,
    *,
    owner: bool = False,
    bound_runner: Runner | None = None,
    client_header: str | None = None,
) -> tuple[SessionBridge, Agent]:
    """Authorize reading or disconnecting a SessionBridge (404 outsider, 403 non-owner/MCP)."""
    bridge = db.get(SessionBridge, bridge_id)
    if not bridge:
        raise not_found()
    agent = agent_access(db, user_id, bridge.agent_id)
    if (bridge.project_id, bridge.tenant_id) != (agent.project_id, agent.tenant_id):
        raise not_found()
    if bound_runner is not None:
        if bound_runner.agent_id != bridge.agent_id or (
            bridge.runner_id is not None and bridge.runner_id != bound_runner.id
        ):
            raise not_found()
        return bridge, agent
    if owner:
        require_session_bridge_client(client_header)
        if bridge.owner_id != user_id or agent.owner_id != user_id:
            raise Problem(
                403,
                "FORBIDDEN",
                "Only this agent's owner can manage its live session bridges.",
            )
    return bridge, agent
