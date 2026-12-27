"""HTTP routes for explicit, previewed, resumable local-to-group promotions."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from markov.api.dependencies import DB, Config, Human, IdempotencyKey, request_token
from markov.models import User
from markov.promotions import (
    PromotionBundle,
    PromotionExecute,
    execute_promotion,
    list_project_promotions,
    preview_promotion,
    workspace_promotion_detail,
)
from markov.security import authenticate

router = APIRouter(prefix="/v1", tags=["local promotions"])


def _read_session(request: Request) -> Iterator[Session]:
    """Read-only session for preview so it never writes or acquires SQLite's writer lock."""
    with request.app.state.database.session(write=False) as db:
        yield db


ReadDB = Annotated[Session, Depends(_read_session, scope="function")]


def _read_human(request: Request, db: ReadDB) -> User:
    return authenticate(db, request_token(request)).user


ReadHuman = Annotated[User, Depends(_read_human)]


@router.post("/projects/{project_id}/promotions/preview")
def preview(
    project_id: str,
    data: PromotionBundle,
    user: ReadHuman,
    db: ReadDB,
    config: Config,
    request: Request,
) -> dict:
    return preview_promotion(
        db,
        user.id,
        project_id,
        data,
        config,
        request.headers.get("x-markov-client"),
    )


@router.post("/projects/{project_id}/promotions", status_code=201)
def promote(
    project_id: str,
    data: PromotionExecute,
    user: Human,
    db: DB,
    config: Config,
    key: IdempotencyKey,
    request: Request,
) -> dict:
    return execute_promotion(
        db,
        user.id,
        project_id,
        data,
        key,
        config,
        request.headers.get("x-markov-client"),
    )


@router.get("/projects/{project_id}/promotions")
def list_promotions(
    project_id: str,
    user: Human,
    db: DB,
    request: Request,
    source_instance_id: str | None = None,
    source_workspace_id: str | None = None,
) -> list[dict]:
    return list_project_promotions(
        db,
        user.id,
        project_id,
        request.headers.get("x-markov-client"),
        source_instance_id=source_instance_id,
        source_workspace_id=source_workspace_id,
    )


@router.get("/workspaces/{workspace_id}/promotion")
def workspace_promotion(
    workspace_id: str,
    user: Human,
    db: DB,
    request: Request,
) -> dict:
    return workspace_promotion_detail(
        db,
        user.id,
        workspace_id,
        request.headers.get("x-markov-client"),
    )
