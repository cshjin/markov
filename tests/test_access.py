import json
import socket

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from markov.access import (
    browser_url,
    free_port_near,
    local_profile_overrides,
    port_in_use,
    tunnel_command,
)
from markov.cli import app
from markov.client import ClientError
from markov.config import Settings
from markov.db import Database
from markov.main import create_app
from markov.migration import upgrade_database
from markov.seed import seed_demo


def local_settings(tmp_path, **values) -> Settings:
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'access.db'}",
        data_dir=tmp_path,
        model_provider="mock",
        embedded_worker=False,
        demo_enabled=True,
        **values,
    )


def test_browser_url_reaches_loopback_and_wildcard_binds_as_localhost():
    assert browser_url("127.0.0.1", 8000) == "http://localhost:8000"
    assert browser_url("0.0.0.0", 8017) == "http://localhost:8017"
    assert browser_url("markov.example.org", 443) == "http://markov.example.org:443"


def test_local_profile_follows_the_served_port(tmp_path):
    settings = local_settings(tmp_path)
    assert local_profile_overrides(settings, 8000) == {}
    overrides = local_profile_overrides(settings, 8017)
    assert overrides["MARKOV_APP_URL"] == "http://localhost:8017"
    origins = json.loads(overrides["MARKOV_ALLOWED_ORIGINS"])
    assert origins[: len(settings.allowed_origins)] == settings.allowed_origins
    assert {"http://localhost:8017", "http://127.0.0.1:8017"} <= set(origins)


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


def test_tunnel_command_matches_the_session():
    assert tunnel_command(8000, {}) is None
    assert (
        tunnel_command(8017, {"SSH_CONNECTION": "1 2 3 4"}, user="ada", hostname="lab.example.org")
        == "ssh -N -L 8017:127.0.0.1:8017 ada@lab.example.org"
    )
    assert (
        tunnel_command(
            8000,
            {"SLURM_JOB_ID": "42", "NERSC_HOST": "perlmutter"},
            user="ada",
            hostname="nid001234",
        )
        == "ssh -J ada@perlmutter.nersc.gov -N -L 8000:127.0.0.1:8000 ada@nid001234"
    )


def test_busy_port_is_reported_with_a_free_alternative(monkeypatch, tmp_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        busy = listener.getsockname()[1]
        assert port_in_use("127.0.0.1", busy)
        alternative = free_port_near("127.0.0.1", busy)
        assert alternative and not port_in_use("127.0.0.1", alternative)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
        result = CliRunner().invoke(app, ["serve", "--port", str(busy)])
    assert isinstance(result.exception, ClientError)
    assert f"Port {busy} is already in use" in str(result.exception)
    assert "--port" in str(result.exception)


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_free_port_is_not_reported_busy(host):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert not port_in_use(host, port)
