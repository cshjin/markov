import time

from fastapi import APIRouter, Body, Query, Request
from sqlalchemy import select, update

from markov.api.dependencies import (
    DB,
    Config,
    Endpoint,
    Human,
    OptionalIdempotencyKey,
    StopAckEndpoint,
    Version,
)
from markov.db import persist
from markov.drift import changed_since, drift_summary, event_cursor, task_drift
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import (
    Agent,
    Approval,
    Event,
    InboxItem,
    Message,
    SessionBridge,
    Task,
    WorkRequest,
)
from markov.objections import dispute_view
from markov.policy import (
    can_see_workspace,
    recipient_access,
    result_reviewers,
    workspace_access,
)
from markov.providers import ModelError
from markov.readiness import task_readiness
from markov.schemas import (
    ApprovalResolve,
    AttemptFailure,
    AttemptInputArtifact,
    AttemptMessage,
    AttemptResult,
    LeaseInput,
    LeaseRenewal,
    ObjectionDispute,
    ProposedEditPreviewDraft,
    ProposedEditPreviewResponse,
    Reconcile,
    RunnerClaim,
    RunnerHeartbeat,
    TaskReview,
)
from markov.section_edits import preview_proposed_edit_draft
from markov.security import canonical_hash
from markov.tasks import (
    approve_task,
    cancel_task,
    check_lease,
    claim_task,
    context_package,
    fail_attempt,
    manifest_input_artifact,
    reconcile_task,
    renew_lease,
    scope_fields,
    standing_event_refs,
    submit_result,
    task_origin_message_id,
)
from markov.views import message_view, record, runner_task_view, task_view

router = APIRouter(prefix="/v1", tags=["delegated work"])


@router.get("/tasks/{task_id}")
def task_detail(task_id: str, user: Human, db: DB, config: Config) -> dict:
    task = db.get(Task, task_id)
    if not task:
        raise not_found()
    workspace = workspace_access(db, user.id, task.workspace_id)
    approval = db.scalar(select(Approval).where(Approval.task_id == task.id))
    readiness = task_readiness(db, task, user.id, config, workspace=workspace, approval=approval)
    return {
        **task_view(db, task, detail=True, workspace=workspace, approval=approval),
        "readiness": readiness,
    }


@router.post("/approvals/{approval_id}/resolve")
def resolve_approval(approval_id: str, data: ApprovalResolve, user: Human, db: DB) -> dict:
    return task_view(
        db,
        approve_task(
            db,
            user.id,
            approval_id,
            data.manifest_sha256,
            data.approved,
            data.note,
            context_sharing=data.context_sharing,
            approved_context_excerpt=data.approved_context_excerpt,
        ),
        detail=True,
    )


@router.post("/tasks/{task_id}/cancel")
def cancel(task_id: str, user: Human, db: DB) -> dict:
    return task_view(db, cancel_task(db, user.id, task_id))


@router.post("/tasks/{task_id}/reconcile")
def reconcile(task_id: str, data: Reconcile, user: Human, db: DB) -> dict:
    return task_view(db, reconcile_task(db, user.id, task_id, data.outcome, data.note))


@router.post(
    "/tasks/{task_id}/proposed-edit/preview-draft",
    status_code=201,
    response_model=ProposedEditPreviewResponse,
)
def preview_proposed_edit(
    task_id: str,
    user: Human,
    db: DB,
    config: Config,
    http_request: Request,
    data: ProposedEditPreviewDraft | None = Body(default=None),
) -> ProposedEditPreviewResponse:
    """Create an author-only checkpoint draft from a task result's proposed section edit."""
    return ProposedEditPreviewResponse.model_validate(
        preview_proposed_edit_draft(
            db,
            user.id,
            task_id,
            data,
            config,
            http_request.headers.get("x-markov-client"),
        )
    )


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
    if canonical_hash(task.manifest) != task.manifest_sha256:
        raise Problem(
            409, "INPUT_INTEGRITY_ERROR", "The frozen task manifest failed its integrity check."
        )
    expected = [criterion["id"] for criterion in task.manifest.get("acceptance_criteria", [])]
    assessments = {assessment.criterion_id: assessment for assessment in data.criteria}
    if len(assessments) != len(data.criteria) or set(assessments) != set(expected):
        raise Problem(
            422,
            "INVALID_ASSESSMENT",
            "Assess each frozen acceptance criterion exactly once, using its criterion ID.",
        )
    if data.status == "accepted" and any(item.status != "met" for item in data.criteria):
        raise Problem(
            422,
            "CRITERIA_NOT_MET",
            "Every acceptance criterion must be assessed as met before accepting this result.",
        )
    task.review_status = data.status
    task.review_note = data.note
    task.reviewed_by = user.id
    task.version += 1
    db.execute(
        update(InboxItem)
        .where(
            InboxItem.workspace_id == workspace.id,
            InboxItem.resolved_at.is_(None),
            InboxItem.kind.in_(["result", "result_review"]),
            InboxItem.refs["task_id"].as_string() == task.id,
        )
        .values(resolved_at=time.time())
        .execution_options(synchronize_session="fetch")
    )
    drift = task_drift(db, task)
    emit(
        db,
        workspace,
        "result.reviewed",
        f"Result {data.status.replace('_', ' ')}: {task.title}",
        user.id,
        refs={
            "task_id": task.id,
            "task_version": task.version,
            "review_status": data.status,
            "note": data.note,
            "criteria": [assessments[criterion_id].model_dump() for criterion_id in expected],
            "input_manifest_sha256": task.manifest_sha256,
            "evidence_id": task.result["evidence_id"] if task.result else None,
            "result_sha256": canonical_hash(task.result),
            # The drift in front of the reviewer when this judgment was recorded.
            "drift_at_review": drift_summary(drift),
            **standing_event_refs(task),
        },
        notify=[
            ("human", recipient)
            for recipient in sorted({task.requester_id, agent.owner_id} - {user.id})
            if can_see_workspace(db, recipient, workspace.id)
        ],
        inbox_kind="reply",
    )
    return task_view(db, task, detail=True, drift=drift)


@router.post("/tasks/{task_id}/objections/{objection_id}/disputes", status_code=201)
def dispute_disposition(
    task_id: str,
    objection_id: str,
    data: ObjectionDispute,
    user: Human,
    db: DB,
    key: OptionalIdempotencyKey,
) -> dict:
    """Record a person's disagreement with how the synthesis disposed of an objection.

    Append-only: it never changes the published result or its ledger. When an
    `Idempotency-Key` header is supplied (scoped to the actor and task), retries with
    the same payload return the existing disagreement without recording a duplicate event.
    """
    task = db.scalar(select(Task).where(Task.id == task_id).with_for_update())
    if not task:
        raise not_found()
    workspace = workspace_access(db, user.id, task.workspace_id)
    reviewers = result_reviewers(db, task, workspace)
    if user.id not in reviewers:
        raise Problem(
            403, "FORBIDDEN", "The requester or an owner can dispute how an objection was handled."
        )
    ledger = (task.result or {}).get("ledger") or {}
    objection = next(
        (item for item in ledger.get("objections", []) if item["id"] == objection_id), None
    )
    disposition = next(
        (item for item in ledger.get("dispositions", []) if item["objection_id"] == objection_id),
        None,
    )
    if not objection or not disposition:
        raise not_found()
    digest = canonical_hash({"task_id": task.id, "objection_id": objection_id, "note": data.note})
    if key is not None:
        existing = db.scalar(
            select(Event)
            .where(
                Event.workspace_id == task.workspace_id,
                Event.kind == "objection.disputed",
                Event.actor_id == user.id,
                Event.refs["task_id"].as_string() == task.id,
                Event.refs["idempotency_key"].as_string() == key,
            )
            .order_by(Event.seq, Event.created_at, Event.id)
            .limit(1)
        )
        if existing:
            if existing.refs.get("payload_sha256") != digest:
                raise Problem(
                    409,
                    "IDEMPOTENCY_CONFLICT",
                    "An idempotency key cannot be reused for a different disagreement on this task.",
                )
            return dispute_view(existing)
    refs: dict[str, object] = {
        "task_id": task.id,
        "objection_id": objection_id,
        "status": disposition["status"],
        "severity": objection["severity"],
        "note": data.note,
        "result_sha256": canonical_hash(task.result),
        **standing_event_refs(task),
    }
    if key is not None:
        refs["idempotency_key"] = key
        refs["payload_sha256"] = digest
    event = emit(
        db,
        workspace,
        "objection.disputed",
        f"Disputed the {disposition['status']} {objection_id} on {task.title}",
        user.id,
        refs=refs,
        notify=[
            ("human", recipient)
            for recipient in sorted(reviewers - {user.id})
            if can_see_workspace(db, recipient, workspace.id)
        ],
        inbox_kind="reply",
    )
    return dispute_view(event)


def same_runner(endpoint: Endpoint, runner_id: str) -> None:
    if endpoint.id != runner_id:
        raise not_found()


@router.post("/runners/{runner_id}/heartbeat")
def heartbeat(
    runner_id: str,
    endpoint: Endpoint,
    db: DB,
    data: RunnerHeartbeat | None = Body(default=None),
) -> dict:
    same_runner(endpoint, runner_id)
    db.refresh(endpoint, with_for_update=True)
    now = time.time()
    endpoint.last_seen = now
    bridge_status: str | None = None
    if data and data.bridge_id:
        bridge = db.get(SessionBridge, data.bridge_id, populate_existing=True)
        if (
            not bridge
            or bridge.agent_id != endpoint.agent_id
            or (bridge.runner_id is not None and bridge.runner_id != endpoint.id)
            or bridge.status != "active"
        ):
            bridge_status = (
                bridge.status if bridge and bridge.agent_id == endpoint.agent_id else "disconnected"
            )
        else:
            bridge.last_seen = now
            bridge_status = "active"
    else:
        db.execute(
            update(SessionBridge)
            .where(SessionBridge.runner_id == endpoint.id, SessionBridge.status == "active")
            .values(last_seen=now)
        )
    if data and data.acp_profile_statuses is not None:
        if endpoint.adapter != "acp":
            raise Problem(
                422,
                "INVALID_REQUEST",
                "Only ACP runners report ACP profile statuses on heartbeats.",
            )
        enrolled = {p["name"] for p in (endpoint.acp_profiles or [])}
        unknown = sorted(set(data.acp_profile_statuses) - enrolled)
        if unknown:
            raise Problem(
                422,
                "INVALID_REQUEST",
                f"Unknown ACP profile name(s) in heartbeat: {', '.join(unknown)}. Re-enroll to change profiles.",
            )
        # Heartbeats update only each enrolled profile's status; definitions and hashes stay fixed.
        endpoint.acp_profiles = [
            {
                **profile,
                "status": data.acp_profile_statuses.get(
                    profile["name"], profile.get("status", "ready")
                ),
            }
            for profile in (endpoint.acp_profiles or [])
        ]
    return {
        "ok": True,
        "server_time": time.time(),
        **({"bridge_status": bridge_status} if bridge_status is not None else {}),
    }


@router.post("/runners/{runner_id}/claim")
def claim(
    runner_id: str,
    endpoint: Endpoint,
    db: DB,
    config: Config,
    data: RunnerClaim | None = Body(default=None),
) -> dict:
    same_runner(endpoint, runner_id)
    if data and data.bridge_id:
        bridge = db.get(SessionBridge, data.bridge_id, populate_existing=True)
        if (
            not bridge
            or bridge.agent_id != endpoint.agent_id
            or (bridge.runner_id is not None and bridge.runner_id != endpoint.id)
            or bridge.status != "active"
        ):
            raise Problem(
                410,
                "BRIDGE_DISCONNECTED",
                "This live session bridge has been disconnected.",
            )
    claimed = claim_task(db, endpoint, config)
    if not claimed:
        return {"task": None}
    task, attempt, package = claimed
    from markov.opencode_runtime import native_prompt

    native = {}
    if endpoint.adapter == "opencode":
        try:
            native = {"native_runtime": native_prompt(package)}
        except ModelError as error:
            # The server builds this prompt, so it fails the task visibly here rather
            # than returning an error that would leave the task first in the queue.
            fail_attempt(db, endpoint, task.id, attempt.id, attempt.epoch, str(error))
            return {"task": None}
    max_runtime_cap = int(
        (task.manifest or {}).get("limits", {}).get("max_runtime_seconds") or config.lease_seconds
    )
    effective_lease = max(1, min(config.lease_seconds, max_runtime_cap))
    return {
        "task": runner_task_view(db, task),
        "attempt": record(attempt),
        "context": package,
        "lease_seconds": effective_lease,
        "deadline_at": attempt.created_at + max_runtime_cap,
        **native,
    }


@router.post("/tasks/{task_id}/attempts/{attempt_id}/ack")
def acknowledge(
    task_id: str, attempt_id: str, data: LeaseInput, endpoint: Endpoint, db: DB, config: Config
) -> dict:
    lease = renew_lease(db, endpoint, task_id, attempt_id, data.epoch, config, acknowledge=True)
    # A cursor belongs to one attempt, so acknowledgement always computes drift.
    return lease_view(db, task_id, lease, None)


@router.post("/tasks/{task_id}/attempts/{attempt_id}/heartbeat")
def renew(
    task_id: str, attempt_id: str, data: LeaseRenewal, endpoint: Endpoint, db: DB, config: Config
) -> dict:
    lease = renew_lease(db, endpoint, task_id, attempt_id, data.epoch, config)
    return lease_view(db, task_id, lease, data.drift_cursor)


def lease_view(db: DB, task_id: str, lease: dict, cursor: int | None) -> dict:
    """A renewed lease also reports drift, so a runner may stop early. It never must.

    Runners receive a summary without titles or paths. With the previous cursor and no
    relevant event since, `input_drift` is null: the last observation still holds.
    """
    task = db.get(Task, task_id)
    assert task is not None
    latest = event_cursor(db)
    if cursor is not None and cursor <= latest and not changed_since(db, task.workspace_id, cursor):
        return {**lease, "input_drift": None, "drift_cursor": latest}
    drift = task_drift(db, task, fresh=True)
    return {**lease, "input_drift": drift_summary(drift), "drift_cursor": latest}


@router.get("/tasks/{task_id}/attempts/{attempt_id}/context")
def get_context(task_id: str, attempt_id: str, epoch: int, endpoint: Endpoint, db: DB) -> dict:
    task, _, _ = check_lease(db, endpoint, task_id, attempt_id, epoch, lock=False)
    return context_package(db, task, endpoint.owner_id)


@router.get(
    "/tasks/{task_id}/attempts/{attempt_id}/inputs/{artifact_id}",
    response_model=AttemptInputArtifact,
)
def get_attempt_input(
    task_id: str,
    attempt_id: str,
    artifact_id: str,
    endpoint: Endpoint,
    db: DB,
    epoch: int = Query(ge=1),
) -> AttemptInputArtifact:
    task, _, _ = check_lease(db, endpoint, task_id, attempt_id, epoch, lock=False)
    return AttemptInputArtifact(**manifest_input_artifact(db, task, endpoint.owner_id, artifact_id))


@router.post("/tasks/{task_id}/attempts/{attempt_id}/result")
def complete(
    task_id: str, attempt_id: str, data: AttemptResult, endpoint: Endpoint, db: DB
) -> dict:
    return runner_task_view(
        db,
        submit_result(
            db, endpoint, task_id, attempt_id, data.epoch, data.input_manifest_sha256, data.result
        ),
    )


@router.post("/tasks/{task_id}/attempts/{attempt_id}/failure")
def failed(task_id: str, attempt_id: str, data: AttemptFailure, endpoint: Endpoint, db: DB) -> dict:
    return runner_task_view(
        db,
        fail_attempt(
            db,
            endpoint,
            task_id,
            attempt_id,
            data.epoch,
            data.error,
            reason=data.reason,
            evidence=data.evidence,
        ),
    )


@router.post("/tasks/{task_id}/attempts/{attempt_id}/cancelled")
def cancelled(
    task_id: str, attempt_id: str, data: LeaseInput, endpoint: StopAckEndpoint, db: DB
) -> dict:
    return runner_task_view(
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
    origin_message_id = task_origin_message_id(db, task)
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
            parent_message_id=origin_message_id,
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
            **standing_event_refs(task),
        },
        notify=[(data.to.kind, data.to.id)],
        inbox_kind="human_request" if request else "mention",
    )
    return {"message": message_view(db, message), "request": record(request) if request else None}
