import pytest
from conftest import register


def test_csrf_origin_session_revocation_and_validation_privacy(client):
    person = register(client, "alice")
    assert (
        client.post("/v1/auth/tokens", headers={"X-Markov-Client": ""}, json={}).status_code == 403
    )
    assert (
        client.post(
            "/v1/auth/tokens", headers={"Origin": "https://attacker.invalid"}, json={}
        ).status_code
        == 403
    )
    invalid = client.post(
        "/v1/auth/register", json={"email": "invalid", "password": "SENSITIVE_VALUE"}
    )
    assert invalid.status_code == 422 and "SENSITIVE_VALUE" not in invalid.text
    assert client.post("/v1/auth/logout").status_code == 200
    assert client.get("/v1/me").status_code == 401
    assert client.get("/v1/me", headers=person["headers"]).status_code == 200
    assert client.post("/v1/auth/logout", headers=person["headers"]).status_code == 200
    assert client.get("/v1/me", headers=person["headers"]).status_code == 401


def test_member_removal_revokes_reads_search_inbox_and_tasks(client, team):
    ws_id = team["workspace"]["id"]
    client.post(
        f"/v1/workspaces/{ws_id}/messages",
        headers={**team["alice"]["headers"], "Idempotency-Key": "notify-bob-before-removal"},
        json={"body": "@bob please look at this."},
    )
    assert len(client.get("/v1/inbox", headers=team["bob"]["headers"]).json()) == 1
    removed = client.delete(
        f"/v1/projects/{team['project']['id']}/members/{team['bob']['user']['id']}",
        headers=team["alice"]["headers"],
    )
    assert removed.status_code == 200
    assert client.get("/v1/inbox", headers=team["bob"]["headers"]).json() == []
    assert client.get(f"/v1/workspaces/{ws_id}", headers=team["bob"]["headers"]).status_code == 404
    assert (
        client.get(
            f"/v1/artifacts/{team['checkpoint']['artifacts'][0]['id']}/download",
            headers=team["bob"]["headers"],
        ).status_code
        == 404
    )


def test_used_invitation_cannot_restore_a_removed_membership(client, team):
    invitation = client.post(
        f"/v1/projects/{team['project']['id']}/invitations",
        headers=team["alice"]["headers"],
        json={},
    ).json()["token"]
    accepted = client.post(
        "/v1/invitations/accept", headers=team["bob"]["headers"], json={"token": invitation}
    )
    assert accepted.status_code == 200
    removed = client.delete(
        f"/v1/projects/{team['project']['id']}/members/{team['bob']['user']['id']}",
        headers=team["alice"]["headers"],
    )
    assert removed.status_code == 200
    replayed = client.post(
        "/v1/invitations/accept", headers=team["bob"]["headers"], json={"token": invitation}
    )
    assert replayed.status_code == 404
    assert client.get("/v1/projects", headers=team["bob"]["headers"]).json() == []
    assert (
        client.get(
            f"/v1/search?project_id={team['project']['id']}&q=Proposal",
            headers=team["bob"]["headers"],
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    "path",
    [
        "../secret",
        "/absolute",
        "C:\\secret",
        ".env",
        ".git/config",
        "safe/../../escape",
        ".ssh/id_rsa",
        "foo\x00bar",
    ],
)
def test_unsafe_snapshot_paths_are_rejected(client, team, path):
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/checkpoint-drafts",
        headers=team["alice"]["headers"],
        json={
            "title": "Unsafe",
            "summary": "A selected source",
            "files": [{"path": path, "content": "data"}],
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "UNSAFE_PATH"


def test_binary_and_size_limits_and_secret_review(client, team, config):
    url = f"/v1/workspaces/{team['workspace']['id']}/checkpoint-drafts"
    data = {
        "title": "Snapshot",
        "summary": "Sources",
        "files": [{"path": "a.txt", "content": "hello\x00world"}],
    }
    assert client.post(url, headers=team["alice"]["headers"], json=data).status_code == 422
    data["files"][0]["content"] = "x" * (config.max_file_bytes + 1)
    assert client.post(url, headers=team["alice"]["headers"], json=data).status_code == 413
    data["files"][0]["content"] = "-----BEGIN PRIVATE KEY-----\nfixture, not a real credential"
    preview = client.post(url, headers=team["alice"]["headers"], json=data).json()
    assert preview["warnings"]
    published = client.post(
        f"/v1/checkpoint-drafts/{preview['draft']['id']}/publish",
        headers=team["alice"]["headers"],
        json={"manifest_sha256": preview["draft"]["manifest_sha256"]},
    )
    assert published.status_code == 422


def test_device_authorization_is_one_use_and_owner_approved(client, database):
    from sqlalchemy import select

    from markov.models import DeviceCode
    from markov.security import sha256

    person = register(client, "alice")
    started = client.post("/v1/auth/device/start", json={"name": "Headless test"}).json()
    assert "token" not in started
    pending = client.post(
        "/v1/auth/device/token", json={"device_code": started["device_code"]}
    ).json()
    assert pending["status"] == "authorization_pending"
    approved = client.post(
        "/v1/auth/device/approve",
        headers=person["headers"],
        json={"user_code": started["user_code"]},
    )
    assert approved.status_code == 200
    with database.session(write=True) as db:
        device = db.scalar(
            select(DeviceCode).where(DeviceCode.device_hash == sha256(started["device_code"]))
        )
        device.last_poll = 0
    token = client.post(
        "/v1/auth/device/token", json={"device_code": started["device_code"]}
    ).json()["token"]
    assert (
        client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()["user"]["id"]
        == person["user"]["id"]
    )
    assert (
        client.post(
            "/v1/auth/device/token", json={"device_code": started["device_code"]}
        ).status_code
        == 400
    )
