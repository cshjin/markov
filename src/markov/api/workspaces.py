import json
import time

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import func, literal, or_, select
from starlette.background import BackgroundTask

from markov.api.dependencies import DB, Config, Human, IdempotencyKey
from markov.archives import archive_chunks, checkpoint_archive
from markov.collaboration import principals, resolve_request, send_message, submit_request
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import (
    Agent,
    ArtifactVersion,
    BudgetReservation,
    Campaign,
    Checkpoint,
    CheckpointDraft,
    Decision,
    Event,
    Evidence,
    FacilityJob,
    FigureAnnotation,
    FleetMember,
    InboxItem,
    Message,
    Pairing,
    ResearchConfirmation,
    ResearchPublication,
    ResearchRun,
    Task,
    WorkingCopy,
    WorkRequest,
)
from markov.policy import (
    can_see_workspace,
    fleet_access,
    project_access,
    visible_projects,
    visible_workspaces,
    workspace_access,
)
from markov.schemas import (
    DecisionCreate,
    MessageCreate,
    PublishDraft,
    RequestCreate,
    RequestResolve,
    Snapshot,
)
from markov.snapshots import create_draft, prepare_snapshot, publish_draft
from markov.tasks import scope_fields
from markov.views import artifact_view, checkpoint_view, record, task_view

router = APIRouter(prefix="/v1", tags=["shared work"])


@router.get("/workspaces/{workspace_id}")
def workspace_detail(workspace_id: str, user: Human, db: DB) -> dict:
    workspace = workspace_access(db, user.id, workspace_id)
    checkpoints = list(
        db.scalars(
            select(Checkpoint)
            .where(Checkpoint.workspace_id == workspace.id)
            .order_by(Checkpoint.sequence.desc())
        )
    )
    messages = list(
        db.scalars(
            select(Message)
            .where(Message.workspace_id == workspace.id)
            .order_by(Message.created_at.desc())
            .limit(300)
        )
    )
    tasks = list(
        db.scalars(
            select(Task)
            .where(Task.workspace_id == workspace.id)
            .order_by(Task.created_at.desc())
            .limit(200)
        )
    )
    return {
        "workspace": record(workspace),
        "checkpoints": [checkpoint_view(db, cp) for cp in checkpoints],
        "messages": [record(m) for m in reversed(messages)],
        "tasks": [task_view(db, task) for task in tasks],
        "requests": [
            record(r)
            for r in db.scalars(
                select(WorkRequest)
                .where(WorkRequest.workspace_id == workspace.id)
                .order_by(WorkRequest.created_at.desc())
                .limit(200)
            )
        ],
        "decisions": [
            record(d)
            for d in db.scalars(
                select(Decision)
                .where(Decision.workspace_id == workspace.id)
                .order_by(Decision.created_at.desc())
            )
        ],
        "evidence": [
            record(e)
            for e in db.scalars(
                select(Evidence)
                .where(Evidence.workspace_id == workspace.id)
                .order_by(Evidence.created_at.desc())
                .limit(100)
            )
        ],
        "events": [
            record(e)
            for e in db.scalars(
                select(Event)
                .where(Event.workspace_id == workspace.id)
                .order_by(Event.created_at.desc())
                .limit(200)
            )
        ],
        "principals": principals(db, workspace),
    }


@router.post("/workspaces/{workspace_id}/messages", status_code=201)
def post_message(
    workspace_id: str,
    data: MessageCreate,
    user: Human,
    db: DB,
    key: IdempotencyKey,
    request: Request,
) -> dict:
    source = request.headers.get("x-markov-client", "api")
    return record(
        send_message(
            db,
            user.id,
            workspace_id,
            data,
            key,
            source if source in {"web", "cli", "mcp", "opencode"} else "api",
        )
    )


@router.get("/workspaces/{workspace_id}/messages")
def get_messages(
    workspace_id: str,
    user: Human,
    db: DB,
    before: float | None = None,
    limit: int = Query(default=100, ge=1, le=300),
) -> list[dict]:
    workspace_access(db, user.id, workspace_id)
    query = select(Message).where(Message.workspace_id == workspace_id)
    if before is not None:
        query = query.where(Message.created_at < before)
    return [
        record(message)
        for message in reversed(
            list(db.scalars(query.order_by(Message.created_at.desc()).limit(limit)))
        )
    ]


@router.get("/messages/{message_id}")
def message_detail(message_id: str, user: Human, db: DB) -> dict:
    message = db.get(Message, message_id)
    if not message:
        raise not_found()
    workspace_access(db, user.id, message.workspace_id)
    return record(message)


@router.post("/workspaces/{workspace_id}/requests", status_code=201)
def post_request(
    workspace_id: str,
    data: RequestCreate,
    user: Human,
    db: DB,
    config: Config,
    key: IdempotencyKey,
    http_request: Request,
) -> dict:
    source = http_request.headers.get("x-markov-client", "api")
    request = submit_request(
        db,
        user.id,
        workspace_id,
        data,
        key,
        config,
        source if source in {"web", "cli", "mcp", "opencode"} else "api",
    )
    task = db.get(Task, request.task_id) if request.task_id else None
    return {"request": record(request), "task": task_view(db, task, detail=True) if task else None}


@router.post("/requests/{request_id}/resolve")
def answer_request(
    request_id: str, data: RequestResolve, user: Human, db: DB, config: Config
) -> dict:
    return record(
        resolve_request(
            db, user.id, request_id, data.response, data.outcome, config, data.continue_agent
        )
    )


@router.post("/workspaces/{workspace_id}/checkpoint-drafts", status_code=201)
def preview_checkpoint(
    workspace_id: str, data: Snapshot, user: Human, db: DB, config: Config
) -> dict:
    draft, warnings = create_draft(db, user.id, workspace_id, data, config)
    _, manifest, _ = prepare_snapshot(data, config)
    return {"draft": record(draft), "manifest": manifest, "warnings": warnings}


@router.get("/checkpoint-drafts/{draft_id}")
def get_draft(draft_id: str, user: Human, db: DB, config: Config) -> dict:
    draft = db.get(CheckpointDraft, draft_id)
    if not draft or draft.author_id != user.id:
        raise not_found()
    workspace_access(db, user.id, draft.workspace_id)
    _, manifest, warnings = prepare_snapshot(Snapshot.model_validate(draft.snapshot), config)
    return {"draft": record(draft), "manifest": manifest, "warnings": warnings}


@router.post("/checkpoint-drafts/{draft_id}/publish")
def publish_checkpoint(
    draft_id: str, data: PublishDraft, user: Human, db: DB, config: Config
) -> dict:
    checkpoint = publish_draft(
        db, user.id, draft_id, data.manifest_sha256, data.acknowledge_warnings, config
    )
    return checkpoint_view(db, checkpoint)


@router.get("/checkpoints/{checkpoint_id}")
def checkpoint_detail(checkpoint_id: str, user: Human, db: DB) -> dict:
    checkpoint = db.get(Checkpoint, checkpoint_id)
    if not checkpoint:
        raise not_found()
    workspace_access(db, user.id, checkpoint.workspace_id)
    return checkpoint_view(db, checkpoint)


@router.get("/artifacts/{artifact_id}")
def artifact_detail(artifact_id: str, user: Human, db: DB) -> dict:
    artifact = db.get(ArtifactVersion, artifact_id)
    if not artifact:
        raise not_found()
    workspace_access(db, user.id, artifact.workspace_id)
    return artifact_view(artifact, content=True)


@router.get("/artifacts/{artifact_id}/download")
def artifact_download(artifact_id: str, user: Human, db: DB) -> Response:
    artifact = db.get(ArtifactVersion, artifact_id)
    if not artifact:
        raise not_found()
    workspace_access(db, user.id, artifact.workspace_id)
    return Response(
        artifact.content,
        media_type="text/plain",
        headers={
            "Content-Disposition": f'attachment; filename="artifact-{artifact.id[:8]}.txt"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/checkpoints/{checkpoint_id}/download.zip",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
def checkpoint_download_zip(checkpoint_id: str, user: Human, db: DB) -> StreamingResponse:
    checkpoint = db.get(Checkpoint, checkpoint_id)
    if not checkpoint:
        raise not_found()
    workspace_access(db, user.id, checkpoint.workspace_id)
    artifacts = list(
        db.scalars(
            select(ArtifactVersion)
            .where(ArtifactVersion.checkpoint_id == checkpoint.id)
            .order_by(ArtifactVersion.path)
        )
    )
    buffer = checkpoint_archive(checkpoint, artifacts)
    filename = f"checkpoint-c{checkpoint.sequence}-{checkpoint.id[:8]}.zip"
    return StreamingResponse(
        archive_chunks(buffer),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Length": str(buffer.getbuffer().nbytes),
            "Content-Encoding": "identity",
        },
        background=BackgroundTask(buffer.close),
    )


@router.post("/workspaces/{workspace_id}/decisions", status_code=201)
def create_decision(workspace_id: str, data: DecisionCreate, user: Human, db: DB) -> dict:
    workspace = workspace_access(db, user.id, workspace_id)
    db.refresh(workspace, with_for_update=True)
    checkpoint = db.get(Checkpoint, data.checkpoint_id)
    if not checkpoint or checkpoint.workspace_id != workspace.id:
        raise not_found()
    if data.accepts_checkpoint and workspace.owner_id != user.id:
        raise Problem(
            403, "FORBIDDEN", "Only the exploration owner can accept a checkpoint for the team."
        )
    if data.supersedes_id:
        previous = db.get(Decision, data.supersedes_id)
        if not previous or previous.workspace_id != workspace.id:
            raise not_found()
        if previous.author_id != user.id and workspace.owner_id != user.id:
            raise Problem(
                403, "FORBIDDEN", "Only the author or exploration owner can supersede a decision."
            )
        if db.scalar(select(Decision.id).where(Decision.supersedes_id == previous.id)):
            raise conflict("This decision was already superseded.")
    decision = persist(
        db, Decision(**scope_fields(workspace), **data.model_dump(), author_id=user.id)
    )
    if data.accepts_checkpoint:
        workspace.accepted_checkpoint_id = checkpoint.id
        workspace.status = "accepted"
        workspace.version += 1
    workspace.updated_at = time.time()
    emit(
        db,
        workspace,
        "decision.recorded",
        f"Decision: {data.title}",
        user.id,
        refs={
            "decision_id": decision.id,
            "checkpoint_id": checkpoint.id,
            "accepts_checkpoint": data.accepts_checkpoint,
        },
    )
    return record(decision)


def accessible_inbox(user_id: str, db: DB) -> list[InboxItem]:
    owned_agents = list(db.scalars(select(Agent.id).where(Agent.owner_id == user_id)))
    query = (
        select(InboxItem)
        .where(
            ((InboxItem.recipient_kind == "human") & (InboxItem.recipient_id == user_id))
            | ((InboxItem.recipient_kind == "agent") & (InboxItem.recipient_id.in_(owned_agents)))
        )
        .order_by(InboxItem.created_at.desc())
    )
    result = []
    for item in db.scalars(query):
        try:
            project_access(db, user_id, item.project_id)
            if item.workspace_id:
                workspace_access(db, user_id, item.workspace_id)
        except Problem:
            continue
        result.append(item)
    return result


@router.get("/inbox")
def inbox(user: Human, db: DB) -> list[dict]:
    return [record(item) for item in accessible_inbox(user.id, db)[:300]]


@router.post("/inbox/read-all")
def read_all(user: Human, db: DB) -> dict:
    for item in accessible_inbox(user.id, db):
        if not item.read_at:
            item.read_at = time.time()
    return {"ok": True}


@router.post("/inbox/{item_id}/read")
def read_item(item_id: str, user: Human, db: DB) -> dict:
    item = next((item for item in accessible_inbox(user.id, db) if item.id == item_id), None)
    if not item:
        raise not_found()
    item.read_at = item.read_at or time.time()
    return record(item)


@router.get("/activity")
def activity(
    user: Human,
    db: DB,
    project_id: str | None = None,
    before: float | None = None,
    limit: int = Query(default=100, ge=1, le=300),
) -> list[dict]:
    project_ids = (
        [project_id] if project_id else [project.id for project in visible_projects(db, user.id)]
    )
    if project_id:
        project_access(db, user.id, project_id)
    query = select(Event).where(Event.project_id.in_(project_ids))
    if before:
        query = query.where(Event.created_at < before)
    output = []
    for event in db.scalars(query.order_by(Event.created_at.desc())):
        if not event.workspace_id or can_see_workspace(db, user.id, event.workspace_id):
            output.append(record(event))
        if len(output) == limit:
            break
    return output


@router.get("/search")
def search(
    user: Human, db: DB, project_id: str, q: str = Query(min_length=2, max_length=100)
) -> list[dict]:
    workspaces = visible_workspaces(db, user.id, project_id)
    ws_ids = [w.id for w in workspaces]
    if not ws_ids or not q.strip():
        return []
    needle = q.lower()
    results = [
        {
            "kind": "exploration",
            "id": w.id,
            "workspace_id": w.id,
            "title": w.title,
            "excerpt": w.goal[:200],
            "checkpoint_id": None,
        }
        for w in workspaces
        if needle in (w.title + " " + w.goal).lower()
    ][:50]
    search_models: list[
        tuple[
            type[Checkpoint] | type[Decision] | type[Task] | type[Message] | type[ArtifactVersion],
            str,
            str,
            str,
        ]
    ] = [
        (Checkpoint, "title", "summary", "checkpoint"),
        (Decision, "title", "rationale", "decision"),
        (Task, "title", "goal", "task"),
        (Message, "intent", "body", "message"),
        (ArtifactVersion, "path", "content", "artifact"),
    ]
    for model, title_field, content_field, kind in search_models:
        if len(results) >= 50:
            break
        title_col = getattr(model, title_field)
        content_col = getattr(model, content_field)
        checkpoint_col = getattr(model, "checkpoint_id", model.id)
        outcome_col = (
            func.coalesce(Task.result["summary"].as_string(), Task.error, "")
            if model is Task
            else literal("")
        )
        conditions = [content_col.icontains(q, autoescape=True)]
        if model is not Message:
            conditions.append(title_col.icontains(q, autoescape=True))
        if model is Task:
            conditions.append(outcome_col.icontains(q, autoescape=True))
        query = (
            select(
                model.id.label("id"),
                model.workspace_id.label("workspace_id"),
                title_col.label("title"),
                content_col.label("content"),
                checkpoint_col.label("checkpoint_id"),
                outcome_col.label("outcome"),
            )
            .where(
                model.workspace_id.in_(ws_ids),
                or_(*conditions),
            )
            .order_by(model.created_at.desc(), model.id)
            .limit(50 - len(results))
        )
        for row in db.execute(query).mappings():
            text = str(row["content"] or "")
            outcome = str(row["outcome"] or "")
            if model is Task and needle not in text.lower() and needle in outcome.lower():
                text = outcome
            title = (
                f"Discussion ({row['title'].replace('_', ' ')})"
                if model is Message
                else row["title"]
            )
            index = max(0, text.lower().find(needle) - 60)
            results.append(
                {
                    "kind": kind,
                    "id": row["id"],
                    "workspace_id": row["workspace_id"],
                    "title": title,
                    "excerpt": text[index : index + 200],
                    "checkpoint_id": row["checkpoint_id"],
                }
            )
    checkpoint_ids = {r["checkpoint_id"] for r in results if r["checkpoint_id"]}
    versions = (
        {
            (row.id, row.workspace_id): row.sequence
            for row in db.execute(
                select(Checkpoint.id, Checkpoint.workspace_id, Checkpoint.sequence).where(
                    Checkpoint.id.in_(checkpoint_ids), Checkpoint.workspace_id.in_(ws_ids)
                )
            )
        }
        if checkpoint_ids
        else {}
    )
    return [
        {
            **result,
            "checkpoint_sequence": versions.get((result["checkpoint_id"], result["workspace_id"])),
        }
        for result in results
    ]


@router.get("/workspaces/{workspace_id}/export")
def export_workspace(workspace_id: str, user: Human, db: DB) -> Response:
    data = workspace_detail(workspace_id, user, db)
    # UI payloads are deliberately bounded. An explicit export includes the
    # complete observable history, not just the most recent screenful.
    data["messages"] = [
        record(message)
        for message in db.scalars(
            select(Message).where(Message.workspace_id == workspace_id).order_by(Message.created_at)
        )
    ]
    data["tasks"] = [
        task_view(db, task, detail=True)
        for task in db.scalars(
            select(Task).where(Task.workspace_id == workspace_id).order_by(Task.created_at)
        )
    ]
    data["requests"] = [
        record(request)
        for request in db.scalars(
            select(WorkRequest)
            .where(WorkRequest.workspace_id == workspace_id)
            .order_by(WorkRequest.created_at)
        )
    ]
    data["events"] = [
        record(event)
        for event in db.scalars(
            select(Event).where(Event.workspace_id == workspace_id).order_by(Event.created_at)
        )
    ]
    data["evidence"] = [
        record(evidence)
        for evidence in db.scalars(
            select(Evidence)
            .where(Evidence.workspace_id == workspace_id)
            .order_by(Evidence.created_at)
        )
    ]
    data["artifact_contents"] = [
        artifact_view(a, content=True)
        for a in db.scalars(
            select(ArtifactVersion).where(ArtifactVersion.workspace_id == workspace_id)
        )
    ]
    data["fleets"] = []
    # Current project-visible metadata for fleets referenced by this exploration.
    # Historical execution policy remains in each immutable task manifest.
    for fleet_id in sorted({task["fleet_id"] for task in data["tasks"] if task.get("fleet_id")}):
        try:
            fleet = fleet_access(db, user.id, fleet_id)
        except Problem:
            continue
        if (fleet.project_id, fleet.tenant_id) != (
            data["workspace"]["project_id"],
            data["workspace"]["tenant_id"],
        ):
            continue
        data["fleets"].append(
            {
                **record(fleet),
                "members": [
                    record(member)
                    for member in db.scalars(
                        select(FleetMember)
                        .where(
                            FleetMember.fleet_id == fleet.id,
                            FleetMember.project_id == fleet.project_id,
                            FleetMember.tenant_id == fleet.tenant_id,
                        )
                        .order_by(FleetMember.created_at, FleetMember.id)
                    )
                ],
            }
        )
    from markov.research import publication_view
    from markov.research_runs import run_view

    research: dict = {"schema_version": "1.0"}
    export_models: list[
        tuple[
            type[
                ResearchPublication
                | ResearchConfirmation
                | Pairing
                | Campaign
                | BudgetReservation
                | ResearchRun
                | FacilityJob
                | FigureAnnotation
            ],
            str,
        ]
    ] = [
        (ResearchPublication, "publications"),
        (ResearchConfirmation, "confirmations"),
        (Pairing, "pairings"),
        (Campaign, "campaigns"),
        (BudgetReservation, "budget_reservations"),
        (ResearchRun, "runs"),
        (FacilityJob, "facility_jobs"),
        (FigureAnnotation, "annotations"),
    ]
    for model, name in export_models:
        rows = list(
            db.scalars(
                select(model)
                .where(
                    model.workspace_id == workspace_id,
                    model.project_id == data["workspace"]["project_id"],
                    model.tenant_id == data["workspace"]["tenant_id"],
                )
                .order_by(model.created_at, model.id)
            )
        )
        research[name] = [
            publication_view(db, row)
            if isinstance(row, ResearchPublication)
            else run_view(db, row)
            if isinstance(row, ResearchRun)
            else record(row)
            for row in rows
        ]
    copy_ids = {pairing["working_copy_id"] for pairing in research["pairings"]}
    research["working_copies"] = (
        [
            record(copy)
            for copy in db.scalars(
                select(WorkingCopy).where(
                    WorkingCopy.id.in_(copy_ids),
                    WorkingCopy.project_id == data["workspace"]["project_id"],
                    WorkingCopy.tenant_id == data["workspace"]["tenant_id"],
                )
            )
        ]
        if copy_ids
        else []
    )
    data["research"] = research
    data["exported_at"] = time.time()
    data["schema_version"] = "1.1"
    return Response(
        json.dumps(data, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="markov-{workspace_id[:8]}.json"'},
    )
