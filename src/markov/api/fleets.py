from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select

from markov.api.dependencies import DB, Config, Endpoint, Human, IdempotencyKey, Version
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.fleets import delegate_work, observed_delegations, pool_inputs, submit_fleet_work
from markov.models import Checkpoint, Fleet, FleetMember, Project, Task, WorkRequest
from markov.policy import (
    agent_access,
    fleet_access,
    fleet_workspace_access,
    project_access,
    project_handle_available,
    visible_workspaces,
)
from markov.schemas import (
    AgentDelegationCreate,
    FleetCreate,
    FleetDelegationCreate,
    FleetMemberCreate,
    FleetUpdate,
)
from markov.views import (
    artifact_view,
    fleet_view,
    record,
    runner_result,
    runner_task_view,
    task_views,
)

router = APIRouter(prefix="/v1", tags=["fleets"])


def delegation_views(db: DB, requests: list[WorkRequest]) -> list[dict]:
    """People's delegation receipts, with drift computed once per exploration."""
    tasks = [db.get(Task, request.task_id) if request.task_id else None for request in requests]
    views = iter(task_views(db, [task for task in tasks if task]))
    return [
        {"request": record(request), "task": next(views) if task else None}
        for request, task in zip(requests, tasks, strict=True)
    ]


@router.post("/fleets", status_code=201)
def create_fleet(data: FleetCreate, user: Human, db: DB, config: Config) -> dict:
    project = project_access(db, user.id, data.project_id)
    project_handle_available(db, project, data.handle)
    count = (
        db.scalar(
            select(func.count())
            .select_from(Fleet)
            .where(
                Fleet.owner_id == user.id,
                Fleet.project_id == project.id,
            )
        )
        or 0
    )
    if count >= config.max_fleets_per_user:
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
            delegation_policy=data.delegation_policy.model_dump(exclude_unset=True),
        ),
    )
    emit(
        db,
        project,
        "fleet.created",
        f"Created fleet @{fleet.handle}",
        user.id,
        refs={"fleet_id": fleet.id},
    )
    return fleet_view(db, fleet, user.id, config)


@router.get("/fleets")
def list_fleets(project_id: str, user: Human, db: DB, config: Config) -> list[dict]:
    project_access(db, user.id, project_id)
    result = []
    for fleet in db.scalars(
        select(Fleet).where(Fleet.project_id == project_id).order_by(Fleet.created_at)
    ):
        try:
            fleet_access(db, user.id, fleet.id)
        except Problem:
            continue
        result.append(fleet_view(db, fleet, user.id, config))
    return result


@router.get("/fleets/{fleet_id}")
def get_fleet(fleet_id: str, user: Human, db: DB, config: Config) -> dict:
    return fleet_view(db, fleet_access(db, user.id, fleet_id), user.id, config)


@router.patch("/fleets/{fleet_id}")
def update_fleet(
    fleet_id: str, data: FleetUpdate, user: Human, db: DB, config: Config, version: Version
) -> dict:
    fleet = fleet_access(db, user.id, fleet_id, owner=True, lock=True)
    if fleet.version != version:
        raise conflict("This fleet changed. Refresh and try again.")
    for key, value in data.model_dump(exclude_none=True, exclude={"delegation_policy"}).items():
        setattr(fleet, key, value)
    if data.delegation_policy is not None:
        fleet.delegation_policy = data.delegation_policy.model_dump(exclude_unset=True)
    fleet.version += 1
    project = db.get(Project, fleet.project_id)
    assert project is not None
    emit(
        db,
        project,
        "fleet.updated",
        f"Updated fleet @{fleet.handle}",
        user.id,
        refs={"fleet_id": fleet.id},
    )
    return fleet_view(db, fleet, user.id, config)


@router.post("/fleets/{fleet_id}/members", status_code=201)
def add_fleet_member(
    fleet_id: str, data: FleetMemberCreate, user: Human, db: DB, config: Config
) -> dict:
    fleet = fleet_access(db, user.id, fleet_id, owner=True, lock=True)
    agent = agent_access(db, user.id, data.agent_id, owner=True)
    db.refresh(agent, with_for_update=True)
    if (agent.project_id, agent.tenant_id, agent.owner_id) != (
        fleet.project_id,
        fleet.tenant_id,
        fleet.owner_id,
    ):
        raise Problem(422, "INVALID_MEMBER", "Fleet and agent must share owner and project.")
    previous = db.scalar(select(FleetMember).where(FleetMember.agent_id == agent.id))
    if previous:
        if previous.fleet_id == fleet.id:
            raise conflict("This agent is already a member of the fleet.")
        raise Problem(422, "ALREADY_IN_FLEET", "An agent can belong to at most one fleet.")
    count = (
        db.scalar(
            select(func.count()).select_from(FleetMember).where(FleetMember.fleet_id == fleet.id)
        )
        or 0
    )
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
    fleet.version += 1
    project = db.get(Project, fleet.project_id)
    assert project is not None
    emit(
        db,
        project,
        "fleet.member_added",
        f"Added @{agent.handle} to @{fleet.handle}",
        user.id,
        refs={"fleet_id": fleet.id, "agent_id": agent.id},
    )
    return record(member)


@router.delete("/fleets/{fleet_id}/members/{agent_id}")
def remove_fleet_member(fleet_id: str, agent_id: str, user: Human, db: DB) -> dict:
    fleet = fleet_access(db, user.id, fleet_id, owner=True, lock=True)
    member = db.scalar(
        select(FleetMember).where(
            FleetMember.fleet_id == fleet.id, FleetMember.agent_id == agent_id
        )
    )
    if not member:
        raise not_found()
    db.delete(member)
    fleet.version += 1
    project = db.get(Project, fleet.project_id)
    assert project is not None
    emit(
        db,
        project,
        "fleet.member_removed",
        f"Removed agent from @{fleet.handle}",
        user.id,
        refs={"fleet_id": fleet.id, "agent_id": agent_id},
    )
    return {"ok": True}


@router.get("/fleets/{fleet_id}/context-pool")
def get_context_pool(
    fleet_id: str, workspace_id: str, checkpoint_id: str, user: Human, db: DB, config: Config
) -> dict:
    fleet = fleet_access(db, user.id, fleet_id)
    workspace = fleet_workspace_access(db, user.id, fleet, workspace_id)
    checkpoint = db.get(Checkpoint, checkpoint_id)
    if not checkpoint or checkpoint.workspace_id != workspace.id:
        raise not_found()
    artifacts, omitted = pool_inputs(db, fleet, workspace, checkpoint_id, config)
    return {
        "fleet_id": fleet.id,
        "workspace_id": workspace.id,
        "checkpoint_id": checkpoint_id,
        "artifacts": [artifact_view(a, content=True) for a in artifacts],
        "omitted": omitted,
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
    if workspace_id:
        workspace_ids = [fleet_workspace_access(db, user.id, fleet, workspace_id).id]
    else:
        workspace_ids = [w.id for w in visible_workspaces(db, user.id, fleet.project_id)]
    # Audience filtering MUST precede limiting so hidden rows cannot suppress visible work.
    query = select(Task).where(Task.fleet_id == fleet.id, Task.workspace_id.in_(workspace_ids))
    if status:
        query = query.where(Task.status == status)
    return task_views(db, db.scalars(query.order_by(Task.created_at.desc(), Task.id).limit(limit)))


@router.post("/fleets/{fleet_id}/delegations", status_code=201)
def create_fleet_delegations(
    fleet_id: str,
    data: FleetDelegationCreate,
    user: Human,
    db: DB,
    config: Config,
    key: IdempotencyKey,
    http_request: Request,
) -> dict:
    source = http_request.headers.get("x-markov-client", "api")
    requests = submit_fleet_work(
        db,
        user.id,
        fleet_id,
        data,
        key,
        config,
        client_source=source if source in {"web", "cli", "mcp"} else "api",
    )
    return {"delegations": delegation_views(db, requests)}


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
    request = delegate_work(db, endpoint, task_id, attempt_id, data, key, config)
    task = db.get(Task, request.task_id) if request.task_id else None
    return {"request": record(request), "task": runner_task_view(db, task) if task else None}


@router.get("/tasks/{task_id}/attempts/{attempt_id}/delegations")
def observe_delegations(
    task_id: str, attempt_id: str, endpoint: Endpoint, db: DB, epoch: int = Query(ge=1)
) -> dict:
    tasks = observed_delegations(db, endpoint, task_id, attempt_id, epoch)
    # Observation is live progress, not an amendment to the parent's frozen inputs.
    return {
        "delegations": [
            {
                "id": task.id,
                "agent_id": task.agent_id,
                "checkpoint_id": task.checkpoint_id,
                "status": task.status,
                "result": runner_result(task.result),
                "error": task.error,
                "review_status": task.review_status,
            }
            for task in tasks
        ]
    }
