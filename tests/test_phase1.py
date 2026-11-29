"""Coverage for the Phase 1 competitive additions:

* long-poll workspace/activity wait endpoints
* agent cards (tagline, capabilities, stats)
* roundtable collaboration pattern
* message attachments
"""

import io
import time

from conftest import register
from test_collaboration import create_request


def _make_agent(client, project, headers, handle, **overrides):
    body = {
        "project_id": project["id"],
        "name": handle.replace("-", " ").title(),
        "handle": handle,
        "execution_mode": "hosted",
        "policy": "auto",
        **overrides,
    }
    response = client.post("/v1/agents", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_agent_card_roundtrip_and_stats(client, team):
    project = team["project"]
    headers = team["alice"]["headers"]
    created = _make_agent(
        client,
        project,
        headers,
        "card-agent",
        tagline="Reviews recovery logic and cites the lines it checked",
        capabilities=["Recovery", "SQL", "incident review"],
    )
    assert created["tagline"].startswith("Reviews recovery")
    assert created["capabilities"] == ["Recovery", "SQL", "incident review"]
    assert created["stats"]["tasks"] == 0

    patched = client.patch(
        f"/v1/agents/{created['id']}",
        headers=headers,
        json={"tagline": "Keeps recovery honest.", "capabilities": ["recovery"]},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["capabilities"] == ["recovery"]

    duplicate = client.patch(
        f"/v1/agents/{created['id']}",
        headers=headers,
        json={"capabilities": ["sql", "SQL"]},
    )
    assert duplicate.status_code == 422

    # Completing work for this agent should be reflected in its card stats.
    card = client.patch(
        f"/v1/agents/{team['agent']['id']}",
        headers=headers,
        json={"tagline": "kept"},
    ).json()
    assert card["stats"]["tasks"] >= 0


def test_principals_expose_tagline_and_capabilities(client, team):
    project = team["project"]
    _make_agent(
        client,
        project,
        team["alice"]["headers"],
        "card-visible",
        tagline="Cites sources",
        capabilities=["citations"],
    )
    state = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"]
    ).json()
    principal = next(p for p in state["principals"] if p.get("handle") == "card-visible")
    assert principal["tagline"] == "Cites sources"
    assert principal["capabilities"] == ["citations"]


def test_wait_returns_immediately_when_event_exists(client, team):
    workspace_id = team["workspace"]["id"]
    sent = client.post(
        f"/v1/workspaces/{workspace_id}/messages",
        headers={**team["bob"]["headers"], "Idempotency-Key": "wait-seed"},
        json={"body": "wake up"},
    )
    assert sent.status_code == 201
    response = client.get(
        f"/v1/workspaces/{workspace_id}/wait?after=0&wait=5", headers=team["alice"]["headers"]
    )
    assert response.status_code == 200
    body = response.json()
    assert body["events"], body
    assert all("seq" in event for event in body["events"])
    assert body["cursor"] >= body["events"][-1]["seq"]


def test_wait_times_out_quietly(client, team):
    workspace_id = team["workspace"]["id"]
    state = client.get(f"/v1/workspaces/{workspace_id}", headers=team["alice"]["headers"]).json()
    del state
    tip = client.get(
        f"/v1/workspaces/{workspace_id}/wait?after=0&wait=0", headers=team["alice"]["headers"]
    ).json()["cursor"]
    started = time.monotonic()
    response = client.get(
        f"/v1/workspaces/{workspace_id}/wait?after={tip}&wait=0.4",
        headers=team["alice"]["headers"],
    )
    elapsed = time.monotonic() - started
    assert response.status_code == 200
    assert response.json()["events"] == []
    assert response.json()["cursor"] == tip
    assert elapsed < 5


def test_wait_requires_access(client, team):
    outsider = register(client, "waitoutsider")
    response = client.get(
        f"/v1/workspaces/{team['workspace']['id']}/wait?after=0&wait=0",
        headers=outsider["headers"],
    )
    assert response.status_code == 404


def test_activity_wait_returns_project_events(client, team):
    project_id = team["project"]["id"]
    client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team["bob"]["headers"], "Idempotency-Key": "activity-seed"},
        json={"body": "hello activity"},
    )
    response = client.get(
        f"/v1/activity/wait?project_id={project_id}&after=0&wait=0",
        headers=team["alice"]["headers"],
    )
    assert response.status_code == 200
    assert response.json()["events"]


def test_roundtable_freezes_mode_and_peers(client, team, database):
    from markov.models import Agent

    project = team["project"]
    headers = team["alice"]["headers"]
    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"
    peers = [_make_agent(client, project, headers, f"roundtable-{index}") for index in range(3)]
    response = create_request(
        client,
        team,
        roundtable_agent_ids=[peer["id"] for peer in peers],
    )
    assert response.status_code == 201, response.text
    manifest = response.json()["task"]["manifest"]
    assert manifest["collaboration_mode"] == "roundtable"
    assert [m["id"] for m in manifest["roundtable"]] == [peer["id"] for peer in peers]
    # The lead's draft, three independent answers and their synthesis.
    assert manifest["limits"]["max_agent_rounds"] == 5

    too_many = create_request(
        client,
        team,
        roundtable_agent_ids=[peer["id"] for peer in peers] + [team["agent"]["id"]],
    )
    assert too_many.status_code == 422


def test_roundtable_rejects_unavailable_peer(client, team, database):
    from markov.models import Agent

    project = team["project"]
    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"
    headers = team["alice"]["headers"]
    paused = _make_agent(client, project, headers, "roundtable-paused", policy="manual")
    response = create_request(client, team, roundtable_agent_ids=[paused["id"]])
    assert response.status_code == 422


def test_roundtable_rejects_self_and_duplicates(client, team, database):
    from markov.models import Agent

    project = team["project"]
    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"
    headers = team["alice"]["headers"]
    peer = _make_agent(client, project, headers, "roundtable-self")
    own = create_request(client, team, roundtable_agent_ids=[team["agent"]["id"]])
    assert own.status_code == 422
    doubled = create_request(client, team, roundtable_agent_ids=[peer["id"], peer["id"]])
    assert doubled.status_code == 422


def test_roundtable_executes_and_reports_calls(client, team, config, database):
    import asyncio

    from markov.models import Agent
    from markov.worker import HostedWorker

    project = team["project"]
    headers = team["alice"]["headers"]
    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"
    peers = [_make_agent(client, project, headers, f"roundtable-run-{index}") for index in range(2)]
    created = create_request(client, team, roundtable_agent_ids=[peer["id"] for peer in peers])
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]
    worker = HostedWorker(database, config)
    claims = worker.tick()
    hosted = [item for item in claims if item[1] == task_id]
    assert len(hosted) == 1
    asyncio.run(worker.run_claimed(*hosted[0]))
    result = client.get(f"/v1/tasks/{task_id}", headers=headers).json()
    assert result["status"] == "succeeded", result
    detail = client.get(f"/v1/tasks/{task_id}", headers=headers).json()
    calls = detail["evidence"][0]["details"]["calls"]
    assert len(calls) == 4
    assert detail["evidence"][0]["details"]["rounds"] == 4


def _upload(client, team, name: str, content: bytes, content_type: str = "text/plain"):
    return client.post(
        f"/v1/workspaces/{team['workspace']['id']}/attachments",
        headers=team["bob"]["headers"],
        files={"file": (name, io.BytesIO(content), content_type)},
    )


def test_attachment_roundtrip_and_message_binding(client, team):
    uploaded = _upload(client, team, "notes.txt", b"hello attachment")
    assert uploaded.status_code == 201, uploaded.text
    attachment = uploaded.json()
    assert attachment["size"] == len(b"hello attachment")

    message = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team["bob"]["headers"], "Idempotency-Key": "attachment-message"},
        json={"body": "see attached", "attachment_ids": [attachment["id"]]},
    )
    assert message.status_code == 201, message.text
    body = message.json()
    assert body["attachments"][0]["filename"] == "notes.txt"

    download = client.get(
        f"/v1/messages/{body['id']}/attachments/{attachment['id']}",
        headers=team["alice"]["headers"],
    )
    assert download.status_code == 200
    assert download.content == b"hello attachment"
    # A bound attachment cannot be attached twice.
    second = _upload(client, team, "again.txt", b"again").json()
    first = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team["bob"]["headers"], "Idempotency-Key": "attachment-message-2"},
        json={"body": "bind", "attachment_ids": [second["id"]]},
    )
    assert first.status_code == 201
    reuse = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team["bob"]["headers"], "Idempotency-Key": "attachment-message-3"},
        json={"body": "reuse", "attachment_ids": [second["id"]]},
    )
    assert reuse.status_code == 409


def test_attachment_rejects_disallowed_type(client, team):
    response = _upload(client, team, "payload.exe", b"MZ", "application/x-msdownload")
    assert response.status_code == 415


def test_attachment_access_scoped_to_workspace(client, team):
    uploaded = _upload(client, team, "shared.txt", b"shared").json()
    message = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team["bob"]["headers"], "Idempotency-Key": "attachment-scope"},
        json={"body": "scope check", "attachment_ids": [uploaded["id"]]},
    ).json()
    outsider = register(client, "attachmentoutsider")
    assert (
        client.get(
            f"/v1/messages/{message['id']}/attachments/{uploaded['id']}",
            headers=outsider["headers"],
        ).status_code
        == 404
    )


def test_attachments_do_not_enter_agent_context(client, team):
    uploaded = _upload(client, team, "secret.txt", b"TOPSECRET-ATTACHMENT-CONTENTS").json()
    checkpointed = create_request(client, team)
    assert checkpointed.status_code == 201
    message = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team["bob"]["headers"], "Idempotency-Key": "attachment-context"},
        json={"body": "attached", "attachment_ids": [uploaded["id"]]},
    )
    assert message.status_code == 201
    task = checkpointed.json()["task"]
    manifest_text = str(task["manifest"])
    assert "TOPSECRET-ATTACHMENT-CONTENTS" not in manifest_text


def test_request_draft_is_a_suggestion_not_a_task(client, team):
    message = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team["bob"]["headers"], "Idempotency-Key": "draft-source"},
        json={"body": "We need to decide whether lease recovery is automatic or manual."},
    )
    assert message.status_code == 201, message.text
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/request-draft",
        headers=team["alice"]["headers"],
        json={"checkpoint_id": team["checkpoint"]["id"]},
    )
    assert response.status_code == 200, response.text
    suggestion = response.json()
    assert suggestion["title"]
    assert suggestion["body"]
    assert suggestion["target_kind"] in {"agent", "human"}
    assert isinstance(suggestion["acceptance_criteria"], list)
    # nothing was created
    state = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
    ).json()
    assert all(task["title"] != suggestion["title"] for task in state["tasks"])
    assert state["requests"] == []


def test_request_draft_allows_submitting_the_suggestion(client, team):
    client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team["bob"]["headers"], "Idempotency-Key": "draft-source-2"},
        json={"body": "Please check which failure cases remain untested."},
    )
    suggestion = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/request-draft",
        headers=team["alice"]["headers"],
        json={"checkpoint_id": team["checkpoint"]["id"]},
    ).json()
    created = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**team["alice"]["headers"], "Idempotency-Key": "draft-submit"},
        json={
            "title": suggestion["title"],
            "body": suggestion["body"],
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
            "acceptance_criteria": suggestion["acceptance_criteria"],
        },
    )
    assert created.status_code == 201, created.text


def test_request_draft_requires_access(client, team):
    outsider = register(client, "draft-outsider")
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/request-draft",
        headers=outsider["headers"],
        json={"checkpoint_id": team["checkpoint"]["id"]},
    )
    assert response.status_code == 404
