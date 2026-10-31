import os
import socket
import threading
import time
from collections.abc import Iterator

import pytest
import uvicorn
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import make_url

from markov.config import Settings
from markov.db import Database
from markov.main import create_app
from markov.models import Base


@pytest.fixture
def config(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        database_url=os.environ.get(
            "MARKOV_TEST_DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}"
        ),
        data_dir=tmp_path,
        model_provider="mock",
        embedded_worker=False,
        demo_enabled=False,
    )


@pytest.fixture
def database(config: Settings) -> Iterator[Database]:
    db = Database(config.database_url)
    if not db.sqlite:
        name = make_url(config.database_url).database or ""
        if not name.startswith("markov_test"):
            raise RuntimeError("Database tests only reset a dedicated database named markov_test*.")
        Base.metadata.drop_all(db.engine)
        with db.engine.begin() as connection:
            connection.execute(text("DROP TABLE IF EXISTS alembic_version"))
    yield db
    db.close()


@pytest.fixture
def http_server(client, config: Settings, database: Database) -> Iterator[str]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_app(config, database, migrate=False), log_level="error")
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    if not server.started:
        raise RuntimeError("Integration HTTP server did not start.")
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


@pytest.fixture
def client(config: Settings, database: Database) -> Iterator[TestClient]:
    app = create_app(config, database)
    with TestClient(app, headers={"X-Markov-Client": "web"}) as http:
        yield http


def register(client: TestClient, name: str) -> dict:
    response = client.post(
        "/v1/auth/register",
        json={
            "email": f"{name}@example.org",
            "password": "correct-horse-2026",
            "name": name.title(),
            "handle": name,
            "team_name": f"{name.title()} team",
        },
    )
    assert response.status_code == 201, response.text
    user = response.json()["user"]
    token = client.post("/v1/auth/tokens", json={"name": "Test", "days": 1}).json()["token"]
    me = client.get("/v1/me").json()
    return {
        "user": user,
        "token": token,
        "team": me["teams"][0],
        "headers": {"Authorization": f"Bearer {token}"},
    }


@pytest.fixture
def team(client: TestClient) -> dict:
    alice = register(client, "alice")
    project = client.post(
        "/v1/projects",
        headers=alice["headers"],
        json={"tenant_id": alice["team"]["id"], "name": "Scheduler"},
    ).json()
    invitation = client.post(
        f"/v1/projects/{project['id']}/invitations", headers=alice["headers"], json={}
    ).json()["token"]
    bob = register(client, "bob")
    joined = client.post(
        "/v1/invitations/accept", headers=bob["headers"], json={"token": invitation}
    )
    assert joined.status_code == 200, joined.text
    workspace = client.post(
        f"/v1/projects/{project['id']}/workspaces",
        headers=alice["headers"],
        json={
            "title": "Scheduler redesign",
            "goal": "Recover lost workers without duplicate effects.",
        },
    ).json()
    draft = client.post(
        f"/v1/workspaces/{workspace['id']}/checkpoint-drafts",
        headers=alice["headers"],
        json={
            "title": "Initial proposal",
            "summary": "Use leases and reconciliation. No test has been run.",
            "files": [
                {
                    "path": "proposal.md",
                    "content": "# Proposal\nA lost lease requires reconciliation.",
                }
            ],
        },
    ).json()["draft"]
    checkpoint = client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=alice["headers"],
        json={"manifest_sha256": draft["manifest_sha256"]},
    ).json()
    agent = client.post(
        "/v1/agents",
        headers=alice["headers"],
        json={
            "project_id": project["id"],
            "name": "Alice agent",
            "handle": "alice-agent",
            "execution_mode": "connector",
        },
    ).json()
    return {
        "alice": alice,
        "bob": bob,
        "project": project,
        "workspace": workspace,
        "checkpoint": checkpoint,
        "agent": agent,
    }
