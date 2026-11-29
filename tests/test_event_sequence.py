"""Event sequence numbers: assigned at commit, in commit order, without deadlocks."""

import threading
import time

import pytest
from sqlalchemy import func, select, text

from markov.events import emit
from markov.models import Event, EventSeq, Workspace
from markov.realtime import broker


def counter(database) -> int:
    with database.session() as db:
        return db.scalar(select(EventSeq.value).where(EventSeq.id == 1)) or 0


def seq_of(database, kind: str) -> int:
    with database.session() as db:
        value = db.scalar(select(Event.seq).where(Event.kind == kind))
        assert value is not None
        return value


def run(*targets, timeout: float = 30):
    errors: list[BaseException] = []

    def guard(target):
        def wrapped():
            try:
                target()
            except BaseException as error:  # noqa: BLE001 - reported by the test
                errors.append(error)

        return wrapped

    threads = [threading.Thread(target=guard(target)) for target in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout)
    assert not any(thread.is_alive() for thread in threads), "a writer is still blocked"
    return errors


def test_events_are_numbered_at_commit_in_emission_order(team, database):
    before = counter(database)
    actor = team["alice"]["user"]["id"]
    with database.session(write=True) as db:
        workspace = db.get(Workspace, team["workspace"]["id"])
        assert workspace is not None
        events = [
            emit(db, workspace, f"test.order.{index}", "Ordered", actor) for index in range(3)
        ]
        # Not numbered yet: nothing outside this transaction could see them anyway.
        assert all(event.seq < 0 for event in events)
    assert [seq_of(database, f"test.order.{index}") for index in range(3)] == [
        before + 1,
        before + 2,
        before + 3,
    ]
    assert counter(database) == before + 3


def test_a_rolled_back_transaction_takes_no_number(team, database):
    before = counter(database)
    with pytest.raises(RuntimeError), database.session(write=True) as db:
        workspace = db.get(Workspace, team["workspace"]["id"])
        emit(db, workspace, "test.rolled_back", "Never committed", team["alice"]["user"]["id"])
        raise RuntimeError("abandon the transaction")
    assert counter(database) == before
    with database.session() as db:
        assert db.scalar(select(func.count()).where(Event.kind == "test.rolled_back")) == 0
    with database.session(write=True) as db:
        workspace = db.get(Workspace, team["workspace"]["id"])
        emit(db, workspace, "test.after_rollback", "Committed", team["alice"]["user"]["id"])
    assert seq_of(database, "test.after_rollback") == before + 1


def test_waiters_are_woken_after_the_commit(team, database, monkeypatch):
    visible: list[int] = []

    def notify() -> None:
        # A woken waiter re-queries at once, so the event must already be visible.
        with database.session() as db:
            visible.append(db.scalar(select(func.count()).where(Event.kind == "test.wake")) or 0)

    monkeypatch.setattr(broker, "notify", notify)
    with database.session(write=True) as db:
        workspace = db.get(Workspace, team["workspace"]["id"])
        emit(db, workspace, "test.wake", "Wake", team["alice"]["user"]["id"])
    assert visible == [1]


def wait_for_a_lock_waiter(database, timeout: float = 10) -> None:
    """Return once another PostgreSQL backend is waiting for a lock."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with database.engine.connect() as connection:
            waiting = connection.execute(
                text(
                    "select count(*) from pg_stat_activity "
                    "where wait_event_type = 'Lock' and datname = current_database()"
                )
            ).scalar()
        if waiting:
            return
        time.sleep(0.05)
    raise AssertionError("The other writer never waited for the exploration's lock.")


def test_event_writers_cannot_deadlock_on_the_counter(team, database):
    if database.sqlite:
        pytest.skip("SQLite serializes write transactions with BEGIN IMMEDIATE.")
    actor = team["alice"]["user"]["id"]
    locked = threading.Event()

    def locks_then_emits():
        # Recording a decision locks the exploration, then records its event.
        with database.session(write=True) as db:
            workspace = db.get(Workspace, team["workspace"]["id"], with_for_update=True)
            locked.set()
            wait_for_a_lock_waiter(database)
            emit(db, workspace, "test.locks_first", "Locked first", actor)

    def emits_while_locked():
        assert locked.wait(10)
        with database.session(write=True) as db:
            workspace = db.get(Workspace, team["workspace"]["id"])
            assert workspace is not None
            # Inserting the event key-share locks its exploration, so this waits for the
            # other writer. Had emitting locked the counter first, the other writer's own
            # event would then wait for this one: a deadlock.
            emit(db, workspace, "test.emits_while_locked", "Emitted while locked", actor)

    assert run(locks_then_emits, emits_while_locked) == []
    # The writer that committed first has the lower number.
    assert seq_of(database, "test.locks_first") < seq_of(database, "test.emits_while_locked")


def test_numbers_follow_commit_order_not_emission_order(team, database):
    if database.sqlite:
        pytest.skip("SQLite serializes write transactions with BEGIN IMMEDIATE.")
    actor = team["alice"]["user"]["id"]
    first_emitted, second_committed = threading.Event(), threading.Event()

    def emits_first_commits_last():
        with database.session(write=True) as db:
            workspace = db.get(Workspace, team["workspace"]["id"])
            emit(db, workspace, "test.emitted_first", "Emitted first", actor)
            first_emitted.set()
            # Emitting holds no lock, so the other writer can commit meanwhile.
            assert second_committed.wait(10)

    def emits_second_commits_first():
        assert first_emitted.wait(10)
        with database.session(write=True) as db:
            workspace = db.get(Workspace, team["workspace"]["id"])
            emit(db, workspace, "test.emitted_second", "Emitted second", actor)
        second_committed.set()

    assert run(emits_first_commits_last, emits_second_commits_first) == []
    assert seq_of(database, "test.emitted_second") < seq_of(database, "test.emitted_first")
