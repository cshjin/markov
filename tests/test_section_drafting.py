"""Tests for Issue #93: section-level proposed edits with diff-first checkpoint draft review."""

import asyncio
import json
import uuid
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from conftest import register
from sqlalchemy import text
from typer.testing import CliRunner

from markov.acp import _parse_answer, render_acp_prompt
from markov.cli import app as cli_app
from markov.config import Settings
from markov.models import ArtifactVersion, Task
from markov.providers import analyze, prompt_context
from markov.runner import OutboundRunner
from markov.schemas import ResultPayload
from markov.section_edits import (
    PROPOSED_EDIT_CONTRACT,
    apply_line_replacement,
    mock_proposed_edit,
)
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
    # Exact span-preserving review vectors (H4): untouched prefix/suffix bytes stay verbatim
    assert apply_line_replacement("x\ny\r\nz\n", 3, 3, "z") == "x\ny\r\nz\n"
    assert apply_line_replacement("a\r\nb\nc\nd", 2, 2, "B") == "a\r\nB\nc\nd"
    # Deletions never swallow adjacent blank lines
    assert apply_line_replacement("a\n\nb", 3, 3, "") == "a\n\n"
    assert apply_line_replacement("\nb", 2, 2, "") == "\n"
    # Standard deletions and single empty line replacement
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
            "outside the frozen section target line range",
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

    # Without section_target, out-of-range lines against artifact line count are also dropped visibly
    pkg_no_target = {
        **package,
        "manifest": {k: v for k, v in package["manifest"].items() if k != "section_target"},
    }
    oob_fake = _fake_response(
        {
            "summary": "Analysis summary.",
            "citations": ["proposal.md"],
            "unknowns": [],
            "proposed_edit": {
                "path": "proposal.md",
                "base_sha256": artifact["sha256"],
                "line_start": 1,
                "line_end": 99,
                "replacement": "too many lines",
                "rationale": "oob",
            },
        }
    )
    with patch("markov.providers.httpx.AsyncClient.post", new=AsyncMock(return_value=oob_fake)):
        oob_reply = asyncio.run(analyze(real_settings, pkg_no_target))
    assert oob_reply.result.proposed_edit is None
    assert any("out-of-range lines" in note for note in oob_reply.result.unknowns)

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

    # Also test human-readable output prints unified diff, audience, draft ID, manifest hash, and publish hint
    prev_text = runner.invoke(cli_app, ["task", "preview-edit", task_id])
    assert prev_text.exit_code == 0, prev_text.output
    assert "audience:" in prev_text.output
    assert "--- a/proposal.md" in prev_text.output
    assert "+++ b/proposal.md" in prev_text.output
    assert "Manifest SHA-256:" in prev_text.output
    assert "markov checkpoint publish --draft" in prev_text.output

    # Conflicting --draft and --workspace refused (M6)
    conflict_cli = runner.invoke(
        cli_app,
        [
            "checkpoint",
            "publish",
            "--draft",
            draft_id,
            "--workspace",
            ws_id,
            "--sha256",
            manifest_sha,
            "--yes",
        ],
    )
    assert conflict_cli.exit_code != 0

    # --draft with --yes requires explicit --sha256 (M6)
    missing_sha_cli = runner.invoke(
        cli_app,
        ["checkpoint", "publish", "--draft", draft_id, "--yes"],
    )
    assert missing_sha_cli.exit_code != 0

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


def test_h3_pre_outbox_and_pre_peer_redaction_and_m5_reserved_unknowns_and_synthesis_guidance(
    client, team, database, config, http_server, tmp_path, monkeypatch
):
    ws_id = team["workspace"]["id"]
    alice = team["alice"]["headers"]
    artifact = team["checkpoint"]["artifacts"][0]
    secret_token = "sk-" + "Z" * 40

    # Part A: OutboundRunner outbox receives ALREADY-REDACTED proposed_edit (never raw secret)
    req_conn = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Connector redaction check",
            "body": "Edit proposal line 2.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": artifact["id"], "line_start": 1, "line_end": 2},
        },
    )
    assert req_conn.status_code == 201
    runner_id, runner_headers = _enroll_connector_runner(client, team["agent"]["id"], alice)
    runner_token = runner_headers["Authorization"].split(" ", 1)[1]
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "runner-cfg"))

    real_settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'unused2.db'}",
        data_dir=tmp_path,
        model_provider="openai",
        model_base_url="http://127.0.0.1:19999/v1",
        model_name="test-model",
        model_api_key="test-key",
    )
    secret_response = httpx.Response(
        200,
        json={
            "id": "resp-secret",
            "model": "test-model",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "summary": "Draft with leaked key.",
                                "citations": ["proposal.md"],
                                "unknowns": [],
                                "proposed_edit": {
                                    "path": "proposal.md",
                                    "base_sha256": artifact["sha256"],
                                    "line_start": 2,
                                    "line_end": 2,
                                    "replacement": f"Never ship {secret_token} in docs.",
                                    "rationale": f"Found {secret_token} while checking.",
                                },
                            }
                        )
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 10},
        },
    )
    written_outboxes: list[dict[str, Any]] = []
    from markov.client import write_private_json as real_write_private_json

    def spy_write(path, data):
        if "runner-outbox" in str(path):
            written_outboxes.append(json.loads(json.dumps(data)))
        return real_write_private_json(path, data)

    real_async_post = httpx.AsyncClient.post

    async def route_post(self, url, *args, **kwargs):
        if str(url).endswith("/chat/completions"):
            return secret_response
        return await real_async_post(self, url, *args, **kwargs)

    outbound = OutboundRunner(
        {"url": http_server, "runner_id": runner_id, "token": runner_token, "adapter": "openai"},
        real_settings,
    )
    with (
        patch("httpx.AsyncClient.post", new=route_post),
        patch("markov.runner.write_private_json", side_effect=spy_write),
    ):
        asyncio.run(outbound.run(once=True))

    assert written_outboxes, "Expected runner outbox write"
    outbox_edit = written_outboxes[0]["payload"]["result"]["proposed_edit"]
    assert secret_token not in outbox_edit["replacement"]
    assert secret_token not in outbox_edit["rationale"]
    assert "[REDACTED CREDENTIAL]" in outbox_edit["replacement"]

    # Part B: Hosted peer review: challenger & synthesis contexts NEVER see raw secret,
    # synthesis receives explicit section-target guidance, AND 40 model unknowns + ledger notes
    # NEVER push a malformed proposed_edit warning off the 40-item unknowns list!
    lead = _create_hosted_agent(client, team["project"]["id"], alice, handle="h3-lead")
    peer = _create_hosted_agent(client, team["project"]["id"], alice, handle="h3-peer")
    peer_req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Peer redaction & warning slot check",
            "body": "Refine proposal line 2.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": lead["id"],
            "peer_agent_id": peer["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": artifact["id"], "line_start": 2, "line_end": 2},
        },
    )
    assert peer_req.status_code == 201
    peer_task_id = peer_req.json()["task"]["id"]

    seen_user_payloads: list[dict[str, Any]] = []
    call_index = 0

    async def fake_post(_self, _url, *, headers=None, json=None):
        nonlocal call_index
        call_index += 1
        user_ctx = json["messages"][1]["content"]
        parsed_ctx = __import__("json").loads(user_ctx)
        seen_user_payloads.append(parsed_ctx)
        if call_index == 1:
            # Lead draft emits a secret in proposed_edit -> must be redacted BEFORE peer sees it
            body = {
                "summary": "Initial lead draft.",
                "citations": ["proposal.md"],
                "unknowns": [],
                "proposed_edit": {
                    "path": "proposal.md",
                    "base_sha256": artifact["sha256"],
                    "line_start": 2,
                    "line_end": 2,
                    "replacement": f"Lead line with {secret_token}.",
                    "rationale": f"Lead rationale {secret_token}.",
                },
            }
        elif call_index == 2:
            # Challenger returns 1 valid + 1 malformed objection (creates a ledger note!)
            body = {
                "summary": "Challenger critique.",
                "citations": ["proposal.md"],
                "unknowns": [],
                "objections": [
                    {
                        "kind": "unsupported_claim",
                        "severity": "major",
                        "target": {"kind": "claim", "quote": "Initial lead draft."},
                        "rationale": "Needs citation.",
                        "citations": ["proposal.md"],
                    },
                    {"kind": "bad_kind", "severity": "major"},
                ],
            }
        else:
            # Synthesis returns 40 free-form unknowns PLUS an out-of-range proposed_edit!
            body = {
                "summary": "Final revised draft with citation.",
                "citations": ["proposal.md"],
                "unknowns": [f"Model unknown {i}" for i in range(40)],
                "dispositions": [
                    {
                        "objection_id": "obj-1",
                        "status": "addressed",
                        "passage": "Final revised draft with citation.",
                    }
                ],
                "proposed_edit": {
                    "path": "proposal.md",
                    "base_sha256": artifact["sha256"],
                    "line_start": 1,
                    "line_end": 2,
                    "replacement": "Out of section_target range (L1..L2 vs L2..L2).",
                    "rationale": "Attempted wider range.",
                },
            }
        return httpx.Response(
            200,
            json={
                "id": f"resp-{call_index}",
                "model": "test-model",
                "choices": [
                    {
                        "message": {"content": __import__("json").dumps(body)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            },
        )

    real_worker_cfg = config.model_copy(
        update={
            "model_provider": "openai",
            "model_base_url": "http://127.0.0.1:19999/v1",
            "model_name": "test-model",
            "model_api_key": "test-key",
        }
    )
    # Freeze task seats with matching real_worker_cfg model_name
    with database.session(write=True) as db:
        row = db.get(Task, peer_task_id)
        assert row is not None
        updated_manifest = json.loads(json.dumps(row.manifest))
        updated_manifest["agent"]["model_name"] = "test-model"
        updated_manifest["peer"]["model_name"] = "test-model"
        row.manifest = updated_manifest
        row.manifest_sha256 = canonical_hash(updated_manifest)

    with patch("markov.providers.httpx.AsyncClient.post", new=fake_post):
        assert _run_hosted_once(database, real_worker_cfg) == 1

    assert len(seen_user_payloads) == 3
    # Challenger (call 2) and synthesis (call 3) NEVER see the raw secret!
    for ctx in seen_user_payloads[1:]:
        serialized = json.dumps(ctx)
        assert secret_token not in serialized
        assert "[REDACTED CREDENTIAL]" in serialized
    # Synthesis instruction explicitly mentions section_target proposed_edit handling (M5)
    synth_instruction = seen_user_payloads[2]["collaboration"]["instruction"]
    assert "proposed_edit" in synth_instruction

    final_task = client.get(f"/v1/tasks/{peer_task_id}", headers=alice).json()
    assert final_task["status"] == "succeeded"
    assert final_task["result"].get("proposed_edit") is None
    # Both ledger dropped-objection note AND dropped proposed_edit warning survived 40-item cap!
    unknowns = final_task["result"]["unknowns"]
    assert len(unknowns) == 40
    assert any("malformed objection" in item for item in unknowns), unknowns
    assert any("outside the frozen section target line range" in item for item in unknowns), (
        unknowns
    )


def test_h5_preview_draft_preserves_metadata_and_checks_complete_checkpoint_integrity(
    client, team, database, config
):
    ws_id = team["workspace"]["id"]
    alice = team["alice"]["headers"]
    hosted = _create_hosted_agent(client, team["project"]["id"], alice, handle="h5-editor")

    # Publish c2 with deleted_paths, repository, base_commit, executable code file
    draft_resp = client.post(
        f"/v1/workspaces/{ws_id}/checkpoint-drafts",
        headers=alice,
        json={
            "title": "Metadata baseline",
            "summary": "Includes explicit deletion and git baseline.",
            "repository": "https://github.com/example/scheduler",
            "base_commit": "abcdef1234",
            "deleted_paths": ["legacy.md"],
            "files": [
                {
                    "path": "design.md",
                    "content": "# Design\nOld line 2.\nKeep line 3.\n",
                    "kind": "document",
                },
                {
                    "path": "run.sh",
                    "content": "#!/bin/sh\necho ok\n",
                    "kind": "code",
                    "mode": "100755",
                },
            ],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    c2_draft = draft_resp.json()["draft"]
    c2 = client.post(
        f"/v1/checkpoint-drafts/{c2_draft['id']}/publish",
        headers=alice,
        json={"manifest_sha256": c2_draft["manifest_sha256"]},
    ).json()
    design_art = next(a for a in c2["artifacts"] if a["path"] == "design.md")
    script_art = next(a for a in c2["artifacts"] if a["path"] == "run.sh")

    req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Edit design line 2",
            "body": "Clarify design line 2.",
            "checkpoint_id": c2["id"],
            "target_kind": "agent",
            "target_id": hosted["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": design_art["id"], "line_start": 2, "line_end": 2},
        },
    ).json()
    task_id = req["task"]["id"]
    assert _run_hosted_once(database, config) == 1

    # Preview draft preserves deleted_paths, repository, base_commit, coverage, mode, and kind!
    prev = client.post(f"/v1/tasks/{task_id}/proposed-edit/preview-draft", headers=alice, json={})
    assert prev.status_code == 201, prev.text
    snap = prev.json()["draft"]["snapshot"]
    assert snap["deleted_paths"] == ["legacy.md"]
    assert snap["repository"] == "https://github.com/example/scheduler"
    assert snap["base_commit"] == "abcdef1234"
    assert snap["coverage"] == "selected_files"
    script_file = next(f for f in snap["files"] if f["path"] == "run.sh")
    assert script_file["mode"] == "100755"
    assert script_file["kind"] == "code"

    # Corrupt a NON-TARGET artifact's content in DB -> 409 INPUT_INTEGRITY_ERROR!
    with database.session(write=True) as db:
        row = db.get(ArtifactVersion, script_art["id"])
        assert row is not None
        row.content = "#!/bin/sh\necho CORRUPTED\n"
    corrupted = client.post(
        f"/v1/tasks/{task_id}/proposed-edit/preview-draft", headers=alice, json={}
    )
    assert corrupted.status_code == 409, corrupted.text
    assert corrupted.json()["error"]["code"] == "INPUT_INTEGRITY_ERROR"

    # Restore non-target content, then delete the non-target ArtifactVersion row -> 409 INPUT_INTEGRITY_ERROR!
    with database.session(write=True) as db:
        row = db.get(ArtifactVersion, script_art["id"])
        assert row is not None
        db.delete(row)
    missing_file = client.post(
        f"/v1/tasks/{task_id}/proposed-edit/preview-draft", headers=alice, json={}
    )
    assert missing_file.status_code == 409, missing_file.text
    assert missing_file.json()["error"]["code"] == "INPUT_INTEGRITY_ERROR"

    # Tamper checkpoint.manifest_sha256 at the SQL layer (bypassing ORM immutability guard) -> 409 INPUT_INTEGRITY_ERROR!
    with database.session(write=True) as db:
        db.execute(
            text("UPDATE checkpoints SET manifest_sha256 = :bad WHERE id = :id"),
            {"bad": "0" * 64, "id": c2["id"]},
        )
    tampered_cp = client.post(
        f"/v1/tasks/{task_id}/proposed-edit/preview-draft", headers=alice, json={}
    )
    assert tampered_cp.status_code == 409
    assert tampered_cp.json()["error"]["code"] == "INPUT_INTEGRITY_ERROR"


def test_m1_comment_promote_m2_strict_bounds_m3_mcp_m4_acp_m5_followup_and_low3_large_mock(
    client, team, database, config
):
    ws_id = team["workspace"]["id"]
    alice = team["alice"]["headers"]
    hosted = _create_hosted_agent(client, team["project"]["id"], alice, handle="multi-editor")

    # Publish c2 with a 5-line file whose L2..L4 exceeds 2,000 chars (Low #3)
    big_lines = (
        "\n".join(
            [
                "# Header",
                "Section line two " + ("alpha " * 180),
                "Section line three " + ("beta " * 180),
                "Section line four " + ("gamma " * 180),
                "Footer line five",
            ]
        )
        + "\n"
    )
    c2 = _publish_checkpoint(
        client,
        ws_id,
        alice,
        title="Large section checkpoint",
        summary="Tests large mock section, strict bounds, comment promote, follow-up, ACP, and MCP.",
        files=[{"path": "large.md", "content": big_lines}],
    )
    large_art = c2["artifacts"][0]

    # M1: Line-anchored comment promoted WITH section_target freezes both source_comment & section_target
    comment_resp = client.post(
        f"/v1/artifacts/{large_art['id']}/comments",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={"body": "Tighten lines 2 to 4.", "line_start": 2, "line_end": 4},
    )
    assert comment_resp.status_code == 201, comment_resp.text
    comment = comment_resp.json()

    promo_resp = client.post(
        f"/v1/artifact-comments/{comment['id']}/promote",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Tighten large section",
            "body": "Keep all three section lines accurate.",
            "target_kind": "agent",
            "target_id": hosted["id"],
            "kind": "analysis",
            "section_target": {
                "artifact_id": large_art["id"],
                "line_start": 2,
                "line_end": 4,
                "heading": "Core section",
            },
        },
    )
    assert promo_resp.status_code == 201, promo_resp.text
    promo_task = promo_resp.json()["task"]
    assert promo_task["manifest"]["source_comment"]["id"] == comment["id"]
    assert promo_task["manifest"]["section_target"]["line_start"] == 2
    assert promo_task["manifest"]["section_target"]["line_end"] == 4
    # base_excerpt is clipped to <= 2000 chars with ellipsis
    assert len(promo_task["manifest"]["section_target"]["base_excerpt"]) <= 2000
    assert promo_task["manifest"]["section_target"]["base_excerpt"].endswith("…")

    # Low #3: mock adapter builds proposed_edit from FULL artifact lines (NO truncated ellipsis!)
    assert _run_hosted_once(database, config) == 1
    done_promo = client.get(f"/v1/tasks/{promo_task['id']}", headers=alice).json()
    mock_edit = done_promo["result"]["proposed_edit"]
    assert mock_edit is not None
    assert not mock_edit["replacement"].endswith("…")
    assert "Section line four" in mock_edit["replacement"]

    # M5: Explicit follow-up freezes bounded, redacted proposed_edit summary in prior_results
    followup_resp = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Follow up on large section edit",
            "body": "Check the proposed edit from the prior task.",
            "checkpoint_id": c2["id"],
            "target_kind": "agent",
            "target_id": hosted["id"],
            "kind": "analysis",
            "source_task_id": promo_task["id"],
        },
    )
    assert followup_resp.status_code == 201, followup_resp.text
    prior = followup_resp.json()["task"]["manifest"]["prior_results"]
    assert len(prior) == 1
    assert prior[0]["proposed_edit"]["path"] == "large.md"
    assert prior[0]["proposed_edit"]["line_start"] == 2
    assert prior[0]["proposed_edit"]["line_end"] == 4
    assert prior[0]["proposed_edit"]["replacement_truncated"] is True
    assert len(prior[0]["proposed_edit"]["replacement_excerpt"]) <= 500

    # M2 + M3: MCP may submit analysis request with section_target (no source_comment_id),
    # runner strictly enforces section_target line bounds (L2..L3), and MCP preview-draft stays 403!
    mcp_req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "X-Markov-Client": "mcp", "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "MCP section-targeted analysis",
            "body": "Suggest an edit strictly within lines 2-3.",
            "checkpoint_id": c2["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": large_art["id"], "line_start": 2, "line_end": 3},
        },
    )
    assert mcp_req.status_code == 201, mcp_req.text
    runner_id, runner_headers = _enroll_connector_runner(client, team["agent"]["id"], alice)
    claim = client.post(f"/v1/runners/{runner_id}/claim", headers=runner_headers).json()
    m2_task_id = claim["task"]["id"]
    m2_attempt_id = claim["attempt"]["id"]
    m2_epoch = claim["attempt"]["epoch"]
    m2_sha = claim["context"]["manifest_sha256"]

    # Runner tries line_start=1 (before target L2) and line_end=4 (after target L3) -> 422 INVALID_PROPOSED_EDIT!
    for bad_start, bad_end in ((1, 3), (2, 4), (4, 5)):
        bad_range = client.post(
            f"/v1/tasks/{m2_task_id}/attempts/{m2_attempt_id}/result",
            headers=runner_headers,
            json={
                "epoch": m2_epoch,
                "input_manifest_sha256": m2_sha,
                "result": {
                    "summary": "Outside target lines.",
                    "citations": ["large.md"],
                    "unknowns": [],
                    "evidence": {"provider": "openai", "model": "test-model"},
                    "proposed_edit": {
                        "path": "large.md",
                        "base_sha256": large_art["sha256"],
                        "line_start": bad_start,
                        "line_end": bad_end,
                        "replacement": "out of bounds",
                        "rationale": "should fail",
                    },
                },
            },
        )
        assert bad_range.status_code == 422
        assert bad_range.json()["error"]["code"] == "INVALID_PROPOSED_EDIT"

    # Sub-range L2..L2 strictly inside L2..L3 succeeds!
    good_sub = client.post(
        f"/v1/tasks/{m2_task_id}/attempts/{m2_attempt_id}/result",
        headers=runner_headers,
        json={
            "epoch": m2_epoch,
            "input_manifest_sha256": m2_sha,
            "result": {
                "summary": "Sub-range edit.",
                "citations": ["large.md"],
                "unknowns": [],
                "evidence": {"provider": "openai", "model": "test-model"},
                "proposed_edit": {
                    "path": "large.md",
                    "base_sha256": large_art["sha256"],
                    "line_start": 2,
                    "line_end": 2,
                    "replacement": "Revised line two.",
                    "rationale": "Within frozen section_target.",
                },
            },
        },
    )
    assert good_sub.status_code == 200, good_sub.text

    # M3: MCP cannot preview-draft the succeeded task (403)
    assert (
        client.post(
            f"/v1/tasks/{m2_task_id}/proposed-edit/preview-draft",
            headers={**alice, "X-Markov-Client": "mcp"},
        ).status_code
        == 403
    )

    # M4: ACP _build_prompt delivers proposed_edit_contract for acp_read and _parse_answer
    # extracts, validates, and redacts proposed_edit (including runner secret_forms)!
    acp_pkg = claim["context"]
    acp_manifest = {**acp_pkg["manifest"], "operation": {"kind": "acp_read"}}
    acp_pkg_read = {**acp_pkg, "manifest": acp_manifest}
    prompt_text, _, _ = render_acp_prompt(acp_pkg_read, ["inputs/large.md"])
    assert "proposed_edit_contract" in prompt_text
    assert "section_target" in prompt_text

    runner_secret = "MY_PRIVATE_LOCAL_TOKEN_987654"
    acp_answer = json.dumps(
        {
            "summary": "ACP analysis.",
            "citations": ["large.md"],
            "unknowns": [],
            "proposed_edit": {
                "path": "large.md",
                "base_sha256": large_art["sha256"],
                "line_start": 2,
                "line_end": 3,
                "replacement": f"Safe replacement hiding {runner_secret}.",
                "rationale": f"Redacts {runner_secret} too.",
            },
        }
    )
    _, _, acp_unknowns, acp_edit = _parse_answer(
        acp_answer,
        acp_manifest,
        [runner_secret],
        [],
        package=acp_pkg_read,
        op_kind="acp_read",
    )
    assert acp_edit is not None
    assert runner_secret not in acp_edit.replacement
    assert runner_secret not in acp_edit.rationale
    assert "[REDACTED]" in acp_edit.replacement
    assert not acp_unknowns

    # ACP out-of-bounds proposed_edit dropped visibly at front of unknowns
    bad_acp_answer = json.dumps(
        {
            "summary": "ACP analysis with out-of-range edit.",
            "citations": ["large.md"],
            "unknowns": [f"u{i}" for i in range(40)],
            "proposed_edit": {
                "path": "large.md",
                "base_sha256": large_art["sha256"],
                "line_start": 1,
                "line_end": 5,
                "replacement": "Too wide.",
                "rationale": "Outside L2..L3.",
            },
        }
    )
    _, _, bad_acp_unknowns, bad_acp_edit = _parse_answer(
        bad_acp_answer,
        acp_manifest,
        [],
        [],
        package=acp_pkg_read,
        op_kind="acp_read",
    )
    assert bad_acp_edit is None
    assert "outside the frozen section target line range" in bad_acp_unknowns[0]


def test_h3_fallback_summary_redaction_m5_40_stray_dispositions_m6_crlf_cli_and_low3_truncated_mock(
    client, team, database, config, tmp_path
):
    ws_id = team["workspace"]["id"]
    alice = team["alice"]["headers"]
    artifact = team["checkpoint"]["artifacts"][0]
    secret_token = "sk-" + "Q" * 40

    # 1. H3: _parse_content fallback (JSON with proposed_edit & secret, missing string summary)
    # MUST redact summary BEFORE returning ResultPayload from analyze()!
    real_settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'unused3.db'}",
        data_dir=tmp_path,
        model_provider="openai",
        model_base_url="http://127.0.0.1:19999/v1",
        model_name="test-model",
        model_api_key="test-key",
    )
    req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Fallback redaction check",
            "body": "Analyze proposal.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": artifact["id"], "line_start": 1, "line_end": 2},
        },
    )
    assert req.status_code == 201
    runner_id, runner_headers = _enroll_connector_runner(client, team["agent"]["id"], alice)
    claim = client.post(f"/v1/runners/{runner_id}/claim", headers=runner_headers).json()
    package = claim["context"]

    raw_fallback_json = json.dumps(
        {
            "proposed_edit": {
                "path": "proposal.md",
                "base_sha256": artifact["sha256"],
                "line_start": 2,
                "line_end": 2,
                "replacement": f"Leaked {secret_token} in replacement",
                "rationale": f"Leaked {secret_token} in rationale",
            }
        }
    )
    fallback_response = httpx.Response(
        200,
        json={
            "id": "resp-fallback",
            "model": "test-model",
            "choices": [
                {"message": {"content": raw_fallback_json}, "finish_reason": "stop"},
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 10},
        },
    )
    with patch(
        "markov.providers.httpx.AsyncClient.post", new=AsyncMock(return_value=fallback_response)
    ):
        reply = asyncio.run(analyze(real_settings, package))
    assert secret_token not in reply.result.summary
    assert "[REDACTED CREDENTIAL]" in reply.result.summary

    # 2. M5: 40 stray unrecognized disposition IDs in critique synthesis NEVER evict malformed proposed_edit warning!
    lead = _create_hosted_agent(client, team["project"]["id"], alice, handle="m5-lead")
    peer = _create_hosted_agent(client, team["project"]["id"], alice, handle="m5-peer")
    stray_req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "40 stray dispositions check",
            "body": "Refine proposal line 2.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": lead["id"],
            "peer_agent_id": peer["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": artifact["id"], "line_start": 2, "line_end": 2},
        },
    )
    assert stray_req.status_code == 201
    stray_task_id = stray_req.json()["task"]["id"]
    with database.session(write=True) as db:
        row = db.get(Task, stray_task_id)
        assert row is not None
        updated = json.loads(json.dumps(row.manifest))
        updated["agent"]["model_name"] = "test-model"
        updated["peer"]["model_name"] = "test-model"
        row.manifest = updated
        row.manifest_sha256 = canonical_hash(updated)

    call_idx = 0

    async def stray_post(_self, _url, *, headers=None, json=None):
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            body = {"summary": "Draft.", "citations": ["proposal.md"], "unknowns": []}
        elif call_idx == 2:
            body = {
                "summary": "Critique.",
                "citations": ["proposal.md"],
                "unknowns": [],
                "objections": [
                    {
                        "kind": "unsupported_claim",
                        "severity": "major",
                        "target": {"kind": "claim", "quote": "Draft."},
                        "rationale": "Cite source.",
                        "citations": ["proposal.md"],
                    }
                ],
            }
        else:
            body = {
                "summary": "Revised draft.",
                "citations": ["proposal.md"],
                "unknowns": [],
                "dispositions": [
                    {
                        "objection_id": "obj-1",
                        "status": "addressed",
                        "passage": "Revised draft.",
                    },
                    *[
                        {
                            "objection_id": f"obj-{900 + i}",
                            "status": "open",
                            "rationale": "Stray ID",
                        }
                        for i in range(40)
                    ],
                ],
                "proposed_edit": {
                    "path": "proposal.md",
                    "base_sha256": artifact["sha256"],
                    "line_start": True,
                    "line_end": 2,
                    "replacement": "bad",
                    "rationale": "malformed",
                },
            }
        return httpx.Response(
            200,
            json={
                "id": f"stray-{call_idx}",
                "model": "test-model",
                "choices": [
                    {
                        "message": {"content": __import__("json").dumps(body)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 10},
            },
        )

    real_worker_cfg = config.model_copy(
        update={
            "model_provider": "openai",
            "model_base_url": "http://127.0.0.1:19999/v1",
            "model_name": "test-model",
            "model_api_key": "test-key",
        }
    )
    with patch("markov.providers.httpx.AsyncClient.post", new=stray_post):
        assert _run_hosted_once(database, real_worker_cfg) == 1

    stray_detail = client.get(f"/v1/tasks/{stray_task_id}", headers=alice).json()
    assert stray_detail["status"] == "succeeded"
    unknowns = stray_detail["result"]["unknowns"]
    assert len(unknowns) == 40
    assert "malformed proposed_edit" in unknowns[0]
    assert any("more objection-ledger note(s)" in item for item in unknowns)

    # 3. M6: CLI preview-edit distinguishes line-ending-only diffs (LF vs CRLF) from no text changes
    fake_preview = {
        "draft": {
            "id": "draft123",
            "workspace_id": ws_id,
            "manifest_sha256": "a" * 64,
        },
        "manifest": {"files": []},
        "warnings": [],
        "diff": {
            "path": "proposal.md",
            "base_sha256": artifact["sha256"],
            "before": "line1\nline2\n",
            "after": "line1\r\nline2\r\n",
            "line_start": 1,
            "line_end": 2,
            "rationale": "EOL only",
        },
    }
    fake_ws = {"workspace": {"id": ws_id, "title": "Scheduler", "visibility": "project"}}

    class _FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def post(self, _path, _body):
            return fake_preview

        def get(self, _path):
            return fake_ws

    cli_runner = CliRunner()
    with patch("markov.cli.MarkovClient", return_value=_FakeClient()):
        crlf_res = cli_runner.invoke(cli_app, ["task", "preview-edit", "task123"])
    assert crlf_res.exit_code == 0, crlf_res.output
    assert "line-ending changes only (LF/CRLF)" in crlf_res.output
    assert "no text changes" not in crlf_res.output

    # 4. Low #3: >50k truncated source -> mock adapter omits proposed_edit instead of emitting truncated text
    huge_content = "\n".join(f"line {i:04d} " + ("x" * 100) for i in range(600)) + "\n"
    assert len(huge_content) > 50_000
    c_huge = _publish_checkpoint(
        client,
        ws_id,
        alice,
        title="Huge >50k file",
        summary="Exceeds default context_max_chars.",
        files=[{"path": "huge.md", "content": huge_content}],
    )
    huge_art = c_huge["artifacts"][0]
    huge_req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Edit huge truncated source",
            "body": "Target lines 1-30 of huge.md.",
            "checkpoint_id": c_huge["id"],
            "target_kind": "agent",
            "target_id": lead["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": huge_art["id"], "line_start": 1, "line_end": 30},
        },
    )
    assert huge_req.status_code == 201, huge_req.text
    huge_task_id = huge_req.json()["task"]["id"]
    assert _run_hosted_once(database, config) == 1
    huge_detail = client.get(f"/v1/tasks/{huge_task_id}", headers=alice).json()
    assert huge_detail["status"] == "succeeded"
    assert huge_detail["result"].get("proposed_edit") is None

    # Also verify mock_proposed_edit returns None when replacement would exceed 131_072 chars
    oversized_content = ("y" * 140_000) + "\n"
    assert (
        mock_proposed_edit(
            {
                "path": "huge.md",
                "sha256": huge_art["sha256"],
                "line_start": 1,
                "line_end": 1,
                "base_excerpt": "y" * 1999 + "…",
            },
            "Edit huge line",
            full_content=oversized_content,
        )
        is None
    )
