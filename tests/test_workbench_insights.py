"""Integration tests for Issue #81: persistent onboarding hide, inbox digest,
per-agent audit timeline, and per-project outcomes ledger.
"""

import json
import time
import uuid

from alembic import command
from conftest import register
from sqlalchemy import MetaData, event, func, insert, inspect, select
from test_collaboration import create_request
from test_execution import claim, enroll
from typer.testing import CliRunner

from markov.cli import _format_cost
from markov.cli import app as cli_app
from markov.db import Database
from markov.insights import _encode_cursor
from markov.migration import migration_config, upgrade_database
from markov.models import (
    Approval,
    Attempt,
    Event,
    EventSeq,
    Evidence,
    InboxItem,
    Task,
    User,
    Workspace,
    new_id,
)
from markov.security import canonical_hash
from markov.tasks import expire_leases


def _publish_checkpoint(
    client, headers: dict, workspace_id: str, title: str = "Checkpoint"
) -> dict:
    draft = client.post(
        f"/v1/workspaces/{workspace_id}/checkpoint-drafts",
        headers=headers,
        json={
            "title": title,
            "summary": "Shared snapshot for testing.",
            "files": [{"path": "notes.md", "content": "# Notes\nEvidence text.\n"}],
        },
    )
    assert draft.status_code == 201, draft.text
    draft_data = draft.json()["draft"]
    published = client.post(
        f"/v1/checkpoint-drafts/{draft_data['id']}/publish",
        headers=headers,
        json={"manifest_sha256": draft_data["manifest_sha256"]},
    )
    assert published.status_code == 200, published.text
    return published.json()


def _complete_task(
    client,
    runner: dict,
    *,
    summary: str = "Completed analysis",
    evidence: dict | None = None,
) -> dict:
    work = claim(client, runner)
    assert work["task"] is not None
    task = work["task"]
    attempt = work["attempt"]
    ev = (
        evidence
        if evidence is not None
        else {
            "provider": "openai",
            "model": "test-model",
            "duration_seconds": 1.2,
            "input_tokens": 120,
            "output_tokens": 45,
            "cost_usd": 0.015,
        }
    )
    res = client.post(
        f"/v1/tasks/{task['id']}/attempts/{attempt['id']}/result",
        headers=runner["headers"],
        json={
            "epoch": attempt["epoch"],
            "input_manifest_sha256": task["manifest_sha256"],
            "result": {
                "summary": summary,
                "citations": ["checkpoint"],
                "unknowns": [],
                "evidence": ev,
            },
        },
    )
    assert res.status_code == 200, res.text
    return res.json()


def _fail_task(
    client,
    runner: dict,
    *,
    error: str,
    reason: str | None = None,
    evidence: dict | None = None,
) -> dict:
    work = claim(client, runner)
    assert work["task"] is not None
    task = work["task"]
    attempt = work["attempt"]
    payload: dict = {"epoch": attempt["epoch"], "error": error}
    if reason is not None:
        payload["reason"] = reason
    if evidence is not None:
        payload["evidence"] = evidence
    res = client.post(
        f"/v1/tasks/{task['id']}/attempts/{attempt['id']}/failure",
        headers=runner["headers"],
        json=payload,
    )
    assert res.status_code == 200, res.text
    return res.json()


# ---------------------------------------------------------------------------
# 1. Persistent onboarding visibility + migration 0018
# ---------------------------------------------------------------------------


def test_onboarding_visibility_persists_across_sessions_and_enforces_access(client, team):
    project_id = team["project"]["id"]
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]

    initial = client.get(f"/v1/projects/{project_id}/onboarding", headers=alice)
    assert initial.status_code == 200
    assert initial.json()["onboarding_hidden"] is False

    # Hide for Alice
    hidden = client.put(
        f"/v1/projects/{project_id}/onboarding/visibility",
        headers=alice,
        json={"hidden": True},
    )
    assert hidden.status_code == 200, hidden.text
    assert hidden.json()["onboarding_hidden"] is True
    assert hidden.json()["hidden"] is True

    # Persists on a brand-new login/session (not browser localStorage)
    relogin = client.post(
        "/v1/auth/login",
        json={"email": "alice@example.org", "password": "correct-horse-2026"},
    )
    assert relogin.status_code == 200
    fresh_token = client.post("/v1/auth/tokens", json={"name": "Fresh session", "days": 1}).json()[
        "token"
    ]
    fresh_headers = {"Authorization": f"Bearer {fresh_token}"}
    persisted = client.get(f"/v1/projects/{project_id}/onboarding", headers=fresh_headers)
    assert persisted.status_code == 200
    assert persisted.json()["onboarding_hidden"] is True

    # Does not affect Bob or another project owned by Alice
    assert (
        client.get(f"/v1/projects/{project_id}/onboarding", headers=bob).json()["onboarding_hidden"]
        is False
    )
    second_project = client.post(
        "/v1/projects",
        headers=alice,
        json={"tenant_id": team["alice"]["team"]["id"], "name": "Second project"},
    ).json()
    assert (
        client.get(f"/v1/projects/{second_project['id']}/onboarding", headers=alice).json()[
            "onboarding_hidden"
        ]
        is False
    )

    # Unhide restores visibility
    shown = client.put(
        f"/v1/projects/{project_id}/onboarding/visibility",
        headers=fresh_headers,
        json={"hidden": False},
    )
    assert shown.status_code == 200
    assert shown.json()["onboarding_hidden"] is False
    assert (
        client.get(f"/v1/projects/{project_id}/onboarding", headers=alice).json()[
            "onboarding_hidden"
        ]
        is False
    )

    # Outsider receives 404; runner receives 403
    outsider = register(client, "outsider")
    assert (
        client.put(
            f"/v1/projects/{project_id}/onboarding/visibility",
            headers=outsider["headers"],
            json={"hidden": True},
        ).status_code
        == 404
    )
    runner = enroll(client, team)
    assert (
        client.put(
            f"/v1/projects/{project_id}/onboarding/visibility",
            headers=runner["headers"],
            json={"hidden": True},
        ).status_code
        == 403
    )

    # Removed member loses access (404)
    assert (
        client.delete(
            f"/v1/projects/{project_id}/members/{team['bob']['user']['id']}",
            headers=alice,
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/v1/projects/{project_id}/onboarding/visibility",
            headers=bob,
            json={"hidden": True},
        ).status_code
        == 404
    )


def test_migration_0019_upgrade_and_downgrade(tmp_path):
    database = Database(f"sqlite:///{tmp_path / 'mig19.sqlite3'}")
    try:
        config = migration_config()
        with database.engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "0018")
        cols_before = {c["name"] for c in inspect(database.engine).get_columns("users")}
        assert "preferences" not in cols_before

        meta = MetaData()
        meta.reflect(database.engine, only=["users"])
        users_tbl = meta.tables["users"]
        with database.engine.begin() as connection:
            connection.execute(
                users_tbl.insert(),
                [
                    {
                        "id": "u1",
                        "created_at": 1.0,
                        "email": "ada@example.org",
                        "handle": "ada",
                        "name": "Ada",
                        "password_hash": "hash",
                        "active": True,
                    }
                ],
            )

        # Upgrade 0018 -> 0019 (head)
        upgrade_database(database.engine)
        cols_after = {c["name"]: c for c in inspect(database.engine).get_columns("users")}
        assert "preferences" in cols_after
        assert cols_after["preferences"]["nullable"] is False
        with database.engine.connect() as connection:
            row = connection.exec_driver_sql("SELECT preferences FROM users WHERE id = 'u1'").one()
            parsed = json.loads(row[0]) if isinstance(row[0], str) else row[0]
            assert parsed == {}

        # Downgrade 0019 -> 0018 cleanly drops column
        with database.engine.begin() as connection:
            config.attributes["connection"] = connection
            command.downgrade(config, "0018")
        cols_downgraded = {c["name"] for c in inspect(database.engine).get_columns("users")}
        assert "preferences" not in cols_downgraded

        # Re-upgrade to head cleanly succeeds
        upgrade_database(database.engine)
        assert "preferences" in {c["name"] for c in inspect(database.engine).get_columns("users")}
    finally:
        database.close()


# ---------------------------------------------------------------------------
# 2. Grouped "Today" Inbox Digest
# ---------------------------------------------------------------------------


def test_inbox_digest_bucketing_review_resolution_and_restricted_filtering(client, team, database):
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]

    # 1) Create an approval item for Alice (manual policy agent)
    client.patch(
        f"/v1/agents/{team['agent']['id']}", headers=alice, json={"policy": "manual"}
    ).raise_for_status()
    approval_task = create_request(client, team, title="Needs owner approval").json()["task"]
    assert approval_task["status"] == "approval_required"
    client.patch(
        f"/v1/agents/{team['agent']['id']}", headers=alice, json={"policy": "auto"}
    ).raise_for_status()

    # 2) Create a human_request addressed to Alice
    create_request(
        client,
        team,
        title="Decision on lease timeout",
        target_kind="human",
        target_id=team["alice"]["user"]["id"],
        kind="decision",
    ).raise_for_status()

    # 3) Create two completed unreviewed tasks requested by Alice -> awaiting_review!
    runner = enroll(client, team)
    req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Analyze retry race",
            "body": "Check stale epochs.",
            "checkpoint_id": cp_id,
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    )
    assert req.status_code == 201, req.text
    completed = _complete_task(client, runner, summary="Found one race.")

    req_other = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Unrelated second analysis",
            "body": "Stay unresolved when the first is reviewed.",
            "checkpoint_id": cp_id,
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    )
    assert req_other.status_code == 201, req_other.text
    completed_other = _complete_task(client, runner, summary="Second result.")

    # 4) Create an FYI mention for Alice
    msg = client.post(
        f"/v1/workspaces/{ws_id}/messages",
        headers={**bob, "Idempotency-Key": uuid.uuid4().hex},
        json={"body": "@alice Sharing quick note.", "checkpoint_id": cp_id},
    )
    assert msg.status_code == 201, msg.text

    # Also verify GET /v1/inbox stays 100% backwards-compatible (returns flat list)
    flat = client.get("/v1/inbox", headers=alice)
    assert flat.status_code == 200
    assert isinstance(flat.json(), list)

    digest_res = client.get("/v1/inbox/digest", headers=alice)
    assert digest_res.status_code == 200, digest_res.text
    digest = digest_res.json()
    assert digest["needs_approval"]["count"] == 1
    assert digest["needs_approval"]["items"][0]["refs"]["task_id"] == approval_task["id"]
    assert digest["needs_approval"]["items"][0]["workspace_title"] == team["workspace"]["title"]
    assert digest["needs_decision"]["count"] == 1
    assert "Decision on lease timeout" in digest["needs_decision"]["items"][0]["title"]
    assert digest["awaiting_review"]["count"] == 2
    awaiting_ids = {item["refs"]["task_id"] for item in digest["awaiting_review"]["items"]}
    assert awaiting_ids == {completed["id"], completed_other["id"]}
    assert digest["fyi"]["count"] >= 1
    assert any(item["kind"] == "mention" for item in digest["fyi"]["items"])
    assert digest["totals"]["actionable"] == 4

    # Reviewing `completed` resolves ONLY its result notice and leaves unrelated notices untouched
    review = client.post(
        f"/v1/tasks/{completed['id']}/review",
        headers={**alice, "If-Match": str(completed["version"])},
        json={"status": "accepted", "note": "Looks solid.", "criteria": []},
    )
    assert review.status_code == 200, review.text
    with database.session() as db:
        resolved_first = db.scalar(
            select(InboxItem.resolved_at).where(
                InboxItem.kind == "result",
                InboxItem.refs["task_id"].as_string() == completed["id"],
            )
        )
        unresolved_other = db.scalar(
            select(InboxItem.resolved_at).where(
                InboxItem.kind == "result",
                InboxItem.refs["task_id"].as_string() == completed_other["id"],
            )
        )
        unresolved_mention = db.scalar(
            select(InboxItem.resolved_at).where(
                InboxItem.kind == "mention",
                InboxItem.recipient_id == team["alice"]["user"]["id"],
            )
        )
    assert resolved_first is not None
    assert unresolved_other is None
    assert unresolved_mention is None

    after_review = client.get("/v1/inbox/digest", headers=alice).json()
    assert after_review["awaiting_review"]["count"] == 1
    assert after_review["awaiting_review"]["items"][0]["refs"]["task_id"] == completed_other["id"]

    # Explicit kind="result_review" item also maps to awaiting_review
    with database.session(write=True) as db:
        ev = db.scalar(select(Event).order_by(Event.seq.desc()).limit(1))
        assert ev is not None
        db.add(
            InboxItem(
                id=new_id(),
                tenant_id=team["project"]["tenant_id"],
                project_id=project_id,
                workspace_id=ws_id,
                recipient_kind="human",
                recipient_id=team["alice"]["user"]["id"],
                event_id=ev.id,
                kind="result_review",
                title="Synthetic result review item",
                refs={},
            )
        )
    assert client.get("/v1/inbox/digest", headers=alice).json()["awaiting_review"]["count"] == 2

    # Restricted exploration filtering: Bob receives a human_request in a restricted exploration,
    # then Alice removes Bob from its audience -> Bob's digest hides it completely!
    restricted_ws = client.post(
        f"/v1/projects/{project_id}/workspaces",
        headers=alice,
        json={
            "title": "Secret Quantum Protocol",
            "goal": "Restricted discussion.",
            "visibility": "restricted",
            "member_ids": [team["bob"]["user"]["id"]],
        },
    ).json()
    restricted_cp = _publish_checkpoint(client, alice, restricted_ws["id"], "Secret c1")
    secret_req = client.post(
        f"/v1/workspaces/{restricted_ws['id']}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Classified question for Bob",
            "body": "Secret body.",
            "checkpoint_id": restricted_cp["id"],
            "target_kind": "human",
            "target_id": team["bob"]["user"]["id"],
            "kind": "clarification",
        },
    )
    assert secret_req.status_code == 201, secret_req.text
    bob_before = client.get("/v1/inbox/digest", headers=bob).json()
    assert bob_before["needs_decision"]["count"] == 1
    assert "Classified question for Bob" in bob_before["needs_decision"]["items"][0]["title"]

    # Remove Bob from restricted exploration audience (fetch fresh version after checkpoint publish)
    current_ws = client.get(f"/v1/workspaces/{restricted_ws['id']}", headers=alice).json()[
        "workspace"
    ]
    client.patch(
        f"/v1/workspaces/{restricted_ws['id']}",
        headers={**alice, "If-Match": str(current_ws["version"])},
        json={"member_ids": []},
    ).raise_for_status()
    bob_after = client.get("/v1/inbox/digest", headers=bob).json()
    assert bob_after["needs_decision"]["count"] == 0
    assert "Classified question for Bob" not in json.dumps(bob_after)
    assert "Secret Quantum Protocol" not in json.dumps(bob_after)

    # Limit parameter bounds items while preserving full count
    bounded = client.get(f"/v1/inbox/digest?project_id={project_id}&limit=1", headers=alice).json()
    assert len(bounded["fyi"]["items"]) <= 1
    if bounded["fyi"]["count"] > 1:
        assert bounded["fyi"]["truncated"] is True

    # Outsider cannot scope digest to another project
    outsider = register(client, "digest-outsider")
    assert (
        client.get(
            f"/v1/inbox/digest?project_id={project_id}", headers=outsider["headers"]
        ).status_code
        == 404
    )


# ---------------------------------------------------------------------------
# 3. Agent Audit Timeline per Identity
# ---------------------------------------------------------------------------


def test_agent_audit_cross_exploration_strict_audience_and_no_secret_leak(
    client, team, http_server, tmp_path, monkeypatch
):
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    project_id = team["project"]["id"]
    agent_id = team["agent"]["id"]

    # Set private instructions on Alice's agent (must NEVER leak in audit)
    secret_instruction = "TOP-SECRET-AGENT-INSTRUCTIONS-9991"
    client.patch(
        f"/v1/agents/{agent_id}",
        headers=alice,
        json={"instructions": secret_instruction, "tagline": "Checks leases"},
    ).raise_for_status()

    # Enroll runner (token must NEVER appear in audit) + pause/resume + bind skill + revoke runner
    runner = enroll(client, team, name="Audit runner")
    runner_token = runner["token"]
    assert runner_token

    skill = client.post(
        f"/v1/projects/{project_id}/skills",
        headers=alice,
        json={
            "handle": "lease-check",
            "title": "Lease check",
            "content": "# Lease check\nVerify fencing epochs.",
        },
    ).json()
    client.put(
        f"/v1/agents/{agent_id}/skills",
        headers=alice,
        json={"bindings": [{"skill_id": skill["id"], "required": False}]},
    ).raise_for_status()

    # Visible exploration task (in team["workspace"])
    visible_req = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Public visible analysis",
            "body": "Analyze public checkpoint.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": agent_id,
            "kind": "analysis",
        },
    )
    assert visible_req.status_code == 201
    visible_task = _complete_task(client, runner, summary="Public result.")

    # Restricted exploration (Alice-only; Bob CANNOT see it!)
    secret_ws = client.post(
        f"/v1/projects/{project_id}/workspaces",
        headers=alice,
        json={
            "title": "Classified Omega Exploration",
            "goal": "Alice-only secret exploration.",
            "visibility": "restricted",
            "member_ids": [],
        },
    ).json()
    secret_cp = _publish_checkpoint(client, alice, secret_ws["id"], "Classified c1")
    secret_req = client.post(
        f"/v1/workspaces/{secret_ws['id']}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Classified Omega Task",
            "body": "Secret analysis.",
            "checkpoint_id": secret_cp["id"],
            "target_kind": "agent",
            "target_id": agent_id,
            "kind": "analysis",
        },
    )
    assert secret_req.status_code == 201
    secret_task = _complete_task(client, runner, summary="Classified result.")

    # Pause, resume, and revoke runner (project lifecycle events)
    client.patch(f"/v1/agents/{agent_id}", headers=alice, json={"paused": True}).raise_for_status()
    client.patch(f"/v1/agents/{agent_id}", headers=alice, json={"paused": False}).raise_for_status()
    client.post(f"/v1/runners/{runner['runner']['id']}/revoke", headers=alice).raise_for_status()

    # Alice sees BOTH explorations + project lifecycle events
    alice_audit_res = client.get(f"/v1/agents/{agent_id}/audit?limit=100", headers=alice)
    assert alice_audit_res.status_code == 200, alice_audit_res.text
    alice_audit = alice_audit_res.json()
    assert alice_audit["summary"]["visible_explorations"] == 2
    assert alice_audit["summary"]["tasks"]["total"] == 2
    assert alice_audit["summary"]["tasks"]["succeeded"] == 2
    assert alice_audit["summary"]["runners"]["revoked"] == 1
    alice_kinds = {entry["kind"] for entry in alice_audit["entries"]}
    assert {
        "agent.created",
        "agent.updated",
        "agent.skills_bound",
        "runner.enrolled",
        "runner.revoked",
        "task.claimed",
        "task.completed",
    } <= alice_kinds
    alice_blob = json.dumps(alice_audit)
    assert "Classified Omega Exploration" in alice_blob
    assert runner_token not in alice_blob
    assert secret_instruction not in alice_blob
    assert "token_hash" not in alice_blob

    # Bob sees ONLY the visible exploration + project lifecycle events — ZERO restricted leakage!
    bob_audit_res = client.get(f"/v1/agents/{agent_id}/audit?limit=100", headers=bob)
    assert bob_audit_res.status_code == 200, bob_audit_res.text
    bob_audit = bob_audit_res.json()
    assert bob_audit["summary"]["visible_explorations"] == 1
    assert bob_audit["summary"]["tasks"]["total"] == 1
    assert bob_audit["summary"]["tasks"]["succeeded"] == 1
    bob_blob = json.dumps(bob_audit)
    assert "Public visible analysis" in bob_blob
    assert visible_task["id"] in bob_blob
    assert "Classified Omega" not in bob_blob
    assert secret_ws["id"] not in bob_blob
    assert secret_task["id"] not in bob_blob
    assert runner_token not in bob_blob
    assert secret_instruction not in bob_blob
    # Project-scoped lifecycle events ARE visible to project member Bob
    bob_kinds = {entry["kind"] for entry in bob_audit["entries"]}
    assert {"runner.enrolled", "runner.revoked", "agent.skills_bound", "agent.updated"} <= bob_kinds

    # Entries must NEVER expose raw global Event.seq; pagination uses opaque authorized cursor
    assert "next_before_seq" not in bob_audit
    assert all("seq" not in entry for entry in bob_audit["entries"])
    page1 = client.get(f"/v1/agents/{agent_id}/audit?limit=3", headers=bob).json()
    assert len(page1["entries"]) == 3
    assert page1["has_more"] is True
    assert isinstance(page1["next_cursor"], str) and page1["next_cursor"]
    page2 = client.get(
        f"/v1/agents/{agent_id}/audit?limit=3&cursor={page1['next_cursor']}", headers=bob
    ).json()
    assert page2["entries"]
    assert not ({e["id"] for e in page1["entries"]} & {e["id"] for e in page2["entries"]})

    # Forged cursor pointing to restricted exploration event or garbage is rejected (422)
    secret_entry = next(e for e in alice_audit["entries"] if e["workspace_id"] == secret_ws["id"])
    forged_cursor = _encode_cursor(secret_entry["id"])
    forged_res = client.get(f"/v1/agents/{agent_id}/audit?cursor={forged_cursor}", headers=bob)
    assert forged_res.status_code == 422
    assert forged_res.json()["error"]["code"] == "INVALID_CURSOR"
    assert (
        client.get(
            f"/v1/agents/{agent_id}/audit?cursor=not-a-valid-cursor", headers=bob
        ).status_code
        == 422
    )

    # CLI: markov agent audit <handle> and <id> with --json and text output
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["bob"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli"))
    cli_json = CliRunner().invoke(
        cli_app,
        ["agent", "audit", "@alice-agent", "--project", project_id, "--limit", "10", "--json"],
    )
    assert cli_json.exit_code == 0, cli_json.output
    parsed = json.loads(cli_json.output)
    assert parsed["summary"]["tasks"]["total"] == 1
    assert "Classified Omega" not in cli_json.output

    cli_text = CliRunner().invoke(cli_app, ["agent", "audit", agent_id, "--limit", "5"])
    assert cli_text.exit_code == 0, cli_text.output
    assert "Alice agent" in cli_text.output
    assert "Classified Omega" not in cli_text.output

    # Outsider -> 404, runner -> 403, removed member -> 404
    outsider = register(client, "audit-outsider")
    assert (
        client.get(f"/v1/agents/{agent_id}/audit", headers=outsider["headers"]).status_code == 404
    )
    assert client.get(f"/v1/agents/{agent_id}/audit", headers=runner["headers"]).status_code in {
        401,
        403,
    }
    client.delete(
        f"/v1/projects/{project_id}/members/{team['bob']['user']['id']}", headers=alice
    ).raise_for_status()
    assert client.get(f"/v1/agents/{agent_id}/audit", headers=bob).status_code == 404


# ---------------------------------------------------------------------------
# 4. Per-Project Outcomes Ledger & Canonical Failure Classes
# ---------------------------------------------------------------------------


def test_project_outcomes_metrics_failure_classes_honest_usage_and_filtering(
    client, team, database, http_server, tmp_path, monkeypatch
):
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    agent_id = team["agent"]["id"]

    # Empty state: attempts_per_task & median_time_to_decision_seconds are None
    empty = client.get(f"/v1/projects/{project_id}/outcomes", headers=alice).json()
    assert empty["tasks"]["total"] == 0
    assert empty["attempts_per_task"] is None
    assert empty["median_time_to_decision_seconds"] is None
    assert empty["usage"]["incomplete_usage"] is False
    assert empty["usage"]["unreported_tasks"] == 0

    # Enroll an analysis runner and a recipes runner for validation_failed test
    runner = enroll(client, team, name="Analysis runner")
    recipe_def = {
        "id": "unit_tests",
        "name": "Unit tests",
        "argv": ["pytest", "-q"],
        "workspace": ".",
        "timeout_seconds": 60,
        "description": "Run tests",
    }
    recipe_enrollment = client.post(f"/v1/agents/{agent_id}/enrollments", headers=alice).json()
    recipe_enrolled = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": recipe_enrollment["enrollment_token"],
            "name": "Recipe runner",
            "platform": "Linux test",
            "adapter": "recipes",
            "recipes": [recipe_def],
        },
    ).json()
    recipe_runner = {
        "runner": recipe_enrolled["runner"],
        "token": recipe_enrolled["token"],
        "headers": {"Authorization": f"Bearer {recipe_enrolled['token']}"},
    }
    recipe_sha = recipe_enrolled["runner"]["recipes"][0]["sha256"]

    def make_analysis(title: str, workspace_id: str = ws_id, checkpoint_id: str = cp_id) -> dict:
        r = client.post(
            f"/v1/workspaces/{workspace_id}/requests",
            headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
            json={
                "title": title,
                "body": "Run analysis.",
                "checkpoint_id": checkpoint_id,
                "target_kind": "agent",
                "target_id": agent_id,
                "kind": "analysis",
            },
        )
        assert r.status_code == 201, r.text
        return r.json()["task"]

    # 1) Succeeded + accepted (with full reported usage)
    make_analysis("Task accepted")
    t_accepted = _complete_task(
        client,
        runner,
        evidence={
            "provider": "openai",
            "model": "m1",
            "input_tokens": 500,
            "output_tokens": 200,
            "cost_usd": 0.02,
        },
    )
    rev1 = client.post(
        f"/v1/tasks/{t_accepted['id']}/review",
        headers={**alice, "If-Match": str(t_accepted["version"])},
        json={"status": "accepted", "note": "Accepted", "criteria": []},
    )
    assert rev1.status_code == 200

    # 2) Succeeded + changes_requested (with NO cost_usd reported -> triggers incomplete_usage!)
    make_analysis("Task changes requested")
    t_changes = _complete_task(
        client,
        runner,
        evidence={
            "provider": "openai",
            "model": "m1",
            "input_tokens": 300,
            "output_tokens": 100,
            "cost_usd": None,
        },
    )
    rev2 = client.post(
        f"/v1/tasks/{t_changes['id']}/review",
        headers={**alice, "If-Match": str(t_changes["version"])},
        json={"status": "changes_requested", "note": "Needs more detail", "criteria": []},
    )
    assert rev2.status_code == 200

    # Set deterministic completion -> first-review deltas: 100s and 300s (median = 200.0s),
    # and add a later second review on t_changes to verify median uses the FIRST review!
    rev2_again = client.post(
        f"/v1/tasks/{t_changes['id']}/review",
        headers={**alice, "If-Match": str(rev2.json()["version"])},
        json={"status": "changes_requested", "note": "Second review", "criteria": []},
    )
    assert rev2_again.status_code == 200
    with database.session(write=True) as db:
        t1 = db.get(Task, t_accepted["id"])
        t2 = db.get(Task, t_changes["id"])
        assert t1 is not None and t2 is not None
        t1.finished_at = 1_000_000.0
        t2.finished_at = 1_000_000.0
        r_events = list(
            db.scalars(
                select(Event)
                .where(Event.workspace_id == ws_id, Event.kind == "result.reviewed")
                .order_by(Event.seq.asc())
            )
        )
        t1_revs = [e for e in r_events if e.refs.get("task_id") == t1.id]
        t2_revs = [e for e in r_events if e.refs.get("task_id") == t2.id]
        t1_revs[0].created_at = 1_000_100.0  # delta = 100s
        t2_revs[0].created_at = 1_000_300.0  # first review delta = 300s
        t2_revs[1].created_at = 1_009_000.0  # later review ignored for time-to-first-decision

    # 3) Succeeded + awaiting_review recipe with exit_code=1 -> validation_failed
    exp_req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Run unit tests",
            "body": "Execute unit_tests recipe.",
            "checkpoint_id": cp_id,
            "target_kind": "agent",
            "target_id": agent_id,
            "kind": "experiment",
            "runner_id": recipe_runner["runner"]["id"],
            "recipe_id": "unit_tests",
        },
    )
    assert exp_req.status_code == 201, exp_req.text
    exp_task = exp_req.json()["task"]
    client.post(
        f"/v1/approvals/{exp_task['approval']['id']}/resolve",
        headers=alice,
        json={"approved": True, "manifest_sha256": exp_task["manifest_sha256"], "note": "Run"},
    ).raise_for_status()
    _complete_task(
        client,
        recipe_runner,
        summary="Tests failed (1 failure).",
        evidence={
            "argv": recipe_def["argv"],
            "recipe_sha256": recipe_sha,
            "exit_code": 1,
            "stdout": "1 failed",
            "stderr": "",
        },
    )

    # 4) Failures across canonical classes:
    # - model_budget
    make_analysis("Budget failure")
    _fail_task(
        client,
        runner,
        error="The model exhausted the output budget. Increase MARKOV_MODEL_MAX_TOKENS.",
    )
    # - model_error
    make_analysis("Model endpoint error")
    _fail_task(client, runner, error="Model endpoint returned HTTP 503: upstream overloaded")
    # - incomplete_ledger (via failure_diagnostic evidence + event reason)
    t_ledger = make_analysis("Ledger failure")
    _fail_task(
        client,
        runner,
        error="The synthesis gave no usable disposition for obj-1; the result was not published.",
    )
    with database.session(write=True) as db:
        attempt_id = db.scalar(select(Attempt.id).where(Attempt.task_id == t_ledger["id"]))
        assert attempt_id is not None
        diag = {
            "reason": "incomplete_ledger",
            "error_code": "INCOMPLETE_LEDGER",
            "published": False,
        }
        db.add(
            Evidence(
                tenant_id=team["project"]["tenant_id"],
                project_id=project_id,
                workspace_id=ws_id,
                checkpoint_id=cp_id,
                task_id=t_ledger["id"],
                attempt_id=attempt_id,
                kind="failure_diagnostic",
                trust="shared_context",
                details=diag,
                sha256=canonical_hash(diag),
            )
        )
    # - acp_policy_violation
    make_analysis("ACP policy failure")
    _fail_task(
        client,
        runner,
        error="Disallowed write tool call",
        reason="acp_policy_violation",
    )
    # - lease_reconciled
    t_recon = make_analysis("Lost lease task")
    recon_work = claim(client, runner)
    with database.session(write=True) as db:
        db.get(Attempt, recon_work["attempt"]["id"]).expires_at = time.time() - 5
        assert expire_leases(db) == 1
    client.post(
        f"/v1/tasks/{t_recon['id']}/reconcile",
        headers=alice,
        json={"outcome": "failed", "note": "Worker process crashed."},
    ).raise_for_status()
    # - cancelled (queued cancel -> 0 attempts)
    t_cancelled = make_analysis("Cancelled task")
    client.post(f"/v1/tasks/{t_cancelled['id']}/cancel", headers=alice).raise_for_status()
    # - other (inputs_drifted)
    make_analysis("Drifted task")
    _fail_task(client, runner, error="Inputs changed.", reason="inputs_drifted")

    # 5) Restricted exploration task (Alice-only; Bob MUST NOT see it in project outcomes!)
    secret_ws = client.post(
        f"/v1/projects/{project_id}/workspaces",
        headers=alice,
        json={
            "title": "Restricted Outcomes Space",
            "goal": "Private experiments.",
            "visibility": "restricted",
            "member_ids": [],
        },
    ).json()
    secret_cp = _publish_checkpoint(client, alice, secret_ws["id"], "Secret c1")
    make_analysis(
        "Restricted accepted task", workspace_id=secret_ws["id"], checkpoint_id=secret_cp["id"]
    )
    t_secret = _complete_task(
        client,
        runner,
        evidence={
            "provider": "openai",
            "model": "m1",
            "input_tokens": 9000,
            "output_tokens": 1000,
            "cost_usd": 1.50,
        },
    )
    client.post(
        f"/v1/tasks/{t_secret['id']}/review",
        headers={**alice, "If-Match": str(t_secret["version"])},
        json={"status": "accepted", "note": "Private accept", "criteria": []},
    ).raise_for_status()

    # Check Bob's outcomes (ONLY visible exploration ws_id!)
    bob_res = client.get(f"/v1/projects/{project_id}/outcomes?days=30", headers=bob)
    assert bob_res.status_code == 200, bob_res.text
    bob_out = bob_res.json()
    assert bob_out["visible_explorations"] == 1
    assert bob_out["tasks"] == {
        "total": 10,
        "succeeded": 3,
        "accepted": 1,
        "changes_requested": 1,
        "awaiting_review": 1,
        "failed": 6,
        "cancelled": 1,
        "reconciling": 0,
        "active": 0,
    }
    # 10 finished tasks: 9 had 1 attempt, 1 cancelled-while-queued had 0 attempts -> 9/10 = 0.9
    assert bob_out["attempts_per_task"] == 0.9
    # Median of [100.0, 300.0] = 200.0
    assert bob_out["median_time_to_decision_seconds"] == 200.0
    assert bob_out["failure_classes"] == {
        "model_budget": 1,
        "model_error": 1,
        "incomplete_ledger": 1,
        "acp_policy_violation": 1,
        "acp_unsafe_inputs": 0,
        "acp_inputs_too_large": 0,
        "acp_auth_required": 0,
        "lease_reconciled": 1,
        "cancelled": 1,
        "validation_failed": 1,
        "other": 1,
    }
    # Honest usage: ONLY visible tasks counted (NOT the $1.50 / 9000-token restricted task!)
    assert bob_out["usage"]["input_tokens"] == 800  # 500 + 300
    assert bob_out["usage"]["output_tokens"] == 300  # 200 + 100
    assert bob_out["usage"]["cost_usd"] == 0.02  # only t_accepted reported cost
    assert bob_out["usage"]["incomplete_usage"] is True
    assert bob_out["usage"]["unreported_tasks"] == 8  # 9 evaluated tasks - 1 fully reported
    assert len(bob_out["by_agent"]) == 1
    assert bob_out["by_agent"][0]["agent_id"] == agent_id
    assert bob_out["by_agent"][0]["tasks"]["accepted"] == 1

    # Alice sees BOTH explorations (including the restricted accepted task + its $1.50 usage)
    alice_out = client.get(f"/v1/projects/{project_id}/outcomes?days=30", headers=alice).json()
    assert alice_out["visible_explorations"] == 2
    assert alice_out["tasks"]["total"] == 11
    assert alice_out["tasks"]["accepted"] == 2
    assert alice_out["usage"]["input_tokens"] == 9800
    assert alice_out["usage"]["cost_usd"] == 1.52

    # workspace_id filter: Bob gets 404 on restricted workspace, 200 on visible workspace
    assert (
        client.get(
            f"/v1/projects/{project_id}/outcomes?workspace_id={secret_ws['id']}", headers=bob
        ).status_code
        == 404
    )
    alice_secret_only = client.get(
        f"/v1/projects/{project_id}/outcomes?workspace_id={secret_ws['id']}", headers=alice
    ).json()
    assert alice_secret_only["tasks"]["total"] == 1
    assert alice_secret_only["tasks"]["accepted"] == 1
    assert alice_secret_only["usage"]["incomplete_usage"] is False
    assert alice_secret_only["usage"]["cost_usd"] == 1.5

    # Outsider -> 404
    outsider = register(client, "outcomes-outsider")
    assert (
        client.get(f"/v1/projects/{project_id}/outcomes", headers=outsider["headers"]).status_code
        == 404
    )

    # CLI: markov project outcomes (both --json and text with >= lower-bound usage)
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["bob"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli-outcomes"))
    cli_json = CliRunner().invoke(
        cli_app,
        ["project", "outcomes", "--project", project_id, "--days", "30", "--json"],
    )
    assert cli_json.exit_code == 0, cli_json.output
    cli_data = json.loads(cli_json.output)
    assert cli_data["tasks"]["accepted"] == 1
    assert cli_data["usage"]["cost_usd"] == 0.02

    cli_text = CliRunner().invoke(
        cli_app,
        ["project", "outcomes", "--project", project_id, "--days", "30"],
    )
    assert cli_text.exit_code == 0, cli_text.output
    assert "≥" in cli_text.output
    assert "incomplete_ledger" in cli_text.output
    assert "acp_policy_violation" in cli_text.output


def test_outcomes_never_invents_zero_cost_when_usage_unreported(
    client, team, http_server, tmp_path, monkeypatch
):
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    runner = enroll(client, team)

    req = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Unpriced model call",
            "body": "Analyze with no pricing configured.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    )
    assert req.status_code == 201
    _complete_task(
        client,
        runner,
        evidence={
            "provider": "openai",
            "model": "local-vllm",
            "input_tokens": 420,
            "output_tokens": 180,
            "cost_usd": None,
        },
    )

    out = client.get(f"/v1/projects/{project_id}/outcomes", headers=alice).json()
    assert out["usage"]["input_tokens"] == 420
    assert out["usage"]["output_tokens"] == 180
    assert out["usage"]["cost_usd"] is None
    assert out["usage"]["incomplete_usage"] is True
    assert out["usage"]["unreported_tasks"] == 1

    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli-unpriced"))
    cli_text = CliRunner().invoke(cli_app, ["project", "outcomes", "--project", project_id])
    assert cli_text.exit_code == 0, cli_text.output
    assert "cost unreported" in cli_text.output
    assert "$0.0000" not in cli_text.output


def test_outcomes_remaining_acp_classes_window_and_removed_member(client, team, database):
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    agent_id = team["agent"]["id"]
    runner = enroll(client, team)

    for reason in ("acp_unsafe_inputs", "acp_inputs_too_large", "acp_auth_required"):
        r = client.post(
            f"/v1/workspaces/{ws_id}/requests",
            headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
            json={
                "title": f"Task {reason}",
                "body": "Test ACP failure classification.",
                "checkpoint_id": cp_id,
                "target_kind": "agent",
                "target_id": agent_id,
                "kind": "analysis",
            },
        )
        assert r.status_code == 201
        _fail_task(client, runner, error=f"Failed with {reason}", reason=reason)

    # Backdate one task by 45 days to test ?days= window filtering
    with database.session(write=True) as db:
        oldest = db.scalar(
            select(Task).where(Task.workspace_id == ws_id).order_by(Task.created_at.asc()).limit(1)
        )
        assert oldest is not None
        oldest.created_at = time.time() - 45 * 86400

    recent = client.get(f"/v1/projects/{project_id}/outcomes?days=30", headers=alice).json()
    assert recent["tasks"]["total"] == 2
    wider = client.get(f"/v1/projects/{project_id}/outcomes?days=90", headers=alice).json()
    assert wider["tasks"]["total"] == 3
    assert wider["failure_classes"]["acp_unsafe_inputs"] == 1
    assert wider["failure_classes"]["acp_inputs_too_large"] == 1
    assert wider["failure_classes"]["acp_auth_required"] == 1

    # Removed member loses access to outcomes (404)
    client.delete(
        f"/v1/projects/{project_id}/members/{team['bob']['user']['id']}", headers=alice
    ).raise_for_status()
    assert client.get(f"/v1/projects/{project_id}/outcomes", headers=bob).status_code == 404


def test_agent_audit_query_count_bounded_with_unrelated_events(client, team, database):
    """Regression test for Medium #5: agent_audit must not run N+1 can_see_workspace queries."""
    alice = team["alice"]["headers"]
    agent_id = team["agent"]["id"]

    # Seed 100 unrelated workspace events in the same project
    with database.session(write=True) as db:
        counter = db.get(EventSeq, 1)
        top = counter.value if counter else int(db.scalar(select(func.max(Event.seq))) or 0)
        rows = [
            {
                "id": new_id(),
                "created_at": time.time(),
                "tenant_id": team["project"]["tenant_id"],
                "project_id": team["project"]["id"],
                "workspace_id": team["workspace"]["id"],
                "seq": top + idx,
                "actor_kind": "human",
                "actor_id": team["alice"]["user"]["id"],
                "kind": "message.created",
                "summary": f"Unrelated discussion event {idx}",
                "refs": {},
            }
            for idx in range(1, 101)
        ]
        if counter is None:
            db.add(EventSeq(id=1, value=top + len(rows)))
        else:
            counter.value = top + len(rows)
        db.execute(insert(Event), rows)

    statements: list[str] = []

    def count_sql(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(database.engine, "before_cursor_execute", count_sql)
    try:
        res = client.get(f"/v1/agents/{agent_id}/audit?limit=1", headers=alice)
        assert res.status_code == 200, res.text
        assert len(res.json()["entries"]) == 1
    finally:
        event.remove(database.engine, "before_cursor_execute", count_sql)

    assert len(statements) < 25, f"Expected < 25 SQL statements, ran {len(statements)}"


def test_agent_audit_counts_rerequested_expired_approvals(client, team, database):
    """Regression test for Medium #6: re-requesting an expired approval increments approvals_requested."""
    alice = team["alice"]["headers"]
    agent_id = team["agent"]["id"]

    client.patch(
        f"/v1/agents/{agent_id}", headers=alice, json={"policy": "manual"}
    ).raise_for_status()
    task = create_request(client, team, title="Approval that expires before claim").json()["task"]
    assert task["status"] == "approval_required"
    approval_id = task["approval"]["id"]

    # Approve it, then expire it before the runner attempts to claim
    client.post(
        f"/v1/approvals/{approval_id}/resolve",
        headers=alice,
        json={"approved": True, "manifest_sha256": task["manifest_sha256"], "note": "Initial"},
    ).raise_for_status()
    with database.session(write=True) as db:
        approval = db.get(Approval, approval_id)
        assert approval is not None
        approval.expires_at = time.time() - 60

    runner = enroll(client, team, name="Re-approval runner")
    claimed = claim(client, runner)
    assert claimed["task"] is None  # Expired approval triggers a second approval.requested event

    audit = client.get(f"/v1/agents/{agent_id}/audit", headers=alice).json()
    assert audit["summary"]["approvals_requested"] == 2


def test_outcomes_first_decision_uses_committed_sequence_order(client, team, database):
    """Regression test for Medium #6: first-decision time follows committed Event.seq order."""
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    runner = enroll(client, team)

    req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Out-of-order clock test",
            "body": "Review twice.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    )
    assert req.status_code == 201
    completed = _complete_task(client, runner)
    rev1 = client.post(
        f"/v1/tasks/{completed['id']}/review",
        headers={**alice, "If-Match": str(completed["version"])},
        json={"status": "changes_requested", "note": "First committed review", "criteria": []},
    )
    assert rev1.status_code == 200
    rev2 = client.post(
        f"/v1/tasks/{completed['id']}/review",
        headers={**alice, "If-Match": str(rev1.json()["version"])},
        json={"status": "accepted", "note": "Second committed review", "criteria": []},
    )
    assert rev2.status_code == 200

    with database.session(write=True) as db:
        task_row = db.get(Task, completed["id"])
        assert task_row is not None
        task_row.finished_at = 2_000_000.0
        revs = list(
            db.scalars(
                select(Event)
                .where(
                    Event.workspace_id == ws_id,
                    Event.kind == "result.reviewed",
                    Event.refs["task_id"].as_string() == completed["id"],
                )
                .order_by(Event.seq.asc())
            )
        )
        assert len(revs) == 2
        revs[0].created_at = 2_000_250.0  # first committed review: +250s
        revs[1].created_at = 2_000_010.0  # second committed review with drifted backward clock

    out = client.get(f"/v1/projects/{project_id}/outcomes", headers=alice).json()
    assert out["median_time_to_decision_seconds"] == 250.0


def test_outcomes_usage_safe_numeric_overflow_tiny_cost_and_floor_rounding(
    client, team, database, http_server, tmp_path, monkeypatch
):
    """Regression tests for Medium #4: huge ints, float overflow, tiny costs, and floored >= display."""
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    agent_id = team["agent"]["id"]
    runner = enroll(client, team)

    def submit_with_cost(title: str, cost: float | None) -> dict:
        r = client.post(
            f"/v1/workspaces/{ws_id}/requests",
            headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
            json={
                "title": title,
                "body": "Usage edge test.",
                "checkpoint_id": cp_id,
                "target_kind": "agent",
                "target_id": agent_id,
                "kind": "analysis",
            },
        )
        assert r.status_code == 201
        return _complete_task(
            client,
            runner,
            evidence={
                "provider": "openai",
                "model": "m1",
                "input_tokens": 10,
                "output_tokens": 5,
                "cost_usd": cost,
            },
        )

    # 1) Small positive cost ($0.0000004) must NOT be rounded down to 0.0
    t_tiny = submit_with_cost("Tiny cost", 0.0000004)
    tiny_out = client.get(f"/v1/projects/{project_id}/outcomes", headers=alice).json()
    assert tiny_out["usage"]["cost_usd"] == 4e-07
    assert tiny_out["usage"]["incomplete_usage"] is False

    # 2) Lower-bound >= formatting floors downward — never overstates ($0.00006 or $0.0000999999996 != >= $0.0001)
    assert _format_cost(0.00006, lower_bound=True) == "≥ $0.000060"
    assert _format_cost(0.0000999999996, lower_bound=True) == "≥ $0.000099"
    assert _format_cost(0.00019, lower_bound=True) == "≥ $0.0001"
    assert _format_cost(0.0000004, lower_bound=True) == "≥ $0.00000040"
    assert _format_cost(0.0000004, lower_bound=False) != "$0.0000"
    # Huge float 1e308 must never trigger decimal.InvalidOperation in CLI
    assert _format_cost(1e308, lower_bound=True) == "cost unreported"
    assert _format_cost(1e308, lower_bound=False) == "cost unreported"

    # End-to-end check with $0.0000999999996 + 1 unreported task: server must NOT round up to 0.0001
    submit_with_cost(
        "Near-boundary cost", 0.0000995999996
    )  # 0.0000004 + 0.0000995999996 = 0.0000999999996
    submit_with_cost("Unreported cost", None)
    boundary_out = client.get(f"/v1/projects/{project_id}/outcomes", headers=alice).json()
    assert boundary_out["usage"]["incomplete_usage"] is True
    assert boundary_out["usage"]["cost_usd"] is not None
    assert boundary_out["usage"]["cost_usd"] < 0.0001
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli-floor"))
    cli_res = CliRunner().invoke(cli_app, ["project", "outcomes", "--project", project_id])
    assert cli_res.exit_code == 0, cli_res.output
    assert "≥ $0.000099" in cli_res.output
    assert "≥ $0.0001" not in cli_res.output

    # 3) Huge integer (10**400) in stored Evidence.details must never raise OverflowError
    with database.session(write=True) as db:
        ev_row = db.scalar(select(Evidence).where(Evidence.task_id == t_tiny["id"]))
        assert ev_row is not None
        ev_row.details = {**ev_row.details, "cost_usd": 10**400}
    huge_res = client.get(f"/v1/projects/{project_id}/outcomes", headers=alice)
    assert huge_res.status_code == 200, huge_res.text
    assert huge_res.json()["usage"]["incomplete_usage"] is True

    # 4) Single extreme float (1e308 > 1e12 ceiling) is treated as unreported rather than overflowing
    t_huge = submit_with_cost("Extreme float 1e308", 1e308)
    assert t_huge["id"]
    # Also test summing two sane costs that exceed the 1e12 ceiling -> cost_usd=None, incomplete_usage=True
    submit_with_cost("Ceiling half 1", 7e11)
    submit_with_cost("Ceiling half 2", 7e11)
    inf_res = client.get(f"/v1/projects/{project_id}/outcomes", headers=alice)
    assert inf_res.status_code == 200, inf_res.text
    inf_usage = inf_res.json()["usage"]
    assert inf_usage["cost_usd"] is None
    assert inf_usage["incomplete_usage"] is True


def test_outcomes_can_audit_tracks_agent_owner_membership(client, team):
    """Regression test for Medium #9: by_agent[].can_audit reflects active owner membership."""
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    project_id = team["project"]["id"]

    bob_agent = client.post(
        "/v1/agents",
        headers=bob,
        json={
            "project_id": project_id,
            "name": "Bob agent",
            "handle": "bob-agent",
            "execution_mode": "connector",
        },
    ).json()
    bob_enrollment = client.post(f"/v1/agents/{bob_agent['id']}/enrollments", headers=bob).json()
    bob_enrolled = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": bob_enrollment["enrollment_token"],
            "name": "Bob runner",
            "platform": "Linux",
            "adapter": "openai",
        },
    ).json()
    bob_runner = {
        "runner": bob_enrolled["runner"],
        "token": bob_enrolled["token"],
        "headers": {"Authorization": f"Bearer {bob_enrolled['token']}"},
    }
    req = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Bob agent task",
            "body": "Run analysis.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": bob_agent["id"],
            "kind": "analysis",
        },
    )
    assert req.status_code == 201
    _complete_task(client, bob_runner)

    before = {
        row["agent_id"]: row["can_audit"]
        for row in client.get(f"/v1/projects/{project_id}/outcomes", headers=alice).json()[
            "by_agent"
        ]
    }
    assert before[team["agent"]["id"]] is True
    assert before[bob_agent["id"]] is True

    # Remove Bob from the project -> Bob's historical agent still appears, with can_audit=False
    client.delete(
        f"/v1/projects/{project_id}/members/{team['bob']['user']['id']}", headers=alice
    ).raise_for_status()
    after = {
        row["agent_id"]: row["can_audit"]
        for row in client.get(f"/v1/projects/{project_id}/outcomes", headers=alice).json()[
            "by_agent"
        ]
    }
    assert after[team["agent"]["id"]] is True
    assert after[bob_agent["id"]] is False
    assert client.get(f"/v1/agents/{bob_agent['id']}/audit", headers=alice).status_code == 404


def test_cli_escapes_rich_markup_in_audit_and_outcomes(
    client, team, http_server, tmp_path, monkeypatch
):
    """Regression test for Low #10: bracketed text in titles/summaries renders literally."""
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    ws = client.post(
        f"/v1/projects/{project_id}/workspaces",
        headers=alice,
        json={"title": "[red]Literal[/red] exploration", "goal": "Test Rich escaping."},
    ).json()
    cp = _publish_checkpoint(client, alice, ws["id"], "Literal c1")
    req = client.post(
        f"/v1/workspaces/{ws['id']}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "[bold]Bracketed[/bold] task",
            "body": "Test markup safety.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    )
    assert req.status_code == 201

    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli-markup"))
    monkeypatch.setenv("COLUMNS", "200")

    audit_res = CliRunner().invoke(cli_app, ["agent", "audit", team["agent"]["id"]])
    assert audit_res.exit_code == 0, audit_res.output
    assert "[red]Literal[/red]" in audit_res.output
    assert "[bold]Bracketed[/bold]" in audit_res.output

    outcomes_res = CliRunner().invoke(cli_app, ["project", "outcomes", "--project", project_id])
    assert outcomes_res.exit_code == 0, outcomes_res.output
    assert "Tasks created in the last 30 days" in outcomes_res.output


def test_inbox_digest_offset_pagination_past_100_items(client, team, database):
    """Regression test for Medium #2: offset + bucket pagination traverses >100 open items."""
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    total_seeded = 135

    with database.session(write=True) as db:
        counter = db.get(EventSeq, 1)
        top = counter.value if counter else int(db.scalar(select(func.max(Event.seq))) or 0)
        events = []
        items = []
        base_ts = time.time() - 500
        for idx in range(1, total_seeded + 1):
            ev_id = new_id()
            events.append(
                {
                    "id": ev_id,
                    "created_at": base_ts + idx,
                    "tenant_id": team["project"]["tenant_id"],
                    "project_id": project_id,
                    "workspace_id": ws_id,
                    "seq": top + idx,
                    "actor_kind": "human",
                    "actor_id": team["bob"]["user"]["id"],
                    "kind": "message.created",
                    "summary": f"Digest pagination notice {idx}",
                    "refs": {},
                }
            )
            items.append(
                {
                    "id": new_id(),
                    "created_at": base_ts + idx,
                    "tenant_id": team["project"]["tenant_id"],
                    "project_id": project_id,
                    "workspace_id": ws_id,
                    "recipient_kind": "human",
                    "recipient_id": team["alice"]["user"]["id"],
                    "event_id": ev_id,
                    "kind": "mention",
                    "title": f"Digest pagination notice {idx}",
                    "refs": {},
                }
            )
        if counter is None:
            db.add(EventSeq(id=1, value=top + total_seeded))
        else:
            counter.value = top + total_seeded
        db.execute(insert(Event), events)
        db.execute(insert(InboxItem), items)

    collected_ids: list[str] = []
    offset: int | None = 0
    pages = 0
    while offset is not None:
        res = client.get(
            f"/v1/inbox/digest?bucket=fyi&offset={offset}&limit=50",
            headers=alice,
        )
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["fyi"]["count"] == total_seeded
        assert data["fyi"]["offset"] == offset
        # Non-selected buckets omit items while keeping accurate counts
        assert data["needs_approval"]["items"] == []
        collected_ids.extend(item["id"] for item in data["fyi"]["items"])
        offset = data["fyi"]["next_offset"]
        pages += 1

    assert pages == 3
    assert len(collected_ids) == total_seeded
    assert len(set(collected_ids)) == total_seeded


def test_500_visible_and_500_hidden_workspaces_sqlite_variable_limit(client, team, database):
    """Regression test for Medium #3: 500 visible + 500 hidden workspaces never hit SQLite's 999 var limit."""
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    project_id = team["project"]["id"]
    tenant_id = team["project"]["tenant_id"]
    agent_id = team["agent"]["id"]

    now = time.time()
    visible_batch = [
        {
            "id": new_id(),
            "created_at": now,
            "updated_at": now,
            "tenant_id": tenant_id,
            "project_id": project_id,
            "owner_id": team["alice"]["user"]["id"],
            "title": f"Visible space {i}",
            "goal": "Public goal",
            "status": "exploring",
            "visibility": "project",
            "member_ids": [],
            "tags": [],
            "version": 1,
            "checkpoint_seq": 0,
        }
        for i in range(500)
    ]
    hidden_batch = [
        {
            "id": new_id(),
            "created_at": now,
            "updated_at": now,
            "tenant_id": tenant_id,
            "project_id": project_id,
            "owner_id": team["alice"]["user"]["id"],
            "title": f"Hidden secret space {i}",
            "goal": "Restricted goal",
            "status": "exploring",
            "visibility": "restricted",
            "member_ids": [],
            "tags": [],
            "version": 1,
            "checkpoint_seq": 0,
        }
        for i in range(500)
    ]
    with database.session(write=True) as db:
        db.execute(insert(Workspace), visible_batch + hidden_batch)

    # Create one visible task and one hidden task to confirm counts stay exact and leak-free
    runner = enroll(client, team)
    req_vis = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Scale visible task",
            "body": "Visible work.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": agent_id,
            "kind": "analysis",
        },
    )
    assert req_vis.status_code == 201
    _complete_task(client, runner, summary="Visible done.")

    hidden_ws_id = hidden_batch[0]["id"]
    hidden_cp = _publish_checkpoint(client, alice, hidden_ws_id, "Hidden c1")
    req_hid = client.post(
        f"/v1/workspaces/{hidden_ws_id}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Scale hidden secret task",
            "body": "Secret work.",
            "checkpoint_id": hidden_cp["id"],
            "target_kind": "agent",
            "target_id": agent_id,
            "kind": "analysis",
        },
    )
    assert req_hid.status_code == 201
    _complete_task(client, runner, summary="Hidden done.")

    # All three endpoints MUST succeed on SQLite with 501 visible + 500 hidden workspaces!
    audit_res = client.get(f"/v1/agents/{agent_id}/audit?limit=20", headers=bob)
    assert audit_res.status_code == 200, audit_res.text
    audit_data = audit_res.json()
    assert audit_data["summary"]["tasks"]["total"] == 1
    assert "Hidden secret" not in json.dumps(audit_data)

    outcomes_res = client.get(f"/v1/projects/{project_id}/outcomes?days=30", headers=bob)
    assert outcomes_res.status_code == 200, outcomes_res.text
    outcomes_data = outcomes_res.json()
    assert outcomes_data["visible_explorations"] == 501
    assert outcomes_data["tasks"]["total"] == 1

    digest_res = client.get("/v1/inbox/digest", headers=bob)
    assert digest_res.status_code == 200, digest_res.text
    assert "Hidden secret" not in json.dumps(digest_res.json())


def test_outcomes_can_audit_matches_agent_access_for_inactive_owner(client, team, database):
    """Regression test for Low #5: inactive owner has can_audit=False AND audit returns 404."""
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    project_id = team["project"]["id"]

    bob_agent = client.post(
        "/v1/agents",
        headers=bob,
        json={
            "project_id": project_id,
            "name": "Bob inactive-owner agent",
            "handle": "bob-inactive-agent",
            "execution_mode": "connector",
        },
    ).json()
    bob_enrollment = client.post(f"/v1/agents/{bob_agent['id']}/enrollments", headers=bob).json()
    bob_enrolled = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": bob_enrollment["enrollment_token"],
            "name": "Bob runner",
            "platform": "Linux",
            "adapter": "openai",
        },
    ).json()
    bob_runner = {
        "runner": bob_enrolled["runner"],
        "token": bob_enrolled["token"],
        "headers": {"Authorization": f"Bearer {bob_enrolled['token']}"},
    }
    req = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Task before owner deactivation",
            "body": "Run analysis.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": bob_agent["id"],
            "kind": "analysis",
        },
    )
    assert req.status_code == 201
    _complete_task(client, bob_runner)

    # Active owner: can_audit is True and /audit returns 200
    assert client.get(f"/v1/agents/{bob_agent['id']}/audit", headers=alice).status_code == 200

    # Deactivate Bob's User account directly (leaving ProjectMember.active=True)
    with database.session(write=True) as db:
        bob_user = db.get(User, team["bob"]["user"]["id"])
        assert bob_user is not None
        bob_user.active = False

    by_agent = {
        row["agent_id"]: row["can_audit"]
        for row in client.get(f"/v1/projects/{project_id}/outcomes", headers=alice).json()[
            "by_agent"
        ]
    }
    assert by_agent[bob_agent["id"]] is False
    assert client.get(f"/v1/agents/{bob_agent['id']}/audit", headers=alice).status_code == 404
    assert by_agent[team["agent"]["id"]] is True
    assert client.get(f"/v1/agents/{team['agent']['id']}/audit", headers=alice).status_code == 200


def test_inbox_digest_excludes_expired_approvals_from_actionable_needs_approval(
    client, team, database
):
    """Expired approvals must not count as actionable in Needs approval while keeping history intact."""
    alice = team["alice"]["headers"]
    agent_id = team["agent"]["id"]

    client.patch(
        f"/v1/agents/{agent_id}", headers=alice, json={"policy": "manual"}
    ).raise_for_status()
    expired_task = create_request(client, team, title="Approval that expires").json()["task"]
    fresh_task = create_request(client, team, title="Approval still valid").json()["task"]
    assert expired_task["status"] == "approval_required"
    assert fresh_task["status"] == "approval_required"

    before = client.get("/v1/inbox/digest", headers=alice).json()
    assert before["needs_approval"]["count"] == 2
    assert before["totals"]["actionable"] == 2

    # Expire only the first approval while leaving its historical inbox item intact.
    with database.session(write=True) as db:
        approval = db.get(Approval, expired_task["approval"]["id"])
        assert approval is not None
        approval.expires_at = time.time() - 60

    after = client.get("/v1/inbox/digest", headers=alice).json()
    assert after["needs_approval"]["count"] == 1
    assert [item["refs"]["task_id"] for item in after["needs_approval"]["items"]] == [
        fresh_task["id"]
    ]
    assert after["totals"]["actionable"] == 1
    assert after["totals"]["open"] == before["totals"]["open"]
    assert any(
        item["kind"] == "approval" and item["refs"].get("task_id") == expired_task["id"]
        for item in after["fyi"]["items"]
    )

    # Historical InboxItem record remains untouched (unresolved) in /v1/inbox.
    flat = client.get("/v1/inbox", headers=alice).json()
    expired_flat = [
        item
        for item in flat
        if item["kind"] == "approval" and item["refs"].get("task_id") == expired_task["id"]
    ]
    assert len(expired_flat) == 1
    assert expired_flat[0]["resolved_at"] is None
