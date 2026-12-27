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


def test_migration_0023_upgrade_downgrade_roundtrip(tmp_path: Any) -> None:
    db_path = tmp_path / "mig0023.db"
    db_url = f"sqlite:///{db_path}"
    database = Database(db_url)
    try:
        cfg = migration_config()
        with database.engine.connect() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0022")

        insp_22 = inspect(database.engine)
        assert "boundaries" not in {c["name"] for c in insp_22.get_columns("agents")}
        assert "context_sharing" not in {c["name"] for c in insp_22.get_columns("approvals")}
        assert "session_bridges" not in set(insp_22.get_table_names())

        # Upgrade to 0023.
        with database.engine.connect() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0023")
        insp_23 = inspect(database.engine)
        assert "boundaries" in {c["name"] for c in insp_23.get_columns("agents")}
        approval_cols = {c["name"] for c in insp_23.get_columns("approvals")}
        assert {"context_sharing", "approved_context_excerpt"}.issubset(approval_cols)
        assert "session_bridges" in set(insp_23.get_table_names())

        # Downgrade back to 0022.
        with database.engine.connect() as conn:
            cfg.attributes["connection"] = conn
            command.downgrade(cfg, "0022")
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
