"""Events, their commit-ordered sequence numbers, and durable inbox delivery.

Each event's `seq` is assigned when its transaction commits, not when it is emitted.
Everything else the transaction changes is flushed first, and the counter row is the
last lock it takes, so that lock is never held while waiting for another one and
cannot take part in a deadlock. Because it is held until the commit, sequence order is
commit order: a reader that has seen position N will never later find an event below
N, which the wait endpoints rely on.
"""

import secrets
from typing import Any

from sqlalchemy import event as orm_event
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, SessionTransaction

from markov.db import persist
from markov.models import Event, EventSeq, InboxItem, Project, Workspace
from markov.policy import recipient_access
from markov.realtime import broker

PENDING = "markov.pending_events"
COMMITTED = "markov.events_committed"
EMITTED = "markov.events_emitted"
BACKEND = "markov.backend_pid"
# A PostgreSQL backend's placeholders are -(pid * SLOTS + n); pids are below 2**22.
SLOTS = 512


def placeholder(db: Session) -> int:
    """A stand-in for `seq` until commit, unique among transactions in flight.

    Sequence queries only ask for positions above a cursor of zero or more, so no reader
    sees one. On SQLite only one transaction writes at a time, so counting down is
    enough. On PostgreSQL the backend's process ID, unique among live connections,
    keeps concurrent transactions apart; a random value would sometimes collide and
    make one insert wait for another transaction on the unique index.
    """
    count = db.info.get(EMITTED, 0)
    db.info[EMITTED] = count + 1
    connection = db.connection()
    if connection.dialect.name != "postgresql":
        return -(count + 1)
    pid = connection.info.get(BACKEND)
    if pid is None:
        pid = int(connection.exec_driver_sql("select pg_backend_pid()").scalar_one())
        connection.info[BACKEND] = pid
    if count >= SLOTS - 1:
        # Hundreds of events in one transaction: no reserved slot is left.
        return -1 - secrets.randbelow(2**31 - 1)
    return -((pid % 2**22) * SLOTS + count + 1)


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
            seq=placeholder(db),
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
    db.info.setdefault(PENDING, []).append(event.id)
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


def _counter(session: Session) -> EventSeq:
    counter = session.scalar(select(EventSeq).where(EventSeq.id == 1).with_for_update())
    if counter is None:
        # Migration 0013 creates the row; a schema made without it gets one here, once.
        insert = (
            postgresql_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
        )
        session.execute(insert(EventSeq).values(id=1, value=0).on_conflict_do_nothing())
        counter = session.scalar(select(EventSeq).where(EventSeq.id == 1).with_for_update())
    assert counter is not None
    return counter


@orm_event.listens_for(Session, "before_commit")
def _assign_sequence(session: Session) -> None:
    """Number this transaction's events in the order they were emitted, last of all."""
    if session.in_nested_transaction():
        return  # Releasing a savepoint is not the commit; numbering waits for the end.
    emitted = session.info.get(PENDING)
    if not emitted:
        return
    # Write everything else first, even with autoflush off, so the counter is the last
    # lock this transaction takes.
    session.flush()
    # Number the rows that exist: events rolled back with a savepoint or deleted are
    # gone, and an event detached from the session is still numbered.
    present = set(session.scalars(select(Event.id).where(Event.id.in_(emitted), Event.seq < 0)))
    ordered = [identifier for identifier in dict.fromkeys(emitted) if identifier in present]
    if ordered:
        counter = _counter(session)
        for identifier in ordered:
            counter.value += 1
            session.execute(update(Event).where(Event.id == identifier).values(seq=counter.value))
        session.flush()
        session.info[COMMITTED] = True
    # Kept until now, so a failure above leaves nothing half-numbered behind.
    session.info.pop(PENDING, None)


@orm_event.listens_for(Session, "after_commit")
def _wake_waiters(session: Session) -> None:
    # Waiters re-query after waking, so they must wake after the rows are visible.
    if session.info.pop(COMMITTED, False):
        broker.notify()


@orm_event.listens_for(Session, "after_transaction_end")
def _forget(session: Session, transaction: SessionTransaction) -> None:
    # A rolled-back transaction leaves nothing to number. Savepoints are not the end:
    # events emitted before one keep their place, and rows rolled back with it are no
    # longer present, so `_assign_sequence` skips them.
    if transaction.parent is None and not transaction.nested:
        session.info.pop(PENDING, None)
        session.info.pop(COMMITTED, None)
        session.info.pop(EMITTED, None)
