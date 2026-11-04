import copy
import time

from conftest import register
from sqlalchemy import event, func, select
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload
from test_fleet import checkpoint, create_fleet, patch_workspace, submit

from markov.models import Agent, Approval, Attempt, Event, Runner
from markov.tasks import expire_leases


def detail(client, team, task):
    response = client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"])
    assert response.status_code == 200, response.text
    return response.json()


def test_readiness_is_read_only_and_tracks_runner_reconnection(client, team, database, config):
    task = create_request(client, team).json()["task"]
    before = detail(client, team, task)
    assert before["readiness"]["code"] == "no_runner"
    assert before["readiness"]["checked_at"] >= task["created_at"]
    with database.session() as db:
        event_count = db.scalar(select(func.count()).select_from(Event))
    for _ in range(3):
        observed = detail(client, team, task)
        assert observed["version"] == task["version"]
        assert observed["status"] == "queued" and observed["attempts"] == []
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(Event)) == event_count
    runner = enroll(client, team)
    assert detail(client, team, task)["readiness"]["code"] == "ready"
    with database.session(write=True) as db:
        db.get(Runner, runner["runner"]["id"]).last_seen = (
            time.time() - config.runner_offline_seconds - 1
        )
    offline = detail(client, team, task)
    assert offline["readiness"]["code"] == "runner_offline"
    assert offline["manifest"] == before["manifest"]
    client.post(
        f"/v1/runners/{runner['runner']['id']}/heartbeat", headers=runner["headers"]
    ).raise_for_status()
    assert detail(client, team, task)["readiness"]["code"] == "ready"
    assert claim(client, runner)["task"]["id"] == task["id"]
    assert detail(client, team, task)["readiness"]["code"] == "running"


def test_paused_and_revoked_runners_have_actionable_diagnostics(client, team):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    client.patch(
        f"/v1/agents/{team['agent']['id']}", headers=team["alice"]["headers"], json={"paused": True}
    ).raise_for_status()
    assert detail(client, team, task)["readiness"]["code"] == "agent_paused"
    assert (
        client.post(
            f"/v1/runners/{runner['runner']['id']}/claim", headers=runner["headers"]
        ).status_code
        == 409
    )
    client.patch(
        f"/v1/agents/{team['agent']['id']}",
        headers=team["alice"]["headers"],
        json={"paused": False},
    ).raise_for_status()
    client.post(
        f"/v1/runners/{runner['runner']['id']}/revoke", headers=team["alice"]["headers"]
    ).raise_for_status()
    assert detail(client, team, task)["readiness"]["code"] == "runner_unavailable"
    replacement = enroll(client, team, name="Replacement")
    assert detail(client, team, task)["readiness"]["code"] == "ready"
    assert claim(client, replacement)["task"]["id"] == task["id"]


def test_diagnostics_follow_current_audience_and_archive_policy(client, team):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    outsider = register(client, "outsider")
    assert client.get(f"/v1/tasks/{task['id']}", headers=outsider["headers"]).status_code == 404
    assert client.get(f"/v1/tasks/{task['id']}", headers=runner["headers"]).status_code == 403
    patch_workspace(client, team, status="archived")
    assert detail(client, team, task)["readiness"]["code"] == "workspace_archived"
    assert claim(client, runner)["task"] is None
    patch_workspace(client, team, status="exploring", visibility="restricted", member_ids=[])
    assert client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"]).status_code == 404
    owner = {**team, "bob": team["alice"]}
    assert detail(client, owner, task)["readiness"]["code"] == "requester_access_removed"
    assert claim(client, runner)["task"] is None
    patch_workspace(client, team, member_ids=[team["bob"]["user"]["id"]])
    assert detail(client, team, task)["readiness"]["code"] == "ready"
    assert claim(client, runner)["task"]["id"] == task["id"]


def test_busy_diagnostics_do_not_disclose_a_hidden_exploration(client, team):
    private = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={
            "title": "Unshared acquisition plan",
            "goal": "Hidden work",
            "visibility": "restricted",
        },
    ).json()
    cp = checkpoint(client, team, private["id"])
    secret_team = {**team, "workspace": private, "checkpoint": cp, "bob": team["alice"]}
    secret = create_request(client, secret_team).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    assert work["task"]["id"] == secret["id"]
    public = create_request(client, team).json()["task"]
    response = client.get(f"/v1/tasks/{public['id']}", headers=team["bob"]["headers"])
    assert response.json()["readiness"]["code"] == "agent_busy"
    for hidden in (private["title"], private["id"], secret["id"], cp["id"]):
        assert hidden not in response.text
    assert claim(client, runner)["task"] is None
    payload = result_payload(work)
    client.post(
        f"/v1/tasks/{secret['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=payload,
    ).raise_for_status()
    assert detail(client, team, public)["readiness"]["code"] == "ready"
    assert claim(client, runner)["task"]["id"] == public["id"]


def test_fleet_pause_membership_and_tightened_approval_are_explained(client, team):
    fleet = create_fleet(client, team)
    client.post(
        f"/v1/fleets/{fleet['id']}/members",
        headers=team["alice"]["headers"],
        json={"agent_id": team["agent"]["id"]},
    ).raise_for_status()
    squad = {**team, "fleet": fleet, "agents": [team["agent"]]}
    task = submit(client, squad).json()["delegations"][0]["task"]
    runner = enroll(client, team)

    def change(**values):
        current = client.get(f"/v1/fleets/{fleet['id']}", headers=team["alice"]["headers"]).json()
        client.patch(
            f"/v1/fleets/{fleet['id']}",
            headers={**team["alice"]["headers"], "If-Match": str(current["version"])},
            json=values,
        ).raise_for_status()

    change(status="paused")
    assert detail(client, team, task)["readiness"]["code"] == "fleet_paused"
    assert claim(client, runner)["task"] is None
    change(status="active")
    client.delete(
        f"/v1/fleets/{fleet['id']}/members/{team['agent']['id']}", headers=team["alice"]["headers"]
    ).raise_for_status()
    assert detail(client, team, task)["readiness"]["code"] == "fleet_membership_changed"
    assert claim(client, runner)["task"] is None
    client.post(
        f"/v1/fleets/{fleet['id']}/members",
        headers=team["alice"]["headers"],
        json={"agent_id": team["agent"]["id"]},
    ).raise_for_status()
    change(delegation_policy={"auto_accept_analysis": False})
    pending = detail(client, team, task)
    assert pending["readiness"]["code"] == "approval_required" and pending["approval"] is None
    assert pending["status"] == "queued"
    assert claim(client, runner)["task"] is None
    pending = detail(client, team, task)
    assert pending["status"] == "approval_required"
    client.post(
        f"/v1/approvals/{pending['approval']['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"approved": True, "manifest_sha256": pending["manifest_sha256"]},
    ).raise_for_status()
    assert claim(client, runner)["task"]["id"] == task["id"]


def test_expired_approval_diagnostic_does_not_renew_it(client, team, database):
    client.patch(
        f"/v1/agents/{team['agent']['id']}",
        headers=team["alice"]["headers"],
        json={"policy": "manual"},
    ).raise_for_status()
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    assert detail(client, team, task)["readiness"]["code"] == "approval_required"
    client.post(
        f"/v1/approvals/{task['approval']['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"approved": True, "manifest_sha256": task["manifest_sha256"]},
    ).raise_for_status()
    with database.session(write=True) as db:
        db.get(Approval, task["approval"]["id"]).expires_at = time.time() - 1
    state = detail(client, team, task)
    approval = copy.deepcopy(state["approval"])
    assert state["readiness"]["code"] == "approval_expired"
    assert detail(client, team, task)["approval"] == approval
    assert claim(client, runner)["task"] is None
    refreshed = detail(client, team, task)
    assert refreshed["approval"]["expires_at"] > approval["expires_at"]
    assert refreshed["readiness"]["code"] == "approval_required"


def test_recipe_compatibility_and_cross_agent_serialization(client, team, database):
    recipe = {
        "id": "tests",
        "name": "Tests",
        "argv": ["python", "check.py"],
        "workspace": "/example/project",
        "timeout_seconds": 30,
    }
    runner = enroll(client, team, recipes=[recipe])
    analysis = create_request(client, team).json()["task"]
    assert detail(client, team, analysis)["readiness"]["code"] == "capability_unavailable"
    assert claim(client, runner)["task"] is None
    client.post(
        f"/v1/tasks/{analysis['id']}/cancel", headers=team["bob"]["headers"]
    ).raise_for_status()
    task = create_request(
        client, team, kind="experiment", runner_id=runner["runner"]["id"], recipe_id="tests"
    ).json()["task"]
    client.post(
        f"/v1/approvals/{task['approval']['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"approved": True, "manifest_sha256": task["manifest_sha256"]},
    ).raise_for_status()
    with database.session(write=True) as db:
        endpoint = db.get(Runner, runner["runner"]["id"])
        original = copy.deepcopy(endpoint.recipes)
        endpoint.recipes = [{**original[0], "argv": ["python", "changed.py"]}]
    assert detail(client, team, task)["readiness"]["code"] == "capability_unavailable"
    assert claim(client, runner)["task"] is None
    with database.session(write=True) as db:
        db.get(Runner, runner["runner"]["id"]).recipes = original
    assert detail(client, team, task)["readiness"]["code"] == "ready"
    work = claim(client, runner)
    assert work["task"]["id"] == task["id"]
    other = client.post(
        "/v1/agents",
        headers=team["alice"]["headers"],
        json={
            "project_id": team["project"]["id"],
            "name": "Other",
            "handle": "other-agent",
            "execution_mode": "connector",
        },
    ).json()
    second_team = {**team, "agent": other}
    second_runner = enroll(client, second_team, recipes=[recipe])
    second = create_request(
        client,
        second_team,
        kind="experiment",
        runner_id=second_runner["runner"]["id"],
        recipe_id="tests",
    ).json()["task"]
    client.post(
        f"/v1/approvals/{second['approval']['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"approved": True, "manifest_sha256": second["manifest_sha256"]},
    ).raise_for_status()
    assert detail(client, team, second)["readiness"]["code"] == "execution_busy"
    assert claim(client, second_runner)["task"] is None


def test_expired_running_lease_is_observed_without_accepting_late_results(client, team, database):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    with database.session(write=True) as db:
        db.get(Attempt, work["attempt"]["id"]).expires_at = time.time() - 1
    observed = detail(client, team, task)
    assert observed["readiness"]["code"] == "outcome_uncertain"
    assert observed["status"] == "running"
    rejected = client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    )
    assert rejected.status_code == 409
    with database.session(write=True) as db:
        assert expire_leases(db) == 1
    assert detail(client, team, task)["status"] == "reconciling"
    assert claim(client, runner)["task"] is None


def test_peer_unavailability_is_not_reported_as_ready(client, team, database):
    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"
    peer = client.post(
        "/v1/agents",
        headers=team["alice"]["headers"],
        json={
            "project_id": team["project"]["id"],
            "name": "Peer",
            "handle": "peer-agent",
            "execution_mode": "hosted",
        },
    ).json()
    task = create_request(client, team, peer_agent_id=peer["id"]).json()["task"]
    assert "hosted worker" in detail(client, team, task)["readiness"]["next_action"]
    client.patch(
        f"/v1/agents/{peer['id']}", headers=team["alice"]["headers"], json={"paused": True}
    ).raise_for_status()
    assert detail(client, team, task)["readiness"]["code"] == "peer_unavailable"
    # A real eligible hosted claim rechecks the same peer policy.
    runner = enroll(client, team)
    with database.session(write=True) as db:
        db.get(Runner, runner["runner"]["id"]).adapter = "hosted"
    assert claim(client, runner)["task"] is None


def test_readiness_has_a_scoped_query_budget_and_is_detail_only(client, team, database):
    task = create_request(client, team).json()["task"]
    enroll(client, team)
    statements = []

    def capture(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(database.engine, "before_cursor_execute", capture)
    try:
        assert detail(client, team, task)["readiness"]["code"] == "ready"
    finally:
        event.remove(database.engine, "before_cursor_execute", capture)
    reads = [
        statement for statement in statements if statement.lstrip().upper().startswith("SELECT")
    ]
    assert len(reads) <= 24, reads
    for statement in reads:
        assert "WHERE" in statement.upper(), statement
    workspace = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"]
    ).json()
    assert all("readiness" not in item for item in workspace["tasks"])
