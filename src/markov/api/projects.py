import secrets
import time

from fastapi import APIRouter, Query, Request
from sqlalchemy import select

from markov.api.dependencies import DB, Config, Human, Version
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.governance import activate_project_kill_switch
from markov.insights import project_outcomes
from markov.models import (
    Agent,
    Credential,
    Invitation,
    Membership,
    Project,
    ProjectMember,
    Runner,
    Task,
    Team,
    User,
    Workspace,
)
from markov.onboarding import onboarding, set_onboarding_hidden
from markov.policy import (
    project_access,
    project_handle_available,
    visible_projects,
    visible_workspaces,
    workspace_access,
)
from markov.schemas import (
    InviteAccept,
    InviteCreate,
    OnboardingVisibility,
    ProjectCreate,
    ProjectKillSwitchReceipt,
    ProjectKillSwitchRequest,
    WorkspaceCreate,
    WorkspaceUpdate,
)
from markov.security import sha256
from markov.views import agent_view, record, task_views, workspace_view

router = APIRouter(prefix="/v1", tags=["projects"])


@router.get("/projects")
def projects(user: Human, db: DB) -> list[dict]:
    return [record(project) for project in visible_projects(db, user.id)]


@router.post("/projects", status_code=201)
def create_project(data: ProjectCreate, user: Human, db: DB) -> dict:
    membership = db.scalar(
        select(Membership).where(
            Membership.tenant_id == data.tenant_id,
            Membership.user_id == user.id,
            Membership.active.is_(True),
        )
    )
    if not membership or membership.role != "owner":
        raise Problem(403, "FORBIDDEN", "A team owner can create projects in this team.")
    project = persist(db, Project(**data.model_dump(), owner_id=user.id))
    persist(
        db,
        ProjectMember(
            tenant_id=project.tenant_id, project_id=project.id, user_id=user.id, role="owner"
        ),
    )
    emit(db, project, "project.created", f"Created {project.name}", user.id)
    return record(project)


@router.get("/projects/{project_id}")
def project_detail(project_id: str, user: Human, db: DB, config: Config) -> dict:
    project = project_access(db, user.id, project_id)
    workspaces = visible_workspaces(db, user.id, project.id)
    ws_ids = [workspace.id for workspace in workspaces]
    members = []
    for membership in db.scalars(
        select(ProjectMember).where(
            ProjectMember.project_id == project.id, ProjectMember.active.is_(True)
        )
    ):
        person = db.get(User, membership.user_id)
        if person and person.active:
            members.append(
                {
                    "id": person.id,
                    "name": person.name,
                    "handle": person.handle,
                    "role": membership.role,
                }
            )
    active_ids = {member["id"] for member in members}
    agents = [
        agent_view(db, a, user.id, config, stats=False)
        for a in db.scalars(
            select(Agent).where(Agent.project_id == project.id).order_by(Agent.created_at)
        )
        if a.owner_id in active_ids
    ]
    tasks = (
        list(
            db.scalars(
                select(Task)
                .where(Task.workspace_id.in_(ws_ids))
                .order_by(Task.created_at.desc())
                .limit(200)
            )
        )
        if ws_ids
        else []
    )
    team = db.get(Team, project.tenant_id)
    assert team is not None
    return {
        "project": record(project),
        "team": record(team),
        "members": members,
        "agents": agents,
        "workspaces": [workspace_view(w) for w in workspaces],
        "tasks": task_views(db, tasks),
    }


@router.get("/projects/{project_id}/onboarding")
def project_onboarding(project_id: str, user: Human, db: DB) -> dict:
    """The signed-in person's setup progress, from recorded state only."""
    project = project_access(db, user.id, project_id)
    return onboarding(db, user.id, project.id)


@router.put("/projects/{project_id}/onboarding/visibility")
def update_project_onboarding_visibility(
    project_id: str, data: OnboardingVisibility, user: Human, db: DB
) -> dict:
    """Persist hiding or showing the setup progress card for this person and project."""
    return set_onboarding_hidden(db, user.id, project_id, hidden=data.hidden)


@router.get("/projects/{project_id}/outcomes")
def get_project_outcomes(
    project_id: str,
    user: Human,
    db: DB,
    days: int = Query(default=30, ge=1, le=3650),
    workspace_id: str | None = None,
) -> dict:
    """Work-completed outcomes, failure classes, and honest usage over visible explorations."""
    return project_outcomes(db, user.id, project_id, days=days, workspace_id=workspace_id)


@router.post("/projects/{project_id}/kill-switch", response_model=ProjectKillSwitchReceipt)
def project_kill_switch_route(
    project_id: str,
    data: ProjectKillSwitchRequest,
    user: Human,
    db: DB,
    request: Request,
) -> dict:
    """Emergency project-wide kill switch: halt all agents, runners, tasks, rules, and pairings."""
    return activate_project_kill_switch(
        db,
        user.id,
        project_id,
        data,
        client_header=request.headers.get("x-markov-client"),
    )


@router.post("/projects/{project_id}/invitations", status_code=201)
def invite(project_id: str, data: InviteCreate, user: Human, db: DB, config: Config) -> dict:
    project = project_access(db, user.id, project_id, admin=True)
    token = secrets.token_urlsafe(32)
    invitation = persist(
        db,
        Invitation(
            tenant_id=project.tenant_id,
            project_id=project.id,
            token_hash=sha256(token),
            email=str(data.email).lower() if data.email else "",
            created_by=user.id,
            expires_at=time.time() + 7 * 86400,
        ),
    )
    emit(db, project, "invitation.created", "Created a one-use project invitation", user.id)
    return {
        "token": token,
        "url": f"{config.app_url.rstrip('/')}/join?token={token}",
        "expires_at": invitation.expires_at,
    }


@router.post("/invitations/accept")
def accept_invitation(data: InviteAccept, user: Human, db: DB) -> dict:
    invitation = db.scalar(
        select(Invitation).where(Invitation.token_hash == sha256(data.token)).with_for_update()
    )
    if (
        not invitation
        or invitation.expires_at <= time.time()
        or (invitation.used_by and invitation.used_by != user.id)
        or (invitation.email and invitation.email != user.email)
    ):
        raise not_found()
    project = db.get(Project, invitation.project_id)
    assert project is not None
    if invitation.used_by == user.id:
        # Retry is idempotent only while the original membership still exists.
        # A removed member cannot replay an old invitation to restore access.
        project_access(db, user.id, project.id)
        return {"project": record(project)}
    project_handle_available(db, project, user.handle, joining_user_id=user.id)
    member = db.scalar(
        select(Membership).where(
            Membership.tenant_id == project.tenant_id, Membership.user_id == user.id
        )
    )
    if not member:
        persist(db, Membership(tenant_id=project.tenant_id, user_id=user.id))
    else:
        member.active = True
    project_member = db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project.id, ProjectMember.user_id == user.id
        )
    )
    if not project_member:
        persist(
            db, ProjectMember(tenant_id=project.tenant_id, project_id=project.id, user_id=user.id)
        )
    else:
        project_member.active = True
    if not invitation.used_by:
        invitation.used_by = user.id
        emit(db, project, "member.joined", f"{user.name} joined the project", user.id)
    return {"project": record(project)}


@router.delete("/projects/{project_id}/members/{member_id}")
def remove_member(project_id: str, member_id: str, user: Human, db: DB) -> dict:
    project = project_access(db, user.id, project_id, admin=True)
    if member_id == project.owner_id:
        raise Problem(422, "OWNER_REQUIRED", "The project owner cannot be removed.")
    member = db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project.id, ProjectMember.user_id == member_id
        )
    )
    if not member:
        raise not_found()
    member.active = False
    for runner in db.scalars(
        select(Runner).where(Runner.project_id == project.id, Runner.owner_id == member_id)
    ):
        runner.status = "revoked"
        for credential in db.scalars(select(Credential).where(Credential.runner_id == runner.id)):
            credential.revoked_at = time.time()
    emit(
        db,
        project,
        "member.removed",
        "Removed a project member and revoked their project runners",
        user.id,
        refs={"user_id": member_id},
    )
    return {"ok": True}


@router.post("/projects/{project_id}/workspaces", status_code=201)
def create_workspace(project_id: str, data: WorkspaceCreate, user: Human, db: DB) -> dict:
    project = project_access(db, user.id, project_id)
    for member_id in data.member_ids:
        project_access(db, member_id, project.id)
    workspace = persist(
        db,
        Workspace(
            **data.model_dump(),
            tenant_id=project.tenant_id,
            project_id=project.id,
            owner_id=user.id,
        ),
    )
    emit(db, workspace, "workspace.created", f"Started exploration: {workspace.title}", user.id)
    return workspace_view(workspace)


@router.patch("/workspaces/{workspace_id}")
def update_workspace(
    workspace_id: str, data: WorkspaceUpdate, user: Human, db: DB, version: Version
) -> dict:
    workspace = workspace_access(db, user.id, workspace_id, owner=True)
    db.refresh(workspace, with_for_update=True)
    if workspace.version != version:
        raise conflict("This exploration changed. Refresh before saving.")
    for member_id in data.member_ids or []:
        project_access(db, member_id, workspace.project_id)
    if data.status == "accepted" and not workspace.accepted_checkpoint_id:
        raise Problem(
            422,
            "DECISION_REQUIRED",
            "Accept a specific checkpoint through a recorded decision first.",
        )
    for key, value in data.model_dump(exclude_none=True).items():
        setattr(workspace, key, value)
    workspace.version += 1
    workspace.updated_at = time.time()
    emit(
        db,
        workspace,
        "workspace.updated",
        f"Updated exploration: {workspace.title}",
        user.id,
        refs={"version": workspace.version},
    )
    # A narrower audience immediately removes resource access. Unclaimed work can
    # remain queued; claimed work is fenced on its next heartbeat/result call.
    return workspace_view(workspace)
