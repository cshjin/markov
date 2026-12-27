"""Owner-approved live OpenCode / CLI / ACP session bridge metadata & lifecycle.

Privacy and security invariants:
- Private runtime conversation transcripts NEVER enter Markov's database.
- Local filesystem paths and runtime endpoint credentials NEVER enter Markov.
- Attaching a session bridge NEVER mutates `agent.policy`.
- Teammate questions to an agent with an active session bridge ALWAYS require explicit
  owner approval choosing `shared_only` or a bounded, redacted `owner_approved_excerpt`.
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.db import persist
from markov.errors import Problem, not_found
from markov.events import emit
from markov.models import Project, Runner, SessionBridge
from markov.policy import (
    agent_access,
    can_see_workspace,
    require_session_bridge_client,
    session_bridge_access,
    workspace_access,
)
from markov.schemas import SessionBridgeCreate


def session_bridge_view(
    db: Session,
    bridge: SessionBridge,
    viewer_id: str,
) -> dict[str, Any]:
    """Project-safe view of one SessionBridge; never exposes paths, tokens, or hidden workspaces."""
    visible_workspace_id: str | None = None
    if bridge.workspace_id and can_see_workspace(db, viewer_id, bridge.workspace_id):
        visible_workspace_id = bridge.workspace_id
    view: dict[str, Any] = {
        "id": bridge.id,
        "agent_id": bridge.agent_id,
        "runner_id": bridge.runner_id,
        "owner_id": bridge.owner_id,
        "runtime_kind": bridge.runtime_kind,
        "session_title": bridge.session_title,
        "workspace_id": visible_workspace_id,
        "context_sharing_default": bridge.context_sharing_default,
        "status": bridge.status,
        "last_seen": bridge.last_seen,
        "created_at": bridge.created_at,
    }
    if viewer_id == bridge.owner_id:
        view["session_ref"] = bridge.session_ref
    return view


def active_agent_session_bridges(
    db: Session,
    agent_id: str,
    viewer_id: str,
) -> list[dict[str, Any]]:
    bridges = list(
        db.scalars(
            select(SessionBridge)
            .where(
                SessionBridge.agent_id == agent_id,
                SessionBridge.status == "active",
            )
            .order_by(SessionBridge.last_seen.desc(), SessionBridge.id)
        )
    )
    return [session_bridge_view(db, bridge, viewer_id) for bridge in bridges]


def list_agent_session_bridges(
    db: Session,
    viewer_id: str,
    agent_id: str,
) -> list[dict[str, Any]]:
    agent = agent_access(db, viewer_id, agent_id)
    bridges = list(
        db.scalars(
            select(SessionBridge)
            .where(
                SessionBridge.agent_id == agent.id,
                SessionBridge.project_id == agent.project_id,
                SessionBridge.tenant_id == agent.tenant_id,
            )
            .order_by(SessionBridge.last_seen.desc(), SessionBridge.created_at.desc())
        )
    )
    return [session_bridge_view(db, bridge, viewer_id) for bridge in bridges]


def create_session_bridge(
    db: Session,
    user_id: str,
    agent_id: str,
    data: SessionBridgeCreate,
    *,
    bound_runner: Runner | None = None,
    client_header: str | None = None,
) -> dict[str, Any]:
    """Attach or refresh a live local session label on an agent without changing `agent.policy`."""
    if bound_runner is not None:
        if bound_runner.agent_id != agent_id:
            raise not_found()
        agent = agent_access(db, user_id, agent_id, owner=True)
        resolved_runner_id: str | None = bound_runner.id
    else:
        agent = agent_access(db, user_id, agent_id, owner=True)
        require_session_bridge_client(client_header)
        resolved_runner_id = None
        if data.runner_id is not None:
            runner = db.get(Runner, data.runner_id)
            if (
                not runner
                or runner.agent_id != agent.id
                or runner.owner_id != user_id
                or runner.status == "revoked"
            ):
                raise Problem(
                    422,
                    "INVALID_RUNNER",
                    "Select an active or paused runner belonging to this agent.",
                )
            resolved_runner_id = runner.id

    # Lock Agent before mutating SessionBridge (matches global lock hierarchy: Agent -> SessionBridge).
    db.refresh(agent, with_for_update=True)

    resolved_workspace_id: str | None = None
    if data.workspace_id is not None:
        workspace = workspace_access(db, user_id, data.workspace_id)
        if (workspace.project_id, workspace.tenant_id) != (agent.project_id, agent.tenant_id):
            raise not_found()
        resolved_workspace_id = workspace.id

    now = time.time()
    title = data.session_title or data.session_ref

    existing = db.scalar(
        select(SessionBridge)
        .where(
            SessionBridge.agent_id == agent.id,
            SessionBridge.runtime_kind == data.runtime_kind,
            SessionBridge.session_ref == data.session_ref,
            SessionBridge.status == "active",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if existing is not None:
        existing.session_title = title
        if resolved_runner_id is not None:
            existing.runner_id = resolved_runner_id
        existing.workspace_id = resolved_workspace_id
        existing.context_sharing_default = data.context_sharing_default
        existing.last_seen = now
        bridge = existing
    else:
        bridge = persist(
            db,
            SessionBridge(
                tenant_id=agent.tenant_id,
                project_id=agent.project_id,
                agent_id=agent.id,
                runner_id=resolved_runner_id,
                owner_id=agent.owner_id,
                runtime_kind=data.runtime_kind,
                session_ref=data.session_ref,
                session_title=title,
                workspace_id=resolved_workspace_id,
                context_sharing_default=data.context_sharing_default,
                status="active",
                last_seen=now,
            ),
        )

    project = db.get(Project, agent.project_id)
    assert project is not None
    emit(
        db,
        project,
        "session_bridge.connected",
        f"Linked {bridge.runtime_kind} session to @{agent.handle}",
        user_id,
        refs={
            "agent_id": agent.id,
            "bridge_id": bridge.id,
            "runner_id": bridge.runner_id,
            "runtime_kind": bridge.runtime_kind,
        },
    )
    return session_bridge_view(db, bridge, user_id)


def disconnect_session_bridge(
    db: Session,
    user_id: str,
    bridge_id: str,
    *,
    bound_runner: Runner | None = None,
    client_header: str | None = None,
) -> dict[str, Any]:
    """Owner or bound runner disconnects a session bridge cleanly (`status = 'disconnected'`)."""
    bridge, agent = session_bridge_access(
        db,
        user_id,
        bridge_id,
        owner=True,
        bound_runner=bound_runner,
        client_header=client_header,
    )
    db.refresh(agent, with_for_update=True)
    db.refresh(bridge, with_for_update=True)
    now = time.time()
    was_active = bridge.status != "disconnected"
    bridge.status = "disconnected"
    bridge.last_seen = now
    if was_active:
        project = db.get(Project, agent.project_id)
        assert project is not None
        emit(
            db,
            project,
            "session_bridge.disconnected",
            f"Disconnected {bridge.runtime_kind} session from @{agent.handle}",
            user_id,
            refs={
                "agent_id": agent.id,
                "bridge_id": bridge.id,
                "runner_id": bridge.runner_id,
                "runtime_kind": bridge.runtime_kind,
            },
        )
    return session_bridge_view(db, bridge, user_id)


def disconnect_agent_bridges(
    db: Session,
    *,
    agent_id: str | None = None,
    runner_id: str | None = None,
    project_id: str | None = None,
    now: float | None = None,
) -> int:
    """Disconnect active/paused bridges when a runner is revoked or agent/project is halted."""
    ts = now if now is not None else time.time()
    query = select(SessionBridge).where(SessionBridge.status != "disconnected")
    if agent_id is not None:
        query = query.where(SessionBridge.agent_id == agent_id)
    if runner_id is not None:
        query = query.where(SessionBridge.runner_id == runner_id)
    if project_id is not None:
        query = query.where(SessionBridge.project_id == project_id)
    bridges = list(
        db.scalars(
            query.order_by(SessionBridge.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for bridge in bridges:
        bridge.status = "disconnected"
        bridge.last_seen = ts
    return len(bridges)
