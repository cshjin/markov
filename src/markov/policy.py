"""All entry points, including downloads and connector calls, use these checks."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.errors import Problem, not_found
from markov.models import Agent, Fleet, Membership, Project, ProjectMember, Runner, User, Workspace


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


def can_see_workspace(db: Session, user_id: str, workspace_id: str) -> bool:
    try:
        workspace_access(db, user_id, workspace_id)
        return True
    except Problem:
        return False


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


def agent_access(db: Session, user_id: str, agent_id: str, *, owner: bool = False) -> Agent:
    agent = db.get(Agent, agent_id)
    if not agent:
        raise not_found()
    project_access(db, user_id, agent.project_id)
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


def active_runner(db: Session, user_id: str, runner_id: str) -> Runner:
    runner = db.get(Runner, runner_id, populate_existing=True)
    if not runner or runner.owner_id != user_id:
        raise not_found()
    agent = agent_access(db, user_id, runner.agent_id, owner=True)
    db.refresh(agent)
    if runner.status == "revoked":
        raise Problem(403, "RUNNER_REVOKED", "This runner has been revoked.")
    if agent.paused or runner.status == "paused":
        raise Problem(409, "AGENT_PAUSED", "This agent or runner is paused.")
    return runner


def fleet_access(db: Session, user_id: str, fleet_id: str, *, owner: bool = False) -> Fleet:
    fleet = db.get(Fleet, fleet_id)
    if not fleet:
        raise not_found()
    project_access(db, user_id, fleet.project_id)
    if owner and fleet.owner_id != user_id:
        raise Problem(403, "FORBIDDEN", "Only this fleet's owner can manage it.")
    return fleet


def lock_runner_identity(db: Session, runner: Runner) -> None:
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
    active_runner(db, runner.owner_id, runner.id)
