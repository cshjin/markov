from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.db import persist
from markov.models import Event, EventSeq, InboxItem, Project, Workspace
from markov.policy import recipient_access
from markov.realtime import broker


def emit(
    db: Session,
    scope: Workspace | Project,
    kind: str,
    summary: str,
    actor_id: str,
    *,
    actor_kind: str = "human",
    on_behalf_of: str | None = None,
    refs: dict[str, Any] | None = None,
    notify: list[tuple[str, str]] | None = None,
    inbox_kind: str = "update",
) -> Event:
    """Events and durable inbox delivery commit together with the state change."""
    workspace_id = scope.id if isinstance(scope, Workspace) else None
    project_id = scope.project_id if isinstance(scope, Workspace) else scope.id
    counter = db.scalar(select(EventSeq).where(EventSeq.id == 1).with_for_update())
    if counter is None:
        counter = EventSeq(id=1, value=0)
        db.add(counter)
        db.flush()
    counter.value += 1
    seq = counter.value
    event = persist(
        db,
        Event(
            seq=seq,
            tenant_id=scope.tenant_id,
            project_id=project_id,
            workspace_id=workspace_id,
            actor_kind=actor_kind,
            actor_id=actor_id,
            on_behalf_of=on_behalf_of or (actor_id if actor_kind == "human" else None),
            kind=kind,
            summary=summary[:500],
            refs=refs or {},
        ),
    )
    for recipient_kind, recipient_id in set(notify or []):
        if isinstance(scope, Workspace):
            recipient_access(db, scope, recipient_kind, recipient_id)
        db.add(
            InboxItem(
                tenant_id=scope.tenant_id,
                project_id=project_id,
                workspace_id=workspace_id,
                recipient_kind=recipient_kind,
                recipient_id=recipient_id,
                event_id=event.id,
                kind=inbox_kind,
                title=summary[:300],
                refs=refs or {},
            )
        )
    db.flush()
    # Wake waiters after the row is visible to this session. Waiters re-query, so
    # a rollback would just produce an empty poll rather than a phantom event.
    broker.notify()
    return event
