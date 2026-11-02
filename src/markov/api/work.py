import time

from fastapi import APIRouter
from sqlalchemy import select

from markov.api.dependencies import DB, Config, Endpoint, Human, Version
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import Agent, Message, Task, WorkRequest
from markov.policy import recipient_access, workspace_access
from markov.schemas import (
    ApprovalResolve,
    AttemptFailure,
    AttemptMessage,
    AttemptResult,
    LeaseInput,
    Reconcile,
    TaskReview,
)
from markov.security import canonical_hash
from markov.tasks import (
    approve_task,
    cancel_task,
    check_lease,
    claim_task,
    context_package,
    fail_attempt,
    reconcile_task,
    renew_lease,
    scope_fields,
    submit_result,
)
from markov.views import record, task_view

router = APIRouter(prefix="/v1", tags=["delegated work"])


@router.get("/tasks/{task_id}")
def task_detail(task_id: str, user: Human, db: DB) -> dict:
    task = db.get(Task, task_id)
    if not task:
        raise not_found()
    workspace_access(db, user.id, task.workspace_id)
    return task_view(db, task, detail=True)


@router.post("/approvals/{approval_id}/resolve")
def resolve_approval(approval_id: str, data: ApprovalResolve, user: Human, db: DB) -> dict:
    return task_view(
        db,
        approve_task(db, user.id, approval_id, data.manifest_sha256, data.approved, data.note),
        detail=True,
    )


@router.post("/tasks/{task_id}/cancel")
def cancel(task_id: str, user: Human, db: DB) -> dict:
    return task_view(db, cancel_task(db, user.id, task_id))


@router.post("/tasks/{task_id}/reconcile")
def reconcile(task_id: str, data: Reconcile, user: Human, db: DB) -> dict:
    return task_view(db, reconcile_task(db, user.id, task_id, data.outcome, data.note))


@router.post("/tasks/{task_id}/review")
def review_task(task_id: str, data: TaskReview, user: Human, db: DB, version: Version) -> dict:
    task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
    if not task:
        raise not_found()
    workspace = workspace_access(db, user.id, task.workspace_id)
    agent = db.get(Agent, task.agent_id)
    assert agent is not None
    if user.id not in {task.requester_id, workspace.owner_id, agent.owner_id}:
        raise Problem(403, "FORBIDDEN", "The requester or an owner can accept this deliverable.")
    if task.version != version:
        raise conflict("This task changed. Review the current result before accepting it.")
    if task.status != "succeeded":
        raise conflict("A completed result is required before review.")
    task.review_status = data.status
    task.review_note = data.note
    task.reviewed_by = user.id
    task.version += 1
    emit(
        db,
        workspace,
        "result.reviewed",
        f"Result {data.status.replace('_', ' ')}: {task.title}",
        user.id,
        refs={"task_id": task.id, "review_status": data.status},
    )
    return task_view(db, task, detail=True)


def same_runner(endpoint: Endpoint, runner_id: str) -> None:
    if endpoint.id != runner_id:
        raise not_found()


@router.post("/runners/{runner_id}/heartbeat")
def heartbeat(runner_id: str, endpoint: Endpoint) -> dict:
    same_runner(endpoint, runner_id)
    endpoint.last_seen = time.time()
    return {"ok": True, "server_time": time.time()}


@router.post("/runners/{runner_id}/claim")
def claim(runner_id: str, endpoint: Endpoint, db: DB, config: Config) -> dict:
    same_runner(endpoint, runner_id)
    claimed = claim_task(db, endpoint, config)
    if not claimed:
        return {"task": None}
    task, attempt, package = claimed
    return {
        "task": task_view(db, task),
        "attempt": record(attempt),
        "context": package,
        "lease_seconds": config.lease_seconds,
    }


@router.post("/tasks/{task_id}/attempts/{attempt_id}/ack")
def acknowledge(
    task_id: str, attempt_id: str, data: LeaseInput, endpoint: Endpoint, db: DB, config: Config
) -> dict:
    return renew_lease(db, endpoint, task_id, attempt_id, data.epoch, config, acknowledge=True)


@router.post("/tasks/{task_id}/attempts/{attempt_id}/heartbeat")
def renew(
    task_id: str, attempt_id: str, data: LeaseInput, endpoint: Endpoint, db: DB, config: Config
) -> dict:
    return renew_lease(db, endpoint, task_id, attempt_id, data.epoch, config)


@router.get("/tasks/{task_id}/attempts/{attempt_id}/context")
def get_context(task_id: str, attempt_id: str, epoch: int, endpoint: Endpoint, db: DB) -> dict:
    task, _, _ = check_lease(db, endpoint, task_id, attempt_id, epoch, lock=False)
    return context_package(db, task, endpoint.owner_id)


@router.post("/tasks/{task_id}/attempts/{attempt_id}/result")
def complete(
    task_id: str, attempt_id: str, data: AttemptResult, endpoint: Endpoint, db: DB
) -> dict:
    return task_view(
        db,
        submit_result(
            db, endpoint, task_id, attempt_id, data.epoch, data.input_manifest_sha256, data.result
        ),
    )


@router.post("/tasks/{task_id}/attempts/{attempt_id}/failure")
def failed(task_id: str, attempt_id: str, data: AttemptFailure, endpoint: Endpoint, db: DB) -> dict:
    return task_view(db, fail_attempt(db, endpoint, task_id, attempt_id, data.epoch, data.error))


@router.post("/tasks/{task_id}/attempts/{attempt_id}/cancelled")
def cancelled(task_id: str, attempt_id: str, data: LeaseInput, endpoint: Endpoint, db: DB) -> dict:
    return task_view(
        db,
        fail_attempt(
            db,
            endpoint,
            task_id,
            attempt_id,
            data.epoch,
            "Runner confirmed cancellation.",
            cancelled=True,
        ),
    )


@router.post("/tasks/{task_id}/attempts/{attempt_id}/messages", status_code=201)
def agent_message(
    task_id: str, attempt_id: str, data: AttemptMessage, endpoint: Endpoint, db: DB
) -> dict:
    task, _, workspace = check_lease(db, endpoint, task_id, attempt_id, data.epoch)
    recipient_access(db, workspace, data.to.kind, data.to.id)
    request = None
    if data.kind != "message":
        if data.to.kind != "human":
            raise Problem(
                422, "HUMAN_REQUIRED", "Clarifications and judgments must address a person."
            )
        # Agent-created requests are deliberately limited to human intervention.
        # A message to another agent notifies; it cannot create an unbounded task tree.
        request = persist(
            db,
            WorkRequest(
                **scope_fields(workspace),
                checkpoint_id=task.checkpoint_id,
                task_id=task.id,
                requester_id=endpoint.owner_id,
                actor_kind="agent",
                actor_id=endpoint.agent_id,
                target_kind="human",
                target_id=data.to.id,
                kind=data.kind,
                title=f"{data.kind.title()}: {task.title}"[:180],
                body=data.body,
                idempotency_key=f"{attempt_id}:{canonical_hash(data.model_dump())[:32]}",
                payload_sha256=canonical_hash(data.model_dump()),
            ),
        )
    message = persist(
        db,
        Message(
            **scope_fields(workspace),
            actor_kind="agent",
            actor_id=endpoint.agent_id,
            on_behalf_of=endpoint.owner_id,
            body=data.body,
            intent=data.kind,
            recipients=[data.to.model_dump()],
            task_id=task.id,
            checkpoint_id=task.checkpoint_id,
            request_id=request.id if request else None,
        ),
    )
    emit(
        db,
        workspace,
        "agent.message",
        f"Agent {data.kind}: {task.title}",
        endpoint.agent_id,
        actor_kind="agent",
        on_behalf_of=endpoint.owner_id,
        refs={
            "message_id": message.id,
            "task_id": task.id,
            "request_id": request.id if request else None,
        },
        notify=[(data.to.kind, data.to.id)],
        inbox_kind="human_request" if request else "mention",
    )
    return {"message": record(message), "request": record(request) if request else None}
