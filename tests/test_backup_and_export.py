import json

import pytest
from fastapi.testclient import TestClient
from test_fleet import complete, create_fleet, root
from typer.testing import CliRunner

from markov.cli import app as cli
from markov.db import Database
from markov.main import create_app
from markov.models import Message


def test_complete_export_includes_history_beyond_ui_page(client, team, database):
    workspace = team["workspace"]
    with database.session(write=True) as db:
        db.add_all(
            [
                Message(
                    tenant_id=workspace["tenant_id"],
                    project_id=workspace["project_id"],
                    workspace_id=workspace["id"],
                    actor_kind="human",
                    actor_id=team["alice"]["user"]["id"],
                    on_behalf_of=team["alice"]["user"]["id"],
                    body=f"Historical message {index}",
                )
                for index in range(305)
            ]
        )
    state = client.get(f"/v1/workspaces/{workspace['id']}", headers=team["alice"]["headers"]).json()
    assert len(state["messages"]) == 300
    exported = client.get(
        f"/v1/workspaces/{workspace['id']}/export", headers=team["alice"]["headers"]
    )
    assert exported.status_code == 200
    data = json.loads(exported.content)
    assert len(data["messages"]) == 305
    assert (
        data["artifact_contents"][0]["content"]
        == "# Proposal\nA lost lease requires reconciliation."
    )


def test_cli_backup_restores_accounts_checkpoints_and_private_contents(
    client, team, config, tmp_path, monkeypatch
):
    if not config.database_url.startswith("sqlite"):
        pytest.skip("The native backup command is for SQLite; PostgreSQL uses pg_dump.")
    fleet = create_fleet(client, team)
    client.post(
        f"/v1/fleets/{fleet['id']}/members",
        headers=team["alice"]["headers"],
        json={"agent_id": team["agent"]["id"]},
    ).raise_for_status()
    runner, work = root(client, {**team, "fleet": fleet, "agents": [team["agent"]]})
    complete(client, runner, work, "Fleet publication preserved in backup.")
    monkeypatch.setattr("markov.cli.get_settings", lambda: config)
    result = CliRunner().invoke(cli, ["backup", "--out", str(tmp_path / "backups")])
    assert result.exit_code == 0, result.output
    backup = next((tmp_path / "backups").glob("*.sqlite3"))
    original = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
    ).json()["workspace"]
    changed = client.patch(
        f"/v1/workspaces/{original['id']}",
        headers={**team["alice"]["headers"], "If-Match": str(original["version"])},
        json={"goal": "A post-backup modification"},
    )
    assert changed.status_code == 200
    client.delete(
        f"/v1/fleets/{fleet['id']}/members/{team['agent']['id']}", headers=team["alice"]["headers"]
    ).raise_for_status()
    restored = Database(f"sqlite:///{backup}")
    try:
        with TestClient(create_app(config, restored, migrate=False)) as reader:
            assert (
                reader.get("/v1/me", headers=team["alice"]["headers"]).json()["user"]["id"]
                == team["alice"]["user"]["id"]
            )
            snapshot = reader.get(
                f"/v1/workspaces/{original['id']}", headers=team["alice"]["headers"]
            ).json()
            assert snapshot["workspace"]["goal"] == original["goal"]
            assert (
                snapshot["checkpoints"][0]["manifest_sha256"]
                == team["checkpoint"]["manifest_sha256"]
            )
            artifact = reader.get(
                f"/v1/artifacts/{team['checkpoint']['artifacts'][0]['id']}",
                headers=team["alice"]["headers"],
            ).json()
            assert artifact["content"] == "# Proposal\nA lost lease requires reconciliation."
            restored_fleet = reader.get(
                f"/v1/fleets/{fleet['id']}", headers=team["alice"]["headers"]
            ).json()
            assert restored_fleet["member_count"] == 1
            assert restored_fleet["members"][0]["id"] == team["agent"]["id"]
            pool = reader.get(
                f"/v1/fleets/{fleet['id']}/context-pool?workspace_id={original['id']}&checkpoint_id={team['checkpoint']['id']}",
                headers=team["alice"]["headers"],
            ).json()
            assert pool["artifacts"][0]["content"] == "Fleet publication preserved in backup."
            frozen = reader.get(
                f"/v1/tasks/{work['task']['id']}", headers=team["alice"]["headers"]
            ).json()["manifest"]
            assert frozen == work["context"]["manifest"]
    finally:
        restored.close()
