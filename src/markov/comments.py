"""Anchored artifact comments with explicit human promotion to work requests.

A comment on an immutable artifact version never starts work or creates a task.
Promotion to a work request is always an explicit human action routed through
`submit_request`, preserving every standard recipient, approval, and manifest rule.
"""

import time
from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.collaboration import MENTION, principals, submit_request
from markov.config import Settings
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import (
    ArtifactComment,
    ArtifactVersion,
    Checkpoint,
    Task,
    WorkRequest,
    Workspace,
)
from markov.policy import (
    artifact_access,
    artifact_comment_access,
    recipient_access,
    workspace_access,
)
from markov.schemas import ArtifactCommentCreate, CommentPromote, RequestCreate
from markov.security import canonical_hash
from markov.snapshots import redact_secrets
from markov.tasks import scope_fields
from markov.views import record

MAX_QUOTE_CHARS = 500


def format_line_anchor(line_start: int | None, line_end: int | None) -> str:
    if line_start is None:
        return ""
    if line_end is None or line_end == line_start:
        return f"L{line_start}"
    return f"L{line_start}–L{line_end}"


def extract_anchor(
    content: str, line_start: int | None, line_end: int | None
) -> tuple[int | None, int | None, str | None]:
    """Validate optional 1-based line bounds and capture a bounded redacted quote."""
    if line_start is None and line_end is None:
        return None, None, None
    if line_start is None:
        raise Problem(422, "INVALID_LINE_RANGE", "Specify line_start together with line_end.")
    if type(line_start) is bool or line_start < 1:
        raise Problem(422, "INVALID_LINE_RANGE", "line_start must be at least 1.")
    end = line_start if line_end is None else line_end
    if type(end) is bool or end < line_start:
        raise Problem(
            422,
            "INVALID_LINE_RANGE",
            "line_end must be greater than or equal to line_start.",
        )
    lines = content.splitlines()
    total_lines = len(lines)
    if total_lines == 0:
        raise Problem(
            422,
            "INVALID_LINE_RANGE",
            "This artifact has no lines to anchor a line range to.",
        )
    if end > total_lines:
        raise Problem(
            422,
            "INVALID_LINE_RANGE",
            f"Line range {format_line_anchor(line_start, end)} exceeds this artifact's {total_lines} line(s).",
        )
    excerpt = redact_secrets("\n".join(lines[line_start - 1 : end]))
    if len(excerpt) > MAX_QUOTE_CHARS:
        excerpt = excerpt[: MAX_QUOTE_CHARS - 1].rstrip() + "…"
    return line_start, end, excerpt or None


def source_comment_snapshot(comment: ArtifactComment, artifact: ArtifactVersion) -> dict[str, Any]:
    """Immutable comment anchor frozen into a promoted task's manifest."""
    return {
        "id": comment.id,
        "artifact_id": artifact.id,
        "path": artifact.path,
        "sha256": artifact.sha256,
        "line_start": comment.line_start,
        "line_end": comment.line_end,
        "quote": comment.quote,
        "author_id": comment.author_id,
    }


def comment_views(
    db: Session,
    comments: Sequence[ArtifactComment],
    *,
    user_id: str | None = None,
    workspace: Workspace | None = None,
) -> list[dict[str, Any]]:
    items = list(comments)
    if not items:
        return []
    artifact_ids = {item.artifact_id for item in items}
    artifacts = {
        row.id: row
        for row in db.scalars(select(ArtifactVersion).where(ArtifactVersion.id.in_(artifact_ids)))
    }
    checkpoint_ids = {item.checkpoint_id for item in items if item.checkpoint_id}
    sequences = (
        {
            row.id: row.sequence
            for row in db.execute(
                select(Checkpoint.id, Checkpoint.sequence).where(Checkpoint.id.in_(checkpoint_ids))
            )
        }
        if checkpoint_ids
        else {}
    )
    comment_ids = [item.id for item in items]
    promoted_by_comment: dict[str, list[WorkRequest]] = defaultdict(list)
    for req in db.scalars(
        select(WorkRequest)
        .where(WorkRequest.source_comment_id.in_(comment_ids))
        .order_by(WorkRequest.created_at, WorkRequest.id)
    ):
        if req.source_comment_id:
            promoted_by_comment[req.source_comment_id].append(req)
    workspaces: dict[str, Workspace] = {}
    if workspace is not None:
        workspaces[workspace.id] = workspace
    elif user_id is not None:
        ws_ids = {item.workspace_id for item in items}
        workspaces = {
            row.id: row for row in db.scalars(select(Workspace).where(Workspace.id.in_(ws_ids)))
        }
    output: list[dict[str, Any]] = []
    for item in items:
        artifact = artifacts.get(item.artifact_id)
        promoted = [
            req
            for req in promoted_by_comment.get(item.id, [])
            if req.workspace_id == item.workspace_id
            and req.project_id == item.project_id
            and req.tenant_id == item.tenant_id
        ]
        view: dict[str, Any] = {
            **record(item),
            "artifact_path": artifact.path if artifact else "",
            "artifact_sha256": artifact.sha256 if artifact else "",
            "checkpoint_sequence": sequences.get(item.checkpoint_id)
            if item.checkpoint_id
            else None,
            "promoted_request_ids": [req.id for req in promoted],
            "promoted_requests": [
                {
                    "request_id": req.id,
                    "task_id": req.task_id,
                    "title": req.title,
                    "kind": req.kind,
                    "target_kind": req.target_kind,
                    "target_id": req.target_id,
                    "status": req.status,
                }
                for req in promoted
            ],
        }
        if user_id is not None:
            ws = workspaces.get(item.workspace_id)
            view["can_resolve"] = bool(
                item.status == "open"
                and (item.author_id == user_id or (ws is not None and ws.owner_id == user_id))
            )
        output.append(view)
    return output


def comment_view(
    db: Session,
    comment: ArtifactComment,
    *,
    user_id: str | None = None,
    workspace: Workspace | None = None,
) -> dict[str, Any]:
    return comment_views(db, [comment], user_id=user_id, workspace=workspace)[0]


def list_artifact_comments(
    db: Session,
    user_id: str,
    artifact_id: str,
    *,
    status: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    artifact, workspace = artifact_access(db, user_id, artifact_id)
    query = select(ArtifactComment).where(
        ArtifactComment.artifact_id == artifact.id,
        ArtifactComment.workspace_id == workspace.id,
        ArtifactComment.project_id == workspace.project_id,
        ArtifactComment.tenant_id == workspace.tenant_id,
    )
    if status is not None:
        query = query.where(ArtifactComment.status == status)
    rows = list(
        db.scalars(
            query.order_by(ArtifactComment.created_at.asc(), ArtifactComment.id.asc())
            .offset(offset)
            .limit(limit)
        )
    )
    return comment_views(db, rows, user_id=user_id, workspace=workspace)


def list_workspace_comments(
    db: Session,
    user_id: str,
    workspace_id: str,
    *,
    checkpoint_id: str | None = None,
    artifact_id: str | None = None,
    status: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    workspace = workspace_access(db, user_id, workspace_id)
    query = select(ArtifactComment).where(
        ArtifactComment.workspace_id == workspace.id,
        ArtifactComment.project_id == workspace.project_id,
        ArtifactComment.tenant_id == workspace.tenant_id,
    )
    if checkpoint_id is not None:
        query = query.where(ArtifactComment.checkpoint_id == checkpoint_id)
    if artifact_id is not None:
        query = query.where(ArtifactComment.artifact_id == artifact_id)
    if status is not None:
        query = query.where(ArtifactComment.status == status)
    rows = list(
        db.scalars(
            query.order_by(ArtifactComment.created_at.asc(), ArtifactComment.id.asc())
            .offset(offset)
            .limit(limit)
        )
    )
    return comment_views(db, rows, user_id=user_id, workspace=workspace)


def create_comment(
    db: Session,
    user_id: str,
    artifact_id: str,
    data: ArtifactCommentCreate,
    idempotency_key: str,
) -> ArtifactComment:
    artifact, workspace = artifact_access(db, user_id, artifact_id)
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before commenting on artifacts.")
    digest = canonical_hash({"artifact_id": artifact.id, **data.model_dump()})
    previous = db.scalar(
        select(ArtifactComment).where(
            ArtifactComment.author_id == user_id,
            ArtifactComment.idempotency_key == idempotency_key,
        )
    )
    if previous:
        if previous.payload_sha256 != digest:
            raise conflict("An idempotency key cannot be reused for a different comment.")
        return previous
    line_start, line_end, quote = extract_anchor(artifact.content, data.line_start, data.line_end)
    clean_body = redact_secrets(data.body)
    # Mentions in artifact comments notify within the exploration audience only;
    # they NEVER create a work request or start an agent task.
    recipients: set[tuple[str, str]] = set()
    handles = {p["handle"]: p for p in principals(db, workspace)}
    for handle in MENTION.findall(clean_body):
        principal = handles.get(handle)
        if not principal:
            raise Problem(
                422,
                "UNKNOWN_MENTION",
                f"@{handle} is not available in this exploration's audience.",
            )
        recipients.add((principal["kind"], principal["id"]))
    for kind, recipient_id in recipients:
        recipient_access(db, workspace, kind, recipient_id)
    checkpoint_id = artifact.checkpoint_id
    if checkpoint_id is None and artifact.task_id:
        source_task = db.get(Task, artifact.task_id)
        if source_task and source_task.workspace_id == workspace.id:
            checkpoint_id = source_task.checkpoint_id
    locked_workspace = db.scalar(
        select(Workspace)
        .where(Workspace.id == workspace.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not locked_workspace:
        raise not_found()
    workspace = workspace_access(db, user_id, locked_workspace.id)
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before commenting on artifacts.")
    for kind, recipient_id in recipients:
        recipient_access(db, workspace, kind, recipient_id)
    comment = persist(
        db,
        ArtifactComment(
            **scope_fields(workspace),
            checkpoint_id=checkpoint_id,
            artifact_id=artifact.id,
            author_id=user_id,
            line_start=line_start,
            line_end=line_end,
            quote=quote,
            body=clean_body,
            status="open",
            idempotency_key=idempotency_key,
            payload_sha256=digest,
        ),
    )
    workspace.updated_at = time.time()
    anchor = format_line_anchor(line_start, line_end)
    refs: dict[str, Any] = {
        "comment_id": comment.id,
        "artifact_id": artifact.id,
        "checkpoint_id": checkpoint_id,
        "path": artifact.path,
    }
    if line_start is not None:
        refs["line_start"] = line_start
        refs["line_end"] = line_end
    emit(
        db,
        workspace,
        "artifact.commented",
        f"Commented on {artifact.path}{f' ({anchor})' if anchor else ''}",
        user_id,
        refs=refs,
        notify=sorted(recipients),
        inbox_kind="mention",
    )
    return comment


def resolve_comment(db: Session, user_id: str, comment_id: str) -> ArtifactComment:
    comment, artifact, workspace = artifact_comment_access(
        db, user_id, comment_id, resolve=True, lock=True
    )
    locked_workspace = db.scalar(
        select(Workspace)
        .where(Workspace.id == workspace.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not locked_workspace:
        raise not_found()
    workspace = workspace_access(db, user_id, locked_workspace.id)
    if comment.author_id != user_id and workspace.owner_id != user_id:
        raise Problem(
            403,
            "FORBIDDEN",
            "Only the comment author or the exploration owner can resolve this comment.",
        )
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before resolving comments.")
    if comment.status == "resolved":
        raise conflict("This comment has already been resolved.")
    now = time.time()
    comment.status = "resolved"
    comment.resolved_by = user_id
    comment.resolved_at = now
    workspace.updated_at = now
    emit(
        db,
        workspace,
        "artifact.comment_resolved",
        f"Resolved comment on {artifact.path}",
        user_id,
        refs={
            "comment_id": comment.id,
            "artifact_id": artifact.id,
            "checkpoint_id": comment.checkpoint_id,
            "path": artifact.path,
        },
    )
    return comment


def promote_comment(
    db: Session,
    user_id: str,
    comment_id: str,
    data: CommentPromote,
    idempotency_key: str,
    settings: Settings,
    client_source: str = "web",
) -> tuple[WorkRequest, Task | None, ArtifactComment]:
    comment, artifact, workspace = artifact_comment_access(db, user_id, comment_id)
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before promoting a comment to a work request.")
    if comment.checkpoint_id:
        if data.checkpoint_id and data.checkpoint_id != comment.checkpoint_id:
            raise Problem(
                422,
                "INVALID_REQUEST",
                "A work request promoted from a comment must stay anchored to the comment's checkpoint.",
            )
        checkpoint_id = comment.checkpoint_id
    else:
        checkpoint_id = data.checkpoint_id or workspace.current_checkpoint_id or ""
        if not checkpoint_id:
            raise Problem(
                422,
                "INVALID_REQUEST",
                "Publish a checkpoint before promoting this comment to a work request.",
            )
    source_task_id = data.source_task_id
    if (
        data.target_kind == "agent"
        and source_task_id is None
        and artifact.checkpoint_id is None
        and artifact.task_id
    ):
        origin = db.get(Task, artifact.task_id)
        if origin and origin.workspace_id == workspace.id and origin.status == "succeeded":
            source_task_id = origin.id
    request_data = RequestCreate(
        title=data.title,
        body=data.body if data.body is not None else comment.body,
        checkpoint_id=checkpoint_id,
        target_kind=data.target_kind,
        target_id=data.target_id,
        kind=data.kind,
        runner_id=data.runner_id,
        recipe_id=data.recipe_id,
        acp_profile=data.acp_profile,
        peer_agent_id=data.peer_agent_id,
        gap_finder_agent_id=data.gap_finder_agent_id,
        roundtable_agent_ids=data.roundtable_agent_ids,
        source_task_id=source_task_id,
        research_publication_ids=data.research_publication_ids,
        source_annotation_id=data.source_annotation_id,
        source_comment_id=comment.id,
        skill_ids=data.skill_ids,
        acceptance_criteria=data.acceptance_criteria,
    )
    work = submit_request(
        db,
        user_id,
        workspace.id,
        request_data,
        idempotency_key,
        settings,
        client_source,
    )
    task = db.get(Task, work.task_id) if work.task_id else None
    return work, task, comment
