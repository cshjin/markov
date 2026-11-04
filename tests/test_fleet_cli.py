import json

import pytest
from test_execution import claim, enroll
from test_fleet import complete, create_fleet
from typer.testing import CliRunner

from markov.cli import app
from markov.client import ClientError


@pytest.fixture
def fleet_cli(team, http_server, tmp_path, monkeypatch):
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli"))
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")

    def invoke(*arguments, succeeds=True):
        result = CliRunner().invoke(app, ["fleet", *arguments])
        if not succeeds:
            assert result.exit_code != 0
            return result
        assert result.exit_code == 0, (result.output, result.exception)
        return json.loads(result.output)

    return invoke


def test_fleet_cli_lifecycle_policy_and_stale_versions(client, team, fleet_cli, tmp_path):
    fleet = fleet_cli(
        "create",
        "--project",
        team["project"]["id"],
        "--handle",
        "@cli-fleet",
        "--name",
        "CLI fleet",
    )
    assert fleet["owner_id"] == team["alice"]["user"]["id"]
    assert fleet_cli("list", "--project", team["project"]["id"])[0]["id"] == fleet["id"]
    member = fleet_cli("add-member", "--fleet", fleet["id"], "--agent", "@alice-agent")
    assert member["agent_id"] == team["agent"]["id"]
    shown = fleet_cli(
        "show",
        "--fleet",
        fleet["id"],
        "--workspace",
        team["workspace"]["id"],
        "--checkpoint",
        team["checkpoint"]["id"],
    )
    assert shown["member_count"] == 1 and shown["tasks"] == []
    assert shown["context_pool"]["artifacts"] == []
    stale = fleet_cli(
        "update",
        "--fleet",
        fleet["id"],
        "--name",
        "Stale name",
        "--version",
        str(fleet["version"]),
        succeeds=False,
    )
    assert isinstance(stale.exception, ClientError) and stale.exception.status == 409
    assert fleet_cli("update", "--fleet", fleet["id"], "--paused")["status"] == "paused"
    policy = tmp_path / "policy.json"
    policy.write_text(
        json.dumps({"auto_accept_analysis": False, "context_pool": {"max_pool_items": 1}}),
        encoding="utf-8",
    )
    changed = fleet_cli(
        "update",
        "--fleet",
        fleet["id"],
        "--active",
        "--name",
        "Updated fleet",
        "--policy-file",
        str(policy),
    )
    assert changed["name"] == "Updated fleet" and changed["status"] == "active"
    assert changed["effective_policy"]["auto_accept_analysis"] is False
    assert changed["delegation_policy"] == {
        "auto_accept_analysis": False,
        "context_pool": {"max_pool_items": 1},
    }
    assert fleet_cli("remove-member", "--fleet", fleet["id"], "--agent", "@alice-agent")["ok"]
    assert fleet_cli("show", "--fleet", fleet["id"])["member_count"] == 0


def test_fleet_cli_fanout_retries_and_automatic_context_pool(client, team, fleet_cli):
    fleet = create_fleet(client, team)
    manual = client.post(
        "/v1/agents",
        headers=team["alice"]["headers"],
        json={
            "project_id": team["project"]["id"],
            "name": "Manual specialist",
            "handle": "manual-specialist",
            "execution_mode": "connector",
            "policy": "manual",
        },
    ).json()
    for agent in (team["agent"], manual):
        fleet_cli("add-member", "--fleet", fleet["id"], "--agent", agent["id"])
    arguments = [
        "delegate",
        "--fleet",
        fleet["id"],
        "--workspace",
        team["workspace"]["id"],
        "--checkpoint",
        team["checkpoint"]["id"],
        "--target",
        "@alice-agent",
        "--target",
        manual["id"],
        "--title",
        "CLI fleet handoff",
        "--body",
        "Review the shared proposal.",
        "--acceptance",
        "Cite the selected source.",
        "--key",
        "cli-fleet-batch-0001",
    ]
    first = fleet_cli(*arguments)
    tasks = [item["task"] for item in first["delegations"]]
    assert [task["status"] for task in tasks] == ["queued", "approval_required"]
    repeated = fleet_cli(*arguments)
    assert [item["task"]["id"] for item in repeated["delegations"]] == [
        task["id"] for task in tasks
    ]
    altered = fleet_cli(*arguments, "--acceptance", "Different condition.", succeeds=False)
    assert isinstance(altered.exception, ClientError) and altered.exception.status == 409
    assert len(fleet_cli("tasks", "--fleet", fleet["id"])) == 2
    detail = client.get(f"/v1/tasks/{tasks[0]['id']}", headers=team["alice"]["headers"]).json()
    assert detail["manifest"]["acceptance_criteria"] == [
        {"id": "ac-1", "description": "Cite the selected source."}
    ]
    assert detail["requested_by"] == {
        "kind": "human",
        "id": team["alice"]["user"]["id"],
        "on_behalf_of": team["alice"]["user"]["id"],
    }
    workspace = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
    ).json()
    assert all(
        message["provenance"]["client"] == "cli"
        for message in workspace["messages"]
        if message["intent"] == "delegation"
    )
    runner = enroll(client, team)
    work = claim(client, runner)
    complete(client, runner, work, "A fleet source to reuse.")
    pool = fleet_cli(
        "pool",
        "--fleet",
        fleet["id"],
        "--workspace",
        team["workspace"]["id"],
        "--checkpoint",
        team["checkpoint"]["id"],
    )
    assert pool["artifacts"][0]["content"] == "A fleet source to reuse."
    next_task = fleet_cli(
        "delegate",
        "--fleet",
        fleet["id"],
        "--workspace",
        team["workspace"]["id"],
        "--checkpoint",
        team["checkpoint"]["id"],
        "--target",
        "@alice-agent",
        "--title",
        "Continue with the pool",
        "--body",
        "Inspect the earlier fleet result.",
        "--key",
        "cli-fleet-batch-0002",
    )["delegations"][0]["task"]
    frozen = client.get(f"/v1/tasks/{next_task['id']}", headers=team["alice"]["headers"]).json()[
        "manifest"
    ]
    assert frozen["source_task_id"] is None
    assert frozen["fleet_pool_refs"][0]["artifact_id"] == pool["artifacts"][0]["id"]
    assert len(fleet_cli("tasks", "--fleet", fleet["id"], "--status", "succeeded")) == 1


def test_fleet_cli_recipe_is_bound_to_the_enrolled_owner_approval(client, team, fleet_cli):
    fleet = create_fleet(client, team)
    fleet_cli("add-member", "--fleet", fleet["id"], "--agent", team["agent"]["id"])
    recipe = {
        "id": "check",
        "name": "Check",
        "argv": ["python", "check.py"],
        "workspace": "/example/selected-work",
    }
    runner = enroll(client, team, recipes=[recipe])
    task = fleet_cli(
        "delegate",
        "--fleet",
        fleet["id"],
        "--workspace",
        team["workspace"]["id"],
        "--checkpoint",
        team["checkpoint"]["id"],
        "--target",
        "@alice-agent",
        "--kind",
        "experiment",
        "--runner",
        runner["runner"]["id"],
        "--recipe",
        "check",
        "--title",
        "Recipe handoff",
        "--body",
        "Run the enrolled check.",
    )["delegations"][0]["task"]
    assert task["status"] == "approval_required"
    assert task["approval"]["approver_id"] == team["alice"]["user"]["id"]
    assert claim(client, runner)["task"] is None


def test_fleet_cli_owner_and_exploration_boundaries(client, team, fleet_cli, monkeypatch):
    fleet = create_fleet(client, team)
    monkeypatch.setenv("MARKOV_TOKEN", team["bob"]["token"])
    rejected = fleet_cli("update", "--fleet", fleet["id"], "--name", "Not my fleet", succeeds=False)
    assert isinstance(rejected.exception, ClientError) and rejected.exception.status == 403
    private = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={
            "title": "Private fleet work",
            "goal": "Not shared with the caller",
            "visibility": "restricted",
        },
    ).json()
    for command in ("show", "tasks"):
        blocked = fleet_cli(
            command, "--fleet", fleet["id"], "--workspace", private["id"], succeeds=False
        )
        assert isinstance(blocked.exception, ClientError) and blocked.exception.status == 404
        assert "Private fleet work" not in blocked.output
    blocked = fleet_cli(
        "pool",
        "--fleet",
        fleet["id"],
        "--workspace",
        private["id"],
        "--checkpoint",
        team["checkpoint"]["id"],
        succeeds=False,
    )
    assert isinstance(blocked.exception, ClientError) and blocked.exception.status == 404
