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


def test_mcp_annotation_request_with_source_comment_is_refused(client, team, database):
    """High #1: MCP clients cannot bypass comment promotion via /research/annotations/{id}/requests."""
    from test_studio_catalog import catalog
    from test_studio_figures import figure
    from test_studio_runs import imported

    items = catalog(client, team)
    result, _ = imported(client, team, items)
    plot = figure(client, team, items, [result["result"]["id"]])
    annotation = client.post(
        f"/v1/research/figures/{plot['id']}/annotations",
        headers={**team["bob"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "body": "Check convergence",
            "selection": {"kind": "points", "result_ids": [result["result"]["id"]]},
        },
    ).json()
    artifact = team["checkpoint"]["artifacts"][0]
    comment = _add_comment(
        client, team["alice"]["headers"], artifact["id"], "Anchored note", line_start=1
    ).json()
    outsider = register(client, "outsider_ann_mcp")

    # Authorized caller with MCP header (both lower and upper case) -> 403 and zero work created!
    for client_tag in ("mcp", "MCP"):
        resp = client.post(
            f"/v1/research/annotations/{annotation['id']}/requests",
            headers={
                **team["alice"]["headers"],
                "X-Markov-Client": client_tag,
                "Idempotency-Key": uuid.uuid4().hex,
            },
            json={
                "title": "MCP bypass via annotation request",
                "body": "Attempt to attach source_comment_id via MCP.",
                "checkpoint_id": team["checkpoint"]["id"],
                "target_kind": "agent",
                "target_id": team["agent"]["id"],
                "kind": "analysis",
                "source_comment_id": comment["id"],
            },
        )
        assert resp.status_code == 403, resp.text

    # Outsider with MCP header still gets 404 (never leaks annotation/comment existence via 403!)
    outsider_resp = client.post(
        f"/v1/research/annotations/{annotation['id']}/requests",
        headers={
            **outsider["headers"],
            "X-Markov-Client": "mcp",
            "Idempotency-Key": uuid.uuid4().hex,
        },
        json={
            "title": "Outsider MCP attempt",
            "body": "Should 404.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
            "source_comment_id": comment["id"],
        },
    )
    assert outsider_resp.status_code == 404

    with database.session() as db:
        assert db.scalars(select(WorkRequest)).all() == []
        assert db.scalars(select(Task)).all() == []


def test_multiline_pem_secret_and_500_char_boundary_redaction_preserves_line_numbers(client, team):
    """High #3: Multiline PEM interior lines & boundary-crossing secrets are redacted without shifting lines."""
    pem_secret = "MIIEowIBAAKCAQEAsupersecretkeymaterial9876543210"
    boundary_secret = "sk-" + "z" * 44
    cp = _publish(
        client,
        team["alice"]["headers"],
        team["workspace"]["id"],
        "Secret redaction boundary fixture",
        [
            {
                "path": "keys.txt",
                "kind": "document",
                "content": (
                    "-----BEGIN RSA PRIVATE KEY-----\n"
                    f"{pem_secret}\n"
                    "-----END RSA PRIVATE KEY-----\n"
                    "safe line four\n"
                    f"{'A' * 489} {boundary_secret}\n"
                ),
            }
        ],
        acknowledge_warnings=True,
    )
    artifact_id = cp["artifacts"][0]["id"]

    # Comment directly on line 2 (interior line of the 3-line PEM block!)
    interior = _add_comment(
        client,
        team["alice"]["headers"],
        artifact_id,
        "Remove private key block.",
        line_start=2,
        line_end=2,
    )
    assert interior.status_code == 201, interior.text
    interior_data = interior.json()
    assert interior_data["quote"] == "[REDACTED CREDENTIAL]"
    assert pem_secret not in (interior_data["quote"] or "")

    # Promote the interior-line comment and confirm frozen manifest quote is also redacted!
    promoted = client.post(
        f"/v1/artifact-comments/{interior_data['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Audit secret removal",
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    )
    assert promoted.status_code == 201, promoted.text
    manifest_quote = promoted.json()["task"]["manifest"]["source_comment"]["quote"]
    assert manifest_quote == "[REDACTED CREDENTIAL]"
    assert pem_secret not in manifest_quote

    # Line 4 after the 3-line PEM block STILL anchors cleanly at line 4 (zero line-number drift!)
    line4 = _add_comment(
        client,
        team["alice"]["headers"],
        artifact_id,
        "Line four check",
        line_start=4,
        line_end=4,
    )
    assert line4.status_code == 201, line4.text
    assert line4.json()["quote"] == "safe line four"

    # Line 5 has a secret crossing the 500-char quote clipping boundary -> zero secret chars survive!
    line5 = _add_comment(
        client,
        team["alice"]["headers"],
        artifact_id,
        "Boundary secret check",
        line_start=5,
        line_end=5,
    )
    assert line5.status_code == 201, line5.text
    q5 = line5.json()["quote"]
    assert len(q5) <= 500
    assert "sk-" not in q5
    assert "zzzz" not in q5
    assert "[REDACTED" in q5


def test_savepoint_idempotency_replay_on_concurrent_unique_collision(
    client, team, database, config, monkeypatch
):
    """Medium #4: Concurrent IntegrityError on (author/requester, idempotency_key) replays cleanly."""
    import markov.comments as comments_mod
    from markov.collaboration import submit_request
    from markov.schemas import ArtifactCommentCreate, RequestCreate

    artifact = team["checkpoint"]["artifacts"][0]
    key = "concurrent-comment-key-1"

    # First insert the comment normally.
    first = _add_comment(
        client, team["alice"]["headers"], artifact["id"], "Race body", line_start=1, key=key
    )
    assert first.status_code == 201, first.text
    first_id = first.json()["id"]

    # Simulate a concurrent writer that missed the initial fast-path lookup and hit IntegrityError.
    orig_lookup = comments_mod._lookup_idempotent_comment
    calls = {"count": 0}

    def miss_once(db, user_id, idem_key):
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return orig_lookup(db, user_id, idem_key)

    monkeypatch.setattr(comments_mod, "_lookup_idempotent_comment", miss_once)
    with database.session(write=True) as db:
        replayed = comments_mod.create_comment(
            db,
            team["alice"]["user"]["id"],
            artifact["id"],
            ArtifactCommentCreate(body="Race body", line_start=1),
            key,
        )
        assert replayed.id == first_id

    # Same concurrent collision with a DIFFERENT payload raises 409 STALE_VERSION cleanly.
    calls["count"] = 0
    from markov.errors import Problem

    with database.session(write=True) as db:
        try:
            comments_mod.create_comment(
                db,
                team["alice"]["user"]["id"],
                artifact["id"],
                ArtifactCommentCreate(body="Different race body", line_start=1),
                key,
            )
            raise AssertionError("Expected 409 conflict")
        except Problem as error:
            assert error.status == 409
            assert error.code == "STALE_VERSION"

    # Verify submit_request also replays on concurrent IntegrityError (savepoint recovery).
    monkeypatch.setattr(comments_mod, "_lookup_idempotent_comment", orig_lookup)
    req_key = "concurrent-promote-key-1"
    req_data = RequestCreate(
        title="Concurrent promote",
        body="Race promote body",
        checkpoint_id=team["checkpoint"]["id"],
        target_kind="agent",
        target_id=team["agent"]["id"],
        kind="analysis",
        source_comment_id=first_id,
    )
    with database.session(write=True) as db:
        created = submit_request(
            db, team["alice"]["user"]["id"], team["workspace"]["id"], req_data, req_key, config
        )
        created_id = created.id

    with database.session(write=True) as db:
        orig_scalar = db.scalar
        skipped = {"done": False}

        def miss_precheck(stmt, *args, **kwargs):
            if not skipped["done"] and "work_requests" in str(stmt):
                skipped["done"] = True
                return None
            return orig_scalar(stmt, *args, **kwargs)

        monkeypatch.setattr(db, "scalar", miss_precheck)
        replayed_req = submit_request(
            db, team["alice"]["user"]["id"], team["workspace"]["id"], req_data, req_key, config
        )
        assert replayed_req.id == created_id


def test_research_artifact_promotion_retry_stays_stable_after_new_checkpoint(
    client, team, database
):
    """Medium #5: Promoting a comment on an unlinked research artifact replays 201 after c2 is published."""
    from markov.models import ArtifactVersion
    from markov.security import sha256

    ws = team["workspace"]
    raw_content = "step,loss\n1,0.42\n2,0.19\n"
    with database.session(write=True) as db:
        research_art = ArtifactVersion(
            tenant_id=ws["tenant_id"],
            project_id=ws["project_id"],
            workspace_id=ws["id"],
            checkpoint_id=None,
            task_id=None,
            path="runs/run-1/raw.csv",
            kind="data",
            content=raw_content,
            sha256=sha256(raw_content),
            size=len(raw_content.encode("utf-8")),
        )
        db.add(research_art)
        db.flush()
        research_art_id = research_art.id

    comment = _add_comment(
        client, team["alice"]["headers"], research_art_id, "Check loss drop on line 3", line_start=3
    ).json()
    assert comment["checkpoint_id"] is None

    promo_key = "research-artifact-retry-key"
    payload = {
        "title": "Investigate step 2 loss drop",
        "target_kind": "agent",
        "target_id": team["agent"]["id"],
        "kind": "analysis",
    }
    first = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": promo_key},
        json=payload,
    )
    assert first.status_code == 201, first.text
    first_data = first.json()
    assert first_data["request"]["checkpoint_id"] == team["checkpoint"]["id"]

    # Publish a newer checkpoint c2!
    _publish(
        client,
        team["alice"]["headers"],
        ws["id"],
        "Newer checkpoint c2",
        [{"path": "proposal.md", "content": "# Proposal c2\nNewer text."}],
    )

    # Exact retry with the SAME idempotency key must replay 201 (anchored to c1), NOT 409!
    retry = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": promo_key},
        json=payload,
    )
    assert retry.status_code == 201, retry.text
    assert retry.json()["request"]["id"] == first_data["request"]["id"]
    assert retry.json()["request"]["checkpoint_id"] == team["checkpoint"]["id"]
    assert retry.json()["task"]["id"] == first_data["task"]["id"]

    # Different payload with the same key still returns 409!
    changed = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": promo_key},
        json={**payload, "title": "Changed title on retry"},
    )
    assert changed.status_code == 409


def test_unified_source_comment_resolution_on_direct_requests_and_checkpoint_tamper(
    client, team, database
):
    """Medium #6: Direct /requests auto-attaches result source_task_id & tampered checkpoint_id -> 409."""
    from markov.models import ArtifactComment

    # Create and complete an agent task so we have a task result artifact.
    req = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Initial analysis",
            "body": "Analyze proposal.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    ).json()
    runner = enroll(client, team)
    work = claim(client, runner)
    client.post(
        f"/v1/tasks/{req['task']['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    ).raise_for_status()
    task_detail = client.get(
        f"/v1/tasks/{req['task']['id']}", headers=team["alice"]["headers"]
    ).json()
    res_artifact = task_detail["artifacts"][0]

    res_comment = _add_comment(
        client, team["alice"]["headers"], res_artifact["id"], "Follow up directly via /requests"
    ).json()

    # Promote via DIRECT POST /workspaces/{id}/requests with source_comment_id (omitting source_task_id):
    # unified resolve_source_comment must automatically freeze the originating source_task_id and result artifact!
    direct = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Direct follow-up on result comment",
            "body": "Check the summary.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
            "source_comment_id": res_comment["id"],
        },
    )
    assert direct.status_code == 201, direct.text
    direct_task = direct.json()["task"]
    assert direct_task["manifest"]["source_task_id"] == req["task"]["id"]
    assert any(
        inp["artifact_id"] == res_artifact["id"] for inp in direct_task["manifest"]["inputs"]
    )

    # Tamper comment.checkpoint_id so it disagrees with its artifact's checkpoint -> 409 INPUT_INTEGRITY_ERROR!
    cp2 = _publish(
        client,
        team["alice"]["headers"],
        team["workspace"]["id"],
        "Checkpoint two",
        [{"path": "proposal.md", "content": "# Proposal v2\nUpdated."}],
    )
    cp1_artifact = team["checkpoint"]["artifacts"][0]
    tampered = _add_comment(
        client, team["alice"]["headers"], cp1_artifact["id"], "Will be tampered", line_start=1
    ).json()
    with database.session(write=True) as db:
        row = db.get(ArtifactComment, tampered["id"])
        assert row is not None
        row.checkpoint_id = cp2["id"]

    tampered_promote = client.post(
        f"/v1/artifact-comments/{tampered['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Should fail integrity",
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    )
    assert tampered_promote.status_code == 409
    assert tampered_promote.json()["error"]["code"] == "INPUT_INTEGRITY_ERROR"


def test_brief_summary_citations_validate_artifact_comments(client, team, monkeypatch):
    """Medium #7: Valid [comment:ID] citations are kept with artifact_id; foreign/unknown ones are removed."""
    import markov.api.brief as brief_api

    artifact = team["checkpoint"]["artifacts"][0]
    local_comment = _add_comment(
        client, team["alice"]["headers"], artifact["id"], "Lease timeout needs proof.", line_start=2
    ).json()

    # Create a comment in a DIFFERENT exploration
    other_ws = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={"title": "Other workspace", "goal": "Separate."},
    ).json()
    other_cp = _publish(
        client,
        team["alice"]["headers"],
        other_ws["id"],
        "Other c1",
        [{"path": "other.md", "content": "Line one\n"}],
    )
    foreign_comment = _add_comment(
        client,
        team["alice"]["headers"],
        other_cp["artifacts"][0]["id"],
        "Foreign comment",
        line_start=1,
    ).json()

    fake_id = "f" * 32

    async def fake_summary(_settings, _brief):
        return {
            "summary": (
                f"Open comment [comment:{local_comment['id']}] highlights lease proof; "
                f"foreign [comment:{foreign_comment['id']}] and missing [comment:{fake_id}] must drop."
            )
        }

    monkeypatch.setattr(brief_api, "summarize_brief", fake_summary)
    resp = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/brief/summary",
        headers=team["alice"]["headers"],
        json={},
    )
    assert resp.status_code == 200, resp.text
    summary = resp.json()
    assert f"[comment:{local_comment['id']}]" in summary["text"]
    assert foreign_comment["id"] not in summary["text"]
    assert fake_id not in summary["text"]
    assert "[citation removed]" in summary["text"]

    kept = {c["ref"]: c for c in summary["citations"]}
    assert f"comment:{local_comment['id']}" in kept
    assert kept[f"comment:{local_comment['id']}"]["kind"] == "comment"
    assert kept[f"comment:{local_comment['id']}"]["artifact_id"] == artifact["id"]
    assert "proposal.md (L2)" in kept[f"comment:{local_comment['id']}"]["label"]

    rejected = {c["ref"]: c["reason"] for c in summary["rejected_citations"]}
    assert rejected[f"comment:{foreign_comment['id']}"] == "not_in_exploration"
    assert rejected[f"comment:{fake_id}"] == "not_in_exploration"


def test_server_side_status_filtering_and_pagination_with_many_resolved_comments(
    client, team, http_server, monkeypatch, tmp_path
):
    """Medium #8: 60+ resolved comments never hide a newer open comment; offset/limit paginate cleanly."""
    artifact_id = team["checkpoint"]["artifacts"][0]["id"]
    resolved_ids = []
    for index in range(60):
        created = _add_comment(
            client, team["alice"]["headers"], artifact_id, f"Resolved note {index}"
        ).json()
        client.post(
            f"/v1/artifact-comments/{created['id']}/resolve",
            headers=team["alice"]["headers"],
        ).raise_for_status()
        resolved_ids.append(created["id"])

    newest_open = _add_comment(
        client, team["bob"]["headers"], artifact_id, "Newest open comment after 60 resolved"
    ).json()

    # Default page (limit=50, no status filter) returns first 50 resolved; server-side ?status=open
    # returns the newest open comment immediately on page 1!
    open_page = client.get(
        f"/v1/artifacts/{artifact_id}/comments?status=open&limit=50&offset=0",
        headers=team["alice"]["headers"],
    ).json()
    assert [c["id"] for c in open_page] == [newest_open["id"]]

    # Resolved pagination: page 1 has 50, page 2 has remaining 10.
    page1 = client.get(
        f"/v1/artifacts/{artifact_id}/comments?status=resolved&limit=50&offset=0",
        headers=team["alice"]["headers"],
    ).json()
    page2 = client.get(
        f"/v1/artifacts/{artifact_id}/comments?status=resolved&limit=50&offset=50",
        headers=team["alice"]["headers"],
    ).json()
    assert len(page1) == 50
    assert len(page2) == 10
    assert [c["id"] for c in page1 + page2] == resolved_ids

    # CLI --status, --limit, --offset flags match!
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli-page"))
    cli_runner = CliRunner()
    cli_open = cli_runner.invoke(
        cli, ["comment", "list", artifact_id, "--status", "open", "--limit", "50", "--offset", "0"]
    )
    assert cli_open.exit_code == 0, cli_open.output
    assert [c["id"] for c in json.loads(cli_open.output)] == [newest_open["id"]]
    cli_p2 = cli_runner.invoke(
        cli,
        ["comment", "list", artifact_id, "--status", "resolved", "--limit", "10", "--offset", "50"],
    )
    assert cli_p2.exit_code == 0, cli_p2.output
    assert [c["id"] for c in json.loads(cli_p2.output)] == resolved_ids[50:]


def test_strict_int_line_numbers_js_consistent_line_splitting_and_required_idempotency_key(
    client, team
):
    """Low #10 & #11: Reject boolean line numbers, split only CR/LF/CRLF, require Idempotency-Key."""
    cp = _publish(
        client,
        team["alice"]["headers"],
        team["workspace"]["id"],
        "Control char line split fixture",
        [
            {
                "path": "formfeed.txt",
                "kind": "document",
                "content": "before\x0cafter\u2028same line\nsecond line\n",
            }
        ],
    )
    artifact_id = cp["artifacts"][0]["id"]

    # Missing Idempotency-Key header -> 422
    no_key = client.post(
        f"/v1/artifacts/{artifact_id}/comments",
        headers=team["alice"]["headers"],
        json={"body": "Missing key"},
    )
    assert no_key.status_code == 422

    # Boolean line_start / line_end rejected by StrictInt -> 422 (NOT coerced to 1/0!)
    for bool_payload in (
        {"body": "bool start", "line_start": True},
        {"body": "bool end", "line_start": 1, "line_end": False},
    ):
        resp = client.post(
            f"/v1/artifacts/{artifact_id}/comments",
            headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
            json=bool_payload,
        )
        assert resp.status_code == 422, (bool_payload, resp.text)

    # \x0c and \u2028 do NOT split lines (strictly 2 lines matching browser JS!)
    line2 = _add_comment(
        client, team["alice"]["headers"], artifact_id, "Check line 2", line_start=2
    )
    assert line2.status_code == 201, line2.text
    assert line2.json()["quote"] == "second line"

    line3 = _add_comment(
        client, team["alice"]["headers"], artifact_id, "Line 3 does not exist", line_start=3
    )
    assert line3.status_code == 422
    assert line3.json()["error"]["code"] == "INVALID_LINE_RANGE"


def test_clarification_continuation_propagates_client_source_and_refuses_mcp(
    client, team, database
):
    """High #1 re-review: /requests/{id}/resolve propagates client_source and refuses MCP on comment continuations."""
    from markov.models import Message

    artifact = team["checkpoint"]["artifacts"][0]
    comment = _add_comment(
        client, team["alice"]["headers"], artifact["id"], "Clarify fencing scope", line_start=2
    ).json()

    promoted = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Audit fencing scope",
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    ).json()
    t1 = promoted["task"]

    runner = enroll(client, team)
    work = claim(client, runner)
    assert work["task"]["id"] == t1["id"]

    # Agent asks Alice a clarification question during T1, then finishes T1.
    asked = client.post(
        f"/v1/tasks/{t1['id']}/attempts/{work['attempt']['id']}/messages",
        headers=runner["headers"],
        json={
            "epoch": work["attempt"]["epoch"],
            "body": "Should reconciliation apply to read-only tasks too?",
            "to": {"kind": "human", "id": team["alice"]["user"]["id"]},
            "kind": "clarification",
        },
    )
    assert asked.status_code == 201, asked.text
    clarification_id = asked.json()["request"]["id"]
    client.post(
        f"/v1/tasks/{t1['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    ).raise_for_status()

    # Answering via MCP with continue_agent=True is refused (403) and creates ZERO continuation task!
    mcp_answer = client.post(
        f"/v1/requests/{clarification_id}/resolve",
        headers={**team["alice"]["headers"], "X-Markov-Client": "mcp"},
        json={
            "response": "Yes, apply to all tasks.",
            "outcome": "answered",
            "continue_agent": True,
        },
    )
    assert mcp_answer.status_code == 403, mcp_answer.text
    with database.session() as db:
        assert len(list(db.scalars(select(Task)))) == 1

    # Answering via CLI succeeds and attributes the continuation message to "cli" (not false "web")!
    cli_answer = client.post(
        f"/v1/requests/{clarification_id}/resolve",
        headers={**team["alice"]["headers"], "X-Markov-Client": "CLI"},
        json={
            "response": "Yes, apply to all tasks.",
            "outcome": "answered",
            "continue_agent": True,
        },
    )
    assert cli_answer.status_code == 200, cli_answer.text

    with database.session() as db:
        tasks = list(db.scalars(select(Task).order_by(Task.created_at, Task.id)))
        assert len(tasks) == 2
        t2 = tasks[1]
        assert t2.manifest["source_comment"]["id"] == comment["id"]
        cont_msg = db.scalar(select(Message).where(Message.task_id == t2.id))
        assert cont_msg is not None
        assert cont_msg.provenance.get("client") == "cli"


def test_clarification_continuation_on_result_comment_promoted_task_preserves_source_comment(
    client, team, database
):
    """High #6 re-review: Continuation after clarification on a task-result-comment task succeeds."""
    # T0 produces a result artifact A0.
    t0 = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/requests",
        headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Initial proposal audit",
            "body": "Produce initial findings.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    ).json()["task"]
    runner = enroll(client, team)
    w0 = claim(client, runner)
    client.post(
        f"/v1/tasks/{t0['id']}/attempts/{w0['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(w0),
    ).raise_for_status()
    t0_detail = client.get(f"/v1/tasks/{t0['id']}", headers=team["alice"]["headers"]).json()
    result_artifact = t0_detail["artifacts"][0]

    # Comment C on A0, then promote C -> T1 (source_task_id=T0, source_comment=C).
    comment = _add_comment(
        client,
        team["alice"]["headers"],
        result_artifact["id"],
        "Verify finding line 1",
        line_start=1,
    ).json()
    t1 = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Follow up on T0 finding",
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    ).json()["task"]
    assert t1["manifest"]["source_task_id"] == t0["id"]
    assert t1["manifest"]["source_comment"]["id"] == comment["id"]

    # T1 asks Alice a clarification question and completes.
    w1 = claim(client, runner)
    assert w1["task"]["id"] == t1["id"]
    asked = client.post(
        f"/v1/tasks/{t1['id']}/attempts/{w1['attempt']['id']}/messages",
        headers=runner["headers"],
        json={
            "epoch": w1["attempt"]["epoch"],
            "body": "Confirm timeout budget?",
            "to": {"kind": "human", "id": team["alice"]["user"]["id"]},
            "kind": "clarification",
        },
    )
    assert asked.status_code == 201, asked.text
    clarification_id = asked.json()["request"]["id"]
    client.post(
        f"/v1/tasks/{t1['id']}/attempts/{w1['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(w1),
    ).raise_for_status()

    # Alice answers -> continuation T2 keeps source_task_id=T1 AND preserves source_comment=C!
    answered = client.post(
        f"/v1/requests/{clarification_id}/resolve",
        headers=team["alice"]["headers"],
        json={"response": "30 seconds.", "outcome": "answered", "continue_agent": True},
    )
    assert answered.status_code == 200, answered.text

    # Runner claims T2 cleanly (proving context_package & verify_frozen_source_comment pass!)
    w2 = claim(client, runner)
    assert w2 is not None
    assert w2["context"]["manifest"]["source_task_id"] == t1["id"]
    assert w2["context"]["manifest"]["source_comment"]["id"] == comment["id"]


def test_split_artifact_lines_preserves_blank_trailing_line(client, team):
    """Low #10 re-review: split_artifact_lines strips at most ONE trailing newline (matching JS)."""
    from markov.snapshots import split_artifact_lines

    assert split_artifact_lines("") == []
    assert split_artifact_lines("\n") == [""]
    assert split_artifact_lines("a\n") == ["a"]
    assert split_artifact_lines("a\n\n") == ["a", ""]
    assert split_artifact_lines("a\r\n\r\n") == ["a", ""]

    cp = _publish(
        client,
        team["alice"]["headers"],
        team["workspace"]["id"],
        "Trailing blank line fixture",
        [{"path": "blank.txt", "kind": "document", "content": "a\n\n"}],
    )
    artifact_id = cp["artifacts"][0]["id"]

    # Line 2 (the blank line before the single trailing newline) is valid!
    ok = _add_comment(
        client, team["alice"]["headers"], artifact_id, "Trailing blank line comment", line_start=2
    )
    assert ok.status_code == 201, ok.text
    assert ok.json()["line_start"] == 2
    assert ok.json()["line_end"] == 2

    # Line 3 exceeds the 2-line file -> 422 INVALID_LINE_RANGE.
    past = _add_comment(client, team["alice"]["headers"], artifact_id, "Past EOF", line_start=3)
    assert past.status_code == 422
    assert past.json()["error"]["code"] == "INVALID_LINE_RANGE"
