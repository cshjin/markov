import json
import os
import queue
import subprocess
import sys
import threading
from contextlib import contextmanager

import httpx

from markov.desktop_service import local_owner_name, personal_identity


@contextmanager
def personal_service(root, *, extra_env=None):
    process = subprocess.Popen(
        [sys.executable, "-m", "markov.desktop_service", "--data-dir", str(root)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, **(extra_env or {})},
    )
    messages = queue.Queue()
    threading.Thread(target=lambda: messages.put(process.stdout.readline()), daemon=True).start()
    try:
        line = messages.get(timeout=20)
        assert line, process.stderr.read(4000)
        ready = json.loads(line)
        assert ready["protocol"] == "markov.desktop/1"
        with httpx.Client(
            base_url=ready["url"],
            headers={"Authorization": f"Bearer {ready['token']}", "X-Markov-Client": "cli"},
            trust_env=False,
        ) as http:
            yield http, ready, process
    finally:
        if process.stdin and not process.stdin.closed:
            process.stdin.close()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
            raise AssertionError(
                "Personal service failed to stop after its owner's pipe closed."
            ) from None


def test_personal_service_survives_restart_and_requires_no_remote_account(tmp_path):
    root = tmp_path / "personal"
    unrelated = tmp_path / "unrelated.sqlite3"
    with personal_service(
        root,
        extra_env={"MARKOV_DATABASE_URL": f"sqlite:///{unrelated}", "MARKOV_DEMO_ENABLED": "true"},
    ) as (http, ready, _):
        assert http.get("/healthz").json()["status"] == "ok"
        user = http.get("/v1/me").json()["user"]
        assert user["id"] == ready["user_id"]
        assert http.get("/v1/config").json()["demo_enabled"] is False
        assert http.get("/v1/config").json()["version"] == ready["version"]
        assert http.post("/v1/auth/demo", json={"persona": "john"}).status_code == 404
        assert http.get("/v1/projects", headers={"Authorization": ""}).status_code == 401
        space = http.get(f"/v1/workspaces/{ready['workspace_id']}").json()["workspace"]
        changed = http.patch(
            f"/v1/workspaces/{space['id']}",
            headers={"If-Match": str(space["version"])},
            json={"goal": "My independent local study"},
        )
        assert changed.status_code == 200
        first = ready
    assert not unrelated.exists()
    with personal_service(root) as (http, ready, _):
        assert ready["user_id"] == first["user_id"]
        assert ready["workspace_id"] == first["workspace_id"]
        assert ready["token"] != first["token"]
        assert (
            http.get("/v1/me", headers={"Authorization": f"Bearer {first['token']}"}).status_code
            == 401
        )
        assert (
            http.get(f"/v1/workspaces/{ready['workspace_id']}").json()["workspace"]["goal"]
            == "My independent local study"
        )
    if os.name != "nt":
        assert (root / "identity.json").stat().st_mode & 0o077 == 0
        assert (root / "personal.sqlite3").stat().st_mode & 0o077 == 0


def test_second_owner_process_cannot_reinitialize_a_live_personal_service(tmp_path):
    with personal_service(tmp_path / "personal") as (http, ready, _):
        rejected = subprocess.run(
            [
                sys.executable,
                "-m",
                "markov.desktop_service",
                "--data-dir",
                str(tmp_path / "personal"),
            ],
            input="",
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert rejected.returncode == 1
        assert "PERSONAL_SERVICE_IN_USE" in rejected.stderr
        assert ready["token"] not in rejected.stderr + rejected.stdout
        assert http.get("/v1/me").json()["user"]["id"] == ready["user_id"]


def test_unknown_database_is_preserved_and_interrupted_initialization_can_resume(tmp_path):
    unrelated = tmp_path / "unknown"
    unrelated.mkdir()
    existing = unrelated / "personal.sqlite3"
    existing.write_bytes(b"not a personal database")
    response = subprocess.run(
        [sys.executable, "-m", "markov.desktop_service", "--data-dir", str(unrelated)],
        input="",
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert response.returncode == 1 and "PERSONAL_OWNER_UNKNOWN" in response.stderr
    assert existing.read_bytes() == b"not a personal database"
    recover = tmp_path / "recover"
    recover.mkdir()
    marker = personal_identity(recover)
    with personal_service(recover) as (http, ready, _):
        assert ready["user_id"] == marker.user_id
        assert http.get(f"/v1/projects/{marker.project_id}").status_code == 200


def test_local_owner_name_survives_missing_pwd_on_windows_allowlisted_env(monkeypatch, tmp_path):
    """Under Windows' allowlisted desktop env (no USERNAME), getpass.getuser() raises ModuleNotFoundError."""
    import getpass
    from pathlib import Path

    monkeypatch.setattr(
        getpass,
        "getuser",
        lambda: (_ for _ in ()).throw(ModuleNotFoundError("No module named 'pwd'")),
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "researcher"))
    assert local_owner_name() == "researcher"

    monkeypatch.setattr(
        Path, "home", classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("no home")))
    )
    assert local_owner_name() == "Local owner"
