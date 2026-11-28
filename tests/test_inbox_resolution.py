import time

import pytest
from sqlalchemy import Select, event, func, insert, select
from test_collaboration import create_request
from test_execution import claim, enroll

from markov.models import Attempt, Event, InboxItem, Task, new_id
from markov.tasks import expire_leases


def add_notices(database, workspace, recipient_id, specs):
    """Seed independent historical notifications without creating artificial tasks."""
    events, items = [], []
    scope = {
        "tenant_id": workspace["tenant_id"],
        "project_id": workspace["project_id"],
        "workspace_id": workspace["id"],
    }
    with database.session(write=True) as session:
        from markov.models import EventSeq

        counter = session.get(EventSeq, 1)
        top = (
            counter.value
            if counter
            else (session.execute(select(func.max(Event.seq))).scalar() or 0)
        )
    for index, (kind, refs) in enumerate(specs, start=1):
        event_id, item_id = new_id(), new_id()
        events.append(
            {
                **scope,
                "id": event_id,
                "seq": top + index,
                "actor_kind": "human",
                "actor_id": recipient_id,
                "kind": "fixture.notice",
                "summary": "Historical notification",
                "refs": refs,
            }
        )
        items.append(
            {
                **scope,
                "id": item_id,
                "recipient_kind": "human",
                "recipient_id": recipient_id,
                "event_id": event_id,
                "kind": kind,
                "title": "Historical notification",
                "refs": refs,
            }
        )
    with database.session(write=True) as db:
        from markov.models import EventSeq

        counter = db.get(EventSeq, 1)
        if counter is None:
            counter = EventSeq(id=1, value=top + len(events))
            db.add(counter)
        else:
            counter.value = top + len(events)
        db.execute(insert(Event), events)
        db.execute(insert(InboxItem), items)
    return {item["id"] for item in items}


@pytest.mark.parametrize("human", [False, True], ids=["task", "human-request"])
def test_resolution_does_not_load_or_resolve_unrelated_notices(client, team, database, human):
    if human:
        requested = create_request(
            client,
            team,
            target_kind="human",
            target_id=team["alice"]["user"]["id"],
            kind="clarification",
        ).json()["request"]
        reference, key, kind = requested["id"], "request_id", "human_request"
    else:
        client.patch(
            f"/v1/agents/{team['agent']['id']}",
            headers=team["alice"]["headers"],
            json={"policy": "manual"},
        ).raise_for_status()
        task = create_request(client, team).json()["task"]
        reference, key, kind = task["id"], "task_id", "agent_task"
    with database.session() as db:
        matching = set(
            db.scalars(select(InboxItem.id).where(InboxItem.refs[key].as_string() == reference))
        )
    assert matching
    untouched = add_notices(
        database,
        team["workspace"],
        team["alice"]["user"]["id"],
        [(kind, {key: new_id()}) for _ in range(64)] + [("mention", {key: reference})],
    )
    other_project = client.post(
        "/v1/projects",
        headers=team["bob"]["headers"],
        json={"tenant_id": team["bob"]["team"]["id"], "name": "Other team"},
    ).json()
    other_workspace = client.post(
        f"/v1/projects/{other_project['id']}/workspaces",
        headers=team["bob"]["headers"],
        json={"title": "Unrelated work", "goal": "Keep its notifications independent."},
    ).json()
    untouched |= add_notices(
        database, other_workspace, team["bob"]["user"]["id"], [(kind, {key: reference})]
    )
    if human:
        untouched |= add_notices(
            database, team["workspace"], team["bob"]["user"]["id"], [(kind, {key: reference})]
        )
    loaded = set()

    def record_load(item, context):
        loaded.add(item.id)

    event.listen(InboxItem, "load", record_load)
    try:
        if human:
            response = client.post(
                f"/v1/requests/{reference}/resolve",
                headers=team["alice"]["headers"],
                json={"response": "Here is the requested clarification."},
            )
        else:
            response = client.post(
                f"/v1/tasks/{reference}/cancel", headers=team["alice"]["headers"]
            )
        assert response.status_code == 200, response.text
        assert loaded <= matching, "Resolution hydrated unrelated inbox history."
    finally:
        event.remove(InboxItem, "load", record_load)
    with database.session() as db:
        resolved = dict(db.execute(select(InboxItem.id, InboxItem.resolved_at)).all())
    assert all(resolved[item_id] is not None for item_id in matching)
    assert all(resolved[item_id] is None for item_id in untouched)


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
@pytest.mark.parametrize("read_all", [False, True], ids=["read-item", "read-all"])
def test_terminal_attempt_notifies_requester_without_blocking_inbox(
    client, team, database, outcome, read_all
):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    payload = {"epoch": work["attempt"]["epoch"]}
    if outcome == "cancelled":
        cancelled = client.post(f"/v1/tasks/{task['id']}/cancel", headers=team["bob"]["headers"])
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancellation_requested"
        endpoint = "cancelled"
    else:
        payload["error"] = "Disk full"
        endpoint = "failure"
    completed = client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/{endpoint}",
        headers=runner["headers"],
        json=payload,
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == outcome
    items = client.get("/v1/inbox", headers=team["bob"]["headers"]).json()
    notices = [item for item in items if item["refs"].get("task_id") == task["id"]]
    assert len(notices) == 1
    notice = notices[0]
    assert notice["kind"] == "update"
    assert notice["read_at"] is None
    assert notice["workspace_id"] == team["workspace"]["id"]
    assert notice["refs"]["attempt_id"] == work["attempt"]["id"]
    assert notice["title"] == (
        f"Cancelled: {task['title']}"
        if outcome == "cancelled"
        else f"Execution failed: {task['title']}"
    )
    with database.session() as db:
        assert db.get(Event, notice["event_id"]).kind == f"task.{outcome}"
        pending = db.scalar(
            select(InboxItem.id).where(
                InboxItem.refs["task_id"].as_string() == task["id"],
                InboxItem.kind.in_(["approval", "agent_task", "blocked"]),
                InboxItem.resolved_at.is_(None),
            )
        )
        assert pending is None
    read_route = "/v1/inbox/read-all" if read_all else f"/v1/inbox/{notice['id']}/read"
    client.post(read_route, headers=team["bob"]["headers"]).raise_for_status()
    items = client.get("/v1/inbox", headers=team["bob"]["headers"]).json()
    stored = next(item for item in items if item["id"] == notice["id"])
    assert stored["kind"] == "update" and stored["read_at"] is not None


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
def test_reconciliation_resolves_blocked_notices_for_all_recipients(
    client, team, database, outcome
):
    task = create_request(client, team).json()["task"]
    work = claim(client, enroll(client, team))
    with database.session(write=True) as db:
        db.get(Attempt, work["attempt"]["id"]).expires_at = time.time() - 1
        assert expire_leases(db) == 1
    matching = set()
    for person in (team["alice"], team["bob"]):
        items = client.get("/v1/inbox", headers=person["headers"]).json()
        blocked = [
            item
            for item in items
            if item["kind"] == "blocked" and item["refs"].get("task_id") == task["id"]
        ]
        assert len(blocked) == 1 and blocked[0]["resolved_at"] is None
        matching.add(blocked[0]["id"])
    untouched = add_notices(
        database,
        team["workspace"],
        team["alice"]["user"]["id"],
        [
            ("blocked", {"task_id": new_id()}),
            ("human_request", {"task_id": task["id"], "request_id": new_id()}),
            ("mention", {"task_id": task["id"]}),
        ],
    )
    other_workspace = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={"title": "Other exploration", "goal": "Keep its notifications independent."},
    ).json()
    untouched |= add_notices(
        database,
        other_workspace,
        team["alice"]["user"]["id"],
        [("blocked", {"task_id": task["id"]})],
    )
    reconciled = client.post(
        f"/v1/tasks/{task['id']}/reconcile",
        headers=team["alice"]["headers"],
        json={"outcome": outcome, "note": "Confirmed the local process has stopped."},
    )
    assert reconciled.status_code == 200, reconciled.text
    assert reconciled.json()["status"] == outcome
    with database.session() as db:
        resolved = dict(db.execute(select(InboxItem.id, InboxItem.resolved_at)).all())
    assert all(resolved[item_id] is not None for item_id in matching)
    assert all(resolved[item_id] is None for item_id in untouched)
    for person in (team["alice"], team["bob"]):
        items = client.get("/v1/inbox", headers=person["headers"]).json()
        assert not any(item["id"] in matching and item["resolved_at"] is None for item in items)


@pytest.mark.parametrize("hidden", [False, True], ids=["empty-project", "no-visible-workspaces"])
def test_project_without_visible_workspaces_does_not_query_tasks(client, team, database, hidden):
    if hidden:
        workspace = client.get(
            f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
        ).json()["workspace"]
        client.patch(
            f"/v1/workspaces/{workspace['id']}",
            headers={**team["alice"]["headers"], "If-Match": str(workspace["version"])},
            json={"visibility": "restricted", "member_ids": []},
        ).raise_for_status()
        project_id, headers = team["project"]["id"], team["bob"]["headers"]
    else:
        created = client.post(
            "/v1/projects",
            headers=team["alice"]["headers"],
            json={"tenant_id": team["alice"]["team"]["id"], "name": "Empty project"},
        )
        created.raise_for_status()
        project_id, headers = created.json()["id"], team["alice"]["headers"]
    task_reads = []

    def record_query(connection, cursor, statement, parameters, context, executemany):
        compiled = context.compiled.statement if context.compiled else None
        if isinstance(compiled, Select) and Task.__table__ in compiled.get_final_froms():
            task_reads.append(statement)

    event.listen(database.engine, "before_cursor_execute", record_query)
    try:
        response = client.get(f"/v1/projects/{project_id}", headers=headers)
        assert response.status_code == 200
        assert response.json()["workspaces"] == []
        assert response.json()["tasks"] == []
        assert task_reads == []
    finally:
        event.remove(database.engine, "before_cursor_execute", record_query)
