import uuid

from conftest import register


def create_agents(client, alice, project_id, count=2):
    agents = []
    for i in range(count):
        resp = client.post(
            "/v1/agents",
            headers=alice["headers"],
            json={"project_id": project_id, "name": f"Agent {i}", "handle": f"fleet-agent-{i}-{uuid.uuid4().hex[:4]}"},
        )
        assert resp.status_code == 201, resp.text
        agents.append(resp.json())
    return agents


def enroll(client, team, agent_id, recipes=None, name="Runner"):
    resp = client.post(f"/v1/agents/{agent_id}/enrollments", headers=team["alice"]["headers"])
    assert resp.status_code == 201, resp.text
    token = resp.json()["enrollment_token"]
    enrolled = client.post(
        "/v1/runners/enroll",
        json={"enrollment_token": token, "name": name, "platform": "Linux test", "adapter": "recipes" if recipes else "openai", "recipes": recipes or []},
    )
    assert enrolled.status_code == 201, enrolled.text
    data = enrolled.json()
    return {**data, "headers": {"Authorization": f"Bearer {data['token']}"}}


def test_fleet_crud_and_policy(team, client):
    project_id = team["project"]["id"]
    alice = team["alice"]
    # Create fleet
    fleet = client.post(
        "/v1/fleets",
        headers=alice["headers"],
        json={"project_id": project_id, "handle": f"my-fleet-{uuid.uuid4().hex[:6]}", "name": "My Fleet"},
    )
    assert fleet.status_code == 201, fleet.text
    fid = fleet.json()["id"]
    # List
    listed = client.get(f"/v1/fleets?project_id={project_id}", headers=alice["headers"]).json()
    assert any(f["id"] == fid for f in listed)
    # Add members
    agents = create_agents(client, alice, project_id, 2)
    for ag in agents:
        r = client.post(f"/v1/fleets/{fid}/members", headers=alice["headers"], json={"agent_id": ag["id"]})
        assert r.status_code == 201, r.text
    # Duplicate add should 409
    assert client.post(f"/v1/fleets/{fid}/members", headers=alice["headers"], json={"agent_id": agents[0]["id"]}).status_code == 409
    # Second fleet cannot reuse same agent (MVP constraint)
    second = client.post(
        "/v1/fleets",
        headers=alice["headers"],
        json={"project_id": project_id, "handle": f"other-{uuid.uuid4().hex[:6]}", "name": "Other"},
    ).json()
    assert client.post(f"/v1/fleets/{second['id']}/members", headers=alice["headers"], json={"agent_id": agents[0]["id"]}).status_code == 422
    # Remove
    assert client.delete(f"/v1/fleets/{fid}/members/{agents[0]['id']}", headers=alice["headers"]).status_code == 200
    # Patch fleet needs If-Match
    detail = client.get(f"/v1/fleets/{fid}", headers=alice["headers"]).json()
    ver = detail["version"]
    patched = client.patch(
        f"/v1/fleets/{fid}", headers={**alice["headers"], "If-Match": str(ver)}, json={"name": "Renamed Fleet"}
    )
    assert patched.status_code == 200 and patched.json()["name"] == "Renamed Fleet"


def test_fleet_delegation_and_pool(client, team):
    project_id = team["project"]["id"]
    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    fleet = client.post(
        "/v1/fleets",
        headers=alice["headers"],
        json={"project_id": project_id, "handle": f"ship-{uuid.uuid4().hex[:6]}", "name": "Ship"},
    ).json()
    fid = fleet["id"]
    agents = create_agents(client, alice, project_id, 2)
    for ag in agents:
        client.post(f"/v1/fleets/{fid}/members", headers=alice["headers"], json={"agent_id": ag["id"]}).raise_for_status()
    # Human delegation fan-out
    resp = client.post(
        f"/v1/fleets/{fid}/delegations",
        headers={**alice["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "workspace_id": ws_id,
            "checkpoint_id": cp_id,
            "items": [
                {"target_agent_id": agents[0]["id"], "kind": "analysis", "title": "Analyze A", "body": "Do analysis A"},
                {"target_agent_id": agents[1]["id"], "kind": "analysis", "title": "Analyze B", "body": "Do analysis B"},
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    delegations = resp.json()["delegations"]
    assert len(delegations) == 2
    # Fleet tasks endpoint
    tasks = client.get(f"/v1/fleets/{fid}/tasks?workspace_id={ws_id}", headers=alice["headers"]).json()
    assert len(tasks) == 2
    # Complete one task to produce artifact, then check pool
    runner = enroll(client, team, agents[0]["id"], name="Fleet runner A")
    claimed = client.post(f"/v1/runners/{runner['runner']['id']}/claim", headers=runner["headers"]).json()
    assert claimed["task"] is not None
    tid = claimed["task"]["id"]
    aid = claimed["attempt"]["id"]
    epoch = claimed["attempt"]["epoch"]
    result = client.post(
        f"/v1/tasks/{tid}/attempts/{aid}/result",
        headers=runner["headers"],
        json={
            "epoch": epoch,
            "input_manifest_sha256": claimed["context"]["manifest_sha256"],
            "result": {"summary": "Fleet result", "citations": ["proposal.md"], "unknowns": [], "evidence": {}},
        },
    )
    assert result.status_code == 200, result.text
    pool = client.get(
        f"/v1/fleets/{fid}/context-pool?workspace_id={ws_id}&checkpoint_id={cp_id}", headers=alice["headers"]
    ).json()
    assert len(pool["artifacts"]) == 1
    # Next task should auto-include pool
    resp2 = client.post(
        f"/v1/fleets/{fid}/delegations",
        headers={**alice["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "workspace_id": ws_id,
            "checkpoint_id": cp_id,
            "items": [{"target_agent_id": agents[1]["id"], "kind": "analysis", "title": "Follow-up", "body": "Use prior result"}],
        },
    )
    assert resp2.status_code == 201, resp2.text
    # The new task's manifest should contain fleet_pool_refs
    new_task = client.get(f"/v1/tasks/{resp2.json()['delegations'][0]['task']['id']}", headers=alice["headers"]).json()
    assert new_task["manifest"]["fleet_pool_refs"]


def test_agent_delegation_requires_lease_and_depth(client, team):
    project_id = team["project"]["id"]
    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    fleet = client.post(
        "/v1/fleets",
        headers=alice["headers"],
        json={"project_id": project_id, "handle": f"depth-{uuid.uuid4().hex[:6]}", "name": "Depth"},
    ).json()
    fid = fleet["id"]
    agents = create_agents(client, alice, project_id, 2)
    for ag in agents:
        client.post(f"/v1/fleets/{fid}/members", headers=alice["headers"], json={"agent_id": ag["id"]}).raise_for_status()
    # Create a fleet task for first agent
    deleg = client.post(
        f"/v1/fleets/{fid}/delegations",
        headers={**alice["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={"workspace_id": ws_id, "checkpoint_id": cp_id, "items": [{"target_agent_id": agents[0]["id"], "kind": "analysis", "title": "Root", "body": "Root body"}]},
    ).json()
    task_id = deleg["delegations"][0]["task"]["id"]
    runner = enroll(client, team, agents[0]["id"], name="Depth runner")
    claimed = client.post(f"/v1/runners/{runner['runner']['id']}/claim", headers=runner["headers"]).json()
    assert claimed["task"] is not None
    tid = claimed["task"]["id"]
    aid = claimed["attempt"]["id"]
    # Agent delegate to second agent should succeed (depth 0 -> 1)
    del1 = client.post(
        f"/v1/tasks/{tid}/attempts/{aid}/delegations",
        headers={**runner["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={"target_agent_id": agents[1]["id"], "kind": "analysis", "title": "Child", "body": "Child body"},
    )
    assert del1.status_code == 201, del1.text
    # Claiming child then trying to delegate again should hit depth limit
    runner2 = enroll(client, team, agents[1]["id"], name="Depth runner 2")
    claimed2 = client.post(f"/v1/runners/{runner2['runner']['id']}/claim", headers=runner2["headers"]).json()
    if claimed2["task"]:
        tid2 = claimed2["task"]["id"]
        aid2 = claimed2["attempt"]["id"]
        del2 = client.post(
            f"/v1/tasks/{tid2}/attempts/{aid2}/delegations",
            headers={**runner2["headers"], "Idempotency-Key": str(uuid.uuid4())},
            json={"target_agent_id": agents[0]["id"], "kind": "analysis", "title": "Grandchild", "body": "Grandchild"},
        )
        assert del2.status_code == 422
        assert "DELEGATION_DEPTH_EXCEEDED" in del2.text


def test_fleet_authz(client, team):
    outsider = register(client, "outsider2")
    project_id = team["project"]["id"]
    alice = team["alice"]
    fleet = client.post(
        "/v1/fleets",
        headers=alice["headers"],
        json={"project_id": project_id, "handle": f"sec-{uuid.uuid4().hex[:6]}", "name": "Sec Fleet"},
    )
    fid = fleet.json()["id"]
    # Outsider cannot list or get
    assert client.get(f"/v1/fleets?project_id={project_id}", headers=outsider["headers"]).status_code == 404
    assert client.get(f"/v1/fleets/{fid}", headers=outsider["headers"]).status_code == 404
    # Outsider cannot add member
    assert client.post(f"/v1/fleets/{fid}/members", headers=outsider["headers"], json={"agent_id": team["agent"]["id"]}).status_code == 404
