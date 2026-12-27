from typing import Annotated

from fastapi import APIRouter, Body, Header, Request

from markov.api.dependencies import DB, Config, Human
from markov.errors import Problem
from markov.policy import (
    require_standing_mutation_client,
    standing_request_access,
    workspace_access,
)
from markov.standing import (
    StandingRequestCreate,
    StandingRequestPause,
    StandingRequestUpdate,
    cancel_standing_request,
    create_standing_request,
    pause_standing_request,
    resume_standing_request,
    standing_request_view,
    update_standing_request,
    workspace_standing_requests,
)

router = APIRouter(prefix="/v1", tags=["standing requests"])


def _optional_version(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(value.strip('"'))
    except ValueError as error:
        raise Problem(422, "INVALID_VERSION", "If-Match must be a version number.") from error


@router.get("/workspaces/{workspace_id}/standing-requests")
def list_standing_requests(workspace_id: str, user: Human, db: DB) -> list[dict]:
    return workspace_standing_requests(db, user.id, workspace_id)


@router.post("/workspaces/{workspace_id}/standing-requests", status_code=201)
def create(
    workspace_id: str,
    data: StandingRequestCreate,
    user: Human,
    db: DB,
    config: Config,
    request: Request,
) -> dict:
    workspace_access(db, user.id, workspace_id)
    require_standing_mutation_client(request.headers.get("x-markov-client"))
    rule, workspace = create_standing_request(db, user.id, workspace_id, data, config)
    return standing_request_view(db, rule, user.id, workspace, detail=True)


@router.get("/standing-requests/{rule_id}")
def detail(rule_id: str, user: Human, db: DB) -> dict:
    rule, workspace = standing_request_access(db, user.id, rule_id, action="read")
    return standing_request_view(db, rule, user.id, workspace, detail=True)


@router.patch("/standing-requests/{rule_id}")
def update(
    rule_id: str,
    data: StandingRequestUpdate,
    user: Human,
    db: DB,
    config: Config,
    request: Request,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> dict:
    standing_request_access(db, user.id, rule_id, action="read")
    require_standing_mutation_client(request.headers.get("x-markov-client"))
    rule, workspace = update_standing_request(
        db, user.id, rule_id, data, config, expected_version=_optional_version(if_match)
    )
    return standing_request_view(db, rule, user.id, workspace, detail=True)


@router.post("/standing-requests/{rule_id}/pause")
def pause(
    rule_id: str,
    user: Human,
    db: DB,
    request: Request,
    data: Annotated[StandingRequestPause | None, Body()] = None,
) -> dict:
    standing_request_access(db, user.id, rule_id, action="read")
    require_standing_mutation_client(request.headers.get("x-markov-client"))
    rule, workspace = pause_standing_request(db, user.id, rule_id, data.reason if data else "")
    return standing_request_view(db, rule, user.id, workspace, detail=True)


@router.post("/standing-requests/{rule_id}/resume")
def resume(
    rule_id: str,
    user: Human,
    db: DB,
    config: Config,
    request: Request,
) -> dict:
    standing_request_access(db, user.id, rule_id, action="read")
    require_standing_mutation_client(request.headers.get("x-markov-client"))
    rule, workspace = resume_standing_request(db, user.id, rule_id, config)
    return standing_request_view(db, rule, user.id, workspace, detail=True)


@router.post("/standing-requests/{rule_id}/cancel")
def cancel(
    rule_id: str,
    user: Human,
    db: DB,
    request: Request,
) -> dict:
    standing_request_access(db, user.id, rule_id, action="read")
    require_standing_mutation_client(request.headers.get("x-markov-client"))
    rule, workspace = cancel_standing_request(db, user.id, rule_id)
    return standing_request_view(db, rule, user.id, workspace, detail=True)
