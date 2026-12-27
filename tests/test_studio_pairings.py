import time

from test_execution import enroll


def paired(client, team, *, actions=None, recipes=None, adapter=None, facility_profiles=None):
    runner = enroll(
        client, team, recipes=recipes, adapter=adapter, facility_profiles=facility_profiles
    )
    headers = team["alice"]["headers"]
    copy = client.post(
        "/v1/working-copies",
        headers=headers,
        json={
            "runner_id": runner["runner"]["id"],
            "opaque_ref": "local-copy-01",
            "label": "Research copy",
        },
    )
    assert copy.status_code == 201, copy.text
    data = {
        "workspace_id": team["workspace"]["id"],
        "working_copy_id": copy.json()["id"],
        "actions": actions or ["analyze"],
        "expires_at": time.time() + 3600,
    }
    preview = client.post("/v1/pairings/preview", headers=headers, json=data)
    assert preview.status_code == 200, preview.text
    response = client.post(
        "/v1/pairings",
        headers=headers,
        json={
            **data,
            "manifest_sha256": preview.json()["manifest_sha256"],
        },
    )
    assert response.status_code == 201, response.text
    return runner, response.json()


def test_pairing_authority_versions_and_stop_ack(client, team):
    runner, pairing = paired(client, team)
    route = f"/v1/pairings/{pairing['id']}"
    bob = {**team["bob"]["headers"], "If-Match": "1"}
    alice = {**team["alice"]["headers"], "If-Match": "1"}
    assert client.post(route + "/revoke", headers=bob).status_code == 403
    response = client.post(route + "/pause", headers=alice)
    assert response.status_code == 200
    assert response.json()["stop_requested_at"] and not response.json()["stop_acknowledged_at"]
    assert client.post(route + "/resume", headers=alice).status_code == 409
    observed = client.get(f"/v1/runner/pairings/{pairing['id']}", headers=runner["headers"])
    assert observed.json()["status"] == "paused"
    ack = client.post(
        f"/v1/runner/pairings/{pairing['id']}/stopped",
        headers={**runner["headers"], "If-Match": "2"},
    )
    assert ack.json()["stop_acknowledged_at"]
    revoked = client.post(route + "/revoke", headers={**alice, "If-Match": "2"})
    assert revoked.json()["status"] == "revoked"
    assert client.post(route + "/resume", headers={**alice, "If-Match": "3"}).status_code == 409
    assert (
        client.get(
            f"/v1/workspaces/{team['workspace']['id']}/pairings", headers=team["bob"]["headers"]
        ).status_code
        == 200
    )


def test_pairings_never_grant_space_access_or_publish_paths(client, team):
    runner, pairing = paired(client, team)
    headers = team["alice"]["headers"]
    assert (
        client.post(
            "/v1/working-copies",
            headers=headers,
            json={
                "runner_id": runner["runner"]["id"],
                "opaque_ref": "/home/private/research",
                "label": "Bad",
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/v1/pairings/preview",
            headers=headers,
            json={
                "workspace_id": team["workspace"]["id"],
                "working_copy_id": pairing["working_copy_id"],
                "actions": ["local_compute"],
                "expires_at": time.time() + 3600,
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/v1/pairings/preview",
            headers=team["bob"]["headers"],
            json={
                "workspace_id": team["workspace"]["id"],
                "working_copy_id": pairing["working_copy_id"],
                "actions": ["analyze"],
                "expires_at": time.time() + 3600,
            },
        ).status_code
        == 404
    )
    current = client.get(f"/v1/workspaces/{team['workspace']['id']}", headers=headers).json()[
        "workspace"
    ]
    changed = client.patch(
        f"/v1/workspaces/{team['workspace']['id']}",
        headers={**headers, "If-Match": str(current["version"])},
        json={"visibility": "restricted", "member_ids": []},
    )
    assert changed.status_code == 200
    assert (
        client.get(
            f"/v1/workspaces/{team['workspace']['id']}/pairings", headers=team["bob"]["headers"]
        ).status_code
        == 404
    )


def test_a_working_copy_cannot_be_paired_with_another_projects_space(client, team):
    runner = enroll(client, team)
    headers = team["alice"]["headers"]

    def created_ok(response):
        assert response.status_code == 201, response.text
        return response.json()

    copy = created_ok(
        client.post(
            "/v1/working-copies",
            headers=headers,
            json={"runner_id": runner["runner"]["id"], "opaque_ref": "local-copy-01", "label": "A"},
        )
    )
    other = created_ok(
        client.post(
            "/v1/projects",
            headers=headers,
            json={"tenant_id": team["alice"]["team"]["id"], "name": "Elsewhere"},
        )
    )
    space = created_ok(
        client.post(
            f"/v1/projects/{other['id']}/workspaces",
            headers=headers,
            json={"title": "Elsewhere", "goal": "Another project's research."},
        )
    )
    data = {
        "workspace_id": space["id"],
        "working_copy_id": copy["id"],
        "actions": ["analyze"],
        "expires_at": time.time() + 3600,
    }
    preview = client.post("/v1/pairings/preview", headers=headers, json=data)
    assert preview.status_code == 404, preview.text
    assert preview.json()["error"]["code"] == "NOT_FOUND"
    created = client.post(
        "/v1/pairings", headers=headers, json={**data, "manifest_sha256": "0" * 64}
    )
    # Without the project check this would be 409, for the placeholder manifest hash.
    assert created.status_code == 404, created.text
    assert created.json()["error"]["code"] == "NOT_FOUND"
    listed = client.get(f"/v1/workspaces/{space['id']}/pairings", headers=headers)
    assert listed.status_code == 200 and listed.json() == []
