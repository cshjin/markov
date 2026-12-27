"""Tests for Issue #93: section-level proposed edits with diff-first checkpoint draft review."""

import asyncio
import json
import uuid
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from conftest import register
from typer.testing import CliRunner

from markov.cli import app as cli_app
from markov.config import Settings
from markov.models import Task
from markov.providers import analyze, prompt_context
from markov.schemas import ResultPayload
from markov.section_edits import PROPOSED_EDIT_CONTRACT, apply_line_replacement
from markov.security import canonical_hash
from markov.worker import HostedWorker


def _publish_checkpoint(
    client,
    workspace_id: str,
    headers: dict[str, str],
    *,
    title: str,
    summary: str,
    files: list[dict[str, Any]],
    deleted_paths: list[str] | None = None,
) -> dict[str, Any]:
    draft_resp = client.post(
        f"/v1/workspaces/{workspace_id}/checkpoint-drafts",
        headers=headers,
        json={
            "title": title,
            "summary": summary,
            "files": files,
            "deleted_paths": deleted_paths or [],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    draft = draft_resp.json()["draft"]
    pub_resp = client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=headers,
        json={"manifest_sha256": draft["manifest_sha256"], "acknowledge_warnings": True},
    )
    assert pub_resp.status_code == 200, pub_resp.text
    return pub_resp.json()


def _create_hosted_agent(
    client,
    project_id: str,
    headers: dict[str, str],
    *,
    name: str = "Hosted writer",
    handle: str = "hosted-writer",
) -> dict[str, Any]:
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


def _enroll_connector_runner(
    client, agent_id: str, headers: dict[str, str], name: str = "Connector runner"
) -> tuple[str, dict[str, str]]:
    token = client.post(f"/v1/agents/{agent_id}/enrollments", headers=headers).json()[
        "enrollment_token"
    ]
    enrolled = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": token,
            "name": name,
            "platform": "Linux",
            "adapter": "openai",
        },
    )
    assert enrolled.status_code == 201, enrolled.text
    data = enrolled.json()
    return data["runner"]["id"], {
        "Authorization": f"Bearer {data['token']}",
        "X-Markov-Client": "runner",
    }


def _run_hosted_once(database, config: Settings) -> int:
    worker = HostedWorker(database, config)
    claimed = worker.tick()

    async def _run() -> None:
        for job in claimed:
            await worker.run_claimed(*job)

    asyncio.run(_run())
    return len(claimed)


def test_apply_line_replacement_preserves_newlines_and_edges():
    # LF with trailing newline
    assert apply_line_replacement("a\nb\nc\n", 2, 2, "B") == "a\nB\nc\n"
    assert apply_line_replacement("a\nb\nc\n", 2, 3, "X\nY\n") == "a\nX\nY\n"
    # LF without trailing newline
    assert apply_line_replacement("a\nb\nc", 2, 2, "B") == "a\nB\nc"
    assert apply_line_replacement("a\nb\nc", 3, 3, "C\n") == "a\nb\nC"
    # CRLF preserved
    assert apply_line_replacement("a\r\nb\r\nc\r\n", 2, 2, "X\nY") == "a\r\nX\r\nY\r\nc\r\n"
    # Deletion and single empty line replacement
    assert apply_line_replacement("a\nb\nc\n", 2, 2, "") == "a\nc\n"
    assert apply_line_replacement("a\nb\n", 1, 2, "") == ""
    assert apply_line_replacement("a\nb\nc\n", 2, 2, "\n") == "a\n\nc\n"
    assert apply_line_replacement("a\nb\nc\n", 2, 2, "X\n\n") == "a\nX\n\nc\n"


def test_section_target_validation_freezing_and_redaction(client, team, database):
    ws_id = team["workspace"]["id"]
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    agent_id = team["agent"]["id"]

    # Publish c2 containing a secret straddling lines and a long line to test redaction & truncation
    long_line = "detail " * 400
    secret_content = (
        "# Recovery spec\n"
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEAsecretlineone\n"
        "MIIEowIBAAKCAQEAsecretlinetwo\n"
        "-----END RSA PRIVATE KEY-----\n"
        f"{long_line}\n"
        "Tail invariant.\n"
    )
    c1 = team["checkpoint"]
    c1_artifact = c1["artifacts"][0]
    c2 = _publish_checkpoint(
        client,
        ws_id,
        alice,
        title="Second checkpoint",
        summary="Includes recovery spec.",
        files=[{"path": "spec.md", "content": secret_content}],
    )
    c2_artifact = c2["artifacts"][0]

    # 1. Boolean line_start / line_end rejected by StrictInt (422)
    for bad_range in (
        {"artifact_id": c2_artifact["id"], "line_start": True, "line_end": 2},
        {"artifact_id": c2_artifact["id"], "line_start": 1, "line_end": False},
        {"artifact_id": c2_artifact["id"], "line_start": 0, "line_end": 2},
        {"artifact_id": c2_artifact["id"], "line_start": 3, "line_end": 2},
    ):
        resp = client.post(
            f"/v1/workspaces/{ws_id}/requests",
            headers={**bob, "Idempotency-Key": str(uuid.uuid4())},
            json={
                "title": "Bad section target",
                "body": "Test validation.",
                "checkpoint_id": c2["id"],
                "target_kind": "agent",
                "target_id": agent_id,
                "kind": "analysis",
                "section_target": bad_range,
            },
        )
        assert resp.status_code == 422, (bad_range, resp.text)

    # 2. Out-of-range line_end -> 422 INVALID_LINE_RANGE
    oob = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Out of range",
            "body": "Test line bounds.",
            "checkpoint_id": c2["id"],
            "target_kind": "agent",
            "target_id": agent_id,
            "kind": "analysis",
            "section_target": {"artifact_id": c2_artifact["id"], "line_start": 1, "line_end": 99},
        },
    )
    assert oob.status_code == 422
    assert oob.json()["error"]["code"] == "INVALID_LINE_RANGE"

    # 3. Artifact from wrong checkpoint in same exploration -> 422 INVALID_SECTION_TARGET
    wrong_cp = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Wrong checkpoint artifact",
            "body": "Artifact belongs to c1 while request targets c2.",
            "checkpoint_id": c2["id"],
            "target_kind": "agent",
            "target_id": agent_id,
            "kind": "analysis",
            "section_target": {"artifact_id": c1_artifact["id"], "line_start": 1, "line_end": 2},
        },
    )
    assert wrong_cp.status_code == 422
    assert wrong_cp.json()["error"]["code"] == "INVALID_SECTION_TARGET"

    # 4. Artifact from another exploration -> 404 (never leak existence)
    other_ws = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=alice,
        json={"title": "Other space", "goal": "Separate scope."},
    ).json()
    other_cp = _publish_checkpoint(
        client,
        other_ws["id"],
        alice,
        title="Other c1",
        summary="Other file.",
        files=[{"path": "other.md", "content": "one\ntwo\n"}],
    )
    foreign = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Cross-exploration artifact",
            "body": "Must return 404.",
            "checkpoint_id": c2["id"],
            "target_kind": "agent",
            "target_id": agent_id,
            "kind": "analysis",
            "section_target": {
                "artifact_id": other_cp["artifacts"][0]["id"],
                "line_start": 1,
                "line_end": 1,
            },
        },
    )
    assert foreign.status_code == 404

    # 5. Human request with section_target -> 422 INVALID_REQUEST
    human_req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Human section target",
            "body": "Invalid target kind.",
            "checkpoint_id": c2["id"],
            "target_kind": "human",
            "target_id": team["alice"]["user"]["id"],
            "kind": "review",
            "section_target": {"artifact_id": c2_artifact["id"], "line_start": 1, "line_end": 2},
        },
    )
    assert human_req.status_code == 422
    assert human_req.json()["error"]["code"] == "INVALID_REQUEST"

    # 6. Valid section_target freezes redacted & bounded excerpt in manifest and prompt_context
    valid = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Tighten recovery spec",
            "body": "Propose a cleaner version of the recovery spec.",
            "checkpoint_id": c2["id"],
            "target_kind": "agent",
            "target_id": agent_id,
            "kind": "analysis",
            "section_target": {
                "artifact_id": c2_artifact["id"],
                "line_start": 3,
                "line_end": 6,
                "heading": "  Recovery   section  ",
            },
        },
    )
    assert valid.status_code == 201, valid.text
    task = valid.json()["task"]
    frozen = task["manifest"]["section_target"]
    assert task["section_target"] == frozen
    assert frozen["artifact_id"] == c2_artifact["id"]
    assert frozen["path"] == "spec.md"
    assert frozen["sha256"] == c2_artifact["sha256"]
    assert frozen["line_start"] == 3
    assert frozen["line_end"] == 6
    assert frozen["heading"] == "Recovery section"
    assert len(frozen["base_excerpt"]) <= 2000
    assert "secretlineone" not in frozen["base_excerpt"]
    assert "secretlinetwo" not in frozen["base_excerpt"]
    assert "[REDACTED CREDENTIAL]" in frozen["base_excerpt"]

    # Claim via runner and verify prompt_context delivers section_target + proposed_edit_contract
    runner_id, runner_headers = _enroll_connector_runner(client, agent_id, alice)
    claimed = client.post(f"/v1/runners/{runner_id}/claim", headers=runner_headers)
    assert claimed.status_code == 200
    pkg = claimed.json()["context"]
    assert pkg["manifest"]["section_target"] == frozen
    ctx = prompt_context(pkg, "SYS", None)
    assert ctx["section_target"] == frozen
    assert ctx["proposed_edit_contract"] == PROPOSED_EDIT_CONTRACT
    # Critique/disposition stages see section_target for context, without proposed_edit_contract
    review_ctx = prompt_context(pkg, "SYS", {"mode": "review", "role": "challenger"})
    assert review_ctx["section_target"] == frozen
    assert "proposed_edit_contract" not in review_ctx

    # 7. Requests without section_target omit the key from manifest completely
    plain = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Plain analysis",
            "body": "No section target.",
            "checkpoint_id": c2["id"],
            "target_kind": "agent",
            "target_id": agent_id,
            "kind": "analysis",
        },
    )
    assert plain.status_code == 201
    assert "section_target" not in plain.json()["task"]["manifest"]


def test_mock_hosted_task_returns_proposed_edit_without_auto_publish_and_preserves_result_hash(
    client, team, database, config
):
    # ResultPayload without proposed_edit preserves exact published() dict shape & hash
    plain_result = ResultPayload(summary="Plain summary", citations=["proposal.md"], unknowns=[])
    published = plain_result.published()
    assert "proposed_edit" not in published
    assert canonical_hash(published) == canonical_hash(
        {
            "summary": "Plain summary",
            "citations": ["proposal.md"],
            "unknowns": [],
            "evidence": {},
        }
    )

    ws_id = team["workspace"]["id"]
    alice = team["alice"]["headers"]
    hosted_lead = _create_hosted_agent(client, team["project"]["id"], alice, handle="lead-hosted")
    hosted_peer = _create_hosted_agent(
        client, team["project"]["id"], alice, name="Hosted challenger", handle="peer-hosted"
    )
    artifact = team["checkpoint"]["artifacts"][0]

    # Solo section-targeted hosted task
    solo_resp = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Refine proposal line 2",
            "body": "Clarify that lease expiry always requires human reconciliation.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": hosted_lead["id"],
            "kind": "analysis",
            "section_target": {
                "artifact_id": artifact["id"],
                "line_start": 2,
                "line_end": 2,
                "heading": "Reconciliation rule",
            },
        },
    )
    assert solo_resp.status_code == 201, solo_resp.text
    solo_task_id = solo_resp.json()["task"]["id"]
    assert _run_hosted_once(database, config) == 1

    detail = client.get(f"/v1/tasks/{solo_task_id}", headers=alice).json()
    assert detail["status"] == "succeeded"
    assert detail["result"]["trust"] == "synthetic"
    assert detail["result"]["validation_status"] == "not_run"
    edit = detail["result"]["proposed_edit"]
    assert edit is not None
    assert edit["path"] == "proposal.md"
    assert edit["base_sha256"] == artifact["sha256"]
    assert edit["line_start"] == 2
    assert edit["line_end"] == 2
    assert "Reconciliation rule" in edit["replacement"]

    # NEVER auto-publishes a checkpoint!
    ws_state = client.get(f"/v1/workspaces/{ws_id}", headers=alice).json()
    assert ws_state["workspace"]["checkpoint_seq"] == 1
    assert len(ws_state["checkpoints"]) == 1

    # Hosted peer review with section_target keeps both objection ledger and proposed_edit
    peer_resp = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Peer-reviewed section edit",
            "body": "Propose and critique an edit to proposal.md.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": hosted_lead["id"],
            "peer_agent_id": hosted_peer["id"],
            "kind": "analysis",
            "section_target": {
                "artifact_id": artifact["id"],
                "line_start": 1,
                "line_end": 2,
            },
        },
    )
    assert peer_resp.status_code == 201, peer_resp.text
    peer_task_id = peer_resp.json()["task"]["id"]
    assert _run_hosted_once(database, config) == 1
    peer_detail = client.get(f"/v1/tasks/{peer_task_id}", headers=alice).json()
    assert peer_detail["status"] == "succeeded"
    assert peer_detail["result"]["ledger"]["objections"]
    assert peer_detail["result"]["proposed_edit"]["path"] == "proposal.md"


def test_real_model_malformed_proposed_edit_dropped_and_runner_invalid_rejected(
    client, team, database, tmp_path
):
    ws_id = team["workspace"]["id"]
    alice = team["alice"]["headers"]
    artifact = team["checkpoint"]["artifacts"][0]
    agent_id = team["agent"]["id"]

    # Build a real-provider Settings object for providers.analyze() tests
    real_settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'unused.db'}",
        data_dir=tmp_path,
        model_provider="openai",
        model_base_url="http://127.0.0.1:19999/v1",
        model_name="test-model",
        model_api_key="test-key",
    )

    req_resp = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Section edit check",
            "body": "Edit proposal.md lines 1-2.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": agent_id,
            "kind": "analysis",
            "section_target": {
                "artifact_id": artifact["id"],
                "line_start": 1,
                "line_end": 2,
            },
        },
    )
    assert req_resp.status_code == 201
    runner_id, runner_headers = _enroll_connector_runner(client, agent_id, alice)
    claim = client.post(f"/v1/runners/{runner_id}/claim", headers=runner_headers).json()
    task_id = claim["task"]["id"]
    attempt_id = claim["attempt"]["id"]
    epoch = claim["attempt"]["epoch"]
    manifest_sha = claim["context"]["manifest_sha256"]
    package = claim["context"]

    def _fake_response(content_obj: dict[str, Any]) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "resp-1",
                "model": "test-model",
                "choices": [
                    {
                        "message": {"content": json.dumps(content_obj)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            },
        )

    # 1. Real model returns malformed proposed_edit (bool line_start) -> dropped visibly with unknowns note
    bad_cases = [
        (
            {
                "path": "proposal.md",
                "base_sha256": artifact["sha256"],
                "line_start": True,
                "line_end": 2,
                "replacement": "bad",
                "rationale": "bad bool",
            },
            "malformed proposed_edit",
        ),
        (
            {
                "path": "proposal.md",
                "base_sha256": "0" * 64,
                "line_start": 1,
                "line_end": 2,
                "replacement": "wrong sha",
                "rationale": "stale hash",
            },
            "did not match the frozen section target",
        ),
        (
            {
                "path": "proposal.md",
                "base_sha256": artifact["sha256"],
                "line_start": 1,
                "line_end": 99,
                "replacement": "too many lines",
                "rationale": "oob",
            },
            "out-of-range lines",
        ),
    ]
    for raw_edit, expected_note in bad_cases:
        fake = _fake_response(
            {
                "summary": "Analysis summary.",
                "citations": ["proposal.md"],
                "unknowns": [],
                "proposed_edit": raw_edit,
            }
        )
        with patch("markov.providers.httpx.AsyncClient.post", new=AsyncMock(return_value=fake)):
            reply = asyncio.run(analyze(real_settings, package))
        assert reply.result.proposed_edit is None
        assert any(expected_note in note for note in reply.result.unknowns), reply.result.unknowns

    # 2. Real model returns valid proposed_edit -> retained cleanly
    valid_fake = _fake_response(
        {
            "summary": "Valid analysis.",
            "citations": ["proposal.md"],
            "unknowns": [],
            "proposed_edit": {
                "path": "proposal.md",
                "base_sha256": artifact["sha256"],
                "line_start": 2,
                "line_end": 2,
                "replacement": "A lost lease always requires human reconciliation.",
                "rationale": "Make human ownership explicit.",
            },
        }
    )
    with patch("markov.providers.httpx.AsyncClient.post", new=AsyncMock(return_value=valid_fake)):
        good_reply = asyncio.run(analyze(real_settings, package))
    assert good_reply.result.proposed_edit is not None
    assert good_reply.result.proposed_edit.line_start == 2

    # 3. Direct runner submission rejects invalid proposed_edit with 422 INVALID_PROPOSED_EDIT
    result_url = f"/v1/tasks/{task_id}/attempts/{attempt_id}/result"
    for invalid_edit in (
        {
            "path": "proposal.md",
            "base_sha256": "a" * 64,
            "line_start": 1,
            "line_end": 2,
            "replacement": "wrong hash",
            "rationale": "bad",
        },
        {
            "path": "other.md",
            "base_sha256": artifact["sha256"],
            "line_start": 1,
            "line_end": 2,
            "replacement": "wrong path",
            "rationale": "bad",
        },
        {
            "path": "proposal.md",
            "base_sha256": artifact["sha256"],
            "line_start": 1,
            "line_end": 50,
            "replacement": "oob lines",
            "rationale": "bad",
        },
    ):
        bad_sub = client.post(
            result_url,
            headers=runner_headers,
            json={
                "epoch": epoch,
                "input_manifest_sha256": manifest_sha,
                "result": {
                    "summary": "Runner result",
                    "citations": ["proposal.md"],
                    "unknowns": [],
                    "evidence": {"provider": "openai", "model": "test-model"},
                    "proposed_edit": invalid_edit,
                },
            },
        )
        assert bad_sub.status_code == 422, bad_sub.text
        assert bad_sub.json()["error"]["code"] == "INVALID_PROPOSED_EDIT"

    # 4. Direct runner submission with secrets in replacement & rationale redacts BEFORE storing
    secret_token = "sk-" + "A" * 40
    runner_payload = {
        "epoch": epoch,
        "input_manifest_sha256": manifest_sha,
        "result": {
            "summary": "Runner result with redacted edit.",
            "citations": ["proposal.md"],
            "unknowns": [],
            "evidence": {"provider": "openai", "model": "test-model"},
            "proposed_edit": {
                "path": "proposal.md",
                "base_sha256": artifact["sha256"],
                "line_start": 2,
                "line_end": 2,
                "replacement": f"Reconcile carefully (never expose {secret_token}).",
                "rationale": f"Found leaked token {secret_token} in note.",
            },
        },
    }
    ok_sub = client.post(result_url, headers=runner_headers, json=runner_payload)
    assert ok_sub.status_code == 200, ok_sub.text
    # Idempotent retry returns 200 cleanly
    retry_sub = client.post(result_url, headers=runner_headers, json=runner_payload)
    assert retry_sub.status_code == 200

    stored = client.get(f"/v1/tasks/{task_id}", headers=alice).json()
    stored_edit = stored["result"]["proposed_edit"]
    assert secret_token not in stored_edit["replacement"]
    assert secret_token not in stored_edit["rationale"]
    assert "[REDACTED CREDENTIAL]" in stored_edit["replacement"]
    assert "[REDACTED CREDENTIAL]" in stored_edit["rationale"]
    assert stored["result"]["trust"] == "self_reported"


def test_preview_draft_publish_preserves_multifile_checkpoint_and_rejects_stale_base(
    client, team, database, config
):
    ws_id = team["workspace"]["id"]
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    hosted = _create_hosted_agent(client, team["project"]["id"], alice, handle="section-editor")

    # Publish c2 with three files so we verify untouched files stay byte-identical
    doc_v2 = "# Architecture\nLine two old.\nLine three old.\nLine four stays.\n"
    code_v2 = "def check_lease(now: float, exp: float) -> bool:\n    return now < exp\n"
    notes_v2 = "Keep this note verbatim."
    c2 = _publish_checkpoint(
        client,
        ws_id,
        alice,
        title="Multi-file baseline",
        summary="Three files in c2.",
        files=[
            {"path": "design.md", "content": doc_v2, "kind": "document"},
            {"path": "src/lease.py", "content": code_v2, "kind": "code", "mode": "100755"},
            {"path": "notes.txt", "content": notes_v2, "kind": "document"},
        ],
    )
    design_art = next(a for a in c2["artifacts"] if a["path"] == "design.md")

    # Ask hosted agent to propose an edit to design.md lines 2-3
    req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**bob, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Clarify design lines 2-3",
            "body": "State that reconciliation never auto-reruns uncertain work.",
            "checkpoint_id": c2["id"],
            "target_kind": "agent",
            "target_id": hosted["id"],
            "kind": "analysis",
            "section_target": {
                "artifact_id": design_art["id"],
                "line_start": 2,
                "line_end": 3,
                "heading": "Reconciliation",
            },
        },
    )
    assert req.status_code == 201, req.text
    task_id = req.json()["task"]["id"]
    assert _run_hosted_once(database, config) == 1

    # Publish c3 changing ONLY notes.txt (design.md hash unchanged!) -> preview-draft must still succeed against c3!
    notes_v3 = "Updated note in c3 while design.md stayed unchanged."
    c3 = _publish_checkpoint(
        client,
        ws_id,
        alice,
        title="Update notes only",
        summary="Only notes.txt changed.",
        files=[
            {"path": "design.md", "content": doc_v2, "kind": "document"},
            {"path": "src/lease.py", "content": code_v2, "kind": "code", "mode": "100755"},
            {"path": "notes.txt", "content": notes_v3, "kind": "document"},
        ],
    )

    # Bob previews a draft from the proposed edit
    preview_resp = client.post(
        f"/v1/tasks/{task_id}/proposed-edit/preview-draft",
        headers=bob,
        json={"title": "Adopt section edit on design.md"},
    )
    assert preview_resp.status_code == 201, preview_resp.text
    preview = preview_resp.json()
    draft = preview["draft"]
    diff = preview["diff"]
    assert diff["path"] == "design.md"
    assert diff["base_sha256"] == design_art["sha256"]
    assert diff["before"] == doc_v2
    assert diff["after"] != doc_v2
    assert diff["after"].startswith("# Architecture\n")
    assert diff["after"].endswith("\nLine four stays.\n")
    assert draft["base_sequence"] == c3["sequence"]
    assert draft["snapshot"]["source_task_id"] == task_id
    assert draft["snapshot"]["base_checkpoint_id"] == c3["id"]

    # Draft is strictly author-only: Alice cannot read or publish Bob's draft
    assert client.get(f"/v1/checkpoint-drafts/{draft['id']}", headers=alice).status_code == 404
    assert (
        client.post(
            f"/v1/checkpoint-drafts/{draft['id']}/publish",
            headers=alice,
            json={"manifest_sha256": draft["manifest_sha256"]},
        ).status_code
        == 404
    )

    # Bob explicitly publishes the draft via the existing two-phase endpoint -> immutable c4
    pub_resp = client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=bob,
        json={"manifest_sha256": draft["manifest_sha256"]},
    )
    assert pub_resp.status_code == 200, pub_resp.text
    c4 = pub_resp.json()
    assert c4["sequence"] == c3["sequence"] + 1
    assert c4["parent_id"] == c3["id"]
    assert c4["manifest"]["source_task_id"] == task_id
    assert c4["title"] == "Adopt section edit on design.md"

    # Verify design.md changed ONLY lines 2-3 while src/lease.py (mode 100755) and c3's notes.txt are preserved!
    c4_by_path = {
        a["path"]: client.get(f"/v1/artifacts/{a['id']}", headers=bob).json()
        for a in c4["artifacts"]
    }
    assert set(c4_by_path) == {"design.md", "src/lease.py", "notes.txt"}
    assert c4_by_path["design.md"]["content"] == diff["after"]
    assert c4_by_path["src/lease.py"]["content"] == code_v2
    assert c4_by_path["src/lease.py"]["mode"] == "100755"
    assert c4_by_path["notes.txt"]["content"] == notes_v3

    # Stale base artifact check: design.md changed in c4, so previewing the old c2 task edit again
    # MUST fail with 409 STALE_BASE_ARTIFACT and NEVER clobber newer human work!
    stale_resp = client.post(
        f"/v1/tasks/{task_id}/proposed-edit/preview-draft",
        headers=bob,
        json={},
    )
    assert stale_resp.status_code == 409, stale_resp.text
    assert stale_resp.json()["error"]["code"] == "STALE_BASE_ARTIFACT"

    # Also test deleted target file -> 409 STALE_BASE_ARTIFACT
    _publish_checkpoint(
        client,
        ws_id,
        alice,
        title="Delete design.md",
        summary="Removed design.md.",
        files=[{"path": "notes.txt", "content": notes_v3, "kind": "document"}],
        deleted_paths=["design.md"],
    )
    deleted_resp = client.post(
        f"/v1/tasks/{task_id}/proposed-edit/preview-draft",
        headers=bob,
        json={},
    )
    assert deleted_resp.status_code == 409, deleted_resp.text
    assert deleted_resp.json()["error"]["code"] == "STALE_BASE_ARTIFACT"


def test_preview_draft_authorization_and_state_guards(client, team, database, config):
    ws_id = team["workspace"]["id"]
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    outsider = register(client, "outsider")
    hosted = _create_hosted_agent(client, team["project"]["id"], alice, handle="auth-hosted")
    artifact = team["checkpoint"]["artifacts"][0]

    # 1. Queued task (not succeeded) -> 409
    queued_req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Queued section edit",
            "body": "Edit line 1.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": hosted["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": artifact["id"], "line_start": 1, "line_end": 1},
        },
    ).json()
    queued_id = queued_req["task"]["id"]
    assert (
        client.post(f"/v1/tasks/{queued_id}/proposed-edit/preview-draft", headers=alice).status_code
        == 409
    )

    # Execute the task so it succeeds with proposed_edit
    assert _run_hosted_once(database, config) == 1

    # 2. Succeeded task WITHOUT proposed_edit -> 422 NO_PROPOSED_EDIT
    plain_req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Plain analysis without edit",
            "body": "Just analyze.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": hosted["id"],
            "kind": "analysis",
        },
    ).json()
    plain_id = plain_req["task"]["id"]
    assert _run_hosted_once(database, config) == 1
    no_edit = client.post(f"/v1/tasks/{plain_id}/proposed-edit/preview-draft", headers=alice)
    assert no_edit.status_code == 422
    assert no_edit.json()["error"]["code"] == "NO_PROPOSED_EDIT"

    # 3. Unauthenticated -> 401 (clear session cookie left by register())
    client.cookies.clear()
    unauth = client.post(f"/v1/tasks/{queued_id}/proposed-edit/preview-draft")
    assert unauth.status_code == 401

    # 4. Runner credential -> 403
    _, runner_headers = _enroll_connector_runner(client, team["agent"]["id"], alice)
    runner_resp = client.post(
        f"/v1/tasks/{queued_id}/proposed-edit/preview-draft", headers=runner_headers
    )
    assert runner_resp.status_code == 403

    # 5. Outsider -> 404 (even with MCP header, outsider never learns task exists)
    assert (
        client.post(
            f"/v1/tasks/{queued_id}/proposed-edit/preview-draft", headers=outsider["headers"]
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/tasks/{queued_id}/proposed-edit/preview-draft",
            headers={**outsider["headers"], "X-Markov-Client": "mcp"},
        ).status_code
        == 404
    )

    # 6. Authorized human via MCP client -> 403
    mcp_resp = client.post(
        f"/v1/tasks/{queued_id}/proposed-edit/preview-draft",
        headers={**alice, "X-Markov-Client": "mcp"},
    )
    assert mcp_resp.status_code == 403

    # 7. Narrow restricted workspace audience removes Bob -> 404
    state = client.get(f"/v1/workspaces/{ws_id}", headers=alice).json()
    narrow = client.patch(
        f"/v1/workspaces/{ws_id}",
        headers={**alice, "If-Match": str(state["workspace"]["version"])},
        json={"visibility": "restricted", "member_ids": []},
    )
    assert narrow.status_code == 200
    assert (
        client.post(f"/v1/tasks/{queued_id}/proposed-edit/preview-draft", headers=bob).status_code
        == 404
    )

    # 8. Archived exploration -> 409
    archived = client.patch(
        f"/v1/workspaces/{ws_id}",
        headers={**alice, "If-Match": str(narrow.json()["version"])},
        json={"status": "archived"},
    )
    assert archived.status_code == 200
    arch_resp = client.post(f"/v1/tasks/{queued_id}/proposed-edit/preview-draft", headers=alice)
    assert arch_resp.status_code == 409


def test_preview_draft_respects_file_size_limit(client, team, database, config, monkeypatch):
    ws_id = team["workspace"]["id"]
    alice = team["alice"]["headers"]
    hosted = _create_hosted_agent(client, team["project"]["id"], alice, handle="size-hosted")
    artifact = team["checkpoint"]["artifacts"][0]

    req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Oversized edit test",
            "body": "Expand section.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": hosted["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": artifact["id"], "line_start": 1, "line_end": 2},
        },
    ).json()
    task_id = req["task"]["id"]
    assert _run_hosted_once(database, config) == 1

    # Lower max_file_bytes below the resulting file size to verify 413 FILE_TOO_LARGE
    monkeypatch.setattr(config, "max_file_bytes", 16)
    too_big = client.post(
        f"/v1/tasks/{task_id}/proposed-edit/preview-draft",
        headers=alice,
        json={},
    )
    assert too_big.status_code == 413, too_big.text
    assert too_big.json()["error"]["code"] == "FILE_TOO_LARGE"


def test_cli_section_ask_preview_edit_and_publish_draft(
    client, team, database, config, http_server, tmp_path, monkeypatch
):
    ws_id = team["workspace"]["id"]
    alice = team["alice"]
    _create_hosted_agent(client, team["project"]["id"], alice["headers"], handle="cli-editor")
    artifact = team["checkpoint"]["artifacts"][0]

    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", alice["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli-cfg"))
    runner = CliRunner()

    # 1. markov ask --section ARTIFACT:1-2 --section-heading "Proposal intro"
    ask_res = runner.invoke(
        cli_app,
        [
            "ask",
            "@cli-editor",
            "Tighten the proposal introduction.",
            "--workspace",
            ws_id,
            "--section",
            f"{artifact['id']}:1-2",
            "--section-heading",
            "Proposal intro",
        ],
    )
    assert ask_res.exit_code == 0, ask_res.output

    with database.session() as db:
        tasks = list(db.query(Task).filter(Task.workspace_id == ws_id).all())
    assert len(tasks) == 1
    task_id = tasks[0].id
    assert tasks[0].manifest["section_target"]["heading"] == "Proposal intro"
    assert _run_hosted_once(database, config) == 1

    # 2. markov task preview-edit <task_id> --json
    prev_res = runner.invoke(cli_app, ["task", "preview-edit", task_id, "--json"])
    assert prev_res.exit_code == 0, prev_res.output
    preview_data = json.loads(prev_res.output)
    draft_id = preview_data["draft"]["id"]
    manifest_sha = preview_data["draft"]["manifest_sha256"]

    # Also test human-readable output prints draft ID + manifest hash + publish hint
    prev_text = runner.invoke(cli_app, ["task", "preview-edit", task_id])
    assert prev_text.exit_code == 0, prev_text.output
    assert "Manifest SHA-256:" in prev_text.output
    assert "markov checkpoint publish --draft" in prev_text.output

    # 3. markov checkpoint publish --draft <draft_id> --sha256 <manifest_sha> --yes
    pub_res = runner.invoke(
        cli_app,
        [
            "checkpoint",
            "publish",
            "--draft",
            draft_id,
            "--sha256",
            manifest_sha,
            "--yes",
        ],
    )
    assert pub_res.exit_code == 0, pub_res.output
    ws_after = client.get(f"/v1/workspaces/{ws_id}", headers=alice["headers"]).json()
    assert ws_after["workspace"]["checkpoint_seq"] == 2

    # 4. markov request --kind analysis --section ...
    req_res = runner.invoke(
        cli_app,
        [
            "request",
            "Review line 1 on c2.",
            "--to",
            "@cli-editor",
            "--kind",
            "analysis",
            "--workspace",
            ws_id,
            "--section",
            f"{ws_after['checkpoints'][0]['artifacts'][0]['id']}:1-1",
        ],
    )
    assert req_res.exit_code == 0, req_res.output
    req_data = json.loads(req_res.output)
    assert req_data["task"]["manifest"]["section_target"]["line_start"] == 1
    assert req_data["task"]["manifest"]["section_target"]["line_end"] == 1


@pytest.mark.parametrize("bad_section", ["not-a-range", "abc:0-2", "abc:5-2", "abc:1-x"])
def test_cli_section_option_rejects_malformed_syntax(bad_section):
    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        ["ask", "@cli-editor", "Hello", "--workspace", "ws1", "--section", bad_section],
    )
    assert res.exit_code != 0
