"""Issue #103: Configurable agent boundary settings and owner-approved live OpenCode session bridge."""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import httpx
import pytest
from alembic import command
from conftest import register
from fastapi.testclient import TestClient
from sqlalchemy import inspect
from typer.testing import CliRunner

from markov.cli import app as cli_app
from markov.config import Settings
from markov.db import Database
from markov.migration import migration_config
from markov.models import Agent, Approval
from markov.providers import analyze
from markov.section_edits import normalize_model_proposed_edit
from markov.standing import evaluate_standing_requests


def _publish_checkpoint(
    client: TestClient,
    headers: dict[str, str],
    workspace_id: str,
    files: list[dict[str, str]],
    *,
    title: str = "Baseline snapshot",
) -> dict[str, Any]:
    draft_res = client.post(
        f"/v1/workspaces/{workspace_id}/checkpoint-drafts",
        headers=headers,
        json={"title": title, "summary": "Boundary test snapshot.", "files": files},
    )
    assert draft_res.status_code == 201, draft_res.text
    draft = draft_res.json()["draft"]
    pub = client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=headers,
        json={"manifest_sha256": draft["manifest_sha256"]},
    )
    assert pub.status_code in {200, 201}, pub.text
    return pub.json()


def _create_agent(
    client: TestClient,
    headers: dict[str, str],
    project_id: str,
    handle: str,
    *,
    execution_mode: str = "hosted",
    policy: str = "auto",
    boundaries: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "project_id": project_id,
        "name": handle.replace("-", " ").title(),
        "handle": handle,
        "execution_mode": execution_mode,
        "policy": policy,
    }
    if boundaries is not None:
        payload["boundaries"] = boundaries
    resp = client.post("/v1/agents", headers=headers, json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _enroll_runner(
    client: TestClient,
    headers: dict[str, str],
    agent_id: str,
    *,
    adapter: str = "openai",
    recipes: list[dict[str, Any]] | None = None,
    acp_profiles: list[dict[str, Any]] | None = None,
) -> httpx.Response:
    enr = client.post(f"/v1/agents/{agent_id}/enrollments", headers=headers)
    assert enr.status_code == 201, enr.text
    body: dict[str, Any] = {
        "enrollment_token": enr.json()["enrollment_token"],
        "name": f"{adapter}-runner",
        "platform": "Linux x86_64",
        "adapter": adapter,
    }
    if recipes is not None:
        body["recipes"] = recipes
    if acp_profiles is not None:
        body["acp_profiles"] = acp_profiles
    return client.post("/v1/runners/enroll", json=body)


def _acp_exec_profile(*, name: str = "exec_net", network: bool = True) -> dict[str, Any]:
    return {
        "name": name,
        "operation": "acp_execute",
        "argv": ["fake-acp", "--exec"],
        "version_probe": ["fake-acp", "--version"],
        "version_output": "fake-acp 1.0",
        "timeout_seconds": 120,
        "policy": {
            "command_prefixes": [["pytest"]],
            "write_patterns": ["docs/**", "src/**"],
            "network": network,
        },
    }


def _acp_read_profile(*, name: str = "read_default") -> dict[str, Any]:
    return {
        "name": name,
        "operation": "acp_read",
        "argv": ["fake-acp"],
        "version_probe": ["fake-acp", "--version"],
        "version_output": "fake-acp 1.0",
        "timeout_seconds": 120,
        "default_read": True,
    }


def test_agent_boundaries_crud_audit_scope_note_redaction_and_validation(
    client: TestClient, team: dict[str, Any]
) -> None:
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    outsider = register(client, "charlie")["headers"]
    project_id = team["project"]["id"]
    workspace_id = team["workspace"]["id"]
    cp = _publish_checkpoint(
        client, alice, workspace_id, [{"path": "docs/a.md", "content": "# Doc\nHello.\n"}]
    )

    secret_token = "sk-" + "a" * 40
    agent = _create_agent(
        client,
        alice,
        project_id,
        "scoped-analyst",
        boundaries={
            "allowed_operations": ["analyze"],
            "max_output_tokens": 2048,
            "max_runtime_seconds": 90,
            "allow_secondary_seats": False,
            "allow_section_edits": True,
            "allow_standing_requests": False,
            "allow_external_network": False,
            "allowed_paths": ["docs/**"],
            "scope_note": f"  Only review docs; never leak {secret_token}  ",
        },
    )
    b = agent["boundaries"]
    assert b["allowed_operations"] == ["analyze"]
    assert b["max_output_tokens"] == 2048
    assert b["max_runtime_seconds"] == 90
    assert b["allow_secondary_seats"] is False
    assert b["allow_standing_requests"] is False
    assert b["allowed_paths"] == ["docs/**"]
    assert secret_token not in b["scope_note"]
    assert "[REDACTED CREDENTIAL]" in b["scope_note"]

    # Non-owner gets 403, outsider gets 404 on PATCH.
    assert (
        client.patch(
            f"/v1/agents/{agent['id']}",
            headers=bob,
            json={"boundaries": {"max_output_tokens": 1024}},
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/v1/agents/{agent['id']}",
            headers=outsider,
            json={"boundaries": {"max_output_tokens": 1024}},
        ).status_code
        == 404
    )

    # Validation rejects invalid paths, empty operations, out-of-range numbers.
    for bad in (
        {"allowed_operations": []},
        {"max_output_tokens": 100},
        {"max_runtime_seconds": 5},
        {"allowed_paths": ["../secrets.txt"]},
        {"allowed_paths": ["/etc/passwd"]},
    ):
        resp = client.patch(f"/v1/agents/{agent['id']}", headers=alice, json={"boundaries": bad})
        assert resp.status_code == 422, bad

    # Owner updates boundaries and audit records it.
    updated = client.patch(
        f"/v1/agents/{agent['id']}",
        headers=alice,
        json={
            "boundaries": {
                "allowed_operations": ["analyze"],
                "max_output_tokens": 1024,
                "max_runtime_seconds": 75,
                "allow_secondary_seats": False,
                "allow_section_edits": True,
                "allow_standing_requests": False,
                "allow_external_network": False,
                "allowed_paths": ["docs/**"],
                "scope_note": f"Review docs strictly ({secret_token})",
            }
        },
    )
    assert updated.status_code == 200, updated.text
    audit = client.get(f"/v1/agents/{agent['id']}/audit", headers=alice).json()
    update_entries = [e for e in audit["entries"] if e["kind"] == "agent.updated"]
    assert update_entries
    assert "boundaries" in update_entries[0]["details"]["changed"]
    assert update_entries[0]["details"]["boundaries"]["max_output_tokens"] == 1024
    assert secret_token not in json.dumps(update_entries[0])

    # Task manifest freezes resolved boundaries, caps limits, and injects scope_note into constraints.
    req = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**alice, "Idempotency-Key": "req-bound-freeze-1"},
        json={
            "title": "Analyze doc",
            "body": "Review docs/a.md.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": agent["id"],
            "kind": "analysis",
        },
    )
    assert req.status_code == 201, req.text
    task = client.get(f"/v1/tasks/{req.json()['task']['id']}", headers=alice).json()
    manifest = task["manifest"]
    assert manifest["boundaries"]["max_output_tokens"] == 1024
    assert manifest["boundaries"]["max_runtime_seconds"] == 75
    assert manifest["limits"]["max_output_tokens"] == 1024
    assert manifest["limits"]["max_runtime_seconds"] == 75
    assert manifest["agent"]["max_output_tokens"] == 1024
    assert any(c.startswith("scope_note: Review docs strictly") for c in manifest["constraints"])
    assert secret_token not in json.dumps(manifest)


def test_boundaries_enforce_operations_token_cap_secondary_seats_and_section_paths(
    client: TestClient,
    team: dict[str, Any],
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    workspace_id = team["workspace"]["id"]
    cp = _publish_checkpoint(
        client,
        alice,
        workspace_id,
        [
            {"path": "docs/a.md", "content": "# Guide\nLine two.\nLine three.\n"},
            {"path": "src/main.py", "content": "def main():\n    return 1\n"},
        ],
    )
    docs_art = next(a for a in cp["artifacts"] if a["path"] == "docs/a.md")
    src_art = next(a for a in cp["artifacts"] if a["path"] == "src/main.py")

    # 1. allowed_operations=["analyze"] rejects experiment requests with 422 AGENT_BOUNDARY_VIOLATION.
    analysis_only = _create_agent(
        client,
        alice,
        project_id,
        "analysis-only",
        execution_mode="connector",
        boundaries={"allowed_operations": ["analyze"], "max_output_tokens": 512},
    )
    exp_res = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**alice, "Idempotency-Key": "req-exp-refused-1"},
        json={
            "title": "Run tests",
            "body": "Execute test suite.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": analysis_only["id"],
            "kind": "experiment",
        },
    )
    assert exp_res.status_code == 422
    assert exp_res.json()["error"]["code"] == "AGENT_BOUNDARY_VIOLATION"

    # Verify max_output_tokens is forwarded to upstream OpenAI-compatible provider call.
    captured_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "id": "resp_1",
                "model": "real-model",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "summary": "Checked docs/a.md.",
                                    "citations": ["docs/a.md"],
                                    "unknowns": [],
                                }
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 20},
            },
        )

    transport = httpx.MockTransport(handler)

    class MockAsyncClient(httpx.AsyncClient):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **{**kwargs, "transport": transport})

    monkeypatch.setattr("markov.providers.httpx.AsyncClient", MockAsyncClient)
    hosted_capped = _create_agent(
        client,
        alice,
        project_id,
        "capped-hosted",
        boundaries={"max_output_tokens": 512, "scope_note": "Stay concise."},
    )
    capped_req = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**alice, "Idempotency-Key": "req-capped-hosted-1"},
        json={
            "title": "Capped analysis",
            "body": "Summarize docs/a.md.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": hosted_capped["id"],
            "kind": "analysis",
        },
    )
    assert capped_req.status_code == 201
    capped_task = client.get(f"/v1/tasks/{capped_req.json()['task']['id']}", headers=alice).json()
    real_settings = Settings(
        _env_file=None,
        model_provider="openai",
        model_base_url="http://mock.invalid/v1",
        model_name="real-model",
        model_max_tokens=8192,
    )
    fake_pkg = {
        "manifest": {
            **capped_task["manifest"],
            "agent": {**capped_task["manifest"]["agent"], "model_name": "real-model"},
        },
        "manifest_sha256": capped_task["manifest_sha256"],
        "sources": [{"path": "docs/a.md", "content": "# Guide\nLine two.\n", "truncated": False}],
        "omitted": [],
        "skills": [],
    }
    asyncio.run(analyze(real_settings, fake_pkg))
    assert captured_payloads
    assert captured_payloads[0]["max_tokens"] == 512
    assert "Stay concise." in captured_payloads[0]["messages"][1]["content"]

    # 2. allow_secondary_seats=False rejects peer, gap_finder, and roundtable.
    lead = _create_agent(client, alice, project_id, "lead-agent")
    no_secondary = _create_agent(
        client,
        alice,
        project_id,
        "solo-only",
        boundaries={"allow_secondary_seats": False},
    )
    for idx, extra in enumerate(
        (
            {"peer_agent_id": no_secondary["id"]},
            {"gap_finder_agent_id": no_secondary["id"]},
            {"roundtable_agent_ids": [no_secondary["id"]]},
        )
    ):
        res = client.post(
            f"/v1/workspaces/{workspace_id}/requests",
            headers={**alice, "Idempotency-Key": f"req-sec-reject-{idx}"},
            json={
                "title": "Review",
                "body": "Check plan.",
                "checkpoint_id": cp["id"],
                "target_kind": "agent",
                "target_id": lead["id"],
                "kind": "analysis",
                **extra,
            },
        )
        assert res.status_code == 422, extra
        assert res.json()["error"]["code"] == "AGENT_BOUNDARY_VIOLATION"

    # 3. allow_section_edits=False rejects section_target AND proposed_edit on submission.
    no_edits = _create_agent(
        client,
        alice,
        project_id,
        "no-edits",
        execution_mode="connector",
        boundaries={"allow_section_edits": False},
    )
    sec_refused = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**alice, "Idempotency-Key": "req-no-sec-1"},
        json={
            "title": "Edit section",
            "body": "Update line 2.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": no_edits["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": docs_art["id"], "line_start": 1, "line_end": 2},
        },
    )
    assert sec_refused.status_code == 422
    assert sec_refused.json()["error"]["code"] == "AGENT_BOUNDARY_VIOLATION"

    # Also verify runner cannot submit proposed_edit when allow_section_edits=False.
    enrolled = _enroll_runner(client, alice, no_edits["id"], adapter="openai")
    assert enrolled.status_code == 201
    runner_id = enrolled.json()["runner"]["id"]
    runner_headers = {"Authorization": f"Bearer {enrolled.json()['token']}"}
    plain_req = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**alice, "Idempotency-Key": "req-no-edits-plain-1"},
        json={
            "title": "Analyze only",
            "body": "No edits allowed.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": no_edits["id"],
            "kind": "analysis",
        },
    )
    assert plain_req.status_code == 201
    claimed = client.post(f"/v1/runners/{runner_id}/claim", headers=runner_headers).json()
    task_id = claimed["task"]["id"]
    attempt_id = claimed["attempt"]["id"]
    epoch = claimed["attempt"]["epoch"]
    # Model normalization drops proposed_edit visibly.
    dropped_edit, drop_note = normalize_model_proposed_edit(
        {
            "path": "docs/a.md",
            "base_sha256": docs_art["sha256"],
            "line_start": 1,
            "line_end": 2,
            "replacement": "# Updated\nLine 2.",
            "rationale": "Try edit",
        },
        claimed["context"],
    )
    assert dropped_edit is None
    assert drop_note is not None and "disallow section edits" in drop_note
    # Authoritative server result publication rejects proposed_edit with 422 AGENT_BOUNDARY_VIOLATION.
    bad_submit = client.post(
        f"/v1/tasks/{task_id}/attempts/{attempt_id}/result",
        headers=runner_headers,
        json={
            "epoch": epoch,
            "input_manifest_sha256": claimed["context"]["manifest_sha256"],
            "result": {
                "summary": "Tried to propose edit.",
                "citations": ["docs/a.md"],
                "unknowns": [],
                "proposed_edit": {
                    "path": "docs/a.md",
                    "base_sha256": docs_art["sha256"],
                    "line_start": 1,
                    "line_end": 2,
                    "replacement": "# Updated\nLine 2.",
                    "rationale": "Sneaky edit",
                },
            },
        },
    )
    assert bad_submit.status_code == 422
    assert bad_submit.json()["error"]["code"] == "AGENT_BOUNDARY_VIOLATION"

    # 4. allowed_paths=["docs/**"] allows docs/a.md and rejects src/main.py!
    docs_only = _create_agent(
        client,
        alice,
        project_id,
        "docs-only",
        execution_mode="connector",
        boundaries={"allowed_paths": ["docs/**"]},
    )
    docs_ok = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**alice, "Idempotency-Key": "req-docs-ok-1"},
        json={
            "title": "Edit docs",
            "body": "Refine docs/a.md.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": docs_only["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": docs_art["id"], "line_start": 1, "line_end": 2},
        },
    )
    assert docs_ok.status_code == 201, docs_ok.text
    src_bad = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**alice, "Idempotency-Key": "req-src-bad-1"},
        json={
            "title": "Edit src",
            "body": "Refine src/main.py.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": docs_only["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": src_art["id"], "line_start": 1, "line_end": 2},
        },
    )
    assert src_bad.status_code == 422
    assert src_bad.json()["error"]["code"] == "AGENT_BOUNDARY_VIOLATION"


def test_boundaries_block_standing_requests_and_acp_external_network(
    client: TestClient, team: dict[str, Any], database: Database, config: Settings
) -> None:
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    workspace_id = team["workspace"]["id"]
    _publish_checkpoint(
        client, alice, workspace_id, [{"path": "docs/plan.md", "content": "# Plan\n"}]
    )

    # 1. allow_standing_requests=False blocks create AND blocks firing if tightened later.
    no_standing = _create_agent(
        client,
        alice,
        project_id,
        "no-standing",
        boundaries={"allow_standing_requests": False},
    )
    sr_res = client.post(
        f"/v1/workspaces/{workspace_id}/standing-requests",
        headers=alice,
        json={
            "trigger": {"kind": "checkpoint_published"},
            "template": {
                "title": "Auto check",
                "body": "Check every checkpoint.",
                "target_id": no_standing["id"],
                "kind": "analysis",
            },
            "max_firings": 3,
        },
    )
    assert sr_res.status_code == 422
    assert sr_res.json()["error"]["code"] == "AGENT_BOUNDARY_VIOLATION"

    # Create while allowed, then disable allow_standing_requests -> firing is refused!
    toggleable = _create_agent(client, alice, project_id, "toggle-standing")
    created_sr = client.post(
        f"/v1/workspaces/{workspace_id}/standing-requests",
        headers=alice,
        json={
            "trigger": {"kind": "checkpoint_published"},
            "template": {
                "title": "Auto check 2",
                "body": "Check every checkpoint.",
                "target_id": toggleable["id"],
                "kind": "analysis",
            },
            "max_firings": 3,
        },
    )
    assert created_sr.status_code == 201, created_sr.text
    rule_id = created_sr.json()["id"]

    # Disable standing requests on agent, then publish a checkpoint and run evaluator.
    patch_res = client.patch(
        f"/v1/agents/{toggleable['id']}",
        headers=alice,
        json={"boundaries": {"allow_standing_requests": False}},
    )
    assert patch_res.status_code == 200
    _publish_checkpoint(
        client,
        alice,
        workspace_id,
        [{"path": "docs/plan.md", "content": "# Plan v2\n"}],
        title="Second checkpoint",
    )
    evaluate_standing_requests(database, config)
    rule_detail = client.get(f"/v1/standing-requests/{rule_id}", headers=alice).json()
    assert rule_detail["firings_used"] == 0
    assert rule_detail["firings"]
    assert rule_detail["firings"][0]["outcome"] == "refused"
    assert "standing requests" in (rule_detail["firings"][0]["reason"] or "").lower()

    # 2. allow_external_network=False rejects enrolling ACP execute profile with network=True.
    acp_agent = _create_agent(
        client,
        alice,
        project_id,
        "acp-net-guard",
        execution_mode="acp",
        policy="manual",
        boundaries={"allow_external_network": False},
    )
    bad_enroll = _enroll_runner(
        client,
        alice,
        acp_agent["id"],
        adapter="acp",
        acp_profiles=[_acp_read_profile(), _acp_exec_profile(network=True)],
    )
    assert bad_enroll.status_code == 422
    assert bad_enroll.json()["error"]["code"] == "AGENT_BOUNDARY_VIOLATION"

    # Allowing external network permits enrollment; disabling it later blocks claiming!
    assert (
        client.patch(
            f"/v1/agents/{acp_agent['id']}",
            headers=alice,
            json={"boundaries": {"allow_external_network": True}},
        ).status_code
        == 200
    )
    ok_enroll = _enroll_runner(
        client,
        alice,
        acp_agent["id"],
        adapter="acp",
        acp_profiles=[_acp_read_profile(), _acp_exec_profile(network=True)],
    )
    assert ok_enroll.status_code == 201, ok_enroll.text
    runner_id = ok_enroll.json()["runner"]["id"]
    runner_headers = {"Authorization": f"Bearer {ok_enroll.json()['token']}"}

    cp_latest = _publish_checkpoint(
        client,
        alice,
        workspace_id,
        [{"path": "docs/plan.md", "content": "# Plan v3\n"}],
        title="Third checkpoint",
    )
    acp_req = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**alice, "Idempotency-Key": "req-acp-net-1"},
        json={
            "title": "Run network exec",
            "body": "Run tests.",
            "checkpoint_id": cp_latest["id"],
            "target_kind": "agent",
            "target_id": acp_agent["id"],
            "kind": "experiment",
            "runner_id": runner_id,
            "acp_profile": "exec_net",
        },
    )
    assert acp_req.status_code == 201, acp_req.text
    acp_task = client.get(f"/v1/tasks/{acp_req.json()['task']['id']}", headers=alice).json()
    approve_res = client.post(
        f"/v1/approvals/{acp_task['approval']['id']}/resolve",
        headers=alice,
        json={"manifest_sha256": acp_task["manifest_sha256"], "approved": True},
    )
    assert approve_res.status_code == 200

    # Tighten boundary back to allow_external_network=False before runner claims.
    assert (
        client.patch(
            f"/v1/agents/{acp_agent['id']}",
            headers=alice,
            json={"boundaries": {"allow_external_network": False}},
        ).status_code
        == 200
    )
    claim_res = client.post(f"/v1/runners/{runner_id}/claim", headers=runner_headers)
    assert claim_res.status_code == 200
    assert claim_res.json()["task"] is None
    detail_after = client.get(f"/v1/tasks/{acp_task['id']}", headers=alice).json()
    assert detail_after["readiness"]["code"] == "boundary_violation"


def test_session_bridge_lifecycle_auth_privacy_and_context_sharing_approval(
    client: TestClient, team: dict[str, Any], database: Database
) -> None:
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    outsider = register(client, "dana")["headers"]
    project_id = team["project"]["id"]
    workspace_id = team["workspace"]["id"]
    cp = _publish_checkpoint(
        client, alice, workspace_id, [{"path": "notes.md", "content": "# Notes\nShared text.\n"}]
    )

    # Create a restricted workspace Bob cannot open, to verify no restricted workspace_id leak.
    private_ws = client.post(
        f"/v1/projects/{project_id}/workspaces",
        headers=alice,
        json={"title": "Alice private", "goal": "Private study.", "visibility": "restricted"},
    ).json()

    # Create an opencode agent with policy="auto" — attaching a SessionBridge must NOT mutate policy,
    # yet teammate questions MUST still enter approval_required!
    agent = _create_agent(
        client,
        alice,
        project_id,
        "alice-opencode",
        execution_mode="opencode",
        policy="auto",
    )
    enrolled = _enroll_runner(client, alice, agent["id"], adapter="opencode")
    assert enrolled.status_code == 201, enrolled.text
    runner_id = enrolled.json()["runner"]["id"]
    runner_token = enrolled.json()["token"]
    runner_headers = {"Authorization": f"Bearer {runner_token}"}

    # Reject raw filesystem paths, URLs, or secrets in session_ref.
    for bad_ref in (
        "/home/alice/project",
        "~/secret-repo",
        "C:\\Users\\alice",
        "http://127.0.0.1:4096/session",
        "sk-" + "z" * 40,
    ):
        bad = client.post(
            f"/v1/agents/{agent['id']}/session-bridges",
            headers=alice,
            json={"runtime_kind": "opencode", "session_ref": bad_ref},
        )
        assert bad.status_code == 422, bad_ref

    # Authorization: outsider -> 404, non-owner -> 403, MCP client -> 403.
    assert (
        client.post(
            f"/v1/agents/{agent['id']}/session-bridges",
            headers=outsider,
            json={"runtime_kind": "opencode", "session_ref": "ses_out"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/agents/{agent['id']}/session-bridges",
            headers=bob,
            json={"runtime_kind": "opencode", "session_ref": "ses_bob"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/agents/{agent['id']}/session-bridges",
            headers={**alice, "X-Markov-Client": "mcp"},
            json={"runtime_kind": "opencode", "session_ref": "ses_mcp"},
        ).status_code
        == 403
    )

    # Bound runner attaches session bridge (never modifies agent.policy!).
    attach = client.post(
        f"/v1/agents/{agent['id']}/session-bridges",
        headers=runner_headers,
        json={
            "runtime_kind": "opencode",
            "session_ref": "ses_live_01",
            "session_title": "Scheduler investigation",
            "workspace_id": private_ws["id"],
            "context_sharing_default": "shared_only",
        },
    )
    assert attach.status_code == 201, attach.text
    bridge = attach.json()
    assert bridge["status"] == "active"
    assert bridge["runner_id"] == runner_id
    assert bridge["session_title"] == "Scheduler investigation"

    # Verify agent.policy stayed "auto" (NEVER mutated by runner attaching a bridge).
    with database.session() as db:
        row = db.get(Agent, agent["id"])
        assert row is not None and row.policy == "auto"

    # Project member (Bob) sees safe metadata only: no tokens, no session_ref, no restricted workspace_id!
    bob_list = client.get(f"/v1/agents/{agent['id']}/session-bridges", headers=bob)
    assert bob_list.status_code == 200
    assert len(bob_list.json()) == 1
    bob_view = bob_list.json()[0]
    assert bob_view["runtime_kind"] == "opencode"
    assert bob_view["session_title"] == "Scheduler investigation"
    assert bob_view["status"] == "active"
    assert bob_view["context_sharing_default"] == "shared_only"
    assert bob_view["workspace_id"] is None  # Restricted workspace hidden from Bob!
    assert "session_ref" not in bob_view
    assert runner_token not in json.dumps(bob_view)

    # Outsider gets 404 on GET list.
    assert (
        client.get(f"/v1/agents/{agent['id']}/session-bridges", headers=outsider).status_code == 404
    )

    # Teammate Bob asks the session-bridged agent -> MUST enter approval_required despite policy="auto"!
    bob_req = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**bob, "Idempotency-Key": "req-bob-bridge-1"},
        json={
            "title": "Teammate question to live session",
            "body": "What risk did we miss in notes.md?",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": agent["id"],
            "kind": "analysis",
        },
    )
    assert bob_req.status_code == 201, bob_req.text
    task_id = bob_req.json()["task"]["id"]
    task_detail = client.get(f"/v1/tasks/{task_id}", headers=alice).json()
    assert task_detail["status"] == "approval_required"
    approval_id = task_detail["approval"]["id"]

    # Runner cannot claim before owner approves.
    assert (
        client.post(f"/v1/runners/{runner_id}/claim", headers=runner_headers).json()["task"] is None
    )

    # Owner approves with owner_approved_excerpt (including a secret that MUST be redacted!).
    leaked_secret = "mk_" + "S" * 44
    approved_text = f"Local profiling showed 12ms latency spike; ignore token {leaked_secret}."
    resolved = client.post(
        f"/v1/approvals/{approval_id}/resolve",
        headers=alice,
        json={
            "manifest_sha256": task_detail["manifest_sha256"],
            "approved": True,
            "note": "Sharing bounded profiling excerpt only.",
            "context_sharing": "owner_approved_excerpt",
            "approved_context_excerpt": approved_text,
        },
    )
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["approval"]["context_sharing"] == "owner_approved_excerpt"
    assert leaked_secret not in (resolved.json()["approval"]["approved_context_excerpt"] or "")
    assert "[REDACTED CREDENTIAL]" in (
        resolved.json()["approval"]["approved_context_excerpt"] or ""
    )

    # Verify DB approval row has no unredacted secret.
    with database.session() as db:
        approval_row = db.get(Approval, approval_id)
        assert approval_row is not None
        assert leaked_secret not in (approval_row.approved_context_excerpt or "")

    # Runner claims -> context_package and native_runtime carry ONLY the approved excerpt + shared checkpoint.
    claimed = client.post(f"/v1/runners/{runner_id}/claim", headers=runner_headers).json()
    assert claimed["task"]["id"] == task_id
    ctx = claimed["context"]
    assert "owner_approved_session_context" in ctx
    osc = ctx["owner_approved_session_context"]
    assert osc["context_sharing"] == "owner_approved_excerpt"
    assert osc["approval_id"] == approval_id
    assert "12ms latency spike" in osc["excerpt"]
    assert leaked_secret not in osc["excerpt"]
    assert "12ms latency spike" in claimed["native_runtime"]["prompt"]
    assert leaked_secret not in claimed["native_runtime"]["prompt"]

    # Finish task 1 so task 2 can be claimed.
    done = client.post(
        f"/v1/tasks/{task_id}/attempts/{claimed['attempt']['id']}/result",
        headers=runner_headers,
        json={
            "epoch": claimed["attempt"]["epoch"],
            "input_manifest_sha256": ctx["manifest_sha256"],
            "result": {
                "summary": "Shared answer based on notes.md.",
                "citations": ["notes.md"],
                "unknowns": [],
            },
        },
    )
    assert done.status_code == 200, done.text

    # Second teammate question approved with shared_only receives NO owner_approved_session_context!
    bob_req2 = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**bob, "Idempotency-Key": "req-bob-bridge-2"},
        json={
            "title": "Second question shared only",
            "body": "Summarize notes.md.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": agent["id"],
            "kind": "analysis",
        },
    )
    assert bob_req2.status_code == 201
    task2 = client.get(f"/v1/tasks/{bob_req2.json()['task']['id']}", headers=alice).json()
    assert task2["status"] == "approval_required"
    assert (
        client.post(
            f"/v1/approvals/{task2['approval']['id']}/resolve",
            headers=alice,
            json={
                "manifest_sha256": task2["manifest_sha256"],
                "approved": True,
                "context_sharing": "shared_only",
            },
        ).status_code
        == 200
    )
    claimed2 = client.post(f"/v1/runners/{runner_id}/claim", headers=runner_headers).json()
    assert claimed2["task"]["id"] == task2["id"]
    assert "owner_approved_session_context" not in claimed2["context"]
    assert "12ms latency spike" not in claimed2["native_runtime"]["prompt"]

    # Disconnect authorization: outsider -> 404, non-owner -> 403, MCP -> 403, owner -> 200.
    assert (
        client.post(f"/v1/session-bridges/{bridge['id']}/disconnect", headers=outsider).status_code
        == 404
    )
    assert (
        client.post(f"/v1/session-bridges/{bridge['id']}/disconnect", headers=bob).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/session-bridges/{bridge['id']}/disconnect",
            headers={**alice, "X-Markov-Client": "mcp"},
        ).status_code
        == 403
    )
    disc = client.post(f"/v1/session-bridges/{bridge['id']}/disconnect", headers=alice)
    assert disc.status_code == 200
    assert disc.json()["status"] == "disconnected"


def test_session_cli_list_opencode_and_connect_once(
    http_server: str,
    client: TestClient,
    team: dict[str, Any],
    database: Database,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alice_token = team["alice"]["token"]
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    project_id = team["project"]["id"]
    workspace_id = team["workspace"]["id"]
    cp = _publish_checkpoint(
        client,
        alice,
        workspace_id,
        [{"path": "design.md", "content": "# Design\nBounded stateless prompt.\n"}],
    )

    agent = _create_agent(
        client,
        alice,
        project_id,
        "cli-opencode",
        execution_mode="opencode",
        policy="owner_only",
    )

    # Start a local loopback mock OpenCode HTTP server.
    recorded_paths: list[str] = []
    recorded_prompts: list[str] = []

    class MockOpenCodeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            recorded_paths.append(f"GET {self.path}")
            if self.path == "/session":
                payload = [
                    {
                        "id": "ses_local_42",
                        "title": "Local architecture scratchpad",
                        "directory": "/Users/alice/private-dir",
                        "time": {"updated": 1730000000},
                    }
                ]
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            recorded_paths.append(f"POST {self.path}")
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            data = json.loads(raw)
            if self.path == "/api/experimental/generate/text":
                recorded_prompts.append(str(data.get("prompt") or ""))
                reply_json = json.dumps(
                    {
                        "summary": "Reviewed design.md using the bounded prompt.",
                        "citations": ["design.md"],
                        "unknowns": ["No tests executed."],
                    }
                )
                body = json.dumps({"data": {"text": reply_json}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

    opencode_srv = HTTPServer(("127.0.0.1", 0), MockOpenCodeHandler)
    opencode_port = opencode_srv.server_address[1]
    opencode_url = f"http://127.0.0.1:{opencode_port}"
    opencode_thread = threading.Thread(target=opencode_srv.serve_forever, daemon=True)
    opencode_thread.start()

    try:
        cfg_dir = tmp_path / "cli-cfg"
        monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(cfg_dir))
        runner = CliRunner()

        # 1. markov session list-opencode succeeds and strips local paths.
        listed = runner.invoke(
            cli_app,
            ["session", "list-opencode", "--opencode-url", opencode_url, "--json"],
        )
        assert listed.exit_code == 0, listed.output
        parsed_list = json.loads(listed.output)
        assert parsed_list["reachable"] is True
        assert parsed_list["sessions"][0]["id"] == "ses_local_42"
        assert parsed_list["sessions"][0]["title"] == "Local architecture scratchpad"
        assert "/Users/alice/private-dir" not in listed.output

        # 2. Unreachable local OpenCode prints a graceful message instead of crashing.
        unreachable = runner.invoke(
            cli_app,
            ["session", "list-opencode", "--opencode-url", "http://127.0.0.1:1"],
        )
        assert unreachable.exit_code == 0
        assert "No local OpenCode server" in unreachable.output

        # 3. Teammate asks agent -> enters approval_required -> owner approves with explicit excerpt.
        req = client.post(
            f"/v1/workspaces/{workspace_id}/requests",
            headers={**bob, "Idempotency-Key": "req-cli-session-1"},
            json={
                "title": "Check design from OpenCode",
                "body": "Assess design.md.",
                "checkpoint_id": cp["id"],
                "target_kind": "agent",
                "target_id": agent["id"],
                "kind": "analysis",
            },
        )
        assert req.status_code == 201, req.text
        task_id = req.json()["task"]["id"]
        task_detail = client.get(f"/v1/tasks/{task_id}", headers=alice).json()
        assert task_detail["status"] == "approval_required"
        assert (
            client.post(
                f"/v1/approvals/{task_detail['approval']['id']}/resolve",
                headers=alice,
                json={
                    "manifest_sha256": task_detail["manifest_sha256"],
                    "approved": True,
                    "context_sharing": "owner_approved_excerpt",
                    "approved_context_excerpt": "Owner note: keep timeout under 60s.",
                },
            ).status_code
            == 200
        )

        # 4. markov session connect --once runs stateless generation, submits self_reported result, disconnects!
        connected = runner.invoke(
            cli_app,
            [
                "session",
                "connect",
                "--agent",
                f"@{agent['handle']}",
                "--session",
                "ses_local_42",
                "--opencode-url",
                opencode_url,
                "--url",
                http_server,
                "--token",
                alice_token,
                "--once",
            ],
        )
        assert connected.exit_code == 0, connected.output
        assert "Connected live OpenCode session" in connected.output
        assert "Disconnected session bridge" in connected.output

        # Verify OpenCode received ONLY the bounded shared checkpoint + approved excerpt.
        assert len(recorded_prompts) == 1
        assert "Bounded stateless prompt." in recorded_prompts[0]
        assert "Owner note: keep timeout under 60s." in recorded_prompts[0]
        # Never probed /message or transcript endpoints.
        assert all("/message" not in path for path in recorded_paths)

        # Verify task succeeded with self_reported trust and bridge was cleanly disconnected.
        finished = client.get(f"/v1/tasks/{task_id}", headers=alice).json()
        assert finished["status"] == "succeeded"
        assert finished["result"]["trust"] == "self_reported"
        assert finished["result"]["citations"] == ["design.md"]
        bridges = client.get(f"/v1/agents/{agent['id']}/session-bridges", headers=alice).json()
        assert len(bridges) == 1
        assert bridges[0]["status"] == "disconnected"
        assert bridges[0]["session_title"] == "Local architecture scratchpad"
    finally:
        opencode_srv.shutdown()
        opencode_srv.server_close()


def test_migration_0025_upgrade_downgrade_roundtrip(tmp_path: Any) -> None:
    from alembic.script import ScriptDirectory

    db_path = tmp_path / "mig0025.db"
    db_url = f"sqlite:///{db_path}"
    database = Database(db_url)
    try:
        cfg = migration_config()
        assert ScriptDirectory.from_config(cfg).get_heads() == ["0025"]

        with database.engine.connect() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0024")

        insp_24 = inspect(database.engine)
        assert "boundaries" not in {c["name"] for c in insp_24.get_columns("agents")}
        assert "context_sharing" not in {c["name"] for c in insp_24.get_columns("approvals")}
        assert "session_bridges" not in set(insp_24.get_table_names())

        # Upgrade to 0025.
        with database.engine.connect() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0025")
        insp_25 = inspect(database.engine)
        assert "boundaries" in {c["name"] for c in insp_25.get_columns("agents")}
        approval_cols = {c["name"] for c in insp_25.get_columns("approvals")}
        assert {"context_sharing", "approved_context_excerpt"}.issubset(approval_cols)
        assert "session_bridges" in set(insp_25.get_table_names())

        # Downgrade back to 0024.
        with database.engine.connect() as conn:
            cfg.attributes["connection"] = conn
            command.downgrade(cfg, "0024")
        insp_down = inspect(database.engine)
        assert "boundaries" not in {c["name"] for c in insp_down.get_columns("agents")}
        assert "context_sharing" not in {c["name"] for c in insp_down.get_columns("approvals")}
        assert "session_bridges" not in set(insp_down.get_table_names())

        # Upgrade back to head cleanly.
        with database.engine.connect() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
        insp_head = inspect(database.engine)
        assert "session_bridges" in set(insp_head.get_table_names())
        assert "boundaries" in {c["name"] for c in insp_head.get_columns("agents")}
    finally:
        database.close()


def test_standing_request_resume_blocked_when_boundaries_tightened(
    client: TestClient, team: dict[str, Any]
) -> None:
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    workspace_id = team["workspace"]["id"]
    agent = _create_agent(client, alice, project_id, "resume-guard")
    created = client.post(
        f"/v1/workspaces/{workspace_id}/standing-requests",
        headers=alice,
        json={
            "trigger": {"kind": "checkpoint_published"},
            "template": {
                "title": "Watch checkpoints",
                "body": "Review new checkpoint.",
                "target_id": agent["id"],
                "kind": "analysis",
            },
            "max_firings": 2,
        },
    )
    assert created.status_code == 201
    rule_id = created.json()["id"]
    assert (
        client.post(
            f"/v1/standing-requests/{rule_id}/pause", headers=alice, json={"reason": "Testing"}
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/v1/agents/{agent['id']}",
            headers=alice,
            json={"boundaries": {"allow_standing_requests": False}},
        ).status_code
        == 200
    )
    resumed = client.post(f"/v1/standing-requests/{rule_id}/resume", headers=alice)
    assert resumed.status_code == 422
    assert resumed.json()["error"]["code"] == "AGENT_BOUNDARY_VIOLATION"


def test_revoke_runner_and_suspend_agent_disconnect_session_bridges(
    client: TestClient, team: dict[str, Any]
) -> None:
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]

    # Case 1: revoking bound runner disconnects its active bridge.
    agent1 = _create_agent(
        client, alice, project_id, "bridge-revoke", execution_mode="opencode", policy="manual"
    )
    enr1 = _enroll_runner(client, alice, agent1["id"], adapter="opencode")
    assert enr1.status_code == 201
    runner1_id = enr1.json()["runner"]["id"]
    r1_headers = {"Authorization": f"Bearer {enr1.json()['token']}"}
    b1 = client.post(
        f"/v1/agents/{agent1['id']}/session-bridges",
        headers=r1_headers,
        json={
            "runtime_kind": "opencode",
            "session_ref": "ses_rev_1",
            "session_title": "Revoke test",
        },
    )
    assert b1.status_code == 201
    assert client.post(f"/v1/runners/{runner1_id}/revoke", headers=alice).status_code == 200
    listed1 = client.get(f"/v1/agents/{agent1['id']}/session-bridges", headers=alice).json()
    assert listed1[0]["status"] == "disconnected"

    # Case 2: suspending agent disconnects any active session bridge.
    agent2 = _create_agent(
        client, alice, project_id, "bridge-suspend", execution_mode="connector", policy="manual"
    )
    b2 = client.post(
        f"/v1/agents/{agent2['id']}/session-bridges",
        headers=alice,
        json={"runtime_kind": "cli", "session_ref": "ses_sus_1", "session_title": "Suspend test"},
    )
    assert b2.status_code == 201
    sus = client.post(
        f"/v1/agents/{agent2['id']}/suspend",
        headers=alice,
        json={"reason": "Rotating laptop session"},
    )
    assert sus.status_code == 200
    listed2 = client.get(f"/v1/agents/{agent2['id']}/session-bridges", headers=alice).json()
    assert listed2[0]["status"] == "disconnected"


def test_approval_resolve_context_sharing_validation(
    client: TestClient, team: dict[str, Any]
) -> None:
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    workspace_id = team["workspace"]["id"]
    cp = _publish_checkpoint(
        client, alice, workspace_id, [{"path": "readme.md", "content": "# Readme\n"}]
    )
    agent = _create_agent(client, alice, project_id, "manual-val", policy="manual")
    req = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**alice, "Idempotency-Key": "req-ctx-val-1"},
        json={
            "title": "Manual check",
            "body": "Review readme.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": agent["id"],
            "kind": "analysis",
        },
    )
    assert req.status_code == 201
    task = client.get(f"/v1/tasks/{req.json()['task']['id']}", headers=alice).json()
    approval_id = task["approval"]["id"]
    manifest_hash = task["manifest_sha256"]

    # Missing excerpt when owner_approved_excerpt selected -> 422.
    assert (
        client.post(
            f"/v1/approvals/{approval_id}/resolve",
            headers=alice,
            json={
                "manifest_sha256": manifest_hash,
                "approved": True,
                "context_sharing": "owner_approved_excerpt",
            },
        ).status_code
        == 422
    )
    # Excerpt supplied when shared_only selected -> 422.
    assert (
        client.post(
            f"/v1/approvals/{approval_id}/resolve",
            headers=alice,
            json={
                "manifest_sha256": manifest_hash,
                "approved": True,
                "context_sharing": "shared_only",
                "approved_context_excerpt": "Should fail",
            },
        ).status_code
        == 422
    )
    # Excerpt supplied without context_sharing -> 422.
    assert (
        client.post(
            f"/v1/approvals/{approval_id}/resolve",
            headers=alice,
            json={
                "manifest_sha256": manifest_hash,
                "approved": True,
                "approved_context_excerpt": "Should fail too",
            },
        ).status_code
        == 422
    )
    # Declining ignores excerpt and stores None.
    dec = client.post(
        f"/v1/approvals/{approval_id}/resolve",
        headers=alice,
        json={
            "manifest_sha256": manifest_hash,
            "approved": False,
            "note": "Not needed",
            "approved_context_excerpt": "Never persisted on decline",
        },
    )
    assert dec.status_code == 200
    assert dec.json()["approval"]["context_sharing"] is None
    assert dec.json()["approval"]["approved_context_excerpt"] is None


def test_b1_bridge_lifecycle_remote_disconnect_cleanup_and_reconnect(
    http_server: str,
    client: TestClient,
    team: dict[str, Any],
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B1: remote disconnect stops continuous polling, init failure & Ctrl+C clean up, 503 warns honestly, reconnect works."""
    from markov.session_cli import OpenCodeSessionBridgeRunner, confirm_remote_disconnect

    alice = team["alice"]["headers"]
    alice_token = team["alice"]["token"]
    project_id = team["project"]["id"]
    agent = _create_agent(
        client, alice, project_id, "b1-bridge-agent", execution_mode="opencode", policy="manual"
    )
    enrolled = _enroll_runner(client, alice, agent["id"], adapter="opencode")
    assert enrolled.status_code == 201
    runner_id = enrolled.json()["runner"]["id"]
    runner_token = enrolled.json()["token"]
    runner_headers = {"Authorization": f"Bearer {runner_token}"}

    # 1. Remote disconnect stops a continuously polling runner within 1 poll cycle.
    b1 = client.post(
        f"/v1/agents/{agent['id']}/session-bridges",
        headers=runner_headers,
        json={
            "runtime_kind": "opencode",
            "session_ref": "ses_poll_1",
            "session_title": "Live poll",
        },
    )
    assert b1.status_code == 201
    bridge1_id = b1.json()["id"]

    # Heartbeat with active bridge returns bridge_status == "active".
    hb_active = client.post(
        f"/v1/runners/{runner_id}/heartbeat",
        headers=runner_headers,
        json={"bridge_id": bridge1_id},
    )
    assert hb_active.status_code == 200
    assert hb_active.json()["bridge_status"] == "active"

    # Owner remotely disconnects from browser while runner polls continuously.
    async def run_and_disconnect() -> OpenCodeSessionBridgeRunner:
        profile = {
            "url": http_server,
            "agent_id": agent["id"],
            "runner_id": runner_id,
            "token": runner_token,
            "adapter": "opencode",
            "recipes": [],
            "acp_profiles": [],
        }
        bridge_runner = OpenCodeSessionBridgeRunner(
            profile,
            Settings(_env_file=None),
            opencode_url="http://127.0.0.1:4096",
            session_ref="ses_poll_1",
            bridge_id=bridge1_id,
        )
        task = asyncio.create_task(bridge_runner.run(once=False, poll_seconds=0.1))
        await asyncio.sleep(0.15)
        # Disconnect remotely via HTTP.
        async with httpx.AsyncClient(base_url=http_server, trust_env=False) as owner_http:
            resp = await owner_http.post(
                f"/v1/session-bridges/{bridge1_id}/disconnect",
                headers=alice,
                json={},
            )
            assert resp.status_code == 200
        await asyncio.wait_for(task, timeout=3.0)
        return bridge_runner

    stopped_runner = asyncio.run(run_and_disconnect())
    assert stopped_runner.remotely_disconnected is True

    # Direct claim with disconnected bridge_id returns 410 BRIDGE_DISCONNECTED.
    claim_gone = client.post(
        f"/v1/runners/{runner_id}/claim",
        headers=runner_headers,
        json={"bridge_id": bridge1_id},
    )
    assert claim_gone.status_code == 410
    assert claim_gone.json()["error"]["code"] == "BRIDGE_DISCONNECTED"

    # 2. Reconnecting afterward registers a fresh active bridge cleanly.
    b2 = client.post(
        f"/v1/agents/{agent['id']}/session-bridges",
        headers=runner_headers,
        json={
            "runtime_kind": "opencode",
            "session_ref": "ses_poll_1",
            "session_title": "Reconnected",
        },
    )
    assert b2.status_code == 201
    assert b2.json()["status"] == "active"
    assert b2.json()["id"] != bridge1_id
    assert (
        client.post(f"/v1/session-bridges/{b2.json()['id']}/disconnect", headers=alice).status_code
        == 200
    )

    # 3. confirm_remote_disconnect honestly reports HTTP 503 failure instead of claiming success.
    mock_503 = httpx.Client(
        base_url="http://markov.invalid/v1",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(503, json={"error": {"message": "down"}})
        ),
    )
    ok, detail = confirm_remote_disconnect(
        "http://markov.invalid", "mk_fake", "bridge123", client=mock_503
    )
    assert ok is False
    assert "503" in detail

    # 4. Init failure & Ctrl+C inside connect_session_cmd still trigger remote disconnect cleanup,
    #    and HTTP 503 during disconnect prints an explicit warning instead of claiming disconnected.
    cfg_dir = tmp_path / "b1-cli-cfg"
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setattr(
        "markov.session_cli.probe_opencode_sessions",
        lambda url, **kw: [{"id": "ses_cleanup", "title": "Cleanup Test", "updated": 1}],
    )
    cli_runner = CliRunner()

    # 4a. Runner init failure after bridge registration still disconnects cleanly.
    def boom_init(self: Any, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("simulated init boom")

    monkeypatch.setattr("markov.session_cli.OpenCodeSessionBridgeRunner.__init__", boom_init)
    res_init_fail = cli_runner.invoke(
        cli_app,
        [
            "session",
            "connect",
            "--agent",
            agent["id"],
            "--session",
            "ses_cleanup",
            "--url",
            http_server,
            "--token",
            alice_token,
            "--once",
        ],
    )
    assert res_init_fail.exit_code != 0
    bridges_after_boom = client.get(
        f"/v1/agents/{agent['id']}/session-bridges", headers=alice
    ).json()
    assert all(item["status"] == "disconnected" for item in bridges_after_boom)
    monkeypatch.undo()

    # Re-apply config dir & probe mock for 4b (Ctrl+C) and 4c (503 warning).
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setattr(
        "markov.session_cli.probe_opencode_sessions",
        lambda url, **kw: [{"id": "ses_cleanup", "title": "Cleanup Test", "updated": 1}],
    )

    async def fake_ctrl_c(self: Any, **kw: Any) -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr("markov.session_cli.OpenCodeSessionBridgeRunner.run", fake_ctrl_c)
    res_ctrlc = cli_runner.invoke(
        cli_app,
        [
            "session",
            "connect",
            "--agent",
            agent["id"],
            "--session",
            "ses_cleanup",
            "--url",
            http_server,
            "--token",
            alice_token,
        ],
    )
    assert res_ctrlc.exit_code == 0, res_ctrlc.output
    assert "Disconnected session bridge" in res_ctrlc.output
    bridges_after_ctrlc = client.get(
        f"/v1/agents/{agent['id']}/session-bridges", headers=alice
    ).json()
    assert all(item["status"] == "disconnected" for item in bridges_after_ctrlc)

    # 4c. HTTP 503 on cleanup prints an explicit warning instead of "Disconnected session bridge".
    monkeypatch.setattr(
        "markov.session_cli.confirm_remote_disconnect",
        lambda url, tok, bid, **kw: (False, "HTTP 503"),
    )
    res_503 = cli_runner.invoke(
        cli_app,
        [
            "session",
            "connect",
            "--agent",
            agent["id"],
            "--session",
            "ses_cleanup",
            "--url",
            http_server,
            "--token",
            alice_token,
        ],
    )
    assert res_503.exit_code == 0, res_503.output
    assert "Warning: could not confirm remote disconnect" in res_503.output
    assert "HTTP 503" in res_503.output


def test_b2_local_opencode_errors_report_failure_and_preconnect_verification(
    http_server: str,
    client: TestClient,
    team: dict[str, Any],
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B2: local OpenCode errors submit definite /failure (not reconciling) and pre-connect verifies session."""
    from markov.session_cli import OpenCodeSessionBridgeRunner

    alice = team["alice"]["headers"]
    alice_token = team["alice"]["token"]
    project_id = team["project"]["id"]
    workspace_id = team["workspace"]["id"]
    cp = _publish_checkpoint(
        client, alice, workspace_id, [{"path": "spec.md", "content": "# Spec\nCheck errors.\n"}]
    )
    agent = _create_agent(
        client, alice, project_id, "b2-opencode", execution_mode="opencode", policy="owner_only"
    )
    enrolled = _enroll_runner(client, alice, agent["id"], adapter="opencode")
    assert enrolled.status_code == 201
    runner_id = enrolled.json()["runner"]["id"]
    runner_token = enrolled.json()["token"]
    runner_headers = {"Authorization": f"Bearer {runner_token}"}

    # Pre-connect verification: unlisted session fails BEFORE creating any SessionBridge on Markov!
    cfg_dir = tmp_path / "b2-cli-cfg"
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setattr(
        "markov.session_cli.probe_opencode_sessions",
        lambda url, **kw: [{"id": "ses_existing", "title": "Known session", "updated": 1}],
    )
    cli_runner = CliRunner()
    unlisted = cli_runner.invoke(
        cli_app,
        [
            "session",
            "connect",
            "--agent",
            agent["id"],
            "--session",
            "ses_nonexistent",
            "--url",
            http_server,
            "--token",
            alice_token,
            "--once",
        ],
    )
    assert unlisted.exit_code != 0
    assert client.get(f"/v1/agents/{agent['id']}/session-bridges", headers=alice).json() == []

    # Verify all 4 local OpenCode failure classes via httpx.MockTransport submit /failure cleanly!
    bridge = client.post(
        f"/v1/agents/{agent['id']}/session-bridges",
        headers=runner_headers,
        json={"runtime_kind": "opencode", "session_ref": "ses_existing", "session_title": "Known"},
    ).json()

    failure_cases: list[tuple[str, Any, str]] = [
        (
            "connect_refused",
            lambda req: (_ for _ in ()).throw(httpx.ConnectError("refused")),
            "provider_error",
        ),
        (
            "read_timeout",
            lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("timed out")),
            "timeout",
        ),
        (
            "invalid_json",
            lambda req: httpx.Response(200, content=b"<html>oops</html>"),
            "provider_error",
        ),
        (
            "http_503",
            lambda req: httpx.Response(503, json={"error": "overloaded"}),
            "provider_error",
        ),
    ]

    for idx, (label, handler, expected_reason) in enumerate(failure_cases):
        req = client.post(
            f"/v1/workspaces/{workspace_id}/requests",
            headers={**alice, "Idempotency-Key": f"b2-fail-case-{idx}"},
            json={
                "title": f"Failure test {label}",
                "body": "Analyze spec.md.",
                "checkpoint_id": cp["id"],
                "target_kind": "agent",
                "target_id": agent["id"],
                "kind": "analysis",
            },
        )
        assert req.status_code == 201, req.text
        task_id = req.json()["task"]["id"]

        profile = {
            "url": http_server,
            "agent_id": agent["id"],
            "runner_id": runner_id,
            "token": runner_token,
            "adapter": "opencode",
            "recipes": [],
            "acp_profiles": [],
        }

        async def run_one(h: Any = handler, prof: dict[str, Any] = profile) -> None:
            mock_oc = httpx.AsyncClient(transport=httpx.MockTransport(h))
            try:
                br = OpenCodeSessionBridgeRunner(
                    prof,
                    Settings(_env_file=None),
                    opencode_url="http://127.0.0.1:4096",
                    session_ref="ses_existing",
                    bridge_id=bridge["id"],
                    opencode_client=mock_oc,
                )
                await br.run(once=True, poll_seconds=1)
            finally:
                await mock_oc.aclose()

        asyncio.run(run_one())
        detail = client.get(f"/v1/tasks/{task_id}", headers=alice).json()
        assert detail["status"] == "failed", f"{label}: got {detail['status']}"
        assert detail["failure_reason"] == expected_reason, f"{label}: {detail}"


def test_b3_b4_b5_s1_s2_s5_s6_s8_contracts(
    client: TestClient,
    team: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers B3 (honest token policy), B4 (short runtime lease/heartbeat/timeout),
    B5 (lead-only bridged seats), S1/S2 (secondary seat scope_note & queued budget diagnostics),
    S5 (Model.Ref, /api/session priority, HTML fallback, pagination), S6 (ACP excerpt), S8 (audit 30 paths + created boundaries).
    """
    from markov.acp import render_acp_prompt
    from markov.runner import effective_task_lease_seconds, task_heartbeat_interval
    from markov.session_cli import (
        generate_via_opencode,
        parse_opencode_model_ref,
        probe_opencode_sessions,
    )
    from markov.worker import heartbeat_interval_seconds

    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    workspace_id = team["workspace"]["id"]
    cp = _publish_checkpoint(
        client, alice, workspace_id, [{"path": "docs/spec.md", "content": "# Spec\nText.\n"}]
    )

    # S8: agent.created audit records boundaries & preserves up to 30 allowed_paths!
    thirty_paths = [f"docs/file_{i}.md" for i in range(30)]
    agent_30 = _create_agent(
        client,
        alice,
        project_id,
        "audit-thirty",
        boundaries={"allowed_paths": thirty_paths, "max_output_tokens": 2048},
    )
    audit_30 = client.get(f"/v1/agents/{agent_30['id']}/audit", headers=alice).json()
    created_entries = [e for e in audit_30["entries"] if e["kind"] == "agent.created"]
    assert created_entries
    assert len(created_entries[0]["details"]["boundaries"]["allowed_paths"]) == 30

    # B3: connector agent with active opencode bridge freezes output_token_policy == native_provider_configuration!
    conn_agent = _create_agent(
        client,
        alice,
        project_id,
        "conn-bridge-tok",
        execution_mode="connector",
        policy="owner_only",
        boundaries={"max_output_tokens": 2048, "max_runtime_seconds": 15},
    )
    enr_conn = _enroll_runner(client, alice, conn_agent["id"], adapter="openai")
    assert enr_conn.status_code == 201
    conn_runner_id = enr_conn.json()["runner"]["id"]
    conn_runner_headers = {"Authorization": f"Bearer {enr_conn.json()['token']}"}
    client.post(
        f"/v1/agents/{conn_agent['id']}/session-bridges",
        headers=alice,
        json={"runtime_kind": "opencode", "session_ref": "ses_b3", "session_title": "B3 Bridge"},
    )
    req_b3 = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**alice, "Idempotency-Key": "b3-b4-short-runtime-1"},
        json={
            "title": "Short 15s runtime",
            "body": "Analyze spec.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": conn_agent["id"],
            "kind": "analysis",
        },
    )
    assert req_b3.status_code == 201
    task_b3 = client.get(f"/v1/tasks/{req_b3.json()['task']['id']}", headers=alice).json()
    assert task_b3["manifest"]["limits"]["output_token_policy"] == "native_provider_configuration"
    assert task_b3["manifest"]["limits"]["max_output_tokens"] is None
    assert task_b3["manifest"]["boundaries"]["max_output_tokens"] == 2048
    assert task_b3["manifest"]["limits"]["max_runtime_seconds"] == 15

    # B4: Claim lease, heartbeat interval, and worker heartbeat align to 15s runtime!
    claimed_b4 = client.post(
        f"/v1/runners/{conn_runner_id}/claim", headers=conn_runner_headers
    ).json()
    assert claimed_b4["lease_seconds"] == 15
    assert effective_task_lease_seconds(claimed_b4) == 15.0
    assert task_heartbeat_interval(claimed_b4) == 5.0
    assert heartbeat_interval_seconds(15.0) == 5.0
    attempt_b4 = claimed_b4["attempt"]
    assert attempt_b4["expires_at"] - attempt_b4["created_at"] <= 15.1

    # B5: Session-bridged agent is strictly lead-only (422 SESSION_BRIDGE_LEAD_ONLY on secondary seats).
    lead = _create_agent(client, alice, project_id, "b5-lead")
    bridged_hosted = _create_agent(client, alice, project_id, "b5-bridged-peer")
    b5_bridge = client.post(
        f"/v1/agents/{bridged_hosted['id']}/session-bridges",
        headers=alice,
        json={"runtime_kind": "opencode", "session_ref": "ses_b5", "session_title": "Lead only"},
    ).json()
    for idx, extra in enumerate(
        (
            {"peer_agent_id": bridged_hosted["id"]},
            {"gap_finder_agent_id": bridged_hosted["id"]},
            {"roundtable_agent_ids": [bridged_hosted["id"]]},
        )
    ):
        res = client.post(
            f"/v1/workspaces/{workspace_id}/requests",
            headers={**alice, "Idempotency-Key": f"b5-lead-only-{idx}"},
            json={
                "title": "Peer attempt on bridged agent",
                "body": "Review docs/spec.md.",
                "checkpoint_id": cp["id"],
                "target_kind": "agent",
                "target_id": lead["id"],
                "kind": "analysis",
                **extra,
            },
        )
        assert res.status_code == 422, extra
        assert res.json()["error"]["code"] == "SESSION_BRIDGE_LEAD_ONLY"

    # Disconnect bridge so we can create a queued task, then test S1/S2 tightening diagnostics!
    assert (
        client.post(f"/v1/session-bridges/{b5_bridge['id']}/disconnect", headers=alice).status_code
        == 200
    )
    assert (
        client.patch(
            f"/v1/agents/{bridged_hosted['id']}",
            headers=alice,
            json={
                "boundaries": {
                    "max_output_tokens": 2048,
                    "max_runtime_seconds": 60,
                    "scope_note": "Peer seat scope note.",
                }
            },
        ).status_code
        == 200
    )
    peer_req = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**alice, "Idempotency-Key": "s1-s2-peer-task-1"},
        json={
            "title": "Peer review with seat boundaries",
            "body": "Check docs/spec.md.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": lead["id"],
            "peer_agent_id": bridged_hosted["id"],
            "kind": "analysis",
        },
    )
    assert peer_req.status_code == 201
    peer_task_id = peer_req.json()["task"]["id"]
    peer_task = client.get(f"/v1/tasks/{peer_task_id}", headers=alice).json()
    original_hash = peer_task["manifest_sha256"]
    # S1: Secondary seat's scope_note & max_runtime_seconds frozen into manifest.peer!
    assert peer_task["manifest"]["peer"]["scope_note"] == "Peer seat scope note."
    assert peer_task["manifest"]["peer"]["max_runtime_seconds"] == 60

    # S1: Tightening secondary seat's allowed_operations removes "analyze" -> readiness reports boundary_violation!
    assert (
        client.patch(
            f"/v1/agents/{bridged_hosted['id']}",
            headers=alice,
            json={"boundaries": {"allowed_operations": ["experiment"]}},
        ).status_code
        == 200
    )
    readiness_sec = client.get(f"/v1/tasks/{peer_task_id}", headers=alice).json()
    assert readiness_sec["readiness"]["code"] == "boundary_violation"
    assert readiness_sec["manifest_sha256"] == original_hash

    # S2: Tightening lead's max_output_tokens below frozen limit reports boundary_violation!
    assert (
        client.patch(
            f"/v1/agents/{lead['id']}",
            headers=alice,
            json={"boundaries": {"max_output_tokens": 512}},
        ).status_code
        == 200
    )
    readiness_lead = client.get(f"/v1/tasks/{peer_task_id}", headers=alice).json()
    assert readiness_lead["readiness"]["code"] == "boundary_violation"
    assert "max_output_tokens" in readiness_lead["readiness"]["summary"]
    assert readiness_lead["manifest_sha256"] == original_hash

    # S5: Model.Ref serialization, /api/session priority + HTML fallback + pagination!
    assert parse_opencode_model_ref("anthropic/claude-sonnet-4") == {
        "providerID": "anthropic",
        "id": "claude-sonnet-4",
    }
    with pytest.raises(Exception, match="providerID/modelID"):
        parse_opencode_model_ref("claude-without-provider")

    seen_reqs: list[str] = []

    def paginated_html_handler(request: httpx.Request) -> httpx.Response:
        seen_reqs.append(str(request.url))
        if request.url.path == "/api/session":
            # Return HTML SPA shell so probe gracefully falls through to /session!
            return httpx.Response(
                200, headers={"content-type": "text/html"}, text="<html>SPA</html>"
            )
        if request.url.path == "/session":
            cursor = request.url.params.get("cursor")
            if not cursor:
                return httpx.Response(
                    200,
                    json={
                        "data": [{"id": "ses_p1", "title": "Page 1"}],
                        "cursor": "cur_2",
                    },
                )
            return httpx.Response(
                200,
                json={"data": [{"id": "ses_p2", "title": "Page 2"}]},
            )
        return httpx.Response(404)

    probe_http = httpx.Client(transport=httpx.MockTransport(paginated_html_handler))
    sessions = probe_opencode_sessions("http://127.0.0.1:4096", client=probe_http)
    assert [s["id"] for s in sessions] == ["ses_p1", "ses_p2"]
    assert seen_reqs[0].endswith("/api/session")

    # Verify generate_via_opencode sends Model.Ref object {"providerID": ..., "id": ...}.
    sent_gen_bodies: list[dict[str, Any]] = []

    def gen_handler(request: httpx.Request) -> httpx.Response:
        sent_gen_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200, json={"data": {"text": '{"summary": "ok", "citations": [], "unknowns": []}'}}
        )

    async def check_gen() -> None:
        mock_gen = httpx.AsyncClient(transport=httpx.MockTransport(gen_handler))
        try:
            await generate_via_opencode(
                "http://127.0.0.1:4096",
                "hello",
                timeout=12.0,
                model="anthropic/claude-sonnet-4",
                client=mock_gen,
            )
        finally:
            await mock_gen.aclose()

    asyncio.run(check_gen())
    assert sent_gen_bodies[0]["model"] == {"providerID": "anthropic", "id": "claude-sonnet-4"}

    # S6: render_acp_prompt includes owner_approved_session_context when present!
    acp_pkg = {
        "manifest": {
            "goal": "Review spec.",
            "acceptance_criteria": [],
            "workspace": {"id": "w1", "title": "W", "goal": "G"},
            "checkpoint": {"id": "c1", "sequence": 1, "title": "C1", "summary": "S"},
            "decisions": [],
            "human_responses": [],
            "prior_results": [],
            "research_refs": [],
            "research_annotations": [],
            "constraints": ["authorized_shared_inputs_only"],
            "output_contract": ["summary", "citations", "unknowns"],
            "agent": {"id": "a1", "name": "ACP", "handle": "acp", "instructions": ""},
            "operation": {"kind": "acp_read"},
            "limits": {"context_max_chars": 48000},
        },
        "sources": [],
        "omitted": [],
        "skills": [],
        "owner_approved_session_context": {
            "context_sharing": "owner_approved_excerpt",
            "approval_id": "ap1",
            "approved_by": "u1",
            "excerpt": "Approved ACP context excerpt.",
        },
    }
    acp_prompt, _, _ = render_acp_prompt(acp_pkg, ["docs/spec.md"])
    assert "Approved ACP context excerpt." in acp_prompt
