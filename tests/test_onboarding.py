import json
import uuid

from alembic import command
from conftest import register
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, select, text
from test_studio_catalog import catalog
from test_studio_figures import figure
from test_studio_runs import imported
from typer.testing import CliRunner

from markov.cli import app
from markov.config import Settings
from markov.db import Database
from markov.main import create_app
from markov.migration import migration_config, upgrade_database
from markov.models import RunAttempt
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


def test_terminal_step_counts_device_login_credentials_only(client, team):
    project = team["project"]["id"]
    alice, bob = team["alice"]["headers"], team["bob"]["headers"]
    first = progress(client, project, alice)
    # register() created a browser token; it is not a terminal that signed in.
    assert first["steps"]["terminal"] == {"done": False, "clients": []}
    assert not first["steps"]["study"]["done"] and not first["steps"]["ask"]["done"]

    token = device_login(client, alice, "CLI on lab-workstation")
    terminal = progress(client, project, alice)["steps"]["terminal"]
    assert terminal["done"] and terminal["clients"][0]["name"] == "CLI on lab-workstation"
    assert not progress(client, project, bob)["steps"]["terminal"]["done"]
    # Signing the terminal out revokes the credential and the step is open again.
    assert client.post("/v1/auth/logout", headers={"Authorization": f"Bearer {token}"}).is_success
    assert not progress(client, project, alice)["steps"]["terminal"]["done"]
    # Provenance is recorded, not inferred from a name: a browser token with the
    # device's name does not count.
    named = client.post(
        "/v1/auth/tokens", headers=alice, json={"name": "CLI on lab-workstation", "days": 1}
    )
    assert named.status_code == 201, named.text
    assert not progress(client, project, alice)["steps"]["terminal"]["done"]


def test_team_step_needs_an_accepted_invitation(client, team):
    project = team["project"]["id"]
    # In the fixture, Bob accepted Alice's invitation.
    assert progress(client, project, team["alice"]["headers"])["steps"]["team"] == {
        "done": True,
        "via": "sent",
        "pending": 0,
        "members": 2,
        "can_invite": True,
    }
    bob = progress(client, project, team["bob"]["headers"])["steps"]["team"]
    assert bob["done"] and bob["via"] == "joined" and bob["can_invite"] is False

    carol = register(client, "carol")
    solo = client.post(
        "/v1/projects",
        headers=carol["headers"],
        json={"tenant_id": carol["team"]["id"], "name": "Solo study"},
    ).json()
    assert progress(client, solo["id"], carol["headers"])["steps"]["team"] == {
        "done": False,
        "via": None,
        "pending": 0,
        "members": 1,
        "can_invite": True,
    }
    invitation = client.post(
        f"/v1/projects/{solo['id']}/invitations", headers=carol["headers"], json={}
    ).json()["token"]
    sent = progress(client, solo["id"], carol["headers"])["steps"]["team"]
    # An invitation nobody has accepted is not a colleague.
    assert sent["done"] is False and sent["pending"] == 1

    dave = register(client, "dave")
    accepted = client.post(
        "/v1/invitations/accept", headers=dave["headers"], json={"token": invitation}
    )
    assert accepted.status_code == 200, accepted.text
    after = progress(client, solo["id"], carol["headers"])["steps"]["team"]
    assert after["done"] and after["via"] == "sent" and after["pending"] == 0
    assert after["members"] == 2
    assert progress(client, solo["id"], dave["headers"])["steps"]["team"]["via"] == "joined"
    # A colleague who has been removed no longer counts.
    removed = client.delete(
        f"/v1/projects/{solo['id']}/members/{dave['user']['id']}", headers=carol["headers"]
    )
    assert removed.status_code == 200, removed.text
    alone = progress(client, solo["id"], carol["headers"])["steps"]["team"]
    assert alone["done"] is False and alone["via"] is None and alone["members"] == 1

    hidden = client.get(f"/v1/projects/{project}/onboarding", headers=carol["headers"])
    assert hidden.status_code == 404


def test_imported_results_and_plain_questions_do_not_complete_research_steps(client, team):
    project = team["project"]["id"]
    items = catalog(client, team)
    result, _ = imported(client, team, items)
    plot = figure(client, team, items, [result["result"]["id"]])
    request = {
        "body": "What is still untested?",
        "checkpoint_id": team["checkpoint"]["id"],
        "target_kind": "agent",
        "target_id": team["agent"]["id"],
        "kind": "analysis",
    }
    plain = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**team["bob"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={"title": "General question", **request},
    )
    assert plain.status_code == 201, plain.text
    steps = progress(client, project, team["bob"]["headers"])["steps"]
    # A human upload is not a computation on an enrolled machine.
    assert not steps["study"]["done"] and not steps["ask"]["done"]

    # Frozen research references alone (the CLI's --publication) count.
    referenced = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={"title": "About the figure", **request, "research_publication_ids": [plot["id"]]},
    )
    assert referenced.status_code == 201, referenced.text
    assert progress(client, project, team["alice"]["headers"])["steps"]["ask"]["done"]
    assert not progress(client, project, team["bob"]["headers"])["steps"]["ask"]["done"]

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
        json={"title": "Analyze the figure", **request, "body": "Which point is accurate?"},
    )
    assert asked.status_code == 201, asked.text
    assert progress(client, project, team["bob"]["headers"])["steps"]["ask"]["done"]


def test_the_study_step_follows_whose_runner_computed(
    client, team, database, http_server, tmp_path, monkeypatch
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
    project = team["project"]["id"]
    study = progress(client, project, team["alice"]["headers"])["steps"]["study"]
    assert study["done"] and study["workspace_id"] == report["workspace_id"]
    assert study["figure_id"] in report["figure_ids"]
    # Bob can see the exploration, but no runner of his computed anything.
    assert not progress(client, project, team["bob"]["headers"])["steps"]["study"]["done"]

    # A run that Bob's own runner completed in Alice's exploration counts for him.
    agent = client.post(
        "/v1/agents",
        headers=team["bob"]["headers"],
        json={
            "project_id": project,
            "name": "Bob compute",
            "handle": "bob-compute",
            "execution_mode": "connector",
        },
    ).json()
    enrollment = client.post(
        f"/v1/agents/{agent['id']}/enrollments", headers=team["bob"]["headers"]
    ).json()
    runner = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": enrollment["enrollment_token"],
            "name": "Bob workstation",
            "platform": "Linux test",
            "adapter": "science",
        },
    ).json()["runner"]
    with database.session(write=True) as db:
        attempt = db.scalars(
            select(RunAttempt).where(RunAttempt.workspace_id == report["workspace_id"])
        ).first()
        assert attempt is not None
        attempt.runner_id = runner["id"]
    bob = progress(client, project, team["bob"]["headers"])["steps"]["study"]
    assert bob["done"] and bob["workspace_id"] == report["workspace_id"]
    assert progress(client, project, team["alice"]["headers"])["steps"]["study"]["done"]

    # Archived explorations take no new requests: the step stays done, without a link.
    space = client.get(
        f"/v1/workspaces/{report['workspace_id']}", headers=team["alice"]["headers"]
    ).json()["workspace"]
    archived = client.patch(
        f"/v1/workspaces/{report['workspace_id']}",
        headers={**team["alice"]["headers"], "If-Match": str(space["version"])},
        json={"status": "archived"},
    )
    assert archived.status_code == 200, archived.text
    assert progress(client, project, team["alice"]["headers"])["steps"]["study"] == {
        "done": True,
        "workspace_id": None,
        "figure_id": None,
    }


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
        with TestClient(
            create_app(settings, database, migrate=False), headers={"X-Markov-Client": "web"}
        ) as http:
            for persona in ("john", "jane"):
                assert http.post("/v1/auth/demo", json={"persona": persona}).is_success
                state = http.get(f"/v1/projects/{seeded['project_id']}/onboarding").json()
                assert state["done"] == 0, (persona, state)
    finally:
        database.close()


def test_upgrade_recognizes_credentials_issued_by_earlier_device_logins(tmp_path):
    database = Database(f"sqlite:///{tmp_path / 'old.sqlite3'}")
    try:
        config = migration_config()
        with database.engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "0011")
        tables = MetaData()
        tables.reflect(database.engine, only=["users", "device_codes", "credentials"])
        users, codes, credentials = (
            tables.tables[name] for name in ("users", "device_codes", "credentials")
        )

        def credential(identifier: str, kind: str, name: str) -> dict:
            return {
                "id": identifier,
                "created_at": 1.0,
                "token_hash": identifier * 4,
                "user_id": "u1",
                "kind": kind,
                "name": name,
                "expires_at": 9e9,
            }

        with database.engine.begin() as connection:
            connection.execute(
                users.insert(),
                [
                    {
                        "id": "u1",
                        "created_at": 1.0,
                        "email": "ada@example.org",
                        "handle": "ada",
                        "name": "Ada",
                        "password_hash": "x",
                        "active": True,
                    }
                ],
            )
            connection.execute(
                codes.insert(),
                [
                    {
                        "id": "d1",
                        "created_at": 1.0,
                        "device_hash": "h" * 64,
                        "user_code": "ABCD2345",
                        "name": "CLI on lab",
                        "expires_at": 2.0,
                        "user_id": "u1",
                        "consumed": True,
                        "last_poll": 1.5,
                    }
                ],
            )
            connection.execute(
                credentials.insert(),
                [
                    credential("c" * 16, "api", "CLI on lab"),
                    credential("b" * 16, "api", "My CLI / desktop"),
                    credential("s" * 16, "session", "CLI on lab"),
                ],
            )
        upgrade_database(database.engine)
        with database.engine.connect() as connection:
            marked = dict(
                connection.execute(text("SELECT id, device_login FROM credentials")).all()
            )
        assert marked == {"c" * 16: True, "b" * 16: False, "s" * 16: False}
    finally:
        database.close()
