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


def wait_for_a_lock_waiter(database, statement: str, timeout: float = 10) -> None:
    """Return once another backend of this test waits for a lock while running `statement`."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with database.engine.connect() as connection:
            waiting = connection.execute(
                text(
                    "select count(*) from pg_stat_activity where wait_event_type = 'Lock' "
                    "and datname = current_database() and pid <> pg_backend_pid() "
                    "and query ilike :statement"
                ),
                {"statement": f"{statement}%"},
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
            wait_for_a_lock_waiter(database, "insert into events")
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


def test_savepoints_and_detached_events_are_numbered_at_the_end(team, database):
    before = counter(database)
    actor = team["alice"]["user"]["id"]
    with database.session(write=True) as db:
        workspace = db.get(Workspace, team["workspace"]["id"])
        first = emit(db, workspace, "test.outer", "Outer", actor)
        with db.begin_nested():
            emit(db, workspace, "test.kept", "Kept with its savepoint", actor)
        savepoint = db.begin_nested()
        emit(db, workspace, "test.dropped", "Rolled back with its savepoint", actor)
        savepoint.rollback()
        detached = emit(db, workspace, "test.detached", "Detached before commit", actor)
        db.expunge(detached)
        assert first.seq < 0
    numbers = [seq_of(database, kind) for kind in ("test.outer", "test.kept", "test.detached")]
    assert numbers == [before + 1, before + 2, before + 3]
    assert counter(database) == before + 3
    with database.session() as db:
        assert db.scalar(select(func.count()).where(Event.kind == "test.dropped")) == 0
        # Nothing is ever committed with a placeholder.
        assert db.scalar(select(func.count()).where(Event.seq < 0)) == 0


def test_placeholders_never_collide_between_open_transactions(team, database):
    actor = team["alice"]["user"]["id"]
    seen: list[int] = []
    with database.session(write=True) as db:
        workspace = db.get(Workspace, team["workspace"]["id"])
        seen += [emit(db, workspace, f"test.p{i}", "P", actor).seq for i in range(3)]
        if not database.sqlite:
            # A second transaction in flight at the same time takes other placeholders.
            other = database.factory()
            try:
                elsewhere = other.get(Workspace, team["workspace"]["id"])
                seen += [emit(other, elsewhere, f"test.q{i}", "Q", actor).seq for i in range(3)]
            finally:
                other.rollback()
                other.close()
    assert all(value < 0 for value in seen) and len(set(seen)) == len(seen)


def test_a_commit_while_a_waiter_reads_is_not_missed():
    from markov.realtime import EventBroker

    local = EventBroker()
    generation = local.generation()
    local.notify()  # a commit lands between the waiter's read and its wait
    started = time.monotonic()
    local.wait(5, since=generation)
    assert time.monotonic() - started < 1


def test_writes_after_emitting_are_flushed_before_the_counter_is_locked(team, database):
    if database.sqlite:
        pytest.skip("SQLite serializes write transactions with BEGIN IMMEDIATE.")
    from markov.models import Agent

    actor = team["alice"]["user"]["id"]
    locked = threading.Event()

    def holds_the_agent():
        with database.session(write=True) as db:
            agent = db.get(Agent, team["agent"]["id"], with_for_update=True)
            assert agent is not None
            locked.set()
            # The other writer is committing now and waits for this row.
            wait_for_a_lock_waiter(database, "update agents")
            emit(db, db.get(Workspace, team["workspace"]["id"]), "test.holder", "Held", actor)

    def changes_it_after_emitting():
        assert locked.wait(10)
        with database.session(write=True) as db:
            # Off until the commit, as a caller may leave it.
            db.autoflush = False
            workspace = db.get(Workspace, team["workspace"]["id"])
            emit(db, workspace, "test.changer", "Changed the agent after emitting", actor)
            agent = db.get(Agent, team["agent"]["id"])
            assert agent is not None
            # Left unflushed: committing must write it before locking the counter. Had
            # the counter been locked first, the other writer's commit would wait for
            # it while this one waits for the agent: a deadlock.
            agent.name = agent.name + " (renamed)"

    assert run(holds_the_agent, changes_it_after_emitting) == []
    assert seq_of(database, "test.holder") < seq_of(database, "test.changer")


def restrict(client, team, member_ids: list[str]) -> None:
    space = team["workspace"]["id"]
    state = client.get(f"/v1/workspaces/{space}", headers=team["alice"]["headers"]).json()
    client.patch(
        f"/v1/workspaces/{space}",
        headers={**team["alice"]["headers"], "If-Match": str(state["workspace"]["version"])},
        json={"visibility": "restricted", "member_ids": member_ids},
    ).raise_for_status()


def say(client, team, body: str) -> None:
    client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team["alice"]["headers"], "Idempotency-Key": body[:40]},
        json={"body": body},
    ).raise_for_status()


def test_a_wait_that_loses_access_returns_nothing_new(client, team, http_server):
    import httpx

    space = team["workspace"]["id"]
    tip = client.get(f"/v1/workspaces/{space}/wait?after=0&wait=0", headers=team["bob"]["headers"])
    cursor = tip.json()["cursor"]
    outcome: dict = {}

    def waits():
        outcome["response"] = httpx.get(
            f"{http_server}/v1/workspaces/{space}/wait?after={cursor}&wait=20",
            headers=team["bob"]["headers"],
            timeout=30,
        )

    waiter = threading.Thread(target=waits)
    waiter.start()
    time.sleep(0.5)  # the request is waiting
    restrict(client, team, [])
    say(client, team, "Only for the people still in the exploration.")
    waiter.join(30)
    response = outcome["response"]
    assert response.status_code == 404
    assert "Only for the people" not in response.text


def test_activity_waits_skip_explorations_the_reader_cannot_open(client, team):
    project = team["project"]["id"]
    route = f"/v1/activity/wait?project_id={project}&wait=0"
    start = client.get(f"{route}&after=0", headers=team["bob"]["headers"]).json()["cursor"]
    restrict(client, team, [])
    for index in range(3):
        say(client, team, f"Hidden activity {index}")
    hidden = client.get(f"{route}&after={start}", headers=team["bob"]["headers"]).json()
    # Neither the events nor the cursor show the restricted exploration's activity.
    assert hidden == {"events": [], "cursor": start}
    seen = client.get(f"{route}&after={start}", headers=team["alice"]["headers"]).json()
    assert len(seen["events"]) >= 3 and seen["cursor"] > start
