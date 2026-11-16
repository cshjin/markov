import json
import uuid

from test_studio_catalog import catalog
from test_studio_figures import figure
from test_studio_runs import imported
from typer.testing import CliRunner

from markov.cli import app
from markov.config import Settings
from markov.db import Database
from markov.main import create_app
from markov.migration import upgrade_database
from markov.seed import seed_demo


def progress(client, project_id: str, headers: dict) -> dict:
    response = client.get(f"/v1/projects/{project_id}/onboarding", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def device_login(client, headers: dict, name: str) -> str:
    started = client.post("/v1/auth/device/start", json={"name": name}).json()
    approved = client.post(
        "/v1/auth/device/approve", headers=headers, json={"user_code": started["user_code"]}
    )
    assert approved.status_code == 200, approved.text
    issued = client.post("/v1/auth/device/token", json={"device_code": started["device_code"]})
    assert issued.json()["status"] == "approved", issued.text
    return issued.json()["token"]


def test_setup_steps_need_recorded_evidence_and_project_access(client, team):
    project = team["project"]["id"]
    alice, bob = team["alice"]["headers"], team["bob"]["headers"]
    first = progress(client, project, alice)
    # A token created in the browser is not a terminal that signed in.
    assert first["steps"]["terminal"] == {"done": False, "clients": []}
    assert not first["steps"]["study"]["done"] and not first["steps"]["ask"]["done"]
    assert first["steps"]["team"] == {"done": True, "members": 2, "can_invite": True}
    assert first["done"] == 1 and first["total"] == 4
    assert progress(client, project, bob)["steps"]["team"]["can_invite"] is False

    token = device_login(client, alice, "CLI on lab-workstation")
    terminal = progress(client, project, alice)["steps"]["terminal"]
    assert terminal["done"] and terminal["clients"][0]["name"] == "CLI on lab-workstation"
    assert not progress(client, project, bob)["steps"]["terminal"]["done"]
    # Signing the terminal out revokes the credential and the step is open again.
    assert client.post("/v1/auth/logout", headers={"Authorization": f"Bearer {token}"}).is_success
    assert not progress(client, project, alice)["steps"]["terminal"]["done"]

    outsider = client.post(
        "/v1/auth/register",
        json={
            "email": "carol@example.org",
            "password": "correct-horse-2026",
            "name": "Carol",
            "handle": "carol",
            "team_name": "Carol team",
        },
    )
    assert outsider.status_code == 201
    carol = client.post("/v1/auth/tokens", json={"name": "Test", "days": 1}).json()["token"]
    hidden = client.get(
        f"/v1/projects/{project}/onboarding", headers={"Authorization": f"Bearer {carol}"}
    )
    assert hidden.status_code == 404


def test_imported_results_and_plain_questions_do_not_complete_research_steps(client, team):
    project = team["project"]["id"]
    items = catalog(client, team)
    result, _ = imported(client, team, items)
    plot = figure(client, team, items, [result["result"]["id"]])
    plain = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**team["bob"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "General question",
            "body": "What is still untested?",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    )
    assert plain.status_code == 201, plain.text
    steps = progress(client, project, team["bob"]["headers"])["steps"]
    # A human upload is not a computation on an enrolled machine.
    assert not steps["study"]["done"] and not steps["ask"]["done"]

    headers = {**team["bob"]["headers"], "Idempotency-Key": uuid.uuid4().hex}
    annotation = client.post(
        f"/v1/research/figures/{plot['id']}/annotations",
        headers=headers,
        json={
            "body": "Check this point",
            "selection": {"kind": "points", "result_ids": [result["result"]["id"]]},
        },
    ).json()
    asked = client.post(
        f"/v1/research/annotations/{annotation['id']}/requests",
        headers={**headers, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Analyze the figure",
            "body": "Which point is accurate enough?",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
        },
    )
    assert asked.status_code == 201, asked.text
    assert progress(client, project, team["bob"]["headers"])["steps"]["ask"]["done"]
    assert not progress(client, project, team["alice"]["headers"])["steps"]["ask"]["done"]


def test_a_study_computed_from_the_terminal_completes_the_study_step(
    client, team, http_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "private"))
    result = CliRunner().invoke(
        app,
        [
            "studio",
            "example",
            "--project",
            team["project"]["id"],
            "--execute-local",
            "--root",
            str(tmp_path),
            "--profile",
            str(tmp_path / "endpoint.json"),
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.output[result.output.index("{\n") :])
    study = progress(client, team["project"]["id"], team["alice"]["headers"])["steps"]["study"]
    assert study["done"] and study["workspace_id"] == report["workspace_id"]
    assert study["figure_id"] in report["figure_ids"]
    # The colleague sees the same exploration but did not run the study.
    assert not progress(client, team["project"]["id"], team["bob"]["headers"])["steps"]["study"][
        "done"
    ]


def test_demo_seed_completes_no_step(tmp_path):
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'demo.db'}",
        data_dir=tmp_path,
        model_provider="mock",
        embedded_worker=False,
        demo_enabled=True,
    )
    database = Database(settings.database_url)
    try:
        upgrade_database(database.engine)
        seeded = seed_demo(database, settings)
        from fastapi.testclient import TestClient

        with TestClient(
            create_app(settings, database, migrate=False), headers={"X-Markov-Client": "web"}
        ) as http:
            for persona in ("jin", "maya"):
                assert http.post("/v1/auth/demo", json={"persona": persona}).is_success
                state = http.get(f"/v1/projects/{seeded['project_id']}/onboarding").json()
                assert state["done"] == 0, (persona, state)
    finally:
        database.close()
