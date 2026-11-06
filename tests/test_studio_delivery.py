import json
import time

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, inspect, select, text
from test_studio_campaigns import campaign
from test_studio_catalog import catalog
from test_studio_figures import figure
from test_studio_runs import imported
from typer.testing import CliRunner

from markov.cli import app
from markov.db import Database
from markov.domain_plugins import plugin_for
from markov.main import create_app
from markov.migration import migration_config, upgrade_database
from markov.models import Base, ResearchPublication, RunAttempt


def test_current_acl_protects_every_research_read_and_export(client, team):
    items = catalog(client, team)
    result, _ = imported(client, team, items)
    plot = figure(client, team, items, [result["result"]["id"]])
    space = team["workspace"]["id"]
    current = client.get(f"/v1/workspaces/{space}", headers=team["alice"]["headers"]).json()[
        "workspace"
    ]
    client.patch(
        f"/v1/workspaces/{space}",
        headers={**team["alice"]["headers"], "If-Match": str(current["version"])},
        json={"visibility": "restricted", "member_ids": []},
    ).raise_for_status()
    routes = [
        f"/workspaces/{space}/research/{name}"
        for name in ("publications", "runs", "campaigns", "facility-jobs")
    ]
    routes += [
        f"/workspaces/{space}/pairings",
        f"/workspaces/{space}/export",
        f"/workspaces/{space}/events",
        f"/research/runs/{result['run']['id']}",
        f"/research/publications/{plot['id']}",
        f"/research/publications/{plot['id']}/download",
        f"/research/figures/{plot['id']}/annotations",
        f"/research/figures/{plot['id']}/export.svg",
        f"/research/figures/{plot['id']}/export.json",
        f"/artifacts/{result['result']['content']['raw_artifact_id']}/download",
    ]
    for route in routes:
        response = client.get("/v1" + route, headers=team["bob"]["headers"])
        assert response.status_code == 404, (route, response.text)
    exported = client.get(f"/v1/workspaces/{space}/export", headers=team["alice"]["headers"]).json()
    assert exported["schema_version"] == "1.1"
    assert any(p["id"] == plot["id"] for p in exported["research"]["publications"])
    assert exported["research"]["runs"][0]["attempts"][0]["result_id"] == result["result"]["id"]


def test_research_integrity_checks_reject_corruption_and_supersession(client, team, database):
    items, runner, _, plan = campaign(client, team, adapter="science", count=1)
    with database.session(write=True) as db:
        source = db.get(ResearchPublication, items["problem"]["id"])
        source.content = {**source.content, "definition": {"rate": 99, "time": 1, "initial": 1}}
    response = client.get(
        f"/v1/research/publications/{items['problem']['id']}", headers=team["bob"]["headers"]
    )
    assert (
        response.status_code == 409 and response.json()["error"]["code"] == "INPUT_INTEGRITY_ERROR"
    )
    claimed = client.post("/v1/runner/research/claim", headers=runner["headers"])
    assert claimed.json()["blocked"]["code"] == "INPUT_INTEGRITY_ERROR"
    current = client.get(
        f"/v1/research/campaigns/{plan['id']}", headers=team["alice"]["headers"]
    ).json()
    assert current["runs"][0]["attempts"] == []


def test_unknown_usage_retains_reservation_and_stops_expensive_followups(client, team):
    _, runner, _, plan = campaign(client, team, adapter="science", count=2)
    work = client.post("/v1/runner/research/claim", headers=runner["headers"]).json()
    output = plugin_for(work["package"]).execute(work["package"]).model_dump()
    output["usage"] = {"cpu_seconds": 5, "usd": None}
    response = client.post(
        f"/v1/runner/research/runs/{work['run']['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json={
            "epoch": work["attempt"]["epoch"],
            "spec_sha256": work["package"]["spec"]["sha256"],
            "output": output,
        },
    )
    assert response.status_code == 200
    current = client.get(
        f"/v1/research/campaigns/{plan['id']}", headers=team["alice"]["headers"]
    ).json()
    assert current["budgets"]["cpu_seconds"]["exceeded"]
    assert current["budgets"]["usd"]["actual"] is None
    assert client.post("/v1/runner/research/claim", headers=runner["headers"]).json()["run"] is None
    inbox = client.get("/v1/inbox", headers=team["alice"]["headers"]).json()
    assert all(
        item["resolved_at"]
        for item in inbox
        if item["kind"] == "approval" and item["refs"].get("campaign_id") == plan["id"]
    )


def test_lease_expiry_is_visible_even_without_a_worker_tick(client, team, database):
    _, runner, _, plan = campaign(client, team, adapter="science", count=1)
    work = client.post("/v1/runner/research/claim", headers=runner["headers"]).json()
    with database.session(write=True) as db:
        db.get(RunAttempt, work["attempt"]["id"]).lease_expires_at = time.time() - 1
    run = client.get(
        f"/v1/research/runs/{plan['runs'][0]['id']}", headers=team["bob"]["headers"]
    ).json()
    assert run["status"] == "reconciliation_required" and run["lease_expired"]


def test_upgrade_from_populated_v01_and_empty_studio_downgrade_preserve_history(
    client, team, database, tmp_path
):
    # Reflect the actual old schema, copy only original columns, and upgrade a separate DB.
    old = Database(f"sqlite:///{tmp_path / 'old-studio.sqlite3'}")
    config = migration_config()
    try:
        with old.engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "0003")
        metadata = MetaData()
        metadata.reflect(old.engine)
        original = {}
        with database.engine.connect() as source, old.engine.begin() as target:
            for table in metadata.sorted_tables:
                if table.name == "alembic_version":
                    continue
                rows = [dict(row) for row in source.execute(select(table)).mappings()]
                original[table.name] = rows
                if rows:
                    target.execute(table.insert(), rows)
        upgrade_database(old.engine)
        with old.engine.connect() as connection:
            assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
            assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
        with old.engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0003")
        assert "research_publications" not in inspect(old.engine).get_table_names()
        with old.engine.connect() as connection:
            for table in metadata.sorted_tables:
                if table.name != "alembic_version":
                    assert sorted(
                        [dict(row) for row in connection.execute(select(table)).mappings()],
                        key=lambda r: r["id"],
                    ) == sorted(original[table.name], key=lambda r: r["id"])
        upgrade_database(old.engine)
    finally:
        old.close()


def test_backup_restore_preserves_research_publications_and_budgets(
    client, team, config, tmp_path, monkeypatch
):
    if not config.database_url.startswith("sqlite"):
        pytest.skip("The native backup command uses SQLite; PostgreSQL deployments use pg_dump.")
    items, _, _, plan = campaign(client, team, count=1)
    result, _ = imported(client, team, items)
    plot = figure(client, team, items, [result["result"]["id"]])
    monkeypatch.setattr("markov.cli.get_settings", lambda: config)
    response = CliRunner().invoke(app, ["backup", "--out", str(tmp_path / "backup")])
    assert response.exit_code == 0, response.output
    restored = Database(f"sqlite:///{next((tmp_path / 'backup').glob('*.sqlite3'))}")
    try:
        with TestClient(create_app(config, restored, migrate=False)) as http:
            data = http.get(
                f"/v1/research/publications/{plot['id']}", headers=team["alice"]["headers"]
            ).json()
            assert data["sha256"] == plot["sha256"] and data["content"] == plot["content"]
            budget = http.get(
                f"/v1/research/campaigns/{plan['id']}", headers=team["alice"]["headers"]
            ).json()
            assert budget["budgets"] == plan["budgets"]
            export = http.get(
                f"/v1/workspaces/{team['workspace']['id']}/export", headers=team["alice"]["headers"]
            ).json()
            assert export["research"]["pairings"]
            assert "token" not in json.dumps(export["research"])
    finally:
        restored.close()
