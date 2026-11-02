import time
import uuid

import pytest
from sqlalchemy import event, insert
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload

from markov.models import ArtifactVersion, Message, new_id


def search(client, team, query, person="bob"):
    response = client.get(
        "/v1/search",
        params={"project_id": team["project"]["id"], "q": query},
        headers=team[person]["headers"],
    )
    response.raise_for_status()
    return response.json()


@pytest.mark.parametrize(
    "query,decoy",
    [
        ("unique_token", "uniqueXtoken"),
        ("budget%used", "budgetTOTALused"),
        ("path/%_entry", "path/anythingXentry"),
    ],
)
def test_search_treats_sql_wildcards_and_escape_characters_literally(client, team, query, decoy):
    messages = []
    for body in [f"Literal match: {query}", f"Wrong match: {decoy}"]:
        response = client.post(
            f"/v1/workspaces/{team['workspace']['id']}/messages",
            headers={**team["alice"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
            json={"body": body},
        )
        response.raise_for_status()
        messages.append(response.json())
    hits = search(client, team, query.upper())
    ids = {hit["id"] for hit in hits if hit["kind"] == "message"}
    assert messages[0]["id"] in ids
    assert messages[1]["id"] not in ids


def test_search_finds_task_outcomes_and_binds_the_checkpoint(client, team):
    create_request(client, team).raise_for_status()
    runner = enroll(client, team)
    work = claim(client, runner)
    payload = result_payload(work)
    payload["result"]["summary"] = "Outcome-only discovery: deduplication_collision_marker."
    completed = client.post(
        f"/v1/tasks/{work['task']['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=payload,
    )
    completed.raise_for_status()
    results = search(client, team, "deduplication_collision_marker")
    task = next(hit for hit in results if hit["kind"] == "task")
    assert task["id"] == work["task"]["id"]
    assert "deduplication_collision_marker" in task["excerpt"]
    assert task["checkpoint_id"] == team["checkpoint"]["id"]
    assert task["checkpoint_sequence"] == 1


def test_old_message_hits_are_readable_beyond_the_recent_window_and_results_are_bounded(
    client, team, database
):
    workspace = team["workspace"]
    now = time.time()
    rows = [
        {
            "id": new_id(),
            "tenant_id": workspace["tenant_id"],
            "project_id": workspace["project_id"],
            "workspace_id": workspace["id"],
            "checkpoint_id": team["checkpoint"]["id"],
            "actor_kind": "human",
            "actor_id": team["alice"]["user"]["id"],
            "on_behalf_of": team["alice"]["user"]["id"],
            "created_at": now + index,
            "body": "archived_unique_observation" if index == 0 else "paged_search_observation",
        }
        for index in range(310)
    ]
    with database.session(write=True) as db:
        db.execute(insert(Message), rows)
    recent = client.get(f"/v1/workspaces/{workspace['id']}", headers=team["bob"]["headers"]).json()[
        "messages"
    ]
    assert rows[0]["id"] not in {message["id"] for message in recent}
    old = next(
        hit
        for hit in search(client, team, "archived_unique_observation")
        if hit["kind"] == "message"
    )
    message = client.get(f"/v1/messages/{old['id']}", headers=team["bob"]["headers"])
    assert message.status_code == 200
    assert message.json()["body"] == "archived_unique_observation"
    many = search(client, team, "paged_search_observation")
    assert len(many) == 50
    assert [hit["id"] for hit in many] == [row["id"] for row in reversed(rows[-50:])]


def test_search_and_message_lookup_enforce_current_audience_and_membership(client, team):
    private = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={
            "title": "Private material",
            "goal": "Keep narrow_scope_marker private.",
            "visibility": "restricted",
        },
    ).json()
    message = client.post(
        f"/v1/workspaces/{private['id']}/messages",
        headers={**team["alice"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={"body": "narrow_scope_marker discussion"},
    ).json()
    preview = client.post(
        f"/v1/workspaces/{private['id']}/checkpoint-drafts",
        headers=team["alice"]["headers"],
        json={
            "title": "narrow_scope_marker checkpoint",
            "summary": "narrow_scope_marker proposal",
            "files": [{"path": "private.txt", "content": "narrow_scope_marker source"}],
        },
    ).json()["draft"]
    cp = client.post(
        f"/v1/checkpoint-drafts/{preview['id']}/publish",
        headers=team["alice"]["headers"],
        json={"manifest_sha256": preview["manifest_sha256"]},
    ).json()
    requested = client.post(
        f"/v1/workspaces/{private['id']}/requests",
        headers={**team["alice"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "narrow_scope_marker task",
            "body": "Review narrow_scope_marker",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
        },
    )
    requested.raise_for_status()
    assert search(client, team, "narrow_scope_marker") == []
    assert (
        client.get(f"/v1/messages/{message['id']}", headers=team["bob"]["headers"]).status_code
        == 404
    )
    assert {hit["kind"] for hit in search(client, team, "narrow_scope_marker", "alice")} >= {
        "exploration",
        "message",
        "task",
        "checkpoint",
        "artifact",
    }
    state = client.get(f"/v1/workspaces/{private['id']}", headers=team["alice"]["headers"]).json()[
        "workspace"
    ]
    client.patch(
        f"/v1/workspaces/{private['id']}",
        headers={**team["alice"]["headers"], "If-Match": str(state["version"])},
        json={"member_ids": [team["bob"]["user"]["id"]]},
    ).raise_for_status()
    assert search(client, team, "narrow_scope_marker")
    client.delete(
        f"/v1/projects/{team['project']['id']}/members/{team['bob']['user']['id']}",
        headers=team["alice"]["headers"],
    ).raise_for_status()
    assert (
        client.get(
            "/v1/search",
            params={"project_id": team["project"]["id"], "q": "narrow_scope_marker"},
            headers=team["bob"]["headers"],
        ).status_code
        == 404
    )
    assert (
        client.get(f"/v1/messages/{message['id']}", headers=team["bob"]["headers"]).status_code
        == 404
    )


def test_search_does_not_hydrate_nonmatching_source_files(client, team, database):
    files = [
        {"path": f"unrelated-{index}.txt", "content": "Unrelated source material.\n" * 1000}
        for index in range(20)
    ]
    files.append({"path": "matched.txt", "content": "needle_for_source_filter"})
    draft = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/checkpoint-drafts",
        headers=team["alice"]["headers"],
        json={"title": "More sources", "summary": "Selected source files", "files": files},
    ).json()["draft"]
    cp = client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=team["alice"]["headers"],
        json={"manifest_sha256": draft["manifest_sha256"]},
    ).json()
    target = next(artifact for artifact in cp["artifacts"] if artifact["path"] == "matched.txt")
    loaded = set()

    def record_load(artifact, context):
        loaded.add(artifact.id)

    event.listen(ArtifactVersion, "load", record_load)
    try:
        results = search(client, team, "needle_for_source_filter")
    finally:
        event.remove(ArtifactVersion, "load", record_load)
    assert {hit["id"] for hit in results if hit["kind"] == "artifact"} == {target["id"]}
    assert loaded <= {target["id"]}
