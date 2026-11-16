import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from markov.access import (
    bind_listener,
    browser_url,
    free_port_near,
    local_profile_overrides,
    port_in_use,
    tunnel_command,
)
from markov.cli import app, print_access, public_url
from markov.client import ClientError
from markov.config import Settings
from markov.db import Database
from markov.main import create_app
from markov.migration import upgrade_database
from markov.seed import seed_demo

ROOT = Path(__file__).resolve().parents[1]


def local_settings(tmp_path, **values) -> Settings:
    return Settings(
        **{
            "_env_file": None,
            "database_url": f"sqlite:///{tmp_path / 'access.db'}",
            "data_dir": tmp_path,
            "model_provider": "mock",
            "embedded_worker": False,
            "demo_enabled": True,
            **values,
        }
    )


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def clean_environment(**extra: str) -> dict[str, str]:
    environ = {k: v for k, v in os.environ.items() if not k.startswith("MARKOV_")}
    environ.pop("PYTHON_DOTENV_DISABLED", None)
    return {**environ, **extra}


def test_browser_url_reaches_loopback_and_wildcard_binds_as_localhost():
    assert browser_url("127.0.0.1", 8000) == "http://localhost:8000"
    assert browser_url("0.0.0.0", 8017) == "http://localhost:8017"
    assert browser_url("[::1]", 8017) == "http://localhost:8017"
    assert browser_url("markov.example.org", 443) == "http://markov.example.org:443"
    assert browser_url("fd00::5", 8000) == "http://[fd00::5]:8000"


def test_local_profile_follows_the_served_port(tmp_path):
    settings = local_settings(tmp_path)
    assert local_profile_overrides(settings, 8000) == {}
    overrides = local_profile_overrides(settings, 8017)
    assert overrides["MARKOV_APP_URL"] == "http://localhost:8017"
    origins = json.loads(overrides["MARKOV_ALLOWED_ORIGINS"])
    # The configured port is no longer this server's; development origins remain.
    assert {"http://localhost:8017", "http://127.0.0.1:8017", "http://localhost:5173"} <= set(
        origins
    )
    assert not {"http://localhost:8000", "http://127.0.0.1:8000"} & set(origins)


def test_ipv6_and_deliberate_loopback_addresses(tmp_path):
    ipv6 = local_profile_overrides(local_settings(tmp_path, app_url="http://[::1]:8000"), 8017)
    assert ipv6["MARKOV_APP_URL"] == "http://[::1]:8017"
    # A proxy or a tunnel on another port is a deliberate address and is kept.
    for app_url in ("https://localhost", "http://localhost:9000"):
        assert "MARKOV_APP_URL" not in local_profile_overrides(
            local_settings(tmp_path, app_url=app_url), 8017
        )


def test_deployed_origins_are_never_widened(tmp_path):
    settings = local_settings(
        tmp_path,
        app_url="https://markov.example.org",
        allowed_origins=["https://markov.example.org"],
    )
    assert local_profile_overrides(settings, 8017) == {}


def test_another_port_accepts_its_own_browser_origin(tmp_path, monkeypatch):
    origin = "http://localhost:8017"
    request = {"json": {"persona": "jin"}, "headers": {"Origin": origin, "X-Markov-Client": "web"}}
    database = Database(f"sqlite:///{tmp_path / 'access.db'}")
    try:
        upgrade_database(database.engine)
        seed_demo(database, local_settings(tmp_path))
        with TestClient(create_app(local_settings(tmp_path), database), base_url=origin) as client:
            refused = client.post("/v1/auth/demo", **request)
            assert refused.status_code == 403
            assert refused.json()["error"]["code"] == "ORIGIN_NOT_ALLOWED"
        for key, value in local_profile_overrides(local_settings(tmp_path), 8017).items():
            monkeypatch.setenv(key, value)
        configured = local_settings(tmp_path)
        assert configured.app_url == origin
        with TestClient(create_app(configured, database), base_url=origin) as client:
            assert client.post("/v1/auth/demo", **request).status_code == 200
            started = client.post(
                "/v1/auth/device/start", json={"name": "CLI"}, headers=request["headers"]
            ).json()
            assert started["verification_uri"] == f"{origin}/connect"
    finally:
        database.close()


def test_tunnel_command_matches_the_session_and_bind_host():
    assert tunnel_command("127.0.0.1", 8000, {}) is None
    assert (
        tunnel_command(
            "127.0.0.1",
            8017,
            {"SSH_CONNECTION": "1 2 3 4"},
            user="ada",
            hostname="lab.example.org",
        )
        == "ssh -N -L 8017:127.0.0.1:8017 ada@lab.example.org"
    )
    # NERSC Jupyter terminals have no SSH or Slurm variables.
    assert (
        tunnel_command("::1", 8000, {"NERSC_HOST": "perlmutter"}, user="ada", hostname="login07")
        == "ssh -J ada@perlmutter.nersc.gov -N -L 8000:[::1]:8000 ada@login07"
    )
    assert "-L 8000:10.0.0.5:8000" in tunnel_command(
        "10.0.0.5", 8000, {"SLURM_JOB_ID": "1"}, user="ada", hostname="node1.example.org"
    )


def test_unreachable_internal_names_fall_back_to_the_ssh_address(monkeypatch):
    monkeypatch.setattr(socket, "getfqdn", lambda: "nid008409-hsn0")
    command = tunnel_command("127.0.0.1", 8000, {"SSH_CONNECTION": "10.1.1.1 5000 192.0.2.7 22"})
    assert command.endswith("@192.0.2.7")


def test_busy_ports_are_found_on_every_loopback_address():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        busy = listener.getsockname()[1]
        for host in ("127.0.0.1", "localhost", "0.0.0.0"):
            assert port_in_use(host, busy), host
        with pytest.raises(Exception, match=str(busy)):
            bind_listener("127.0.0.1", busy)
        alternative = free_port_near("127.0.0.1", busy)
        assert alternative and not port_in_use("127.0.0.1", alternative)
    try:
        ipv6 = socket.socket(socket.AF_INET6)
        ipv6.bind(("::1", 0))
    except OSError:
        pytest.skip("IPv6 loopback is unavailable")
    with ipv6:
        ipv6.listen()
        # Another server on [::1] would answer http://localhost for this port.
        assert port_in_use("127.0.0.1", ipv6.getsockname()[1])


def test_busy_port_is_reported_before_startup(monkeypatch, tmp_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        busy = listener.getsockname()[1]
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
        result = CliRunner().invoke(app, ["serve", "--port", str(busy)])
    assert isinstance(result.exception, ClientError)
    assert f"Port {busy} is already in use" in str(result.exception)
    assert "--port" in str(result.exception)


def test_access_message_warns_about_demo_sign_in_on_shared_hosts(tmp_path, monkeypatch, capsys):
    for name in ("NERSC_HOST", "SLURM_JOB_ID", "SSH_CLIENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SSH_CONNECTION", "10.1.1.1 5000 192.0.2.7 22")
    print_access(local_settings(tmp_path), "127.0.0.1", 8017)
    shared = capsys.readouterr().out
    assert "ssh -N -L 8017:127.0.0.1:8017" in shared
    assert "Demo sign-in needs no password" in shared
    print_access(local_settings(tmp_path, demo_enabled=False), "127.0.0.1", 8017)
    assert "Demo sign-in" not in capsys.readouterr().out
    assert public_url("https://key:secret@models.example.org/v1?token=x") == (
        "https://models.example.org/v1"
    )


def test_serve_on_another_port_signs_in_through_that_origin(tmp_path):
    """The real CLI process: .env names port 8000, the server runs elsewhere."""
    port = free_port()
    (tmp_path / ".env").write_text(
        "MARKOV_DATABASE_URL=sqlite:///.markov/markov.db\n"
        "MARKOV_APP_URL=http://localhost:8000\n"
        "MARKOV_PORT=8000\n"
        "MARKOV_MODEL_PROVIDER=mock\n",
        encoding="utf-8",
    )
    command = [sys.executable, "-m", "markov.cli"]
    environ = clean_environment()
    initialized = subprocess.run(
        [*command, "init", "--demo"], cwd=tmp_path, env=environ, capture_output=True, text=True
    )
    assert initialized.returncode == 0, initialized.stderr
    server = subprocess.Popen(
        [*command, "serve", "--port", str(port)],
        cwd=tmp_path,
        env=environ,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        origin = f"http://localhost:{port}"
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"http://127.0.0.1:{port}/healthz", trust_env=False).is_success:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        else:
            pytest.fail("markov serve did not start")
        headers = {"Origin": origin, "X-Markov-Client": "web"}
        with httpx.Client(base_url=origin, headers=headers, trust_env=False) as browser:
            assert browser.post("/v1/auth/demo", json={"persona": "jin"}).status_code == 200
            started = browser.post("/v1/auth/device/start", json={"name": "CLI"}).json()
            assert started["verification_uri"] == f"{origin}/connect"
    finally:
        server.terminate()
        output, _ = server.communicate(timeout=20)
    assert f"Open             {origin}" in output
    assert f"markov login --url {origin}" in output


def preview(tmp_path, **environ: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "studio_preview.py"),
            "--verify-only",
            "--model",
            "configured",
            "--report",
            str(tmp_path / "report.json"),
        ],
        cwd=tmp_path,
        env=clean_environment(**environ),
        capture_output=True,
        text=True,
        timeout=300,
    )


def test_preview_refuses_a_configured_model_that_is_the_mock(tmp_path):
    result = preview(tmp_path, MARKOV_MODEL_PROVIDER="mock")
    assert result.returncode != 0
    assert "resolved to the mock adapter" in result.stderr


def test_preview_reports_the_configured_model_without_claiming_a_call(tmp_path):
    (tmp_path / ".env").write_text("MARKOV_MODEL_NAME=test-model\n", encoding="utf-8")
    result = preview(tmp_path, MARKOV_MODEL_BASE_URL=f"http://127.0.0.1:{free_port()}/v1")
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["model_adapter"] == "openai:test-model"
    assert report["model_endpoint_at_start"] == "unreachable"
    assert report["checks"]["actual_local_runs"] == 3
