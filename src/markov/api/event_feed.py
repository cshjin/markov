import asyncio
import json
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from markov.api.dependencies import DB, Human, request_token
from markov.errors import Problem
from markov.event_feed import event_feed
from markov.policy import workspace_access
from markov.security import authenticate

router = APIRouter(prefix="/v1", tags=["resumable events"])


@router.get("/workspaces/{workspace_id}/events")
def events(
    workspace_id: str,
    user: Human,
    db: DB,
    after: str | None = Query(default=None, max_length=1024),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict:
    return event_feed(db, user.id, workspace_id, after, limit)


@router.get("/workspaces/{workspace_id}/events/stream")
def stream(workspace_id: str, user: Human, db: DB, request: Request) -> StreamingResponse:
    workspace_access(db, user.id, workspace_id)
    token = request_token(request)
    cursor = request.headers.get("last-event-id")
    event_feed(db, user.id, workspace_id, cursor, 1)
    storage = request.app.state.database

    def poll(after: str | None) -> dict:
        with storage.session() as session:
            principal = authenticate(session, token)
            return event_feed(session, principal.user.id, workspace_id, after)

    async def updates() -> AsyncIterator[str]:
        after = cursor
        deadline = time.monotonic() + 60
        yield "retry: 3000\n\n"
        while time.monotonic() < deadline and not await request.is_disconnected():
            try:
                page = await asyncio.to_thread(poll, after)
            except Problem:
                yield 'event: access_lost\ndata: {"refetch_required":true}\n\n'
                return
            after = page["next_cursor"]
            if page["events"] or page["reset_required"]:
                event = "reset" if page["reset_required"] else "change"
                yield f"id: {after or ''}\nevent: {event}\ndata: {json.dumps(page, ensure_ascii=False)}\n\n"
            else:
                yield ": heartbeat\n\n"
            await asyncio.sleep(0 if page["has_more"] else 3)

    return StreamingResponse(
        updates(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
            "Content-Encoding": "identity",
        },
    )
