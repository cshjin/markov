from typing import Literal

from fastapi import APIRouter, Query, Request

from markov.api.dependencies import DB, Config, Human, IdempotencyKey
from markov.comments import (
    comment_view,
    create_comment,
    list_artifact_comments,
    list_workspace_comments,
    promote_comment,
    resolve_comment,
)
from markov.policy import (
    artifact_access,
    artifact_comment_access,
    require_comment_mutation_client,
)
from markov.schemas import ArtifactCommentCreate, CommentPromote
from markov.views import record, task_view

router = APIRouter(prefix="/v1", tags=["artifact comments"])


@router.get("/artifacts/{artifact_id}/comments")
def get_artifact_comments(
    artifact_id: str,
    user: Human,
    db: DB,
    status: Literal["open", "resolved"] | None = None,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict]:
    return list_artifact_comments(
        db, user.id, artifact_id, status=status, limit=limit, offset=offset
    )


@router.get("/workspaces/{workspace_id}/comments")
def get_workspace_comments(
    workspace_id: str,
    user: Human,
    db: DB,
    checkpoint_id: str | None = None,
    artifact_id: str | None = None,
    status: Literal["open", "resolved"] | None = None,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict]:
    return list_workspace_comments(
        db,
        user.id,
        workspace_id,
        checkpoint_id=checkpoint_id,
        artifact_id=artifact_id,
        status=status,
        limit=limit,
        offset=offset,
    )


@router.get("/artifact-comments/{comment_id}")
def get_artifact_comment(comment_id: str, user: Human, db: DB) -> dict:
    comment, _, workspace = artifact_comment_access(db, user.id, comment_id)
    return comment_view(db, comment, user_id=user.id, workspace=workspace)


@router.post("/artifacts/{artifact_id}/comments", status_code=201)
def post_artifact_comment(
    artifact_id: str,
    data: ArtifactCommentCreate,
    user: Human,
    db: DB,
    key: IdempotencyKey,
    request: Request,
) -> dict:
    artifact_access(db, user.id, artifact_id)
    require_comment_mutation_client(request.headers.get("x-markov-client"))
    comment = create_comment(db, user.id, artifact_id, data, key)
    return comment_view(db, comment, user_id=user.id)


@router.post("/artifact-comments/{comment_id}/resolve")
def post_resolve_comment(
    comment_id: str,
    user: Human,
    db: DB,
    request: Request,
) -> dict:
    artifact_comment_access(db, user.id, comment_id)
    require_comment_mutation_client(request.headers.get("x-markov-client"))
    comment = resolve_comment(db, user.id, comment_id)
    return comment_view(db, comment, user_id=user.id)


@router.post("/artifact-comments/{comment_id}/promote", status_code=201)
def post_promote_comment(
    comment_id: str,
    data: CommentPromote,
    user: Human,
    db: DB,
    config: Config,
    key: IdempotencyKey,
    http_request: Request,
) -> dict:
    artifact_comment_access(db, user.id, comment_id)
    require_comment_mutation_client(http_request.headers.get("x-markov-client"))
    source = http_request.headers.get("x-markov-client", "api")
    work, task, comment = promote_comment(
        db,
        user.id,
        comment_id,
        data,
        key,
        config,
        source if source in {"web", "cli", "mcp", "opencode"} else "api",
    )
    return {
        "request": record(work),
        "task": task_view(db, task, detail=True) if task else None,
        "comment": comment_view(db, comment, user_id=user.id),
    }
