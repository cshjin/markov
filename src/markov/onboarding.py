"""Setup progress for one person in one project, derived only from recorded state.

Each step is complete only when the server holds evidence that the person did it:
a device-login credential, a study they own that was computed on an enrolled
machine and has a published figure, an agent request with frozen research
evidence, or an invitation they created or accepted. Demo seed data satisfies none
of these, and no step depends on a capped list or the browser clock.
"""

import time
from collections.abc import Iterable
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from markov.models import (
    Credential,
    DeviceCode,
    Invitation,
    ProjectMember,
    ResearchPublication,
    RunAttempt,
    Task,
    User,
    Workspace,
)


def onboarding(db: Session, user_id: str, project_id: str) -> dict[str, Any]:
    """Callers must already have checked project access."""
    now = time.time()
    # Device login stores the approved code's device name on the credential it issues.
    device_names = select(DeviceCode.name).where(
        DeviceCode.user_id == user_id, DeviceCode.consumed.is_(True)
    )
    clients = [
        {"name": name, "expires_at": expires_at}
        for name, expires_at in db.execute(
            select(Credential.name, Credential.expires_at)
            .where(
                Credential.user_id == user_id,
                Credential.kind == "api",
                Credential.revoked_at.is_(None),
                Credential.expires_at > now,
                Credential.name.in_(device_names),
            )
            .order_by(Credential.created_at.desc())
            .limit(5)
        )
    ]

    computed = select(RunAttempt.workspace_id).where(
        RunAttempt.project_id == project_id,
        RunAttempt.origin == "owner_managed",
        RunAttempt.execution_status == "completed",
    )
    with_figure = exists().where(
        ResearchPublication.workspace_id == Workspace.id, ResearchPublication.kind == "figure"
    )
    study = db.scalar(
        select(Workspace)
        .where(
            Workspace.project_id == project_id,
            Workspace.owner_id == user_id,
            Workspace.status != "archived",
            Workspace.id.in_(computed),
            with_figure,
        )
        .order_by(Workspace.updated_at.desc())
        .limit(1)
    )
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

    # Research references live in the frozen manifest; stop at the first match.
    manifests: Iterable[dict[str, Any]] = db.scalars(
        select(Task.manifest)
        .where(Task.project_id == project_id, Task.requester_id == user_id)
        .order_by(Task.created_at.desc())
        .execution_options(yield_per=100)
    )
    asked = any(
        manifest.get("research_refs") or manifest.get("research_annotations")
        for manifest in manifests
    )

    invited = db.scalar(
        select(
            exists().where(
                Invitation.project_id == project_id,
                or_(Invitation.created_by == user_id, Invitation.used_by == user_id),
            )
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
            "done": study is not None,
            "workspace_id": study.id if study else None,
            "figure_id": figure_id,
        },
        "ask": {"done": asked},
        "team": {"done": bool(invited), "members": members or 0, "can_invite": role == "owner"},
    }
    return {
        "steps": steps,
        "done": sum(step["done"] for step in steps.values()),
        "total": len(steps),
    }
