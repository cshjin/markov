from fastapi import APIRouter, Query
from sqlalchemy import select

from markov.api.dependencies import DB, Config, Endpoint, Human, IdempotencyKey, Version
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import Agent, Fleet, FleetMember, Task, User
from markov.policy import agent_access, fleet_access, project_access, workspace_access
from markov.schemas import (
    AgentDelegationCreate,
    FleetCreate,
    FleetDelegationCreate,
    FleetMemberCreate,
    FleetUpdate,
)
from markov.security import canonical_hash
from markov.tasks import fleet_pool_artifacts, make_task
from markov.views import fleet_view, record, task_view

router = APIRouter(prefix="/v1", tags=["fleets"])


def _check_fleet_handle_available(db, project_id: str, handle: str) -> None:  # type: ignore[no-untyped-def]
    from markov.models import ProjectMember

    person_handle = db.scalar(
        select(User.id)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .where(ProjectMember.project_id == project_id, User.handle == handle)
    )
    if person_handle or db.scalar(
        select(Agent.id).where(Agent.project_id == project_id, Agent.handle == handle)
    ):
        raise conflict("A person or agent in this project already uses this handle.")
    if db.scalar(select(Fleet.id).where(Fleet.project_id == project_id, Fleet.handle == handle)):
        raise conflict("A fleet in this project already uses this handle.")


@router.post("/fleets", status_code=201)
def create_fleet(data: FleetCreate, user: Human, db: DB, config: Config) -> dict:
    project = project_access(db, user.id, data.project_id)
    _check_fleet_handle_available(db, project.id, data.handle)
    existing = list(
        db.scalars(select(Fleet.id).where(Fleet.owner_id == user.id, Fleet.project_id == project.id))
    )
    if len(existing) >= config.max_fleets_per_user:
        raise Problem(429, "BUDGET_EXCEEDED", "Fleet limit reached for this project.")
    fleet = persist(
        db,
        Fleet(
            tenant_id=project.tenant_id,
            project_id=project.id,
            owner_id=user.id,
            handle=data.handle,
            name=data.name,
            description=data.description,
            delegation_policy=data.delegation_policy,
        ),
    )
    emit(db, project, "fleet.created", f"Created fleet @{fleet.handle}", user.id, refs={"fleet_id": fleet.id})
    return fleet_view(db, fleet, user.id, config)


@router.get("/fleets")
def list_fleets(project_id: str, user: Human, db: DB, config: Config) -> list[dict]:
    project_access(db, user.id, project_id)
    fleets = list(
        db.scalars(select(Fleet).where(Fleet.project_id == project_id).order_by(Fleet.created_at))
    )
    return [fleet_view(db, f, user.id, config) for f in fleets]


@router.get("/fleets/{fleet_id}")
def get_fleet(fleet_id: str, user: Human, db: DB, config: Config) -> dict:
    fleet = fleet_access(db, user.id, fleet_id)
    return fleet_view(db, fleet, user.id, config)


@router.patch("/fleets/{fleet_id}")
def update_fleet(fleet_id: str, data: FleetUpdate, user: Human, db: DB, config: Config, version: Version) -> dict:
    fleet = fleet_access(db, user.id, fleet_id, owner=True)
    db.refresh(fleet, with_for_update=True)
    if fleet.version != version:
        raise conflict("This fleet changed. Refresh and try again.")
    for key, value in data.model_dump(exclude_none=True).items():
        setattr(fleet, key, value)
    fleet.version += 1
    from markov.models import Project

    proj = db.get(Project, fleet.project_id)
    assert proj is not None
    emit(db, proj, "fleet.updated", f"Updated fleet @{fleet.handle}", user.id, refs={"fleet_id": fleet.id})
    return fleet_view(db, fleet, user.id, config)


@router.post("/fleets/{fleet_id}/members", status_code=201)
def add_fleet_member(fleet_id: str, data: FleetMemberCreate, user: Human, db: DB, config: Config) -> dict:
    fleet = fleet_access(db, user.id, fleet_id, owner=True)
    agent = agent_access(db, user.id, data.agent_id, owner=True)
    if agent.project_id != fleet.project_id or agent.owner_id != fleet.owner_id:
        raise Problem(422, "INVALID_MEMBER", "Fleet and agent must share owner and project.")
    # MVP: one active fleet per agent
    existing_membership = db.scalar(
        select(FleetMember).where(FleetMember.agent_id == agent.id, FleetMember.fleet_id == fleet_id)
    )
    if existing_membership:
        raise conflict("This agent is already a member of the fleet.")
    # Check single-fleet constraint: agent in any fleet in this project
    other = db.scalar(
        select(FleetMember).where(FleetMember.agent_id == agent.id).limit(1)
    )
    if other:
        raise Problem(422, "ALREADY_IN_FLEET", "An agent can belong to at most one fleet in this version.")
    count = len(list(db.scalars(select(FleetMember.id).where(FleetMember.fleet_id == fleet.id))))
    if count >= config.max_fleet_members:
        raise Problem(429, "BUDGET_EXCEEDED", "Fleet member limit reached.")
    member = persist(
        db,
        FleetMember(
            tenant_id=fleet.tenant_id,
            project_id=fleet.project_id,
            fleet_id=fleet.id,
            agent_id=agent.id,
        ),
    )
    from markov.models import Project

    proj = db.get(Project, fleet.project_id)
    assert proj is not None
    emit(
        db,
        proj,
        "fleet.member_added",
        f"Added @{agent.handle} to @{fleet.handle}",
        user.id,
        refs={"fleet_id": fleet.id, "agent_id": agent.id},
    )
    return record(member)


@router.delete("/fleets/{fleet_id}/members/{agent_id}")
def remove_fleet_member(fleet_id: str, agent_id: str, user: Human, db: DB) -> dict:
    fleet = fleet_access(db, user.id, fleet_id, owner=True)
    member = db.scalar(
        select(FleetMember).where(FleetMember.fleet_id == fleet.id, FleetMember.agent_id == agent_id)
    )
    if not member:
        raise not_found()
    db.delete(member)
    db.flush()
    from markov.models import Project

    proj = db.get(Project, fleet.project_id)
    assert proj is not None
    emit(
        db,
        proj,
        "fleet.member_removed",
        f"Removed agent from @{fleet.handle}",
        user.id,
        refs={"fleet_id": fleet.id, "agent_id": agent_id},
    )
    return {"ok": True}


@router.get("/fleets/{fleet_id}/context-pool")
def get_context_pool(
    fleet_id: str,
    workspace_id: str,
    checkpoint_id: str,
    user: Human,
    db: DB,
) -> dict:
    fleet = fleet_access(db, user.id, fleet_id)
    workspace_access(db, user.id, workspace_id)
    # Validate checkpoint belongs to workspace
    from markov.models import Checkpoint

    cp = db.get(Checkpoint, checkpoint_id)
    if not cp or cp.workspace_id != workspace_id:
        raise not_found()
    artifacts = fleet_pool_artifacts(db, fleet.id, workspace_id, checkpoint_id)
    # Apply pool limit for display trimming
    return {
        "fleet_id": fleet.id,
        "workspace_id": workspace_id,
        "checkpoint_id": checkpoint_id,
        "artifacts": [record(a) for a in artifacts],
    }


@router.get("/fleets/{fleet_id}/tasks")
def list_fleet_tasks(
    fleet_id: str,
    user: Human,
    db: DB,
    workspace_id: str | None = None,
    status: str | None = None,
    limit: int = Query(default=100, ge=1, le=300),
) -> list[dict]:
    fleet = fleet_access(db, user.id, fleet_id)
    query = select(Task).where(Task.fleet_id == fleet.id)
    if workspace_id:
        workspace_access(db, user.id, workspace_id)
        query = query.where(Task.workspace_id == workspace_id)
    if status:
        query = query.where(Task.status == status)
    tasks = list(db.scalars(query.order_by(Task.created_at.desc()).limit(limit)))
    return [task_view(db, t) for t in tasks]


@router.post("/fleets/{fleet_id}/delegations", status_code=201)
def create_fleet_delegations(
    fleet_id: str,
    data: FleetDelegationCreate,
    user: Human,
    db: DB,
    config: Config,
    key: IdempotencyKey,
) -> dict:
    from markov.collaboration import check_checkpoint
    from markov.models import Checkpoint

    fleet = fleet_access(db, user.id, fleet_id, owner=True)
    if fleet.status == "paused":
        raise Problem(409, "FLEET_PAUSED", "This fleet is paused.")
    workspace = workspace_access(db, user.id, data.workspace_id)
    check_checkpoint(db, workspace, data.checkpoint_id)
    checkpoint = db.get(Checkpoint, data.checkpoint_id)
    if not checkpoint or checkpoint.workspace_id != workspace.id:
        raise not_found()

    # Budget check per fleet per checkpoint
    existing_count = len(
        list(
            db.scalars(
                select(Task.id).where(Task.fleet_id == fleet.id, Task.checkpoint_id == data.checkpoint_id)
            )
        )
    )
    if existing_count + len(data.items) > config.max_fleet_tasks_per_checkpoint:
        raise Problem(429, "BUDGET_EXCEEDED", "Fleet task budget exceeded for this checkpoint.")

    results = []
    for idx, item in enumerate(data.items):
        target = agent_access(db, user.id, item.target_agent_id, owner=True)
        # Must be fleet member
        member = db.scalar(
            select(FleetMember).where(FleetMember.fleet_id == fleet.id, FleetMember.agent_id == target.id)
        )
        if not member:
            raise Problem(422, "NOT_FLEET_MEMBER", "Target agent must be a fleet member.")

        # Reuse RequestCreate path
        from markov.models import WorkRequest
        from markov.schemas import RequestCreate
        from markov.tasks import make_task

        digest_payload = {
            "fleet_id": fleet.id,
            "workspace_id": workspace.id,
            "item": item.model_dump(),
            "checkpoint_id": data.checkpoint_id,
            "idx": idx,
        }
        idem = f"{canonical_hash(digest_payload)[:32]}:{key[:32]}:{target.id[:8]}:{idx}"[:100]

        # Idempotency: check existing
        prev = db.scalar(
            select(WorkRequest).where(WorkRequest.requester_id == user.id, WorkRequest.idempotency_key == idem)
        )
        if prev:
            task = db.get(Task, prev.task_id) if prev.task_id else None
            results.append({"request": record(prev), "task": task_view(db, task) if task else None})
            continue

        request = persist(
            db,
            WorkRequest(
                tenant_id=workspace.tenant_id,
                project_id=workspace.project_id,
                workspace_id=workspace.id,
                checkpoint_id=data.checkpoint_id,
                requester_id=user.id,
                actor_kind="human",
                actor_id=user.id,
                target_kind="agent",
                target_id=target.id,
                kind=item.kind,
                title=item.title,
                body=item.body,
                fleet_id=fleet.id,
                idempotency_key=idem,
                payload_sha256=canonical_hash(digest_payload),
            ),
        )
        req_create = RequestCreate(
            title=item.title,
            body=item.body,
            checkpoint_id=data.checkpoint_id,
            target_kind="agent",
            target_id=target.id,
            kind=item.kind,
            runner_id=item.runner_id,
            recipe_id=item.recipe_id,
        )
        task = make_task(db, workspace, request, req_create, config, fleet_id=fleet.id)
        # Emit fleet delegation event
        from markov.events import emit

        emit(
            db,
            workspace,
            "fleet.delegation.created",
            f"Fleet @{fleet.handle} delegated to @{target.handle}: {item.title}",
            user.id,
            refs={"fleet_id": fleet.id, "request_id": request.id, "task_id": task.id, "target_agent_id": target.id},
            notify=[("agent", target.id)],
            inbox_kind="agent_task",
        )
        results.append({"request": record(request), "task": task_view(db, task)})

    return {"delegations": results}


@router.post("/tasks/{task_id}/attempts/{attempt_id}/delegations", status_code=201)
def agent_delegate(
    task_id: str,
    attempt_id: str,
    data: AgentDelegationCreate,
    endpoint: Endpoint,
    db: DB,
    config: Config,
    key: IdempotencyKey,
) -> dict:
    from markov.models import Attempt
    from markov.schemas import RequestCreate
    from markov.tasks import check_lease

    task = db.get(Task, task_id)
    if not task or not task.fleet_id:
        raise Problem(422, "NOT_FLEET_TASK", "Only fleet tasks can delegate to fleet members.")
    fleet = db.get(Fleet, task.fleet_id)
    if not fleet or fleet.status == "paused":
        raise Problem(409, "FLEET_PAUSED", "This fleet is paused.")
    # Verify endpoint is the actor
    if endpoint.agent_id != task.agent_id:
        raise not_found()
    # Must be fleet member
    member = db.scalar(select(FleetMember).where(FleetMember.fleet_id == fleet.id, FleetMember.agent_id == endpoint.agent_id))
    if not member:
        raise Problem(403, "FORBIDDEN", "Actor agent is not a fleet member.")
    target_member = db.scalar(select(FleetMember).where(FleetMember.fleet_id == fleet.id, FleetMember.agent_id == data.target_agent_id))
    if not target_member:
        raise Problem(422, "NOT_FLEET_MEMBER", "Target agent must be in the same fleet.")
    # Lease check
    attempt = db.get(Attempt, attempt_id)
    if not attempt or attempt.task_id != task.id:
        raise not_found()
    check_lease(db, endpoint, task_id, attempt_id, attempt.epoch, lock=True)
    # Depth check: prevent second hop
    if task.manifest.get("delegation_depth", 0) >= config.fleet_max_delegation_depth:
        raise Problem(422, "DELEGATION_DEPTH_EXCEEDED", "Delegation depth limit reached.")
    # Budget per checkpoint
    existing_count = len(list(db.scalars(select(Task.id).where(Task.fleet_id == fleet.id, Task.checkpoint_id == task.checkpoint_id))))
    if existing_count >= config.max_fleet_tasks_per_checkpoint:
        raise Problem(429, "BUDGET_EXCEEDED", "Fleet task budget exceeded for this checkpoint.")
    # Idempotency via WorkRequest key
    digest_payload = {"source_task": task.id, "attempt": attempt_id, "item": data.model_dump()}
    idem = f"{attempt_id}:delegate:{canonical_hash(digest_payload)[:32]}"
    from markov.models import WorkRequest

    prev = db.scalar(select(WorkRequest).where(WorkRequest.requester_id == fleet.owner_id, WorkRequest.idempotency_key == idem))
    if prev:
        t = db.get(Task, prev.task_id) if prev.task_id else None
        return {"request": record(prev), "task": task_view(db, t) if t else None}
    workspace = workspace_access(db, fleet.owner_id, task.workspace_id)
    target_agent = db.get(Agent, data.target_agent_id)
    assert target_agent is not None
    request = persist(
        db,
        WorkRequest(
            tenant_id=task.tenant_id,
            project_id=task.project_id,
            workspace_id=task.workspace_id,
            checkpoint_id=task.checkpoint_id,
            requester_id=fleet.owner_id,
            actor_kind="agent",
            actor_id=endpoint.agent_id,
            target_kind="agent",
            target_id=target_agent.id,
            kind=data.kind,
            title=data.title,
            body=data.body,
            fleet_id=fleet.id,
            idempotency_key=idem,
            payload_sha256=canonical_hash(digest_payload),
        ),
    )
    req_create = RequestCreate(
        title=data.title,
        body=data.body,
        checkpoint_id=task.checkpoint_id,
        target_kind="agent",
        target_id=target_agent.id,
        kind=data.kind,
        runner_id=data.runner_id,
        recipe_id=data.recipe_id,
    )
    new_task = make_task(db, workspace, request, req_create, config, fleet_id=fleet.id, delegation_depth=task.manifest.get("delegation_depth", 0) + 1)
    from markov.events import emit

    emit(
        db,
        workspace,
        "fleet.delegation.created",
        f"@{task.manifest['agent']['handle']} delegated to @{target_agent.handle}: {data.title}",
        endpoint.agent_id,
        actor_kind="agent",
        on_behalf_of=fleet.owner_id,
        refs={"fleet_id": fleet.id, "request_id": request.id, "task_id": new_task.id, "source_task_id": task.id, "target_agent_id": target_agent.id},
        notify=[("agent", target_agent.id)],
        inbox_kind="agent_task",
    )
    return {"request": record(request), "task": task_view(db, new_task)}
