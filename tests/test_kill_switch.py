"""Integration tests for Issue #92: instant audited agent suspension and project emergency kill switch."""

from __future__ import annotations

import asyncio
import json
import time
import uuid

from conftest import register
from sqlalchemy import event as sa_event
from sqlalchemy import select
from test_execution import claim, enroll
from test_studio_campaigns import campaign as create_science_campaign
from test_studio_facilities import facility_plan, prepared_job
from test_studio_pairings import paired
from typer.testing import CliRunner

from markov.cli import app as cli_app
from markov.models import (
    Approval,
    Attempt,
    BudgetReservation,
    Campaign,
    Credential,
    Enrollment,
    Event,
    FacilityJob,
    InboxItem,
    Pairing,
    Project,
    ProjectMember,
    ResearchRun,
    RunAttempt,
    Runner,
    StandingRequest,
    Task,
    WorkRequest,
)
from markov.research_execution import expire_run_leases
from markov.runner import OutboundRunner
from markov.schemas import ResultPayload
from markov.standing import evaluate_standing_requests
from markov.tasks import claim_task, expire_leases


def _create_agent(
    client,
    headers: dict,
    project_id: str,
    handle: str,
    *,
    name: str | None = None,
    execution_mode: str = "hosted",
    policy: str = "auto",
) -> dict:
    response = client.post(
        "/v1/agents",
        headers=headers,
        json={
            "project_id": project_id,
            "name": name or handle.replace("-", " ").title(),
            "handle": handle,
            "execution_mode": execution_mode,
            "policy": policy,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _enroll_for(client, headers: dict, agent_id: str, *, name: str = "Runner") -> dict:
    enrollment = client.post(f"/v1/agents/{agent_id}/enrollments", headers=headers)
    assert enrollment.status_code == 201, enrollment.text
    enrolled = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": enrollment.json()["enrollment_token"],
            "name": name,
            "platform": "Linux test",
            "adapter": "openai",
        },
    )
    assert enrolled.status_code == 201, enrolled.text
    body = enrolled.json()
    return {
        "runner": body["runner"],
        "token": body["token"],
        "headers": {"Authorization": f"Bearer {body['token']}"},
    }


def _file_task(
    client,
    headers: dict,
    workspace_id: str,
    checkpoint_id: str,
    agent_id: str,
    title: str,
) -> dict:
    response = client.post(
        f"/v1/workspaces/{workspace_id}/requests",
        headers={**headers, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": title,
            "body": f"Execute bounded analysis for {title}.",
            "checkpoint_id": checkpoint_id,
            "target_kind": "agent",
            "target_id": agent_id,
            "kind": "analysis",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _create_standing_rule(
    client,
    headers: dict,
    workspace_id: str,
    *,
    target_id: str,
    title: str,
    peer_agent_id: str | None = None,
    gap_finder_agent_id: str | None = None,
    roundtable_agent_ids: list[str] | None = None,
) -> dict:
    template: dict = {
        "title": title,
        "body": f"Standing rule check: {title}",
        "target_id": target_id,
        "kind": "analysis",
    }
    if peer_agent_id is not None:
        template["peer_agent_id"] = peer_agent_id
    if gap_finder_agent_id is not None:
        template["gap_finder_agent_id"] = gap_finder_agent_id
    if roundtable_agent_ids is not None:
        template["roundtable_agent_ids"] = roundtable_agent_ids
    response = client.post(
        f"/v1/workspaces/{workspace_id}/standing-requests",
        headers=headers,
        json={
            "trigger": {"kind": "checkpoint_published"},
            "template": template,
            "max_firings": 3,
            "lifetime_days": 7,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _publish_checkpoint(client, headers: dict, workspace_id: str, title: str = "Snapshot") -> dict:
    draft = client.post(
        f"/v1/workspaces/{workspace_id}/checkpoint-drafts",
        headers=headers,
        json={
            "title": title,
            "summary": "Shared test snapshot.",
            "files": [{"path": "notes.md", "content": "# Notes\nEvidence.\n"}],
        },
    )
    assert draft.status_code == 201, draft.text
    draft_data = draft.json()["draft"]
    pub = client.post(
        f"/v1/checkpoint-drafts/{draft_data['id']}/publish",
        headers=headers,
        json={"manifest_sha256": draft_data["manifest_sha256"]},
    )
    assert pub.status_code == 200, pub.text
    return pub.json()


# ---------------------------------------------------------------------------
# 1. Agent suspend: full effects, standing-request seats, reconciliation, redaction
# ---------------------------------------------------------------------------


def test_agent_suspend_stops_runners_tasks_approvals_standing_rules_and_audits(
    client, team, database
):
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    agent_id = team["agent"]["id"]

    # Enroll runner + create a dangling unused enrollment token for the connector agent.
    runner = enroll(client, team, name="Primary connector")
    pending_enrollment = client.post(f"/v1/agents/{agent_id}/enrollments", headers=alice)
    assert pending_enrollment.status_code == 201
    pending_token = pending_enrollment.json()["enrollment_token"]

    # 1) Running task (claimed by runner) -> must become cancellation_requested with attempt intact
    running_req = _file_task(client, alice, ws_id, cp_id, agent_id, "Running analysis")
    claimed = claim(client, runner)
    assert claimed["task"]["id"] == running_req["task"]["id"]
    running_task_id = claimed["task"]["id"]
    running_attempt_id = claimed["attempt"]["id"]

    # 2) Queued task -> must be cancelled immediately
    queued_req = _file_task(client, alice, ws_id, cp_id, agent_id, "Queued analysis")
    queued_task_id = queued_req["task"]["id"]

    # 3) Approval-required task -> must be cancelled immediately AND approval resolved cleanly
    assert (
        client.patch(f"/v1/agents/{agent_id}", headers=alice, json={"policy": "manual"}).status_code
        == 200
    )
    approval_req = _file_task(client, alice, ws_id, cp_id, agent_id, "Manual approval analysis")
    approval_task_id = approval_req["task"]["id"]
    approval_id = approval_req["task"]["approval"]["id"]
    approval_hash = approval_req["task"]["manifest_sha256"]
    assert approval_req["task"]["status"] == "approval_required"
    assert approval_req["task"]["approval"]["status"] == "pending"

    # 4) Active standing request naming this connector agent as target
    rule_connector = _create_standing_rule(
        client, alice, ws_id, target_id=agent_id, title="Target connector check"
    )

    # 5) Unrelated active standing request naming another agent -> must stay active!
    other_agent = _create_agent(client, alice, project_id, "alice-other", execution_mode="hosted")
    rule_unrelated = _create_standing_rule(
        client, alice, ws_id, target_id=other_agent["id"], title="Unrelated standing rule"
    )

    # Suspend with a secret embedded in the reason -> must be redacted everywhere!
    leaked_secret = "sk-liveSecretToken1234567890abcdefghijklmnop"
    raw_reason = f"  Compromised runner credential {leaked_secret} rotated immediately  "
    resp = client.post(
        f"/v1/agents/{agent_id}/suspend",
        headers=alice,
        json={"reason": raw_reason},
    )
    assert resp.status_code == 200, resp.text
    receipt = resp.json()

    assert receipt["agent"]["id"] == agent_id
    assert receipt["agent"]["paused"] is True
    assert "stats" not in receipt["agent"]  # never leaks historical counts across restricted spaces
    assert receipt["revoked_runners"] == 1
    assert receipt["cancelled_tasks"] == 2  # queued + approval_required
    assert receipt["cancellation_requested_tasks"] == 1  # running
    assert receipt["paused_standing_requests"] == 1
    assert receipt["event_id"]
    assert leaked_secret not in receipt["reason"]
    assert "[REDACTED CREDENTIAL]" in receipt["reason"]
    assert receipt["reason"] == receipt["reason"].strip()

    # Runner heartbeat and claim MUST fail with 401/403 after revocation
    hb = client.post(f"/v1/runners/{runner['runner']['id']}/heartbeat", headers=runner["headers"])
    assert hb.status_code in {401, 403}
    cl = client.post(f"/v1/runners/{runner['runner']['id']}/claim", headers=runner["headers"])
    assert cl.status_code in {401, 403}

    # Pending enrollment token was invalidated too
    re_enroll = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": pending_token,
            "name": "Late runner",
            "platform": "Linux",
            "adapter": "openai",
        },
    )
    assert re_enroll.status_code == 401

    # Verify DB state: runner revoked, credentials revoked, tasks & approvals updated, attempt preserved
    with database.session() as db:
        db_runner = db.get(Runner, runner["runner"]["id"])
        assert db_runner is not None and db_runner.status == "revoked"
        creds = list(
            db.scalars(select(Credential).where(Credential.runner_id == runner["runner"]["id"]))
        )
        assert creds and all(c.revoked_at is not None for c in creds)
        enr = db.scalar(select(Enrollment).where(Enrollment.agent_id == agent_id))
        assert enr is not None and enr.used is True

        t_queued = db.get(Task, queued_task_id)
        assert t_queued is not None and t_queued.status == "cancelled"
        assert t_queued.finished_at is not None
        assert t_queued.error and leaked_secret not in t_queued.error
        wr_queued = db.get(WorkRequest, t_queued.request_id)
        assert wr_queued is not None and wr_queued.status == "cancelled"

        t_approval = db.get(Task, approval_task_id)
        assert t_approval is not None and t_approval.status == "cancelled"
        assert t_approval.finished_at is not None
        wr_approval = db.get(WorkRequest, t_approval.request_id)
        assert wr_approval is not None and wr_approval.status == "cancelled"
        db_approval = db.get(Approval, approval_id)
        assert db_approval is not None
        assert db_approval.status == "cancelled"
        assert db_approval.decided_at is not None
        assert leaked_secret not in db_approval.note
        open_approval_inbox = list(
            db.scalars(
                select(InboxItem).where(
                    InboxItem.workspace_id == ws_id,
                    InboxItem.resolved_at.is_(None),
                    InboxItem.refs["task_id"].as_string() == approval_task_id,
                )
            )
        )
        assert open_approval_inbox == []

        t_running = db.get(Task, running_task_id)
        assert t_running is not None and t_running.status == "cancellation_requested"
        assert t_running.finished_at is None
        attempt = db.get(Attempt, running_attempt_id)
        assert attempt is not None and attempt.status == "leased"

        # Standing requests: matching rule paused with redacted reason; unrelated rule still active
        db_rule = db.get(StandingRequest, rule_connector["id"])
        assert db_rule is not None and db_rule.status == "paused"
        assert db_rule.paused_reason == f"Agent @alice-agent suspended: {receipt['reason']}"
        assert leaked_secret not in db_rule.paused_reason
        db_unrelated = db.get(StandingRequest, rule_unrelated["id"])
        assert db_unrelated is not None and db_unrelated.status == "active"

        ev = db.get(Event, receipt["event_id"])
        assert ev is not None
        assert ev.kind == "agent.suspended"
        assert ev.workspace_id is None
        assert leaked_secret not in ev.summary
        assert leaked_secret not in json.dumps(ev.refs)

    # Late approval resolution attempt is cleanly rejected (409)
    late_approve = client.post(
        f"/v1/approvals/{approval_id}/resolve",
        headers=alice,
        json={"approved": True, "manifest_sha256": approval_hash, "note": "Too late"},
    )
    assert late_approve.status_code == 409

    # Reconciliation invariant: once the running attempt's lease expires, expire_leases moves it to reconciling
    with database.session(write=True) as db:
        attempt = db.get(Attempt, running_attempt_id)
        assert attempt is not None
        attempt.expires_at = time.time() - 5
    with database.session(write=True) as db:
        assert expire_leases(db) == 1
    with database.session() as db:
        t_running = db.get(Task, running_task_id)
        assert t_running is not None and t_running.status == "reconciling"

    # Audited event appears in GET /v1/agents/{id}/audit with redacted reason & project-level refs only
    audit = client.get(f"/v1/agents/{agent_id}/audit", headers=alice)
    assert audit.status_code == 200, audit.text
    audit_body = audit.json()
    assert audit_body["agent"]["paused"] is True
    suspended_entries = [e for e in audit_body["entries"] if e["kind"] == "agent.suspended"]
    assert len(suspended_entries) == 1
    entry = suspended_entries[0]
    assert entry["id"] == receipt["event_id"]
    assert leaked_secret not in entry["summary"]
    assert entry["details"] == {
        "agent_id": agent_id,
        "reason": receipt["reason"],
        "revoked_runners": 1,
    }
    # Workspace-scoped task events appear separately for callers who can open that exploration
    assert any(e["kind"] == "task.cancelled" for e in audit_body["entries"])
    assert any(e["kind"] == "task.cancellation_requested" for e in audit_body["entries"])


def test_agent_suspend_pauses_standing_requests_in_all_seats(client, team, database):
    """Pauses standing requests naming the agent as target, challenger, gap-finder, OR roundtable."""
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]

    lead = _create_agent(client, alice, project_id, "seat-lead", execution_mode="hosted")
    target = _create_agent(client, alice, project_id, "seat-target", execution_mode="hosted")
    extra = _create_agent(client, alice, project_id, "seat-extra", execution_mode="hosted")

    # 1) Named as target_id
    r_target = _create_standing_rule(
        client, alice, ws_id, target_id=target["id"], title="As target"
    )
    # 2) Named as challenger (peer_agent_id)
    r_challenger = _create_standing_rule(
        client,
        alice,
        ws_id,
        target_id=lead["id"],
        peer_agent_id=target["id"],
        title="As challenger",
    )
    # 3) Named as gap-finder (gap_finder_agent_id)
    r_gap = _create_standing_rule(
        client,
        alice,
        ws_id,
        target_id=lead["id"],
        gap_finder_agent_id=target["id"],
        title="As gap finder",
    )
    # 4) Named in roundtable_agent_ids
    r_roundtable = _create_standing_rule(
        client,
        alice,
        ws_id,
        target_id=lead["id"],
        roundtable_agent_ids=[extra["id"], target["id"]],
        title="As roundtable",
    )
    # 5) Unrelated rule (does not name target)
    r_other = _create_standing_rule(
        client,
        alice,
        ws_id,
        target_id=lead["id"],
        peer_agent_id=extra["id"],
        title="Does not name target",
    )

    resp = client.post(
        f"/v1/agents/{target['id']}/suspend",
        headers=alice,
        json={"reason": "Model drift audit"},
    )
    assert resp.status_code == 200, resp.text
    receipt = resp.json()
    assert receipt["paused_standing_requests"] == 4
    expected_reason = "Agent @seat-target suspended: Model drift audit"

    with database.session() as db:
        for rule_dict in (r_target, r_challenger, r_gap, r_roundtable):
            rule = db.get(StandingRequest, rule_dict["id"])
            assert rule is not None and rule.status == "paused"
            assert rule.paused_reason == expected_reason
        untouched = db.get(StandingRequest, r_other["id"])
        assert untouched is not None and untouched.status == "active"


def test_agent_suspend_keep_runners_and_reconciling_untouched(client, team, database):
    alice = team["alice"]["headers"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    agent_id = team["agent"]["id"]

    runner = enroll(client, team, name="Keepable runner")
    # Put a task into reconciling state so we verify suspend leaves reconciling untouched
    req = _file_task(client, alice, ws_id, cp_id, agent_id, "Uncertain task")
    claimed = claim(client, runner)
    with database.session(write=True) as db:
        attempt = db.get(Attempt, claimed["attempt"]["id"])
        assert attempt is not None
        attempt.expires_at = time.time() - 10
    with database.session(write=True) as db:
        assert expire_leases(db) == 1

    resp = client.post(
        f"/v1/agents/{agent_id}/suspend",
        headers=alice,
        json={"reason": "Temporary maintenance", "revoke_runners": False},
    )
    assert resp.status_code == 200, resp.text
    receipt = resp.json()
    assert receipt["agent"]["paused"] is True
    assert receipt["revoked_runners"] == 0
    assert receipt["cancelled_tasks"] == 0
    assert receipt["cancellation_requested_tasks"] == 0

    # Reconciling task stayed reconciling
    with database.session() as db:
        t = db.get(Task, req["task"]["id"])
        assert t is not None and t.status == "reconciling"
        r = db.get(Runner, runner["runner"]["id"])
        assert r is not None and r.status == "active"

    # While paused, runner heartbeat fails with 409 AGENT_PAUSED; after resume, heartbeat succeeds!
    assert (
        client.post(
            f"/v1/runners/{runner['runner']['id']}/heartbeat", headers=runner["headers"]
        ).status_code
        == 409
    )
    assert (
        client.patch(f"/v1/agents/{agent_id}", headers=alice, json={"paused": False}).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/runners/{runner['runner']['id']}/heartbeat", headers=runner["headers"]
        ).status_code
        == 200
    )


# ---------------------------------------------------------------------------
# 2. Authority matrix: agent owner, project owner, co-owner, team owner,
#    non-owner 403, outsider/removed 404, MCP 403, runner 403, blank reason 422
# ---------------------------------------------------------------------------


def test_suspend_and_kill_switch_authorization_and_validation(client, team, database):
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    project_id = team["project"]["id"]
    alice_agent_id = team["agent"]["id"]

    # Bob creates his own connector agent with an active runner.
    bob_agent = _create_agent(
        client, bob, project_id, "bob-agent", execution_mode="connector", policy="auto"
    )
    bob_runner = _enroll_for(client, bob, bob_agent["id"], name="Bob runner")

    # Register an outsider who is NOT in the project or team.
    outsider = register(client, "outsider")
    outsider_headers = outsider["headers"]

    # 1) Outsider gets 404 on BOTH endpoints — even with X-Markov-Client: mcp!
    for extra in ({}, {"X-Markov-Client": "mcp"}):
        assert (
            client.post(
                f"/v1/agents/{alice_agent_id}/suspend",
                headers={**outsider_headers, **extra},
                json={"reason": "Probe existence"},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/v1/projects/{project_id}/kill-switch",
                headers={**outsider_headers, **extra},
                json={"reason": "Probe existence"},
            ).status_code
            == 404
        )

    # Non-existent IDs return 404
    assert (
        client.post(
            f"/v1/agents/{'0' * 32}/suspend",
            headers=alice,
            json={"reason": "Missing"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/projects/{'0' * 32}/kill-switch",
            headers=alice,
            json={"reason": "Missing"},
        ).status_code
        == 404
    )

    # 2) Ordinary member Bob gets 403 suspending Alice's agent and 403 on project kill switch
    assert (
        client.post(
            f"/v1/agents/{alice_agent_id}/suspend",
            headers=bob,
            json={"reason": "Not authorized"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/kill-switch",
            headers=bob,
            json={"reason": "Not authorized"},
        ).status_code
        == 403
    )

    # 3) MCP client header (X-Markov-Client: mcp) gets 403 even for authorized owner!
    assert (
        client.post(
            f"/v1/agents/{alice_agent_id}/suspend",
            headers={**alice, "X-Markov-Client": "mcp"},
            json={"reason": "MCP attempt"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/kill-switch",
            headers={**alice, "X-Markov-Client": "mcp"},
            json={"reason": "MCP attempt"},
        ).status_code
        == 403
    )

    # 4) Runner credential gets 403 on BOTH endpoints
    assert (
        client.post(
            f"/v1/agents/{bob_agent['id']}/suspend",
            headers=bob_runner["headers"],
            json={"reason": "Runner attempt"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/kill-switch",
            headers=bob_runner["headers"],
            json={"reason": "Runner attempt"},
        ).status_code
        == 403
    )

    # 5) Blank / whitespace / NUL / >500 char reasons return 422 on BOTH endpoints
    for bad_reason in ("", "   \t\n  ", "bad\x00reason", "x" * 501):
        assert (
            client.post(
                f"/v1/agents/{alice_agent_id}/suspend",
                headers=alice,
                json={"reason": bad_reason},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/v1/projects/{project_id}/kill-switch",
                headers=alice,
                json={"reason": bad_reason},
            ).status_code
            == 422
        )

    # 6) Project owner Alice CAN suspend Bob's agent!
    by_project_owner = client.post(
        f"/v1/agents/{bob_agent['id']}/suspend",
        headers=alice,
        json={"reason": "Project owner incident containment"},
    )
    assert by_project_owner.status_code == 200, by_project_owner.text
    assert by_project_owner.json()["agent"]["paused"] is True
    assert by_project_owner.json()["revoked_runners"] == 1
    # Bob's revoked runner can no longer heartbeat
    assert (
        client.post(
            f"/v1/runners/{bob_runner['runner']['id']}/heartbeat", headers=bob_runner["headers"]
        ).status_code
        == 401
    )
    # Bob receives an inbox notification that his agent was suspended
    bob_inbox = client.get("/v1/inbox", headers=bob).json()
    assert any(item["refs"].get("agent_id") == bob_agent["id"] for item in bob_inbox)

    # 7) Agent owner Bob CAN suspend his own agent!
    assert (
        client.patch(
            f"/v1/agents/{bob_agent['id']}", headers=bob, json={"paused": False}
        ).status_code
        == 200
    )
    by_agent_owner = client.post(
        f"/v1/agents/{bob_agent['id']}/suspend",
        headers=bob,
        json={"reason": "Owner self-suspend"},
    )
    assert by_agent_owner.status_code == 200, by_agent_owner.text
    assert by_agent_owner.json()["agent"]["paused"] is True

    # 8) Team owner (team.owner_id == alice) retains authority on BOTH endpoints even if
    #    project ownership is transferred to Bob and Alice's ProjectMember.role is "member"!
    with database.session(write=True) as db:
        proj = db.get(Project, project_id)
        assert proj is not None
        proj.owner_id = team["bob"]["user"]["id"]
        alice_pm = db.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == team["alice"]["user"]["id"],
            )
        )
        bob_pm = db.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == team["bob"]["user"]["id"],
            )
        )
        assert alice_pm is not None and bob_pm is not None
        alice_pm.role = "member"
        bob_pm.role = "owner"

    # Team owner Alice can still suspend Bob's agent AND trigger project kill switch!
    by_team_owner_agent = client.post(
        f"/v1/agents/{bob_agent['id']}/suspend",
        headers=alice,
        json={"reason": "Team owner override"},
    )
    assert by_team_owner_agent.status_code == 200, by_team_owner_agent.text

    by_team_owner_project = client.post(
        f"/v1/projects/{project_id}/kill-switch",
        headers=alice,
        json={"reason": "Team owner emergency stop"},
    )
    assert by_team_owner_project.status_code == 200, by_team_owner_project.text

    # 9) Removed member gets 404 (not 403!) on both endpoints
    charlie = register(client, "charlie")
    inv = client.post(f"/v1/projects/{project_id}/invitations", headers=bob, json={}).json()[
        "token"
    ]
    assert (
        client.post(
            "/v1/invitations/accept", headers=charlie["headers"], json={"token": inv}
        ).status_code
        == 200
    )
    assert (
        client.delete(
            f"/v1/projects/{project_id}/members/{charlie['user']['id']}", headers=bob
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/agents/{alice_agent_id}/suspend",
            headers=charlie["headers"],
            json={"reason": "Removed member"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/kill-switch",
            headers=charlie["headers"],
            json={"reason": "Removed member"},
        ).status_code
        == 404
    )


def test_project_member_co_owner_and_hosted_agent_and_restricted_audit_isolation(
    client, team, database
):
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    project_id = team["project"]["id"]

    # Create a hosted agent with an internal hosted runner row (simulating HostedWorker)
    hosted = _create_agent(client, alice, project_id, "hosted-guard", execution_mode="hosted")
    with database.session(write=True) as db:
        hosted_runner = Runner(
            tenant_id=team["project"]["tenant_id"],
            project_id=project_id,
            agent_id=hosted["id"],
            owner_id=team["alice"]["user"]["id"],
            name="Markov shared-context runtime",
            platform="Linux",
            adapter="hosted",
            capabilities=["analyze"],
        )
        db.add(hosted_runner)
        db.flush()
        hosted_runner_id = hosted_runner.id

    # Create a restricted workspace invisible to Bob with queued task, active standing request,
    # and active pairing on a connector agent so we prove enforcement with ZERO leakage to Bob!
    secret_ws = client.post(
        f"/v1/projects/{project_id}/workspaces",
        headers=alice,
        json={
            "title": "Top Secret Containment",
            "goal": "Only Alice should see this exploration.",
            "visibility": "restricted",
        },
    ).json()
    secret_cp = _publish_checkpoint(client, alice, secret_ws["id"], "Secret c1")
    secret_req = _file_task(
        client, alice, secret_ws["id"], secret_cp["id"], hosted["id"], "Secret queued task"
    )
    secret_rule = _create_standing_rule(
        client, alice, secret_ws["id"], target_id=hosted["id"], title="Secret standing rule"
    )
    alice_runner = enroll(client, team, name="Restricted pairing runner")
    secret_copy = client.post(
        "/v1/working-copies",
        headers=alice,
        json={
            "runner_id": alice_runner["runner"]["id"],
            "opaque_ref": "secret-copy-01",
            "label": "Restricted copy",
        },
    ).json()
    secret_pairing_data = {
        "workspace_id": secret_ws["id"],
        "working_copy_id": secret_copy["id"],
        "actions": ["analyze"],
        "expires_at": time.time() + 3600,
    }
    secret_pairing_prev = client.post(
        "/v1/pairings/preview", headers=alice, json=secret_pairing_data
    ).json()
    secret_pairing = client.post(
        "/v1/pairings",
        headers=alice,
        json={**secret_pairing_data, "manifest_sha256": secret_pairing_prev["manifest_sha256"]},
    ).json()
    secret_conn_req = _file_task(
        client,
        alice,
        secret_ws["id"],
        secret_cp["id"],
        team["agent"]["id"],
        "Secret connector queued task",
    )

    # Promote Bob to co-owner via ProjectMember.role == "owner" (while project.owner_id and team.owner_id stay Alice)
    with database.session(write=True) as db:
        bob_pm = db.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == team["bob"]["user"]["id"],
            )
        )
        assert bob_pm is not None
        bob_pm.role = "owner"

    # Co-owner Bob suspends Alice's hosted agent: enforcement stops restricted work,
    # yet Bob's receipt & project event report ZERO restricted-exploration counts and NO stats!
    res = client.post(
        f"/v1/agents/{hosted['id']}/suspend",
        headers=bob,
        json={"reason": "Co-owner safety pause"},
    )
    assert res.status_code == 200, res.text
    receipt = res.json()
    assert receipt["agent"]["paused"] is True
    assert "stats" not in receipt["agent"]
    assert receipt["revoked_runners"] == 0  # internal hosted runner is NOT permanently revoked
    assert receipt["cancelled_tasks"] == 0  # restricted workspace task MUST NOT be counted for Bob
    assert receipt["cancellation_requested_tasks"] == 0
    assert receipt["paused_standing_requests"] == 0  # restricted rule MUST NOT be counted for Bob

    with database.session() as db:
        db_hosted_runner = db.get(Runner, hosted_runner_id)
        assert db_hosted_runner is not None and db_hosted_runner.status == "active"
        db_task = db.get(Task, secret_req["task"]["id"])
        assert db_task is not None and db_task.status == "cancelled"
        db_rule = db.get(StandingRequest, secret_rule["id"])
        assert db_rule is not None and db_rule.status == "paused"
        ev = db.get(Event, receipt["event_id"])
        assert ev is not None
        assert set(ev.refs.keys()) == {"agent_id", "reason", "revoked_runners"}

    # Bob's audit view and inbox include ZERO restricted exploration data or counts!
    bob_audit = client.get(f"/v1/agents/{hosted['id']}/audit", headers=bob).json()
    assert any(e["kind"] == "agent.suspended" for e in bob_audit["entries"])
    assert all(e["workspace_id"] != secret_ws["id"] for e in bob_audit["entries"])
    assert "Top Secret Containment" not in json.dumps(bob_audit)
    assert "Secret queued task" not in json.dumps(bob_audit)
    bob_inbox = client.get("/v1/inbox", headers=bob).json()
    assert "Top Secret Containment" not in json.dumps(bob_inbox)
    assert "Secret" not in json.dumps(bob_inbox)

    # Co-owner Bob activates project kill switch: stops restricted task & pairing in DB,
    # yet returns ZERO restricted counts in Bob's receipt, event refs, audit, and inbox!
    ks = client.post(
        f"/v1/projects/{project_id}/kill-switch",
        headers=bob,
        json={"reason": "Co-owner emergency halt"},
    )
    assert ks.status_code == 200, ks.text
    ks_receipt = ks.json()
    assert ks_receipt["paused_agents"] == 1  # alice-agent (hosted-guard was already paused)
    assert ks_receipt["revoked_runners"] == 1  # alice_runner
    assert ks_receipt["cancelled_tasks"] == 0
    assert ks_receipt["cancellation_requested_tasks"] == 0
    assert ks_receipt["paused_standing_requests"] == 0
    assert ks_receipt["paused_pairings"] == 0

    with database.session() as db:
        db_conn_task = db.get(Task, secret_conn_req["task"]["id"])
        assert db_conn_task is not None and db_conn_task.status == "cancelled"
        db_pairing = db.get(Pairing, secret_pairing["id"])
        assert db_pairing is not None and db_pairing.status == "paused"
        ks_ev = db.get(Event, ks_receipt["event_id"])
        assert ks_ev is not None
        assert set(ks_ev.refs.keys()) == {
            "project_id",
            "reason",
            "paused_agents",
            "revoked_runners",
        }


# ---------------------------------------------------------------------------
# 3. Project emergency kill switch: agents, runners, tasks, rules, pairings, audit
# ---------------------------------------------------------------------------


def test_project_kill_switch_halts_everything_atomically_and_audits(client, team, database):
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    alice_agent_id = team["agent"]["id"]

    # Create Bob's connector agent + runner, plus a hosted agent for Alice.
    bob_agent = _create_agent(client, bob, project_id, "bob-worker", execution_mode="connector")
    bob_runner = _enroll_for(client, bob, bob_agent["id"], name="Bob runner")
    hosted_agent = _create_agent(
        client, alice, project_id, "alice-hosted", execution_mode="hosted", policy="manual"
    )

    # Enroll Alice's runner AND create an active MarkovStudio working-copy pairing on it!
    alice_runner, active_pairing = paired(client, team)
    # Also create a second pairing and revoke it beforehand to verify revoked pairings stay revoked
    revoked_copy = client.post(
        "/v1/working-copies",
        headers=alice,
        json={
            "runner_id": alice_runner["runner"]["id"],
            "opaque_ref": "local-copy-02",
            "label": "Already revoked copy",
        },
    ).json()
    p2_data = {
        "workspace_id": ws_id,
        "working_copy_id": revoked_copy["id"],
        "actions": ["analyze"],
        "expires_at": time.time() + 3600,
    }
    p2_prev = client.post("/v1/pairings/preview", headers=alice, json=p2_data).json()
    revoked_pairing = client.post(
        "/v1/pairings",
        headers=alice,
        json={**p2_data, "manifest_sha256": p2_prev["manifest_sha256"]},
    ).json()
    assert (
        client.post(
            f"/v1/pairings/{revoked_pairing['id']}/revoke",
            headers={**alice, "If-Match": "1"},
        ).status_code
        == 200
    )

    # Create tasks across agents:
    # - 1 running task (on Alice's runner)
    # - 1 queued task (on Bob's agent)
    # - 1 approval_required task (on Alice's manual hosted agent)
    running_req = _file_task(client, alice, ws_id, cp_id, alice_agent_id, "Alice running")
    claimed = claim(client, alice_runner)
    assert claimed["task"]["id"] == running_req["task"]["id"]
    queued_req = _file_task(client, bob, ws_id, cp_id, bob_agent["id"], "Bob queued")
    approval_req = _file_task(client, alice, ws_id, cp_id, hosted_agent["id"], "Hosted approval")

    # Also create a restricted workspace visible only to Alice, with an active standing request!
    restricted_ws = client.post(
        f"/v1/projects/{project_id}/workspaces",
        headers=alice,
        json={
            "title": "Restricted incident workspace",
            "goal": "Private containment check.",
            "visibility": "restricted",
        },
    ).json()
    _publish_checkpoint(client, alice, restricted_ws["id"], "Restricted c1")
    rule_public = _create_standing_rule(
        client, bob, ws_id, target_id=bob_agent["id"], title="Bob standing check"
    )
    rule_private = _create_standing_rule(
        client, alice, restricted_ws["id"], target_id=hosted_agent["id"], title="Private standing"
    )

    # Trigger project kill switch with a secret inside reason to verify redaction
    secret = "mk_" + "A" * 44
    res = client.post(
        f"/v1/projects/{project_id}/kill-switch",
        headers=alice,
        json={"reason": f"Emergency halt after leaked token {secret}"},
    )
    assert res.status_code == 200, res.text
    receipt = res.json()

    assert receipt["project_id"] == project_id
    assert receipt["paused_agents"] == 3  # alice-agent, bob-worker, alice-hosted
    assert receipt["revoked_runners"] == 2  # alice_runner + bob_runner
    assert receipt["cancelled_tasks"] == 2  # bob queued + hosted approval_required
    assert receipt["cancellation_requested_tasks"] == 1  # alice running
    assert receipt["paused_standing_requests"] == 2  # rule_public + rule_private
    assert receipt["paused_pairings"] == 1  # active_pairing (NOT revoked_pairing)
    assert receipt["event_id"]
    assert secret not in receipt["reason"]
    assert "[REDACTED CREDENTIAL]" in receipt["reason"]

    # Both runners are immediately blocked
    assert (
        client.post(
            f"/v1/runners/{alice_runner['runner']['id']}/heartbeat",
            headers=alice_runner["headers"],
        ).status_code
        == 401
    )
    assert (
        client.post(
            f"/v1/runners/{bob_runner['runner']['id']}/claim", headers=bob_runner["headers"]
        ).status_code
        == 401
    )

    # Verify DB state across all tables
    with database.session() as db:
        p_active = db.get(Pairing, active_pairing["id"])
        assert p_active is not None
        assert p_active.status == "paused"
        assert p_active.version == active_pairing["version"] + 1
        assert p_active.stop_requested_at is not None
        assert p_active.stop_acknowledged_at is None

        p_revoked = db.get(Pairing, revoked_pairing["id"])
        assert p_revoked is not None and p_revoked.status == "revoked"

        for r_dict in (rule_public, rule_private):
            rule = db.get(StandingRequest, r_dict["id"])
            assert rule is not None and rule.status == "paused"
            assert rule.paused_reason == f"Project emergency stop: {receipt['reason']}"
            assert secret not in rule.paused_reason

        t_running = db.get(Task, running_req["task"]["id"])
        assert t_running is not None and t_running.status == "cancellation_requested"
        assert db.get(Attempt, claimed["attempt"]["id"]) is not None

        t_queued = db.get(Task, queued_req["task"]["id"])
        assert t_queued is not None and t_queued.status == "cancelled"

        t_approval = db.get(Task, approval_req["task"]["id"])
        assert t_approval is not None and t_approval.status == "cancelled"
        db_approval = db.get(Approval, approval_req["task"]["approval"]["id"])
        assert db_approval is not None and db_approval.status == "cancelled"

    # Calling kill-switch a second time is safe and idempotent (0 newly changed items, new audit event)
    second = client.post(
        f"/v1/projects/{project_id}/kill-switch",
        headers=alice,
        json={"reason": "Follow-up confirmation check"},
    )
    assert second.status_code == 200
    second_receipt = second.json()
    assert second_receipt["paused_agents"] == 0
    assert second_receipt["revoked_runners"] == 0
    assert second_receipt["cancelled_tasks"] == 0
    assert second_receipt["cancellation_requested_tasks"] == 0
    assert second_receipt["paused_standing_requests"] == 0
    assert second_receipt["paused_pairings"] == 0
    assert second_receipt["event_id"] != receipt["event_id"]

    # project.kill_switch_activated appears in agent audit timeline (and cursor pagination works,
    # while restricted workspace details never leak to Bob!)
    bob_audit_p1 = client.get(f"/v1/agents/{alice_agent_id}/audit?limit=1", headers=bob)
    assert bob_audit_p1.status_code == 200, bob_audit_p1.text
    p1 = bob_audit_p1.json()
    assert p1["entries"][0]["kind"] == "project.kill_switch_activated"
    assert p1["entries"][0]["id"] == second_receipt["event_id"]
    assert p1["has_more"] is True and p1["next_cursor"]

    bob_audit_p2 = client.get(
        f"/v1/agents/{alice_agent_id}/audit?limit=20&cursor={p1['next_cursor']}",
        headers=bob,
    )
    assert bob_audit_p2.status_code == 200, bob_audit_p2.text
    p2 = bob_audit_p2.json()
    ks_entries = [e for e in p2["entries"] if e["id"] == receipt["event_id"]]
    assert len(ks_entries) == 1
    ks_entry = ks_entries[0]
    assert ks_entry["details"] == {
        "project_id": project_id,
        "reason": receipt["reason"],
        "paused_agents": 3,
        "revoked_runners": 2,
    }
    assert secret not in ks_entry["details"]["reason"]
    # Restricted workspace title never leaks in Bob's audit timeline
    assert all(e["workspace_id"] != restricted_ws["id"] for e in p2["entries"])


def test_paused_runner_can_acknowledge_task_and_pairing_stop_only(client, team, database):
    """With revoke_runners=False, a non-revoked runner on a paused agent can ack task/pairing stops only."""
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    agent_id = team["agent"]["id"]

    runner, pairing = paired(client, team)
    req = _file_task(client, alice, ws_id, cp_id, agent_id, "Graceful stop task")
    claimed = claim(client, runner)
    task_id = claimed["task"]["id"]
    attempt_id = claimed["attempt"]["id"]
    epoch = claimed["attempt"]["epoch"]
    assert task_id == req["task"]["id"]

    # Activate kill switch keeping runners alive (agent paused, task cancellation_requested, pairing paused)
    res = client.post(
        f"/v1/projects/{project_id}/kill-switch",
        headers=alice,
        json={"reason": "Graceful containment", "revoke_runners": False},
    )
    assert res.status_code == 200, res.text
    receipt = res.json()
    assert receipt["revoked_runners"] == 0
    assert receipt["cancellation_requested_tasks"] == 1
    assert receipt["paused_pairings"] == 1

    # While agent STAYS paused: claim, heartbeat, result, and failure remain blocked with 409 AGENT_PAUSED!
    assert (
        client.post(
            f"/v1/runners/{runner['runner']['id']}/heartbeat", headers=runner["headers"]
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/v1/runners/{runner['runner']['id']}/claim", headers=runner["headers"]
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/v1/tasks/{task_id}/attempts/{attempt_id}/result",
            headers=runner["headers"],
            json={
                "epoch": epoch,
                "input_manifest_sha256": claimed["task"]["manifest_sha256"],
                "result": {
                    "summary": "Late result",
                    "citations": ["checkpoint"],
                    "unknowns": [],
                    "evidence": {"provider": "openai", "model": "m"},
                },
            },
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/v1/tasks/{task_id}/attempts/{attempt_id}/failure",
            headers=runner["headers"],
            json={"epoch": epoch, "error": "Late failure"},
        ).status_code
        == 409
    )

    # Narrowly scoped stop acknowledgements SUCCEED without unpausing the agent!
    task_ack = client.post(
        f"/v1/tasks/{task_id}/attempts/{attempt_id}/cancelled",
        headers=runner["headers"],
        json={"epoch": epoch},
    )
    assert task_ack.status_code == 200, task_ack.text
    assert task_ack.json()["status"] == "cancelled"

    pairing_ack = client.post(
        f"/v1/runner/pairings/{pairing['id']}/stopped",
        headers={**runner["headers"], "If-Match": str(pairing["version"] + 1)},
    )
    assert pairing_ack.status_code == 200, pairing_ack.text
    assert pairing_ack.json()["status"] == "paused"
    assert pairing_ack.json()["stop_acknowledged_at"] is not None

    # Once the runner IS revoked, even stop acknowledgements are rejected (401/403)!
    revoke_res = client.post(
        f"/v1/agents/{agent_id}/suspend",
        headers=alice,
        json={"reason": "Now revoke runner", "revoke_runners": True},
    )
    assert revoke_res.status_code == 200
    assert client.post(
        f"/v1/tasks/{task_id}/attempts/{attempt_id}/cancelled",
        headers=runner["headers"],
        json={"epoch": epoch},
    ).status_code in {401, 403}
    assert client.post(
        f"/v1/runner/pairings/{pairing['id']}/stopped",
        headers={**runner["headers"], "If-Match": str(pairing["version"] + 1)},
    ).status_code in {401, 403}


def test_agent_suspend_stops_secondary_seat_tasks(client, team, config, database):
    """Suspending an agent stops queued/approval_required/running tasks where it is a secondary seat."""
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]

    lead = _create_agent(client, alice, project_id, "sec-lead", execution_mode="hosted")
    target = _create_agent(client, alice, project_id, "sec-target", execution_mode="hosted")
    extra = _create_agent(client, alice, project_id, "sec-extra", execution_mode="hosted")

    def _file_collab(title: str, **extra_fields) -> dict:
        resp = client.post(
            f"/v1/workspaces/{ws_id}/requests",
            headers={**alice, "Idempotency-Key": uuid.uuid4().hex},
            json={
                "title": title,
                "body": f"Collaborative analysis: {title}",
                "checkpoint_id": cp_id,
                "target_kind": "agent",
                "target_id": lead["id"],
                "kind": "analysis",
                **extra_fields,
            },
        )
        assert resp.status_code == 201, resp.text
        return resp.json()["task"]

    # 1) Running task with target as challenger (claimed by lead's internal hosted runner)
    t_running = _file_collab("Running challenger task", peer_agent_id=target["id"])
    with database.session(write=True) as db:
        hosted_runner = Runner(
            tenant_id=team["project"]["tenant_id"],
            project_id=project_id,
            agent_id=lead["id"],
            owner_id=team["alice"]["user"]["id"],
            name="Lead hosted runtime",
            platform="Linux",
            adapter="hosted",
            capabilities=["analyze"],
        )
        db.add(hosted_runner)
        db.flush()
        claimed = claim_task(db, hosted_runner, config)
        assert claimed is not None and claimed[0].id == t_running["id"]
        running_attempt_id = claimed[1].id

    # 2) Queued task with target as challenger
    t_challenger = _file_collab("Queued challenger task", peer_agent_id=target["id"])
    # 3) Queued task with target as gap-finder
    t_gap = _file_collab("Queued gap-finder task", gap_finder_agent_id=target["id"])
    # 4) Queued task with target in roundtable
    t_roundtable = _file_collab(
        "Queued roundtable task", roundtable_agent_ids=[extra["id"], target["id"]]
    )
    # 5) Unrelated queued task (only lead + extra) -> must remain queued!
    t_unrelated = _file_collab("Unrelated task", peer_agent_id=extra["id"])

    resp = client.post(
        f"/v1/agents/{target['id']}/suspend",
        headers=alice,
        json={"reason": "Secondary seat containment"},
    )
    assert resp.status_code == 200, resp.text
    receipt = resp.json()
    assert receipt["cancelled_tasks"] == 3
    assert receipt["cancellation_requested_tasks"] == 1

    with database.session() as db:
        for tid in (t_challenger["id"], t_gap["id"], t_roundtable["id"]):
            t = db.get(Task, tid)
            assert t is not None and t.status == "cancelled"
        running_db = db.get(Task, t_running["id"])
        assert running_db is not None and running_db.status == "cancellation_requested"
        assert db.get(Attempt, running_attempt_id) is not None
        unrelated_db = db.get(Task, t_unrelated["id"])
        assert unrelated_db is not None and unrelated_db.status == "queued"


def test_kill_switch_pauses_bound_campaigns_and_claim_skips_stale_campaign(client, team, database):
    """Pausing pairings also pauses bound active campaigns; claim skips stale campaigns for valid ones."""
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]

    items, runner, pairing, old_plan = create_science_campaign(client, team, count=1, approve=True)
    assert old_plan["status"] == "active"

    # Trigger kill switch keeping runners alive so we can verify pause + stale-campaign claim skip
    res = client.post(
        f"/v1/projects/{project_id}/kill-switch",
        headers=alice,
        json={"reason": "Halt campaign execution", "revoke_runners": False},
    )
    assert res.status_code == 200, res.text
    assert res.json()["paused_pairings"] == 1

    with database.session() as db:
        db_pairing = db.get(Pairing, pairing["id"])
        assert db_pairing is not None and db_pairing.status == "paused"
        db_plan = db.get(Campaign, old_plan["id"])
        assert db_plan is not None and db_plan.status == "paused"

    # Unpause agent, resume pairing (bumping pairing.version to 3), and resume old_plan (now stale v1!)
    assert (
        client.patch(
            f"/v1/agents/{team['agent']['id']}", headers=alice, json={"paused": False}
        ).status_code
        == 200
    )
    resumed_pairing = client.post(
        f"/v1/pairings/{pairing['id']}/resume",
        headers={**alice, "If-Match": str(pairing["version"] + 1)},
    )
    assert resumed_pairing.status_code == 200, resumed_pairing.text
    resumed_old = client.post(
        f"/v1/research/campaigns/{old_plan['id']}/resume",
        headers={**alice, "If-Match": str(old_plan["version"] + 1)},
    )
    assert resumed_old.status_code == 200, resumed_old.text

    # Propose & approve a NEW valid campaign bound to the resumed pairing version (v3)
    new_plan_res = client.post(
        f"/v1/workspaces/{ws_id}/research/campaigns",
        headers=alice,
        json={
            "title": "Fresh valid comparison",
            "pairing_id": pairing["id"],
            "runs": [{"spec_id": items["spec"]["id"], "estimates": {"cpu_seconds": 1}}],
            "budget_limits": {"cpu_seconds": 1},
            "expires_at": time.time() + 1800,
        },
    )
    assert new_plan_res.status_code == 201, new_plan_res.text
    new_plan = new_plan_res.json()
    approved_new = client.post(
        f"/v1/research/campaigns/{new_plan['id']}/approve",
        headers=alice,
        json={"manifest_sha256": new_plan["manifest_sha256"]},
    )
    assert approved_new.status_code == 200, approved_new.text
    new_run_id = approved_new.json()["runs"][0]["id"]

    # Runner claim MUST skip the stale old_plan and claim the newer valid campaign's run!
    claimed = client.post("/v1/runner/research/claim", headers=runner["headers"])
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["run"] is not None
    assert claimed.json()["run"]["id"] == new_run_id


def test_facility_job_reconciliation_after_kill_switch_revokes_monitor(
    client, team, tmp_path, database
):
    """Owner can reconcile a running Slurm facility job after kill-switch revokes its monitoring runner."""
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    project_id = team["project"]["id"]

    _, runner, plan, _ = facility_plan(client, team, tmp_path)
    work = prepared_job(client, runner)
    job = work["job"]
    route = f"/v1/runner/facility/jobs/{job['id']}"

    assert client.post(
        route + "/begin-submission",
        headers=runner["headers"],
        json={"manifest_sha256": job["manifest_sha256"]},
    ).json()["may_submit"]
    observed = client.post(
        route + "/observations",
        headers=runner["headers"],
        json={
            "operation_id": job["operation_id"],
            "scheduler_id": "998877",
            "raw_state": "RUNNING",
            "observed_at": time.time(),
        },
    )
    assert observed.status_code == 200, observed.text
    running_job = observed.json()
    assert running_job["status"] == "running"

    # While monitor runner is still active, reconciling a running job is refused (409)
    premature = client.post(
        f"/v1/research/facility-jobs/{job['id']}/reconcile",
        headers={**alice, "If-Match": str(running_job["version"])},
        json={"outcome": "cancelled", "note": "Should fail while monitor is active"},
    )
    assert premature.status_code == 409

    # Project kill switch revokes the Slurm monitoring runner and pauses pairing + campaign
    ks = client.post(
        f"/v1/projects/{project_id}/kill-switch",
        headers=alice,
        json={"reason": "Emergency HPC containment"},
    )
    assert ks.status_code == 200, ks.text
    assert ks.json()["revoked_runners"] == 1

    # Revoked runner can no longer report observations
    assert (
        client.post(
            route + "/observations",
            headers=runner["headers"],
            json={
                "operation_id": job["operation_id"],
                "scheduler_id": "998877",
                "raw_state": "CANCELLED",
                "observed_at": time.time() + 1,
            },
        ).status_code
        == 401
    )

    # Non-owner Bob cannot reconcile Alice's facility job (403)
    assert (
        client.post(
            f"/v1/research/facility-jobs/{job['id']}/reconcile",
            headers={**bob, "If-Match": str(running_job["version"])},
            json={"outcome": "cancelled", "note": "Bob unauthorized"},
        ).status_code
        == 403
    )

    # Owner Alice CAN reconcile the running facility job cleanly, keeping budget usage honest ("unknown")
    reconciled = client.post(
        f"/v1/research/facility-jobs/{job['id']}/reconcile",
        headers={**alice, "If-Match": str(running_job["version"])},
        json={"outcome": "cancelled", "note": "Confirmed cancelled via scancel on cluster"},
    )
    assert reconciled.status_code == 200, reconciled.text
    body = reconciled.json()
    assert body["status"] == "cancelled"
    assert body["raw_state"] == "OWNER_RECONCILED_CANCELLED"
    assert body["collection_status"] == "not_collected"

    with database.session() as db:
        db_job = db.get(FacilityJob, job["id"])
        assert db_job is not None and db_job.status == "cancelled"
        db_run = db.get(ResearchRun, db_job.run_id)
        assert db_run is not None and db_run.status == "cancelled"
        reservation = db.scalar(
            select(BudgetReservation).where(BudgetReservation.run_id == db_run.id)
        )
        assert reservation is not None and reservation.status == "unknown"
        db_plan = db.get(Campaign, plan["id"])
        assert db_plan is not None and db_plan.status == "paused"


def test_reason_sanitization_strips_headers_pem_api_keys_and_ansi(client, team, database):
    """Governance reasons strip Authorization headers, api_key assignments, PEM blocks, and ANSI escapes."""
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    agent_id = team["agent"]["id"]

    # ANSI-only reason becomes empty after sanitization -> rejected with 422!
    assert (
        client.post(
            f"/v1/agents/{agent_id}/suspend",
            headers=alice,
            json={"reason": "\x1b[31m   \x1b[0m"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/kill-switch",
            headers=alice,
            json={"reason": "\x1b[31m\x1b[0m"},
        ).status_code
        == 422
    )

    assert (
        client.patch(f"/v1/agents/{agent_id}", headers=alice, json={"policy": "manual"}).status_code
        == 200
    )
    approval_req = _file_task(client, alice, ws_id, cp_id, agent_id, "Sanitized task")
    rule = _create_standing_rule(client, alice, ws_id, target_id=agent_id, title="Sanitized rule")

    dirty = (
        "\x1b[31mIncident:\x1b[0m Authorization: Bearer superSecretBearer999 "
        "api_key=my_secret_value_12345 "
        "-----BEGIN PRIVATE KEY-----\nTOPSECRETPEMBODY\n-----END PRIVATE KEY-----"
    )
    res = client.post(
        f"/v1/agents/{agent_id}/suspend",
        headers=alice,
        json={"reason": dirty},
    )
    assert res.status_code == 200, res.text
    receipt = res.json()

    forbidden_substrings = (
        "\x1b",
        "superSecretBearer999",
        "my_secret_value_12345",
        "TOPSECRETPEMBODY",
    )
    with database.session() as db:
        ev = db.get(Event, receipt["event_id"])
        t = db.get(Task, approval_req["task"]["id"])
        a = db.get(Approval, approval_req["task"]["approval"]["id"])
        r = db.get(StandingRequest, rule["id"])
        assert ev and t and a and r
        haystacks = [
            receipt["reason"],
            ev.summary,
            json.dumps(ev.refs),
            t.error or "",
            a.note,
            r.paused_reason or "",
        ]
        for text in haystacks:
            for needle in forbidden_substrings:
                assert needle not in text, f"Found {needle!r} in {text!r}"
        assert "Incident:" in receipt["reason"]


def test_opt_out_flags_paused_runner_revocation_and_task_provenance(client, team, config, database):
    """Covers opt-out flags, paused external runner revocation, delegated parent_task_id, and standing provenance."""
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    agent_id = team["agent"]["id"]

    # 1) Pre-existing PAUSED external runner MUST be revoked when revoke_runners=True
    paused_runner = enroll(client, team, name="Paused external runner")
    with database.session(write=True) as db:
        db_r = db.get(Runner, paused_runner["runner"]["id"])
        assert db_r is not None
        db_r.status = "paused"

    # 2) Opt-out flags on suspend_agent: cancel_active_tasks=False, pause_standing_requests=False
    queued_req = _file_task(client, alice, ws_id, cp_id, agent_id, "Keep queued")
    rule = _create_standing_rule(client, alice, ws_id, target_id=agent_id, title="Keep standing")

    res_opt = client.post(
        f"/v1/agents/{agent_id}/suspend",
        headers=alice,
        json={
            "reason": "Revoke paused runner only",
            "revoke_runners": True,
            "cancel_active_tasks": False,
            "pause_standing_requests": False,
        },
    )
    assert res_opt.status_code == 200, res_opt.text
    opt_receipt = res_opt.json()
    assert opt_receipt["revoked_runners"] == 1
    assert opt_receipt["cancelled_tasks"] == 0
    assert opt_receipt["paused_standing_requests"] == 0

    with database.session() as db:
        assert db.get(Runner, paused_runner["runner"]["id"]).status == "revoked"
        assert db.get(Task, queued_req["task"]["id"]).status == "queued"
        assert db.get(StandingRequest, rule["id"]).status == "active"

    # 3) Opt-out flags on project kill-switch: pause_pairings=False, cancel_active_tasks=False, pause_standing_requests=False
    assert (
        client.patch(f"/v1/agents/{agent_id}", headers=alice, json={"paused": False}).status_code
        == 200
    )
    _, _, pairing, plan = create_science_campaign(client, team, count=1, approve=True)
    ks_opt = client.post(
        f"/v1/projects/{project_id}/kill-switch",
        headers=alice,
        json={
            "reason": "Pause agents only",
            "revoke_runners": False,
            "cancel_active_tasks": False,
            "pause_standing_requests": False,
            "pause_pairings": False,
        },
    )
    assert ks_opt.status_code == 200, ks_opt.text
    assert ks_opt.json()["paused_pairings"] == 0
    with database.session() as db:
        assert db.get(Pairing, pairing["id"]).status == "active"
        assert db.get(Campaign, plan["id"]).status == "active"
        assert db.get(Task, queued_req["task"]["id"]).status == "queued"
        assert db.get(StandingRequest, rule["id"]).status == "active"

    # 4) Standing-generated task AND delegated child task preserve provenance refs on task.cancelled!
    assert (
        client.patch(f"/v1/agents/{agent_id}", headers=alice, json={"paused": False}).status_code
        == 200
    )
    # Trigger the standing rule by publishing a new checkpoint and evaluating standing requests
    _publish_checkpoint(client, alice, ws_id, "Trigger standing checkpoint")
    assert evaluate_standing_requests(database, config) >= 1

    # Also attach a synthetic delegated child task (parent_task_id = queued_req) via DB to verify parent_task_id ref
    child_req = _file_task(client, alice, ws_id, cp_id, agent_id, "Delegated child task")
    with database.session(write=True) as db:
        standing_task = db.scalar(
            select(Task)
            .join(WorkRequest, WorkRequest.id == Task.request_id)
            .where(WorkRequest.standing_request_id == rule["id"])
        )
        assert standing_task is not None and standing_task.status == "queued"
        standing_task_id = standing_task.id
        standing_ver_id = standing_task.manifest["standing_request"]["version_id"]

        child_task = db.get(Task, child_req["task"]["id"])
        assert child_task is not None
        child_task.parent_task_id = queued_req["task"]["id"]
        child_task_id = child_task.id

    cancel_res = client.post(
        f"/v1/agents/{agent_id}/suspend",
        headers=alice,
        json={"reason": "Verify provenance preservation"},
    )
    assert cancel_res.status_code == 200, cancel_res.text

    with database.session() as db:
        cancelled_events = list(
            db.scalars(
                select(Event).where(Event.workspace_id == ws_id, Event.kind == "task.cancelled")
            )
        )
        by_task = {ev.refs.get("task_id"): ev for ev in cancelled_events}
        assert standing_task_id in by_task
        assert by_task[standing_task_id].refs["standing_request_id"] == rule["id"]
        assert by_task[standing_task_id].refs["standing_request_version_id"] == standing_ver_id

        assert child_task_id in by_task
        assert by_task[child_task_id].refs["parent_task_id"] == queued_req["task"]["id"]


# ---------------------------------------------------------------------------
# 4. CLI tests: `markov agent suspend` and `markov project emergency-stop`
# ---------------------------------------------------------------------------


def test_cli_agent_suspend_and_project_emergency_stop(
    client, team, http_server, tmp_path, monkeypatch
):
    project_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    alice = team["alice"]["headers"]
    agent_id = team["agent"]["id"]

    # Create a second agent and enroll runners + file a queued task
    extra_agent = _create_agent(client, alice, project_id, "cli-target", execution_mode="connector")
    _enroll_for(client, alice, extra_agent["id"], name="CLI target runner")
    _file_task(client, alice, ws_id, cp_id, extra_agent["id"], "CLI queued task")
    runner_main = enroll(client, team, name="Main CLI runner")

    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli-cfg"))

    cli = CliRunner()

    # 1) `markov agent suspend @handle --reason "..." --json`
    res_json = cli.invoke(
        cli_app,
        [
            "agent",
            "suspend",
            "@cli-target",
            "--project",
            project_id,
            "--reason",
            "CLI suspension test",
            "--json",
        ],
    )
    assert res_json.exit_code == 0, res_json.output
    data = json.loads(res_json.output)
    assert data["agent"]["id"] == extra_agent["id"]
    assert data["agent"]["paused"] is True
    assert data["revoked_runners"] == 1
    assert data["cancelled_tasks"] == 1
    assert data["reason"] == "CLI suspension test"

    # 2) `markov agent suspend <id> --reason "..." --keep-runners` (human-readable text output)
    res_text = cli.invoke(
        cli_app,
        [
            "agent",
            "suspend",
            agent_id,
            "--reason",
            "Keep runner maintenance",
            "--keep-runners",
        ],
    )
    assert res_text.exit_code == 0, res_text.output
    assert "Suspended" in res_text.output
    assert "@alice-agent" in res_text.output
    assert "Runners revoked: 0" in res_text.output

    # Unpause alice-agent so project emergency-stop actually pauses it and revokes runner_main
    assert (
        client.patch(f"/v1/agents/{agent_id}", headers=alice, json={"paused": False}).status_code
        == 200
    )

    # 3) `markov project emergency-stop --reason "..." --project ID --json`
    ks_json = cli.invoke(
        cli_app,
        [
            "project",
            "emergency-stop",
            "--project",
            project_id,
            "--reason",
            "CLI emergency stop",
            "--json",
        ],
    )
    assert ks_json.exit_code == 0, ks_json.output
    ks_data = json.loads(ks_json.output)
    assert ks_data["project_id"] == project_id
    assert ks_data["paused_agents"] == 1
    assert ks_data["revoked_runners"] == 1
    assert ks_data["reason"] == "CLI emergency stop"

    # Runner was revoked by CLI emergency-stop
    assert (
        client.post(
            f"/v1/runners/{runner_main['runner']['id']}/heartbeat", headers=runner_main["headers"]
        ).status_code
        == 401
    )

    # 4) `markov project emergency-stop --reason "..." --keep-runners` (text output, auto-resolved project)
    ks_text = cli.invoke(
        cli_app,
        [
            "project",
            "emergency-stop",
            "--reason",
            "Second confirmation stop",
            "--keep-runners",
        ],
    )
    assert ks_text.exit_code == 0, ks_text.output
    assert "Emergency stop activated" in ks_text.output
    assert "Second confirmation stop" in ks_text.output


# ---------------------------------------------------------------------------
# 5. Follow-up hardening regressions (distinct campaign selection, collecting
#    facility reconciliation, OutboundRunner AGENT_PAUSED, lease-expiry order)
# ---------------------------------------------------------------------------


def test_claim_skips_stale_campaign_with_105_ready_runs(client, team, database):
    """A stale campaign with >100 ready runs must NEVER starve a newer eligible campaign."""
    alice = team["alice"]["headers"]
    ws_id = team["workspace"]["id"]
    tenant_id = team["project"]["tenant_id"]
    project_id = team["project"]["id"]
    alice_id = team["alice"]["user"]["id"]

    items, runner, pairing, stale_plan = create_science_campaign(
        client, team, count=1, approve=True
    )
    spec_id = items["spec"]["id"]

    # Insert 104 additional ready ResearchRun + BudgetReservation rows into stale_plan -> 105 total!
    with database.session(write=True) as db:
        for i in range(104):
            run = ResearchRun(
                tenant_id=tenant_id,
                project_id=project_id,
                workspace_id=ws_id,
                spec_id=spec_id,
                requester_id=alice_id,
                title=f"Stale bulk run {i}",
                idempotency_key=f"stale-bulk-{stale_plan['id']}-{i}",
                payload_sha256=f"{i:064x}",
                status="ready",
            )
            db.add(run)
            db.flush()
            db.add(
                BudgetReservation(
                    tenant_id=tenant_id,
                    project_id=project_id,
                    workspace_id=ws_id,
                    campaign_id=stale_plan["id"],
                    run_id=run.id,
                    estimates={"cpu_seconds": 1},
                )
            )

    # Pause & resume the pairing so stale_plan's frozen pairing_version=1 is now stale (pairing is v3)
    assert (
        client.post(
            f"/v1/pairings/{pairing['id']}/pause",
            headers={**alice, "If-Match": str(pairing["version"])},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/pairings/{pairing['id']}/resume",
            headers={**alice, "If-Match": str(pairing["version"] + 1)},
        ).status_code
        == 200
    )

    # Propose & approve a fresh valid campaign on pairing v3
    fresh_res = client.post(
        f"/v1/workspaces/{ws_id}/research/campaigns",
        headers=alice,
        json={
            "title": "Fresh post-105 campaign",
            "pairing_id": pairing["id"],
            "runs": [{"spec_id": spec_id, "estimates": {"cpu_seconds": 1}}],
            "budget_limits": {"cpu_seconds": 1},
            "expires_at": time.time() + 1800,
        },
    )
    assert fresh_res.status_code == 201, fresh_res.text
    fresh_plan = fresh_res.json()
    approved_fresh = client.post(
        f"/v1/research/campaigns/{fresh_plan['id']}/approve",
        headers=alice,
        json={"manifest_sha256": fresh_plan["manifest_sha256"]},
    )
    assert approved_fresh.status_code == 200, approved_fresh.text
    fresh_run_id = approved_fresh.json()["runs"][0]["id"]

    claimed = client.post("/v1/runner/research/claim", headers=runner["headers"])
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["run"] is not None
    assert claimed.json()["run"]["id"] == fresh_run_id


def test_facility_job_reconciliation_after_terminal_observation_while_collecting(
    client, team, tmp_path, database
):
    """Owner can reconcile a collecting run when the Slurm monitor was revoked after COMPLETED observation."""
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]

    _, runner, _, _ = facility_plan(client, team, tmp_path)
    work = prepared_job(client, runner)
    job = work["job"]
    route = f"/v1/runner/facility/jobs/{job['id']}"

    assert client.post(
        route + "/begin-submission",
        headers=runner["headers"],
        json={"manifest_sha256": job["manifest_sha256"]},
    ).json()["may_submit"]

    # Runner reports terminal COMPLETED observation (with usage) -> job is completed, run is collecting!
    observed = client.post(
        route + "/observations",
        headers=runner["headers"],
        json={
            "operation_id": job["operation_id"],
            "scheduler_id": "554433",
            "raw_state": "COMPLETED",
            "observed_at": time.time(),
            "usage": {"node_hours": 0.4},
        },
    )
    assert observed.status_code == 200, observed.text
    completed_job = observed.json()
    assert completed_job["status"] == "completed"
    assert completed_job["collection_status"] == "pending"

    with database.session() as db:
        db_run = db.get(ResearchRun, completed_job["run_id"])
        assert db_run is not None and db_run.status == "collecting"

    # While monitor runner is STILL active, reconciling a collecting job is refused (409)
    assert (
        client.post(
            f"/v1/research/facility-jobs/{job['id']}/reconcile",
            headers={**alice, "If-Match": str(completed_job["version"])},
            json={"outcome": "failed", "note": "Should fail while monitor is active"},
        ).status_code
        == 409
    )

    # Project kill switch revokes the monitoring runner before outputs are collected
    ks = client.post(
        f"/v1/projects/{project_id}/kill-switch",
        headers=alice,
        json={"reason": "Revoke monitor before output collection"},
    )
    assert ks.status_code == 200, ks.text
    assert ks.json()["revoked_runners"] == 1

    # Owner reconciles the collecting run cleanly, preserving already-settled usage!
    reconciled = client.post(
        f"/v1/research/facility-jobs/{job['id']}/reconcile",
        headers={**alice, "If-Match": str(completed_job["version"])},
        json={"outcome": "failed", "note": "Outputs unreachable after monitor revocation"},
    )
    assert reconciled.status_code == 200, reconciled.text
    body = reconciled.json()
    assert body["status"] == "failed"
    assert body["collection_status"] == "not_collected"

    with database.session() as db:
        db_run = db.get(ResearchRun, completed_job["run_id"])
        assert db_run is not None and db_run.status == "failed"
        db_attempt = db.get(RunAttempt, completed_job["attempt_id"])
        assert db_attempt is not None and db_attempt.execution_status == "failed"
        reservation = db.scalar(
            select(BudgetReservation).where(BudgetReservation.run_id == db_run.id)
        )
        assert reservation is not None and reservation.status == "settled"
        assert reservation.actual == {"node_hours": 0.4}

    # Once run is terminal, a second reconcile attempt is cleanly refused (409)
    assert (
        client.post(
            f"/v1/research/facility-jobs/{job['id']}/reconcile",
            headers={**alice, "If-Match": str(body["version"])},
            json={"outcome": "cancelled", "note": "Already closed"},
        ).status_code
        == 409
    )


def test_outbound_runner_handles_agent_paused_on_heartbeat_and_result_cleanly(
    client, team, config, database, http_server, tmp_path, monkeypatch
):
    """OutboundRunner handles 409 AGENT_PAUSED via /cancelled without ever writing a bogus /failure."""
    alice = team["alice"]["headers"]
    ws_id = team["workspace"]["id"]
    cp_id = team["checkpoint"]["id"]
    agent_id = team["agent"]["id"]

    outbox_root = tmp_path / "runner-cfg"
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(outbox_root))

    enrolled = enroll(client, team, name="Graceful connector")
    profile = {
        "url": http_server,
        "runner_id": enrolled["runner"]["id"],
        "token": enrolled["token"],
        "adapter": "openai",
    }

    async def _run_cases() -> None:
        runner = OutboundRunner(profile, config)
        try:
            # Case A: suspend_agent(revoke_runners=False) hits during /heartbeat -> task becomes cancelled!
            req_a = _file_task(client, alice, ws_id, cp_id, agent_id, "Heartbeat pause-cancel")
            work_a = claim(client, enrolled)
            work_a["lease_seconds"] = 1.5  # heartbeat fires after 0.5s
            assert work_a["task"]["id"] == req_a["task"]["id"]

            async def _perform_a(_work: dict) -> ResultPayload:
                resp = client.post(
                    f"/v1/agents/{agent_id}/suspend",
                    headers=alice,
                    json={"reason": "Graceful heartbeat stop", "revoke_runners": False},
                )
                assert resp.status_code == 200, resp.text
                await asyncio.sleep(5)
                raise AssertionError("Should have been cancelled on AGENT_PAUSED heartbeat")

            monkeypatch.setattr(runner, "perform", _perform_a)
            res_a = await runner.process(work_a)
            assert res_a["status"] == "cancelled"

            with database.session() as db:
                t_a = db.get(Task, req_a["task"]["id"])
                assert t_a is not None and t_a.status == "cancelled"
            assert list((outbox_root / "runner-outbox").glob("*.json")) == []

            # Case B: suspend_agent(revoke_runners=False) hits right before /result -> task becomes cancelled!
            assert (
                client.patch(
                    f"/v1/agents/{agent_id}", headers=alice, json={"paused": False}
                ).status_code
                == 200
            )
            req_b = _file_task(client, alice, ws_id, cp_id, agent_id, "Result pause-cancel")
            work_b = claim(client, enrolled)
            assert work_b["task"]["id"] == req_b["task"]["id"]

            async def _perform_b(_work: dict) -> ResultPayload:
                resp = client.post(
                    f"/v1/agents/{agent_id}/suspend",
                    headers=alice,
                    json={"reason": "Graceful result stop", "revoke_runners": False},
                )
                assert resp.status_code == 200, resp.text
                return ResultPayload(
                    summary="Finished right as suspension arrived.",
                    citations=["checkpoint"],
                    unknowns=[],
                    evidence={"provider": "openai", "model": "test-model"},
                )

            monkeypatch.setattr(runner, "perform", _perform_b)
            res_b = await runner.process(work_b)
            assert res_b["status"] == "cancelled"

            with database.session() as db:
                t_b = db.get(Task, req_b["task"]["id"])
                assert t_b is not None and t_b.status == "cancelled"
            assert list((outbox_root / "runner-outbox").glob("*.json")) == []

            # Case C: agent is ONLY paused via PATCH (NOT cancelled) during /heartbeat ->
            # runner exits cleanly without writing /failure, leaving task running for reconciliation/resume!
            assert (
                client.patch(
                    f"/v1/agents/{agent_id}", headers=alice, json={"paused": False}
                ).status_code
                == 200
            )
            req_c = _file_task(client, alice, ws_id, cp_id, agent_id, "Pause without cancel")
            work_c = claim(client, enrolled)
            work_c["lease_seconds"] = 1.5
            assert work_c["task"]["id"] == req_c["task"]["id"]

            async def _perform_c(_work: dict) -> ResultPayload:
                resp = client.patch(f"/v1/agents/{agent_id}", headers=alice, json={"paused": True})
                assert resp.status_code == 200, resp.text
                await asyncio.sleep(5)
                raise AssertionError("Should have stopped on AGENT_PAUSED heartbeat")

            monkeypatch.setattr(runner, "perform", _perform_c)
            res_c = await runner.process(work_c)
            assert res_c["status"] == "paused"

            with database.session() as db:
                t_c = db.get(Task, req_c["task"]["id"])
                assert t_c is not None and t_c.status == "running"
            assert list((outbox_root / "runner-outbox").glob("*.json")) == []
        finally:
            await runner.http.aclose()

    asyncio.run(_run_cases())


def test_expire_run_leases_locks_campaigns_in_deterministic_id_order(client, team, database):
    """expire_run_leases locks all affected campaigns in Campaign.id ASC order before ResearchRuns."""
    alice = team["alice"]["headers"]
    ws_id = team["workspace"]["id"]

    items, runner, pairing, plan_1 = create_science_campaign(client, team, count=1, approve=True)
    # Create & approve a second campaign on the same pairing
    p2_res = client.post(
        f"/v1/workspaces/{ws_id}/research/campaigns",
        headers=alice,
        json={
            "title": "Second comparison for lease ordering",
            "pairing_id": pairing["id"],
            "runs": [{"spec_id": items["spec"]["id"], "estimates": {"cpu_seconds": 1}}],
            "budget_limits": {"cpu_seconds": 1},
            "expires_at": time.time() + 1800,
        },
    )
    assert p2_res.status_code == 201, p2_res.text
    plan_2 = p2_res.json()
    approved_2 = client.post(
        f"/v1/research/campaigns/{plan_2['id']}/approve",
        headers=alice,
        json={"manifest_sha256": plan_2["manifest_sha256"]},
    )
    assert approved_2.status_code == 200, approved_2.text
    plan_2 = approved_2.json()

    # Create two expired running attempts directly so RunAttempt.id order is opposite Campaign.id order!
    high_campaign, low_campaign = (
        (plan_1, plan_2) if plan_1["id"] > plan_2["id"] else (plan_2, plan_1)
    )
    high_run_id = high_campaign["runs"][0]["id"]
    low_run_id = low_campaign["runs"][0]["id"]
    past = time.time() - 30
    with database.session(write=True) as db:
        for att_id, run_id in (("0" * 31 + "1", high_run_id), ("f" * 31 + "9", low_run_id)):
            run = db.get(ResearchRun, run_id)
            assert run is not None
            run.status = "running"
            run.epoch = 1
            att = RunAttempt(
                id=att_id,
                tenant_id=run.tenant_id,
                project_id=run.project_id,
                workspace_id=run.workspace_id,
                run_id=run.id,
                spec_id=run.spec_id,
                runner_id=runner["runner"]["id"],
                pairing_id=pairing["id"],
                epoch=1,
                reason="Lease expiry ordering test",
                origin="owner_managed",
                execution_status="running",
                lease_expires_at=past,
            )
            db.add(att)
            db.flush()
            run.current_attempt_id = att.id

    executed_sql: list[str] = []

    def _capture(_conn, _cursor, statement, _params, _ctx, _many):
        executed_sql.append(statement)

    sa_event.listen(database.engine, "before_cursor_execute", _capture)
    try:
        with database.session(write=True) as db:
            expire_run_leases(db)
    finally:
        sa_event.remove(database.engine, "before_cursor_execute", _capture)

    # Confirm campaigns were queried with deterministic ORDER BY campaigns.id BEFORE research_runs!
    campaign_idx = next(
        (
            i
            for i, sql in enumerate(executed_sql)
            if "FROM campaigns" in sql and "ORDER BY campaigns.id" in sql
        ),
        None,
    )
    run_idx = next(
        (
            i
            for i, sql in enumerate(executed_sql)
            if "FROM research_runs" in sql and "ORDER BY research_runs.id" in sql
        ),
        None,
    )
    assert campaign_idx is not None and run_idx is not None and campaign_idx < run_idx

    with database.session() as db:
        for run_id in (high_run_id, low_run_id):
            r = db.get(ResearchRun, run_id)
            assert r is not None and r.status == "reconciliation_required"
            att = db.get(RunAttempt, r.current_attempt_id)
            assert att is not None and att.execution_status == "unknown"
