import io
import uuid
import zipfile

from conftest import register


def request_body(team: dict, **overrides) -> dict:
    return {
        "title": "Review recovery",
        "body": "Assess the risks with citations.",
        "checkpoint_id": team["checkpoint"]["id"],
        "target_kind": "agent",
        "target_id": team["agent"]["id"],
        "kind": "analysis",
        **overrides,
    }


def create_request(client, team: dict, **overrides):
    return client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**team["bob"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json=request_body(team, **overrides),
    )


def test_mentions_notify_without_executing(client, team):
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team["bob"]["headers"], "Idempotency-Key": "mention-only-test"},
        json={"body": "@alice-agent this looks promising"},
    )
    assert response.status_code == 201, response.text
    state = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
    ).json()
    assert state["tasks"] == []
    items = client.get("/v1/inbox", headers=team["alice"]["headers"]).json()
    assert len(items) == 1 and items[0]["recipient_kind"] == "agent"
    request = create_request(client, team)
    assert request.status_code == 201, request.text
    assert request.json()["task"]["status"] == "queued"
    assert request.json()["task"]["manifest"]["checkpoint"]["id"] == team["checkpoint"]["id"]


def test_cross_tenant_and_restricted_access(client, team):
    outsider = register(client, "outsider")
    ws_id = team["workspace"]["id"]
    artifact = team["checkpoint"]["artifacts"][0]["id"]
    for path in [
        f"/v1/workspaces/{ws_id}",
        f"/v1/checkpoints/{team['checkpoint']['id']}",
        f"/v1/artifacts/{artifact}",
        f"/v1/artifacts/{artifact}/download",
        f"/v1/projects/{team['project']['id']}",
        f"/v1/workspaces/{ws_id}/export",
        f"/v1/search?project_id={team['project']['id']}&q=lease",
    ]:
        response = client.get(path, headers=outsider["headers"])
        assert response.status_code == 404, (path, response.text)
        assert "Proposal" not in response.text
    state = client.get(f"/v1/workspaces/{ws_id}", headers=team["alice"]["headers"]).json()
    updated = client.patch(
        f"/v1/workspaces/{ws_id}",
        headers={**team["alice"]["headers"], "If-Match": str(state["workspace"]["version"])},
        json={"visibility": "restricted", "member_ids": []},
    )
    assert updated.status_code == 200, updated.text
    assert client.get(f"/v1/workspaces/{ws_id}", headers=team["bob"]["headers"]).status_code == 404
    mention = client.post(
        f"/v1/workspaces/{ws_id}/messages",
        headers={**team["alice"]["headers"], "Idempotency-Key": "cannot-grant-access"},
        json={"body": "@bob see this"},
    )
    assert mention.status_code == 422


def test_idempotency_and_frozen_approval(client, team):
    patched = client.patch(
        f"/v1/agents/{team['agent']['id']}",
        headers=team["alice"]["headers"],
        json={"policy": "manual"},
    )
    assert patched.status_code == 200
    headers = {**team["bob"]["headers"], "Idempotency-Key": "unique-review-request"}
    url = f"/v1/workspaces/{team['workspace']['id']}/requests"
    first = client.post(url, headers=headers, json=request_body(team))
    assert first.status_code == 201, first.text
    second = client.post(url, headers=headers, json=request_body(team))
    assert first.json()["task"]["id"] == second.json()["task"]["id"]
    assert (
        client.post(
            url, headers=headers, json=request_body(team, body="Different request")
        ).status_code
        == 409
    )
    task = first.json()["task"]
    approval = task["approval"]
    assert task["status"] == "approval_required"
    url = f"/v1/approvals/{approval['id']}/resolve"
    body = {"manifest_sha256": task["manifest_sha256"], "approved": True}
    assert client.post(url, headers=team["bob"]["headers"], json=body).status_code == 403
    assert (
        client.post(
            url, headers=team["alice"]["headers"], json={**body, "manifest_sha256": "0" * 64}
        ).status_code
        == 409
    )
    approved = client.post(url, headers=team["alice"]["headers"], json=body)
    assert approved.status_code == 200 and approved.json()["status"] == "queued"


def test_human_requests_and_version_bound_decisions(client, team):
    response = create_request(
        client, team, target_kind="human", target_id=team["alice"]["user"]["id"], kind="decision"
    )
    assert response.status_code == 201, response.text
    request_id = response.json()["request"]["id"]
    assert response.json()["task"] is None
    assert (
        client.post(
            f"/v1/requests/{request_id}/resolve",
            headers=team["bob"]["headers"],
            json={"response": "I can decide"},
        ).status_code
        == 403
    )
    answered = client.post(
        f"/v1/requests/{request_id}/resolve",
        headers=team["alice"]["headers"],
        json={"response": "The agent owner will reconcile lost attempts."},
    )
    assert answered.status_code == 200
    data = {
        "title": "Accept this scope",
        "rationale": "Proceed with explicit reconciliation.",
        "checkpoint_id": team["checkpoint"]["id"],
        "accepts_checkpoint": True,
    }
    path = f"/v1/workspaces/{team['workspace']['id']}/decisions"
    assert client.post(path, headers=team["bob"]["headers"], json=data).status_code == 403
    assert client.post(path, headers=team["alice"]["headers"], json=data).status_code == 201


def test_private_drafts_stale_publication_and_immutable_artifacts(client, team):
    path = f"/v1/workspaces/{team['workspace']['id']}/checkpoint-drafts"
    snapshot = {
        "title": "Next",
        "summary": "More evidence is needed.",
        "files": [{"path": "plan.md", "content": "Run a crash test."}],
    }
    first = client.post(path, headers=team["alice"]["headers"], json=snapshot).json()["draft"]
    second = client.post(path, headers=team["bob"]["headers"], json=snapshot).json()["draft"]
    assert (
        client.get(
            f"/v1/checkpoint-drafts/{first['id']}", headers=team["bob"]["headers"]
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/checkpoint-drafts/{first['id']}/publish",
            headers=team["alice"]["headers"],
            json={"manifest_sha256": first["manifest_sha256"]},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/checkpoint-drafts/{second['id']}/publish",
            headers=team["bob"]["headers"],
            json={"manifest_sha256": second["manifest_sha256"]},
        ).status_code
        == 409
    )
    original = client.get(
        f"/v1/artifacts/{team['checkpoint']['artifacts'][0]['id']}", headers=team["bob"]["headers"]
    ).json()
    assert original["content"] == "# Proposal\nA lost lease requires reconciliation."


def test_checkpoint_download_zip_archive(client, team):
    outsider = register(client, "mallory")
    cp_id = team["checkpoint"]["id"]
    unauthorized = client.get(f"/v1/checkpoints/{cp_id}/download.zip", headers=outsider["headers"])
    assert unauthorized.status_code == 404

    response = client.get(
        f"/v1/checkpoints/{cp_id}/download.zip", headers=team["alice"]["headers"]
    )
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "application/zip"
    assert "attachment; filename=\"checkpoint-c" in response.headers["Content-Disposition"]

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        namelist = archive.namelist()
        assert len(namelist) == len(team["checkpoint"]["artifacts"])
        first_art = team["checkpoint"]["artifacts"][0]
        assert first_art["path"] in namelist
        assert archive.read(first_art["path"]).decode("utf-8") == "# Proposal\nA lost lease requires reconciliation."


def test_search_finds_discussions_and_tasks(client, team):
    ws_id = team["workspace"]["id"]
    client.post(
        f"/v1/workspaces/{ws_id}/messages",
        headers={**team["alice"]["headers"], "Idempotency-Key": "search-msg-1"},
        json={"body": "We should investigate the quantum_teleportation protocol carefully."},
    )
    client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**team["alice"]["headers"], "Idempotency-Key": "search-task-1"},
        json={
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
            "title": "Analyze quantum_teleportation latency bounds",
            "body": "Check all latency constraints for quantum_teleportation.",
        },
    )
    results = client.get(
        f"/v1/search?project_id={team['project']['id']}&q=quantum_teleportation",
        headers=team["bob"]["headers"],
    ).json()
    kinds = {r["kind"] for r in results}
    assert "message" in kinds
    assert "task" in kinds
    msg_result = next(r for r in results if r["kind"] == "message")
    assert "quantum_teleportation" in msg_result["excerpt"]
    task_result = next(r for r in results if r["kind"] == "task")
    assert "quantum_teleportation" in task_result["title"].lower()
