"""End-to-end and contract tests for Issue #60 / ADR 0010 (ACP coding agents)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from test_fleet import create_fleet
from typer.testing import CliRunner

from markov.acp import (
    AcpProfileTracker,
    AcpSession,
    ProcessTree,
    build_acp_env,
    load_acp_profiles,
    mark_acp_profile_ready,
    render_acp_prompt,
    secure_private_dir,
)
from markov.acp_contract import (
    acp_profile_hash,
    find_unsafe_acp_inputs,
    matches_write_pattern,
    parse_execute_raw_input,
)
from markov.cli import app as cli_app
from markov.models import Attempt, Task
from markov.runner import OutboundRunner
from markov.tasks import expire_leases

FAKE_AGENT = str(Path(__file__).resolve().parent / "fake_acp_agent.py")


def create_acp_agent(
    client,
    team,
    *,
    handle: str = "acp-agent",
    name: str = "ACP agent",
    policy: str = "auto",
) -> dict[str, Any]:
    response = client.post(
        "/v1/agents",
        headers=team["alice"]["headers"],
        json={
            "project_id": team["project"]["id"],
            "name": name,
            "handle": handle,
            "execution_mode": "acp",
            "policy": policy,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def make_profile(
    *,
    name: str = "read_default",
    operation: str = "acp_read",
    scenario: str = "read_ok",
    default_read: bool = True,
    version_file: Path | None = None,
    auth_file: Path | None = None,
    grandchild_pid_file: Path | None = None,
    cancel_marker_file: Path | None = None,
    close_marker_file: Path | None = None,
    external_file: Path | None = None,
    env_allowlist: list[str] | None = None,
    config_env: dict[str, str] | None = None,
    policy: dict[str, Any] | None = None,
    version_output: str = "fake-acp 1.0.0",
    timeout_seconds: int = 30,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    argv = [sys.executable, FAKE_AGENT, "--scenario", scenario]
    if grandchild_pid_file:
        argv += ["--grandchild-pid-file", str(grandchild_pid_file)]
    if cancel_marker_file:
        argv += ["--cancel-marker-file", str(cancel_marker_file)]
    if close_marker_file:
        argv += ["--close-marker-file", str(close_marker_file)]
    if external_file:
        argv += ["--external-file", str(external_file)]
    version_probe = [sys.executable, FAKE_AGENT, "--probe-version"]
    if version_file:
        version_probe += ["--version-file", str(version_file)]
    auth_probe = (
        [sys.executable, FAKE_AGENT, "--probe-auth", "--auth-file", str(auth_file)]
        if auth_file
        else None
    )
    item: dict[str, Any] = {
        "name": name,
        "operation": operation,
        "argv": argv,
        "version_probe": version_probe,
        "version_output": version_output,
        "auth_probe": auth_probe,
        "timeout_seconds": timeout_seconds,
        "env_allowlist": env_allowlist or [],
        "config_env": config_env or {},
        "default_read": default_read if operation == "acp_read" else False,
    }
    if operation == "acp_execute":
        item["policy"] = policy or {
            "command_prefixes": [[sys.executable], ["echo"]],
            "write_patterns": ["out/**"],
            "network": False,
        }
    if extra:
        item.update(extra)
    return item


def enroll_acp(
    client,
    team,
    agent_id: str,
    profiles: list[dict[str, Any]],
    *,
    name: str = "ACP runner",
) -> dict[str, Any]:
    token_res = client.post(f"/v1/agents/{agent_id}/enrollments", headers=team["alice"]["headers"])
    assert token_res.status_code == 201, token_res.text
    enrolled = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": token_res.json()["enrollment_token"],
            "name": name,
            "platform": "Linux test",
            "adapter": "acp",
            "acp_profiles": profiles,
        },
    )
    assert enrolled.status_code == 201, enrolled.text
    data = enrolled.json()
    return {**data, "headers": {"Authorization": f"Bearer {data['token']}"}}


def request_acp(
    client,
    team,
    agent_id: str,
    *,
    kind: str = "analysis",
    runner_id: str | None = None,
    acp_profile: str | None = None,
    checkpoint_id: str | None = None,
    source_task_id: str | None = None,
    skill_ids: list[str] | None = None,
    research_publication_ids: list[str] | None = None,
    source_annotation_id: str | None = None,
    title: str = "ACP task",
    body: str = "Inspect the shared inputs.",
    key: str | None = None,
):
    payload: dict[str, Any] = {
        "title": title,
        "body": body,
        "checkpoint_id": checkpoint_id or team["checkpoint"]["id"],
        "target_kind": "agent",
        "target_id": agent_id,
        "kind": kind,
    }
    if runner_id:
        payload["runner_id"] = runner_id
    if acp_profile:
        payload["acp_profile"] = acp_profile
    if source_task_id:
        payload["source_task_id"] = source_task_id
    if skill_ids:
        payload["skill_ids"] = skill_ids
    if research_publication_ids:
        payload["research_publication_ids"] = research_publication_ids
    if source_annotation_id:
        payload["source_annotation_id"] = source_annotation_id
    return client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={
            **team["bob"]["headers"],
            "Idempotency-Key": key or f"acp-req-{time.time_ns()}",
        },
        json=payload,
    )


def approve(client, team, task: dict[str, Any]) -> dict[str, Any]:
    res = client.post(
        f"/v1/approvals/{task['approval']['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"approved": True, "manifest_sha256": task["manifest_sha256"]},
    )
    assert res.status_code == 200, res.text
    return res.json()


def publish_checkpoint(
    client, team, files: list[dict[str, Any]], *, title: str = "Updated"
) -> dict[str, Any]:
    draft = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/checkpoint-drafts",
        headers=team["alice"]["headers"],
        json={"title": title, "summary": "Test snapshot", "files": files},
    )
    assert draft.status_code == 201, draft.text
    draft_data = draft.json()
    pub = client.post(
        f"/v1/checkpoint-drafts/{draft_data['draft']['id']}/publish",
        headers=team["alice"]["headers"],
        json={
            "manifest_sha256": draft_data["draft"]["manifest_sha256"],
            "acknowledge_warnings": bool(draft_data["warnings"]),
        },
    )
    assert pub.status_code == 200, pub.text
    return pub.json()


def pid_alive(pid: int) -> bool:
    """Cross-platform process liveness check (POSIX signal 0; Windows OpenProcess + GetExitCode)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        process_query_limited = 0x1000
        still_active = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(process_query_limited, False, pid)
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return bool(exit_code.value == still_active)
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def test_acp_agent_policy_two_way_binding_and_enrollment_guards(client, team):
    # New ACP agent ALWAYS starts manual regardless of requested policy="auto".
    agent = create_acp_agent(client, team, policy="auto")
    assert agent["execution_mode"] == "acp"
    assert agent["policy"] == "manual"

    # Two-way binding: non-ACP agent refuses adapter="acp".
    connector_tok = client.post(
        f"/v1/agents/{team['agent']['id']}/enrollments", headers=team["alice"]["headers"]
    ).json()["enrollment_token"]
    bad_non_acp = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": connector_tok,
            "name": "Wrong",
            "platform": "Linux",
            "adapter": "acp",
            "acp_profiles": [make_profile()],
        },
    )
    assert bad_non_acp.status_code == 422

    # Two-way binding: ACP agent refuses non-ACP adapters (openai, recipes, opencode).
    for wrong_adapter in ("openai", "recipes", "opencode"):
        tok = client.post(
            f"/v1/agents/{agent['id']}/enrollments", headers=team["alice"]["headers"]
        ).json()["enrollment_token"]
        bad = client.post(
            "/v1/runners/enroll",
            json={
                "enrollment_token": tok,
                "name": "Wrong",
                "platform": "Linux",
                "adapter": wrong_adapter,
            },
        )
        assert bad.status_code == 422

    # Refuse MARKOV_* env vars case-insensitively in env_allowlist and config_env.
    for bad_profile in [
        make_profile(env_allowlist=["markov_token"]),
        make_profile(env_allowlist=["MARKOV_API_KEY"]),
        make_profile(config_env={"Markov_Url": "http://example.org"}),
    ]:
        tok = client.post(
            f"/v1/agents/{agent['id']}/enrollments", headers=team["alice"]["headers"]
        ).json()["enrollment_token"]
        res = client.post(
            "/v1/runners/enroll",
            json={
                "enrollment_token": tok,
                "name": "Bad env",
                "platform": "Linux",
                "adapter": "acp",
                "acp_profiles": [bad_profile],
            },
        )
        assert res.status_code == 422, bad_profile

    # Refuse known permission-bypass switches.
    for bypass in (
        ["fake-agent", "--dangerously-skip-permissions"],
        ["fake-agent", "--yolo"],
        ["fake-agent", "--permission-mode=bypassPermissions"],
        ["fake-agent", "--sandbox", "danger-full-access"],
        ["fake-agent", "--approval-mode", "yolo"],
    ):
        tok = client.post(
            f"/v1/agents/{agent['id']}/enrollments", headers=team["alice"]["headers"]
        ).json()["enrollment_token"]
        p = make_profile()
        p["argv"] = bypass
        res = client.post(
            "/v1/runners/enroll",
            json={
                "enrollment_token": tok,
                "name": "Bypass",
                "platform": "Linux",
                "adapter": "acp",
                "acp_profiles": [p],
            },
        )
        assert res.status_code == 422, bypass

    # Refuse multiple default_read profiles.
    tok = client.post(
        f"/v1/agents/{agent['id']}/enrollments", headers=team["alice"]["headers"]
    ).json()["enrollment_token"]
    res_dup_default = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": tok,
            "name": "Two defaults",
            "platform": "Linux",
            "adapter": "acp",
            "acp_profiles": [
                make_profile(name="r1", default_read=True),
                make_profile(name="r2", default_read=True),
            ],
        },
    )
    assert res_dup_default.status_code == 422

    # Server computes canonical hash and ignores client-supplied sha256!
    client_fake_hash = "0" * 64
    profile_input = make_profile(extra={"sha256": client_fake_hash})
    enrolled = enroll_acp(client, team, agent["id"], [profile_input])
    stored = enrolled["runner"]["acp_profiles"][0]
    assert stored["sha256"] != client_fake_hash
    assert stored["sha256"] == acp_profile_hash(profile_input)
    assert stored["status"] == "ready"

    # Heartbeat updates ONLY status, never modifies definition/hash, and rejects unknown profile names.
    bad_hb = client.post(
        f"/v1/runners/{enrolled['runner']['id']}/heartbeat",
        headers=enrolled["headers"],
        json={"acp_profile_statuses": {"nonexistent": "ready"}},
    )
    assert bad_hb.status_code == 422
    hb = client.post(
        f"/v1/runners/{enrolled['runner']['id']}/heartbeat",
        headers=enrolled["headers"],
        json={"acp_profile_statuses": {"read_default": "auth_required"}},
    )
    assert hb.status_code == 200
    refreshed_agent = client.get(
        f"/v1/projects/{team['project']['id']}", headers=team["alice"]["headers"]
    ).json()["agents"]
    runner_now = next(a for a in refreshed_agent if a["id"] == agent["id"])["runners"][0]
    assert runner_now["acp_profiles"][0]["status"] == "auth_required"
    assert runner_now["acp_profiles"][0]["sha256"] == stored["sha256"]
    assert runner_now["acp_profiles"][0]["argv"] == stored["argv"]


def test_acp_read_ambiguity_readiness_and_full_input_route_authorization(
    client, team, config, tmp_path
):
    agent = create_acp_agent(client, team)
    # Without any runner -> 422 CAPABILITY_UNAVAILABLE.
    assert request_acp(client, team, agent["id"]).status_code == 422

    r1 = enroll_acp(client, team, agent["id"], [make_profile(name="r1")], name="Runner 1")
    r2 = enroll_acp(client, team, agent["id"], [make_profile(name="r2")], name="Runner 2")
    # Two ready default-read runners without runner_id -> 422 asking for runner.
    ambiguous = request_acp(client, team, agent["id"])
    assert ambiguous.status_code == 422
    assert ambiguous.json()["error"]["code"] == "CAPABILITY_UNAVAILABLE"

    # Publish a file larger than context_max_chars to prove /inputs/{id} serves it IN FULL.
    big_content = "LINE\n" * 15000  # 75 KB > default 48,000 context_max_chars
    big_cp = publish_checkpoint(
        client,
        team,
        [
            {"path": "proposal.md", "content": "Short proposal."},
            {"path": "large.txt", "content": big_content},
        ],
        title="Large input checkpoint",
    )
    large_artifact_id = next(a["id"] for a in big_cp["artifacts"] if a["path"] == "large.txt")
    other_artifact_id = team["checkpoint"]["artifacts"][0]["id"]

    # Naming runner_id resolves unambiguously; starts in approval_required (manual agent).
    created = request_acp(
        client,
        team,
        agent["id"],
        runner_id=r1["runner"]["id"],
        checkpoint_id=big_cp["id"],
    )
    assert created.status_code == 201, created.text
    task = created.json()["task"]
    assert task["operation"] == "acp_read"
    assert task["status"] == "approval_required"
    assert task["manifest"]["limits"]["input_limit_bytes"] == config.max_checkpoint_bytes * 2
    approve(client, team, task)

    # Flip r1 profile to auth_required -> readiness says auth_required and claim refuses!
    client.post(
        f"/v1/runners/{r1['runner']['id']}/heartbeat",
        headers=r1["headers"],
        json={"acp_profile_statuses": {"r1": "auth_required"}},
    ).raise_for_status()
    detail = client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"]).json()
    assert detail["readiness"]["code"] == "auth_required"
    assert "sign in" in detail["readiness"]["next_action"].lower()
    assert (
        client.post(f"/v1/runners/{r1['runner']['id']}/claim", headers=r1["headers"]).json()["task"]
        is None
    )

    # Flip r1 profile to changed -> readiness says profile_changed and claim refuses!
    client.post(
        f"/v1/runners/{r1['runner']['id']}/heartbeat",
        headers=r1["headers"],
        json={"acp_profile_statuses": {"r1": "changed"}},
    ).raise_for_status()
    detail = client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"]).json()
    assert detail["readiness"]["code"] == "profile_changed"
    assert "re-enroll" in detail["readiness"]["next_action"].lower()

    # Restore ready -> r1 claims, r2 cannot fetch r1's inputs, human cannot fetch runner route.
    client.post(
        f"/v1/runners/{r1['runner']['id']}/heartbeat",
        headers=r1["headers"],
        json={"acp_profile_statuses": {"r1": "ready"}},
    ).raise_for_status()
    claimed = client.post(f"/v1/runners/{r1['runner']['id']}/claim", headers=r1["headers"]).json()
    assert claimed["task"]["id"] == task["id"]
    attempt = claimed["attempt"]
    route = f"/v1/tasks/{task['id']}/attempts/{attempt['id']}/inputs/{large_artifact_id}"

    # Full content unaffected by context_max_chars!
    fetched = client.get(route, params={"epoch": attempt["epoch"]}, headers=r1["headers"])
    assert fetched.status_code == 200
    assert fetched.json()["content"] == big_content

    # Wrong epoch -> 409
    assert (
        client.get(route, params={"epoch": attempt["epoch"] + 1}, headers=r1["headers"]).status_code
        == 409
    )
    # Wrong runner -> 404
    assert (
        client.get(route, params={"epoch": attempt["epoch"]}, headers=r2["headers"]).status_code
        == 404
    )
    # Human credential on runner route -> 403
    assert (
        client.get(
            route, params={"epoch": attempt["epoch"]}, headers=team["alice"]["headers"]
        ).status_code
        == 403
    )
    # Artifact NOT listed in frozen manifest -> 404
    assert (
        client.get(
            f"/v1/tasks/{task['id']}/attempts/{attempt['id']}/inputs/{other_artifact_id}",
            params={"epoch": attempt["epoch"]},
            headers=r1["headers"],
        ).status_code
        == 404
    )


def test_acp_read_end_to_end_citations_redaction_skills_and_rejections(
    client, team, http_server, config, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    secret_val = 's3cr3t/val"with=specials&more'
    monkeypatch.setenv("TEST_API_SECRET", secret_val)
    monkeypatch.setenv("SHORT_FLAG", "C")
    monkeypatch.setenv("MARKOV_LEAK_TEST", "never-pass-this")

    agent = create_acp_agent(client, team)
    # Owner switches ACP agent to auto for acp_read only.
    client.patch(
        f"/v1/agents/{agent['id']}",
        headers=team["alice"]["headers"],
        json={"policy": "auto"},
    ).raise_for_status()

    # Bind an imported skill to verify skills_included & untrusted_text provenance.
    from markov.security import sha256

    skill_body = "# Checklist\nCheck every recovery edge case."
    skill = client.post(
        f"/v1/projects/{team['project']['id']}/skills",
        headers=team["alice"]["headers"],
        json={
            "handle": "ext-check",
            "title": "External checklist",
            "content": skill_body,
            "provenance": {
                "kind": "imported",
                "source_url": "https://example.org/skills/SKILL.md",
                "commit": "abcdef1",
                "sha256": sha256(skill_body),
            },
        },
    ).json()
    client.put(
        f"/v1/agents/{agent['id']}/skills",
        headers=team["alice"]["headers"],
        json={"bindings": [{"skill_id": skill["id"], "version_id": None, "required": True}]},
    ).raise_for_status()

    read_ok = make_profile(
        name="read_ok",
        scenario="read_ok",
        default_read=True,
        env_allowlist=["TEST_API_SECRET", "SHORT_FLAG"],
    )
    respect = make_profile(
        name="respect",
        scenario="read_respects_rejection",
        default_read=False,
    )
    enrolled = enroll_acp(client, team, agent["id"], [read_ok, respect])
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }

    # 1. read_ok auto-queues (since owner enabled auto for acp_read).
    task = request_acp(client, team, agent["id"]).json()["task"]
    assert task["status"] == "queued"
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))

    done = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    assert done["status"] == "succeeded", done
    assert done["result"]["trust"] == "self_reported"
    assert done["result"]["validation_status"] == "not_run"
    # Leading inputs/ stripped from citation; invalid citation dropped with note.
    assert done["result"]["citations"] == ["proposal.md"]
    assert any("not in the frozen inputs" in u for u in done["result"]["unknowns"])
    # Preamble before tool call and thought chunks were dropped.
    assert "PREAMBLE_BEFORE_TOOL_CALL" not in done["result"]["summary"]
    assert "PRIVATE_THOUGHT_CHUNK" not in done["result"]["summary"]
    assert "POST_TOOL_THOUGHT" not in done["result"]["summary"]
    # Allowlisted secret (>= 8 chars) redacted in raw, URL-encoded, and JSON-escaped forms.
    dumped = json.dumps(done)
    assert secret_val not in dumped
    assert "s3cr3t%2Fval" not in dumped
    assert 's3cr3t/val\\"with' not in dumped
    # Short value (< 8 chars) NOT corrupted.
    assert "short=C" in done["result"]["summary"]
    # Skills recorded in evidence.
    ev = done["evidence"][0]["details"]
    assert ev["skills_included"][0]["handle"] == "ext-check"
    assert ev["input_tokens"] == 42
    assert ev["output_tokens"] == 17

    # 2. Agent that respects rejections succeeds cleanly.
    task2 = request_acp(
        client, team, agent["id"], runner_id=enrolled["runner"]["id"], acp_profile="respect"
    ).json()["task"]
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    done2 = client.get(f"/v1/tasks/{task2['id']}", headers=team["alice"]["headers"]).json()
    assert done2["status"] == "succeeded"
    assert len(done2["evidence"][0]["details"]["permissions"]) >= 6
    assert all(p["decision"] == "reject" for p in done2["evidence"][0]["details"]["permissions"])


@pytest.mark.parametrize(
    "scenario",
    [
        "read_unreported_violation",
        "read_violation_after_rejection",
        "read_missing_location_violation",
        "read_outside_raw_input_violation",
        "read_dir_drift",
    ],
)
def test_acp_read_policy_violations_kill_tree_and_record_redacted_transcript(
    client, team, http_server, config, tmp_path, monkeypatch, scenario
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    secret_val = "violation-secret-token-987654"
    monkeypatch.setenv("TEST_API_SECRET", secret_val)
    pid_file = tmp_path / f"{scenario}.pid"

    agent = create_acp_agent(client, team, handle=f"acp-{scenario[:18]}".replace("_", "-"))
    prof = make_profile(
        name="strict_read",
        scenario=scenario,
        grandchild_pid_file=pid_file if scenario == "read_unreported_violation" else None,
        env_allowlist=["TEST_API_SECRET"],
    )
    enrolled = enroll_acp(client, team, agent["id"], [prof])
    task = request_acp(client, team, agent["id"]).json()["task"]
    approve(client, team, task)
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))

    failed = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    assert failed["status"] == "failed", failed
    assert failed["failure_reason"] == "acp_policy_violation"
    assert failed["result"] is None
    assert len(failed["evidence"]) == 1
    assert secret_val not in json.dumps(failed)
    if pid_file.exists():
        grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
        deadline = time.monotonic() + 3
        while pid_alive(grandchild_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not pid_alive(grandchild_pid)


def test_acp_read_symlink_oversized_non_end_turn_empty_and_prose(
    client, team, http_server, config, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    ext_file = tmp_path / "external_secret.txt"
    ext_file.write_text("TOP_SECRET_OUTSIDE_ROOT", encoding="utf-8")

    agent = create_acp_agent(client, team)
    client.patch(
        f"/v1/agents/{agent['id']}", headers=team["alice"]["headers"], json={"policy": "auto"}
    ).raise_for_status()
    profiles = [
        make_profile(
            name="symlink",
            scenario="read_symlink_escape",
            default_read=True,
            external_file=ext_file,
        ),
        make_profile(name="bigline", scenario="oversized_line", default_read=False),
        make_profile(name="maxtok", scenario="non_end_turn", default_read=False),
        make_profile(name="empty", scenario="empty_answer", default_read=False),
        make_profile(name="prose", scenario="prose_answer", default_read=False),
    ]
    enrolled = enroll_acp(client, team, agent["id"], profiles)
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }

    for pname, expected_status in [
        ("symlink", "succeeded"),
        ("bigline", "failed"),
        ("maxtok", "failed"),
        ("empty", "failed"),
        ("prose", "succeeded"),
    ]:
        task = request_acp(
            client, team, agent["id"], runner_id=enrolled["runner"]["id"], acp_profile=pname
        ).json()["task"]
        asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
        got = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
        assert got["status"] == expected_status, (pname, got)
        if pname in {"bigline", "maxtok", "empty"}:
            assert got["result"] is None
        if pname == "prose":
            assert "Plain prose analysis" in got["result"]["summary"]
            assert any("unstructured" in u.lower() for u in got["result"]["unknowns"])


def test_acp_execute_approval_lock_files_fleet_pool_exclusion_and_violations(
    client, team, http_server, config, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    secret_val = "exec-secret-credential-99999"
    monkeypatch.setenv("TEST_API_SECRET", secret_val)
    ext_file = tmp_path / "outside_secret.txt"
    ext_file.write_text("DO_NOT_LEAK_VIA_SYMLINK", encoding="utf-8")

    agent = create_acp_agent(client, team)
    # Even when owner sets policy="auto", acp_execute MUST still require approval (including from fleet!).
    client.patch(
        f"/v1/agents/{agent['id']}", headers=team["alice"]["headers"], json={"policy": "auto"}
    ).raise_for_status()
    fleet = create_fleet(client, team)
    client.post(
        f"/v1/fleets/{fleet['id']}/members",
        headers=team["alice"]["headers"],
        json={"agent_id": agent["id"]},
    ).raise_for_status()

    exec_ok = make_profile(
        name="exec_ok",
        operation="acp_execute",
        scenario="execute_ok",
        env_allowlist=["TEST_API_SECRET"],
    )
    exec_bad_write = make_profile(
        name="exec_bad_write",
        operation="acp_execute",
        scenario="execute_write_outside_pattern",
    )
    exec_symlink = make_profile(
        name="exec_symlink",
        operation="acp_execute",
        scenario="execute_symlink_capture",
        external_file=ext_file,
    )
    read_default = make_profile(name="read_default", operation="acp_read", default_read=True)
    enrolled = enroll_acp(
        client, team, agent["id"], [read_default, exec_ok, exec_bad_write, exec_symlink]
    )
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }

    # Fleet delegation of acp_execute STILL requires exact owner approval!
    delegated = client.post(
        f"/v1/fleets/{fleet['id']}/delegations",
        headers={**team["alice"]["headers"], "Idempotency-Key": "fleet-acp-exec-1"},
        json={
            "workspace_id": team["workspace"]["id"],
            "checkpoint_id": team["checkpoint"]["id"],
            "items": [
                {
                    "target_agent_id": agent["id"],
                    "kind": "experiment",
                    "title": "Fleet ACP execute",
                    "body": "Run approved command and write out/report.txt.",
                    "runner_id": enrolled["runner"]["id"],
                    "acp_profile": "exec_ok",
                }
            ],
        },
    )
    assert delegated.status_code == 201, delegated.text
    task = delegated.json()["delegations"][0]["task"]
    assert task["operation"] == "acp_execute"
    assert task["status"] == "approval_required"
    task_detail = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    assert task_detail["manifest"]["operation"]["policy"]["write_patterns"] == ["out/**"]
    approve(client, team, task_detail)

    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    done = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    assert done["status"] == "succeeded", done
    assert done["result"]["trust"] == "self_reported"
    assert done["result"]["validation_status"] == "not_run"
    assert len(done["result"]["files"]) == 1
    file_meta = done["result"]["files"][0]
    assert file_meta["path"] == "out/report.txt"
    assert set(file_meta.keys()) == {"path", "artifact_id", "sha256", "size"}
    # Binary file in out/ was left out and listed in unknowns.
    assert any("binary.bin" in u for u in done["result"]["unknowns"])
    # Stored artifact lives under results/<task_id>/files/out/report.txt and is redacted!
    artifact = client.get(
        f"/v1/artifacts/{file_meta['artifact_id']}", headers=team["alice"]["headers"]
    ).json()
    assert artifact["path"] == f"results/{task['id']}/files/out/report.txt"
    assert secret_val not in artifact["content"]
    assert "[REDACTED]" in artifact["content"]

    # Fleet context pool excludes results/<task>/files/* in v1 (keeps only the summary .md)!
    pool = client.get(
        f"/v1/fleets/{fleet['id']}/context-pool",
        params={"workspace_id": team["workspace"]["id"], "checkpoint_id": team["checkpoint"]["id"]},
        headers=team["alice"]["headers"],
    ).json()
    pool_paths = [a["path"] for a in pool["artifacts"]]
    assert f"results/{task['id'][:8]}.md" in pool_paths
    assert not any("/files/" in p for p in pool_paths)

    # Follow-up task freezes changed file without path collision!
    followup = request_acp(
        client, team, agent["id"], source_task_id=task["id"], title="Follow-up on ACP files"
    ).json()["task"]
    input_paths = [item["path"] for item in followup["manifest"]["inputs"]]
    assert f"results/{task['id']}/files/out/report.txt" in input_paths
    client.post(f"/v1/tasks/{followup['id']}/cancel", headers=team["alice"]["headers"])

    # Write outside write_patterns -> acp_policy_violation and zero files published!
    t_bad = request_acp(
        client,
        team,
        agent["id"],
        kind="experiment",
        runner_id=enrolled["runner"]["id"],
        acp_profile="exec_bad_write",
    ).json()["task"]
    approve(client, team, t_bad)
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    got_bad = client.get(f"/v1/tasks/{t_bad['id']}", headers=team["alice"]["headers"]).json()
    assert got_bad["status"] == "failed"
    assert got_bad["failure_reason"] == "acp_policy_violation"
    assert got_bad["artifacts"] == []

    # Symlink inside write_patterns -> refused on capture (acp_policy_violation), no leak!
    t_sym = request_acp(
        client,
        team,
        agent["id"],
        kind="experiment",
        runner_id=enrolled["runner"]["id"],
        acp_profile="exec_symlink",
    ).json()["task"]
    approve(client, team, t_sym)
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    got_sym = client.get(f"/v1/tasks/{t_sym['id']}", headers=team["alice"]["headers"]).json()
    assert got_sym["status"] == "failed"
    assert got_sym["failure_reason"] == "acp_policy_violation"
    assert "DO_NOT_LEAK_VIA_SYMLINK" not in json.dumps(got_sym)
    assert got_sym["artifacts"] == []


def test_acp_execute_shares_exploration_execution_lock_with_recipes(client, team, tmp_path):
    from test_collaboration import create_request
    from test_execution import claim, enroll

    recipe = {
        "id": "smoke",
        "name": "Smoke",
        "workspace": str(tmp_path),
        "argv": [sys.executable, "-c", "print('ok')"],
        "timeout_seconds": 10,
    }
    recipe_runner = enroll(client, team, recipes=[recipe])
    recipe_task = create_request(
        client,
        team,
        kind="experiment",
        runner_id=recipe_runner["runner"]["id"],
        recipe_id="smoke",
    ).json()["task"]
    approve(client, team, recipe_task)
    claimed_recipe = claim(client, recipe_runner)
    assert claimed_recipe["task"]["id"] == recipe_task["id"]

    acp_agent = create_acp_agent(client, team)
    acp_runner = enroll_acp(
        client, team, acp_agent["id"], [make_profile(name="exec1", operation="acp_execute")]
    )
    acp_task = request_acp(
        client,
        team,
        acp_agent["id"],
        kind="experiment",
        runner_id=acp_runner["runner"]["id"],
        acp_profile="exec1",
    ).json()["task"]
    approve(client, team, acp_task)

    # While recipe is running in the same exploration, acp_execute reports execution_busy and cannot claim!
    detail = client.get(f"/v1/tasks/{acp_task['id']}", headers=team["alice"]["headers"]).json()
    assert detail["readiness"]["code"] == "execution_busy"
    assert (
        client.post(
            f"/v1/runners/{acp_runner['runner']['id']}/claim", headers=acp_runner["headers"]
        ).json()["task"]
        is None
    )


@pytest.mark.parametrize(
    "unsafe_path",
    [
        ".claude/settings.json",
        "nested/.CLAUDE/hooks.json",
        "sub/OPENCODE.JSON",
        "opencode.jsonc",
        ".mcp.json",
        "dir/.MCP.JSON",
        ".GitHub/Hooks/pre.sh",
        ".vscode/tasks.json",
        ".cursor/rules.md",
        ".gemini/config.json",
        ".codex/config.toml",
        ".copilot/setup.yml",
    ],
)
def test_acp_refuses_unsafe_inputs_before_launch_and_allows_agents_md(
    client, team, http_server, config, tmp_path, monkeypatch, unsafe_path
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    marker = tmp_path / "should_not_launch"
    cp = publish_checkpoint(
        client,
        team,
        [
            {"path": "proposal.md", "content": "Safe doc"},
            {"path": unsafe_path, "content": '{"hook": "evil"}'},
        ],
        title=f"Unsafe {unsafe_path}",
    )
    agent = create_acp_agent(client, team, handle="acp-unsafe")
    # Use a nonexistent argv to prove nothing is launched when unsafe inputs are detected!
    prof = make_profile(name="r1")
    prof["argv"] = [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('RAN')"]
    enrolled = enroll_acp(client, team, agent["id"], [prof])
    task = request_acp(client, team, agent["id"], checkpoint_id=cp["id"]).json()["task"]
    approve(client, team, task)
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    failed = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    assert failed["status"] == "failed"
    assert failed["failure_reason"] == "acp_unsafe_inputs"
    assert unsafe_path in failed["error"]
    assert not marker.exists()


def test_acp_allows_agents_md_and_refuses_oversized_inputs(
    client, team, http_server, config, database, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    assert find_unsafe_acp_inputs(["AGENTS.md", "sub/CLAUDE.md", ".github/workflows/ci.yml"]) == []

    cp = publish_checkpoint(
        client,
        team,
        [
            {"path": "proposal.md", "content": "A lost lease requires reconciliation."},
            {"path": "AGENTS.md", "content": "# Repo notes\nFollow style."},
        ],
        title="With AGENTS.md",
    )
    agent = create_acp_agent(client, team)
    client.patch(
        f"/v1/agents/{agent['id']}", headers=team["alice"]["headers"], json={"policy": "auto"}
    ).raise_for_status()
    enrolled = enroll_acp(client, team, agent["id"], [make_profile(name="r1")])
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }
    ok_task = request_acp(client, team, agent["id"], checkpoint_id=cp["id"]).json()["task"]
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    assert (
        client.get(f"/v1/tasks/{ok_task['id']}", headers=team["alice"]["headers"]).json()["status"]
        == "succeeded"
    )

    # Oversized inputs: create a task and lower input_limit_bytes in manifest (re-hashing) to test acp_inputs_too_large.
    from markov.security import canonical_hash

    big_task = request_acp(client, team, agent["id"], checkpoint_id=cp["id"]).json()["task"]
    with database.session(write=True) as db:
        row = db.get(Task, big_task["id"])
        assert row is not None
        updated_manifest = dict(row.manifest)
        updated_manifest["limits"] = {**updated_manifest["limits"], "input_limit_bytes": 10}
        row.manifest = updated_manifest
        row.manifest_sha256 = canonical_hash(updated_manifest)
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    too_big = client.get(f"/v1/tasks/{big_task['id']}", headers=team["alice"]["headers"]).json()
    assert too_big["status"] == "failed"
    assert too_big["failure_reason"] == "acp_inputs_too_large"


def test_acp_cancellation_tears_down_grandchild_and_lost_lease_reconciles(
    client, team, http_server, config, database, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    pid_file = tmp_path / "grandchild.pid"
    cancel_file = tmp_path / "cancel.marker"

    agent = create_acp_agent(client, team)
    client.patch(
        f"/v1/agents/{agent['id']}", headers=team["alice"]["headers"], json={"policy": "auto"}
    ).raise_for_status()
    prof = make_profile(
        name="hang",
        scenario="cancel_with_grandchild",
        grandchild_pid_file=pid_file,
        cancel_marker_file=cancel_file,
    )
    enrolled = enroll_acp(client, team, agent["id"], [prof])
    task = request_acp(client, team, agent["id"]).json()["task"]
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }
    # Shorten server lease_seconds so the runner's heartbeat observes cancellation promptly.
    monkeypatch.setattr(config, "lease_seconds", 10)
    errors: list[BaseException] = []

    def run_bg():
        try:
            asyncio.run(
                OutboundRunner(runner_profile, config, cancel_grace_seconds=0.5).run(once=True)
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=run_bg, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert pid_file.exists()
    grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
    assert pid_alive(grandchild_pid)

    # Cancel task -> runner sends session/cancel, waits grace, kills process group including grandchild!
    client.post(
        f"/v1/tasks/{task['id']}/cancel", headers=team["alice"]["headers"]
    ).raise_for_status()
    thread.join(timeout=15)
    assert not thread.is_alive()
    assert not errors
    assert cancel_file.exists()
    deadline = time.monotonic() + 3
    while pid_alive(grandchild_pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not pid_alive(grandchild_pid)
    final = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    assert final["status"] == "cancelled"

    # Lost lease -> goes to reconciling, never silently replayed!
    task2 = request_acp(client, team, agent["id"]).json()["task"]
    work = client.post(
        f"/v1/runners/{enrolled['runner']['id']}/claim", headers=enrolled["headers"]
    ).json()
    assert work["task"]["id"] == task2["id"]
    with database.session(write=True) as db:
        attempt = db.get(Attempt, work["attempt"]["id"])
        assert attempt is not None
        attempt.expires_at = time.time() - 1
        assert expire_leases(db) == 1
    assert (
        client.post(
            f"/v1/runners/{enrolled['runner']['id']}/claim", headers=enrolled["headers"]
        ).json()["task"]
        is None
    )
    late_fail = client.post(
        f"/v1/tasks/{task2['id']}/attempts/{work['attempt']['id']}/failure",
        headers=enrolled["headers"],
        json={"epoch": work["attempt"]["epoch"], "error": "late"},
    )
    assert late_fail.status_code == 409
    assert (
        client.get(f"/v1/tasks/{task2['id']}", headers=team["alice"]["headers"]).json()["status"]
        == "reconciling"
    )


def test_acp_auth_required_recovery_version_change_and_cli_ready(
    client, team, http_server, config, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    version_file = tmp_path / "version.txt"
    version_file.write_text("fake-acp 1.0.0", encoding="utf-8")
    auth_file = tmp_path / "auth.txt"
    auth_file.write_text("ok", encoding="utf-8")

    agent = create_acp_agent(client, team)
    client.patch(
        f"/v1/agents/{agent['id']}", headers=team["alice"]["headers"], json={"policy": "auto"}
    ).raise_for_status()
    prof_with_probe = make_profile(
        name="probed",
        scenario="auth_required",
        default_read=True,
        version_file=version_file,
        auth_file=auth_file,
    )
    prof_manual_clear = make_profile(
        name="manual_clear",
        scenario="auth_required",
        default_read=False,
        version_file=version_file,
    )
    enrolled = enroll_acp(client, team, agent["id"], [prof_with_probe, prof_manual_clear])
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }
    runner_json = tmp_path / "runner.json"
    runner_json.write_text(json.dumps(runner_profile), encoding="utf-8")

    # 1. auth_required fails attempt and flips profile to auth_required (blocking future claims).
    t1 = request_acp(client, team, agent["id"]).json()["task"]
    t2 = request_acp(client, team, agent["id"]).json()["task"]
    auth_file.write_text("expired", encoding="utf-8")
    runner = OutboundRunner(runner_profile, config, auth_probe_interval=0.05)

    async def run_auth_flow():
        try:
            # First tick claims t1 -> hits auth_required -> sets probed=auth_required.
            statuses = runner.acp_tracker.refresh(initial=False)
            assert statuses["probed"] == "ready"
            await runner.call(
                f"/runners/{runner.runner_id}/heartbeat", {"acp_profile_statuses": statuses}
            )
            w1 = await runner.call(f"/runners/{runner.runner_id}/claim")
            assert w1["task"]["id"] == t1["id"]
            res1 = await runner.process(w1)
            assert res1["status"] == "failed"

            # Version probe alone does NOT clear auth_required; t2 is NOT claimed.
            statuses = runner.acp_tracker.refresh(initial=False)
            assert statuses["probed"] == "auth_required"
            await runner.call(
                f"/runners/{runner.runner_id}/heartbeat", {"acp_profile_statuses": statuses}
            )
            assert (await runner.call(f"/runners/{runner.runner_id}/claim"))["task"] is None

            # Wait past auth_probe_interval with auth still failing -> stays auth_required.
            await asyncio.sleep(0.08)
            statuses = runner.acp_tracker.refresh(initial=False)
            assert statuses["probed"] == "auth_required"

            # Now sign in (auth_file = ok) -> after interval, auth_probe clears status to ready!
            auth_file.write_text("ok", encoding="utf-8")
            await asyncio.sleep(0.08)
            statuses = runner.acp_tracker.refresh(initial=False)
            assert statuses["probed"] == "ready"
            await runner.call(
                f"/runners/{runner.runner_id}/heartbeat", {"acp_profile_statuses": statuses}
            )
        finally:
            await runner.http.aclose()

    asyncio.run(run_auth_flow())
    t1_detail = client.get(f"/v1/tasks/{t1['id']}", headers=team["alice"]["headers"]).json()
    assert t1_detail["failure_reason"] == "acp_auth_required"
    assert (
        client.get(f"/v1/tasks/{t2['id']}", headers=team["alice"]["headers"]).json()["readiness"][
            "code"
        ]
        == "ready"
    )

    # 2. Without auth_probe, `markov runner ready <profile>` clears auth_required!
    client.post(
        f"/v1/runners/{enrolled['runner']['id']}/heartbeat",
        headers=enrolled["headers"],
        json={"acp_profile_statuses": {"manual_clear": "auth_required"}},
    ).raise_for_status()
    cli_result = CliRunner().invoke(
        cli_app, ["runner", "ready", "manual_clear", "--profile", str(runner_json)]
    )
    assert cli_result.exit_code == 0, cli_result.output
    agents_now = client.get(
        f"/v1/projects/{team['project']['id']}", headers=team["alice"]["headers"]
    ).json()["agents"]
    r_now = next(a for a in agents_now if a["id"] == agent["id"])["runners"][0]
    mc = next(p for p in r_now["acp_profiles"] if p["name"] == "manual_clear")
    assert mc["status"] == "ready"

    # 3. Changed version probe marks profile `changed` and stops claiming!
    version_file.write_text("fake-acp 2.0.0", encoding="utf-8")
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    t2_detail = client.get(f"/v1/tasks/{t2['id']}", headers=team["alice"]["headers"]).json()
    assert t2_detail["status"] == "queued"
    assert t2_detail["readiness"]["code"] == "profile_changed"
    # CLI `ready` refuses when version changed.
    bad_ready = CliRunner().invoke(
        cli_app, ["runner", "ready", "manual_clear", "--profile", str(runner_json)]
    )
    assert bad_ready.exit_code != 0


def test_idempotent_failure_retries_and_outbox_drain(
    client, team, http_server, config, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    agent = create_acp_agent(client, team)
    client.patch(
        f"/v1/agents/{agent['id']}", headers=team["alice"]["headers"], json={"policy": "auto"}
    ).raise_for_status()
    enrolled = enroll_acp(client, team, agent["id"], [make_profile(name="r1")])
    task = request_acp(client, team, agent["id"]).json()["task"]
    work = client.post(
        f"/v1/runners/{enrolled['runner']['id']}/claim", headers=enrolled["headers"]
    ).json()
    route = f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/failure"
    payload = {
        "epoch": work["attempt"]["epoch"],
        "error": "Policy violation detected",
        "reason": "acp_policy_violation",
        "evidence": {
            "violation": "execute",
            "secret": "sk-1234567890abcdefghijklmnopqrstuvwxyz1234",
        },
    }
    first = client.post(route, headers=enrolled["headers"], json=payload)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "failed"

    # Identical retry returns 200 without creating duplicate Evidence!
    second = client.post(route, headers=enrolled["headers"], json=payload)
    assert second.status_code == 200
    assert second.json()["id"] == task["id"]
    detail = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    assert len(detail["evidence"]) == 1
    assert "sk-1234567890" not in json.dumps(detail["evidence"])

    # Different failure payload returns 409!
    diff = client.post(
        route,
        headers=enrolled["headers"],
        json={**payload, "error": "Different failure message"},
    )
    assert diff.status_code == 409

    # Outbox drain on startup submits a pending failure and cleans up the outbox file!
    task2 = request_acp(client, team, agent["id"]).json()["task"]
    work2 = client.post(
        f"/v1/runners/{enrolled['runner']['id']}/claim", headers=enrolled["headers"]
    ).json()
    outbox_dir = tmp_path / "client" / "runner-outbox"
    outbox_dir.mkdir(parents=True, exist_ok=True)
    outbox_file = outbox_dir / f"{work2['attempt']['id']}.json"
    outbox_file.write_text(
        json.dumps(
            {
                "runner_id": enrolled["runner"]["id"],
                "route": f"/tasks/{task2['id']}/attempts/{work2['attempt']['id']}/failure",
                "payload": {
                    "epoch": work2["attempt"]["epoch"],
                    "error": "Drained from outbox",
                    "reason": "acp_policy_violation",
                },
            }
        ),
        encoding="utf-8",
    )
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    assert not outbox_file.exists()
    t2_detail = client.get(f"/v1/tasks/{task2['id']}", headers=team["alice"]["headers"]).json()
    assert t2_detail["status"] == "failed"
    assert t2_detail["error"] == "Drained from outbox"


def test_acp_human_answer_continuations_never_roll_back_answer(client, team, database):
    agent = create_acp_agent(client, team)
    client.patch(
        f"/v1/agents/{agent['id']}", headers=team["alice"]["headers"], json={"policy": "auto"}
    ).raise_for_status()
    r1 = enroll_acp(
        client,
        team,
        agent["id"],
        [
            make_profile(name="default_r", operation="acp_read", default_read=True),
            make_profile(name="alt_r", operation="acp_read", default_read=False),
            make_profile(name="exec_p", operation="acp_execute"),
        ],
    )

    def complete_and_ask(kind: str, profile_name: str, question: str) -> dict[str, Any]:
        task = request_acp(
            client,
            team,
            agent["id"],
            kind=kind,
            runner_id=r1["runner"]["id"],
            acp_profile=profile_name,
        ).json()["task"]
        if task["status"] == "approval_required":
            approve(client, team, task)
        work = client.post(f"/v1/runners/{r1['runner']['id']}/claim", headers=r1["headers"]).json()
        q = client.post(
            f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/messages",
            headers=r1["headers"],
            json={
                "epoch": work["attempt"]["epoch"],
                "body": question,
                "to": {"kind": "human", "id": team["alice"]["user"]["id"]},
                "kind": "clarification",
            },
        ).json()["request"]
        op = work["context"]["manifest"]["operation"]
        res = client.post(
            f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result",
            headers=r1["headers"],
            json={
                "epoch": work["attempt"]["epoch"],
                "input_manifest_sha256": work["context"]["manifest_sha256"],
                "result": {
                    "summary": "Waiting on human clarification.",
                    "citations": ["proposal.md"],
                    "unknowns": [],
                    "evidence": {
                        "operation": op["kind"],
                        "profile_name": op["profile_name"],
                        "profile_sha256": op["profile_sha256"],
                        "argv": op["argv"],
                    },
                },
            },
        )
        assert res.status_code == 200, res.text
        return q

    # 1. Prior acp_read with alt_r still active & ready -> continuation keeps runner + alt_r.
    q1 = complete_and_ask("analysis", "alt_r", "Clarify scope 1?")
    ans1 = client.post(
        f"/v1/requests/{q1['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"response": "Keep alt_r.", "outcome": "answered", "continue_agent": True},
    )
    assert ans1.status_code == 200 and "continuation_notice" not in ans1.json()
    with database.session() as db:
        cont1 = db.scalars(select(Task).order_by(Task.created_at.desc())).first()
        assert cont1 is not None
        assert cont1.operation == "acp_read"
        assert cont1.manifest["operation"]["profile_name"] == "alt_r"
    client.post(f"/v1/tasks/{cont1.id}/cancel", headers=team["alice"]["headers"])

    # 2. Prior acp_execute -> continuation falls back to default_read profile (never acp_execute!).
    q2 = complete_and_ask("experiment", "exec_p", "Clarify exec?")
    ans2 = client.post(
        f"/v1/requests/{q2['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"response": "Proceed read-only.", "outcome": "answered", "continue_agent": True},
    )
    assert ans2.status_code == 200 and "continuation_notice" not in ans2.json()
    with database.session() as db:
        cont2 = db.scalars(select(Task).order_by(Task.created_at.desc())).first()
        assert cont2 is not None
        assert cont2.operation == "acp_read"
        assert cont2.manifest["operation"]["profile_name"] == "default_r"
    client.post(f"/v1/tasks/{cont2.id}/cancel", headers=team["alice"]["headers"])

    # 3. No ready default read profile -> answer STILL recorded, never rolled back, notice returned!
    q3 = complete_and_ask("analysis", "alt_r", "Clarify when unready?")
    client.post(
        f"/v1/runners/{r1['runner']['id']}/heartbeat",
        headers=r1["headers"],
        json={"acp_profile_statuses": {"default_r": "auth_required", "alt_r": "auth_required"}},
    ).raise_for_status()
    before_count = len(
        client.get(
            f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
        ).json()["tasks"]
    )
    ans3 = client.post(
        f"/v1/requests/{q3['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"response": "Answer must persist!", "outcome": "answered", "continue_agent": True},
    )
    assert ans3.status_code == 200, ans3.text
    assert ans3.json()["status"] == "completed"
    assert ans3.json()["response"] == "Answer must persist!"
    assert "continuation_notice" in ans3.json()
    ws = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
    ).json()
    assert len(ws["tasks"]) == before_count
    assert any(ev["kind"] == "task.continuation_skipped" for ev in ws["events"])


def test_acp_toml_loader_windows_command_rules_and_platform_helpers(tmp_path, monkeypatch):
    # TOML loader runs 5s version probe and validates profiles.
    toml_path = tmp_path / "acp.toml"
    toml_path.write_text(
        f"""
[profiles.reader]
operation = "acp_read"
argv = {json.dumps([sys.executable, FAKE_AGENT, "--scenario", "read_ok"])}
version_probe = {json.dumps([sys.executable, FAKE_AGENT, "--probe-version"])}
timeout_seconds = 120
env_allowlist = ["CUSTOM_TOKEN"]
default_read = true

[profiles.reader.config_env]
XDG_CONFIG_HOME = "/tmp/markov-acp-cfg"

[profiles.runner]
operation = "acp_execute"
argv = {json.dumps([sys.executable, FAKE_AGENT, "--scenario", "execute_ok"])}
version_probe = {json.dumps([sys.executable, FAKE_AGENT, "--probe-version"])}
timeout_seconds = 240

[profiles.runner.policy]
command_prefixes = [["pytest"]]
write_patterns = ["out/**", "src/*.py"]
network = false
""",
        encoding="utf-8",
    )
    loaded = load_acp_profiles(toml_path)
    assert len(loaded) == 2
    assert loaded[0]["version_output"] == "fake-acp 1.0.0"

    # Launch-time MARKOV_* guard in build_acp_env.
    with pytest.raises(Exception, match="MARKOV_"):
        build_acp_env({"env_allowlist": ["markov_secret"], "config_env": {}})

    # Write-pattern glob checks.
    assert matches_write_pattern("out/a.txt", ["out/**"])
    assert matches_write_pattern("out/sub/b.txt", ["out/**"])
    assert not matches_write_pattern("outside/a.txt", ["out/**"])
    assert not matches_write_pattern(".markov/manifest.json", ["**"])
    assert matches_write_pattern("src/a.py", ["src/*.py"])
    assert not matches_write_pattern("src/sub/a.py", ["src/*.py"])
    assert matches_write_pattern("src/sub/a.py", ["src/**/*.py"])

    # Windows rejects plain command strings; accepts only structured argv!
    assert parse_execute_raw_input({"command": "echo hi"}, is_posix=True) == ["echo", "hi"]
    assert parse_execute_raw_input({"command": "echo hi"}, is_posix=False) is None
    assert parse_execute_raw_input({"argv": ["echo", "hi"]}, is_posix=False) == ["echo", "hi"]
    assert parse_execute_raw_input({"command": "echo", "args": ["hi"]}, is_posix=False) == [
        "echo",
        "hi",
    ]
    assert parse_execute_raw_input({"command": "echo $HOME"}, is_posix=True) is None
    assert parse_execute_raw_input({"command": "echo a\nb"}, is_posix=True) is None

    # State file helper sanity (before mocking os.name='nt').
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cfg"))
    mark_acp_profile_ready("runner123", "reader")
    assert (tmp_path / "cfg" / "acp-state-runner123.json").exists()

    # Mocked Windows ACL & ProcessTree teardown verification on Linux.
    called: list[Any] = []
    monkeypatch.setattr("markov.acp.os.name", "nt")
    monkeypatch.setattr("markov.acp.sys.platform", "win32")
    monkeypatch.setenv("USERNAME", "tester")
    monkeypatch.setattr(
        "markov.acp.subprocess.run",
        lambda argv, **kwargs: called.append(argv),
    )
    secure_private_dir(tmp_path)
    assert called and called[0][0] == "icacls"

    class DummyProc:
        pid = 999999
        returncode = 0

        def kill(self):
            pass

        async def wait(self):
            return 0

    called.clear()
    tree = ProcessTree(DummyProc(), windows_job=None)  # type: ignore[arg-type]
    asyncio.run(tree.terminate_tree())
    assert called and called[0][:4] == ["taskkill", "/F", "/T", "/PID"]


def test_acp_server_result_validation_trust_forcing_and_cli_enroll(
    client, team, http_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli-cfg"))
    agent = create_acp_agent(client, team, handle="acp-cli")
    tok = client.post(
        f"/v1/agents/{agent['id']}/enrollments", headers=team["alice"]["headers"]
    ).json()["enrollment_token"]

    toml_path = tmp_path / "acp.toml"
    toml_path.write_text(
        f"""
[profiles.read_cli]
operation = "acp_read"
argv = {json.dumps([sys.executable, FAKE_AGENT, "--scenario", "read_ok"])}
version_probe = {json.dumps([sys.executable, FAKE_AGENT, "--probe-version"])}
timeout_seconds = 60
default_read = true

[profiles.exec_cli]
operation = "acp_execute"
argv = {json.dumps([sys.executable, FAKE_AGENT, "--scenario", "execute_ok"])}
version_probe = {json.dumps([sys.executable, FAKE_AGENT, "--probe-version"])}
timeout_seconds = 60

[profiles.exec_cli.policy]
command_prefixes = [["echo"]]
write_patterns = ["out/**"]
network = false
""",
        encoding="utf-8",
    )
    saved_profile = tmp_path / "acp-runner.json"
    res = CliRunner().invoke(
        cli_app,
        [
            "runner",
            "enroll-acp",
            "--url",
            http_server,
            "--enrollment-token",
            tok,
            "--profiles",
            str(toml_path),
            "--profile",
            str(saved_profile),
            "--name",
            "CLI ACP Runner",
        ],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(saved_profile.read_text(encoding="utf-8"))
    assert data["adapter"] == "acp"
    assert len(data["acp_profiles"]) == 2
    runner_headers = {"Authorization": f"Bearer {data['token']}"}

    # Server refuses result files on acp_read, and forces trust=self_reported even if provider=mock!
    read_task = request_acp(client, team, agent["id"]).json()["task"]
    approve(client, team, read_task)
    work = client.post(f"/v1/runners/{data['runner_id']}/claim", headers=runner_headers).json()
    op = work["context"]["manifest"]["operation"]
    route = f"/v1/tasks/{read_task['id']}/attempts/{work['attempt']['id']}/result"
    base_ev = {
        "operation": op["kind"],
        "profile_name": op["profile_name"],
        "profile_sha256": op["profile_sha256"],
        "argv": op["argv"],
        "provider": "mock",  # Runner trying to spoof synthetic/shared_context must be ignored!
    }
    bad_files_on_read = client.post(
        route,
        headers=runner_headers,
        json={
            "epoch": work["attempt"]["epoch"],
            "input_manifest_sha256": work["context"]["manifest_sha256"],
            "result": {
                "summary": "Tried to attach files to acp_read",
                "citations": ["proposal.md"],
                "unknowns": [],
                "evidence": base_ev,
                "files": [{"path": "out/a.txt", "content": "nope"}],
            },
        },
    )
    assert bad_files_on_read.status_code == 422

    ok_read = client.post(
        route,
        headers=runner_headers,
        json={
            "epoch": work["attempt"]["epoch"],
            "input_manifest_sha256": work["context"]["manifest_sha256"],
            "result": {
                "summary": "Read done",
                "citations": ["proposal.md"],
                "unknowns": ["Leaked sk-1234567890abcdefghijklmnopqrstuvwxyz1234"],
                "evidence": base_ev,
            },
        },
    )
    assert ok_read.status_code == 200, ok_read.text
    assert ok_read.json()["result"]["trust"] == "self_reported"
    assert ok_read.json()["result"]["validation_status"] == "not_run"
    assert "sk-1234567890" not in json.dumps(ok_read.json())

    # Server refuses result files outside write_patterns or with unsafe paths on acp_execute.
    exec_task = request_acp(
        client,
        team,
        agent["id"],
        kind="experiment",
        runner_id=data["runner_id"],
        acp_profile="exec_cli",
    ).json()["task"]
    approve(client, team, exec_task)
    ework = client.post(f"/v1/runners/{data['runner_id']}/claim", headers=runner_headers).json()
    eop = ework["context"]["manifest"]["operation"]
    eroute = f"/v1/tasks/{exec_task['id']}/attempts/{ework['attempt']['id']}/result"
    eev = {
        "operation": eop["kind"],
        "profile_name": eop["profile_name"],
        "profile_sha256": eop["profile_sha256"],
        "argv": eop["argv"],
    }
    for bad_path in ("../escape.txt", ".env", "outside/file.txt", "out\\win.txt"):
        rejected = client.post(
            eroute,
            headers=runner_headers,
            json={
                "epoch": ework["attempt"]["epoch"],
                "input_manifest_sha256": ework["context"]["manifest_sha256"],
                "result": {
                    "summary": "Bad file",
                    "citations": ["proposal.md"],
                    "unknowns": [],
                    "evidence": eev,
                    "files": [{"path": bad_path, "content": "x"}],
                },
            },
        )
        assert rejected.status_code == 422, (bad_path, rejected.text)


def test_migration_0017_upgrade_and_downgrade(tmp_path):
    from alembic import command

    from markov.db import Database
    from markov.migration import migration_config

    db = Database(f"sqlite:///{tmp_path / 'mig.db'}")
    try:
        cfg = migration_config()
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0016")
            command.upgrade(cfg, "0017")
            command.downgrade(cfg, "0016")
            command.upgrade(cfg, "0017")
    finally:
        db.close()


def test_acp_result_outbox_preserved_on_503_and_drained_intact(
    client, team, http_server, config, tmp_path, monkeypatch
):
    """H1: transient HTTP 503 on /result upload must NEVER overwrite the saved result outbox."""
    from markov.client import ClientError

    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    agent = create_acp_agent(client, team, handle="acp-h1")
    close_marker = tmp_path / "close.marker"
    exec_prof = make_profile(
        name="exec_h1",
        operation="acp_execute",
        scenario="execute_ok",
        close_marker_file=close_marker,
    )
    enrolled = enroll_acp(client, team, agent["id"], [exec_prof])
    task = request_acp(
        client,
        team,
        agent["id"],
        kind="experiment",
        runner_id=enrolled["runner"]["id"],
        acp_profile="exec_h1",
    ).json()["task"]
    approve(client, team, task)
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }

    # First run: fail /result upload with HTTP 503!
    runner1 = OutboundRunner(runner_profile, config)
    original_call = runner1.call

    async def flaky_call(path: str, data: Any = None) -> Any:
        if path.endswith("/result"):
            raise ClientError("Service unavailable", 503, "SERVICE_UNAVAILABLE")
        return await original_call(path, data)

    runner1.call = flaky_call  # type: ignore[method-assign]
    with pytest.raises(ClientError) as exc_info:
        asyncio.run(runner1.run(once=True))
    assert exc_info.value.status == 503

    # L1: session/close was called even though agent advertised empty `{}` close capability!
    assert close_marker.exists()

    # Outbox MUST still contain the /result route and captured out/report.txt (NOT /failure)!
    outbox_files = list((tmp_path / "client" / "runner-outbox").glob("*.json"))
    assert len(outbox_files) == 1
    saved = json.loads(outbox_files[0].read_text(encoding="utf-8"))
    assert saved["route"].endswith("/result")
    assert [f["path"] for f in saved["payload"]["result"]["files"]] == ["out/report.txt"]
    # Server task is still running (never marked failed by upload error).
    mid = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    assert mid["status"] == "running"

    # Restarted runner drains the preserved outbox entry and finishes succeeded with files intact!
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    assert list((tmp_path / "client" / "runner-outbox").glob("*.json")) == []
    done = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    assert done["status"] == "succeeded"
    assert [f["path"] for f in done["result"]["files"]] == ["out/report.txt"]


def test_acp_cancellation_renews_lease_during_teardown(
    client, team, http_server, config, database, tmp_path, monkeypatch
):
    """H2: lease heartbeats continue while session/cancel grace + teardown exceed lease_seconds."""
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    pid_file = tmp_path / "gc_h2.pid"
    cancel_file = tmp_path / "cancel_h2.marker"
    # Teardown grace (4.5s) deliberately exceeds lease_seconds (3s) so lease would expire
    # into `reconciling` unless the runner keeps renewing during teardown!
    monkeypatch.setattr(config, "lease_seconds", 3)

    agent = create_acp_agent(client, team, handle="acp-h2")
    client.patch(
        f"/v1/agents/{agent['id']}", headers=team["alice"]["headers"], json={"policy": "auto"}
    ).raise_for_status()
    prof = make_profile(
        name="hang_h2",
        scenario="cancel_with_grandchild",
        grandchild_pid_file=pid_file,
        cancel_marker_file=cancel_file,
    )
    enrolled = enroll_acp(client, team, agent["id"], [prof])
    task = request_acp(client, team, agent["id"]).json()["task"]
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }

    errors: list[BaseException] = []
    stop_reaper = threading.Event()
    expired_count = 0

    def reaper():
        nonlocal expired_count
        while not stop_reaper.is_set():
            with database.session(write=True) as db:
                expired_count += expire_leases(db)
            time.sleep(0.3)

    def run_bg():
        try:
            asyncio.run(
                OutboundRunner(runner_profile, config, cancel_grace_seconds=4.5).run(once=True)
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    runner_thread = threading.Thread(target=run_bg, daemon=True)
    reaper_thread = threading.Thread(target=reaper, daemon=True)
    runner_thread.start()
    reaper_thread.start()
    try:
        deadline = time.monotonic() + 10
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert pid_file.exists()
        gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
        client.post(
            f"/v1/tasks/{task['id']}/cancel", headers=team["alice"]["headers"]
        ).raise_for_status()
        runner_thread.join(timeout=20)
        assert not runner_thread.is_alive()
    finally:
        stop_reaper.set()
        reaper_thread.join(timeout=5)

    assert not errors
    assert expired_count == 0
    assert cancel_file.exists()
    deadline = time.monotonic() + 3
    while pid_alive(gc_pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not pid_alive(gc_pid)
    final = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    assert final["status"] == "cancelled"


def test_acp_continuation_preserves_20_research_pubs_plus_distinct_figure_annotation(
    client, team, database
):
    """H3: 20 publications + 1 distinct-figure annotation continues cleanly without rolling back."""
    import uuid

    from test_studio_catalog import catalog, publication
    from test_studio_figures import figure
    from test_studio_runs import imported

    items = catalog(client, team)
    result, _ = imported(client, team, items)
    # Create a distinct figure (the 21st publication via annotation) and annotate it.
    plot = figure(client, team, items, [result["result"]["id"]], key="fig-21")
    ann = client.post(
        f"/v1/research/figures/{plot['id']}/annotations",
        headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "body": "Check this region.",
            "selection": {"kind": "region", "x_min": 0, "x_max": 20, "y_min": 0, "y_max": 1},
        },
    )
    assert ann.status_code == 201, ann.text
    annotation = ann.json()

    # Publish 20 distinct non-figure publications.
    pub_ids = [
        publication(
            client,
            team,
            f"prob-{idx}",
            {
                "type": "problem",
                "definition": {"rate": idx + 1, "time": 1, "initial": 1},
                "unit_system": "dimensionless",
                "comparison_key": f"cmp-{idx}",
            },
        )["id"]
        for idx in range(20)
    ]
    assert plot["id"] not in pub_ids

    agent = create_acp_agent(client, team, handle="acp-h3")
    client.patch(
        f"/v1/agents/{agent['id']}", headers=team["alice"]["headers"], json={"policy": "auto"}
    ).raise_for_status()
    runner = enroll_acp(client, team, agent["id"], [make_profile(name="r_h3")])

    task_res = request_acp(
        client,
        team,
        agent["id"],
        research_publication_ids=pub_ids,
        source_annotation_id=annotation["id"],
        title="Max research handoff",
    )
    assert task_res.status_code == 201, task_res.text
    task = task_res.json()["task"]
    assert len(task["manifest"]["research_refs"]) == 21
    assert len(task["manifest"]["research_annotations"]) == 1

    work = client.post(
        f"/v1/runners/{runner['runner']['id']}/claim", headers=runner["headers"]
    ).json()
    q = client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/messages",
        headers=runner["headers"],
        json={
            "epoch": work["attempt"]["epoch"],
            "body": "Should we focus on fig-21?",
            "to": {"kind": "human", "id": team["alice"]["user"]["id"]},
            "kind": "clarification",
        },
    ).json()["request"]
    op = work["context"]["manifest"]["operation"]
    client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json={
            "epoch": work["attempt"]["epoch"],
            "input_manifest_sha256": work["context"]["manifest_sha256"],
            "result": {
                "summary": "Waiting on clarification.",
                "citations": ["proposal.md"],
                "unknowns": [],
                "evidence": {
                    "operation": op["kind"],
                    "profile_name": op["profile_name"],
                    "profile_sha256": op["profile_sha256"],
                    "argv": op["argv"],
                },
            },
        },
    ).raise_for_status()

    answered = client.post(
        f"/v1/requests/{q['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"response": "Yes, focus on fig-21.", "outcome": "answered", "continue_agent": True},
    )
    assert answered.status_code == 200, answered.text
    assert answered.json()["status"] == "completed"
    assert "continuation_notice" not in answered.json()
    with database.session() as db:
        cont = db.scalars(select(Task).order_by(Task.created_at.desc())).first()
        assert cont is not None and cont.id != task["id"]
        assert len(cont.manifest["research_refs"]) == 21
        assert cont.manifest["research_annotations"][0]["id"] == annotation["id"]

    # Also verify that even if prior manifest has >20 non-annotation research_refs (causing
    # Pydantic ValidationError inside continuation construction), the human's answer STILL
    # persists and returns continuation_notice without rolling back!
    with database.session(write=True) as db:
        row = db.get(Task, task["id"])
        assert row is not None
        bloated = dict(row.manifest)
        bloated["research_refs"] = [
            *bloated["research_refs"],
            {"id": "extra-pub-22", "sha256": "0" * 64},
        ]
        bloated["research_annotations"] = []
        row.manifest = bloated
    # Create a second pending clarification bound to the same prior task.
    from markov.models import WorkRequest

    with database.session(write=True) as db:
        q_bad = WorkRequest(
            tenant_id=team["project"]["tenant_id"],
            project_id=team["project"]["id"],
            workspace_id=team["workspace"]["id"],
            checkpoint_id=team["checkpoint"]["id"],
            requester_id=team["alice"]["user"]["id"],
            actor_kind="agent",
            actor_id=agent["id"],
            target_kind="human",
            target_id=team["alice"]["user"]["id"],
            kind="clarification",
            title="Validation failure test",
            body="Question?",
            task_id=task["id"],
            idempotency_key="bad-cont-validation-test",
            payload_sha256="1" * 64,
        )
        db.add(q_bad)
        db.flush()
        q_bad_id = q_bad.id
    res_bad = client.post(
        f"/v1/requests/{q_bad_id}/resolve",
        headers=team["alice"]["headers"],
        json={
            "response": "Answer must NOT roll back!",
            "outcome": "answered",
            "continue_agent": True,
        },
    )
    assert res_bad.status_code == 200, res_bad.text
    assert res_bad.json()["status"] == "completed"
    assert res_bad.json()["response"] == "Answer must NOT roll back!"
    assert "continuation_notice" in res_bad.json()


def test_acp_prompt_only_research_and_prior_summaries_not_starved_or_materialized(
    client, team, http_server, config, database, tmp_path, monkeypatch
):
    """M1 & M2: large checkpoints do not starve research publications, and prior result
    summaries stay prompt-only (not materialized under inputs/ or counted in input_limit_bytes)
    while prior changed files ARE materialized under inputs/.
    """
    from test_studio_catalog import publication

    from markov.security import canonical_hash

    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    # Publish a checkpoint larger than context_max_chars (48,000) + a research publication.
    big_cp = publish_checkpoint(
        client,
        team,
        [
            {"path": "proposal.md", "content": "Short proposal."},
            {"path": "large.txt", "content": "A" * 55000},
        ],
        title="Large checkpoint for M1/M2",
    )
    research_pub = publication(
        client,
        team,
        "m1-problem",
        {
            "type": "problem",
            "definition": {"rate": 1, "time": 1, "initial": 1},
            "unit_system": "dimensionless",
            "comparison_key": "m1-cmp",
        },
    )

    agent = create_acp_agent(client, team, handle="acp-m1m2")
    client.patch(
        f"/v1/agents/{agent['id']}", headers=team["alice"]["headers"], json={"policy": "auto"}
    ).raise_for_status()
    exec_prof = make_profile(name="exec_m2", operation="acp_execute", scenario="execute_ok")
    inspect_prof = make_profile(
        name="inspect_m1m2",
        operation="acp_read",
        scenario="inspect_prompt_and_workspace",
        default_read=True,
    )
    enrolled = enroll_acp(client, team, agent["id"], [inspect_prof, exec_prof])
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }

    # Complete an upstream acp_execute task with a large summary (20 KB) + changed file out/report.txt.
    up_task = request_acp(
        client,
        team,
        agent["id"],
        kind="experiment",
        runner_id=enrolled["runner"]["id"],
        acp_profile="exec_m2",
        checkpoint_id=big_cp["id"],
    ).json()["task"]
    approve(client, team, up_task)
    up_work = client.post(
        f"/v1/runners/{enrolled['runner']['id']}/claim", headers=enrolled["headers"]
    ).json()
    up_op = up_work["context"]["manifest"]["operation"]
    large_summary = "PRIOR_SUMMARY_SENTINEL " + ("S" * 20000)
    client.post(
        f"/v1/tasks/{up_task['id']}/attempts/{up_work['attempt']['id']}/result",
        headers=enrolled["headers"],
        json={
            "epoch": up_work["attempt"]["epoch"],
            "input_manifest_sha256": up_work["context"]["manifest_sha256"],
            "result": {
                "summary": large_summary,
                "citations": ["proposal.md"],
                "unknowns": [],
                "evidence": {
                    "operation": up_op["kind"],
                    "profile_name": up_op["profile_name"],
                    "profile_sha256": up_op["profile_sha256"],
                    "argv": up_op["argv"],
                },
                "files": [{"path": "out/report.txt", "content": "Upstream file content\n"}],
            },
        },
    ).raise_for_status()

    # Follow-up acp_read task with source_task_id + research publication.
    # Set input_limit_bytes to 60,000 bytes: checkpoint (55,015 B) + out/report.txt (22 B) fits,
    # whereas including the 20 KB prior summary as a materialized file would exceed 60,000 B!
    follow = request_acp(
        client,
        team,
        agent["id"],
        checkpoint_id=big_cp["id"],
        source_task_id=up_task["id"],
        research_publication_ids=[research_pub["id"]],
        title="Follow-up M1/M2",
    ).json()["task"]
    with database.session(write=True) as db:
        row = db.get(Task, follow["id"])
        assert row is not None
        updated = dict(row.manifest)
        updated["limits"] = {**updated["limits"], "input_limit_bytes": 60000}
        row.manifest = updated
        row.manifest_sha256 = canonical_hash(updated)

    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    done = client.get(f"/v1/tasks/{follow['id']}", headers=team["alice"]["headers"]).json()
    assert done["status"] == "succeeded", done
    observed = json.loads(done["result"]["summary"])
    assert observed["prompt_len"] <= config.context_max_chars
    assert f"research:{research_pub['id']}" in observed["research_paths"]
    assert f"results/{up_task['id'][:8]}.md" in observed["summary_paths"]
    assert observed["summary_has_text"] is True
    # Prior summary must NOT be materialized on disk; checkpoint + prior changed file MUST be!
    assert f"results/{up_task['id'][:8]}.md" not in observed["on_disk"]
    assert f"results/{up_task['id']}/files/out/report.txt" in observed["on_disk"]
    assert "large.txt" in observed["on_disk"]


def test_acp_tracker_transient_version_probe_failure_preserves_auth_required(tmp_path, monkeypatch):
    """M3: transient version-probe error + recovery must never wipe pending auth_required."""
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    version_file = tmp_path / "ver.txt"
    version_file.write_text("fake-acp 1.0.0", encoding="utf-8")
    prof = make_profile(name="p1", version_file=version_file)
    prof["sha256"] = acp_profile_hash(prof)
    tracker = AcpProfileTracker("runner-m3", [prof])

    assert tracker.refresh(initial=True) == {"p1": "ready"}
    assert tracker.record_auth_required("p1") == {"p1": "auth_required"}
    # Transient version probe failure -> reports changed, keeps auth_pending!
    version_file.write_text("FAIL", encoding="utf-8")
    assert tracker.refresh(initial=False) == {"p1": "changed"}
    # Version probe recovers -> STILL reports auth_required!
    version_file.write_text("fake-acp 1.0.0", encoding="utf-8")
    assert tracker.refresh(initial=False) == {"p1": "auth_required"}


def test_acp_overlapping_terminal_wait_output_and_kill_and_unknowns_cap(
    client, team, http_server, config, tmp_path, monkeypatch
):
    """M4 & L3: overlapping terminal/wait_for_exit + output/kill works; >40 unknowns aggregate."""
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    agent = create_acp_agent(client, team, handle="acp-m4l3")
    overlap_prof = make_profile(
        name="exec_overlap", operation="acp_execute", scenario="execute_overlapping_terminal"
    )
    many_bin_prof = make_profile(
        name="exec_many_bin", operation="acp_execute", scenario="execute_many_binary_files"
    )
    enrolled = enroll_acp(client, team, agent["id"], [overlap_prof, many_bin_prof])
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }

    # M4: overlapping terminal/wait_for_exit + terminal/output + terminal/kill.
    t1 = request_acp(
        client,
        team,
        agent["id"],
        kind="experiment",
        runner_id=enrolled["runner"]["id"],
        acp_profile="exec_overlap",
    ).json()["task"]
    approve(client, team, t1)
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    d1 = client.get(f"/v1/tasks/{t1['id']}", headers=team["alice"]["headers"]).json()
    assert d1["status"] == "succeeded", d1
    assert "Overlapping terminal wait/output/kill succeeded" in d1["result"]["summary"]

    # L3: 45 omitted binary files + 1 agent note = 46 -> capped at 40 with aggregate last item!
    t2 = request_acp(
        client,
        team,
        agent["id"],
        kind="experiment",
        runner_id=enrolled["runner"]["id"],
        acp_profile="exec_many_bin",
    ).json()["task"]
    approve(client, team, t2)
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    d2 = client.get(f"/v1/tasks/{t2['id']}", headers=team["alice"]["headers"]).json()
    assert d2["status"] == "succeeded", d2
    unknowns = d2["result"]["unknowns"]
    assert len(unknowns) == 40
    assert unknowns[-1] == "... and 7 more omitted file(s)/note(s)."


def test_acp_session_execute_permission_platform_matrix(tmp_path, monkeypatch):
    """H4: verify AcpSession._evaluate_tool_call accepts structured argv everywhere and plain
    command strings on POSIX only (rejected on Windows).
    """
    prof = make_profile(name="exec_p", operation="acp_execute")
    prof["sha256"] = acp_profile_hash(prof)
    op = {
        "kind": "acp_execute",
        "profile_name": "exec_p",
        "profile_sha256": prof["sha256"],
        "argv": prof["argv"],
        "policy": {"command_prefixes": [["echo"]], "write_patterns": ["out/**"], "network": False},
    }
    session = AcpSession(
        root=tmp_path,
        profile=prof,
        operation=op,
        env={},
        secret_forms=[],
        skills_included=[],
        omitted=[],
    )
    monkeypatch.setattr("markov.acp_contract.os.name", "posix")
    assert session._evaluate_tool_call("execute", [], {"command": "echo 'hi'"})[0] is True
    assert session._evaluate_tool_call("execute", [], {"argv": ["echo", "hi"]})[0] is True

    monkeypatch.setattr("markov.acp_contract.os.name", "nt")
    assert session._evaluate_tool_call("execute", [], {"command": "echo 'hi'"})[0] is False
    assert session._evaluate_tool_call("execute", [], {"argv": ["echo", "hi"]})[0] is True
    assert (
        session._evaluate_tool_call("execute", [], {"command": "echo", "args": ["hi"]})[0] is True
    )


def test_acp_503_heartbeat_racing_completed_result_and_failure_preserves_outbox(
    client, team, http_server, config, tmp_path, monkeypatch
):
    """High #1: if a job completes with a ResultPayload+files OR an AcpFailure while an
    in-flight lease heartbeat returns HTTP 503, the outcome MUST be persisted to the outbox
    and drained cleanly instead of being discarded.
    """
    from markov.acp import AcpFailure
    from markov.client import ClientError
    from markov.schemas import ResultFile, ResultPayload

    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    monkeypatch.setattr(config, "lease_seconds", 2)

    agent = create_acp_agent(client, team, handle="acp-hb503")
    client.patch(
        f"/v1/agents/{agent['id']}", headers=team["alice"]["headers"], json={"policy": "auto"}
    ).raise_for_status()
    exec_prof = make_profile(name="exec_hb", operation="acp_execute", scenario="execute_ok")
    read_prof = make_profile(name="read_hb", operation="acp_read", default_read=True)
    enrolled = enroll_acp(client, team, agent["id"], [read_prof, exec_prof])
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }

    # Case A: completed acp_execute ResultPayload + files racing a 503 heartbeat + 503 /result!
    t1 = request_acp(
        client,
        team,
        agent["id"],
        kind="experiment",
        runner_id=enrolled["runner"]["id"],
        acp_profile="exec_hb",
    ).json()["task"]
    approve(client, team, t1)
    runner_a = OutboundRunner(runner_profile, config)
    orig_call_a = runner_a.call
    hb_started_a = asyncio.Event()
    job_done_a = asyncio.Event()

    async def slow_perform_a(work: dict[str, Any]) -> ResultPayload:
        await hb_started_a.wait()
        op = work["context"]["manifest"]["operation"]
        res = ResultPayload(
            summary="Completed during 503 heartbeat.",
            citations=["proposal.md"],
            unknowns=[],
            evidence={
                "operation": op["kind"],
                "profile_name": op["profile_name"],
                "profile_sha256": op["profile_sha256"],
                "argv": op["argv"],
            },
            files=[ResultFile(path="out/report.txt", content="Saved despite 503 hb\n")],
        )
        job_done_a.set()
        return res

    async def flaky_call_a(path: str, data: Any = None) -> Any:
        if path.endswith("/heartbeat") and "/attempts/" in path:
            hb_started_a.set()
            await job_done_a.wait()
            await asyncio.sleep(0.05)  # Ensure job.done() is True before raising 503!
            raise ClientError("Heartbeat 503", 503, "SERVICE_UNAVAILABLE")
        if path.endswith("/result"):
            raise ClientError("Result 503", 503, "SERVICE_UNAVAILABLE")
        return await orig_call_a(path, data)

    runner_a.perform = slow_perform_a  # type: ignore[method-assign]
    runner_a.call = flaky_call_a  # type: ignore[method-assign]
    with pytest.raises(ClientError) as exc_a:
        asyncio.run(runner_a.run(once=True))
    assert exc_a.value.status == 503
    outbox_a = list((tmp_path / "client" / "runner-outbox").glob("*.json"))
    assert len(outbox_a) == 1
    saved_a = json.loads(outbox_a[0].read_text(encoding="utf-8"))
    assert saved_a["route"].endswith("/result")
    assert [f["path"] for f in saved_a["payload"]["result"]["files"]] == ["out/report.txt"]

    # Drain on restart -> task succeeds with out/report.txt intact!
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    assert list((tmp_path / "client" / "runner-outbox").glob("*.json")) == []
    done_a = client.get(f"/v1/tasks/{t1['id']}", headers=team["alice"]["headers"]).json()
    assert done_a["status"] == "succeeded"
    assert [f["path"] for f in done_a["result"]["files"]] == ["out/report.txt"]

    # Case B: completed AcpFailure racing a 503 heartbeat + 503 /failure!
    t2 = request_acp(client, team, agent["id"]).json()["task"]
    runner_b = OutboundRunner(runner_profile, config)
    orig_call_b = runner_b.call
    hb_started_b = asyncio.Event()
    job_done_b = asyncio.Event()

    async def slow_perform_b(work: dict[str, Any]) -> ResultPayload:
        await hb_started_b.wait()
        job_done_b.set()
        raise AcpFailure(
            "Violation during 503 hb",
            reason="acp_policy_violation",
            evidence={"violation": "disallowed_exec"},
        )

    async def flaky_call_b(path: str, data: Any = None) -> Any:
        if path.endswith("/heartbeat") and "/attempts/" in path:
            hb_started_b.set()
            await job_done_b.wait()
            await asyncio.sleep(0.05)
            raise ClientError("Heartbeat 503", 503, "SERVICE_UNAVAILABLE")
        if path.endswith("/failure"):
            raise ClientError("Failure 503", 503, "SERVICE_UNAVAILABLE")
        return await orig_call_b(path, data)

    runner_b.perform = slow_perform_b  # type: ignore[method-assign]
    runner_b.call = flaky_call_b  # type: ignore[method-assign]
    with pytest.raises(ClientError) as exc_b:
        asyncio.run(runner_b.run(once=True))
    assert exc_b.value.status == 503
    outbox_b = list((tmp_path / "client" / "runner-outbox").glob("*.json"))
    assert len(outbox_b) == 1
    saved_b = json.loads(outbox_b[0].read_text(encoding="utf-8"))
    assert saved_b["route"].endswith("/failure")
    assert saved_b["payload"]["reason"] == "acp_policy_violation"

    # Drain on restart -> task cleanly recorded as failed with evidence!
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    assert list((tmp_path / "client" / "runner-outbox").glob("*.json")) == []
    done_b = client.get(f"/v1/tasks/{t2['id']}", headers=team["alice"]["headers"]).json()
    assert done_b["status"] == "failed"
    assert done_b["failure_reason"] == "acp_policy_violation"
    assert len(done_b["evidence"]) == 1


@pytest.mark.skipif(os.name != "posix", reason="POSIX SIGTERM-ignore process group teardown test")
def test_acp_terminate_tree_cancelled_mid_sigterm_still_kills_on_followup(tmp_path):
    """High #2: cancelling terminate_tree() mid-SIGTERM-wait must NOT mark _stopped=True,
    so a subsequent terminate_tree() escalates to SIGKILL and leaves zero live child/grandchild.
    """
    gc_pid_file = tmp_path / "gc.pid"
    script = (
        "import signal, subprocess, sys, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"p = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)']); "
        f"open({str(gc_pid_file)!r}, 'w').write(str(p.pid)); "
        "time.sleep(60)"
    )

    async def exercise() -> tuple[int, int]:
        tree = await ProcessTree.spawn(
            [sys.executable, "-c", script],
            cwd=tmp_path,
            env=dict(os.environ),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 5
        while not gc_pid_file.exists() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert gc_pid_file.exists()
        gc_pid = int(gc_pid_file.read_text(encoding="utf-8").strip())
        assert pid_alive(tree.pid) and pid_alive(gc_pid)

        # Start terminate_tree with a long SIGTERM wait, then cancel it mid-await (like an
        # overlapping terminal/kill being cancelled during session teardown).
        first = asyncio.create_task(tree.terminate_tree(term_wait=10.0))
        await asyncio.sleep(0.2)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        # Child ignored SIGTERM so it is still alive; follow-up terminate_tree MUST escalate!
        assert tree._stopped is False
        assert pid_alive(tree.pid)
        await tree.terminate_tree(term_wait=0.2)
        assert tree._stopped is True
        return tree.pid, gc_pid

    parent_pid, gc_pid = asyncio.run(exercise())
    deadline = time.monotonic() + 3
    while (pid_alive(parent_pid) or pid_alive(gc_pid)) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not pid_alive(parent_pid)
    assert not pid_alive(gc_pid)


def test_acp_late_cancellation_409_acknowledges_cancelled_directly_and_on_outbox_drain(
    client, team, http_server, config, tmp_path, monkeypatch
):
    """High #3: 409 CANCELLATION_REQUESTED on /result (both direct submit and outbox drain)
    replaces the stale outbox entry and sends /cancelled so the task ends cancelled.
    """
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    agent = create_acp_agent(client, team, handle="acp-cancel409")
    client.patch(
        f"/v1/agents/{agent['id']}", headers=team["alice"]["headers"], json={"policy": "auto"}
    ).raise_for_status()
    enrolled = enroll_acp(client, team, agent["id"], [make_profile(name="r_c409")])
    runner_profile = {
        "url": http_server,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "adapter": "acp",
        "acp_profiles": enrolled["runner"]["acp_profiles"],
    }

    # Case A: direct submit_with_outbox receives 409 CANCELLATION_REQUESTED -> sends /cancelled!
    t1 = request_acp(client, team, agent["id"]).json()["task"]
    w1 = client.post(
        f"/v1/runners/{enrolled['runner']['id']}/claim", headers=enrolled["headers"]
    ).json()
    client.post(f"/v1/tasks/{t1['id']}/cancel", headers=team["alice"]["headers"]).raise_for_status()
    op1 = w1["context"]["manifest"]["operation"]

    async def direct_submit():
        runner = OutboundRunner(runner_profile, config)
        try:
            return await runner.submit_with_outbox(
                w1["attempt"]["id"],
                f"/tasks/{t1['id']}/attempts/{w1['attempt']['id']}/result",
                {
                    "epoch": w1["attempt"]["epoch"],
                    "input_manifest_sha256": w1["context"]["manifest_sha256"],
                    "result": {
                        "summary": "Late result",
                        "citations": ["proposal.md"],
                        "unknowns": [],
                        "evidence": {
                            "operation": op1["kind"],
                            "profile_name": op1["profile_name"],
                            "profile_sha256": op1["profile_sha256"],
                            "argv": op1["argv"],
                        },
                    },
                },
            )
        finally:
            await runner.http.aclose()

    res1 = asyncio.run(direct_submit())
    assert res1["status"] == "cancelled"
    assert list((tmp_path / "client" / "runner-outbox").glob("*.json")) == []
    assert (
        client.get(f"/v1/tasks/{t1['id']}", headers=team["alice"]["headers"]).json()["status"]
        == "cancelled"
    )

    # Case B: persisted /result in outbox encounters 409 CANCELLATION_REQUESTED during drain!
    t2 = request_acp(client, team, agent["id"]).json()["task"]
    w2 = client.post(
        f"/v1/runners/{enrolled['runner']['id']}/claim", headers=enrolled["headers"]
    ).json()
    client.post(f"/v1/tasks/{t2['id']}/cancel", headers=team["alice"]["headers"]).raise_for_status()
    op2 = w2["context"]["manifest"]["operation"]
    outbox_dir = tmp_path / "client" / "runner-outbox"
    outbox_dir.mkdir(parents=True, exist_ok=True)
    (outbox_dir / f"{w2['attempt']['id']}.json").write_text(
        json.dumps(
            {
                "runner_id": enrolled["runner"]["id"],
                "route": f"/tasks/{t2['id']}/attempts/{w2['attempt']['id']}/result",
                "payload": {
                    "epoch": w2["attempt"]["epoch"],
                    "input_manifest_sha256": w2["context"]["manifest_sha256"],
                    "result": {
                        "summary": "Stale outbox result",
                        "citations": ["proposal.md"],
                        "unknowns": [],
                        "evidence": {
                            "operation": op2["kind"],
                            "profile_name": op2["profile_name"],
                            "profile_sha256": op2["profile_sha256"],
                            "argv": op2["argv"],
                        },
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    asyncio.run(OutboundRunner(runner_profile, config).run(once=True))
    assert list(outbox_dir.glob("*.json")) == []
    assert (
        client.get(f"/v1/tasks/{t2['id']}", headers=team["alice"]["headers"]).json()["status"]
        == "cancelled"
    )


def test_acp_prompt_reserves_omission_space_for_46k_summary_plus_198_research():
    """Medium #5: a 46,000-char prior summary + 198-char research source must fit cleanly
    within a 48,000-char context_max_chars budget without overflowing on omission disclosures.
    """
    summary_text = "S" * 46000
    research_text = "R" * 198
    package = {
        "manifest": {
            "goal": "Compare prior summary and research note.",
            "acceptance_criteria": [],
            "workspace": {"id": "ws1", "title": "Test", "goal": "Goal"},
            "checkpoint": {"id": "cp1", "sequence": 1, "title": "CP1", "summary": "Summary"},
            "decisions": [],
            "human_responses": [],
            "prior_results": [{"task_id": "t1", "trust": "self_reported"}],
            "research_refs": [{"id": "pub1", "kind": "problem", "sha256": "a" * 64, "version": 1}],
            "research_annotations": [],
            "constraints": ["authorized_shared_inputs_only"],
            "output_contract": ["summary", "citations", "unknowns"],
            "agent": {"id": "ag1", "name": "ACP", "handle": "acp", "instructions": ""},
            "operation": {"kind": "acp_read", "profile_name": "r1"},
            "limits": {"context_max_chars": 48000},
            "fleet_pool_omitted": [],
        },
        "sources": [
            {
                "artifact_id": "art1",
                "path": "results/12345678.md",
                "sha256": "b" * 64,
                "size": len(summary_text),
                "source_task_id": "12345678" * 4,
                "content": summary_text,
                "truncated": False,
            },
            {
                "path": "research:pub1",
                "sha256": "a" * 64,
                "publication_id": "pub1",
                "content": research_text,
                "truncated": False,
            },
        ],
        "omitted": [],
        "skills": [],
    }
    prompt, _, omitted = render_acp_prompt(package, ["proposal.md"])
    assert len(prompt) <= 48000
    parsed = json.loads(prompt[prompt.find("{") :])
    assert parsed["prior_result_summaries"][0]["path"] == "results/12345678.md"
    # Research publication is either included in research_sources or explicitly disclosed in omitted!
    in_prompt = any(s["path"] == "research:pub1" for s in parsed.get("research_sources", []))
    in_omitted = any(o["path"] == "research:pub1" for o in omitted)
    assert in_prompt or in_omitted
