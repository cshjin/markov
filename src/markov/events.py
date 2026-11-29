"""Events, their commit-ordered sequence numbers, and durable inbox delivery.

Each event's `seq` is assigned when its transaction commits, not when it is emitted.
The counter row is locked as the last statement before COMMIT, so the lock is never
held while waiting for another one and cannot take part in a deadlock. Because the
lock is held until the commit, sequence order is commit order: a reader that has seen
position N will never later find an event below N, which the wait endpoints rely on.
"""

import secrets
from typing import Any

from sqlalchemy import event as orm_event
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session, SessionTransaction

from markov.db import persist
from markov.models import Event, EventSeq, InboxItem, Project, Workspace
from markov.policy import recipient_access
from markov.realtime import broker

PENDING = "markov.pending_events"
COMMITTED = "markov.events_committed"


def placeholder() -> int:
    """A unique stand-in for `seq` until commit. Sequence queries only ask for positions
    above a cursor of zero or more, so no reader ever sees one."""
    return -1 - secrets.randbelow(2**31 - 1)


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
    event = persist(
        db,
        Event(
            seq=placeholder(),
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
    db.info.setdefault(PENDING, []).append(event)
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
    return event


@orm_event.listens_for(Session, "before_commit")
def _assign_sequence(session: Session) -> None:
    """Number this transaction's events in the order they were emitted, last of all."""
    if session.in_nested_transaction():
        return  # Releasing a savepoint is not the commit; numbering waits for the end.
    pending = [
        item for item in session.info.pop(PENDING, []) if inspect(item).persistent and item.seq < 0
    ]
    if not pending:
        return
    # Querying flushes every other pending change first, so the counter is the last lock.
    counter = session.scalar(select(EventSeq).where(EventSeq.id == 1).with_for_update())
    if counter is None:
        counter = EventSeq(id=1, value=0)
        session.add(counter)
        session.flush()
    for item in pending:
        counter.value += 1
        item.seq = counter.value
    session.flush()
    session.info[COMMITTED] = True


@orm_event.listens_for(Session, "after_commit")
def _wake_waiters(session: Session) -> None:
    # Waiters re-query after waking, so they must wake after the rows are visible.
    if session.info.pop(COMMITTED, False):
        broker.notify()


@orm_event.listens_for(Session, "after_transaction_end")
def _forget(session: Session, transaction: SessionTransaction) -> None:
    # A rolled-back transaction leaves nothing to number. Savepoints are not the end:
    # events emitted before one keep their place, and ones rolled back with it are
    # no longer persistent, so `_assign_sequence` skips them.
    if transaction.parent is None and not transaction.nested:
        session.info.pop(PENDING, None)
        session.info.pop(COMMITTED, None)
