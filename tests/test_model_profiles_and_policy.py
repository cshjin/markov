"""Issue #82: Server-configured per-agent hosted model profiles and per-requester acceptance policy."""

import asyncio
import json
import secrets

import httpx
import pytest
from alembic import command
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import inspect, text
from typer.testing import CliRunner

from markov.cli import app as cli_app
from markov.config import ModelProfileConfig, Settings, UnknownModelProfileError, get_settings
from markov.db import Database
from markov.main import create_app
from markov.migration import migration_config, upgrade_database
from markov.models import Agent, Message, WorkRequest
from markov.providers import ModelError, analyze
from markov.schemas import ResultPayload
from markov.worker import HostedWorker


def _enroll_acp(client: TestClient, headers: dict, agent_id: str) -> dict:
    enr = client.post(f"/v1/agents/{agent_id}/enrollments", headers=headers)
    assert enr.status_code == 201, enr.text
    enrolled = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": enr.json()["enrollment_token"],
            "name": "ACP Workstation",
            "platform": "Linux x86_64",
            "adapter": "acp",
            "acp_profiles": [
                {
                    "name": "read_default",
                    "operation": "acp_read",
                    "argv": ["fake-acp"],
                    "version_probe": ["fake-acp", "--version"],
                    "version_output": "fake-acp 1.0",
                    "timeout_seconds": 120,
                    "default_read": True,
                },
                {
                    "name": "exec_tests",
                    "operation": "acp_execute",
                    "argv": ["fake-acp", "--exec"],
                    "version_probe": ["fake-acp", "--version"],
                    "version_output": "fake-acp 1.0",
                    "timeout_seconds": 120,
                    "policy": {
                        "command_prefixes": [["pytest"]],
                        "write_patterns": ["out/**"],
                        "network": False,
                    },
                },
            ],
        },
    )
    assert enrolled.status_code == 201, enrolled.text
    return enrolled.json()


def _intercept_provider(monkeypatch, handler):
    transport = httpx.MockTransport(handler)

    class ProviderClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **{**kwargs, "transport": transport})

    monkeypatch.setattr("markov.providers.httpx.AsyncClient", ProviderClient)


def _run_task(database: Database, settings: Settings, task_id: str) -> None:
    worker = HostedWorker(database, settings)
    matches = [item for item in worker.tick() if item[1] == task_id]
    assert len(matches) == 1, f"Expected task {task_id} to be claimed once, got {len(matches)}"
    asyncio.run(worker.run_claimed(*matches[0]))


def _make_hosted_agent(
    client: TestClient,
    project: dict,
    headers: dict,
    handle: str,
    *,
    policy: str = "auto",
    model_profile: str | None = None,
) -> dict:
    payload: dict = {
        "project_id": project["id"],
        "name": handle.replace("-", " ").title(),
        "handle": handle,
        "execution_mode": "hosted",
        "policy": policy,
    }
    if model_profile is not None:
        payload["model_profile"] = model_profile
    resp = client.post("/v1/agents", headers=headers, json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _profile_settings(tmp_path, profiles: dict, **overrides) -> Settings:
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'profiles.db'}",
        data_dir=tmp_path,
        model_provider=overrides.pop("model_provider", "mock"),
        model_base_url=overrides.pop("model_base_url", "http://default.invalid/v1"),
        model_name=overrides.pop("model_name", "default-model"),
        model_api_key=overrides.pop("model_api_key", "default-secret-key-999999"),
        model_max_tokens=overrides.pop("model_max_tokens", 8192),
        model_timeout_seconds=overrides.pop("model_timeout_seconds", 180),
        model_input_price_per_million=overrides.pop("model_input_price_per_million", 0.5),
        model_output_price_per_million=overrides.pop("model_output_price_per_million", 1.5),
        model_profiles=profiles,
        embedded_worker=False,
        demo_enabled=False,
        **overrides,
    )


def _setup_team_for_client(http: TestClient) -> dict:
    from conftest import register

    alice = register(http, "alice")
    project = http.post(
        "/v1/projects",
        headers=alice["headers"],
        json={"tenant_id": alice["team"]["id"], "name": "MultiModel"},
    ).json()
    invitation = http.post(
        f"/v1/projects/{project['id']}/invitations", headers=alice["headers"], json={}
    ).json()["token"]
    bob = register(http, "bob")
    assert (
        http.post(
            "/v1/invitations/accept", headers=bob["headers"], json={"token": invitation}
        ).status_code
        == 200
    )
    workspace = http.post(
        f"/v1/projects/{project['id']}/workspaces",
        headers=alice["headers"],
        json={"title": "Model diversity", "goal": "Compare multi-seat hosted reviews."},
    ).json()
    draft = http.post(
        f"/v1/workspaces/{workspace['id']}/checkpoint-drafts",
        headers=alice["headers"],
        json={
            "title": "CP1",
            "summary": "Initial architecture draft.",
            "files": [
                {"path": "proposal.md", "content": "# Proposal\nUse leases and reconciliation."}
            ],
        },
    ).json()["draft"]
    checkpoint = http.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=alice["headers"],
        json={"manifest_sha256": draft["manifest_sha256"]},
    ).json()
    return {
        "alice": alice,
        "bob": bob,
        "project": project,
        "workspace": workspace,
        "checkpoint": checkpoint,
    }


# ---------------------------------------------------------------------------
# 1. Server profile configuration, inheritance & secret isolation
# ---------------------------------------------------------------------------


def test_model_profile_env_parsing_and_field_inheritance(monkeypatch, tmp_path):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv(
        "MARKOV_MODEL_PROFILES",
        json.dumps(
            {
                "gemma": {
                    "label": "Gemma 4 31B (Hosted)",
                    "model_name": "google/gemma-4-31B-it",
                    "max_tokens": 16384,
                },
                "paid_model": {
                    "model_name": "vendor/paid-70b",
                    "base_url": "https://paid.example.invalid/v1",
                    "api_key": "",
                    "timeout_seconds": 300,
                    "input_price_per_million": None,
                    "output_price_per_million": None,
                },
            }
        ),
    )
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        model_provider="openai",
        model_base_url="http://localhost:11434/v1",
        model_name="llama3.2",
        model_api_key="shared-hosted-secret",
        model_max_tokens=8192,
        model_timeout_seconds=180,
        model_input_price_per_million=0.0,
        model_output_price_per_million=0.0,
    )
    # Default (None) returns instance settings unchanged.
    assert settings.resolve_model_profile(None) is settings

    # Omitted fields inherit from instance default cleanly.
    gemma = settings.resolve_model_profile("gemma")
    assert gemma.model_name == "google/gemma-4-31B-it"
    assert gemma.model_base_url == "http://localhost:11434/v1"
    assert gemma.model_api_key == "shared-hosted-secret"
    assert gemma.model_max_tokens == 16384
    assert gemma.model_timeout_seconds == 180
    assert gemma.model_provider == "openai"
    assert gemma.model_input_price_per_million == 0.0
    assert gemma.model_output_price_per_million == 0.0

    # Explicit empty api_key and null pricing override instance defaults.
    paid = settings.resolve_model_profile("paid_model")
    assert paid.model_base_url == "https://paid.example.invalid/v1"
    assert paid.model_api_key == ""
    assert paid.model_timeout_seconds == 300
    assert paid.model_max_tokens == 8192
    assert paid.model_input_price_per_million is None
    assert paid.model_output_price_per_million is None

    with pytest.raises(UnknownModelProfileError):
        settings.resolve_model_profile("missing")


@pytest.mark.parametrize(
    "bad_key",
    ["default", "Gemma", "1model", "a", "bad key", "foo.bar", "a" * 65, "-lead", "_lead"],
)
def test_invalid_model_profile_keys_rejected(bad_key, tmp_path):
    with pytest.raises(ValidationError):
        _profile_settings(tmp_path, {bad_key: {"model_name": "some/model"}})


def test_invalid_model_profile_base_url_and_extra_fields_rejected():
    with pytest.raises(ValidationError):
        ModelProfileConfig(model_name="m", base_url="file:///etc/passwd")
    with pytest.raises(ValidationError):
        ModelProfileConfig(model_name="m", base_url="not-a-url")
    with pytest.raises(ValidationError):
        ModelProfileConfig.model_validate({"model_name": "m", "arbitrary": "nope"})


def test_public_config_never_leaks_api_keys_or_base_urls(tmp_path):
    secret_default = "default-key-" + secrets.token_hex(12)
    secret_profile = "profile-key-" + secrets.token_hex(12)
    internal_url = "http://10.99.88.77:11434/internal-v1"
    settings = _profile_settings(
        tmp_path,
        {
            "gemma": {
                "label": "Gemma 4 31B (Hosted)",
                "model_name": "google/gemma-4-31B-it",
                "base_url": internal_url,
                "api_key": secret_profile,
                "max_tokens": 16384,
            }
        },
        model_api_key=secret_default,
        model_base_url="http://10.1.2.3:11434/v1",
    )
    db = Database(settings.database_url)
    try:
        with TestClient(create_app(settings, db), headers={"X-Markov-Client": "web"}) as http:
            cfg = http.get("/v1/config")
            assert cfg.status_code == 200
            body = cfg.json()
            assert body["model_profiles"] == [
                {
                    "key": "gemma",
                    "label": "Gemma 4 31B (Hosted)",
                    "model_name": "google/gemma-4-31B-it",
                    "provider": "mock",
                    "max_tokens": 16384,
                }
            ]
            raw = cfg.text
            assert secret_default not in raw
            assert secret_profile not in raw
            assert internal_url not in raw
            assert "10.1.2.3" not in raw
            assert "api_key" not in raw
            assert "base_url" not in raw

            team = _setup_team_for_client(http)
            me = http.get("/v1/me", headers=team["alice"]["headers"])
            assert secret_default not in me.text and secret_profile not in me.text
            assert internal_url not in me.text
            assert me.json()["model"]["profiles"] == body["model_profiles"]
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. Agent CRUD validation & removed-profile handling
# ---------------------------------------------------------------------------


def test_agent_model_profile_validation_and_reset(tmp_path):
    settings = _profile_settings(
        tmp_path,
        {
            "gemma": {
                "label": "Gemma 4 31B",
                "model_name": "google/gemma-4-31B-it",
                "max_tokens": 16384,
            }
        },
    )
    db = Database(settings.database_url)
    try:
        with TestClient(create_app(settings, db), headers={"X-Markov-Client": "web"}) as http:
            team = _setup_team_for_client(http)
            alice_h = team["alice"]["headers"]
            pid = team["project"]["id"]

            # Unknown profile and reserved "default" rejected with 422 UNKNOWN_MODEL_PROFILE.
            for bad in ("unknown-prof", "default", ""):
                res = http.post(
                    "/v1/agents",
                    headers=alice_h,
                    json={
                        "project_id": pid,
                        "name": "Bad",
                        "handle": "bad-prof",
                        "execution_mode": "hosted",
                        "model_profile": bad,
                    },
                )
                assert res.status_code == 422
                assert res.json()["error"]["code"] == "UNKNOWN_MODEL_PROFILE"

            # Non-hosted modes reject model_profile on create and patch.
            for mode in ("connector", "opencode", "acp"):
                rejected = http.post(
                    "/v1/agents",
                    headers=alice_h,
                    json={
                        "project_id": pid,
                        "name": f"Mode {mode}",
                        "handle": f"mode-{mode}",
                        "execution_mode": mode,
                        "model_profile": "gemma",
                    },
                )
                assert rejected.status_code == 422
                assert rejected.json()["error"]["code"] == "INVALID_MODEL_PROFILE"

                created = http.post(
                    "/v1/agents",
                    headers=alice_h,
                    json={
                        "project_id": pid,
                        "name": f"Mode {mode}",
                        "handle": f"mode-{mode}",
                        "execution_mode": mode,
                    },
                )
                assert created.status_code == 201
                patched = http.patch(
                    f"/v1/agents/{created.json()['id']}",
                    headers=alice_h,
                    json={"model_profile": "gemma"},
                )
                assert patched.status_code == 422
                assert patched.json()["error"]["code"] == "INVALID_MODEL_PROFILE"

            # Hosted agent binds profile, preserves it across unrelated PATCHes, and clears on null.
            agent = _make_hosted_agent(
                http, team["project"], alice_h, "gemma-agent", model_profile="gemma"
            )
            assert agent["model_profile"] == "gemma"
            assert agent["model"] == "google/gemma-4-31B-it"
            assert agent["model_profile_label"] == "Gemma 4 31B"
            assert agent["model_profile_available"] is True

            renamed = http.patch(
                f"/v1/agents/{agent['id']}",
                headers=alice_h,
                json={"name": "Gemma Renamed"},
            )
            assert renamed.status_code == 200
            assert renamed.json()["model_profile"] == "gemma"

            cleared = http.patch(
                f"/v1/agents/{agent['id']}",
                headers=alice_h,
                json={"model_profile": None},
            )
            assert cleared.status_code == 200
            assert cleared.json()["model_profile"] is None
            assert cleared.json()["model"] == "default-model"
    finally:
        db.close()


def test_removed_model_profile_fails_visibly_on_creation_and_execution(tmp_path, monkeypatch):
    profiles = {
        "gemma": {
            "label": "Gemma 4 31B",
            "model_name": "google/gemma-4-31B-it",
            "max_tokens": 16384,
        }
    }
    settings_with = _profile_settings(tmp_path, profiles, model_provider="openai")
    settings_without = _profile_settings(tmp_path, {}, model_provider="openai")
    settings_mutated = _profile_settings(
        tmp_path,
        {"gemma": {"model_name": "google/gemma-5-different", "max_tokens": 16384}},
        model_provider="openai",
    )
    db = Database(settings_with.database_url)
    try:
        # Phase 1: create agent and freeze one task while profile exists.
        with TestClient(create_app(settings_with, db), headers={"X-Markov-Client": "web"}) as http:
            team = _setup_team_for_client(http)
            alice_h = team["alice"]["headers"]
            agent = _make_hosted_agent(
                http, team["project"], alice_h, "gemma-lead", model_profile="gemma"
            )
            t1_resp = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "frozen-before-removal"},
                json={
                    "title": "Frozen task",
                    "body": "Analyze proposal.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": agent["id"],
                    "kind": "analysis",
                },
            )
            assert t1_resp.status_code == 201, t1_resp.text
            t1 = t1_resp.json()["task"]
            t2_resp = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "frozen-before-mutation"},
                json={
                    "title": "Frozen task 2",
                    "body": "Analyze proposal again.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": agent["id"],
                    "kind": "analysis",
                },
            )
            assert t2_resp.status_code == 201
            t2 = t2_resp.json()["task"]

        # Phase 2: restart server WITHOUT "gemma" profile.
        called = 0

        def fail_if_called(request):
            nonlocal called
            called += 1
            return httpx.Response(500, text="must not call upstream")

        _intercept_provider(monkeypatch, fail_if_called)

        with TestClient(
            create_app(settings_without, db), headers={"X-Markov-Client": "web"}
        ) as http:
            # Project view degrades gracefully and flags model_profile_available=False.
            proj = http.get(f"/v1/projects/{team['project']['id']}", headers=alice_h)
            assert proj.status_code == 200
            seen = next(a for a in proj.json()["agents"] if a["id"] == agent["id"])
            assert seen["model_profile"] == "gemma"
            assert seen["model_profile_available"] is False
            assert seen["model"] is None

            # New task creation fails clearly with 422 MODEL_PROFILE_UNAVAILABLE.
            blocked = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "after-removal-new"},
                json={
                    "title": "Should fail",
                    "body": "Analyze proposal.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": agent["id"],
                    "kind": "analysis",
                },
            )
            assert blocked.status_code == 422
            assert blocked.json()["error"]["code"] == "MODEL_PROFILE_UNAVAILABLE"

            # Task readiness reports model_profile_unavailable.
            ready = http.get(f"/v1/tasks/{t1['id']}", headers=alice_h).json()["readiness"]
            assert ready["code"] == "model_profile_unavailable"

            # Worker execution fails visibly with ModelError without calling upstream!
            _run_task(db, settings_without, t1["id"])
            failed = http.get(f"/v1/tasks/{t1['id']}", headers=alice_h).json()
            assert failed["status"] == "failed"
            assert failed["result"] is None
            assert "gemma" in failed["error"]
            assert "No substitute model was called" in failed["error"]
            assert called == 0

        # Phase 3: profile key restored with a DIFFERENT model_name -> still fails visibly!
        _run_task(db, settings_mutated, t2["id"])
        with TestClient(
            create_app(settings_mutated, db), headers={"X-Markov-Client": "web"}
        ) as http:
            failed2 = http.get(f"/v1/tasks/{t2['id']}", headers=alice_h).json()
            assert failed2["status"] == "failed"
            assert failed2["result"] is None
            assert "no longer matches" in failed2["error"]
            assert called == 0
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 3. Heterogeneous 3-seat Peer Review & Roundtable via httpx.MockTransport
# ---------------------------------------------------------------------------


def test_heterogeneous_three_seat_peer_review_calls_distinct_models(tmp_path, monkeypatch):
    lead_key = "lead-key-" + secrets.token_hex(8)
    chal_key = "chal-key-" + secrets.token_hex(8)
    gap_key = "gap-key-" + secrets.token_hex(8)
    settings = _profile_settings(
        tmp_path,
        {
            "lead_prof": {
                "label": "Lead Model A",
                "model_name": "model-a-lead",
                "base_url": "http://lead.invalid/v1",
                "api_key": lead_key,
                "max_tokens": 4096,
                "timeout_seconds": 120,
                "input_price_per_million": 1.0,
                "output_price_per_million": 2.0,
            },
            "chal_prof": {
                "label": "Challenger Model B",
                "model_name": "model-b-challenger",
                "base_url": "http://challenger.invalid/v1",
                "api_key": chal_key,
                "max_tokens": 8192,
                "timeout_seconds": 240,
                "input_price_per_million": 3.0,
                "output_price_per_million": 6.0,
            },
            "gap_prof": {
                "label": "Gap-Finder Model C",
                "model_name": "model-c-gap",
                "base_url": "http://gap.invalid/v1",
                "api_key": gap_key,
                "max_tokens": 16384,
                "timeout_seconds": 180,
                "input_price_per_million": 0.0,
                "output_price_per_million": 0.0,
            },
        },
        model_provider="openai",
    )
    recorded: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_ctx = json.loads(body["messages"][1]["content"])
        collab = user_ctx.get("collaboration") or {}
        recorded.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "model": body["model"],
                "max_tokens": body["max_tokens"],
                "mode": collab.get("mode") or "draft",
                "role": collab.get("role") or "lead",
            }
        )
        if not collab:
            content = json.dumps(
                {
                    "summary": "Initial draft: leases require explicit reconciliation.",
                    "citations": ["proposal.md"],
                    "unknowns": ["Clock skew tolerance not specified."],
                }
            )
            usage = {"prompt_tokens": 1000, "completion_tokens": 500}
        elif collab.get("role") == "challenger":
            content = json.dumps(
                {
                    "summary": "Challenger critique on lease expiry.",
                    "citations": ["proposal.md"],
                    "unknowns": [],
                    "objections": [
                        {
                            "kind": "overreach",
                            "severity": "blocker",
                            "target": {"kind": "criterion", "criterion_id": "ac-1"},
                            "rationale": "Draft does not enumerate split-brain failure cases.",
                            "citations": ["proposal.md"],
                        }
                    ],
                }
            )
            usage = {"prompt_tokens": 2000, "completion_tokens": 500}
        elif collab.get("role") == "gap_finder":
            content = json.dumps(
                {
                    "summary": "Gap-finder review of missing input details.",
                    "citations": ["proposal.md"],
                    "unknowns": [],
                    "objections": [
                        {
                            "kind": "missing_coverage",
                            "severity": "major",
                            "target": {"kind": "input", "path": "proposal.md"},
                            "rationale": "Heartbeat cadence is omitted.",
                            "citations": ["proposal.md"],
                        }
                    ],
                }
            )
            usage = {"prompt_tokens": 1500, "completion_tokens": 400}
        else:
            content = json.dumps(
                {
                    "summary": (
                        "Revised analysis: split-brain failure cases are now enumerated, "
                        "and heartbeat cadence remains open for operator decision."
                    ),
                    "citations": ["proposal.md"],
                    "unknowns": ["Heartbeat cadence needs empirical measurement."],
                    "dispositions": [
                        {
                            "objection_id": "obj-1",
                            "status": "addressed",
                            "passage": "split-brain failure cases are now enumerated",
                        },
                        {
                            "objection_id": "obj-2",
                            "status": "open",
                            "rationale": "Heartbeat cadence depends on deployment profile.",
                        },
                    ],
                }
            )
            usage = {"prompt_tokens": 3000, "completion_tokens": 1000}
        return httpx.Response(
            200,
            json={
                "id": f"resp-{len(recorded)}",
                "model": body["model"],
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": usage,
            },
        )

    _intercept_provider(monkeypatch, handler)
    db = Database(settings.database_url)
    try:
        with TestClient(create_app(settings, db), headers={"X-Markov-Client": "web"}) as http:
            team = _setup_team_for_client(http)
            alice_h = team["alice"]["headers"]
            lead = _make_hosted_agent(
                http, team["project"], alice_h, "lead-a", model_profile="lead_prof"
            )
            challenger = _make_hosted_agent(
                http, team["project"], alice_h, "chal-b", model_profile="chal_prof"
            )
            gap = _make_hosted_agent(
                http, team["project"], alice_h, "gap-c", model_profile="gap_prof"
            )
            created = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "hetero-peer-review"},
                json={
                    "title": "Three-model peer review",
                    "body": "Assess lease recovery failure cases.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": lead["id"],
                    "kind": "analysis",
                    "peer_agent_id": challenger["id"],
                    "gap_finder_agent_id": gap["id"],
                    "acceptance_criteria": ["List split-brain failure cases."],
                },
            )
            assert created.status_code == 201, created.text
            task = created.json()["task"]
            manifest = task["manifest"]

            # Verify frozen seat model metadata and absence of any URL or secret.
            assert manifest["agent"]["model_profile"] == "lead_prof"
            assert manifest["agent"]["model_name"] == "model-a-lead"
            assert manifest["agent"]["max_output_tokens"] == 4096
            assert manifest["peer"]["model_profile"] == "chal_prof"
            assert manifest["peer"]["model_name"] == "model-b-challenger"
            assert manifest["peer"]["max_output_tokens"] == 8192
            assert manifest["gap_finder"]["model_profile"] == "gap_prof"
            assert manifest["gap_finder"]["model_name"] == "model-c-gap"
            assert manifest["gap_finder"]["max_output_tokens"] == 16384
            assert manifest["limits"]["max_output_tokens"] == 4096
            # Lead(120) + max(Chal 240, Gap 180) + 2*Lead(240) + 30 = 630s
            assert manifest["limits"]["max_runtime_seconds"] == 630
            manifest_raw = json.dumps(manifest)
            for secret in (
                lead_key,
                chal_key,
                gap_key,
                "lead.invalid",
                "challenger.invalid",
                "gap.invalid",
            ):
                assert secret not in manifest_raw

            _run_task(db, settings, task["id"])
            detail = http.get(f"/v1/tasks/{task['id']}", headers=alice_h).json()
            assert detail["status"] == "succeeded", detail["error"]
            assert detail["result"]["trust"] == "shared_context"
            assert detail["result"]["validation_status"] == "not_run"

            # Verify exact per-seat HTTP calls.
            by_key = {(r["mode"], r["role"]): r for r in recorded}
            assert by_key[("draft", "lead")] == {
                "url": "http://lead.invalid/v1/chat/completions",
                "auth": f"Bearer {lead_key}",
                "model": "model-a-lead",
                "max_tokens": 4096,
                "mode": "draft",
                "role": "lead",
            }
            assert by_key[("review", "challenger")] == {
                "url": "http://challenger.invalid/v1/chat/completions",
                "auth": f"Bearer {chal_key}",
                "model": "model-b-challenger",
                "max_tokens": 8192,
                "mode": "review",
                "role": "challenger",
            }
            assert by_key[("review", "gap_finder")] == {
                "url": "http://gap.invalid/v1/chat/completions",
                "auth": f"Bearer {gap_key}",
                "model": "model-c-gap",
                "max_tokens": 16384,
                "mode": "review",
                "role": "gap_finder",
            }
            assert by_key[("synthesize", "lead")] == {
                "url": "http://lead.invalid/v1/chat/completions",
                "auth": f"Bearer {lead_key}",
                "model": "model-a-lead",
                "max_tokens": 4096,
                "mode": "synthesize",
                "role": "lead",
            }

            # Verify evidence.calls, evidence.models, and cost aggregation.
            ev = detail["evidence"][0]
            assert ev["trust"] == "shared_context"
            details = ev["details"]
            assert details["model"] == "model-a-lead"
            assert details["model_profile"] == "lead_prof"
            assert details["models"] == ["model-a-lead", "model-b-challenger", "model-c-gap"]
            assert len(details["calls"]) == 4
            assert [(c["role"], c["model_profile"], c["model"]) for c in details["calls"]] == [
                ("lead", "lead_prof", "model-a-lead"),
                ("challenger", "chal_prof", "model-b-challenger"),
                ("gap_finder", "gap_prof", "model-c-gap"),
                ("lead", "lead_prof", "model-a-lead"),
            ]
            # Expected cost:
            # draft: (1000*1 + 500*2)/1e6 = 0.002
            # chal:  (2000*3 + 500*6)/1e6 = 0.009
            # gap:   0.0
            # synth: (3000*1 + 1000*2)/1e6 = 0.005
            assert details["cost_usd"] == pytest.approx(0.016)

            # Verify collaboration & result message provenance carries model & model_profile.
            with db.session() as session:
                msgs = list(session.query(Message).filter(Message.task_id == task["id"]).all())
            reviews = {
                m.provenance.get("role"): m for m in msgs if m.intent == "peer_review_submitted"
            }
            assert reviews["challenger"].provenance["model"] == "model-b-challenger"
            assert reviews["challenger"].provenance["model_profile"] == "chal_prof"
            assert reviews["challenger"].provenance["mode"] == "shared_context"
            assert reviews["gap_finder"].provenance["model"] == "model-c-gap"
            assert reviews["gap_finder"].provenance["model_profile"] == "gap_prof"
            result_msg = next(m for m in msgs if m.intent == "result")
            assert result_msg.provenance["trust"] == "shared_context"
            assert result_msg.provenance["model"] == "model-a-lead"
            assert result_msg.provenance["model_profile"] == "lead_prof"
            assert result_msg.provenance["models"] == [
                "model-a-lead",
                "model-b-challenger",
                "model-c-gap",
            ]
    finally:
        db.close()


def test_heterogeneous_roundtable_calls_distinct_models_and_inherits_defaults(
    tmp_path, monkeypatch
):
    settings = _profile_settings(
        tmp_path,
        {
            "gemma": {
                "label": "Gemma 4",
                "model_name": "google/gemma-4-31B-it",
                "max_tokens": 6000,
            },
            "qwen": {"label": "Qwen 3", "model_name": "Qwen/Qwen3-235B", "max_tokens": 10000},
        },
        model_provider="openai",
        model_name="default-lead-model",
        model_max_tokens=4096,
    )
    calls_seen: list[tuple[str, int, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        ctx = json.loads(body["messages"][1]["content"])
        mode = (ctx.get("collaboration") or {}).get("mode") or "draft"
        calls_seen.append((body["model"], body["max_tokens"], mode))
        return httpx.Response(
            200,
            json={
                "id": f"rt-{len(calls_seen)}",
                "model": body["model"],
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "summary": f"Answer from {body['model']} ({mode}).",
                                    "citations": ["proposal.md"],
                                    "unknowns": [],
                                }
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )

    _intercept_provider(monkeypatch, handler)
    db = Database(settings.database_url)
    try:
        with TestClient(create_app(settings, db), headers={"X-Markov-Client": "web"}) as http:
            team = _setup_team_for_client(http)
            alice_h = team["alice"]["headers"]
            lead = _make_hosted_agent(http, team["project"], alice_h, "rt-lead")  # default
            seat1 = _make_hosted_agent(
                http, team["project"], alice_h, "rt-gemma", model_profile="gemma"
            )
            seat2 = _make_hosted_agent(
                http, team["project"], alice_h, "rt-qwen", model_profile="qwen"
            )
            created = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "hetero-roundtable"},
                json={
                    "title": "Heterogeneous roundtable",
                    "body": "Give independent views on proposal.md.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": lead["id"],
                    "kind": "analysis",
                    "roundtable_agent_ids": [seat1["id"], seat2["id"]],
                },
            )
            assert created.status_code == 201, created.text
            task = created.json()["task"]
            rt_manifest = task["manifest"]["roundtable"]
            assert [
                (m["model_profile"], m["model_name"], m["max_output_tokens"]) for m in rt_manifest
            ] == [
                ("gemma", "google/gemma-4-31B-it", 6000),
                ("qwen", "Qwen/Qwen3-235B", 10000),
            ]
            assert task["manifest"]["agent"]["model_profile"] is None
            assert task["manifest"]["agent"]["model_name"] == "default-lead-model"
            assert task["manifest"]["agent"]["max_output_tokens"] == 4096

            _run_task(db, settings, task["id"])
            detail = http.get(f"/v1/tasks/{task['id']}", headers=alice_h).json()
            assert detail["status"] == "succeeded", detail["error"]
            assert detail["result"]["trust"] == "shared_context"
            assert sorted(calls_seen) == sorted(
                [
                    ("default-lead-model", 4096, "draft"),
                    ("google/gemma-4-31B-it", 6000, "independent"),
                    ("Qwen/Qwen3-235B", 10000, "independent"),
                    ("default-lead-model", 4096, "synthesize"),
                ]
            )
            ev_details = detail["evidence"][0]["details"]
            assert ev_details["models"] == [
                "default-lead-model",
                "google/gemma-4-31B-it",
                "Qwen/Qwen3-235B",
            ]
            with db.session() as session:
                rt_msgs = list(
                    session.query(Message)
                    .filter(Message.task_id == task["id"], Message.intent == "roundtable_answer")
                    .all()
                )
            assert {(m.provenance["model_profile"], m.provenance["model"]) for m in rt_msgs} == {
                ("gemma", "google/gemma-4-31B-it"),
                ("qwen", "Qwen/Qwen3-235B"),
            }
    finally:
        db.close()


def test_profile_specific_api_key_is_redacted_on_upstream_error(tmp_path, monkeypatch):
    profile_secret = "prof-secret-" + secrets.token_hex(16)
    settings = _profile_settings(
        tmp_path,
        {
            "gemma": {
                "model_name": "google/gemma-4-31B-it",
                "base_url": "http://gemma.invalid/v1",
                "api_key": profile_secret,
            }
        },
        model_provider="openai",
    )
    _intercept_provider(
        monkeypatch,
        lambda req: httpx.Response(401, json={"error": {"message": f"Bad key: {profile_secret}"}}),
    )
    package = {
        "manifest": {
            "goal": "Check redaction",
            "workspace": {"id": "w1", "title": "W", "goal": "G"},
            "checkpoint": {"id": "c1", "sequence": 1, "title": "C1", "summary": "S", "sha256": "h"},
            "decisions": [],
            "constraints": ["shared_only"],
            "output_contract": [],
            "agent": {
                "id": "a1",
                "name": "Gemma",
                "handle": "gemma-agent",
                "instructions": "",
                "model_profile": "gemma",
                "model_name": "google/gemma-4-31B-it",
                "max_output_tokens": 8192,
            },
            "limits": {"context_max_chars": 10000, "max_output_tokens": 8192},
        },
        "sources": [],
        "omitted": [],
    }
    with pytest.raises(ModelError) as exc:
        asyncio.run(analyze(settings, package))
    assert profile_secret not in str(exc.value)
    assert "[REDACTED]" in str(exc.value)


def test_mock_provider_records_frozen_model_profile_and_name(tmp_path):
    settings = _profile_settings(
        tmp_path,
        {"gemma": {"label": "Gemma 4", "model_name": "google/gemma-4-31B-it", "max_tokens": 16384}},
        model_provider="mock",
    )
    db = Database(settings.database_url)
    try:
        with TestClient(create_app(settings, db), headers={"X-Markov-Client": "web"}) as http:
            team = _setup_team_for_client(http)
            alice_h = team["alice"]["headers"]
            agent = _make_hosted_agent(
                http, team["project"], alice_h, "mock-gemma", model_profile="gemma"
            )
            created = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "mock-profile-test"},
                json={
                    "title": "Mock check",
                    "body": "Run deterministic mock with gemma profile.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": agent["id"],
                    "kind": "analysis",
                },
            )
            assert created.status_code == 201
            task_id = created.json()["task"]["id"]
            _run_task(db, settings, task_id)
            detail = http.get(f"/v1/tasks/{task_id}", headers=alice_h).json()
            assert detail["status"] == "succeeded"
            assert detail["result"]["trust"] == "synthetic"
            ev = detail["evidence"][0]["details"]
            assert ev["model_profile"] == "gemma"
            assert ev["model_name"] == "google/gemma-4-31B-it"
            assert "google/gemma-4-31B-it" in ev["model"]
            assert ev["calls"][0]["model_profile"] == "gemma"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 4. Per-requester acceptance policy (owner_only)
# ---------------------------------------------------------------------------


def test_owner_only_policy_lead_approval_and_recipes(client, team, database, config):
    alice_h = team["alice"]["headers"]
    bob_h = team["bob"]["headers"]
    agent = _make_hosted_agent(
        client, team["project"], alice_h, "alice-owner-only", policy="owner_only"
    )
    assert agent["policy"] == "owner_only"

    # 1. Owner's own analysis auto-queues without approval.
    own_req = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**alice_h, "Idempotency-Key": "owner-only-self"},
        json={
            "title": "Alice self analysis",
            "body": "Review proposal.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": agent["id"],
            "kind": "analysis",
        },
    )
    assert own_req.status_code == 201, own_req.text
    own_task = own_req.json()["task"]
    assert own_task["status"] == "queued"
    assert own_task["approval"] is None
    _run_task(database, config, own_task["id"])
    assert (
        client.get(f"/v1/tasks/{own_task['id']}", headers=alice_h).json()["status"] == "succeeded"
    )

    # 2. Teammate (Bob) analysis enters approval_required addressed to Alice.
    bob_req = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**bob_h, "Idempotency-Key": "owner-only-bob"},
        json={
            "title": "Bob asks Alice agent",
            "body": "Review proposal for Bob.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": agent["id"],
            "kind": "analysis",
        },
    )
    assert bob_req.status_code == 201, bob_req.text
    bob_task = bob_req.json()["task"]
    assert bob_task["status"] == "approval_required"
    approval = bob_task["approval"]
    assert approval is not None and approval["approver_id"] == team["alice"]["user"]["id"]

    # Bob cannot approve Alice's agent.
    bob_approve = client.post(
        f"/v1/approvals/{approval['id']}/resolve",
        headers=bob_h,
        json={"approved": True, "manifest_sha256": bob_task["manifest_sha256"], "note": "pls"},
    )
    assert bob_approve.status_code == 403

    # Alice approves exact manifest hash -> task queues and executes.
    alice_approve = client.post(
        f"/v1/approvals/{approval['id']}/resolve",
        headers=alice_h,
        json={"approved": True, "manifest_sha256": bob_task["manifest_sha256"], "note": "ok"},
    )
    assert alice_approve.status_code == 200
    assert alice_approve.json()["status"] == "queued"
    _run_task(database, config, bob_task["id"])
    assert client.get(f"/v1/tasks/{bob_task['id']}", headers=bob_h).json()["status"] == "succeeded"

    # 3. Recipes ALWAYS require exact owner approval even when owner files for owner_only agent.
    recipe_agent = client.post(
        "/v1/agents",
        headers=alice_h,
        json={
            "project_id": team["project"]["id"],
            "name": "Recipe OwnerOnly",
            "handle": "recipe-owner-only",
            "execution_mode": "connector",
            "policy": "owner_only",
        },
    ).json()
    enr = client.post(f"/v1/agents/{recipe_agent['id']}/enrollments", headers=alice_h).json()
    runner = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": enr["enrollment_token"],
            "name": "Recipe box",
            "platform": "Linux",
            "adapter": "recipes",
            "recipes": [
                {
                    "id": "unit",
                    "name": "Unit tests",
                    "argv": ["pytest"],
                    "workspace": ".",
                    "timeout_seconds": 60,
                }
            ],
        },
    ).json()
    exp_req = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**alice_h, "Idempotency-Key": "owner-only-recipe"},
        json={
            "title": "Run recipe",
            "body": "Run unit tests.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": recipe_agent["id"],
            "kind": "experiment",
            "runner_id": runner["runner"]["id"],
            "recipe_id": "unit",
        },
    )
    assert exp_req.status_code == 201
    assert exp_req.json()["task"]["status"] == "approval_required"

    # 4. Pre-claim tightening: Bob files while agent is auto -> Alice switches to owner_only
    # -> claim_task turns Bob's queued task into approval_required instead of claiming it!
    assert (
        client.patch(
            f"/v1/agents/{agent['id']}", headers=alice_h, json={"policy": "auto"}
        ).status_code
        == 200
    )
    bob_queued_body = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**bob_h, "Idempotency-Key": "tighten-before-claim"},
        json={
            "title": "Queued before tightening",
            "body": "Check policy re-check on claim.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": agent["id"],
            "kind": "analysis",
        },
    ).json()
    bob_queued = bob_queued_body["task"]
    bob_req_id = bob_queued_body["request"]["id"]
    assert bob_queued["status"] == "queued"
    assert bob_queued_body["request"]["status"] == "accepted"
    assert (
        client.patch(
            f"/v1/agents/{agent['id']}", headers=alice_h, json={"policy": "owner_only"}
        ).status_code
        == 200
    )
    worker = HostedWorker(database, config)
    assert [item for item in worker.tick() if item[1] == bob_queued["id"]] == []
    after_tick = client.get(f"/v1/tasks/{bob_queued['id']}", headers=alice_h).json()
    assert after_tick["status"] == "approval_required"
    assert after_tick["approval"]["approver_id"] == team["alice"]["user"]["id"]
    # M3: WorkRequest.status must update transactionally inside create_approval().
    with database.session() as db:
        req_row = db.get(WorkRequest, bob_req_id)
        assert req_row is not None and req_row.status == "approval_required"


def test_owner_only_policy_fleets_and_standing_requests(client, team, database, config):
    from markov.standing import StandingEvaluator

    alice_h = team["alice"]["headers"]
    lead = _make_hosted_agent(
        client, team["project"], alice_h, "fleet-owner-lead", policy="owner_only"
    )
    critic = _make_hosted_agent(
        client, team["project"], alice_h, "fleet-owner-critic", policy="owner_only"
    )
    fleet = client.post(
        "/v1/fleets",
        headers=alice_h,
        json={"project_id": team["project"]["id"], "handle": "owner-fleet", "name": "Owner Fleet"},
    ).json()
    assert (
        client.post(
            f"/v1/fleets/{fleet['id']}/members", headers=alice_h, json={"agent_id": lead["id"]}
        ).status_code
        == 201
    )
    # Owner's fleet batch auto-queues for owner_only agent.
    deleg = client.post(
        f"/v1/fleets/{fleet['id']}/delegations",
        headers={**alice_h, "Idempotency-Key": "fleet-owner-only-batch"},
        json={
            "workspace_id": team["workspace"]["id"],
            "checkpoint_id": team["checkpoint"]["id"],
            "items": [
                {
                    "target_agent_id": lead["id"],
                    "kind": "analysis",
                    "title": "Fleet owner_only task",
                    "body": "Analyze checkpoint.",
                }
            ],
        },
    )
    assert deleg.status_code == 201, deleg.text
    assert deleg.json()["delegations"][0]["task"]["status"] == "queued"

    # Owner's standing request can name owner_only lead AND owner_only challenger, and auto-queues!
    rule = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/standing-requests",
        headers=alice_h,
        json={
            "trigger": {"kind": "checkpoint_published"},
            "template": {
                "title": "Auto peer review on checkpoint",
                "body": "Review new checkpoint.",
                "target_id": lead["id"],
                "kind": "analysis",
                "peer_agent_id": critic["id"],
            },
            "max_firings": 1,
        },
    )
    assert rule.status_code == 201, rule.text
    # Publish checkpoint c2 to trigger standing request.
    draft = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/checkpoint-drafts",
        headers=alice_h,
        json={
            "title": "CP2",
            "summary": "Second checkpoint.",
            "files": [{"path": "proposal.md", "content": "# Proposal v2\nUpdated."}],
        },
    ).json()["draft"]
    client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=alice_h,
        json={"manifest_sha256": draft["manifest_sha256"]},
    )
    StandingEvaluator(database, config).tick()
    detail = client.get(f"/v1/standing-requests/{rule.json()['id']}", headers=alice_h).json()
    assert detail["firings"][0]["outcome"] == "fired"
    fired_task = client.get(f"/v1/tasks/{detail['firings'][0]['task_id']}", headers=alice_h).json()
    assert fired_task["status"] == "queued"


def test_owner_only_secondary_seats_creation_claim_and_midflight_tightening(
    client, team, database, config, monkeypatch
):
    alice_h = team["alice"]["headers"]
    bob_h = team["bob"]["headers"]

    alice_lead = _make_hosted_agent(client, team["project"], alice_h, "a-lead", policy="auto")
    alice_chal = _make_hosted_agent(client, team["project"], alice_h, "a-chal", policy="owner_only")
    alice_gap = _make_hosted_agent(client, team["project"], alice_h, "a-gap", policy="owner_only")
    bob_lead = _make_hosted_agent(client, team["project"], bob_h, "b-lead", policy="auto")

    # 1. Owner (Alice) can use her own owner_only agents as challenger, gap-finder, and roundtable!
    alice_pr = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**alice_h, "Idempotency-Key": "alice-owner-only-seats"},
        json={
            "title": "Alice peer review",
            "body": "Review proposal.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": alice_lead["id"],
            "kind": "analysis",
            "peer_agent_id": alice_chal["id"],
            "gap_finder_agent_id": alice_gap["id"],
        },
    )
    assert alice_pr.status_code == 201, alice_pr.text
    _run_task(database, config, alice_pr.json()["task"]["id"])
    assert (
        client.get(f"/v1/tasks/{alice_pr.json()['task']['id']}", headers=alice_h).json()["status"]
        == "succeeded"
    )

    alice_rt = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**alice_h, "Idempotency-Key": "alice-owner-only-rt"},
        json={
            "title": "Alice roundtable",
            "body": "Independent answers.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": alice_lead["id"],
            "kind": "analysis",
            "roundtable_agent_ids": [alice_chal["id"], alice_gap["id"]],
        },
    )
    assert alice_rt.status_code == 201, alice_rt.text
    _run_task(database, config, alice_rt.json()["task"]["id"])
    assert (
        client.get(f"/v1/tasks/{alice_rt.json()['task']['id']}", headers=alice_h).json()["status"]
        == "succeeded"
    )

    # 2. Teammate (Bob) is refused at request creation for challenger, gap-finder, AND roundtable!
    for field, val in (
        ("peer_agent_id", alice_chal["id"]),
        ("gap_finder_agent_id", alice_gap["id"]),
        ("roundtable_agent_ids", [alice_chal["id"]]),
    ):
        refused = client.post(
            f"/v1/workspaces/{team['workspace']['id']}/requests",
            headers={**bob_h, "Idempotency-Key": f"bob-refused-{field}"},
            json={
                "title": "Bob tries Alice owner_only seat",
                "body": "Should be refused.",
                "checkpoint_id": team["checkpoint"]["id"],
                "target_kind": "agent",
                "target_id": bob_lead["id"],
                "kind": "analysis",
                field: val,
            },
        )
        assert refused.status_code == 422, refused.text
        assert refused.json()["error"]["code"] == "CAPABILITY_UNAVAILABLE"

    # 3. Pre-claim tightening of a secondary seat blocks claim & reports peer_unavailable.
    client.patch(f"/v1/agents/{alice_chal['id']}", headers=alice_h, json={"policy": "auto"})
    bob_rt = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**bob_h, "Idempotency-Key": "bob-rt-preclaim-tighten"},
        json={
            "title": "Bob roundtable tightened before claim",
            "body": "Check pre-claim tightening.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": bob_lead["id"],
            "kind": "analysis",
            "roundtable_agent_ids": [alice_chal["id"]],
        },
    )
    assert bob_rt.status_code == 201
    rt_id = bob_rt.json()["task"]["id"]
    client.patch(f"/v1/agents/{alice_chal['id']}", headers=alice_h, json={"policy": "owner_only"})
    assert (
        client.get(f"/v1/tasks/{rt_id}", headers=bob_h).json()["readiness"]["code"]
        == "peer_unavailable"
    )
    assert [item for item in HostedWorker(database, config).tick() if item[1] == rt_id] == []
    client.post(f"/v1/tasks/{rt_id}/cancel", headers=bob_h)

    # 4. Mid-flight tightening: Bob's peer review is claimed while alice_chal is auto;
    # right after lead draft finishes, Alice tightens alice_chal to owner_only -> worker fails cleanly!
    client.patch(f"/v1/agents/{alice_chal['id']}", headers=alice_h, json={"policy": "auto"})
    bob_pr = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**bob_h, "Idempotency-Key": "bob-pr-midflight-tighten"},
        json={
            "title": "Bob PR midflight tighten",
            "body": "Tighten peer midflight.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": bob_lead["id"],
            "kind": "analysis",
            "peer_agent_id": alice_chal["id"],
        },
    )
    assert bob_pr.status_code == 201
    pr_id = bob_pr.json()["task"]["id"]

    import markov.worker as worker_module

    orig_analyze = worker_module.analyze
    secondary_called = False

    async def tightening_analyze(settings, package, *, persona=None, collaboration=None):
        nonlocal secondary_called
        if persona is not None:
            secondary_called = True
        reply = await orig_analyze(settings, package, persona=persona, collaboration=collaboration)
        if persona is None and collaboration is None:
            # Right after lead draft finishes, Alice tightens her challenger to owner_only!
            with database.session(write=True) as db:
                db.get(Agent, alice_chal["id"]).policy = "owner_only"
        return reply

    monkeypatch.setattr(worker_module, "analyze", tightening_analyze)
    _run_task(database, config, pr_id)
    failed = client.get(f"/v1/tasks/{pr_id}", headers=bob_h).json()
    assert failed["status"] == "failed"
    assert failed["result"] is None
    assert "delegation changed" in failed["error"]
    assert secondary_called is False


def test_acp_agent_forces_manual_on_create_and_supports_owner_only_for_read(client, team):
    alice_h = team["alice"]["headers"]
    bob_h = team["bob"]["headers"]

    # Creating an ACP agent with policy="owner_only" MUST still force "manual"!
    acp_agent = client.post(
        "/v1/agents",
        headers=alice_h,
        json={
            "project_id": team["project"]["id"],
            "name": "ACP Policy Test",
            "handle": "acp-owner-only",
            "execution_mode": "acp",
            "policy": "owner_only",
        },
    )
    assert acp_agent.status_code == 201, acp_agent.text
    agent = acp_agent.json()
    assert agent["policy"] == "manual"

    runner = _enroll_acp(client, alice_h, agent["id"])

    # Owner switches ACP agent to owner_only.
    patched = client.patch(
        f"/v1/agents/{agent['id']}", headers=alice_h, json={"policy": "owner_only"}
    )
    assert patched.status_code == 200
    assert patched.json()["policy"] == "owner_only"

    # Owner's acp_read auto-queues.
    alice_read = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**alice_h, "Idempotency-Key": "acp-owner-only-alice-read"},
        json={
            "title": "Alice ACP read",
            "body": "Read proposal.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": agent["id"],
            "kind": "analysis",
        },
    )
    assert alice_read.status_code == 201, alice_read.text
    assert alice_read.json()["task"]["operation"] == "acp_read"
    assert alice_read.json()["task"]["status"] == "queued"

    # Teammate's acp_read requires exact owner approval!
    bob_read = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**bob_h, "Idempotency-Key": "acp-owner-only-bob-read"},
        json={
            "title": "Bob ACP read",
            "body": "Read proposal.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": agent["id"],
            "kind": "analysis",
        },
    )
    assert bob_read.status_code == 201, bob_read.text
    assert bob_read.json()["task"]["operation"] == "acp_read"
    assert bob_read.json()["task"]["status"] == "approval_required"

    # Owner's acp_execute STILL requires exact owner approval!
    alice_exec = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**alice_h, "Idempotency-Key": "acp-owner-only-alice-exec"},
        json={
            "title": "Alice ACP exec",
            "body": "Run tests.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": agent["id"],
            "kind": "experiment",
            "runner_id": runner["runner"]["id"],
            "acp_profile": "exec_tests",
        },
    )
    assert alice_exec.status_code == 201, alice_exec.text
    assert alice_exec.json()["task"]["operation"] == "acp_execute"
    assert alice_exec.json()["task"]["status"] == "approval_required"


# ---------------------------------------------------------------------------
# 5. CLI (agent create / agent update / doctor)
# ---------------------------------------------------------------------------


def test_cli_agent_create_update_and_doctor_profiles(tmp_path, monkeypatch):
    secret = "doctor-secret-" + secrets.token_hex(12)
    settings = _profile_settings(
        tmp_path,
        {
            "gemma": {
                "label": "Gemma 4 31B (Hosted)",
                "model_name": "google/gemma-4-31B-it",
                "base_url": "http://localhost:11434/v1",
                "api_key": secret,
                "max_tokens": 16384,
            }
        },
        model_provider="mock",
    )
    db = Database(settings.database_url)
    runner = CliRunner()
    try:
        # 1. `markov doctor` lists model_profiles and never prints api_key.
        monkeypatch.setattr("markov.cli.get_settings", lambda: settings)
        doc = runner.invoke(cli_app, ["doctor"])
        assert doc.exit_code == 0, doc.output
        assert "Model profiles (1):" in doc.output
        assert "gemma" in doc.output
        assert "google/gemma-4-31B-it" in doc.output
        assert "16384" in doc.output
        assert secret not in doc.output

        # 2. `markov agent create` and `markov agent update` against real HTTP server.
        import socket
        import threading
        import time

        import uvicorn

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = create_app(settings, db)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        base_url = f"http://127.0.0.1:{port}"
        try:
            with TestClient(app, headers={"X-Markov-Client": "web"}) as http:
                team = _setup_team_for_client(http)
            env = {
                "MARKOV_URL": base_url,
                "MARKOV_TOKEN": team["alice"]["token"],
            }
            created = runner.invoke(
                cli_app,
                [
                    "agent",
                    "create",
                    "--project",
                    team["project"]["id"],
                    "--name",
                    "CLI Gemma",
                    "--handle",
                    "cli-gemma",
                    "--policy",
                    "owner_only",
                    "--model-profile",
                    "gemma",
                ],
                env=env,
            )
            assert created.exit_code == 0, created.output
            created_agent = json.loads(created.output)
            assert created_agent["policy"] == "owner_only"
            assert created_agent["model_profile"] == "gemma"

            updated = runner.invoke(
                cli_app,
                [
                    "agent",
                    "update",
                    created_agent["id"],
                    "--policy",
                    "manual",
                    "--model-profile",
                    "default",
                ],
                env=env,
            )
            assert updated.exit_code == 0, updated.output
            updated_agent = json.loads(updated.output)
            assert updated_agent["policy"] == "manual"
            assert updated_agent["model_profile"] is None
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            sock.close()
    finally:
        get_settings.cache_clear()
        db.close()


# ---------------------------------------------------------------------------
# 6. Migration 0021 upgrade / downgrade test
# ---------------------------------------------------------------------------


def test_migration_0021_upgrade_and_downgrade(tmp_path):
    db = Database(f"sqlite:///{tmp_path / 'mig21.db'}")
    try:
        cfg = migration_config()
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0020")
        cols_20 = {c["name"] for c in inspect(db.engine).get_columns("agents")}
        assert "model_profile" not in cols_20

        # Seed minimal rows at 0020.
        with db.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (id, created_at, email, handle, name, password_hash, active) "
                    "VALUES ('u1', 1.0, 'u1@example.org', 'u1', 'User One', 'hash', 1)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO teams (id, created_at, name, owner_id) "
                    "VALUES ('t1', 1.0, 'Team', 'u1')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO projects (id, created_at, tenant_id, name, description, repository, owner_id, color) "
                    "VALUES ('p1', 1.0, 't1', 'Proj', '', '', 'u1', 'sage')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO agents (id, created_at, tenant_id, project_id, owner_id, name, handle, "
                    "description, instructions, tagline, capabilities, execution_mode, policy, paused) "
                    "VALUES ('a1', 1.0, 't1', 'p1', 'u1', 'Agent', 'a1', '', '', '', '[]', 'hosted', 'auto', 0)"
                )
            )

        # Upgrade 0020 -> 0021.
        upgrade_database(db.engine)
        cols_21 = {c["name"]: c for c in inspect(db.engine).get_columns("agents")}
        assert "model_profile" in cols_21
        assert cols_21["model_profile"]["nullable"] is True
        with db.engine.begin() as conn:
            # M7: PRAGMA foreign_keys MUST be restored to 1 outside the migration transaction!
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
            assert conn.scalar(text("SELECT model_profile FROM agents WHERE id = 'a1'")) is None
            conn.execute(
                text(
                    "UPDATE agents SET model_profile = 'gemma', policy = 'owner_only' WHERE id = 'a1'"
                )
            )

        # Downgrade 0021 -> 0020: drops column and tightens owner_only -> manual safely.
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.downgrade(cfg, "0020")
        cols_down = {c["name"] for c in inspect(db.engine).get_columns("agents")}
        assert "model_profile" not in cols_down
        with db.engine.connect() as conn:
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
            assert conn.scalar(text("SELECT policy FROM agents WHERE id = 'a1'")) == "manual"

        # Re-upgrade to head cleanly and verify PRAGMA foreign_keys stays 1.
        upgrade_database(db.engine)
        with db.engine.connect() as conn:
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
        assert "model_profile" in {c["name"] for c in inspect(db.engine).get_columns("agents")}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 7. PR #89 Review Regression Tests (H1-H4, M1-M8, L1-L3)
# ---------------------------------------------------------------------------


def test_h1_frozen_model_name_enforced_for_default_and_renamed_profiles(tmp_path, monkeypatch):
    """H1: Both named profile renames AND instance-default model changes fail visibly in readiness & execution."""
    settings_v1 = _profile_settings(
        tmp_path,
        {"gemma": {"model_name": "google/gemma-4-31B-it", "max_tokens": 8192}},
        model_provider="openai",
        model_name="default-v1",
    )
    settings_v2 = _profile_settings(
        tmp_path,
        {"gemma": {"model_name": "google/gemma-5-99B-it", "max_tokens": 8192}},
        model_provider="openai",
        model_name="default-v2",
    )
    db = Database(settings_v1.database_url)
    try:
        with TestClient(create_app(settings_v1, db), headers={"X-Markov-Client": "web"}) as http:
            team = _setup_team_for_client(http)
            alice_h = team["alice"]["headers"]
            default_agent = _make_hosted_agent(http, team["project"], alice_h, "default-lead")
            named_agent = _make_hosted_agent(
                http, team["project"], alice_h, "named-lead", model_profile="gemma"
            )
            t_default = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "h1-default"},
                json={
                    "title": "Default model task",
                    "body": "Analyze proposal.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": default_agent["id"],
                    "kind": "analysis",
                },
            ).json()["task"]
            t_named = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "h1-named"},
                json={
                    "title": "Named profile task",
                    "body": "Analyze proposal.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": named_agent["id"],
                    "kind": "analysis",
                },
            ).json()["task"]

        called = 0

        def fail_if_called(request):
            nonlocal called
            called += 1
            return httpx.Response(500, text="must not call upstream")

        _intercept_provider(monkeypatch, fail_if_called)

        with TestClient(create_app(settings_v2, db), headers={"X-Markov-Client": "web"}) as http:
            # Readiness catches BOTH changed instance default AND renamed named profile!
            assert (
                http.get(f"/v1/tasks/{t_default['id']}", headers=alice_h).json()["readiness"][
                    "code"
                ]
                == "model_profile_unavailable"
            )
            assert (
                http.get(f"/v1/tasks/{t_named['id']}", headers=alice_h).json()["readiness"]["code"]
                == "model_profile_unavailable"
            )

            # Worker fails BOTH visibly without calling upstream!
            worker = HostedWorker(db, settings_v2)
            claimed = worker.tick()
            assert {item[1] for item in claimed} == {t_default["id"], t_named["id"]}
            for item in claimed:
                asyncio.run(worker.run_claimed(*item))
            d_fail = http.get(f"/v1/tasks/{t_default['id']}", headers=alice_h).json()
            n_fail = http.get(f"/v1/tasks/{t_named['id']}", headers=alice_h).json()
            assert d_fail["status"] == "failed" and "instance default" in d_fail["error"]
            assert n_fail["status"] == "failed" and "profile 'gemma'" in n_fail["error"]
            assert called == 0

        # Legacy manifest without model_name remains backwards-compatible!
        legacy_pkg = {
            "manifest": {
                "goal": "Legacy task",
                "workspace": {"id": "w1", "title": "W", "goal": "G"},
                "checkpoint": {
                    "id": "c1",
                    "sequence": 1,
                    "title": "C1",
                    "summary": "S",
                    "sha256": "h",
                },
                "decisions": [],
                "constraints": ["shared_only"],
                "output_contract": [],
                "agent": {"id": "a1", "name": "Legacy", "handle": "legacy", "instructions": ""},
                "limits": {"context_max_chars": 10000, "max_output_tokens": 1000},
            },
            "sources": [],
            "omitted": [],
        }
        mock_v2 = settings_v2.model_copy(update={"model_provider": "mock"})
        reply = asyncio.run(analyze(mock_v2, legacy_pkg))
        assert reply.metadata["model"] == "deterministic-v1"
    finally:
        db.close()


def test_h2_hosted_analysis_cannot_be_claimed_by_outbound_openai_connector(tmp_path):
    """H2: Hosted analysis freezes operation.runtime='hosted' and refuses outbound openai runners."""
    settings = _profile_settings(
        tmp_path,
        {"gemma": {"model_name": "google/gemma-4-31B-it", "max_tokens": 16384}},
        model_provider="mock",
    )
    db = Database(settings.database_url)
    try:
        with TestClient(create_app(settings, db), headers={"X-Markov-Client": "web"}) as http:
            team = _setup_team_for_client(http)
            alice_h = team["alice"]["headers"]
            hosted_agent = _make_hosted_agent(
                http, team["project"], alice_h, "hosted-bound", model_profile="gemma"
            )
            # Enroll an outbound openai connector runner on that hosted agent identity.
            enr = http.post(f"/v1/agents/{hosted_agent['id']}/enrollments", headers=alice_h).json()
            conn_runner = http.post(
                "/v1/runners/enroll",
                json={
                    "enrollment_token": enr["enrollment_token"],
                    "name": "Outbound OpenAI",
                    "platform": "Linux",
                    "adapter": "openai",
                },
            ).json()

            created = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "h2-hosted-runtime"},
                json={
                    "title": "Hosted bound analysis",
                    "body": "Must run on hosted worker only.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": hosted_agent["id"],
                    "kind": "analysis",
                },
            )
            assert created.status_code == 201, created.text
            task = created.json()["task"]
            assert task["manifest"]["operation"]["runtime"] == "hosted"

            # Outbound openai runner MUST NOT claim this hosted task!
            stolen = http.post(
                f"/v1/runners/{conn_runner['runner']['id']}/claim",
                headers={"Authorization": f"Bearer {conn_runner['token']}"},
            )
            assert stolen.status_code == 200
            assert stolen.json()["task"] is None

            # HostedWorker DOES claim and run it cleanly.
            _run_task(db, settings, task["id"])
            assert (
                http.get(f"/v1/tasks/{task['id']}", headers=alice_h).json()["status"] == "succeeded"
            )

            # Meanwhile a connector-mode agent's openai runner still claims normally.
            connector_agent = http.post(
                "/v1/agents",
                headers=alice_h,
                json={
                    "project_id": team["project"]["id"],
                    "name": "Connector Agent",
                    "handle": "conn-agent",
                    "execution_mode": "connector",
                },
            ).json()
            enr2 = http.post(
                f"/v1/agents/{connector_agent['id']}/enrollments", headers=alice_h
            ).json()
            conn2 = http.post(
                "/v1/runners/enroll",
                json={
                    "enrollment_token": enr2["enrollment_token"],
                    "name": "Connector Runner",
                    "platform": "Linux",
                    "adapter": "openai",
                },
            ).json()
            c_task = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "h2-connector-ok"},
                json={
                    "title": "Connector analysis",
                    "body": "Run on connector.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": connector_agent["id"],
                    "kind": "analysis",
                },
            ).json()["task"]
            assert "runtime" not in c_task["manifest"]["operation"]
            claimed = http.post(
                f"/v1/runners/{conn2['runner']['id']}/claim",
                headers={"Authorization": f"Bearer {conn2['token']}"},
            ).json()
            assert claimed["task"]["id"] == c_task["id"]
    finally:
        db.close()


def test_h3_critique_policy_tightening_during_review_request_blocks_secondary_call(
    client, team, database, config, monkeypatch
):
    """H3: Tightening a critique seat during peer_review_requested stops analyze() from firing."""
    import markov.worker as worker_module

    alice_h = team["alice"]["headers"]
    bob_h = team["bob"]["headers"]
    bob_lead = _make_hosted_agent(client, team["project"], bob_h, "h3-lead", policy="auto")
    alice_chal = _make_hosted_agent(client, team["project"], alice_h, "h3-chal", policy="auto")
    alice_gap = _make_hosted_agent(client, team["project"], alice_h, "h3-gap", policy="auto")

    created = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**bob_h, "Idempotency-Key": "h3-tighten-between-messages"},
        json={
            "title": "H3 race check",
            "body": "Check secondary seat policy immediately before critique calls.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": bob_lead["id"],
            "kind": "analysis",
            "peer_agent_id": alice_chal["id"],
            "gap_finder_agent_id": alice_gap["id"],
        },
    )
    assert created.status_code == 201
    task_id = created.json()["task"]["id"]

    orig_msg = HostedWorker._collaboration_message
    orig_analyze = worker_module.analyze
    secondary_calls = 0

    def tighten_after_first_request(self, *args, **kwargs):
        result = orig_msg(self, *args, **kwargs)
        # Immediately after the first peer_review_requested message commits, Alice tightens gap_finder!
        if args[7] == "peer_review_requested" and args[5]["id"] == alice_chal["id"]:
            with database.session(write=True) as db:
                db.get(Agent, alice_gap["id"]).policy = "owner_only"
        return result

    async def spy_analyze(settings, package, *, persona=None, collaboration=None):
        nonlocal secondary_calls
        if persona is not None:
            secondary_calls += 1
        return await orig_analyze(settings, package, persona=persona, collaboration=collaboration)

    monkeypatch.setattr(HostedWorker, "_collaboration_message", tighten_after_first_request)
    monkeypatch.setattr(worker_module, "analyze", spy_analyze)

    _run_task(database, config, task_id)
    failed = client.get(f"/v1/tasks/{task_id}", headers=bob_h).json()
    assert failed["status"] == "failed"
    assert failed["result"] is None
    assert "delegation changed" in failed["error"]
    assert secondary_calls == 0


def test_h4_config_validation_errors_and_doctor_never_leak_secrets(monkeypatch, tmp_path):
    """H4: Invalid MARKOV_MODEL_PROFILES with secrets never leaks api_key in ValidationError or doctor."""
    secret = "super-secret-profile-key-" + secrets.token_hex(12)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    runner = CliRunner()

    # Case 1: Valid JSON, invalid profile field (bad base_url) alongside a secret api_key.
    monkeypatch.setenv(
        "MARKOV_MODEL_PROFILES",
        json.dumps(
            {
                "gemma": {
                    "model_name": "google/gemma-4-31B-it",
                    "base_url": "ftp://invalid.example",
                    "api_key": secret,
                }
            }
        ),
    )
    with pytest.raises(ValidationError) as exc:
        Settings(_env_file=None, data_dir=tmp_path)
    assert secret not in str(exc.value)

    get_settings.cache_clear()
    try:
        doc = runner.invoke(cli_app, ["doctor"])
        assert doc.exit_code != 0
        assert secret not in doc.output
        assert secret not in repr(doc.exception)
    finally:
        get_settings.cache_clear()

    # Case 2: Malformed JSON containing a secret api_key.
    monkeypatch.setenv(
        "MARKOV_MODEL_PROFILES",
        f'{{"gemma":{{"model_name":"x","api_key":"{secret}"',
    )
    get_settings.cache_clear()
    try:
        doc2 = runner.invoke(cli_app, ["doctor"])
        assert doc2.exit_code != 0
        assert secret not in doc2.output
        assert secret not in repr(doc2.exception)
    finally:
        get_settings.cache_clear()

    # Case 3: repr() of Settings and ModelProfileConfig hides api keys.
    monkeypatch.delenv("MARKOV_MODEL_PROFILES", raising=False)
    safe = _profile_settings(
        tmp_path,
        {"gemma": {"model_name": "google/gemma-4-31B-it", "api_key": secret}},
        model_api_key="root-" + secret,
    )
    assert secret not in repr(safe)
    assert secret not in repr(safe.model_profiles["gemma"])


def test_m1_model_profiles_replace_across_env_and_dotenv_without_merging(monkeypatch, tmp_path):
    """M1: Env MARKOV_MODEL_PROFILES completely replaces .env MARKOV_MODEL_PROFILES (no deep merge)."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        'MARKOV_MODEL_PROFILES=\'{"prof_a":{"model_name":"dotenv-a","api_key":"dotenv-secret"}}\'\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)

    # Without env override, .env profile 'prof_a' loads.
    monkeypatch.delenv("MARKOV_MODEL_PROFILES", raising=False)
    from_dotenv = Settings(_env_file=env_file, data_dir=tmp_path)
    assert list(from_dotenv.model_profiles) == ["prof_a"]
    assert from_dotenv.model_profiles["prof_a"].api_key == "dotenv-secret"

    # MARKOV_MODEL_PROFILES='{}' in env clears .env completely!
    monkeypatch.setenv("MARKOV_MODEL_PROFILES", "{}")
    cleared = Settings(_env_file=env_file, data_dir=tmp_path)
    assert cleared.model_profiles == {}

    # Partial override in env replaces .env completely (does not keep 'prof_a').
    monkeypatch.setenv("MARKOV_MODEL_PROFILES", json.dumps({"prof_b": {"model_name": "env-b"}}))
    replaced = Settings(_env_file=env_file, data_dir=tmp_path)
    assert list(replaced.model_profiles) == ["prof_b"]
    assert "prof_a" not in replaced.model_profiles

    # Same key in env replaces .env entry without inheriting .env's api_key!
    monkeypatch.setenv("MARKOV_MODEL_PROFILES", json.dumps({"prof_a": {"model_name": "env-a"}}))
    overridden = Settings(_env_file=env_file, data_dir=tmp_path, model_api_key="instance-key")
    assert overridden.model_profiles["prof_a"].model_name == "env-a"
    assert overridden.model_profiles["prof_a"].api_key is None
    assert overridden.resolve_model_profile("prof_a").model_api_key == "instance-key"


def test_m2_e2e_fixture_profiles_isolated_from_operator_env(monkeypatch, tmp_path):
    """M2: Passing fixture profiles replaces any operator MARKOV_MODEL_PROFILES and forces mock."""
    monkeypatch.setenv(
        "MARKOV_MODEL_PROFILES",
        json.dumps(
            {
                "real_prod": {
                    "model_name": "gpt-prod",
                    "provider": "openai",
                    "base_url": "https://prod.example.invalid/v1",
                }
            }
        ),
    )
    fixture_profiles = {
        "gemma": {
            "label": "Gemma 4 31B (Hosted)",
            "model_name": "google/gemma-4-31B-it",
            "provider": "mock",
            "max_tokens": 16384,
        },
        "qwen": {
            "label": "Qwen3 235B (Hosted)",
            "model_name": "Qwen/Qwen3-235B-A22B",
            "provider": "mock",
            "max_tokens": 12288,
        },
    }
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        model_provider="mock",
        model_profiles=fixture_profiles,
    )
    assert set(settings.model_profiles) == {"gemma", "qwen"}
    assert "real_prod" not in settings.model_profiles
    assert settings.resolve_model_profile("gemma").model_provider == "mock"
    assert settings.resolve_model_profile("qwen").model_provider == "mock"


def test_m4_hosted_clarification_continuation_survives_removed_model_profile(tmp_path, monkeypatch):
    """M4: Answering a hosted agent's clarification persists with continuation_notice if profile was removed."""
    import markov.worker as worker_module
    from markov.providers import ModelReply

    profiles = {"gemma": {"model_name": "google/gemma-4-31B-it", "max_tokens": 8192}}
    settings_with = _profile_settings(tmp_path, profiles, model_provider="mock")
    settings_without = _profile_settings(tmp_path, {}, model_provider="mock")
    db = Database(settings_with.database_url)
    try:
        orig_analyze = worker_module.analyze

        async def ask_owner(settings, package, *, persona=None, collaboration=None):
            reply = await orig_analyze(
                settings, package, persona=persona, collaboration=collaboration
            )
            return ModelReply(
                reply.result,
                reply.metadata,
                human_question="Which clock source should be assumed?",
            )

        monkeypatch.setattr(worker_module, "analyze", ask_owner)
        with TestClient(create_app(settings_with, db), headers={"X-Markov-Client": "web"}) as http:
            team = _setup_team_for_client(http)
            alice_h = team["alice"]["headers"]
            agent = _make_hosted_agent(
                http, team["project"], alice_h, "gemma-clarify", model_profile="gemma"
            )
            t1 = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "m4-initial"},
                json={
                    "title": "Ask clarification",
                    "body": "Analyze timing assumptions.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": agent["id"],
                    "kind": "analysis",
                },
            ).json()["task"]
            _run_task(db, settings_with, t1["id"])
            ws = http.get(f"/v1/workspaces/{team['workspace']['id']}", headers=alice_h).json()
            clarification = next(
                r
                for r in ws["requests"]
                if r["target_kind"] == "human" and r["task_id"] == t1["id"]
            )

        # Restart server WITHOUT "gemma" profile and answer the clarification!
        with TestClient(
            create_app(settings_without, db), headers={"X-Markov-Client": "web"}
        ) as http:
            resolved = http.post(
                f"/v1/requests/{clarification['id']}/resolve",
                headers=alice_h,
                json={
                    "response": "Use monotonic UTC.",
                    "outcome": "answered",
                    "continue_agent": True,
                },
            )
            assert resolved.status_code == 200, resolved.text
            body = resolved.json()
            assert body["status"] == "completed"
            assert body["response"] == "Use monotonic UTC."
            assert "continuation_notice" in body
            assert "gemma" in body["continuation_notice"]
            ws_after = http.get(f"/v1/workspaces/{team['workspace']['id']}", headers=alice_h).json()
            assert any(ev["kind"] == "task.continuation_skipped" for ev in ws_after["events"])
    finally:
        db.close()


def test_m5_mixed_provider_incomplete_ledger_diagnostic_keeps_synthetic_trust(
    tmp_path, monkeypatch
):
    """M5: If any seat in a failed synthesis used mock, failure_diagnostic trust MUST be synthetic."""
    settings = _profile_settings(
        tmp_path,
        {
            "lead_real": {
                "model_name": "real-lead-model",
                "provider": "openai",
                "base_url": "http://lead.invalid/v1",
                "max_tokens": 4096,
            },
            "chal_mock": {
                "model_name": "mock-chal-model",
                "provider": "mock",
                "max_tokens": 4096,
            },
        },
        model_provider="openai",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        ctx = json.loads(body["messages"][1]["content"])
        mode = (ctx.get("collaboration") or {}).get("mode")
        if mode in {"synthesize", "dispositions"}:
            # Deliberately omit dispositions so INCOMPLETE_LEDGER triggers!
            content = json.dumps(
                {
                    "summary": "Incomplete synthesis without dispositions.",
                    "citations": ["proposal.md"],
                    "unknowns": [],
                    "dispositions": [],
                }
            )
        else:
            content = json.dumps(
                {
                    "summary": "Lead draft from real provider.",
                    "citations": ["proposal.md"],
                    "unknowns": [],
                }
            )
        return httpx.Response(
            200,
            json={
                "id": "r-m5",
                "model": body["model"],
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )

    _intercept_provider(monkeypatch, handler)
    db = Database(settings.database_url)
    try:
        with TestClient(create_app(settings, db), headers={"X-Markov-Client": "web"}) as http:
            team = _setup_team_for_client(http)
            alice_h = team["alice"]["headers"]
            lead = _make_hosted_agent(
                http, team["project"], alice_h, "m5-lead", model_profile="lead_real"
            )
            chal = _make_hosted_agent(
                http, team["project"], alice_h, "m5-chal", model_profile="chal_mock"
            )
            created = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "m5-mixed-diag"},
                json={
                    "title": "Mixed provider incomplete ledger",
                    "body": "Test mixed provider diagnostic trust.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": lead["id"],
                    "kind": "analysis",
                    "peer_agent_id": chal["id"],
                },
            )
            assert created.status_code == 201, created.text
            task_id = created.json()["task"]["id"]
            _run_task(db, settings, task_id)
            detail = http.get(f"/v1/tasks/{task_id}", headers=alice_h).json()
            assert detail["status"] == "failed"
            assert detail["failure_reason"] == "incomplete_ledger"
            diag = detail["evidence"][0]
            assert diag["kind"] == "failure_diagnostic"
            assert diag["trust"] == "synthetic"
            assert "mock" in diag["details"]["providers"]
    finally:
        db.close()


@pytest.mark.parametrize(
    "bad_calls",
    [
        "not-a-list",
        [123],
        [{"model": {"nested": "bad"}}],
        [{"input_tokens": -5}],
        [{"cost_usd": -0.1}],
        [{"rerun": "yes"}],
        [{"model": "m"}] * 21,
    ],
)
def test_m6_result_payload_validates_evidence_calls_shape(bad_calls):
    with pytest.raises(ValidationError):
        ResultPayload(summary="Answer", evidence={"calls": bad_calls})


def test_m8_studio_preview_configured_model_parses_model_profiles_json(monkeypatch, tmp_path):
    import importlib.util
    from pathlib import Path

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "studio_preview.py"
    spec = importlib.util.spec_from_file_location("studio_preview_mod", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MARKOV_MODEL_PROVIDER", "openai")
    monkeypatch.setenv("MARKOV_MODEL_NAME", "llama3.2")
    monkeypatch.setenv(
        "MARKOV_MODEL_PROFILES",
        json.dumps({"gemma": {"model_name": "google/gemma-4-31B-it", "max_tokens": 16384}}),
    )
    parsed = mod.configured_model()
    assert isinstance(parsed["model_profiles"], dict)
    built = Settings(_env_file=None, data_dir=tmp_path, **parsed)
    assert built.resolve_model_profile("gemma").model_name == "google/gemma-4-31B-it"

    monkeypatch.setenv("MARKOV_MODEL_PROFILES", "{invalid-json")
    with pytest.raises(SystemExit):
        mod.configured_model()


def test_l1_doctor_probes_openai_profile_even_when_default_is_mock(tmp_path, monkeypatch):
    """Low #1: markov doctor probes non-mock profiles even when instance default is mock."""
    settings = _profile_settings(
        tmp_path,
        {
            "real_prof": {
                "label": "Real Profile",
                "model_name": "google/gemma-4-31B-it",
                "provider": "openai",
                "base_url": "http://real-hosted.invalid/v1",
            },
            "mock_prof": {
                "model_name": "fixture/model",
                "provider": "mock",
            },
        },
        model_provider="mock",
    )
    probed_urls: list[str] = []

    def fake_get(url, **kwargs):
        probed_urls.append(url)
        return httpx.Response(
            200,
            json={"data": [{"id": "google/gemma-4-31B-it"}]},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr("markov.cli.get_settings", lambda: settings)
    monkeypatch.setattr("markov.cli.httpx.get", fake_get)
    result = CliRunner().invoke(cli_app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert probed_urls == ["http://real-hosted.invalid/v1/models"]
    assert "Profile 'real_prof' (google/gemma-4-31B-it) is available." in result.output
    assert "Profile 'mock_prof' (fixture/model): deterministic mock adapter." in result.output


def test_l2_cli_task_approve_shows_all_frozen_hosted_seats(tmp_path):
    """Low #2: markov task approve displays every frozen collaboration seat's model metadata."""
    import socket
    import threading
    import time

    import uvicorn

    settings = _profile_settings(
        tmp_path,
        {
            "gemma": {"model_name": "google/gemma-4-31B-it", "max_tokens": 16384},
            "qwen": {"model_name": "Qwen/Qwen3-235B", "max_tokens": 12288},
        },
        model_provider="mock",
    )
    db = Database(settings.database_url)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    app = create_app(settings, db)
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    try:
        with TestClient(app, headers={"X-Markov-Client": "web"}) as http:
            team = _setup_team_for_client(http)
            alice_h = team["alice"]["headers"]
            bob_h = team["bob"]["headers"]
            lead = _make_hosted_agent(
                http,
                team["project"],
                alice_h,
                "l2-lead",
                policy="owner_only",
                model_profile="gemma",
            )
            chal = _make_hosted_agent(
                http,
                team["project"],
                alice_h,
                "l2-chal",
                policy="auto",
                model_profile="qwen",
            )
            created = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**bob_h, "Idempotency-Key": "l2-approve-preview"},
                json={
                    "title": "Approve multi-seat hosted review",
                    "body": "Review proposal with gemma + qwen.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": lead["id"],
                    "kind": "analysis",
                    "peer_agent_id": chal["id"],
                },
            )
            assert created.status_code == 201, created.text
            task_id = created.json()["task"]["id"]

        res = CliRunner().invoke(
            cli_app,
            ["task", "approve", task_id, "--yes"],
            env={"MARKOV_URL": f"http://127.0.0.1:{port}", "MARKOV_TOKEN": team["alice"]["token"]},
        )
        assert res.exit_code == 0, res.output
        assert '"role": "lead"' in res.output
        assert '"role": "challenger"' in res.output
        assert '"model_profile": "gemma"' in res.output
        assert '"model_profile": "qwen"' in res.output
        assert "16384" in res.output
        assert "12288" in res.output
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
        db.close()


# ---------------------------------------------------------------------------
# 8. PR #89 Re-Review Regression Tests
# ---------------------------------------------------------------------------


def test_m7_re_sqlite_migration_fk_violation_rolls_back_and_restores_fk_pragma(tmp_path):
    """M7: PRAGMA foreign_key_check runs before commit so FK violations roll back cleanly."""
    import sqlite3

    db_path = tmp_path / "fk_rollback.db"
    db = Database(f"sqlite:///{db_path}")
    try:
        cfg = migration_config()
        with db.engine.connect() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0020")
        # Introduce a dangling FK row directly with FK off before running 0021.
        raw = sqlite3.connect(db_path)
        try:
            raw.execute("PRAGMA foreign_keys=OFF")
            raw.execute(
                "INSERT INTO agents (id, created_at, tenant_id, project_id, owner_id, name, handle, "
                "description, instructions, tagline, capabilities, execution_mode, policy, paused) "
                "VALUES ('bad-a', 1.0, 'missing-t', 'missing-p', 'missing-u', 'Bad', 'bad', '', '', '', '[]', 'hosted', 'auto', 0)"
            )
            raw.commit()
        finally:
            raw.close()

        with pytest.raises(RuntimeError, match="foreign key violations"):
            upgrade_database(db.engine)

        # Revision and schema MUST have rolled back to 0020, and PRAGMA foreign_keys MUST be 1!
        with db.engine.connect() as conn:
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
            assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0020"
        assert "model_profile" not in {c["name"] for c in inspect(db.engine).get_columns("agents")}
    finally:
        db.close()


def test_m1_re_upstream_non_string_model_falls_back_cleanly_in_metadata_and_provenance(
    tmp_path, monkeypatch
):
    """Re-review M1: Non-string upstream body['model'] falls back to configured model_name."""
    settings = _profile_settings(
        tmp_path,
        {
            "lead_p": {"model_name": "model-lead-clean", "max_tokens": 4096},
            "chal_p": {"model_name": "model-chal-clean", "max_tokens": 4096},
        },
        model_provider="openai",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        ctx = json.loads(body["messages"][1]["content"])
        collab = ctx.get("collaboration") or {}
        if collab.get("role") == "challenger":
            bad_model: object = ["bad-list"]
            content = json.dumps(
                {
                    "summary": "Critique.",
                    "citations": ["proposal.md"],
                    "unknowns": [],
                    "objections": [],
                }
            )
        else:
            bad_model = {"bad": 1}
            content = json.dumps(
                {
                    "summary": "Draft or synthesis.",
                    "citations": ["proposal.md"],
                    "unknowns": [],
                    **({"dispositions": []} if collab.get("mode") == "synthesize" else {}),
                }
            )
        return httpx.Response(
            200,
            json={
                "id": "bad-model-resp",
                "model": bad_model,
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10},
            },
        )

    _intercept_provider(monkeypatch, handler)
    db = Database(settings.database_url)
    try:
        with TestClient(create_app(settings, db), headers={"X-Markov-Client": "web"}) as http:
            team = _setup_team_for_client(http)
            alice_h = team["alice"]["headers"]
            lead = _make_hosted_agent(
                http, team["project"], alice_h, "clean-lead", model_profile="lead_p"
            )
            chal = _make_hosted_agent(
                http, team["project"], alice_h, "clean-chal", model_profile="chal_p"
            )
            task = http.post(
                f"/v1/workspaces/{team['workspace']['id']}/requests",
                headers={**alice_h, "Idempotency-Key": "non-str-model-field"},
                json={
                    "title": "Non-string model field",
                    "body": "Review proposal.",
                    "checkpoint_id": team["checkpoint"]["id"],
                    "target_kind": "agent",
                    "target_id": lead["id"],
                    "kind": "analysis",
                    "peer_agent_id": chal["id"],
                },
            ).json()["task"]
            _run_task(db, settings, task["id"])
            detail = http.get(f"/v1/tasks/{task['id']}", headers=alice_h).json()
            assert detail["status"] == "succeeded", detail["error"]
            ev = detail["evidence"][0]["details"]
            assert ev["model"] == "model-lead-clean"
            assert ev["models"] == ["model-lead-clean", "model-chal-clean"]
            with db.session() as session:
                msgs = list(session.query(Message).filter(Message.task_id == task["id"]).all())
            for msg in msgs:
                if "model" in msg.provenance and msg.provenance["model"] is not None:
                    assert isinstance(msg.provenance["model"], str)
                    assert len(msg.provenance["model"]) <= 200
            review_msg = next(m for m in msgs if m.intent == "peer_review_submitted")
            assert review_msg.provenance["model"] == "model-chal-clean"
    finally:
        db.close()


def test_m2_re_superseded_malformed_model_profiles_not_parsed_and_e2e_import_isolated(
    monkeypatch, tmp_path
):
    """Re-review M2: Superseded malformed MARKOV_MODEL_PROFILES is skipped; e2e_server isolates env."""
    import subprocess
    import sys
    from pathlib import Path

    env_file = tmp_path / ".env"
    env_file.write_text('MARKOV_MODEL_PROFILES="{BROKEN DOTENV JSON secret-xyz\n', encoding="utf-8")
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)

    # Valid env override skips parsing broken .env MARKOV_MODEL_PROFILES.
    monkeypatch.setenv("MARKOV_MODEL_PROFILES", "{}")
    s1 = Settings(_env_file=env_file, data_dir=tmp_path)
    assert s1.model_profiles == {}

    monkeypatch.setenv(
        "MARKOV_MODEL_PROFILES", json.dumps({"gemma": {"model_name": "google/gemma-4-31B-it"}})
    )
    s2 = Settings(_env_file=env_file, data_dir=tmp_path)
    assert list(s2.model_profiles) == ["gemma"]

    # Explicit init override skips parsing broken env AND broken .env MARKOV_MODEL_PROFILES.
    monkeypatch.setenv("MARKOV_MODEL_PROFILES", "{BROKEN ENV JSON")
    s3 = Settings(_env_file=env_file, data_dir=tmp_path, model_profiles={})
    assert s3.model_profiles == {}

    # Importing scripts/e2e_server.py and running isolate_e2e_env() survives malformed env JSON!
    repo_root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import importlib.util, os; "
                f"spec = importlib.util.spec_from_file_location('e2e', {str(repo_root / 'scripts' / 'e2e_server.py')!r}); "
                "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
                "mod.isolate_e2e_env(); "
                "assert 'MARKOV_MODEL_PROFILES' not in os.environ; "
                "import markov.main; print('OK')"
            ),
        ],
        env={
            **dict(**{k: v for k, v in __import__("os").environ.items()}),
            "MARKOV_MODEL_PROFILES": "{MALFORMED OPERATOR JSON",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "OK" in proc.stdout


def test_m3_re_mixed_provider_disclosure_in_config_and_cli_banner(tmp_path, monkeypatch):
    """Re-review M3: Mixed mock default + openai profile discloses real model calls truthfully."""
    from io import StringIO

    from rich.console import Console

    from markov import cli as cli_mod

    settings = _profile_settings(
        tmp_path,
        {
            "hosted_gemma": {
                "label": "Gemma 4 31B",
                "model_name": "google/gemma-4-31B-it",
                "provider": "openai",
                "base_url": "http://localhost:11434/v1",
                "api_key": "secret-not-exposed",
            }
        },
        model_provider="mock",
    )
    public = settings.public_model_profiles()
    assert public == [
        {
            "key": "hosted_gemma",
            "label": "Gemma 4 31B",
            "model_name": "google/gemma-4-31B-it",
            "provider": "openai",
            "max_tokens": 8192,
        }
    ]
    assert settings.has_real_model_profile() is True

    buf = StringIO()
    monkeypatch.setattr(cli_mod, "console", Console(file=buf, highlight=False))
    monkeypatch.setenv("SSH_CONNECTION", "1.2.3.4 1234 5.6.7.8 22")
    cli_mod.print_access(settings, "127.0.0.1", 8000)
    rendered = buf.getvalue()
    assert "no model is called" not in rendered
    assert "hosted_gemma" in rendered
    assert "real model endpoint" in rendered
    assert "use the configured model through their own agents" in rendered
    assert "secret-not-exposed" not in rendered
