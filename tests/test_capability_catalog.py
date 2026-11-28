from test_execution import enroll


def test_catalog_is_project_scoped_and_external_descriptors_are_immutable(client, team):
    route = f"/v1/projects/{team['project']['id']}/capabilities"
    data = {
        "key": "notebook",
        "title": "Team notebook",
        "category": "notebook",
        "provider": "Reviewed notebook service",
        "description": "External application, with its own login.",
        "launch_url": "https://notebook.example.org/lab",
    }
    assert client.post(route, headers=team["bob"]["headers"], json=data).status_code == 403
    created = client.post(route, headers=team["alice"]["headers"], json=data)
    assert created.status_code == 201, created.text
    original = created.json()
    assert (
        client.post(route, headers=team["alice"]["headers"], json=data).json()["id"]
        == original["id"]
    )
    updated = client.post(
        route,
        headers=team["alice"]["headers"],
        json={**data, "enabled": False, "previous_id": original["id"]},
    )
    assert updated.status_code == 201 and updated.json()["version"] == 2
    assert (
        client.post(
            route,
            headers=team["alice"]["headers"],
            json={**data, "title": "Stale", "previous_id": original["id"]},
        ).status_code
        == 409
    )
    assert client.get(f"/v1/capabilities/{original['id']}", headers=team["bob"]["headers"]).json()[
        "enabled"
    ]
    catalog = client.get(route, headers=team["bob"]["headers"]).json()
    assert (
        next(c for c in catalog["capabilities"] if c["key"] == "notebook")["availability"]
        == "disabled"
    )
    client.delete(
        f"/v1/projects/{team['project']['id']}/members/{team['bob']['user']['id']}",
        headers=team["alice"]["headers"],
    ).raise_for_status()
    assert client.get(route, headers=team["bob"]["headers"]).status_code == 404
    assert (
        client.get(f"/v1/capabilities/{original['id']}", headers=team["bob"]["headers"]).status_code
        == 404
    )


def test_capability_descriptors_cannot_register_commands_or_bearer_urls(client, team):
    route = f"/v1/projects/{team['project']['id']}/capabilities"
    data = {
        "key": "app",
        "title": "External app",
        "category": "application",
        "provider": "Example",
        "description": "A stable launch address.",
        "launch_url": "https://www.bohrium.com/",
    }
    for value in (
        "javascript:alert(1)",
        "https://name:password@example.org/",
        "https://example.org/?token=value",
        "file:///private/project",
        "http://example.org/",
    ):
        assert (
            client.post(
                route, headers=team["alice"]["headers"], json={**data, "launch_url": value}
            ).status_code
            == 422
        )
    assert (
        client.post(
            route, headers=team["alice"]["headers"], json={**data, "command": "do-something"}
        ).status_code
        == 422
    )
    before = client.get(
        f"/v1/workspaces/{team['workspace']['id']}/research/runs", headers=team["alice"]["headers"]
    ).json()
    result = client.post(route, headers=team["alice"]["headers"], json=data)
    assert result.status_code == 201
    assert result.json()["verification"].startswith("owner_registered")
    assert (
        client.get(
            f"/v1/workspaces/{team['workspace']['id']}/research/runs",
            headers=team["alice"]["headers"],
        ).json()
        == before
    )


def test_declared_endpoint_availability_is_not_execution_authority(client, team):
    route = f"/v1/projects/{team['project']['id']}/capabilities"
    before = client.get(route, headers=team["bob"]["headers"]).json()["capabilities"]
    assert (
        next(c for c in before if c["key"] == "numerical-runner")["availability"]
        == "connection_required"
    )
    enroll(client, team, adapter="science")
    after = client.get(route, headers=team["bob"]["headers"]).json()["capabilities"]
    item = next(c for c in after if c["key"] == "numerical-runner")
    assert item["availability"] == "configured" and item["execution"] == "campaign_request"
    assert item["online_endpoints"] == 1
