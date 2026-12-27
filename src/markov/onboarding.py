"""Setup progress for one person in one project, derived only from recorded state.

Each step is complete only when the server holds evidence that the person did it:
a credential issued to a terminal through device login, a run computed by a runner
they own in an exploration they can see that has a figure, an agent request with
frozen research evidence, and an invitation a colleague accepted (one they sent, or
the one through which they joined). Demo seed data satisfies none of these, and no
step depends on a capped list or the browser clock.
"""

import time
from typing import Any

from sqlalchemy import ColumnElement, exists, func, or_, select
from sqlalchemy.orm import Session

from markov.models import (
    Credential,
    Invitation,
    ProjectMember,
    ResearchPublication,
    RunAttempt,
    Runner,
    Task,
    User,
)
from markov.policy import project_access, visible_workspaces

MAX_HIDDEN_PROJECTS = 500


def is_onboarding_hidden(user: User | None, project_id: str) -> bool:
    prefs = user.preferences if user and isinstance(user.preferences, dict) else {}
    hidden = prefs.get("onboarding_hidden_projects")
    return isinstance(hidden, list) and project_id in hidden


def set_onboarding_hidden(
    db: Session, user_id: str, project_id: str, *, hidden: bool
) -> dict[str, Any]:
    """Persist whether the caller has hidden the setup card for one authorized project."""
    project = project_access(db, user_id, project_id)
    user = db.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert user is not None
    prefs = dict(user.preferences) if isinstance(user.preferences, dict) else {}
    raw = prefs.get("onboarding_hidden_projects")
    current = list(
        dict.fromkeys(
            pid for pid in (raw if isinstance(raw, list) else []) if isinstance(pid, str) and pid
        )
    )
    if hidden:
        if project.id not in current:
            current.append(project.id)
        if len(current) > MAX_HIDDEN_PROJECTS:
            current = current[-MAX_HIDDEN_PROJECTS:]
    else:
        current = [pid for pid in current if pid != project.id]
    # Assign a fresh dict so SQLAlchemy tracks the JSON column mutation on SQLite & PostgreSQL.
    user.preferences = {**prefs, "onboarding_hidden_projects": current}
    db.flush()
    return {
        "project_id": project.id,
        "hidden": hidden,
        "onboarding_hidden": hidden,
    }


def lists_any(key: str) -> ColumnElement[bool]:
    """The frozen task manifest has at least one entry under key (SQLite and PostgreSQL)."""
    return Task.manifest[(key, 0)].as_string().is_not(None)


def onboarding(db: Session, user_id: str, project_id: str) -> dict[str, Any]:
    """The caller's progress; visible_workspaces checks project access."""
    now = time.time()
    workspaces = visible_workspaces(db, user_id, project_id)
    clients = [
        {"name": name, "expires_at": expires_at}
        for name, expires_at in db.execute(
            select(Credential.name, Credential.expires_at)
            .where(
                Credential.user_id == user_id,
                Credential.device_login.is_(True),
                Credential.revoked_at.is_(None),
                Credential.expires_at > now,
            )
            .order_by(Credential.created_at.desc())
            .limit(5)
        )
    ]

    # A study counts where a runner this person owns completed a run; whose exploration
    # it is does not matter, as long as they can see it.
    computed = set(
        db.scalars(
            select(RunAttempt.workspace_id)
            .join(Runner, Runner.id == RunAttempt.runner_id)
            .where(
                RunAttempt.project_id == project_id,
                RunAttempt.origin == "owner_managed",
                RunAttempt.execution_status == "completed",
                Runner.owner_id == user_id,
            )
            .distinct()
        )
    )
    with_figures = (
        set(
            db.scalars(
                select(ResearchPublication.workspace_id)
                .where(
                    ResearchPublication.workspace_id.in_(computed),
                    ResearchPublication.kind == "figure",
                )
                .distinct()
            )
        )
        if computed
        else set()
    )
    studies = [w for w in workspaces if w.id in with_figures]
    # Archived explorations take no new requests, so links and commands use an open one
    # (most recently updated first, as visible_workspaces orders them).
    study = next((w for w in studies if w.status != "archived"), None)
    figure_id = (
        db.scalar(
            select(ResearchPublication.id)
            .where(
                ResearchPublication.workspace_id == study.id,
                ResearchPublication.kind == "figure",
            )
            .order_by(ResearchPublication.created_at)
            .limit(1)
        )
        if study
        else None
    )

    asked = db.scalar(
        select(
            exists().where(
                Task.project_id == project_id,
                Task.requester_id == user_id,
                or_(lists_any("research_refs"), lists_any("research_annotations")),
            )
        )
    )

    # A colleague counts while they are still an active member: one who joined through
    # your invitation, or the person whose invitation you accepted.
    def active_member(user_column: Any) -> Any:
        return (
            select(ProjectMember.id)
            .join(User, User.id == ProjectMember.user_id)
            .where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_column,
                ProjectMember.active.is_(True),
                User.active.is_(True),
            )
            .exists()
        )

    accepted = Invitation.used_by.is_not(None) & (Invitation.used_by != Invitation.created_by)
    sent = db.scalar(
        select(
            exists().where(
                Invitation.project_id == project_id,
                Invitation.created_by == user_id,
                accepted,
                active_member(Invitation.used_by),
            )
        )
    )
    joined = db.scalar(
        select(
            exists().where(
                Invitation.project_id == project_id,
                Invitation.used_by == user_id,
                accepted,
                active_member(Invitation.created_by),
            )
        )
    )
    pending = db.scalar(
        select(func.count())
        .select_from(Invitation)
        .where(
            Invitation.project_id == project_id,
            Invitation.created_by == user_id,
            Invitation.used_by.is_(None),
            Invitation.expires_at > now,
        )
    )
    members = db.scalar(
        select(func.count())
        .select_from(ProjectMember)
        .join(User, User.id == ProjectMember.user_id)
        .where(
            ProjectMember.project_id == project_id,
            ProjectMember.active.is_(True),
            User.active.is_(True),
        )
    )
    role = db.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user_id,
            ProjectMember.active.is_(True),
        )
    )

    steps: dict[str, dict[str, Any]] = {
        "terminal": {"done": bool(clients), "clients": clients},
        "study": {
            # Done once any such study exists, even if it was archived since.
            "done": bool(studies),
            "workspace_id": study.id if study else None,
            "figure_id": figure_id,
        },
        "ask": {"done": bool(asked)},
        "team": {
            "done": bool(sent or joined),
            "via": "sent" if sent else "joined" if joined else None,
            "pending": pending or 0,
            "members": members or 0,
            "can_invite": role == "owner",
        },
    }
    user = db.get(User, user_id)
    return {
        "steps": steps,
        "done": sum(step["done"] for step in steps.values()),
        "total": len(steps),
        "onboarding_hidden": is_onboarding_hidden(user, project_id),
    }
