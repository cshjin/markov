import json
import time
from typing import Annotated, Any, Literal

import anyio
from fastapi import APIRouter, File, Header, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, func, literal, or_, select
from starlette.background import BackgroundTask

from markov.api.dependencies import (
    DB,
    BriefAuth,
    Config,
    Human,
    IdempotencyKey,
    client_source,
    expected_version,
    request_token,
)
from markov.archives import archive_chunks, checkpoint_archive
from markov.attachments import stage_upload
from markov.collaboration import (
    principals,
    resolve_request_with_notice,
    send_message,
    submit_request,
)
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.git_refs import build_git_binding
from markov.insights import inbox_digest
from markov.models import (
    Agent,
    ArtifactComment,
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
    MessageAttachment,
    Pairing,
    ResearchConfirmation,
    ResearchPublication,
    ResearchRun,
    StandingRequest,
    StandingRequestFiring,
    StandingRequestVersion,
    Task,
    WorkingCopy,
    WorkRequest,
    Workspace,
)
from markov.policy import (
    artifact_access,
    can_see_workspace,
    fleet_access,
    git_binding_access,
    project_access,
    require_comment_mutation_client,
    visible_projects,
    visible_workspaces,
    workspace_access,
)
from markov.providers import ModelError, suggest_request
from markov.realtime import broker
from markov.schemas import (
    DecisionCreate,
    GitBindingUpdate,
    MessageCreate,
    PublishDraft,
    RequestCreate,
    RequestDraftRequest,
    RequestResolve,
    Snapshot,
)
from markov.security import authenticate
from markov.snapshots import create_draft, prepare_snapshot, publish_draft
from markov.tasks import scope_fields
from markov.views import (
    artifact_view,
    checkpoint_view,
    message_view,
    message_views,
    record,
    task_view,
    task_views,
    workspace_view,
)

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
            .order_by(Message.created_at.desc(), Message.id.desc())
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
    from markov.promotions import workspace_promotion_summary
    from markov.standing import workspace_standing_requests

    return {
        "workspace": workspace_view(workspace),
        "promotion": workspace_promotion_summary(db, workspace),
        "checkpoints": [checkpoint_view(db, cp) for cp in checkpoints],
        "messages": message_views(db, reversed(messages)),
        "tasks": task_views(db, tasks),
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
                .where(
                    Evidence.workspace_id == workspace.id,
                    Evidence.kind != "failure_diagnostic",
                )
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
        "standing_requests": workspace_standing_requests(db, user.id, workspace.id, limit=100),
        "principals": principals(db, workspace),
    }


@router.patch("/workspaces/{workspace_id}/git-binding")
def update_workspace_git_binding(
    workspace_id: str,
    data: GitBindingUpdate,
    user: Human,
    db: DB,
    request: Request,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> dict:
    workspace = git_binding_access(
        db, user.id, workspace_id, request.headers.get("x-markov-client")
    )
    version = expected_version(if_match)
    db.refresh(workspace, with_for_update=True)
    if workspace.status == "archived":
        raise Problem(
            409,
            "WORKSPACE_ARCHIVED",
            "Reopen this exploration before changing its Git repository binding.",
        )
    if workspace.version != version:
        raise Problem(
            409,
            "VERSION_CONFLICT",
            "This exploration changed. Refresh before saving.",
        )
    previous = workspace.git_binding
    now = time.time()
    if data.clear:
        if any(
            value is not None and value != ""
            for value in (data.repo_url, data.branch, data.commit, data.subdir)
        ):
            raise Problem(
                422,
                "INVALID_GIT_BINDING",
                "Cannot combine clear=true with repository fields.",
            )
        workspace.git_binding = None
        workspace.version += 1
        workspace.updated_at = now
        emit(
            db,
            workspace,
            "workspace.git_binding_updated",
            "Unbound Git repository from exploration",
            user.id,
            refs={
                "action": "cleared",
                "provider": None,
                "owner_repo": None,
                "branch": None,
                "commit": None,
                "subdir": None,
            },
        )
        return workspace_view(workspace)

    if not data.repo_url:
        raise Problem(422, "INVALID_GIT_URL", "Repository URL is required.")
    binding = build_git_binding(
        repo_url=data.repo_url,
        branch=data.branch,
        commit=data.commit,
        subdir=data.subdir,
        updated_by=user.id,
        updated_at=now,
    )
    workspace.git_binding = binding
    workspace.version += 1
    workspace.updated_at = now
    label = binding["owner_repo"] or binding["repo_url"]
    ref_parts = [
        part
        for part in (binding["branch"], binding["commit"][:7] if binding["commit"] else None)
        if part
    ]
    suffix = f" ({' · '.join(ref_parts)})" if ref_parts else ""
    summary = f"Bound Git repository: {label}{suffix}"[:500]
    emit(
        db,
        workspace,
        "workspace.git_binding_updated",
        summary,
        user.id,
        refs={
            "action": "bound" if previous is None else "updated",
            "provider": binding["provider"],
            "owner_repo": binding["owner_repo"],
            "branch": binding["branch"],
            "commit": binding["commit"],
            "subdir": binding["subdir"],
        },
    )
    return workspace_view(workspace)


@router.post("/workspaces/{workspace_id}/messages", status_code=201)
def post_message(
    workspace_id: str,
    data: MessageCreate,
    user: Human,
    db: DB,
    config: Config,
    key: IdempotencyKey,
    request: Request,
) -> dict:
    source = request.headers.get("x-markov-client", "api")
    return message_view(
        db,
        send_message(
            db,
            user.id,
            workspace_id,
            data,
            key,
            source if source in {"web", "cli", "mcp", "opencode"} else "api",
            config,
        ),
    )


@router.get("/workspaces/{workspace_id}/messages")
def get_messages(
    workspace_id: str,
    user: Human,
    db: DB,
    before: float | None = None,
    before_id: str | None = Query(default=None, min_length=1, max_length=64),
    limit: int = Query(default=100, ge=1, le=300),
) -> list[dict]:
    workspace_access(db, user.id, workspace_id)
    if before_id is not None and before is None:
        raise Problem(422, "INVALID_REQUEST", "before_id requires before.")
    query = select(Message).where(Message.workspace_id == workspace_id)
    if before is not None:
        if before_id is not None:
            query = query.where(
                or_(
                    Message.created_at < before,
                    and_(Message.created_at == before, Message.id < before_id),
                )
            )
        else:
            query = query.where(Message.created_at < before)
    rows = list(
        db.scalars(query.order_by(Message.created_at.desc(), Message.id.desc()).limit(limit))
    )
    return message_views(db, reversed(rows))


@router.get("/messages/{message_id}")
def message_detail(message_id: str, user: Human, db: DB) -> dict:
    message = db.get(Message, message_id)
    if not message:
        raise not_found()
    workspace_access(db, user.id, message.workspace_id)
    return message_view(db, message)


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
    source = client_source(http_request)
    if data.source_comment_id:
        workspace_access(db, user.id, workspace_id)
        require_comment_mutation_client(http_request.headers.get("x-markov-client"))
    request = submit_request(
        db,
        user.id,
        workspace_id,
        data,
        key,
        config,
        source,
    )
    task = db.get(Task, request.task_id) if request.task_id else None
    return {"request": record(request), "task": task_view(db, task, detail=True) if task else None}


@router.post("/workspaces/{workspace_id}/request-draft")
async def request_draft(
    workspace_id: str,
    data: RequestDraftRequest,
    auth: BriefAuth,
    request: Request,
    config: Config,
) -> dict:
    """Suggest a handoff from the visible discussion. Creates nothing.

    Authentication uses a short read session, so no write session (or SQLite's writer
    lock) stays open while the model answers.
    """
    database = request.app.state.database

    def load() -> tuple[list[dict[str, Any]], str, str, str | None]:
        with database.session() as session:
            workspace = workspace_access(session, auth.user.id, workspace_id)
            if workspace.status == "archived":
                raise conflict("Reopen this exploration before drafting work from it.")
            checkpoint = session.get(Checkpoint, data.checkpoint_id) if data.checkpoint_id else None
            if data.checkpoint_id and (not checkpoint or checkpoint.workspace_id != workspace.id):
                raise not_found()
            if data.message_ids:
                rows = list(
                    session.scalars(
                        select(Message)
                        .where(
                            Message.id.in_(data.message_ids),
                            Message.workspace_id == workspace.id,
                        )
                        .order_by(Message.created_at.asc())
                    )
                )
            else:
                rows = list(
                    session.scalars(
                        select(Message)
                        .where(Message.workspace_id == workspace.id)
                        .order_by(Message.created_at.desc())
                        .limit(25)
                    )
                )
                rows.reverse()
            names = {p["id"]: p for p in principals(session, workspace)}
            transcript = [
                {
                    "id": m.id,
                    "author": names.get(m.actor_id, {}).get("handle") or m.actor_id,
                    "kind": m.actor_kind,
                    "intent": m.intent,
                    "body": m.body[:4000],
                }
                for m in rows
            ]
            label = (
                f"c{checkpoint.sequence} · {checkpoint.title}"
                if checkpoint
                else "unpublished checkpoint"
            )
            return (
                transcript,
                (workspace.goal or workspace.title),
                label,
                (checkpoint.id if checkpoint else None),
            )

    transcript, goal, label, checkpoint_id = await anyio.to_thread.run_sync(load)
    if not transcript:
        raise Problem(422, "EMPTY_DISCUSSION", "There is no discussion to draft from yet.")
    try:
        suggestion = await suggest_request(config, transcript, goal=goal, checkpoint_label=label)
    except ModelError as error:
        raise Problem(503, "DRAFT_UNAVAILABLE", str(error)) from error
    allowed_kinds = {"analysis", "experiment", "clarification", "review", "decision"}
    kind = suggestion.get("kind") if suggestion.get("kind") in allowed_kinds else "analysis"
    human_kinds = {"clarification", "review", "decision"}
    target_kind = suggestion.get("target_kind")
    if kind in human_kinds:
        target_kind = "human"
    elif target_kind not in {"agent", "human"}:
        target_kind = "agent"
    criteria = suggestion.get("acceptance_criteria")
    if not isinstance(criteria, list):
        criteria = []
    criteria = [str(item).strip()[:500] for item in criteria if str(item).strip()][:12]
    title = str(suggestion.get("title") or "").strip()[:180]
    body = str(suggestion.get("body") or "").strip()[:4000]
    if not title or not body:
        raise Problem(502, "DRAFT_INVALID", "The model did not return a usable draft.")
    return {
        "title": title,
        "body": body,
        "kind": kind,
        "target_kind": target_kind,
        "acceptance_criteria": criteria,
        "rationale": str(suggestion.get("rationale") or "").strip()[:500],
        "checkpoint_id": checkpoint_id,
        "source_message_ids": [message["id"] for message in transcript],
    }


@router.post("/requests/{request_id}/resolve")
def answer_request(
    request_id: str,
    data: RequestResolve,
    user: Human,
    db: DB,
    config: Config,
    http_request: Request,
) -> dict:
    resolved, notice = resolve_request_with_notice(
        db,
        user.id,
        request_id,
        data.response,
        data.outcome,
        config,
        data.continue_agent,
        client_source=client_source(http_request),
    )
    view = record(resolved)
    if notice:
        view["continuation_notice"] = notice
    return view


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
    artifact, _ = artifact_access(db, user.id, artifact_id)
    return artifact_view(artifact, content=True)


@router.get("/artifacts/{artifact_id}/download")
def artifact_download(artifact_id: str, user: Human, db: DB) -> Response:
    artifact, _ = artifact_access(db, user.id, artifact_id)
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


@router.get("/inbox/digest")
def get_inbox_digest(
    user: Human,
    db: DB,
    project_id: str | None = None,
    bucket: Literal["needs_approval", "needs_decision", "awaiting_review", "fyi"] | None = None,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=25, ge=1, le=100),
) -> dict:
    """Grouped 'Today'-style digest of open authorized inbox items."""
    return inbox_digest(
        db,
        user.id,
        project_id=project_id,
        bucket=bucket,
        offset=offset,
        limit=limit,
    )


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
    data["messages"] = message_views(
        db,
        db.scalars(
            select(Message)
            .where(Message.workspace_id == workspace_id)
            .order_by(Message.created_at.asc(), Message.id.asc())
        ),
    )
    data["tasks"] = task_views(
        db,
        db.scalars(select(Task).where(Task.workspace_id == workspace_id).order_by(Task.created_at)),
        detail=True,
    )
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
    from markov.comments import comment_views

    data["artifact_comments"] = comment_views(
        db,
        list(
            db.scalars(
                select(ArtifactComment)
                .where(
                    ArtifactComment.workspace_id == workspace_id,
                    ArtifactComment.project_id == data["workspace"]["project_id"],
                    ArtifactComment.tenant_id == data["workspace"]["tenant_id"],
                )
                .order_by(ArtifactComment.created_at, ArtifactComment.id)
            )
        ),
    )
    from markov.skills import exported_versions

    # Only the skill versions this exploration's tasks froze; other project skills stay out.
    data["skill_versions"] = exported_versions(
        db,
        [task["manifest"] for task in data["tasks"] if task.get("manifest")],
        data["workspace"]["project_id"],
        data["workspace"]["tenant_id"],
    )
    from markov.standing import standing_version_view

    data["standing_requests"] = [
        record(rule)
        for rule in db.scalars(
            select(StandingRequest)
            .where(
                StandingRequest.workspace_id == workspace_id,
                StandingRequest.project_id == data["workspace"]["project_id"],
                StandingRequest.tenant_id == data["workspace"]["tenant_id"],
            )
            .order_by(StandingRequest.created_at, StandingRequest.id)
        )
    ]
    data["standing_request_versions"] = [
        standing_version_view(version)
        for version in db.scalars(
            select(StandingRequestVersion)
            .where(
                StandingRequestVersion.workspace_id == workspace_id,
                StandingRequestVersion.project_id == data["workspace"]["project_id"],
                StandingRequestVersion.tenant_id == data["workspace"]["tenant_id"],
            )
            .order_by(StandingRequestVersion.standing_request_id, StandingRequestVersion.sequence)
        )
    ]
    data["standing_request_firings"] = [
        record(firing)
        for firing in db.scalars(
            select(StandingRequestFiring)
            .where(
                StandingRequestFiring.workspace_id == workspace_id,
                StandingRequestFiring.project_id == data["workspace"]["project_id"],
                StandingRequestFiring.tenant_id == data["workspace"]["tenant_id"],
            )
            .order_by(StandingRequestFiring.created_at, StandingRequestFiring.id)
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


def _attachment_payload(attachment: MessageAttachment) -> dict:
    return {
        "id": attachment.id,
        "filename": attachment.filename,
        "content_type": attachment.content_type,
        "size": attachment.size,
        "sha256": attachment.sha256,
    }


@router.post("/workspaces/{workspace_id}/attachments", status_code=201)
async def upload_attachment(
    workspace_id: str,
    user: Human,
    db: DB,
    config: Config,
    file: UploadFile = File(...),
) -> dict:
    workspace = workspace_access(db, user.id, workspace_id)
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before sharing files in it.")
    attachment = await stage_upload(
        db, config, workspace=workspace, uploader_id=user.id, upload=file
    )
    return _attachment_payload(attachment)


@router.get("/messages/{message_id}/attachments/{attachment_id}")
def download_attachment(message_id: str, attachment_id: str, user: Human, db: DB) -> Response:
    message = db.get(Message, message_id)
    if not message:
        raise not_found()
    workspace_access(db, user.id, message.workspace_id)
    attachment = db.get(MessageAttachment, attachment_id)
    if (
        not attachment
        or attachment.message_id != message.id
        or attachment.workspace_id != message.workspace_id
    ):
        raise not_found()
    inline = (
        attachment.content_type.startswith("image/") or attachment.content_type == "application/pdf"
    )
    disposition = "inline" if inline else "attachment"
    safe_name = attachment.filename.replace('"', "")
    return Response(
        content=attachment.data,
        media_type=attachment.content_type,
        headers={
            "Content-Disposition": f'{disposition}; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


def _still_authorized(db: Any, request: Request, user_id: str) -> None:
    """A wait can last minutes: the credential and the account are checked on every pass."""
    if authenticate(db, request_token(request)).user.id != user_id:
        raise Problem(401, "UNAUTHORIZED", "Sign in again.")


@router.get("/workspaces/{workspace_id}/wait")
def wait_for_events(
    workspace_id: str,
    auth: BriefAuth,
    request: Request,
    config: Config,
    after: int = Query(default=0, ge=0),
    wait: float = Query(default=25.0, ge=0.0),
) -> dict:
    user = auth.user
    deadline = time.monotonic() + min(wait, config.wait_max_seconds)
    while True:
        # Taken before reading, so a commit that lands while we read is not missed.
        generation = broker.generation()
        with request.app.state.database.session() as db:
            # Access is checked on every pass: it may change while the request waits.
            _still_authorized(db, request, user.id)
            workspace_access(db, user.id, workspace_id)
            rows = list(
                db.scalars(
                    select(Event)
                    .where(Event.workspace_id == workspace_id, Event.seq > after)
                    .order_by(Event.seq)
                    .limit(50)
                )
            )
            latest = db.scalar(
                select(func.max(Event.seq)).where(Event.workspace_id == workspace_id)
            )
        if rows:
            return {
                "events": [{**record(event), "seq": event.seq} for event in rows],
                "cursor": rows[-1].seq,
            }
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"events": [], "cursor": latest if latest is not None else after}
        # Wake on commit via the in-process broker; re-check on a slow fallback so
        # multi-process deployments still notice new events.
        broker.wait(min(remaining, config.wait_poll_interval_seconds), since=generation)


def _visible_activity(db: Any, user_id: str, project_ids: list[str]) -> Any:
    """Events in these projects that the user may read: project-wide ones, and those of
    explorations open to them. Restricted explorations they cannot open are left out,
    including from the cursor, which would otherwise show their activity."""
    hidden = [
        workspace.id
        for workspace in db.scalars(
            select(Workspace).where(
                Workspace.project_id.in_(project_ids), Workspace.visibility == "restricted"
            )
        )
        if workspace.owner_id != user_id and user_id not in workspace.member_ids
    ]
    if not hidden:
        return Event.project_id.in_(project_ids)
    return Event.project_id.in_(project_ids) & or_(
        Event.workspace_id.is_(None), Event.workspace_id.not_in(hidden)
    )


@router.get("/activity/wait")
def wait_for_activity(
    auth: BriefAuth,
    request: Request,
    config: Config,
    after: int = Query(default=0, ge=0),
    wait: float = Query(default=25.0, ge=0.0),
    project_id: str | None = None,
) -> dict:
    user = auth.user
    deadline = time.monotonic() + min(wait, config.wait_max_seconds)
    while True:
        generation = broker.generation()
        with request.app.state.database.session() as db:
            _still_authorized(db, request, user.id)
            if project_id:
                project_access(db, user.id, project_id)
                project_ids = [project_id]
            else:
                project_ids = [project.id for project in visible_projects(db, user.id)]
            visible = _visible_activity(db, user.id, project_ids) if project_ids else None
            events: list[dict] = []
            latest = None
            if visible is not None:
                query = select(Event).where(visible, Event.seq > after).order_by(Event.seq)
                events = [{**record(e), "seq": e.seq} for e in db.scalars(query.limit(50))]
                if not events:
                    latest = db.scalar(select(func.max(Event.seq)).where(visible))
        if events:
            return {"events": events, "cursor": events[-1]["seq"]}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"events": [], "cursor": latest if latest is not None else after}
        broker.wait(min(remaining, config.wait_poll_interval_seconds), since=generation)
