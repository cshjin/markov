"""Standing requests: triggers, limits, immutability, authority, access loss, CLI, MCP, Brief, exports."""

from __future__ import annotations

import json
import time
import uuid

import pytest
from conftest import register
from sqlalchemy import select, update
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload
from typer.testing import CliRunner

from markov.cli import app as cli_app
from markov.config import Settings
from markov.db import Database
from markov.main import create_app
from markov.mcp_server import server as mcp_server
from markov.models import (
    Event,
    StandingRequest,
    StandingRequestVersion,
    Task,
)
from markov.standing import evaluate_standing_requests, sweep_standing_requests


@pytest.fixture
def config(tmp_path) -> Settings:
    """Disable background evaluator in deterministic tests; live background test enables it."""
    import os

    return Settings(
        _env_file=None,
        database_url=os.environ.get(
            "MARKOV_TEST_DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}"
        ),
        data_dir=tmp_path,
        model_provider="mock",
        embedded_worker=False,
        standing_evaluator=False,
        demo_enabled=False,
    )


def publish_cp(client, headers, workspace_id, title="Next checkpoint", content="updated"):
    draft = client.post(
        f"/v1/workspaces/{workspace_id}/checkpoint-drafts",
        headers=headers,
        json={
            "title": title,
            "summary": f"{title} summary. Nothing was run.",
            "files": [{"path": "proposal.md", "content": content}],
        },
    )
    assert draft.status_code == 201, draft.text
    d = draft.json()["draft"]
    pub = client.post(
        f"/v1/checkpoint-drafts/{d['id']}/publish",
        headers=headers,
        json={"manifest_sha256": d["manifest_sha256"]},
    )
    assert pub.status_code == 200, pub.text
    return pub.json()


def make_agent(client, headers, project_id, handle, *, mode="hosted", policy="auto"):
    resp = client.post(
        "/v1/agents",
        headers=headers,
        json={
            "project_id": project_id,
            "name": handle.replace("-", " ").title(),
            "handle": handle,
            "execution_mode": mode,
            "policy": policy,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def create_rule(
    client,
    headers,
    workspace_id,
    *,
    trigger=None,
    target_id,
    title="Check latest state",
    body="Inspect changed files and list untested assumptions.",
    kind="analysis",
    max_firings=1,
    lifetime_days=7,
    expires_at=None,
    extra_template=None,
):
    payload = {
        "trigger": trigger or {"kind": "checkpoint_published"},
        "template": {
            "title": title,
            "body": body,
            "target_id": target_id,
            "kind": kind,
            **(extra_template or {}),
        },
        "max_firings": max_firings,
    }
    if expires_at is not None:
        payload["expires_at"] = expires_at
    else:
        payload["lifetime_days"] = lifetime_days
    return client.post(
        f"/v1/workspaces/{workspace_id}/standing-requests",
        headers=headers,
        json=payload,
    )


def enroll_agent(client, headers, agent_id, *, name="Test runner"):
    response = client.post(f"/v1/agents/{agent_id}/enrollments", headers=headers)
    assert response.status_code == 201, response.text
    enrolled = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": response.json()["enrollment_token"],
            "name": name,
            "platform": "Linux test",
            "adapter": "openai",
            "recipes": [],
            "facility_profiles": [],
        },
    )
    assert enrolled.status_code == 201, enrolled.text
    data = enrolled.json()
    return {**data, "headers": {"Authorization": f"Bearer {data['token']}"}}


def wait_until(predicate, *, timeout=5.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return predicate()


def test_checkpoint_published_trigger_freezes_event_checkpoint_and_deduplicates(
    client, team, database, config
):
    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    agent = team["agent"]

    # Reserved standing: idempotency key prefix must be rejected on HTTP routes.
    bad_key = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice["headers"], "Idempotency-Key": "standing:manual-attempt-1"},
        json={
            "title": "Should fail",
            "body": "Trying reserved prefix.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": agent["id"],
            "kind": "analysis",
        },
    )
    assert bad_key.status_code == 422, bad_key.text
    assert bad_key.json()["error"]["code"] == "RESERVED_IDEMPOTENCY_KEY"

    # Mark brief as viewed before creating rule + publishing checkpoints.
    brief_before = client.get(f"/v1/workspaces/{ws_id}/brief", headers=alice["headers"]).json()
    client.post(
        f"/v1/workspaces/{ws_id}/viewed",
        headers=alice["headers"],
        json={"cursor": brief_before["cursor"]},
    )

    resp = create_rule(
        client,
        alice["headers"],
        ws_id,
        target_id=agent["id"],
        title="Review every new checkpoint",
        max_firings=2,
    )
    assert resp.status_code == 201, resp.text
    rule = resp.json()
    assert rule["status"] == "active"
    assert rule["firings_used"] == 0

    # Publish two checkpoints back-to-back before evaluating.
    c2 = publish_cp(client, alice["headers"], ws_id, title="Checkpoint two", content="# c2")
    c3 = publish_cp(client, alice["headers"], ws_id, title="Checkpoint three", content="# c3")

    evaluate_standing_requests(database, config)
    # Second evaluation must not duplicate firings.
    evaluate_standing_requests(database, config)

    detail = client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()
    assert detail["status"] == "exhausted"
    assert detail["firings_used"] == 2
    assert len(detail["firings"]) == 2
    assert all(f["outcome"] == "fired" for f in detail["firings"])

    # Each firing froze its own checkpoint (c2 and c3).
    task_ids = [f["task_id"] for f in reversed(detail["firings"])]
    t2 = client.get(f"/v1/tasks/{task_ids[0]}", headers=alice["headers"]).json()
    t3 = client.get(f"/v1/tasks/{task_ids[1]}", headers=alice["headers"]).json()
    assert t2["checkpoint_id"] == c2["id"]
    assert t3["checkpoint_id"] == c3["id"]
    assert t2["manifest"]["standing_request"]["id"] == rule["id"]
    assert t2["manifest"]["standing_request"]["version_id"] == rule["current_version_id"]
    assert t2["manifest"]["standing_request"]["sequence"] == 1
    assert t2["standing_request"]["id"] == rule["id"]

    # Check request, message, and inbox deduplication (no second agent_task notice).
    ws = client.get(f"/v1/workspaces/{ws_id}", headers=alice["headers"]).json()
    filed_requests = [r for r in ws["requests"] if r.get("standing_request_id") == rule["id"]]
    assert len(filed_requests) == 2
    filed_messages = [
        m for m in ws["messages"] if (m.get("provenance") or {}).get("standing_request")
    ]
    assert len(filed_messages) == 2
    assert "Filed by standing request" in filed_messages[0]["body"]

    inbox = client.get("/v1/inbox", headers=alice["headers"]).json()
    standing_inbox = [
        i for i in inbox if (i.get("refs") or {}).get("standing_request_id") == rule["id"]
    ]
    assert len(standing_inbox) == 2
    assert all(i["kind"] == "update" for i in standing_inbox)
    assert not any(
        i["kind"] == "agent_task" and (i.get("refs") or {}).get("task_id") in set(task_ids)
        for i in inbox
    )

    # System rule events appear in the creator's own "since you last looked".
    brief_after = client.get(
        f"/v1/workspaces/{ws_id}/brief?since=last_viewed", headers=alice["headers"]
    ).json()
    assert brief_after["since"]["counts"].get("standing_request.fired") == 2


def test_task_ended_succeeded_and_ended_modes_including_reconciled_and_declined(
    client, team, database, config
):
    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    agent = team["agent"]
    runner = enroll(client, team)

    # 1. One-shot trigger must reject max_firings != 1.
    t_open = create_request(client, team, title="Task one").json()["task"]
    bad_limit = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "task_ended", "task_id": t_open["id"], "mode": "succeeded"},
        target_id=agent["id"],
        max_firings=2,
    )
    assert bad_limit.status_code == 422

    # 2. mode="succeeded" fires on task.completed and sets source_task_id.
    rule_ok = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "task_ended", "task_id": t_open["id"], "mode": "succeeded"},
        target_id=agent["id"],
        title="Follow up on succeeded task",
    ).json()
    work = claim(client, runner)
    assert work["task"]["id"] == t_open["id"]
    res = client.post(
        f"/v1/tasks/{t_open['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    )
    assert res.status_code == 200, res.text
    evaluate_standing_requests(database, config)

    detail_ok = client.get(
        f"/v1/standing-requests/{rule_ok['id']}", headers=alice["headers"]
    ).json()
    assert detail_ok["status"] == "exhausted"
    followup = client.get(
        f"/v1/tasks/{detail_ok['firings'][0]['task_id']}", headers=alice["headers"]
    ).json()
    assert followup["manifest"]["source_task_id"] == t_open["id"]

    # Cancel follow-up so queue stays clear.
    client.post(f"/v1/tasks/{followup['id']}/cancel", headers=alice["headers"])

    # 3. mode="succeeded" pauses when task ends via reconciliation; mode="ended" fires!
    t_rec = create_request(client, team, title="Task to reconcile").json()["task"]
    rule_succ_only = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "task_ended", "task_id": t_rec["id"], "mode": "succeeded"},
        target_id=agent["id"],
        title="Should pause on failure",
    ).json()
    rule_any_end = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "task_ended", "task_id": t_rec["id"], "mode": "ended"},
        target_id=agent["id"],
        title="Diagnose any end",
    ).json()
    work2 = claim(client, runner)
    assert work2["task"]["id"] == t_rec["id"]
    # Expire lease so task enters reconciling.
    with database.session(write=True) as db:
        from markov.models import Attempt
        from markov.tasks import expire_leases

        db.execute(
            update(Attempt)
            .where(Attempt.id == work2["attempt"]["id"])
            .values(expires_at=time.time() - 10)
        )
        expire_leases(db)
    reconciled = client.post(
        f"/v1/tasks/{t_rec['id']}/reconcile",
        headers=alice["headers"],
        json={"outcome": "failed", "note": "Worker died mid-run."},
    )
    assert reconciled.status_code == 200, reconciled.text

    # Confirm task.reconciled event carries outcome in refs.
    with database.session() as db:
        rec_ev = db.scalar(
            select(Event).where(Event.workspace_id == ws_id, Event.kind == "task.reconciled")
        )
        assert rec_ev is not None
        assert rec_ev.refs.get("outcome") == "failed"

    evaluate_standing_requests(database, config)
    d_succ = client.get(
        f"/v1/standing-requests/{rule_succ_only['id']}", headers=alice["headers"]
    ).json()
    assert d_succ["status"] == "paused"
    assert "failed" in (d_succ["paused_reason"] or "")
    assert d_succ["firings_used"] == 0

    d_any = client.get(
        f"/v1/standing-requests/{rule_any_end['id']}", headers=alice["headers"]
    ).json()
    assert d_any["status"] == "exhausted"
    diag_task = client.get(
        f"/v1/tasks/{d_any['firings'][0]['task_id']}", headers=alice["headers"]
    ).json()
    assert diag_task["manifest"]["source_task_id"] is None
    assert "ended with status failed" in diag_task["goal"]

    # 4. approval.declined matches mode="ended".
    manual_agent = make_agent(
        client, alice["headers"], team["project"]["id"], "alice-manual", policy="manual"
    )
    declined_task = create_request(
        client, team, target_id=manual_agent["id"], title="Needs approval"
    ).json()["task"]
    assert declined_task["status"] == "approval_required"
    rule_decl = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "task_ended", "task_id": declined_task["id"], "mode": "ended"},
        target_id=agent["id"],
        title="Handle declined approval",
    ).json()
    approval_id = declined_task["approval"]["id"]
    dec = client.post(
        f"/v1/approvals/{approval_id}/resolve",
        headers=alice["headers"],
        json={
            "manifest_sha256": declined_task["manifest_sha256"],
            "approved": False,
            "note": "Not now",
        },
    )
    assert dec.status_code == 200, dec.text
    evaluate_standing_requests(database, config)
    d_decl = client.get(f"/v1/standing-requests/{rule_decl['id']}", headers=alice["headers"]).json()
    assert d_decl["status"] == "exhausted"


def test_fleet_barrier_inside_fleet_and_outside_fleet_and_paused_fleet_refusal(
    client, team, database, config
):
    alice = team["alice"]
    proj_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp1 = team["checkpoint"]

    lead = team["agent"]
    worker1 = make_agent(client, alice["headers"], proj_id, "fleet-w1", mode="connector")
    worker2 = make_agent(client, alice["headers"], proj_id, "fleet-w2", mode="connector")
    synth = make_agent(client, alice["headers"], proj_id, "fleet-synth", mode="hosted")
    outsider_agent = make_agent(client, alice["headers"], proj_id, "outside-agent", mode="hosted")

    # Non-fleet task rejected for fleet_barrier.
    plain = create_request(client, team, title="Plain task").json()["task"]
    bad = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "fleet_barrier", "task_id": plain["id"]},
        target_id=synth["id"],
    )
    assert bad.status_code == 422
    client.post(f"/v1/tasks/{plain['id']}/cancel", headers=alice["headers"])

    # Create fleet and add lead, worker1, worker2, synth (NOT outsider_agent).
    fleet = client.post(
        "/v1/fleets",
        headers=alice["headers"],
        json={"project_id": proj_id, "handle": "alpha-fleet", "name": "Alpha"},
    ).json()
    for a in (lead, worker1, worker2, synth):
        m = client.post(
            f"/v1/fleets/{fleet['id']}/members",
            headers=alice["headers"],
            json={"agent_id": a["id"]},
        )
        assert m.status_code == 201, m.text

    # Submit parent fleet task on cp1.
    batch = client.post(
        f"/v1/fleets/{fleet['id']}/delegations",
        headers={**alice["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "workspace_id": ws_id,
            "checkpoint_id": cp1["id"],
            "items": [
                {
                    "target_agent_id": lead["id"],
                    "kind": "analysis",
                    "title": "Parent fanout",
                    "body": "Delegate two child analyses.",
                }
            ],
        },
    )
    assert batch.status_code == 201, batch.text
    parent = batch.json()["delegations"][0]["task"]

    # Create two barrier rules: one targeting fleet member `synth`, one targeting `outsider_agent`.
    in_fleet_rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "fleet_barrier", "task_id": parent["id"]},
        target_id=synth["id"],
        title="Synthesize fleet pool",
    ).json()
    out_fleet_rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "fleet_barrier", "task_id": parent["id"]},
        target_id=outsider_agent["id"],
        title="Summarize children outside fleet",
    ).json()

    lead_runner = enroll_agent(client, alice["headers"], lead["id"], name="Lead runner")
    w1_runner = enroll_agent(client, alice["headers"], worker1["id"], name="W1 runner")
    w2_runner = enroll_agent(client, alice["headers"], worker2["id"], name="W2 runner")

    parent_claim = claim(client, lead_runner)
    assert parent_claim["task"]["id"] == parent["id"]

    # Parent delegates two children.
    c1_resp = client.post(
        f"/v1/tasks/{parent['id']}/attempts/{parent_claim['attempt']['id']}/delegations",
        headers={**lead_runner["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "epoch": parent_claim["attempt"]["epoch"],
            "target_agent_id": worker1["id"],
            "kind": "analysis",
            "title": "Child one",
            "body": "Inspect part 1.",
        },
    )
    assert c1_resp.status_code == 201, c1_resp.text
    child1 = c1_resp.json()["task"]
    c2_resp = client.post(
        f"/v1/tasks/{parent['id']}/attempts/{parent_claim['attempt']['id']}/delegations",
        headers={**lead_runner["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "epoch": parent_claim["attempt"]["epoch"],
            "target_agent_id": worker2["id"],
            "kind": "analysis",
            "title": "Child two",
            "body": "Inspect part 2.",
        },
    )
    assert c2_resp.status_code == 201, c2_resp.text
    child2 = c2_resp.json()["task"]

    # Verify tasks.parent_task_id column is populated!
    with database.session() as db:
        assert db.get(Task, child1["id"]).parent_task_id == parent["id"]
        assert db.get(Task, child2["id"]).parent_task_id == parent["id"]

    # Publish a newer checkpoint cp2 BEFORE the barrier fires!
    cp2 = publish_cp(client, alice["headers"], ws_id, title="Newer cp2", content="# newer")

    # Finish parent while children are still open -> neither rule may fire yet.
    assert (
        client.post(
            f"/v1/tasks/{parent['id']}/attempts/{parent_claim['attempt']['id']}/result",
            headers=lead_runner["headers"],
            json=result_payload(parent_claim),
        ).status_code
        == 200
    )
    evaluate_standing_requests(database, config)
    assert (
        client.get(f"/v1/standing-requests/{in_fleet_rule['id']}", headers=alice["headers"]).json()[
            "status"
        ]
        == "active"
    )

    # Finish child 1 (succeeded); child 2 still queued -> still must not fire!
    w1_claim = claim(client, w1_runner)
    assert (
        client.post(
            f"/v1/tasks/{child1['id']}/attempts/{w1_claim['attempt']['id']}/result",
            headers=w1_runner["headers"],
            json=result_payload(w1_claim),
        ).status_code
        == 200
    )
    evaluate_standing_requests(database, config)
    assert (
        client.get(f"/v1/standing-requests/{in_fleet_rule['id']}", headers=alice["headers"]).json()[
            "status"
        ]
        == "active"
    )

    # Fail child 2 -> now parent + all children are terminal -> BOTH rules fire ONCE!
    w2_claim = claim(client, w2_runner)
    assert (
        client.post(
            f"/v1/tasks/{child2['id']}/attempts/{w2_claim['attempt']['id']}/failure",
            headers=w2_runner["headers"],
            json={"epoch": w2_claim["attempt"]["epoch"], "error": "Simulated child failure"},
        ).status_code
        == 200
    )
    evaluate_standing_requests(database, config)
    evaluate_standing_requests(database, config)  # idempotent!

    in_detail = client.get(
        f"/v1/standing-requests/{in_fleet_rule['id']}", headers=alice["headers"]
    ).json()
    assert in_detail["status"] == "exhausted"
    assert len(in_detail["firings"]) == 1
    in_task = client.get(
        f"/v1/tasks/{in_detail['firings'][0]['task_id']}", headers=alice["headers"]
    ).json()
    # Filed INSIDE fleet, freezing parent's checkpoint (cp1), with children's results in pool!
    assert in_task["fleet_id"] == fleet["id"]
    assert in_task["checkpoint_id"] == cp1["id"]
    pool_task_ids = {ref["task_id"] for ref in in_task["manifest"]["fleet_pool_refs"]}
    assert child1["id"] in pool_task_ids

    out_detail = client.get(
        f"/v1/standing-requests/{out_fleet_rule['id']}", headers=alice["headers"]
    ).json()
    assert out_detail["status"] == "exhausted"
    out_task = client.get(
        f"/v1/tasks/{out_detail['firings'][0]['task_id']}", headers=alice["headers"]
    ).json()
    # Filed OUTSIDE fleet, freezing current checkpoint (cp2), listing children in body!
    assert out_task["fleet_id"] is None
    assert out_task["checkpoint_id"] == cp2["id"]
    assert child1["id"][:8] in out_task["goal"]
    assert child2["id"][:8] in out_task["goal"]
    assert "succeeded" in out_task["goal"] and "failed" in out_task["goal"]

    # Paused fleet refuses in-fleet barrier without falling back to filing outside the fleet!
    batch2 = client.post(
        f"/v1/fleets/{fleet['id']}/delegations",
        headers={**alice["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "workspace_id": ws_id,
            "checkpoint_id": cp2["id"],
            "items": [
                {
                    "target_agent_id": lead["id"],
                    "kind": "analysis",
                    "title": "Parent two",
                    "body": "No children.",
                }
            ],
        },
    ).json()
    parent2 = batch2["delegations"][0]["task"]
    paused_rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "fleet_barrier", "task_id": parent2["id"]},
        target_id=synth["id"],
        title="Must refuse when fleet paused",
    ).json()
    p2_claim = claim(client, lead_runner)
    # Pause the fleet BEFORE parent2 finishes.
    cur_fleet = client.get(f"/v1/fleets/{fleet['id']}", headers=alice["headers"]).json()
    assert (
        client.patch(
            f"/v1/fleets/{fleet['id']}",
            headers={**alice["headers"], "If-Match": str(cur_fleet["version"])},
            json={"status": "paused"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/tasks/{parent2['id']}/attempts/{p2_claim['attempt']['id']}/result",
            headers=lead_runner["headers"],
            json=result_payload(p2_claim),
        ).status_code
        == 200
    )
    evaluate_standing_requests(database, config)
    paused_detail = client.get(
        f"/v1/standing-requests/{paused_rule['id']}", headers=alice["headers"]
    ).json()
    assert paused_detail["status"] == "paused"
    assert paused_detail["firings_used"] == 0
    assert paused_detail["firings"][0]["outcome"] == "refused"
    assert paused_detail["firings"][0]["task_id"] is None


def test_request_answered_freezes_request_checkpoint_and_declined_pauses(
    client, team, database, config
):
    alice, bob = team["alice"], team["bob"]
    ws_id = team["workspace"]["id"]
    cp1 = team["checkpoint"]

    q1 = create_request(
        client,
        team,
        title="Should we use 30s leases?",
        target_kind="human",
        target_id=bob["user"]["id"],
        kind="clarification",
    ).json()["request"]
    q2 = create_request(
        client,
        team,
        title="Declinable question",
        target_kind="human",
        target_id=bob["user"]["id"],
        kind="clarification",
    ).json()["request"]

    # Publish c2 so exploration current checkpoint moves past q1's checkpoint!
    publish_cp(client, alice["headers"], ws_id, title="Later c2", content="# c2")

    r_ans = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "request_answered", "request_id": q1["id"]},
        target_id=team["agent"]["id"],
        title="Use Bob's answer",
    ).json()
    r_dec = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "request_answered", "request_id": q2["id"]},
        target_id=team["agent"]["id"],
        title="Should pause if declined",
    ).json()

    # Bob answers q1 and declines q2.
    assert (
        client.post(
            f"/v1/requests/{q1['id']}/resolve",
            headers=bob["headers"],
            json={"response": "Yes, 30s leases with reconciliation.", "outcome": "answered"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/requests/{q2['id']}/resolve",
            headers=bob["headers"],
            json={"response": "Out of scope.", "outcome": "declined"},
        ).status_code
        == 200
    )

    evaluate_standing_requests(database, config)

    d_ans = client.get(f"/v1/standing-requests/{r_ans['id']}", headers=alice["headers"]).json()
    assert d_ans["status"] == "exhausted"
    task = client.get(
        f"/v1/tasks/{d_ans['firings'][0]['task_id']}", headers=alice["headers"]
    ).json()
    # Must freeze q1's own checkpoint (cp1), so Bob's answer is in frozen human_responses!
    assert task["checkpoint_id"] == cp1["id"]
    assert any(h["request_id"] == q1["id"] for h in task["manifest"]["human_responses"])

    d_dec = client.get(f"/v1/standing-requests/{r_dec['id']}", headers=alice["headers"]).json()
    assert d_dec["status"] == "paused"
    assert d_dec["firings_used"] == 0
    assert "declined" in (d_dec["paused_reason"] or "").lower()


def test_loop_protection_and_provenance(client, team, database, config):
    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    runner = enroll(client, team)

    # Cannot name a task that does not exist yet.
    missing = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "task_ended", "task_id": "a" * 32, "mode": "ended"},
        target_id=team["agent"]["id"],
    )
    assert missing.status_code == 404

    rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        target_id=team["agent"]["id"],
        max_firings=5,
    ).json()

    publish_cp(client, alice["headers"], ws_id, title="Trigger loop check", content="# check")
    evaluate_standing_requests(database, config)
    detail = client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()
    assert detail["firings_used"] == 1
    task_id = detail["firings"][0]["task_id"]

    # Complete the rule-filed task.
    work = claim(client, runner)
    assert work["task"]["id"] == task_id
    assert (
        client.post(
            f"/v1/tasks/{task_id}/attempts/{work['attempt']['id']}/result",
            headers=runner["headers"],
            json=result_payload(work),
        ).status_code
        == 200
    )

    # Re-evaluate: rule-filed request/task/result must NOT emit checkpoint.published or request.answered!
    evaluate_standing_requests(database, config)
    after = client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()
    assert after["firings_used"] == 1

    # Every lifecycle event for the filed task records the rule provenance.
    with database.session() as db:
        evs = list(
            db.scalars(
                select(Event).where(
                    Event.workspace_id == ws_id, Event.refs["task_id"].as_string() == task_id
                )
            )
        )
        assert {e.kind for e in evs} >= {"request.created", "task.claimed", "task.completed"}
        assert all(e.refs.get("standing_request_id") == rule["id"] for e in evs)


def test_access_loss_no_inbox_leak_and_archived_exploration(client, team, database, config):
    alice, bob = team["alice"], team["bob"]
    proj_id = team["project"]["id"]
    bob_agent = make_agent(client, bob["headers"], proj_id, "bob-agent")

    # Create a restricted exploration with Alice (owner) and Bob (member).
    ws = client.post(
        f"/v1/projects/{proj_id}/workspaces",
        headers=alice["headers"],
        json={
            "title": "Restricted study",
            "goal": "Check access revocation.",
            "visibility": "restricted",
            "member_ids": [bob["user"]["id"]],
        },
    ).json()
    publish_cp(client, alice["headers"], ws["id"], title="Initial restricted", content="# r1")

    bob_rule = create_rule(
        client,
        bob["headers"],
        ws["id"],
        target_id=bob_agent["id"],
        title="Bob watches restricted",
    ).json()

    # Alice removes Bob from the exploration audience.
    cur_ws = client.get(f"/v1/workspaces/{ws['id']}", headers=alice["headers"]).json()["workspace"]
    assert (
        client.patch(
            f"/v1/workspaces/{ws['id']}",
            headers={**alice["headers"], "If-Match": str(cur_ws["version"])},
            json={"member_ids": []},
        ).status_code
        == 200
    )

    # Alice publishes a new checkpoint -> evaluator skips with generic reason & pauses on exploration ONLY.
    publish_cp(client, alice["headers"], ws["id"], title="Secret update", content="# r2")
    evaluate_standing_requests(database, config)

    # Alice sees Bob's rule paused on the exploration.
    alice_view = client.get(
        f"/v1/standing-requests/{bob_rule['id']}", headers=alice["headers"]
    ).json()
    assert alice_view["status"] == "paused"
    assert alice_view["paused_reason"] == "Access unavailable."
    assert alice_view["firings"][0]["outcome"] == "skipped"

    # Bob receives NOTHING in his inbox about the exploration he can no longer read.
    bob_inbox = client.get("/v1/inbox", headers=bob["headers"]).json()
    assert not any(i.get("workspace_id") == ws["id"] for i in bob_inbox)
    assert (
        client.get(f"/v1/standing-requests/{bob_rule['id']}", headers=bob["headers"]).status_code
        == 404
    )

    # Archived exploration: rule pauses with stated reason AND notifies creator who still has access.
    alice_rule = create_rule(
        client, alice["headers"], ws["id"], target_id=team["agent"]["id"], title="Alice watches"
    ).json()
    cur_ws2 = client.get(f"/v1/workspaces/{ws['id']}", headers=alice["headers"]).json()["workspace"]
    assert (
        client.patch(
            f"/v1/workspaces/{ws['id']}",
            headers={**alice["headers"], "If-Match": str(cur_ws2["version"])},
            json={"status": "archived"},
        ).status_code
        == 200
    )
    # Creating a new rule in an archived exploration returns 409.
    assert (
        create_rule(
            client, alice["headers"], ws["id"], target_id=team["agent"]["id"], title="Blocked"
        ).status_code
        == 409
    )
    sweep_standing_requests(database)
    arch_view = client.get(
        f"/v1/standing-requests/{alice_rule['id']}", headers=alice["headers"]
    ).json()
    assert arch_view["status"] == "paused"
    assert "archived" in (arch_view["paused_reason"] or "").lower()
    alice_inbox = client.get("/v1/inbox", headers=alice["headers"]).json()
    assert any(
        (i.get("refs") or {}).get("standing_request_id") == alice_rule["id"] for i in alice_inbox
    )


def test_recipe_standing_request_requires_exact_approval(client, team, database, config):
    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    recipe = {
        "id": "unit_tests",
        "name": "Run unit tests",
        "argv": ["python", "-m", "pytest"],
        "workspace": "/tmp/example",
        "timeout_seconds": 60,
        "description": "Run tests",
    }
    runner = enroll(client, team, adapter="recipes", recipes=[recipe])

    rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        target_id=team["agent"]["id"],
        title="Run recipe on checkpoint",
        kind="experiment",
        extra_template={"runner_id": runner["runner"]["id"], "recipe_id": "unit_tests"},
    )
    assert rule.status_code == 201, rule.text
    rule_id = rule.json()["id"]

    publish_cp(client, alice["headers"], ws_id, title="Testable checkpoint", content="# test")
    evaluate_standing_requests(database, config)

    detail = client.get(f"/v1/standing-requests/{rule_id}", headers=alice["headers"]).json()
    assert detail["status"] == "exhausted"
    task = client.get(
        f"/v1/tasks/{detail['firings'][0]['task_id']}", headers=alice["headers"]
    ).json()
    assert task["status"] == "approval_required"
    assert task["approval"]["status"] == "pending"
    assert task["approval"]["manifest_sha256"] == task["manifest_sha256"]

    inbox = client.get("/v1/inbox", headers=alice["headers"]).json()
    assert any(
        i["kind"] == "approval" and (i.get("refs") or {}).get("task_id") == task["id"]
        for i in inbox
    )


def test_immutable_versions_and_edit_restrictions(client, team, database, config):
    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        target_id=team["agent"]["id"],
        title="Version one title",
        max_firings=3,
    ).json()
    v1_id = rule["current_version_id"]

    # Fire once with v1.
    publish_cp(client, alice["headers"], ws_id, title="For v1", content="# v1")
    evaluate_standing_requests(database, config)
    d1 = client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()
    t1_id = d1["firings"][0]["task_id"]

    # Cannot change trigger or expiry or lower max_firings below firings_used or above ceiling.
    assert (
        client.patch(
            f"/v1/standing-requests/{rule['id']}",
            headers=alice["headers"],
            json={"trigger": {"kind": "checkpoint_published"}, "max_firings": 2},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/v1/standing-requests/{rule['id']}",
            headers=alice["headers"],
            json={"expires_at": time.time() + 100000, "max_firings": 2},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            f"/v1/standing-requests/{rule['id']}",
            headers=alice["headers"],
            json={"max_firings": 11},
        ).status_code
        == 422
    )

    # Edit template -> creates immutable v2; v1 and already-filed task stay untouched!
    edited = client.patch(
        f"/v1/standing-requests/{rule['id']}",
        headers=alice["headers"],
        json={
            "template": {
                "title": "Version two title",
                "body": "Updated inspection instructions.",
                "target_id": team["agent"]["id"],
                "kind": "analysis",
            },
            "max_firings": 2,
        },
    )
    assert edited.status_code == 200, edited.text
    v2_id = edited.json()["current_version_id"]
    assert v2_id != v1_id
    assert len(edited.json()["versions"]) == 2
    assert edited.json()["expires_at"] == rule["expires_at"]
    assert edited.json()["firings_used"] == 1

    # ORM guard refuses updating a StandingRequestVersion row!
    with pytest.raises(ValueError, match="immutable"), database.session(write=True) as db:
        ver = db.get(StandingRequestVersion, v1_id)
        assert ver is not None
        ver.sha256 = "0" * 64
        db.flush()

    # Fire again -> uses v2; earlier task still carries v1!
    publish_cp(client, alice["headers"], ws_id, title="For v2", content="# v2")
    evaluate_standing_requests(database, config)
    d2 = client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()
    assert d2["status"] == "exhausted"
    t1 = client.get(f"/v1/tasks/{t1_id}", headers=alice["headers"]).json()
    t2 = client.get(f"/v1/tasks/{d2['firings'][0]['task_id']}", headers=alice["headers"]).json()
    assert t1["title"] == "Version one title"
    assert t1["manifest"]["standing_request"]["version_id"] == v1_id
    assert t2["title"] == "Version two title"
    assert t2["manifest"]["standing_request"]["version_id"] == v2_id

    # Exhausted rule cannot be edited or resumed.
    assert (
        client.patch(
            f"/v1/standing-requests/{rule['id']}",
            headers=alice["headers"],
            json={"max_firings": 3},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/v1/standing-requests/{rule['id']}/resume", headers=alice["headers"]
        ).status_code
        == 409
    )


def test_pause_resume_failures_hourly_limits_expiry_and_db_restore(client, team, database, config):
    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    agent = team["agent"]

    # 1. Pause skips events during pause; resume catches up to latest cursor.
    rule = create_rule(client, alice["headers"], ws_id, target_id=agent["id"], max_firings=5).json()
    assert (
        client.post(
            f"/v1/standing-requests/{rule['id']}/pause",
            headers=alice["headers"],
            json={"reason": "Hold on"},
        ).status_code
        == 200
    )
    publish_cp(client, alice["headers"], ws_id, title="While paused", content="# paused")
    evaluate_standing_requests(database, config)
    assert (
        client.post(
            f"/v1/standing-requests/{rule['id']}/resume", headers=alice["headers"]
        ).status_code
        == 200
    )
    evaluate_standing_requests(database, config)
    d = client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()
    assert d["firings_used"] == 0

    # 2. Three consecutive refusals (paused agent) pause the rule without using firings.
    assert (
        client.patch(
            f"/v1/agents/{agent['id']}", headers=alice["headers"], json={"paused": True}
        ).status_code
        == 200
    )
    for i in range(3):
        publish_cp(client, alice["headers"], ws_id, title=f"Refusal {i}", content=f"# r{i}")
        evaluate_standing_requests(database, config)
    d_ref = client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()
    assert d_ref["status"] == "paused"
    assert d_ref["firings_used"] == 0
    assert d_ref["consecutive_failures"] == 3
    assert all(f["outcome"] == "refused" for f in d_ref["firings"])

    # Unpause agent and resume -> resets consecutive_failures to 0.
    assert (
        client.patch(
            f"/v1/agents/{agent['id']}", headers=alice["headers"], json={"paused": False}
        ).status_code
        == 200
    )
    resumed = client.post(
        f"/v1/standing-requests/{rule['id']}/resume", headers=alice["headers"]
    ).json()
    assert resumed["status"] == "active"
    assert resumed["consecutive_failures"] == 0

    # Cancel rule #1 before testing hourly limits.
    assert (
        client.post(
            f"/v1/standing-requests/{rule['id']}/cancel", headers=alice["headers"]
        ).status_code
        == 200
    )

    # 3. Sliding-window per-rule hourly limit (6/hour).
    hr_rule = create_rule(
        client, alice["headers"], ws_id, target_id=agent["id"], max_firings=10
    ).json()
    for i in range(7):
        publish_cp(client, alice["headers"], ws_id, title=f"Hour cp {i}", content=f"# h{i}")
        evaluate_standing_requests(database, config)
    d_hr = client.get(f"/v1/standing-requests/{hr_rule['id']}", headers=alice["headers"]).json()
    assert d_hr["firings_used"] == 6
    assert d_hr["consecutive_failures"] == 0
    assert d_hr["firings"][0]["outcome"] == "skipped"
    assert "hourly" in (d_hr["firings"][0]["reason"] or "").lower()
    client.post(f"/v1/standing-requests/{hr_rule['id']}/cancel", headers=alice["headers"])

    # 4. DB restore detection: cursor past latest event pauses without replaying!
    restore_rule = create_rule(
        client, alice["headers"], ws_id, target_id=agent["id"], max_firings=2
    ).json()
    with database.session(write=True) as db:
        row = db.get(StandingRequest, restore_rule["id"])
        assert row is not None
        row.cursor_seq = 999999
    evaluate_standing_requests(database, config)
    d_rest = client.get(
        f"/v1/standing-requests/{restore_rule['id']}", headers=alice["headers"]
    ).json()
    assert d_rest["status"] == "paused"
    assert d_rest["firings_used"] == 0
    assert d_rest["cursor_seq"] == 999999  # Never reset to 0!
    assert "restore" in (d_rest["paused_reason"] or "").lower()

    # 5. Expiry checked before firing and by sweep.
    exp_rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        target_id=agent["id"],
        expires_at=time.time() + 10,
    ).json()
    publish_cp(client, alice["headers"], ws_id, title="After expiry", content="# exp")
    evaluate_standing_requests(database, config, now=time.time() + 60)
    d_exp = client.get(f"/v1/standing-requests/{exp_rule['id']}", headers=alice["headers"]).json()
    assert d_exp["status"] == "expired"
    assert d_exp["firings_used"] == 0

    # 6. Resume stays paused (409) when named task already ended.
    t_end = create_request(client, team, title="Task ending while paused").json()["task"]
    paused_task_rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "task_ended", "task_id": t_end["id"], "mode": "ended"},
        target_id=agent["id"],
    ).json()
    assert (
        client.post(
            f"/v1/standing-requests/{paused_task_rule['id']}/pause", headers=alice["headers"]
        ).status_code
        == 200
    )
    assert (
        client.post(f"/v1/tasks/{t_end['id']}/cancel", headers=alice["headers"]).status_code == 200
    )
    cant_resume = client.post(
        f"/v1/standing-requests/{paused_task_rule['id']}/resume", headers=alice["headers"]
    )
    assert cant_resume.status_code == 409
    assert (
        client.get(
            f"/v1/standing-requests/{paused_task_rule['id']}", headers=alice["headers"]
        ).json()["status"]
        == "paused"
    )


def test_authority_matrix_runner_mcp_and_cross_owner_agents(client, team):
    alice, bob = team["alice"], team["bob"]
    carol = register(client, "carol")
    proj_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    bob_agent = make_agent(client, bob["headers"], proj_id, "bob-own-agent")
    alice_hosted = make_agent(client, alice["headers"], proj_id, "alice-hosted")
    bob_hosted = make_agent(client, bob["headers"], proj_id, "bob-hosted")
    runner = enroll(client, team)

    # Cross-owner agent refused on target, peer, gap-finder, and roundtable.
    assert (
        create_rule(client, alice["headers"], ws_id, target_id=bob_agent["id"]).status_code == 403
    )
    assert (
        create_rule(
            client,
            alice["headers"],
            ws_id,
            target_id=alice_hosted["id"],
            extra_template={"peer_agent_id": bob_hosted["id"]},
        ).status_code
        == 403
    )
    assert (
        create_rule(
            client,
            alice["headers"],
            ws_id,
            target_id=alice_hosted["id"],
            extra_template={"gap_finder_agent_id": bob_hosted["id"]},
        ).status_code
        == 403
    )
    assert (
        create_rule(
            client,
            alice["headers"],
            ws_id,
            target_id=alice_hosted["id"],
            extra_template={"roundtable_agent_ids": [bob_hosted["id"]]},
        ).status_code
        == 403
    )

    # Alice creates a rule in Alice's exploration.
    rule = create_rule(client, alice["headers"], ws_id, target_id=team["agent"]["id"]).json()

    # Outsider Carol gets 404 everywhere (including with X-Markov-Client: mcp).
    for method, path, body in [
        ("GET", f"/v1/workspaces/{ws_id}/standing-requests", None),
        ("GET", f"/v1/standing-requests/{rule['id']}", None),
        ("POST", f"/v1/standing-requests/{rule['id']}/pause", {}),
        ("POST", f"/v1/standing-requests/{rule['id']}/resume", {}),
        ("POST", f"/v1/standing-requests/{rule['id']}/cancel", {}),
    ]:
        r = client.request(method, path, headers=carol["headers"], json=body)
        assert r.status_code == 404, f"{method} {path} -> {r.status_code}"
        r_mcp = client.request(
            method, path, headers={**carol["headers"], "X-Markov-Client": "mcp"}, json=body
        )
        assert r_mcp.status_code == 404

    # Bob (non-creator, non-owner of workspace, non-owner of agent): can read, cannot edit/pause/resume/cancel.
    assert (
        client.get(f"/v1/standing-requests/{rule['id']}", headers=bob["headers"]).status_code == 200
    )
    assert (
        client.patch(
            f"/v1/standing-requests/{rule['id']}", headers=bob["headers"], json={"max_firings": 2}
        ).status_code
        == 403
    )
    assert (
        client.post(f"/v1/standing-requests/{rule['id']}/pause", headers=bob["headers"]).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/standing-requests/{rule['id']}/cancel", headers=bob["headers"]
        ).status_code
        == 403
    )

    # Runner credentials refused (403) on read and mutations.
    assert (
        client.get(
            f"/v1/workspaces/{ws_id}/standing-requests", headers=runner["headers"]
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/standing-requests/{rule['id']}/pause", headers=runner["headers"]
        ).status_code
        == 403
    )

    # MCP client can read, refused (403) on ALL mutations.
    mcp_headers = {**alice["headers"], "X-Markov-Client": "mcp"}
    assert (
        client.get(f"/v1/workspaces/{ws_id}/standing-requests", headers=mcp_headers).status_code
        == 200
    )
    assert client.get(f"/v1/standing-requests/{rule['id']}", headers=mcp_headers).status_code == 200
    assert create_rule(client, mcp_headers, ws_id, target_id=team["agent"]["id"]).status_code == 403
    assert (
        client.patch(
            f"/v1/standing-requests/{rule['id']}", headers=mcp_headers, json={"max_firings": 2}
        ).status_code
        == 403
    )
    assert (
        client.post(f"/v1/standing-requests/{rule['id']}/pause", headers=mcp_headers).status_code
        == 403
    )
    assert (
        client.post(f"/v1/standing-requests/{rule['id']}/cancel", headers=mcp_headers).status_code
        == 403
    )

    # Exploration owner (Bob owns workspace, Alice creates rule): Bob CAN pause & cancel, CANNOT edit or resume.
    bob_ws = client.post(
        f"/v1/projects/{proj_id}/workspaces",
        headers=bob["headers"],
        json={"title": "Bob's exploration", "goal": "Owner control test."},
    ).json()
    alice_in_bob_ws = create_rule(
        client, alice["headers"], bob_ws["id"], target_id=team["agent"]["id"]
    ).json()
    assert (
        client.patch(
            f"/v1/standing-requests/{alice_in_bob_ws['id']}",
            headers=bob["headers"],
            json={"max_firings": 2},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/standing-requests/{alice_in_bob_ws['id']}/pause",
            headers=bob["headers"],
            json={"reason": "Owner pause"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/standing-requests/{alice_in_bob_ws['id']}/resume", headers=bob["headers"]
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/standing-requests/{alice_in_bob_ws['id']}/cancel", headers=bob["headers"]
        ).status_code
        == 200
    )


def test_brief_export_cli_mcp_and_live_background_evaluator(
    client, team, http_server, database, config, monkeypatch
):
    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    agent = team["agent"]

    # 1. MCP exposes strictly read-only standing request tools.
    tool_names = set(mcp_server._tool_manager._tools.keys())
    assert "list_standing_requests" in tool_names
    assert "read_standing_request" in tool_names
    for name in tool_names:
        if "standing" in name:
            ann = mcp_server._tool_manager._tools[name].annotations
            assert ann is not None and ann.readOnlyHint is True

    # 2. CLI create, list, show, pause, resume, cancel against live HTTP server!
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", alice["token"])
    runner = CliRunner()
    created = runner.invoke(
        cli_app,
        [
            "standing",
            "create",
            "--workspace",
            ws_id,
            "--trigger",
            "checkpoint_published",
            "--agent",
            f"@{agent['handle']}",
            "--title",
            "CLI rule",
            "--body",
            "Check the next checkpoint from CLI.",
            "--max-firings",
            "2",
            "--lifetime-days",
            "5",
        ],
    )
    assert created.exit_code == 0, created.output
    rule = json.loads(created.output)
    assert rule["status"] == "active"

    listed = runner.invoke(cli_app, ["standing", "list", "--workspace", ws_id])
    assert listed.exit_code == 0, listed.output
    assert any(item["id"] == rule["id"] for item in json.loads(listed.output))

    # Brief includes active rule under waiting_for.
    brief = client.get(f"/v1/workspaces/{ws_id}/brief", headers=alice["headers"]).json()
    assert any(item["id"] == rule["id"] for item in brief["waiting_for"])

    # 3. Evaluate rule and verify export includes rules, versions, and firings!
    publish_cp(client, alice["headers"], ws_id, title="CLI trigger", content="# cli")
    evaluate_standing_requests(database, config)
    assert (
        client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()[
            "firings_used"
        ]
        == 1
    )

    # Export includes rules, versions, and firings!
    exported = client.get(f"/v1/workspaces/{ws_id}/export", headers=alice["headers"]).json()
    assert any(r["id"] == rule["id"] for r in exported["standing_requests"])
    assert any(
        v["standing_request_id"] == rule["id"] for v in exported["standing_request_versions"]
    )
    assert any(
        f["standing_request_id"] == rule["id"] and f["outcome"] == "fired"
        for f in exported["standing_request_firings"]
    )

    # CLI pause, resume, show, cancel.
    assert (
        runner.invoke(cli_app, ["standing", "pause", rule["id"], "--reason", "CLI pause"]).exit_code
        == 0
    )
    # Paused rule must NOT appear in Brief's waiting_for!
    brief_paused = client.get(f"/v1/workspaces/{ws_id}/brief", headers=alice["headers"]).json()
    assert not any(item["id"] == rule["id"] for item in brief_paused["waiting_for"])

    assert runner.invoke(cli_app, ["standing", "resume", rule["id"]]).exit_code == 0
    shown = runner.invoke(cli_app, ["standing", "show", rule["id"]])
    assert shown.exit_code == 0
    assert json.loads(shown.output)["status"] == "active"

    assert runner.invoke(cli_app, ["standing", "cancel", rule["id"]]).exit_code == 0
    final_show = json.loads(runner.invoke(cli_app, ["standing", "show", rule["id"]]).output)
    assert final_show["status"] == "cancelled"


def test_active_caps_and_per_creator_hourly_limit(tmp_path):
    # Dedicated app with tight caps to verify workspace/project caps and per-creator hourly ceiling.
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'caps.db'}",
        data_dir=tmp_path,
        model_provider="mock",
        embedded_worker=False,
        standing_evaluator=False,
        standing_max_active_per_workspace=2,
        standing_max_active_per_project=3,
        standing_max_firings_per_creator_per_hour=2,
    )
    db = Database(settings.database_url)
    from fastapi.testclient import TestClient

    try:
        with TestClient(create_app(settings, db), headers={"X-Markov-Client": "web"}) as c:
            alice = register(c, "alicecap")
            proj = c.post(
                "/v1/projects",
                headers=alice["headers"],
                json={"tenant_id": alice["team"]["id"], "name": "Caps"},
            ).json()
            ws1 = c.post(
                f"/v1/projects/{proj['id']}/workspaces",
                headers=alice["headers"],
                json={"title": "WS1", "goal": "Goal 1"},
            ).json()
            ws2 = c.post(
                f"/v1/projects/{proj['id']}/workspaces",
                headers=alice["headers"],
                json={"title": "WS2", "goal": "Goal 2"},
            ).json()
            agent = make_agent(c, alice["headers"], proj["id"], "cap-agent")

            # Workspace cap = 2.
            r1 = create_rule(c, alice["headers"], ws1["id"], target_id=agent["id"], max_firings=5)
            r2 = create_rule(c, alice["headers"], ws1["id"], target_id=agent["id"], max_firings=5)
            assert r1.status_code == 201 and r2.status_code == 201
            r3 = create_rule(c, alice["headers"], ws1["id"], target_id=agent["id"])
            assert r3.status_code == 429

            # Project cap = 3 (ws1 has 2, ws2 can add 1, 2nd in ws2 hits project cap).
            r4 = create_rule(c, alice["headers"], ws2["id"], target_id=agent["id"], max_firings=5)
            assert r4.status_code == 201
            r5 = create_rule(c, alice["headers"], ws2["id"], target_id=agent["id"])
            assert r5.status_code == 429

            # Per-creator hourly limit = 2 across all rules!
            publish_cp(c, alice["headers"], ws1["id"], title="Trigger ws1", content="# 1")
            publish_cp(c, alice["headers"], ws2["id"], title="Trigger ws2", content="# 2")
            evaluate_standing_requests(db, settings)
            # r1 and r2 both fired on ws1 (2 total for creator); r4 on ws2 must skip!
            d4 = c.get(f"/v1/standing-requests/{r4.json()['id']}", headers=alice["headers"]).json()
            assert d4["firings_used"] == 0
            assert d4["firings"][0]["outcome"] == "skipped"
            assert "hourly" in (d4["firings"][0]["reason"] or "").lower()
    finally:
        db.close()


def test_live_background_evaluator_runs_without_hosted_worker(tmp_path):
    """Lifespan starts StandingEvaluator off the ASGI loop even when embedded_worker=False."""
    from fastapi.testclient import TestClient

    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'live.db'}",
        data_dir=tmp_path,
        model_provider="mock",
        embedded_worker=False,
        standing_evaluator=True,
        standing_poll_seconds=0.1,
    )
    db = Database(settings.database_url)
    try:
        with TestClient(create_app(settings, db), headers={"X-Markov-Client": "web"}) as c:
            alice = register(c, "alicelive")
            proj = c.post(
                "/v1/projects",
                headers=alice["headers"],
                json={"tenant_id": alice["team"]["id"], "name": "Live"},
            ).json()
            ws = c.post(
                f"/v1/projects/{proj['id']}/workspaces",
                headers=alice["headers"],
                json={"title": "Live WS", "goal": "Verify off-loop evaluator"},
            ).json()
            agent = make_agent(c, alice["headers"], proj["id"], "live-agent")
            rule = create_rule(c, alice["headers"], ws["id"], target_id=agent["id"]).json()
            publish_cp(c, alice["headers"], ws["id"], title="Live checkpoint", content="# live")
            fired = wait_until(
                lambda: (
                    c.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()[
                        "status"
                    ]
                    == "exhausted"
                ),
                timeout=5.0,
            )
            assert fired, "Off-loop StandingEvaluator did not fire with embedded_worker=False"
    finally:
        db.close()


def test_fleet_barrier_outside_fleet_caps_children_list_at_20(client, team, database, config):
    """Outside-fleet barrier body lists at most 20 children plus a count of the rest."""
    from markov.models import WorkRequest as WR
    from markov.security import canonical_hash

    alice = team["alice"]
    proj_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp1 = team["checkpoint"]

    fleet = client.post(
        "/v1/fleets",
        headers=alice["headers"],
        json={"project_id": proj_id, "handle": "big-fleet", "name": "Big"},
    ).json()
    client.post(
        f"/v1/fleets/{fleet['id']}/members",
        headers=alice["headers"],
        json={"agent_id": team["agent"]["id"]},
    )
    outside = make_agent(client, alice["headers"], proj_id, "outside-cap")
    batch = client.post(
        f"/v1/fleets/{fleet['id']}/delegations",
        headers={**alice["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "workspace_id": ws_id,
            "checkpoint_id": cp1["id"],
            "items": [
                {
                    "target_agent_id": team["agent"]["id"],
                    "kind": "analysis",
                    "title": "Big parent",
                    "body": "Parent with 22 children.",
                }
            ],
        },
    ).json()
    parent = batch["delegations"][0]["task"]
    rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "fleet_barrier", "task_id": parent["id"]},
        target_id=outside["id"],
        title="Summarize 22 children",
        body="X" * 14900,
    ).json()

    # Insert 22 completed child tasks pointing to parent_task_id directly to test body cap.
    with database.session(write=True) as db:
        parent_row = db.get(Task, parent["id"])
        assert parent_row is not None
        for idx in range(22):
            req = WR(
                tenant_id=parent_row.tenant_id,
                project_id=parent_row.project_id,
                workspace_id=ws_id,
                checkpoint_id=cp1["id"],
                requester_id=alice["user"]["id"],
                actor_kind="agent",
                actor_id=team["agent"]["id"],
                target_kind="agent",
                target_id=team["agent"]["id"],
                kind="analysis",
                title=f"Child {idx:02d}",
                body="Child body",
                status="completed",
                fleet_id=fleet["id"],
                idempotency_key=f"test-child-{idx}-{uuid.uuid4().hex[:8]}",
                payload_sha256=canonical_hash({"idx": idx}),
            )
            db.add(req)
            db.flush()
            child = Task(
                tenant_id=parent_row.tenant_id,
                project_id=parent_row.project_id,
                workspace_id=ws_id,
                request_id=req.id,
                checkpoint_id=cp1["id"],
                fleet_id=fleet["id"],
                parent_task_id=parent["id"],
                requester_id=alice["user"]["id"],
                agent_id=team["agent"]["id"],
                title=f"Child {idx:02d}",
                goal="Child goal",
                status="succeeded",
                manifest={"parent_task_id": parent["id"]},
                manifest_sha256=canonical_hash({"parent_task_id": parent["id"], "idx": idx}),
            )
            db.add(child)

    # Cancel parent to complete the barrier.
    assert (
        client.post(f"/v1/tasks/{parent['id']}/cancel", headers=alice["headers"]).status_code == 200
    )
    evaluate_standing_requests(database, config)
    detail = client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()
    assert detail["status"] == "exhausted"
    task = client.get(
        f"/v1/tasks/{detail['firings'][0]['task_id']}", headers=alice["headers"]
    ).json()
    assert len(task["goal"]) <= 16000
    assert "...and 2 more child task(s)." in task["goal"]
    assert task["goal"].count("(succeeded): Child") == 20


def test_migration_0016_backfills_parent_task_id_and_downgrades_cleanly(tmp_path):
    from alembic import command
    from sqlalchemy import text

    from markov.migration import migration_config

    db = Database(f"sqlite:///{tmp_path / 'mig.db'}")
    try:
        cfg = migration_config()
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0015")
            # Insert minimal chain through a parent and child task whose manifest names parent_task_id.
            now = time.time()
            conn.execute(
                text(
                    "insert into users (id, created_at, email, handle, name, password_hash, active) "
                    "values ('u1', :now, 'u1@e.org', 'u1', 'U1', 'h', 1)"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "insert into teams (id, created_at, name, owner_id) values ('t1', :now, 'T', 'u1')"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "insert into projects (id, created_at, tenant_id, name, description, repository, owner_id, color) "
                    "values ('p1', :now, 't1', 'P', '', '', 'u1', 'sage')"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "insert into workspaces (id, created_at, tenant_id, project_id, title, goal, owner_id, "
                    "status, visibility, member_ids, tags, version, checkpoint_seq, updated_at) "
                    "values ('w1', :now, 't1', 'p1', 'W', 'G', 'u1', 'exploring', 'project', '[]', '[]', 1, 1, :now)"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "insert into checkpoints (id, created_at, tenant_id, project_id, workspace_id, sequence, "
                    "title, summary, author_id, manifest, manifest_sha256) "
                    "values ('c1', :now, 't1', 'p1', 'w1', 1, 'C', 'S', 'u1', '{}', '0')"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "insert into agents (id, created_at, tenant_id, project_id, owner_id, name, handle, "
                    "description, instructions, tagline, capabilities, execution_mode, policy, paused) "
                    "values ('a1', :now, 't1', 'p1', 'u1', 'A', 'a1', '', '', '', '[]', 'hosted', 'auto', 0)"
                ),
                {"now": now},
            )
            for rid in ("r1", "r2"):
                conn.execute(
                    text(
                        "insert into work_requests (id, created_at, tenant_id, project_id, workspace_id, "
                        "checkpoint_id, requester_id, actor_kind, actor_id, target_kind, target_id, kind, "
                        "title, body, status, idempotency_key, payload_sha256) "
                        "values (:rid, :now, 't1', 'p1', 'w1', 'c1', 'u1', 'human', 'u1', 'agent', 'a1', "
                        "'analysis', 'T', 'B', 'accepted', :key, '0')"
                    ),
                    {"rid": rid, "now": now, "key": f"key-{rid}-123456"},
                )
            conn.execute(
                text(
                    "insert into tasks (id, created_at, tenant_id, project_id, workspace_id, request_id, "
                    "checkpoint_id, requester_id, agent_id, title, goal, operation, status, version, "
                    "manifest, manifest_sha256, epoch, review_status) "
                    "values ('task1', :now, 't1', 'p1', 'w1', 'r1', 'c1', 'u1', 'a1', 'Parent', 'G', "
                    "'analyze', 'succeeded', 1, '{}', '0', 1, 'unreviewed')"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "insert into tasks (id, created_at, tenant_id, project_id, workspace_id, request_id, "
                    "checkpoint_id, requester_id, agent_id, title, goal, operation, status, version, "
                    "manifest, manifest_sha256, epoch, review_status) "
                    "values ('task2', :now, 't1', 'p1', 'w1', 'r2', 'c1', 'u1', 'a1', 'Child', 'G', "
                    "'analyze', 'succeeded', 1, '{\"parent_task_id\":\"task1\"}', '0', 1, 'unreviewed')"
                ),
                {"now": now},
            )
            command.upgrade(cfg, "0016")
            parent_link = conn.execute(
                text("select parent_task_id from tasks where id = 'task2'")
            ).scalar_one()
            assert parent_link == "task1"
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
            command.downgrade(cfg, "0015")
            command.upgrade(cfg, "0016")
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
    finally:
        db.close()


def test_deactivated_creator_skips_without_leak_allows_owner_control_and_isolates_other_rules(
    client, team, database, config
):
    from markov.models import User

    alice, bob = team["alice"], team["bob"]
    proj_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    bob_agent = make_agent(client, bob["headers"], proj_id, "bob-deact-agent")

    bob_rule_eval = create_rule(
        client, bob["headers"], ws_id, target_id=bob_agent["id"], title="Bob eval rule"
    ).json()
    bob_rule_ctrl = create_rule(
        client, bob["headers"], ws_id, target_id=bob_agent["id"], title="Bob ctrl rule"
    ).json()
    alice_rule = create_rule(
        client, alice["headers"], ws_id, target_id=team["agent"]["id"], title="Alice healthy rule"
    ).json()

    # Deactivate Bob's user account.
    with database.session(write=True) as db:
        bob_user = db.get(User, bob["user"]["id"])
        assert bob_user is not None
        bob_user.active = False

    # Exploration owner Alice can still pause and cancel an inactive creator's rule without 404!
    assert (
        client.post(
            f"/v1/standing-requests/{bob_rule_ctrl['id']}/pause",
            headers=alice["headers"],
            json={"reason": "Account inactive"},
        ).status_code
        == 200
    )
    cancelled = client.post(
        f"/v1/standing-requests/{bob_rule_ctrl['id']}/cancel", headers=alice["headers"]
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["paused_reason"] is None

    # Publish checkpoint -> Bob's active rule skips + pauses without inbox leak, AND Alice's fires!
    publish_cp(client, alice["headers"], ws_id, title="Post-deactivation cp", content="# deact")
    evaluate_standing_requests(database, config)

    bob_view = client.get(
        f"/v1/standing-requests/{bob_rule_eval['id']}", headers=alice["headers"]
    ).json()
    assert bob_view["status"] == "paused"
    assert bob_view["paused_reason"] == "Access unavailable."
    assert bob_view["firings_used"] == 0
    assert bob_view["firings"][0]["outcome"] == "skipped"

    alice_view = client.get(
        f"/v1/standing-requests/{alice_rule['id']}", headers=alice["headers"]
    ).json()
    assert alice_view["status"] == "exhausted"
    assert alice_view["firings_used"] == 1

    # Verify zero inbox items were created for deactivated Bob on the skip/pause.
    with database.session() as db:
        from markov.models import InboxItem

        bob_items = list(
            db.scalars(
                select(InboxItem).where(
                    InboxItem.recipient_kind == "human",
                    InboxItem.recipient_id == bob["user"]["id"],
                    InboxItem.refs["standing_request_id"].as_string() == bob_rule_eval["id"],
                )
            )
        )
        assert bob_items == []


def test_db_restore_pauses_multiple_affected_rules_in_same_pass(client, team, database, config):
    from markov.brief import exploration_cursor

    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    r1 = create_rule(
        client, alice["headers"], ws_id, target_id=team["agent"]["id"], title="Restored 1"
    ).json()
    r2 = create_rule(
        client, alice["headers"], ws_id, target_id=team["agent"]["id"], title="Restored 2"
    ).json()

    with database.session(write=True) as db:
        latest = exploration_cursor(db, ws_id)
        for rid in (r1["id"], r2["id"]):
            row = db.get(StandingRequest, rid)
            assert row is not None
            row.cursor_seq = latest + 1

    evaluate_standing_requests(database, config)

    for rid in (r1["id"], r2["id"]):
        detail = client.get(f"/v1/standing-requests/{rid}", headers=alice["headers"]).json()
        assert detail["status"] == "paused"
        assert detail["firings_used"] == 0
        assert "restore" in (detail["paused_reason"] or "").lower()


def test_rule_expiring_during_lock_wait_does_not_fire(client, team, database, config, monkeypatch):
    import markov.standing as standing_mod

    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    base_time = time.time()
    rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        target_id=team["agent"]["id"],
        expires_at=base_time + 30,
    ).json()
    publish_cp(client, alice["headers"], ws_id, title="Expiring mid-lock", content="# exp")

    # Simulate wall-clock advancing past expires_at during lock acquisition!
    clock = {"now": base_time + 1}
    real_lock = standing_mod._lock_creator_quota

    def slow_lock(db, user_id):
        row = real_lock(db, user_id)
        clock["now"] = base_time + 120  # Rule expired while waiting on quota lock!
        return row

    monkeypatch.setattr(standing_mod, "_lock_creator_quota", slow_lock)
    monkeypatch.setattr(standing_mod.time, "time", lambda: clock["now"])

    evaluate_standing_requests(database, config)
    detail = client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()
    assert detail["status"] == "expired"
    assert detail["paused_reason"] is None
    assert detail["firings_used"] == 0


def test_limit_only_patch_validates_agents_and_rejects_archived_exploration(client, team, database):
    from markov.models import Agent

    alice, bob = team["alice"], team["bob"]
    ws_id = team["workspace"]["id"]
    rule = create_rule(
        client, alice["headers"], ws_id, target_id=team["agent"]["id"], max_firings=2
    ).json()

    # If the named agent's owner changed, even a limit-only PATCH must be refused!
    with database.session(write=True) as db:
        ag = db.get(Agent, team["agent"]["id"])
        assert ag is not None
        ag.owner_id = bob["user"]["id"]
    try:
        assert (
            client.patch(
                f"/v1/standing-requests/{rule['id']}",
                headers=alice["headers"],
                json={"max_firings": 4},
            ).status_code
            == 403
        )
    finally:
        with database.session(write=True) as db:
            ag = db.get(Agent, team["agent"]["id"])
            assert ag is not None
            ag.owner_id = alice["user"]["id"]

    # Archived exploration rejects PATCH with 409.
    ws_ver = client.get(f"/v1/workspaces/{ws_id}", headers=alice["headers"]).json()["workspace"][
        "version"
    ]
    assert (
        client.patch(
            f"/v1/workspaces/{ws_id}",
            headers={**alice["headers"], "If-Match": str(ws_ver)},
            json={"status": "archived"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/v1/standing-requests/{rule['id']}",
            headers=alice["headers"],
            json={"max_firings": 4},
        ).status_code
        == 409
    )


def test_fleet_barrier_terminal_parent_with_open_child_sets_source_task_and_long_titles_preserve_footer(
    client, team, database, config
):
    from markov.models import WorkRequest as WR
    from markov.security import canonical_hash

    alice = team["alice"]
    proj_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    cp1 = team["checkpoint"]

    lead = team["agent"]
    worker = make_agent(client, alice["headers"], proj_id, "fb-worker", mode="connector")
    outside = make_agent(client, alice["headers"], proj_id, "fb-outside", mode="hosted")
    fleet = client.post(
        "/v1/fleets",
        headers=alice["headers"],
        json={"project_id": proj_id, "handle": "barrier-f", "name": "Barrier"},
    ).json()
    for ag in (lead, worker):
        client.post(
            f"/v1/fleets/{fleet['id']}/members",
            headers=alice["headers"],
            json={"agent_id": ag["id"]},
        )

    batch = client.post(
        f"/v1/fleets/{fleet['id']}/delegations",
        headers={**alice["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "workspace_id": ws_id,
            "checkpoint_id": cp1["id"],
            "items": [
                {
                    "target_agent_id": lead["id"],
                    "kind": "analysis",
                    "title": "Succeeded parent with open child",
                    "body": "Parent delegates then finishes.",
                }
            ],
        },
    ).json()
    parent = batch["delegations"][0]["task"]
    lead_runner = enroll_agent(client, alice["headers"], lead["id"], name="Lead FB")
    worker_runner = enroll_agent(client, alice["headers"], worker["id"], name="Worker FB")

    p_claim = claim(client, lead_runner)
    child = client.post(
        f"/v1/tasks/{parent['id']}/attempts/{p_claim['attempt']['id']}/delegations",
        headers={**lead_runner["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "epoch": p_claim["attempt"]["epoch"],
            "target_agent_id": worker["id"],
            "kind": "analysis",
            "title": "Open child",
            "body": "Still running after parent finishes.",
        },
    ).json()["task"]

    # Complete parent BEFORE creating the fleet_barrier rule!
    assert (
        client.post(
            f"/v1/tasks/{parent['id']}/attempts/{p_claim['attempt']['id']}/result",
            headers=lead_runner["headers"],
            json=result_payload(p_claim),
        ).status_code
        == 200
    )

    # Insert 21 additional long-titled completed children so total children = 22.
    with database.session(write=True) as db:
        parent_row = db.get(Task, parent["id"])
        assert parent_row is not None
        for idx in range(21):
            req = WR(
                tenant_id=parent_row.tenant_id,
                project_id=parent_row.project_id,
                workspace_id=ws_id,
                checkpoint_id=cp1["id"],
                requester_id=alice["user"]["id"],
                actor_kind="agent",
                actor_id=lead["id"],
                target_kind="agent",
                target_id=worker["id"],
                kind="analysis",
                title=f"LongTitle{idx:02d}_" + ("Z" * 140),
                body="Child body",
                status="completed",
                fleet_id=fleet["id"],
                idempotency_key=f"long-child-{idx}-{uuid.uuid4().hex[:8]}",
                payload_sha256=canonical_hash({"idx": idx}),
            )
            db.add(req)
            db.flush()
            db.add(
                Task(
                    tenant_id=parent_row.tenant_id,
                    project_id=parent_row.project_id,
                    workspace_id=ws_id,
                    request_id=req.id,
                    checkpoint_id=cp1["id"],
                    fleet_id=fleet["id"],
                    parent_task_id=parent["id"],
                    requester_id=alice["user"]["id"],
                    agent_id=worker["id"],
                    title=req.title,
                    goal="Child goal",
                    status="succeeded",
                    manifest={"parent_task_id": parent["id"]},
                    manifest_sha256=canonical_hash({"parent": parent["id"], "idx": idx}),
                )
            )

    # Creating fleet_barrier while parent is terminal and child is open MUST succeed (201)
    # even with a maximum-length 15,000-character body!
    rule_resp = create_rule(
        client,
        alice["headers"],
        ws_id,
        trigger={"kind": "fleet_barrier", "task_id": parent["id"]},
        target_id=outside["id"],
        title="Max body barrier summary",
        body="A" * 15000,
    )
    assert rule_resp.status_code == 201, rule_resp.text
    rule = rule_resp.json()

    # Complete the last open child -> rule fires!
    w_claim = claim(client, worker_runner)
    assert w_claim["task"]["id"] == child["id"]
    assert (
        client.post(
            f"/v1/tasks/{child['id']}/attempts/{w_claim['attempt']['id']}/result",
            headers=worker_runner["headers"],
            json=result_payload(w_claim),
        ).status_code
        == 200
    )
    evaluate_standing_requests(database, config)
    detail = client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()
    assert detail["status"] == "exhausted"
    task = client.get(
        f"/v1/tasks/{detail['firings'][0]['task_id']}", headers=alice["headers"]
    ).json()
    # Parent succeeded -> becomes source_task_id!
    assert task["manifest"]["source_task_id"] == parent["id"]
    assert len(task["goal"]) <= 16000
    assert "...and 2 more child task(s)." in task["goal"]


def test_event_provenance_on_agent_message_and_objection_disputed(client, team, database, config):
    import asyncio

    from markov.worker import HostedWorker

    alice = team["alice"]
    proj_id = team["project"]["id"]
    ws_id = team["workspace"]["id"]
    runner = enroll(client, team)

    # 1. Connector agent.message event carries standing_request_id.
    rule_msg = create_rule(
        client, alice["headers"], ws_id, target_id=team["agent"]["id"], title="Message provenance"
    ).json()
    publish_cp(client, alice["headers"], ws_id, title="Trigger msg", content="# msg")
    evaluate_standing_requests(database, config)
    d_msg = client.get(f"/v1/standing-requests/{rule_msg['id']}", headers=alice["headers"]).json()
    msg_task_id = d_msg["firings"][0]["task_id"]
    w = claim(client, runner)
    assert w["task"]["id"] == msg_task_id
    sent = client.post(
        f"/v1/tasks/{msg_task_id}/attempts/{w['attempt']['id']}/messages",
        headers=runner["headers"],
        json={
            "epoch": w["attempt"]["epoch"],
            "body": "Quick status note.",
            "to": {"kind": "human", "id": alice["user"]["id"]},
            "kind": "message",
        },
    )
    assert sent.status_code == 201, sent.text
    client.post(f"/v1/tasks/{msg_task_id}/cancel", headers=alice["headers"])

    with database.session() as db:
        agent_msg_ev = db.scalar(
            select(Event).where(
                Event.workspace_id == ws_id,
                Event.kind == "agent.message",
                Event.refs["task_id"].as_string() == msg_task_id,
            )
        )
        assert agent_msg_ev is not None
        assert agent_msg_ev.refs.get("standing_request_id") == rule_msg["id"]

    # 2. Hosted peer review collaboration events and objection.disputed carry standing_request_id.
    lead_h = make_agent(client, alice["headers"], proj_id, "h-lead", mode="hosted")
    chal_h = make_agent(client, alice["headers"], proj_id, "h-chal", mode="hosted")
    rule_pr = create_rule(
        client,
        alice["headers"],
        ws_id,
        target_id=lead_h["id"],
        title="Peer review provenance",
        extra_template={"peer_agent_id": chal_h["id"]},
    ).json()
    publish_cp(client, alice["headers"], ws_id, title="Trigger PR", content="# pr")
    evaluate_standing_requests(database, config)
    d_pr = client.get(f"/v1/standing-requests/{rule_pr['id']}", headers=alice["headers"]).json()
    pr_task_id = d_pr["firings"][0]["task_id"]

    worker = HostedWorker(database, config)
    claimed = worker.tick()
    assert any(item[1] == pr_task_id for item in claimed)
    for item in claimed:
        asyncio.run(worker.run_claimed(*item))

    dispute = client.post(
        f"/v1/tasks/{pr_task_id}/objections/obj-1/disputes",
        headers=alice["headers"],
        json={"note": "The revised passage does not address the claim."},
    )
    assert dispute.status_code == 201, dispute.text

    with database.session() as db:
        pr_evs = list(
            db.scalars(
                select(Event).where(
                    Event.workspace_id == ws_id,
                    Event.refs["task_id"].as_string() == pr_task_id,
                    Event.kind.in_(
                        [
                            "agent.peer_review_requested",
                            "agent.peer_review_submitted",
                            "objection.disputed",
                        ]
                    ),
                )
            )
        )
        assert {e.kind for e in pr_evs} == {
            "agent.peer_review_requested",
            "agent.peer_review_submitted",
            "objection.disputed",
        }
        assert all(e.refs.get("standing_request_id") == rule_pr["id"] for e in pr_evs)


def test_active_rules_never_hidden_behind_105_cancelled_rules(client, team, database):
    from markov.standing import version_digest

    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    active_rule = create_rule(
        client, alice["headers"], ws_id, target_id=team["agent"]["id"], title="Old active rule"
    ).json()

    # Insert 105 newer cancelled rules directly so created_at > active_rule.created_at.
    with database.session(write=True) as db:
        base_ts = time.time() + 10
        template = active_rule["current_version"]["template"]
        for idx in range(105):
            r = StandingRequest(
                tenant_id=alice["team"]["id"],
                project_id=team["project"]["id"],
                workspace_id=ws_id,
                creator_id=alice["user"]["id"],
                status="cancelled",
                trigger_kind="checkpoint_published",
                trigger_config={},
                cursor_seq=0,
                max_firings=1,
                firings_used=0,
                consecutive_failures=0,
                expires_at=base_ts + 86400,
                created_at=base_ts + idx,
                updated_at=base_ts + idx,
            )
            db.add(r)
            db.flush()
            v = StandingRequestVersion(
                tenant_id=r.tenant_id,
                project_id=r.project_id,
                workspace_id=ws_id,
                standing_request_id=r.id,
                sequence=1,
                template=template,
                sha256=version_digest(r.id, 1, alice["user"]["id"], template),
                created_by=alice["user"]["id"],
            )
            db.add(v)
            db.flush()
            r.current_version_id = v.id

    listed = client.get(
        f"/v1/workspaces/{ws_id}/standing-requests", headers=alice["headers"]
    ).json()
    assert listed[0]["id"] == active_rule["id"]
    ws_state = client.get(f"/v1/workspaces/{ws_id}", headers=alice["headers"]).json()
    assert ws_state["standing_requests"][0]["id"] == active_rule["id"]


def test_brief_summary_citations_validate_standing_requests(client, team, database):
    from markov.brief import check_citations
    from markov.models import Workspace

    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    rule = create_rule(
        client, alice["headers"], ws_id, target_id=team["agent"]["id"], title="Cite me"
    ).json()
    unknown_id = "f" * 32
    with database.session() as db:
        workspace = db.get(Workspace, ws_id)
        assert workspace is not None
        checked = check_citations(
            db,
            workspace,
            f"Active rule [standing:{rule['id']}] (also [standing_request:{rule['id']}]) "
            f"and fake [standing:{unknown_id}].",
        )
    assert f"[standing:{rule['id']}]" in checked["text"]
    assert "[citation removed]" in checked["text"]
    assert [c["ref"] for c in checked["citations"]] == [f"standing:{rule['id']}"]
    assert [c["ref"] for c in checked["rejected_citations"]] == [f"standing:{unknown_id}"]


def test_db_error_rolls_back_and_retries_without_advancing_cursor_or_counting_failure(
    client, team, database, config, monkeypatch
):
    from sqlalchemy.exc import OperationalError

    import markov.standing as standing_mod

    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    rule = create_rule(
        client, alice["headers"], ws_id, target_id=team["agent"]["id"], title="Retry on DB err"
    ).json()
    initial_cursor = rule["cursor_seq"]
    publish_cp(client, alice["headers"], ws_id, title="Transient DB err cp", content="# retry")

    real_submit = standing_mod.submit_request
    calls = {"n": 0}

    def flaky_submit(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("SELECT 1", {}, Exception("transient lock error"))
        return real_submit(*args, **kwargs)

    monkeypatch.setattr(standing_mod, "submit_request", flaky_submit)

    # First pass hits DB error: rolls back EVERYTHING without advancing cursor or failure count.
    evaluate_standing_requests(database, config)
    mid = client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()
    assert mid["status"] == "active"
    assert mid["cursor_seq"] == initial_cursor
    assert mid["consecutive_failures"] == 0
    assert mid["firings_used"] == 0
    assert mid["firings"] == []

    # Second pass retries and succeeds cleanly!
    evaluate_standing_requests(database, config)
    after = client.get(f"/v1/standing-requests/{rule['id']}", headers=alice["headers"]).json()
    assert after["status"] == "exhausted"
    assert after["firings_used"] == 1
    assert after["consecutive_failures"] == 0


def test_distinct_agent_owner_can_pause_and_cancel_rule(client, team, database):
    from markov.models import Agent

    alice, bob = team["alice"], team["bob"]
    ws_id = team["workspace"]["id"]
    rule = create_rule(
        client, alice["headers"], ws_id, target_id=team["agent"]["id"], title="Agent owner control"
    ).json()

    # Reassign named agent owner to Bob (Bob is neither creator nor exploration owner).
    with database.session(write=True) as db:
        ag = db.get(Agent, team["agent"]["id"])
        assert ag is not None
        ag.owner_id = bob["user"]["id"]

    # Bob cannot edit or resume, CAN pause and cancel!
    assert (
        client.patch(
            f"/v1/standing-requests/{rule['id']}", headers=bob["headers"], json={"max_firings": 2}
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/standing-requests/{rule['id']}/pause",
            headers=bob["headers"],
            json={"reason": "Agent owner pause"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/standing-requests/{rule['id']}/resume", headers=bob["headers"]
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/standing-requests/{rule['id']}/cancel", headers=bob["headers"]
        ).status_code
        == 200
    )


def test_cli_standing_edit(client, team, http_server, monkeypatch):
    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        target_id=team["agent"]["id"],
        title="Before CLI edit",
        max_firings=2,
    ).json()

    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", alice["token"])
    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        [
            "standing",
            "edit",
            rule["id"],
            "--title",
            "After CLI edit",
            "--body",
            "Updated body from CLI.",
            "--acceptance",
            "Cite changed files.",
            "--max-firings",
            "4",
        ],
    )
    assert res.exit_code == 0, res.output
    updated = json.loads(res.output)
    assert updated["max_firings"] == 4
    assert updated["current_version"]["sequence"] == 2
    assert updated["current_version"]["template"]["title"] == "After CLI edit"
    assert updated["current_version"]["template"]["acceptance_criteria"] == ["Cite changed files."]


def test_sweep_expiry_does_not_mask_restored_rule_in_same_tick(client, team, database, config):
    """Pre-sweep restore snapshot prevents an expiry event from hiding a restored rule's cursor."""
    from markov.brief import exploration_cursor
    from markov.standing import StandingEvaluator

    alice = team["alice"]
    ws_id = team["workspace"]["id"]
    base = time.time()

    expiring_rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        target_id=team["agent"]["id"],
        title="Expiring rule A",
        expires_at=base + 10,
    ).json()
    restored_rule = create_rule(
        client,
        alice["headers"],
        ws_id,
        target_id=team["agent"]["id"],
        title="Restored rule B",
        lifetime_days=7,
    ).json()

    with database.session(write=True) as db:
        latest = exploration_cursor(db, ws_id)
        row = db.get(StandingRequest, restored_rule["id"])
        assert row is not None
        # Exactly latest + 1: expiring_rule's sweep event will move EventSeq to latest + 1!
        row.cursor_seq = latest + 1

    evaluator = StandingEvaluator(database, config)
    evaluator.tick(now=base + 60)

    detail_a = client.get(
        f"/v1/standing-requests/{expiring_rule['id']}", headers=alice["headers"]
    ).json()
    detail_b = client.get(
        f"/v1/standing-requests/{restored_rule['id']}", headers=alice["headers"]
    ).json()
    assert detail_a["status"] == "expired"
    assert detail_b["status"] == "paused"
    assert detail_b["firings_used"] == 0
    assert "restore" in (detail_b["paused_reason"] or "").lower()


def test_standing_evaluator_wait_idle_tracks_inflight_tick(client, database, config, monkeypatch):
    import threading

    import markov.standing as standing_mod
    from markov.standing import StandingEvaluator

    entered = threading.Event()
    release = threading.Event()

    def slow_eval(*args, **kwargs):
        entered.set()
        release.wait(timeout=5.0)
        return 0

    monkeypatch.setattr(standing_mod, "evaluate_standing_requests", slow_eval)
    evaluator = StandingEvaluator(database, config)
    evaluator._last_sweep = time.monotonic()  # Skip sweep; exercise evaluation step.
    assert evaluator.wait_idle(timeout=0.1) is True

    thread = threading.Thread(target=evaluator.tick)
    thread.start()
    assert entered.wait(timeout=2.0)
    assert evaluator.wait_idle(timeout=0.05) is False
    release.set()
    thread.join(timeout=2.0)
    assert evaluator.wait_idle(timeout=0.5) is True
