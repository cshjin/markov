"""Anchored artifact comments with explicit promotion to work requests (Issue #84)."""

import asyncio
import json
import uuid

from conftest import register
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from test_execution import claim, enroll, result_payload
from typer.testing import CliRunner

from markov.acp import render_acp_prompt
from markov.cli import app as cli
from markov.mcp_server import server as mcp_server
from markov.models import InboxItem, Task, WorkRequest
from markov.objections import allowed_sources
from markov.providers import SYSTEM, prompt_context
from markov.worker import HostedWorker


def _publish(client, headers, workspace_id, title, files, *, acknowledge_warnings=False):
    draft = client.post(
        f"/v1/workspaces/{workspace_id}/checkpoint-drafts",
        headers=headers,
        json={"title": title, "summary": f"{title}. No test run.", "files": files},
    )
    assert draft.status_code == 201, draft.text
    draft_data = draft.json()["draft"]
    pub = client.post(
        f"/v1/checkpoint-drafts/{draft_data['id']}/publish",
        headers=headers,
        json={
            "manifest_sha256": draft_data["manifest_sha256"],
            "acknowledge_warnings": acknowledge_warnings,
        },
    )
    assert pub.status_code == 200, pub.text
    return pub.json()


def _add_comment(client, headers, artifact_id, body, *, line_start=None, line_end=None, key=None):
    payload = {"body": body}
    if line_start is not None:
        payload["line_start"] = line_start
    if line_end is not None:
        payload["line_end"] = line_end
    return client.post(
        f"/v1/artifacts/{artifact_id}/comments",
        headers={**headers, "Idempotency-Key": key or str(uuid.uuid4())},
        json=payload,
    )


def _invite_member(client, team, handle):
    invitation = client.post(
        f"/v1/projects/{team['project']['id']}/invitations",
        headers=team["alice"]["headers"],
        json={},
    ).json()["token"]
    member = register(client, handle)
    joined = client.post(
        "/v1/invitations/accept", headers=member["headers"], json={"token": invitation}
    )
    assert joined.status_code == 200, joined.text
    return member


def test_comment_creation_line_ranges_redaction_and_idempotency(client, team):
    cp = _publish(
        client,
        team["alice"]["headers"],
        team["workspace"]["id"],
        "Multi-line source",
        [
            {
                "path": "scheduler.py",
                "kind": "code",
                "content": (
                    "def acquire_lease(worker_id):\n"
                    "    # line two with key sk-1234567890abcdefghijklmnopqrstuvwxyz\n"
                    "    timeout = 30\n"
                    "    return timeout\n"
                ),
            },
            {
                "path": "long.txt",
                "kind": "document",
                "content": "A" * 700 + "\nsecond line\n",
            },
            {
                "path": "empty.txt",
                "kind": "document",
                "content": "",
            },
        ],
        acknowledge_warnings=True,
    )
    by_path = {a["path"]: a for a in cp["artifacts"]}
    sched_id = by_path["scheduler.py"]["id"]
    long_id = by_path["long.txt"]["id"]
    empty_id = by_path["empty.txt"]["id"]

    # 1. File-level comment
    file_resp = _add_comment(
        client,
        team["alice"]["headers"],
        sched_id,
        "Check lease renewal edge cases; leaked token mk_" + "a" * 44,
    )
    assert file_resp.status_code == 201, file_resp.text
    file_comment = file_resp.json()
    assert file_comment["line_start"] is None
    assert file_comment["line_end"] is None
    assert file_comment["quote"] is None
    assert file_comment["status"] == "open"
    assert file_comment["promoted_request_ids"] == []
    assert "[REDACTED CREDENTIAL]" in file_comment["body"]
    assert "mk_" not in file_comment["body"]

    # 2. Single-line comment (line_end defaults to line_start) + secret redaction in auto-quote
    single_resp = _add_comment(
        client,
        team["bob"]["headers"],
        sched_id,
        "Remove this hardcoded secret.",
        line_start=2,
    )
    assert single_resp.status_code == 201, single_resp.text
    single = single_resp.json()
    assert single["line_start"] == 2
    assert single["line_end"] == 2
    assert "[REDACTED CREDENTIAL]" in single["quote"]
    assert "sk-1234" not in single["quote"]

    # 3. Multi-line comment + idempotency replay & 409 conflict
    idem_key = "comment-idem-key-001"
    range_resp = _add_comment(
        client,
        team["alice"]["headers"],
        sched_id,
        "Should timeout be configurable?",
        line_start=3,
        line_end=4,
        key=idem_key,
    )
    assert range_resp.status_code == 201, range_resp.text
    range_comment = range_resp.json()
    assert range_comment["quote"] == "    timeout = 30\n    return timeout"

    replay = _add_comment(
        client,
        team["alice"]["headers"],
        sched_id,
        "Should timeout be configurable?",
        line_start=3,
        line_end=4,
        key=idem_key,
    )
    assert replay.status_code == 201
    assert replay.json()["id"] == range_comment["id"]

    conflict_body = _add_comment(
        client,
        team["alice"]["headers"],
        sched_id,
        "Different body with same key",
        line_start=3,
        line_end=4,
        key=idem_key,
    )
    assert conflict_body.status_code == 409

    conflict_lines = _add_comment(
        client,
        team["alice"]["headers"],
        sched_id,
        "Should timeout be configurable?",
        line_start=1,
        line_end=2,
        key=idem_key,
    )
    assert conflict_lines.status_code == 409

    # 4. Long quote bounded to <= 500 chars
    long_resp = _add_comment(
        client, team["alice"]["headers"], long_id, "Long line check", line_start=1
    )
    assert long_resp.status_code == 201, long_resp.text
    assert len(long_resp.json()["quote"]) <= 500
    assert long_resp.json()["quote"].endswith("…")

    # 5. Empty file: file-level allowed, line range rejected with 422 INVALID_LINE_RANGE
    assert (
        _add_comment(client, team["alice"]["headers"], empty_id, "Empty placeholder").status_code
        == 201
    )
    bad_empty = _add_comment(
        client, team["alice"]["headers"], empty_id, "Line on empty", line_start=1
    )
    assert bad_empty.status_code == 422
    assert bad_empty.json()["error"]["code"] == "INVALID_LINE_RANGE"

    # 6. Invalid line ranges -> 422 INVALID_LINE_RANGE
    for bad_payload in (
        {"body": "zero start", "line_start": 0},
        {"body": "negative start", "line_start": -2},
        {"body": "reversed", "line_start": 3, "line_end": 2},
        {"body": "end only", "line_end": 2},
        {"body": "past EOF", "line_start": 5},
        {"body": "end past EOF", "line_start": 2, "line_end": 5},
    ):
        resp = client.post(
            f"/v1/artifacts/{sched_id}/comments",
            headers={**team["alice"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
            json=bad_payload,
        )
        assert resp.status_code == 422, (bad_payload, resp.text)
        assert resp.json()["error"]["code"] == "INVALID_LINE_RANGE"


def test_comment_mentions_never_create_tasks_or_work_requests(client, team, database):
    artifact = team["checkpoint"]["artifacts"][0]
    outsider = register(client, "outsider")

    # Mentioning an outsider (not in exploration audience) is refused with 422 UNKNOWN_MENTION
    bad = _add_comment(
        client,
        team["alice"]["headers"],
        artifact["id"],
        f"@{outsider['user']['handle']} please look at this.",
        line_start=1,
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "UNKNOWN_MENTION"

    # Mentioning both a collaborator and an agent notifies only; NEVER creates a request or task!
    resp = _add_comment(
        client,
        team["alice"]["headers"],
        artifact["id"],
        "@bob @alice-agent please verify this lease assumption.",
        line_start=1,
        line_end=2,
    )
    assert resp.status_code == 201, resp.text
    comment = resp.json()

    with database.session() as db:
        assert db.scalars(select(WorkRequest)).all() == []
        assert db.scalars(select(Task)).all() == []
        mentions = list(db.scalars(select(InboxItem).where(InboxItem.kind == "mention")))
        recipients = {(m.recipient_kind, m.recipient_id) for m in mentions}
        assert ("human", team["bob"]["user"]["id"]) in recipients
        assert ("agent", team["agent"]["id"]) in recipients
        assert all(m.refs.get("comment_id") == comment["id"] for m in mentions)


def test_promote_comment_to_agent_auto_manual_and_human_with_frozen_manifest_and_context(
    client, team, config, database
):
    artifact = team["checkpoint"]["artifacts"][0]
    comment = _add_comment(
        client,
        team["bob"]["headers"],
        artifact["id"],
        "Reconciliation must fence out stale attempt epochs.",
        line_start=2,
        line_end=2,
    ).json()

    # Create a hosted auto agent and a manual agent
    hosted_auto = client.post(
        "/v1/agents",
        headers=team["alice"]["headers"],
        json={
            "project_id": team["project"]["id"],
            "name": "Hosted analyst",
            "handle": "hosted-analyst",
            "execution_mode": "hosted",
            "policy": "auto",
        },
    ).json()
    manual_agent = client.post(
        "/v1/agents",
        headers=team["alice"]["headers"],
        json={
            "project_id": team["project"]["id"],
            "name": "Manual reviewer",
            "handle": "manual-reviewer",
            "execution_mode": "connector",
            "policy": "manual",
        },
    ).json()

    # 1. Promote to auto connector agent -> queued task, frozen source_comment in manifest & runner context
    promote_key = "promote-comment-key-001"
    promoted_resp = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": promote_key},
        json={
            "title": "Audit lease reconciliation fencing",
            "body": "Check whether stale attempt epochs are rejected on all write paths.",
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
            "acceptance_criteria": ["Cite proposal.md and list any gaps."],
        },
    )
    assert promoted_resp.status_code == 201, promoted_resp.text
    promoted = promoted_resp.json()
    req = promoted["request"]
    task = promoted["task"]
    expected_source_comment = {
        "id": comment["id"],
        "artifact_id": artifact["id"],
        "path": "proposal.md",
        "sha256": artifact["sha256"],
        "line_start": 2,
        "line_end": 2,
        "quote": "A lost lease requires reconciliation.",
        "author_id": team["bob"]["user"]["id"],
    }
    assert req["source_comment_id"] == comment["id"]
    assert task["status"] == "queued"
    assert task["manifest"]["source_comment"] == expected_source_comment
    assert task["source_comment"] == expected_source_comment
    assert promoted["comment"]["promoted_request_ids"] == [req["id"]]

    # Replay with exact same idempotency key returns same request & task
    replay = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": promote_key},
        json={
            "title": "Audit lease reconciliation fencing",
            "body": "Check whether stale attempt epochs are rejected on all write paths.",
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
            "acceptance_criteria": ["Cite proposal.md and list any gaps."],
        },
    )
    assert replay.status_code == 201
    assert replay.json()["request"]["id"] == req["id"]
    assert replay.json()["task"]["id"] == task["id"]

    # Reusing key with different payload -> 409
    mismatch = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": promote_key},
        json={
            "title": "Changed title",
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    )
    assert mismatch.status_code == 409

    # Resolving the comment AFTER promotion must NOT break frozen context integrity!
    resolved = client.post(
        f"/v1/artifact-comments/{comment['id']}/resolve",
        headers=team["alice"]["headers"],
    )
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "resolved"

    # Runner claims task and receives frozen source_comment in package + prompt contexts
    runner = enroll(client, team)
    work = claim(client, runner)
    assert work["task"]["id"] == task["id"]
    pkg = work["context"]
    assert pkg["manifest"]["source_comment"] == expected_source_comment
    ctx = prompt_context(pkg, SYSTEM, None)
    assert ctx["source_comment"] == expected_source_comment
    acp_prompt, _, _ = render_acp_prompt(pkg, ["proposal.md"])
    assert expected_source_comment["quote"] in acp_prompt
    assert f"comment:{comment['id']}" in allowed_sources(pkg["manifest"])

    # Submitting a result citing comment:<id> succeeds!
    res = result_payload(work)
    res["result"]["citations"] = ["proposal.md", f"comment:{comment['id']}"]
    done = client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=res,
    )
    assert done.status_code == 200, done.text

    # 2. Promote to hosted auto agent & execute through HostedWorker (omitting body -> defaults to comment body)
    hosted_resp = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Hosted check of lease fencing",
            "target_kind": "agent",
            "target_id": hosted_auto["id"],
            "kind": "analysis",
        },
    )
    assert hosted_resp.status_code == 201, hosted_resp.text
    hosted_task = hosted_resp.json()["task"]
    assert hosted_task["goal"] == comment["body"]
    assert hosted_task["manifest"]["source_comment"] == expected_source_comment
    worker = HostedWorker(database, config)
    claimed_jobs = worker.tick()
    assert len(claimed_jobs) == 1
    asyncio.run(worker.run_claimed(*claimed_jobs[0]))
    hosted_done = client.get(
        f"/v1/tasks/{hosted_task['id']}", headers=team["alice"]["headers"]
    ).json()
    assert hosted_done["status"] == "succeeded"

    # 3. Promote to manual agent -> requires exact owner approval!
    manual_resp = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**team["bob"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Manual audit of lease fencing",
            "body": "Run manual review against c1.",
            "target_kind": "agent",
            "target_id": manual_agent["id"],
            "kind": "analysis",
        },
    )
    assert manual_resp.status_code == 201, manual_resp.text
    manual_task = manual_resp.json()["task"]
    assert manual_task["status"] == "approval_required"
    assert manual_task["approval"]["manifest_sha256"] == manual_task["manifest_sha256"]
    assert manual_task["manifest"]["source_comment"] == expected_source_comment

    # 4. Promote to a human (Bob -> Alice for review) -> task is None, request linked to comment!
    human_resp = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**team["bob"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Please confirm epoch fencing requirement",
            "body": "Should reconciliation reject every stale lease write?",
            "target_kind": "human",
            "target_id": team["alice"]["user"]["id"],
            "kind": "review",
        },
    )
    assert human_resp.status_code == 201, human_resp.text
    human_data = human_resp.json()
    assert human_data["task"] is None
    assert human_data["request"]["source_comment_id"] == comment["id"]
    assert human_data["request"]["status"] == "pending"
    assert len(human_data["comment"]["promoted_request_ids"]) == 4

    # 5. Promoting with a mismatched checkpoint_id is rejected (422)
    cp2 = _publish(
        client,
        team["alice"]["headers"],
        team["workspace"]["id"],
        "Second checkpoint",
        [{"path": "proposal.md", "content": "# Proposal v2\nUpdated text."}],
    )
    wrong_cp = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Wrong checkpoint promotion",
            "target_kind": "agent",
            "target_id": hosted_auto["id"],
            "kind": "analysis",
            "checkpoint_id": cp2["id"],
        },
    )
    assert wrong_cp.status_code == 422

    # 6. Commenting on a task result artifact inherits its checkpoint and freezes source_task_id on promote
    task_detail = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    result_artifact = task_detail["artifacts"][0]
    res_comment = _add_comment(
        client, team["alice"]["headers"], result_artifact["id"], "Follow up on this result summary."
    )
    assert res_comment.status_code == 201, res_comment.text
    assert res_comment.json()["checkpoint_id"] == team["checkpoint"]["id"]
    res_promote = client.post(
        f"/v1/artifact-comments/{res_comment.json()['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Expand on result summary",
            "target_kind": "agent",
            "target_id": hosted_auto["id"],
            "kind": "analysis",
        },
    )
    assert res_promote.status_code == 201, res_promote.text
    assert res_promote.json()["task"]["manifest"]["source_task_id"] == task["id"]
    assert any(
        inp["artifact_id"] == result_artifact["id"]
        for inp in res_promote.json()["task"]["manifest"]["inputs"]
    )


def test_resolution_permissions_author_owner_member_and_outsider(client, team):
    carol = _invite_member(client, team, "carol")
    outsider = register(client, "outsider_res")
    artifact = team["checkpoint"]["artifacts"][0]

    # Bob posts two comments
    c1 = _add_comment(client, team["bob"]["headers"], artifact["id"], "Comment one").json()
    c2 = _add_comment(client, team["bob"]["headers"], artifact["id"], "Comment two").json()

    # Outsider gets 404 (never 403!)
    assert (
        client.post(
            f"/v1/artifact-comments/{c1['id']}/resolve", headers=outsider["headers"]
        ).status_code
        == 404
    )

    # Carol (project member, neither author nor exploration owner) gets 403!
    carol_res = client.post(f"/v1/artifact-comments/{c1['id']}/resolve", headers=carol["headers"])
    assert carol_res.status_code == 403

    # Bob (author) can resolve c1
    bob_res = client.post(
        f"/v1/artifact-comments/{c1['id']}/resolve", headers=team["bob"]["headers"]
    )
    assert bob_res.status_code == 200
    assert bob_res.json()["status"] == "resolved"
    assert bob_res.json()["resolved_by"] == team["bob"]["user"]["id"]

    # Double-resolving c1 returns 409
    assert (
        client.post(
            f"/v1/artifact-comments/{c1['id']}/resolve", headers=team["bob"]["headers"]
        ).status_code
        == 409
    )

    # Alice (exploration owner) can resolve Bob's c2
    alice_res = client.post(
        f"/v1/artifact-comments/{c2['id']}/resolve", headers=team["alice"]["headers"]
    )
    assert alice_res.status_code == 200
    assert alice_res.json()["status"] == "resolved"
    assert alice_res.json()["resolved_by"] == team["alice"]["user"]["id"]


def test_authorization_restricted_narrowed_removed_archived_runner_and_mcp(client, team):
    carol = _invite_member(client, team, "carol_auth")
    outsider = register(client, "outsider_auth")

    # Create a restricted exploration with Alice (owner) + Bob (member); Carol excluded!
    restricted_ws = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={
            "title": "Restricted design",
            "goal": "Private audit.",
            "visibility": "restricted",
            "member_ids": [team["bob"]["user"]["id"]],
        },
    ).json()
    cp = _publish(
        client,
        team["alice"]["headers"],
        restricted_ws["id"],
        "Restricted c1",
        [{"path": "secret.md", "content": "Line 1\nLine 2\n"}],
    )
    artifact_id = cp["artifacts"][0]["id"]
    comment = _add_comment(
        client, team["bob"]["headers"], artifact_id, "Bob's private note", line_start=1
    ).json()

    # Outsider and excluded project member Carol both get 404 on EVERY route (even with X-Markov-Client: mcp!)
    for unauthorized in (
        outsider["headers"],
        carol["headers"],
        {**carol["headers"], "X-Markov-Client": "mcp"},
    ):
        assert (
            client.get(f"/v1/artifacts/{artifact_id}/comments", headers=unauthorized).status_code
            == 404
        )
        assert (
            client.get(
                f"/v1/workspaces/{restricted_ws['id']}/comments", headers=unauthorized
            ).status_code
            == 404
        )
        assert (
            client.get(f"/v1/artifact-comments/{comment['id']}", headers=unauthorized).status_code
            == 404
        )
        assert _add_comment(client, unauthorized, artifact_id, "Sneak").status_code == 404
        assert (
            client.post(
                f"/v1/artifact-comments/{comment['id']}/resolve", headers=unauthorized
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/v1/artifact-comments/{comment['id']}/promote",
                headers={**unauthorized, "Idempotency-Key": str(uuid.uuid4())},
                json={
                    "title": "Sneak promote",
                    "target_kind": "agent",
                    "target_id": team["agent"]["id"],
                    "kind": "analysis",
                },
            ).status_code
            == 404
        )

    # MCP client (authorized user Alice): reads succeed (200), ALL mutations refused (403)!
    mcp_headers = {**team["alice"]["headers"], "X-Markov-Client": "mcp"}
    assert (
        client.get(f"/v1/artifacts/{artifact_id}/comments", headers=mcp_headers).status_code == 200
    )
    assert (
        client.get(
            f"/v1/workspaces/{restricted_ws['id']}/comments", headers=mcp_headers
        ).status_code
        == 200
    )
    assert (
        client.get(f"/v1/artifact-comments/{comment['id']}", headers=mcp_headers).status_code == 200
    )
    assert _add_comment(client, mcp_headers, artifact_id, "MCP comment").status_code == 403
    assert (
        client.post(
            f"/v1/artifact-comments/{comment['id']}/resolve", headers=mcp_headers
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/artifact-comments/{comment['id']}/promote",
            headers={**mcp_headers, "Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "MCP promote",
                "target_kind": "agent",
                "target_id": team["agent"]["id"],
                "kind": "analysis",
            },
        ).status_code
        == 403
    )
    # MCP also cannot bypass /promote by passing source_comment_id to /requests!
    assert (
        client.post(
            f"/v1/workspaces/{restricted_ws['id']}/requests",
            headers={**mcp_headers, "Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "MCP direct source_comment_id",
                "body": "Bypass attempt",
                "checkpoint_id": cp["id"],
                "target_kind": "agent",
                "target_id": team["agent"]["id"],
                "kind": "analysis",
                "source_comment_id": comment["id"],
            },
        ).status_code
        == 403
    )

    # Verify MCP server registers ONLY read-only list_artifact_comments (no mutating comment tool)
    mcp_tools = {tool.name: tool for tool in mcp_server._tool_manager.list_tools()}
    assert "list_artifact_comments" in mcp_tools
    assert mcp_tools["list_artifact_comments"].annotations.readOnlyHint is True
    assert not any(
        name in mcp_tools
        for name in (
            "add_artifact_comment",
            "create_artifact_comment",
            "resolve_artifact_comment",
            "promote_artifact_comment",
        )
    )

    # Runner credentials refused (403) on ALL comment endpoints!
    runner = enroll(client, team)
    assert (
        client.get(f"/v1/artifacts/{artifact_id}/comments", headers=runner["headers"]).status_code
        == 403
    )
    assert (
        client.get(
            f"/v1/workspaces/{restricted_ws['id']}/comments", headers=runner["headers"]
        ).status_code
        == 403
    )
    assert _add_comment(client, runner["headers"], artifact_id, "Runner comment").status_code == 403
    assert (
        client.post(
            f"/v1/artifact-comments/{comment['id']}/resolve", headers=runner["headers"]
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/artifact-comments/{comment['id']}/promote",
            headers={**runner["headers"], "Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Runner promote",
                "target_kind": "agent",
                "target_id": team["agent"]["id"],
                "kind": "analysis",
            },
        ).status_code
        == 403
    )

    # Narrow audience (remove Bob from restricted exploration) -> Bob gets 404 even on his own comment!
    ws_ver = client.get(
        f"/v1/workspaces/{restricted_ws['id']}", headers=team["alice"]["headers"]
    ).json()["workspace"]["version"]
    patched = client.patch(
        f"/v1/workspaces/{restricted_ws['id']}",
        headers={**team["alice"]["headers"], "If-Match": str(ws_ver)},
        json={"visibility": "restricted", "member_ids": []},
    )
    assert patched.status_code == 200
    assert (
        client.get(
            f"/v1/artifacts/{artifact_id}/comments", headers=team["bob"]["headers"]
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/artifact-comments/{comment['id']}/resolve", headers=team["bob"]["headers"]
        ).status_code
        == 404
    )

    # Remove Carol from project -> Carol gets 404 on the project-visible exploration too!
    pub_artifact = team["checkpoint"]["artifacts"][0]["id"]
    assert (
        client.get(f"/v1/artifacts/{pub_artifact}/comments", headers=carol["headers"]).status_code
        == 200
    )
    removed = client.delete(
        f"/v1/projects/{team['project']['id']}/members/{carol['user']['id']}",
        headers=team["alice"]["headers"],
    )
    assert removed.status_code == 200
    assert (
        client.get(f"/v1/artifacts/{pub_artifact}/comments", headers=carol["headers"]).status_code
        == 404
    )

    # Archive exploration -> reads remain 200, all comment mutations return 409!
    ws_ver2 = patched.json()["version"]
    archived = client.patch(
        f"/v1/workspaces/{restricted_ws['id']}",
        headers={**team["alice"]["headers"], "If-Match": str(ws_ver2)},
        json={"status": "archived"},
    )
    assert archived.status_code == 200
    assert (
        client.get(
            f"/v1/artifacts/{artifact_id}/comments", headers=team["alice"]["headers"]
        ).status_code
        == 200
    )
    assert (
        _add_comment(client, team["alice"]["headers"], artifact_id, "While archived").status_code
        == 409
    )
    assert (
        client.post(
            f"/v1/artifact-comments/{comment['id']}/resolve", headers=team["alice"]["headers"]
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/v1/artifact-comments/{comment['id']}/promote",
            headers={**team["alice"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "While archived",
                "target_kind": "agent",
                "target_id": team["agent"]["id"],
                "kind": "analysis",
            },
        ).status_code
        == 409
    )


def test_workspace_comments_filters_brief_and_export(client, team):
    a1 = team["checkpoint"]["artifacts"][0]
    cp2 = _publish(
        client,
        team["alice"]["headers"],
        team["workspace"]["id"],
        "Second snapshot",
        [{"path": "notes.md", "content": "Note line 1\nNote line 2\n"}],
    )
    a2 = cp2["artifacts"][0]

    c1 = _add_comment(
        client, team["alice"]["headers"], a1["id"], "First comment", line_start=1
    ).json()
    c2 = _add_comment(
        client, team["bob"]["headers"], a2["id"], "Second comment", line_start=2
    ).json()

    # Promote c1 and resolve c2
    promoted = client.post(
        f"/v1/artifact-comments/{c1['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Inspect proposal line 1",
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    ).json()
    client.post(
        f"/v1/artifact-comments/{c2['id']}/resolve", headers=team["bob"]["headers"]
    ).raise_for_status()

    ws_id = team["workspace"]["id"]
    all_ws = client.get(f"/v1/workspaces/{ws_id}/comments", headers=team["alice"]["headers"]).json()
    assert [c["id"] for c in all_ws] == [c1["id"], c2["id"]]

    by_cp = client.get(
        f"/v1/workspaces/{ws_id}/comments?checkpoint_id={cp2['id']}",
        headers=team["alice"]["headers"],
    ).json()
    assert [c["id"] for c in by_cp] == [c2["id"]]

    by_art = client.get(
        f"/v1/workspaces/{ws_id}/comments?artifact_id={a1['id']}",
        headers=team["alice"]["headers"],
    ).json()
    assert [c["id"] for c in by_art] == [c1["id"]]

    open_only = client.get(
        f"/v1/workspaces/{ws_id}/comments?status=open",
        headers=team["alice"]["headers"],
    ).json()
    assert [c["id"] for c in open_only] == [c1["id"]]

    resolved_only = client.get(
        f"/v1/workspaces/{ws_id}/comments?status=resolved",
        headers=team["alice"]["headers"],
    ).json()
    assert [c["id"] for c in resolved_only] == [c2["id"]]

    # Brief reports open_comments count and comment events in recent_activity
    brief_data = client.get(
        f"/v1/workspaces/{ws_id}/brief", headers=team["alice"]["headers"]
    ).json()
    assert brief_data["totals"]["open_comments"] == 1
    event_kinds = {ev["kind"] for ev in brief_data["recent_activity"]}
    assert "artifact.commented" in event_kinds
    assert "artifact.comment_resolved" in event_kinds

    # Export includes artifact_comments with promoted_request_ids and comment events
    exported = json.loads(
        client.get(f"/v1/workspaces/{ws_id}/export", headers=team["alice"]["headers"]).content
    )
    exported_comments = {c["id"]: c for c in exported["artifact_comments"]}
    assert set(exported_comments) == {c1["id"], c2["id"]}
    assert exported_comments[c1["id"]]["promoted_request_ids"] == [promoted["request"]["id"]]
    assert exported_comments[c2["id"]]["status"] == "resolved"
    exported_event_kinds = {ev["kind"] for ev in exported["events"]}
    assert {"artifact.commented", "artifact.comment_resolved"} <= exported_event_kinds


def test_cli_comment_commands(client, team, http_server, monkeypatch, tmp_path):
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli-config"))
    artifact_id = team["checkpoint"]["artifacts"][0]["id"]
    runner = CliRunner()

    # Invalid --lines rejected cleanly
    bad = runner.invoke(cli, ["comment", "add", artifact_id, "--body", "hi", "--lines", "bad"])
    assert bad.exit_code != 0

    # Add line-anchored comment via CLI
    added = runner.invoke(
        cli,
        [
            "comment",
            "add",
            artifact_id,
            "--body",
            "Check lines 1 to 2 via CLI",
            "--lines",
            "1-2",
        ],
    )
    assert added.exit_code == 0, added.output
    comment = json.loads(added.output)
    assert comment["line_start"] == 1
    assert comment["line_end"] == 2
    assert comment["quote"] == "# Proposal\nA lost lease requires reconciliation."

    # List comments via CLI
    listed = runner.invoke(cli, ["comment", "list", artifact_id])
    assert listed.exit_code == 0, listed.output
    items = json.loads(listed.output)
    assert [item["id"] for item in items] == [comment["id"]]

    # Promote comment via CLI to @alice-agent
    promoted = runner.invoke(
        cli,
        [
            "comment",
            "promote",
            comment["id"],
            "--to",
            "@alice-agent",
            "--title",
            "CLI promoted review",
            "--body",
            "Audit reconciliation edge cases from CLI.",
        ],
    )
    assert promoted.exit_code == 0, promoted.output
    promo_data = json.loads(promoted.output)
    assert promo_data["request"]["source_comment_id"] == comment["id"]
    assert promo_data["task"]["manifest"]["source_comment"]["id"] == comment["id"]

    # Resolve comment via CLI
    resolved = runner.invoke(cli, ["comment", "resolve", comment["id"]])
    assert resolved.exit_code == 0, resolved.output
    assert json.loads(resolved.output)["status"] == "resolved"

    # Promote comment via CLI to a human (@bob) -> defaults to human clarification, task is None
    human_promoted = runner.invoke(
        cli,
        [
            "comment",
            "promote",
            comment["id"],
            "--to",
            "@bob",
            "--title",
            "CLI human check",
        ],
    )
    assert human_promoted.exit_code == 0, human_promoted.output
    human_data = json.loads(human_promoted.output)
    assert human_data["task"] is None
    assert human_data["request"]["target_kind"] == "human"
    assert human_data["request"]["source_comment_id"] == comment["id"]


def test_direct_request_source_comment_cross_workspace_and_integrity_check(client, team, database):
    from markov.errors import Problem
    from markov.models import ArtifactComment
    from markov.tasks import context_package

    artifact = team["checkpoint"]["artifacts"][0]
    comment = _add_comment(
        client, team["alice"]["headers"], artifact["id"], "Check line 1 directly.", line_start=1
    ).json()

    # Create a second exploration in the same project
    other_ws = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={"title": "Other exploration", "goal": "Separate scope."},
    ).json()
    other_cp = _publish(
        client,
        team["alice"]["headers"],
        other_ws["id"],
        "Other c1",
        [{"path": "other.md", "content": "Other line 1\n"}],
    )

    # Cross-workspace source_comment_id is rejected with 404
    cross = client.post(
        f"/v1/workspaces/{other_ws['id']}/requests",
        headers={**team["alice"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Cross workspace attempt",
            "body": "Should fail.",
            "checkpoint_id": other_cp["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
            "source_comment_id": comment["id"],
        },
    )
    assert cross.status_code == 404

    # Direct /requests in the same workspace with source_comment_id freezes source_comment
    direct = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**team["alice"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Direct request from comment",
            "body": "Audit line 1.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
            "source_comment_id": comment["id"],
        },
    )
    assert direct.status_code == 201, direct.text
    task_id = direct.json()["task"]["id"]
    assert direct.json()["task"]["manifest"]["source_comment"]["id"] == comment["id"]

    # Tampering with stored comment quote triggers 409 INPUT_INTEGRITY_ERROR in context_package
    with database.session(write=True) as db:
        row = db.get(ArtifactComment, comment["id"])
        assert row is not None
        row.quote = "Tampered quote"
    with database.session() as db:
        task_row = db.get(Task, task_id)
        assert task_row is not None
        try:
            context_package(db, task_row, team["alice"]["user"]["id"])
            raise AssertionError("Expected INPUT_INTEGRITY_ERROR")
        except Problem as error:
            assert error.status == 409
            assert error.code == "INPUT_INTEGRITY_ERROR"


def test_migration_0018_upgrade_and_downgrade(tmp_path):
    from alembic import command

    from markov.db import Database
    from markov.migration import migration_config

    db = Database(f"sqlite:///{tmp_path / 'mig18.db'}")
    try:
        cfg = migration_config()
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0017")
            insp = sa_inspect(conn)
            assert "artifact_comments" not in insp.get_table_names()
            assert "source_comment_id" not in {
                col["name"] for col in insp.get_columns("work_requests")
            }

            command.upgrade(cfg, "0018")
            insp = sa_inspect(conn)
            assert "artifact_comments" in insp.get_table_names()
            assert "source_comment_id" in {col["name"] for col in insp.get_columns("work_requests")}
            indexes = {idx["name"] for idx in insp.get_indexes("artifact_comments")}
            assert "ix_artifact_comments_artifact_created" in indexes

            command.downgrade(cfg, "0017")
            insp = sa_inspect(conn)
            assert "artifact_comments" not in insp.get_table_names()
            assert "source_comment_id" not in {
                col["name"] for col in insp.get_columns("work_requests")
            }

            command.upgrade(cfg, "0018")
            insp = sa_inspect(conn)
            assert "artifact_comments" in insp.get_table_names()
            assert "source_comment_id" in {col["name"] for col in insp.get_columns("work_requests")}
    finally:
        db.close()
