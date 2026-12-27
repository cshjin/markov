"""Fleet policy, bounded shared inputs, and transactional delegation.

Fleet mutations and task creation lock the fleet before any agent, runner or task.
Ordinary lease/result operations never acquire a fleet lock. This serializes quota
checks and opposing delegations without introducing an agent -> fleet lock cycle.
"""

import time
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from markov.config import Settings
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import (
    Agent,
    ArtifactVersion,
    Checkpoint,
    Fleet,
    Message,
    Runner,
    Task,
    WorkRequest,
    Workspace,
)
from markov.policy import fleet_access, fleet_member_access, fleet_workspace_access
from markov.schemas import (
    AgentDelegationCreate,
    FleetDelegationCreate,
    FleetDelegationItem,
    FleetPolicy,
    RequestCreate,
)
from markov.security import canonical_hash


def effective_policy(fleet: Fleet, settings: Settings) -> FleetPolicy:
    try:
        raw = FleetPolicy.model_validate(fleet.delegation_policy).model_dump(exclude_unset=True)
    except ValidationError as error:
        raise Problem(
            409,
            "FLEET_POLICY_INVALID",
            "Update this fleet's invalid stored policy before scheduling work.",
        ) from error
    policy = FleetPolicy.model_validate(
        {
            "auto_accept_analysis": settings.fleet_default_auto_accept_analysis,
            "auto_accept_experiment": settings.fleet_default_auto_accept_experiment,
            "max_delegation_depth": settings.fleet_max_delegation_depth,
            "max_fleet_tasks_per_checkpoint": settings.max_fleet_tasks_per_checkpoint,
            **raw,
            "context_pool": {
                "max_pool_items": settings.fleet_pool_max_items,
                "max_pool_chars": settings.fleet_pool_max_chars,
                **raw.get("context_pool", {}),
            },
        }
    )
    # Instance limits are ceilings, not overridable defaults.
    policy.max_delegation_depth = min(
        policy.max_delegation_depth, settings.fleet_max_delegation_depth
    )
    policy.max_fleet_tasks_per_checkpoint = min(
        policy.max_fleet_tasks_per_checkpoint, settings.max_fleet_tasks_per_checkpoint
    )
    policy.context_pool.max_pool_items = min(
        policy.context_pool.max_pool_items, settings.fleet_pool_max_items
    )
    policy.context_pool.max_pool_chars = min(
        policy.context_pool.max_pool_chars, settings.fleet_pool_max_chars
    )
    return policy


def requires_approval(policy: FleetPolicy, operation: str) -> bool:
    return (
        operation in {"recipe", "acp_execute"}
        or not policy.auto_accept_analysis
        or "analysis" in policy.require_approval_for
    )


def pool_inputs(
    db: Session,
    fleet: Fleet,
    workspace: Workspace,
    checkpoint_id: str,
    settings: Settings,
    *,
    exclude_ids: set[str] | None = None,
) -> tuple[list[ArtifactVersion], list[dict[str, Any]]]:
    """Newest eligible publications first; record every excluded reference."""
    policy = effective_policy(fleet, settings).context_pool
    artifacts = db.scalars(
        select(ArtifactVersion)
        .join(Task, Task.id == ArtifactVersion.task_id)
        .where(
            Task.fleet_id == fleet.id,
            Task.workspace_id == workspace.id,
            Task.checkpoint_id == checkpoint_id,
            Task.status == "succeeded",
            Task.project_id == fleet.project_id,
            Task.tenant_id == fleet.tenant_id,
            ArtifactVersion.workspace_id == workspace.id,
            ArtifactVersion.project_id == fleet.project_id,
            ArtifactVersion.tenant_id == fleet.tenant_id,
            # ACP execute changed files are excluded from fleet pools in v1.
            ~ArtifactVersion.path.like("results/%/files/%"),
        )
        .order_by(ArtifactVersion.created_at.desc(), ArtifactVersion.id)
    )
    selected: list[ArtifactVersion] = []
    omitted: list[dict[str, Any]] = []
    remaining = policy.max_pool_chars
    for artifact in artifacts:
        if artifact.id in (exclude_ids or set()):
            continue
        reason = None
        if artifact.kind not in policy.include_kinds:
            reason = "fleet_pool_kind"
        elif len(selected) >= policy.max_pool_items:
            reason = "fleet_pool_items"
        elif len(artifact.content) > remaining:
            reason = "fleet_pool_budget"
        if reason:
            omitted.append({**pool_ref(artifact), "reason": reason})
        else:
            selected.append(artifact)
            remaining -= len(artifact.content)
    return selected, omitted


def pool_ref(artifact: ArtifactVersion) -> dict[str, Any]:
    return {
        "artifact_id": artifact.id,
        "task_id": artifact.task_id,
        "path": artifact.path,
        "sha256": artifact.sha256,
    }


def _new_work(fleet: Fleet, workspace: Workspace) -> None:
    if fleet.status != "active":
        raise Problem(409, "FLEET_PAUSED", "This fleet is paused.")
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before requesting new work.")


def _budget(db: Session, fleet: Fleet, checkpoint_id: str, count: int, settings: Settings) -> None:
    used = (
        db.scalar(
            select(func.count())
            .select_from(Task)
            .where(
                Task.fleet_id == fleet.id,
                Task.checkpoint_id == checkpoint_id,
            )
        )
        or 0
    )
    if used + count > effective_policy(fleet, settings).max_fleet_tasks_per_checkpoint:
        raise Problem(429, "BUDGET_EXCEEDED", "Fleet task budget exceeded for this checkpoint.")


def _replay(db: Session, owner_id: str, key: str, digest: str) -> WorkRequest | None:
    previous = db.scalar(
        select(WorkRequest).where(
            WorkRequest.requester_id == owner_id,
            WorkRequest.idempotency_key == key,
        )
    )
    if previous and previous.payload_sha256 != digest:
        raise conflict("An idempotency key cannot be reused for different work.")
    return previous


def _create(
    db: Session,
    fleet: Fleet,
    workspace: Workspace,
    checkpoint_id: str,
    item: FleetDelegationItem,
    key: str,
    digest: str,
    settings: Settings,
    *,
    parent: Task | None = None,
    client_source: str = "web",
) -> WorkRequest:
    # Local import keeps task construction and fleet policy independent at import time.
    from markov.tasks import make_task, scope_fields, task_origin_message_id

    target = fleet_member_access(db, fleet, item.target_agent_id)
    actor_kind = "agent" if parent else "human"
    actor_id = parent.agent_id if parent else fleet.owner_id
    request = persist(
        db,
        WorkRequest(
            **scope_fields(workspace),
            checkpoint_id=checkpoint_id,
            requester_id=fleet.owner_id,
            actor_kind=actor_kind,
            actor_id=actor_id,
            target_kind="agent",
            target_id=target.id,
            kind=item.kind,
            title=item.title,
            body=item.body,
            fleet_id=fleet.id,
            idempotency_key=key,
            payload_sha256=digest,
        ),
    )
    task = make_task(
        db,
        workspace,
        request,
        RequestCreate(
            title=item.title,
            body=item.body,
            checkpoint_id=checkpoint_id,
            target_kind="agent",
            target_id=target.id,
            kind=item.kind,
            runner_id=item.runner_id,
            recipe_id=item.recipe_id,
            acp_profile=item.acp_profile,
            acceptance_criteria=item.acceptance_criteria,
        ),
        settings,
        fleet=fleet,
        parent=parent,
    )
    parent_message_id = task_origin_message_id(db, parent) if parent else None
    message = persist(
        db,
        Message(
            **scope_fields(workspace),
            actor_kind=actor_kind,
            actor_id=actor_id,
            on_behalf_of=fleet.owner_id,
            body=item.body,
            intent="delegation",
            recipients=[{"kind": "agent", "id": target.id}],
            checkpoint_id=checkpoint_id,
            request_id=request.id,
            task_id=task.id,
            parent_message_id=parent_message_id,
            provenance={
                "fleet_id": fleet.id,
                "parent_task_id": parent.id if parent else None,
                **({"client": client_source} if not parent else {}),
            },
        ),
    )
    workspace.updated_at = time.time()
    emit(
        db,
        workspace,
        "fleet.delegation.created",
        item.title,
        actor_id,
        actor_kind=actor_kind,
        on_behalf_of=fleet.owner_id,
        refs={
            "fleet_id": fleet.id,
            "request_id": request.id,
            "task_id": task.id,
            "parent_task_id": parent.id if parent else None,
            "message_id": message.id,
        },
        notify=[("agent", target.id)],
        inbox_kind="agent_task",
    )
    return request


def submit_fleet_work(
    db: Session,
    user_id: str,
    fleet_id: str,
    data: FleetDelegationCreate,
    key: str,
    settings: Settings,
    *,
    client_source: str = "web",
) -> list[WorkRequest]:
    fleet = fleet_access(db, user_id, fleet_id, owner=True, lock=True)
    workspace = fleet_workspace_access(db, user_id, fleet, data.workspace_id)
    checkpoint = db.get(Checkpoint, data.checkpoint_id)
    if not checkpoint or checkpoint.workspace_id != workspace.id:
        raise not_found()
    # Stable identity is independent of payload. Every row freezes the whole batch
    # digest, so changing batch size/order is also a conflict. The transaction is atomic.
    keys = ["fleet:" + canonical_hash([fleet.id, key, i]) for i in range(len(data.items))]
    payload = data.model_dump()
    for item_payload in payload["items"]:
        if not item_payload["acceptance_criteria"]:
            item_payload.pop("acceptance_criteria")
        if not item_payload.get("acp_profile"):
            item_payload.pop("acp_profile", None)
    digest = canonical_hash(payload)
    previous = _replay(db, user_id, keys[0], digest)
    if previous:
        requests = [previous]
        for item_key in keys[1:]:
            request = _replay(db, user_id, item_key, digest)
            if not request:
                raise conflict("The stored delegation batch is incomplete.")
            requests.append(request)
        return requests
    _new_work(fleet, workspace)
    _budget(db, fleet, checkpoint.id, len(data.items), settings)
    # Lock every target before the first item updates workspace/activity state.
    # Otherwise a later item can wait on an agent whose result is waiting on the
    # workspace row already held by this batch.
    for item in data.items:
        fleet_member_access(db, fleet, item.target_agent_id)
    list(
        db.scalars(
            select(Agent)
            .where(Agent.id.in_({item.target_agent_id for item in data.items}))
            .order_by(Agent.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    # Lock and refresh workspace AFTER agents, then re-verify access and archive status.
    locked_workspace = db.scalar(
        select(Workspace)
        .where(Workspace.id == workspace.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not locked_workspace:
        raise not_found()
    workspace = fleet_workspace_access(db, user_id, fleet, locked_workspace.id)
    _new_work(fleet, workspace)
    return [
        _create(
            db,
            fleet,
            workspace,
            checkpoint.id,
            item,
            item_key,
            digest,
            settings,
            client_source=client_source,
        )
        for item, item_key in zip(data.items, keys, strict=True)
    ]


def runner_parent(
    db: Session,
    runner: Runner,
    task_id: str,
    attempt_id: str,
    epoch: int,
    *,
    lock: bool,
    extra_agent_ids: list[str] | None = None,
) -> tuple[Task, Fleet, Workspace]:
    from markov.tasks import check_lease

    parent = db.get(Task, task_id)
    if not parent or parent.agent_id != runner.agent_id:
        raise not_found()
    if not parent.fleet_id:
        raise Problem(422, "NOT_FLEET_TASK", "Only fleet tasks can delegate.")
    # Fleet first, BEFORE locking agents (in deterministic ID order) and runner/task.
    fleet = fleet_access(db, runner.owner_id, parent.fleet_id, owner=True, lock=lock)
    if lock and extra_agent_ids:
        all_agents = sorted({runner.agent_id, *extra_agent_ids})
        list(
            db.scalars(
                select(Agent)
                .where(
                    Agent.id.in_(all_agents),
                    Agent.project_id == fleet.project_id,
                    Agent.tenant_id == fleet.tenant_id,
                )
                .order_by(Agent.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    parent, _, workspace = check_lease(db, runner, task_id, attempt_id, epoch, lock=lock)
    if lock:
        locked_ws = db.scalar(
            select(Workspace)
            .where(Workspace.id == workspace.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if not locked_ws:
            raise not_found()
        workspace = locked_ws
    fleet_workspace_access(db, runner.owner_id, fleet, workspace.id)
    fleet_member_access(db, fleet, runner.agent_id)
    return parent, fleet, workspace


def delegate_work(
    db: Session,
    runner: Runner,
    task_id: str,
    attempt_id: str,
    data: AgentDelegationCreate,
    key: str,
    settings: Settings,
) -> WorkRequest:
    parent, fleet, workspace = runner_parent(
        db,
        runner,
        task_id,
        attempt_id,
        data.epoch,
        lock=True,
        extra_agent_ids=[data.target_agent_id],
    )
    item_key = "delegate:" + canonical_hash([attempt_id, key])
    payload = data.model_dump()
    if not data.acceptance_criteria:
        payload.pop("acceptance_criteria")
    if not data.acp_profile:
        payload.pop("acp_profile", None)
    digest = canonical_hash(payload)
    previous = _replay(db, fleet.owner_id, item_key, digest)
    if previous:
        return previous
    if parent.status != "running":
        raise Problem(409, "CANCELLATION_REQUESTED", "A cancelling task cannot delegate new work.")
    _new_work(fleet, workspace)
    if data.target_agent_id == runner.agent_id:
        raise Problem(422, "INVALID_TARGET", "Delegate to a different fleet member.")
    depth = parent.manifest.get("delegation_depth", 0)
    allowed_depth = effective_policy(fleet, settings).max_delegation_depth
    frozen_policy = parent.manifest.get("fleet_policy")
    if frozen_policy:
        allowed_depth = min(allowed_depth, frozen_policy["max_delegation_depth"])
    if depth >= allowed_depth:
        raise Problem(422, "DELEGATION_DEPTH_EXCEEDED", "Delegation depth limit reached.")
    _budget(db, fleet, parent.checkpoint_id, 1, settings)
    return _create(
        db, fleet, workspace, parent.checkpoint_id, data, item_key, digest, settings, parent=parent
    )


def observed_delegations(
    db: Session,
    runner: Runner,
    task_id: str,
    attempt_id: str,
    epoch: int,
) -> list[Task]:
    parent, fleet, workspace = runner_parent(db, runner, task_id, attempt_id, epoch, lock=False)
    # Only direct children of this parent's authenticated lease, never the whole fleet.
    return list(
        db.scalars(
            select(Task)
            .where(
                Task.fleet_id == fleet.id,
                Task.workspace_id == workspace.id,
                Task.checkpoint_id == parent.checkpoint_id,
                Task.manifest["parent_task_id"].as_string() == parent.id,
                Task.manifest["parent_attempt_id"].as_string() == attempt_id,
            )
            .order_by(Task.created_at, Task.id)
        )
    )
