import json

import pytest
from fastapi.testclient import TestClient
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
    finally:
        restored.close()
