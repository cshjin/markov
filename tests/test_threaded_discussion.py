"""Tests for Issue #101: Reddit-style threaded discussion trees, auto-parenting, CLI, and migration 0023."""

import asyncio
import time
import uuid

from alembic import command
from sqlalchemy import event, select, text
from sqlalchemy import inspect as sa_inspect
from test_collaboration import create_request, request_body
from test_execution import claim, enroll, result_payload
from typer.testing import CliRunner

from markov.cli import app as cli_app
from markov.db import Database
from markov.migration import migration_config
from markov.models import Agent, Message, WorkRequest
from markov.providers import ModelReply
from markov.schemas import ResultPayload
from markov.security import canonical_hash
from markov.worker import HostedWorker


def _post_message(client, ws_id: str, headers: dict, body: str, **extra):
    return client.post(
        f"/v1/workspaces/{ws_id}/messages",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={"body": body, **extra},
    )


def _create_hosted_agent(client, project_id: str, headers: dict, name: str, handle: str) -> dict:
    resp = client.post(
        "/v1/agents",
        headers=headers,
        json={
            "project_id": project_id,
            "name": name,
            "handle": handle,
            "execution_mode": "hosted",
            "policy": "auto",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_threaded_message_tree_and_reply_counts(client, team):
    ws_id = team["workspace"]["id"]
    alice_h = team["alice"]["headers"]
    bob_h = team["bob"]["headers"]

    root = _post_message(client, ws_id, alice_h, "Topic A: lease expiry window").json()
    assert root["parent_message_id"] is None
    assert root["reply_count"] == 0

    child = _post_message(
        client,
        ws_id,
        bob_h,
        "Reply 1: should heartbeats extend dynamically?",
        parent_message_id=root["id"],
    ).json()
    assert child["parent_message_id"] == root["id"]
    assert child["reply_count"] == 0

    grandchild = _post_message(
        client,
        ws_id,
        alice_h,
        "Reply 1.1: yes, bounded by max_runtime_seconds.",
        parent_message_id=child["id"],
    ).json()
    assert grandchild["parent_message_id"] == child["id"]

    sibling_topic = _post_message(client, ws_id, bob_h, "Topic B: checkpoint diff limits").json()
    assert sibling_topic["parent_message_id"] is None

    # Legacy reply_to also sets parent_message_id cleanly.
    legacy_reply = _post_message(
        client,
        ws_id,
        alice_h,
        "Legacy reply via reply_to",
        reply_to=sibling_topic["id"],
    ).json()
    assert legacy_reply["reply_to"] == sibling_topic["id"]
    assert legacy_reply["parent_message_id"] == sibling_topic["id"]

    # Conflicting reply_to and parent_message_id is rejected cleanly.
    conflict_resp = _post_message(
        client,
        ws_id,
        alice_h,
        "Conflicting parents",
        reply_to=root["id"],
        parent_message_id=sibling_topic["id"],
    )
    assert conflict_resp.status_code == 422

    # Blank / whitespace-only legacy reply_to normalizes to None without FK conflicts.
    blank_reply = _post_message(
        client,
        ws_id,
        alice_h,
        "Reply with empty legacy reply_to",
        parent_message_id=sibling_topic["id"],
        reply_to="",
    )
    assert blank_reply.status_code == 201, blank_reply.text
    assert blank_reply.json()["reply_to"] is None
    assert blank_reply.json()["parent_message_id"] == sibling_topic["id"]

    ws_blank_reply = _post_message(
        client,
        ws_id,
        alice_h,
        "Root with whitespace reply_to",
        reply_to="   ",
    )
    assert ws_blank_reply.status_code == 201, ws_blank_reply.text
    assert ws_blank_reply.json()["reply_to"] is None
    assert ws_blank_reply.json()["parent_message_id"] is None

    # Check single-message detail, workspace detail, and paginated messages list.
    root_detail = client.get(f"/v1/messages/{root['id']}", headers=alice_h).json()
    assert root_detail["parent_message_id"] is None
    assert root_detail["reply_count"] == 1

    ws_detail = client.get(f"/v1/workspaces/{ws_id}", headers=alice_h).json()
    by_id = {m["id"]: m for m in ws_detail["messages"]}
    assert by_id[root["id"]]["parent_message_id"] is None
    assert by_id[root["id"]]["reply_count"] == 1
    assert by_id[child["id"]]["parent_message_id"] == root["id"]
    assert by_id[child["id"]]["reply_count"] == 1
    assert by_id[grandchild["id"]]["parent_message_id"] == child["id"]
    assert by_id[grandchild["id"]]["reply_count"] == 0
    assert by_id[sibling_topic["id"]]["reply_count"] == 2

    # Paginated window returning only the latest 2 messages keeps parent_message_id intact
    # even when the parent sits outside the window.
    page = client.get(f"/v1/workspaces/{ws_id}/messages?limit=2", headers=alice_h).json()
    assert len(page) == 2
    assert page[0]["id"] == blank_reply.json()["id"]
    assert page[0]["parent_message_id"] == sibling_topic["id"]
    assert page[1]["id"] == ws_blank_reply.json()["id"]

    # Paginated window of size 1 containing only grandchild preserves its parent_message_id.
    older_page = client.get(
        f"/v1/workspaces/{ws_id}/messages?before={sibling_topic['created_at']}&limit=1",
        headers=alice_h,
    ).json()
    assert len(older_page) == 1
    assert older_page[0]["id"] == grandchild["id"]
    assert older_page[0]["parent_message_id"] == child["id"]


def test_cross_workspace_and_nonexistent_parent_message_returns_404(client, team, database):
    alice_h = team["alice"]["headers"]
    ws1_id = team["workspace"]["id"]
    ws2 = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=alice_h,
        json={"title": "Second exploration", "goal": "Separate thread boundary."},
    ).json()
    ws2_id = ws2["id"]

    msg_in_ws2 = _post_message(client, ws2_id, alice_h, "Message in workspace 2").json()
    missing_id = uuid.uuid4().hex

    # Non-existent parent -> 404 on messages and requests.
    assert (
        _post_message(client, ws1_id, alice_h, "Orphan", parent_message_id=missing_id).status_code
        == 404
    )
    assert create_request(client, team, parent_message_id=missing_id).status_code == 404

    # Parent in another workspace of the same project -> 404 on messages and requests.
    assert (
        _post_message(
            client, ws1_id, alice_h, "Cross-workspace reply", parent_message_id=msg_in_ws2["id"]
        ).status_code
        == 404
    )
    assert create_request(client, team, parent_message_id=msg_in_ws2["id"]).status_code == 404

    # Parent in another tenant/project -> 404.
    from conftest import register

    other = register(client, "charlie")
    other_proj = client.post(
        "/v1/projects",
        headers=other["headers"],
        json={"tenant_id": other["team"]["id"], "name": "Other project"},
    ).json()
    other_ws = client.post(
        f"/v1/projects/{other_proj['id']}/workspaces",
        headers=other["headers"],
        json={"title": "Other ws", "goal": "Isolated."},
    ).json()
    other_msg = _post_message(client, other_ws["id"], other["headers"], "Other tenant msg").json()
    assert (
        _post_message(
            client, ws1_id, alice_h, "Cross-tenant reply", parent_message_id=other_msg["id"]
        ).status_code
        == 404
    )
    assert create_request(client, team, parent_message_id=other_msg["id"]).status_code == 404

    # Cycle defense: if corrupted rows form a cycle in the DB, replying to that branch returns 409.
    m1 = _post_message(client, ws1_id, alice_h, "Node 1").json()
    m2 = _post_message(client, ws1_id, alice_h, "Node 2", parent_message_id=m1["id"]).json()
    with database.session(write=True) as db:
        row1 = db.get(Message, m1["id"])
        assert row1 is not None
        row1.parent_message_id = m2["id"]
    cyclic = _post_message(client, ws1_id, alice_h, "Node 3", parent_message_id=m2["id"])
    assert cyclic.status_code == 409


def test_request_and_hosted_peer_review_auto_parenting(client, team, database, config):
    ws_id = team["workspace"]["id"]
    proj_id = team["project"]["id"]
    alice_h = team["alice"]["headers"]
    bob_h = team["bob"]["headers"]

    lead = _create_hosted_agent(client, proj_id, alice_h, "Lead Agent", "lead-thread")
    challenger = _create_hosted_agent(client, proj_id, bob_h, "Challenger", "challenger-thread")
    gap_finder = _create_hosted_agent(client, proj_id, bob_h, "Gap Finder", "gap-thread")

    topic = _post_message(client, ws_id, alice_h, "Start thread on lease fencing").json()
    req_resp = create_request(
        client,
        team,
        target_id=lead["id"],
        peer_agent_id=challenger["id"],
        gap_finder_agent_id=gap_finder["id"],
        parent_message_id=topic["id"],
        title="Peer review lease fencing",
        body="Draft and critique the fencing epoch protocol.",
    )
    assert req_resp.status_code == 201, req_resp.text
    req_id = req_resp.json()["request"]["id"]
    task_id = req_resp.json()["task"]["id"]

    worker = HostedWorker(database, config)
    claimed = worker.tick()
    assert len(claimed) == 1
    asyncio.run(worker.run_claimed(*claimed[0]))

    ws = client.get(f"/v1/workspaces/{ws_id}", headers=alice_h).json()
    messages = ws["messages"]
    req_msg = next(m for m in messages if m["request_id"] == req_id and m["intent"] == "question")
    assert req_msg["parent_message_id"] == topic["id"]

    # All peer_review_requested, peer_review_submitted (challenger + gap_finder), and final result
    # messages must automatically nest directly under req_msg!
    task_outputs = [m for m in messages if m["task_id"] == task_id and m["id"] != req_msg["id"]]
    intents = {m["intent"] for m in task_outputs}
    assert {"peer_review_requested", "peer_review_submitted", "result"} <= intents
    assert len(task_outputs) == 5  # 2 review requests + 2 critiques + 1 final result
    for msg in task_outputs:
        assert msg["parent_message_id"] == req_msg["id"], (
            f"Expected {msg['intent']} to nest under request message {req_msg['id']}"
        )
    by_id = {m["id"]: m for m in messages}
    assert by_id[topic["id"]]["reply_count"] == 1
    assert by_id[req_msg["id"]]["reply_count"] == len(task_outputs)


def test_roundtable_clarification_and_human_answer_auto_parenting(
    client, team, database, config, monkeypatch
):
    ws_id = team["workspace"]["id"]
    proj_id = team["project"]["id"]
    alice_h = team["alice"]["headers"]
    bob_h = team["bob"]["headers"]

    # 1. Standalone human request inside a thread -> resolve -> human_response nests under request!
    topic = _post_message(client, ws_id, alice_h, "Need owner sign-off on reconciliation").json()
    human_req = create_request(
        client,
        team,
        target_kind="human",
        target_id=team["alice"]["user"]["id"],
        kind="clarification",
        title="Clarify reconciliation owner",
        body="Should the agent owner reconcile lost attempts?",
        parent_message_id=topic["id"],
    )
    assert human_req.status_code == 201, human_req.text
    human_req_id = human_req.json()["request"]["id"]
    resolved = client.post(
        f"/v1/requests/{human_req_id}/resolve",
        headers=alice_h,
        json={"response": "Yes, the agent owner handles reconciliation."},
    )
    assert resolved.status_code == 200, resolved.text

    ws = client.get(f"/v1/workspaces/{ws_id}", headers=alice_h).json()
    human_req_msg = next(
        m
        for m in ws["messages"]
        if m["request_id"] == human_req_id and m["intent"] == "clarification"
    )
    human_ans_msg = next(
        m
        for m in ws["messages"]
        if m["request_id"] == human_req_id and m["intent"] == "human_response"
    )
    assert human_req_msg["parent_message_id"] == topic["id"]
    assert human_ans_msg["parent_message_id"] == human_req_msg["id"]

    # 2. Hosted roundtable + human_question clarification -> resolve with continuation!
    lead = _create_hosted_agent(client, proj_id, alice_h, "RT Lead", "rt-lead")
    member = _create_hosted_agent(client, proj_id, bob_h, "RT Member", "rt-member")

    async def roundtable_with_question(settings, package, *, persona=None, collaboration=None):
        summary = f"Analysis by {(persona or package['manifest']['agent'])['handle']}."
        ask = (
            "Which retry cap should apply?"
            if collaboration and collaboration.get("mode") == "synthesize"
            else None
        )
        return ModelReply(
            ResultPayload(summary=summary, citations=["proposal.md"], unknowns=[]),
            {
                "provider": "mock",
                "model": "rt-fixture",
                "input_tokens": 10,
                "output_tokens": 10,
                "cost_usd": 0.0,
                "duration_seconds": 0.01,
            },
            ask,
        )

    monkeypatch.setattr("markov.worker.analyze", roundtable_with_question)
    rt_req = create_request(
        client,
        team,
        target_id=lead["id"],
        roundtable_agent_ids=[member["id"]],
        title="Roundtable on retries",
        body="Compare retry policies.",
        parent_message_id=topic["id"],
    )
    assert rt_req.status_code == 201, rt_req.text
    rt_req_id = rt_req.json()["request"]["id"]
    rt_task_id = rt_req.json()["task"]["id"]

    worker = HostedWorker(database, config)
    claimed = worker.tick()
    assert len(claimed) == 1
    asyncio.run(worker.run_claimed(*claimed[0]))

    with database.session() as db:
        clar_req = db.scalar(
            select(WorkRequest).where(
                WorkRequest.actor_kind == "agent", WorkRequest.task_id == rt_task_id
            )
        )
        assert clar_req is not None
        clar_req_id = clar_req.id

    ans = client.post(
        f"/v1/requests/{clar_req_id}/resolve",
        headers=alice_h,
        json={"response": "Cap at 3 retries.", "continue_agent": True},
    )
    assert ans.status_code == 200, ans.text

    ws = client.get(f"/v1/workspaces/{ws_id}", headers=alice_h).json()
    msgs = ws["messages"]
    rt_req_msg = next(m for m in msgs if m["request_id"] == rt_req_id and m["intent"] == "question")
    rt_answer_msg = next(
        m for m in msgs if m["task_id"] == rt_task_id and m["intent"] == "roundtable_answer"
    )
    rt_result_msg = next(m for m in msgs if m["task_id"] == rt_task_id and m["intent"] == "result")
    rt_clar_msg = next(
        m for m in msgs if m["request_id"] == clar_req_id and m["intent"] == "clarification"
    )
    rt_human_ans = next(
        m for m in msgs if m["request_id"] == clar_req_id and m["intent"] == "human_response"
    )
    continuation_msg = next(
        m
        for m in msgs
        if m["parent_message_id"] == rt_human_ans["id"] and m["intent"] == "question"
    )

    assert rt_req_msg["parent_message_id"] == topic["id"]
    assert rt_answer_msg["parent_message_id"] == rt_req_msg["id"]
    assert rt_result_msg["parent_message_id"] == rt_req_msg["id"]
    assert rt_clar_msg["parent_message_id"] == rt_req_msg["id"]
    assert rt_human_ans["parent_message_id"] == rt_clar_msg["id"]
    assert continuation_msg["parent_message_id"] == rt_human_ans["id"]

    # 3. Outbound runner attempt message + result also auto-parent cleanly!
    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "connector"
    ext_req = create_request(client, team, title="Runner check", body="Run check").json()
    ext_task_id = ext_req["task"]["id"]
    ext_req_id = ext_req["request"]["id"]
    runner = enroll(client, team)
    work = claim(client, runner)
    route = f"/v1/tasks/{ext_task_id}/attempts/{work['attempt']['id']}"
    runner_msg = client.post(
        route + "/messages",
        headers=runner["headers"],
        json={
            "epoch": work["attempt"]["epoch"],
            "kind": "clarification",
            "body": "Need confirmation from runner.",
            "to": {"kind": "human", "id": team["alice"]["user"]["id"]},
        },
    ).json()
    client.post(route + "/result", headers=runner["headers"], json=result_payload(work))
    client.post(
        f"/v1/requests/{runner_msg['request']['id']}/resolve",
        headers=alice_h,
        json={"response": "Confirmed.", "continue_agent": False},
    )
    ws_final = client.get(f"/v1/workspaces/{ws_id}", headers=alice_h).json()
    ext_origin = next(
        m
        for m in ws_final["messages"]
        if m["request_id"] == ext_req_id and m["intent"] == "question"
    )
    ext_clar = next(m for m in ws_final["messages"] if m["id"] == runner_msg["message"]["id"])
    ext_res = next(
        m for m in ws_final["messages"] if m["task_id"] == ext_task_id and m["intent"] == "result"
    )
    ext_ans = next(
        m
        for m in ws_final["messages"]
        if m["request_id"] == runner_msg["request"]["id"] and m["intent"] == "human_response"
    )
    assert ext_clar["parent_message_id"] == ext_origin["id"]
    assert ext_res["parent_message_id"] == ext_origin["id"]
    assert ext_ans["parent_message_id"] == ext_clar["id"]


def test_export_preserves_parent_message_id_and_reply_count(client, team):
    ws_id = team["workspace"]["id"]
    alice_h = team["alice"]["headers"]

    root = _post_message(client, ws_id, alice_h, "Export root").json()
    reply = _post_message(
        client, ws_id, alice_h, "Export child", parent_message_id=root["id"]
    ).json()

    export = client.get(f"/v1/workspaces/{ws_id}/export", headers=alice_h)
    assert export.status_code == 200, export.text
    exported_msgs = {m["id"]: m for m in export.json()["messages"]}
    assert exported_msgs[root["id"]]["parent_message_id"] is None
    assert exported_msgs[root["id"]]["reply_count"] == 1
    assert exported_msgs[reply["id"]]["parent_message_id"] == root["id"]
    assert exported_msgs[reply["id"]]["reply_count"] == 0


def test_idempotency_preserved_with_and_without_parent_message_id(client, team, database):
    ws_id = team["workspace"]["id"]
    alice_h = team["alice"]["headers"]
    bob_h = team["bob"]["headers"]

    # 1. Message without parent_message_id preserves legacy canonical hash!
    msg_key = "idem-msg-no-parent-001"
    first = client.post(
        f"/v1/workspaces/{ws_id}/messages",
        headers={**alice_h, "Idempotency-Key": msg_key},
        json={"body": "Plain root message"},
    )
    assert first.status_code == 201, first.text
    expected_legacy_msg_hash = canonical_hash(
        {
            "workspace_id": ws_id,
            "body": "Plain root message",
            "recipients": [],
            "checkpoint_id": None,
            "reply_to": None,
            "attachment_ids": [],
        }
    )
    with database.session() as db:
        row = db.get(Message, first.json()["id"])
        assert row is not None
        assert row.payload_sha256 == expected_legacy_msg_hash

    # Exact retry succeeds and returns same message.
    retry = client.post(
        f"/v1/workspaces/{ws_id}/messages",
        headers={**alice_h, "Idempotency-Key": msg_key},
        json={"body": "Plain root message"},
    )
    assert retry.status_code == 201
    assert retry.json()["id"] == first.json()["id"]

    # Reusing the key WITH parent_message_id conflicts (409).
    other_root = _post_message(client, ws_id, bob_h, "Other root").json()
    conflict_msg = client.post(
        f"/v1/workspaces/{ws_id}/messages",
        headers={**alice_h, "Idempotency-Key": msg_key},
        json={"body": "Plain root message", "parent_message_id": other_root["id"]},
    )
    assert conflict_msg.status_code == 409

    # Message WITH parent_message_id retries idempotently and rejects changing parent.
    reply_key = "idem-msg-with-parent-001"
    r1 = client.post(
        f"/v1/workspaces/{ws_id}/messages",
        headers={**alice_h, "Idempotency-Key": reply_key},
        json={"body": "Threaded reply", "parent_message_id": first.json()["id"]},
    )
    assert r1.status_code == 201, r1.text
    r2 = client.post(
        f"/v1/workspaces/{ws_id}/messages",
        headers={**alice_h, "Idempotency-Key": reply_key},
        json={"body": "Threaded reply", "parent_message_id": first.json()["id"]},
    )
    assert r2.status_code == 201 and r2.json()["id"] == r1.json()["id"]
    r_diff = client.post(
        f"/v1/workspaces/{ws_id}/messages",
        headers={**alice_h, "Idempotency-Key": reply_key},
        json={"body": "Threaded reply", "parent_message_id": other_root["id"]},
    )
    assert r_diff.status_code == 409

    # 2. Request without parent_message_id preserves legacy hash, and with parent_message_id is idempotent.
    req_key = "idem-req-no-parent-001"
    base_req = request_body(team)
    q1 = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob_h, "Idempotency-Key": req_key},
        json=base_req,
    )
    assert q1.status_code == 201, q1.text
    q2 = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob_h, "Idempotency-Key": req_key},
        json=base_req,
    )
    assert q2.status_code == 201 and q2.json()["request"]["id"] == q1.json()["request"]["id"]
    q_conflict = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob_h, "Idempotency-Key": req_key},
        json={**base_req, "parent_message_id": first.json()["id"]},
    )
    assert q_conflict.status_code == 409

    req_parent_key = "idem-req-with-parent-001"
    qp1 = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob_h, "Idempotency-Key": req_parent_key},
        json={**base_req, "parent_message_id": first.json()["id"]},
    )
    assert qp1.status_code == 201, qp1.text
    qp2 = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob_h, "Idempotency-Key": req_parent_key},
        json={**base_req, "parent_message_id": first.json()["id"]},
    )
    assert qp2.status_code == 201 and qp2.json()["request"]["id"] == qp1.json()["request"]["id"]
    qp_diff = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob_h, "Idempotency-Key": req_parent_key},
        json={**base_req, "parent_message_id": other_root["id"]},
    )
    assert qp_diff.status_code == 409


def test_cli_reply_to_options(http_server, client, team, monkeypatch, tmp_path):
    ws_id = team["workspace"]["id"]
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["bob"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli-cfg"))

    runner = CliRunner()
    root = _post_message(client, ws_id, team["alice"]["headers"], "CLI thread root").json()

    say_res = runner.invoke(
        cli_app,
        ["say", "Reply from CLI", "-w", ws_id, "--reply-to", root["id"]],
    )
    assert say_res.exit_code == 0, say_res.output

    ask_res = runner.invoke(
        cli_app,
        [
            "ask",
            "@alice-agent",
            "Analyze from CLI thread",
            "-w",
            ws_id,
            "--reply-to",
            root["id"],
        ],
    )
    assert ask_res.exit_code == 0, ask_res.output

    req_res = runner.invoke(
        cli_app,
        [
            "request",
            "Human check from CLI thread",
            "--to",
            "@alice",
            "-w",
            ws_id,
            "--kind",
            "clarification",
            "--reply-to",
            root["id"],
        ],
    )
    assert req_res.exit_code == 0, req_res.output

    ws = client.get(f"/v1/workspaces/{ws_id}", headers=team["alice"]["headers"]).json()
    children = [m for m in ws["messages"] if m["parent_message_id"] == root["id"]]
    bodies = {m["body"] for m in children}
    assert {
        "Reply from CLI",
        "Analyze from CLI thread",
        "Human check from CLI thread",
    } <= bodies


def test_attachment_metadata_queries_never_select_binary_data(client, team, database):
    ws_id = team["workspace"]["id"]
    alice_h = team["alice"]["headers"]

    upload = client.post(
        f"/v1/workspaces/{ws_id}/attachments",
        headers=alice_h,
        files={"file": ("notes.txt", b"binary-blob-payload-check", "text/plain")},
    )
    assert upload.status_code == 201, upload.text
    att = upload.json()

    msg = _post_message(
        client,
        ws_id,
        alice_h,
        "Message with attachment",
        attachment_ids=[att["id"]],
    )
    assert msg.status_code == 201, msg.text
    msg_id = msg.json()["id"]

    executed_sql: list[str] = []

    def _capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        executed_sql.append(statement)

    event.listen(database.engine, "before_cursor_execute", _capture)
    try:
        for url in (
            f"/v1/workspaces/{ws_id}",
            f"/v1/workspaces/{ws_id}/messages",
            f"/v1/messages/{msg_id}",
        ):
            executed_sql.clear()
            resp = client.get(url, headers=alice_h)
            assert resp.status_code == 200, resp.text
            payload = resp.json()
            if isinstance(payload, dict) and "messages" in payload:
                target = next(m for m in payload["messages"] if m["id"] == msg_id)
            elif isinstance(payload, list):
                target = next(m for m in payload if m["id"] == msg_id)
            else:
                target = payload
            assert len(target["attachments"]) == 1
            assert target["attachments"][0]["filename"] == "notes.txt"
            att_queries = [sql for sql in executed_sql if "message_attachments" in sql.lower()]
            assert att_queries, f"Expected an attachment metadata query for {url}"
            for sql in att_queries:
                assert "message_attachments.data" not in sql.lower(), (
                    f"Binary data column must not be selected in metadata query: {sql}"
                )
    finally:
        event.remove(database.engine, "before_cursor_execute", _capture)


def test_tie_safe_cursor_pagination_equal_timestamps(client, team, database):
    ws_id = team["workspace"]["id"]
    alice_h = team["alice"]["headers"]

    created_ids = [
        _post_message(client, ws_id, alice_h, f"Tie msg {idx}").json()["id"] for idx in range(5)
    ]
    fixed_ts = 1_700_000_000.0
    with database.session(write=True) as db:
        for mid in created_ids:
            row = db.get(Message, mid)
            assert row is not None
            row.created_at = fixed_ts

    # Supplying before_id without before returns 422.
    bad = client.get(
        f"/v1/workspaces/{ws_id}/messages?before_id={created_ids[0]}",
        headers=alice_h,
    )
    assert bad.status_code == 422

    # Page backwards across all 5 equal-timestamp messages with limit=2 using (before, before_id).
    seen_pages: list[list[str]] = []
    before: float | None = None
    before_id: str | None = None
    for _ in range(10):
        params = "limit=2"
        if before is not None and before_id is not None:
            params += f"&before={before}&before_id={before_id}"
        page = client.get(
            f"/v1/workspaces/{ws_id}/messages?{params}",
            headers=alice_h,
        ).json()
        if not page:
            break
        seen_pages.append([m["id"] for m in page])
        oldest = page[0]
        before = oldest["created_at"]
        before_id = oldest["id"]

    # Reassembling pages oldest-first yields the exact sorted ID set with zero duplicates or gaps.
    collected = [mid for page in reversed(seen_pages) for mid in page]
    assert len(collected) == 5
    assert collected == sorted(created_ids)


def test_deep_ancestor_validation_uses_bounded_constant_queries(client, team, database):
    ws_id = team["workspace"]["id"]
    alice_h = team["alice"]["headers"]

    parent_id: str | None = None
    for depth in range(50):
        payload = {"parent_message_id": parent_id} if parent_id else {}
        resp = _post_message(client, ws_id, alice_h, f"Depth {depth}", **payload)
        assert resp.status_code == 201, resp.text
        parent_id = resp.json()["id"]

    executed_sql: list[str] = []

    def _capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        executed_sql.append(statement)

    event.listen(database.engine, "before_cursor_execute", _capture)
    try:
        # 1. Replying at depth 50 runs ONE recursive CTE rather than 50 per-hop SELECTs.
        executed_sql.clear()
        deep_reply = _post_message(
            client, ws_id, alice_h, "Depth 50 reply", parent_message_id=parent_id
        )
        assert deep_reply.status_code == 201, deep_reply.text
        cte_queries = [sql for sql in executed_sql if "with recursive" in sql.lower()]
        msg_selects = [
            sql
            for sql in executed_sql
            if sql.lstrip().lower().startswith(("select", "with recursive"))
            and "from messages" in sql.lower()
        ]
        assert len(cte_queries) == 1
        assert len(msg_selects) <= 4

        # 2. Submitting a request at depth 51 runs the ancestor CTE ONCE (never twice!).
        executed_sql.clear()
        deep_req = create_request(
            client, team, parent_message_id=deep_reply.json()["id"], title="Deep request"
        )
        assert deep_req.status_code == 201, deep_req.text
        req_cte_queries = [sql for sql in executed_sql if "with recursive" in sql.lower()]
        assert len(req_cte_queries) == 1
    finally:
        event.remove(database.engine, "before_cursor_execute", _capture)


def test_migration_0023_upgrade_and_downgrade(tmp_path):
    db = Database(f"sqlite:///{tmp_path / 'mig23.db'}")
    try:
        cfg = migration_config()
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0022")
            insp = sa_inspect(conn)
            assert "parent_message_id" not in {col["name"] for col in insp.get_columns("messages")}
            assert "ix_messages_request_id" not in {
                idx["name"] for idx in insp.get_indexes("messages")
            }

            now = time.time()
            conn.execute(
                text(
                    "insert into users (id, created_at, email, handle, name, password_hash, active, preferences) "
                    "values ('u1', :now, 'u1@e.org', 'u1', 'U1', 'h', 1, '{}')"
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
            for wid in ("w1", "w2"):
                conn.execute(
                    text(
                        "insert into workspaces (id, created_at, tenant_id, project_id, title, goal, owner_id, "
                        "status, visibility, member_ids, tags, version, checkpoint_seq, updated_at) "
                        "values (:wid, :now, 't1', 'p1', 'W', 'G', 'u1', 'exploring', 'project', '[]', '[]', 1, 0, :now)"
                    ),
                    {"wid": wid, "now": now},
                )
            # Same-workspace legacy reply_to should backfill; cross-workspace reply_to must not.
            conn.execute(
                text(
                    "insert into messages (id, created_at, tenant_id, project_id, workspace_id, actor_kind, "
                    "actor_id, on_behalf_of, body, intent, recipients, reply_to, provenance, attachment_ids) "
                    "values ('m1', :now, 't1', 'p1', 'w1', 'human', 'u1', 'u1', 'Root', 'message', '[]', NULL, '{}', '[]')"
                ),
                {"now": now},
            )
            conn.execute(
                text(
                    "insert into messages (id, created_at, tenant_id, project_id, workspace_id, actor_kind, "
                    "actor_id, on_behalf_of, body, intent, recipients, reply_to, provenance, attachment_ids) "
                    "values ('m2', :now, 't1', 'p1', 'w1', 'human', 'u1', 'u1', 'Legacy reply', 'message', '[]', 'm1', '{}', '[]')"
                ),
                {"now": now + 1},
            )
            conn.execute(
                text(
                    "insert into messages (id, created_at, tenant_id, project_id, workspace_id, actor_kind, "
                    "actor_id, on_behalf_of, body, intent, recipients, reply_to, provenance, attachment_ids) "
                    "values ('m_other', :now, 't1', 'p1', 'w2', 'human', 'u1', 'u1', 'Other ws', 'message', '[]', 'm1', '{}', '[]')"
                ),
                {"now": now + 2},
            )
            # Legacy 2-node reply_to cycle (c1 <-> c2) must be broken deterministically on upgrade.
            conn.execute(
                text(
                    "insert into messages (id, created_at, tenant_id, project_id, workspace_id, actor_kind, "
                    "actor_id, on_behalf_of, body, intent, recipients, reply_to, provenance, attachment_ids) "
                    "values ('c1', :now, 't1', 'p1', 'w1', 'human', 'u1', 'u1', 'Cycle 1', 'message', '[]', NULL, '{}', '[]')"
                ),
                {"now": now + 3},
            )
            conn.execute(
                text(
                    "insert into messages (id, created_at, tenant_id, project_id, workspace_id, actor_kind, "
                    "actor_id, on_behalf_of, body, intent, recipients, reply_to, provenance, attachment_ids) "
                    "values ('c2', :now, 't1', 'p1', 'w1', 'human', 'u1', 'u1', 'Cycle 2', 'message', '[]', 'c1', '{}', '[]')"
                ),
                {"now": now + 4},
            )
            conn.execute(text("update messages set reply_to = 'c2' where id = 'c1'"))

            command.upgrade(cfg, "0023")
            insp = sa_inspect(conn)
            assert "parent_message_id" in {col["name"] for col in insp.get_columns("messages")}
            indexes = {idx["name"] for idx in insp.get_indexes("messages")}
            assert "ix_messages_parent_message_id" in indexes
            assert "ix_messages_request_id" in indexes
            assert (
                conn.execute(
                    text("select parent_message_id from messages where id = 'm2'")
                ).scalar_one()
                == "m1"
            )
            assert (
                conn.execute(
                    text("select parent_message_id from messages where id = 'm_other'")
                ).scalar_one()
                is None
            )
            # 2-node cycle broken deterministically: lexicographically earliest node ('c1') becomes root.
            assert (
                conn.execute(
                    text("select parent_message_id from messages where id = 'c1'")
                ).scalar_one()
                is None
            )
            assert (
                conn.execute(
                    text("select parent_message_id from messages where id = 'c2'")
                ).scalar_one()
                == "c1"
            )
            # Insert a 3rd message using parent_message_id directly (reply_to NULL) before downgrade.
            conn.execute(
                text(
                    "insert into messages (id, created_at, tenant_id, project_id, workspace_id, actor_kind, "
                    "actor_id, on_behalf_of, body, intent, recipients, reply_to, parent_message_id, provenance, attachment_ids) "
                    "values ('m3', :now, 't1', 'p1', 'w1', 'human', 'u1', 'u1', 'Grandchild', 'message', '[]', NULL, 'm2', '{}', '[]')"
                ),
                {"now": now + 5},
            )
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []

            command.downgrade(cfg, "0022")
            insp = sa_inspect(conn)
            assert "parent_message_id" not in {col["name"] for col in insp.get_columns("messages")}
            indexes_down = {idx["name"] for idx in insp.get_indexes("messages")}
            assert "ix_messages_parent_message_id" not in indexes_down
            assert "ix_messages_request_id" not in indexes_down
            assert conn.execute(text("select count(*) from messages")).scalar_one() == 6
            # Downgrade preserved m3's parent link into empty reply_to!
            assert (
                conn.execute(text("select reply_to from messages where id = 'm3'")).scalar_one()
                == "m2"
            )
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []

            command.upgrade(cfg, "0023")
            insp = sa_inspect(conn)
            assert "parent_message_id" in {col["name"] for col in insp.get_columns("messages")}
            indexes_reup = {idx["name"] for idx in insp.get_indexes("messages")}
            assert "ix_messages_parent_message_id" in indexes_reup
            assert "ix_messages_request_id" in indexes_reup
            assert (
                conn.execute(
                    text("select parent_message_id from messages where id = 'm2'")
                ).scalar_one()
                == "m1"
            )
            # Round-trip 0023 -> 0022 -> 0023 preserved m3's parent_message_id!
            assert (
                conn.execute(
                    text("select parent_message_id from messages where id = 'm3'")
                ).scalar_one()
                == "m2"
            )
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
    finally:
        db.close()
