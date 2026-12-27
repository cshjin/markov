import re
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Query, Request

from markov.api.dependencies import DB, BriefAuth, Config, Human, request_token
from markov.brief import LABEL, check_citations, exploration_brief, mark_viewed, summary_input
from markov.errors import Problem
from markov.policy import workspace_access
from markov.providers import BRIEF_SYSTEM, ModelError, summarize_brief
from markov.schemas import BriefSummaryRequest, Since, ViewedUpdate
from markov.security import authenticate

router = APIRouter(prefix="/v1", tags=["shared work"])
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


@router.get("/workspaces/{workspace_id}/brief")
def get_brief(
    workspace_id: str,
    user: Human,
    db: DB,
    config: Config,
    since: Annotated[Since | None, Query()] = None,
) -> dict[str, Any]:
    """A catch-up computed from the exploration's current records. Nothing is stored."""
    workspace = workspace_access(db, user.id, workspace_id)
    return exploration_brief(db, user.id, workspace, config, since=since)


@router.post("/workspaces/{workspace_id}/viewed")
def update_viewed(workspace_id: str, data: ViewedUpdate, user: Human, db: DB) -> dict[str, Any]:
    """Move the caller's own last-viewed marker forward to a brief's cursor."""
    workspace = workspace_access(db, user.id, workspace_id)
    return mark_viewed(db, user.id, workspace, data.cursor)


@router.post("/workspaces/{workspace_id}/brief/summary")
async def summarize(
    workspace_id: str,
    data: BriefSummaryRequest,
    auth: BriefAuth,
    request: Request,
    config: Config,
) -> dict[str, Any]:
    """A cited model summary of the caller's brief. Nothing is stored or emitted.

    No database session stays open while the model answers.
    """
    database = request.app.state.database
    user_id = auth.user.id

    def load() -> tuple[dict[str, Any], int, int | None]:
        with database.session() as session:
            workspace = workspace_access(session, user_id, workspace_id)
            brief = exploration_brief(session, user_id, workspace, config, since=data.since)
            since = brief["since"]["after"] if brief["since"] else None
            budget = config.context_max_chars - len(BRIEF_SYSTEM)
            return summary_input(session, workspace, brief, budget), brief["cursor"], since

    material, cursor, after = await anyio.to_thread.run_sync(load)
    try:
        reply = await summarize_brief(config, material)
    except ModelError as error:
        raise Problem(503, "SUMMARY_UNAVAILABLE", str(error)) from error
    # Model text reaches terminals and pages: keep newlines and tabs, drop control codes.
    text = CONTROL.sub("", str(reply.get("summary") or "")).strip()[:6000]
    if not text:
        raise Problem(502, "SUMMARY_INVALID", "The model did not return a usable summary.")

    def verify() -> dict[str, Any]:
        # The model can take minutes: the credential, the account and access are checked
        # again before anything is returned.
        with database.session() as session:
            principal = authenticate(session, request_token(request))
            if principal.user.id != user_id:
                raise Problem(401, "UNAUTHORIZED", "Sign in again.")
            workspace = workspace_access(session, user_id, workspace_id)
            return check_citations(session, workspace, text)

    checked = await anyio.to_thread.run_sync(verify)
    return {
        "label": LABEL,
        **checked,
        "cursor": cursor,
        "since": after,
        # What was left out of the model's input to fit the context budget.
        "omitted": material["omitted"],
        "model": {
            "provider": config.model_provider,
            "name": "deterministic-v1" if config.model_provider == "mock" else config.model_name,
        },
    }
