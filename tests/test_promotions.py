"""Integration, CLI, security, resume, incremental, and migration tests for Issue #83."""

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from conftest import register
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from typer.testing import CliRunner

from markov.cli import app as cli
from markov.client import ClientError, MarkovClient
from markov.config import Settings
from markov.db import Database
from markov.main import create_app
from markov.migration import migration_config
from markov.models import (
    Agent,
    ArtifactVersion,
    Checkpoint,
    PromotionLink,
    PromotionReceipt,
    Workspace,
)
from markov.promotions import PromotionBundle, bundle_preview_sha256
from markov.schemas import Snapshot, SnapshotFile
from markov.security import canonical_hash, sha256
from markov.snapshots import prepare_snapshot


def make_checkpoint_item(
    *,
    source_checkpoint_id: str,
    source_sequence: int,
    title: str,
    summary: str,
    files: list[dict[str, Any]],
    findings: list[str] | None = None,
    risks: list[str] | None = None,
    deleted_paths: list[str] | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    cfg = settings or Settings(_env_file=None, model_provider="mock")
    snapshot = Snapshot(
        title=title,
        summary=summary,
        files=[
            SnapshotFile(
                path=f["path"],
                content=f["content"],
                mode=f.get("mode", "100644"),
                kind=f.get("kind", "document"),
            )
            for f in files
        ],
        deleted_paths=deleted_paths or [],
        findings=findings or [],
        risks=risks or [],
    )
    _, manifest, _ = prepare_snapshot(snapshot, cfg)
    return {
        "source_checkpoint_id": source_checkpoint_id,
        "source_sequence": source_sequence,
        "title": title,
        "summary": summary,
        "files": [
            {
                "path": f["path"],
                "content": f["content"],
                "mode": f.get("mode", "100644"),
                "kind": f.get("kind", "document"),
                "sha256": sha256(f["content"].encode("utf-8")),
            }
            for f in files
        ],
        "deleted_paths": deleted_paths or [],
        "repository": "",
        "base_commit": "",
        "coverage": "selected_files",
        "findings": findings or [],
        "risks": risks or [],
        "source_sha256": canonical_hash(manifest),
    }


def make_bundle(
    *,
    source_instance_id: str = "local:inst-alpha",
    source_workspace_id: str = "localws0000000000000000000000001",
    title: str = "Local scheduler experiment",
    goal: str = "Validate retry backoff before sharing with the team.",
    checkpoints: list[dict[str, Any]] | None = None,
    decisions: list[dict[str, Any]] | None = None,
    evidence: list[dict[str, Any]] | None = None,
    agent_mappings: list[dict[str, Any]] | None = None,
    unselected_checkpoints: int = 1,
    settings: Settings | None = None,
) -> dict[str, Any]:
    cps = checkpoints or [
        make_checkpoint_item(
            source_checkpoint_id="localcp0000000000000000000000001",
            source_sequence=1,
            title="Baseline notes",
            summary="Initial local findings before hub review.",
            files=[
                {
                    "path": "notes.md",
                    "content": "# Local notes\nBackoff halved duplicate retries.\n",
                }
            ],
            findings=["Exponential backoff reduced duplicate claims in local runs."],
            risks=["Not yet benchmarked under PostgreSQL row locks."],
            settings=settings,
        )
    ]
    return {
        "source_instance_id": source_instance_id,
        "source_workspace_id": source_workspace_id,
        "title": title,
        "goal": goal,
        "visibility": "project",
        "member_ids": [],
        "tags": ["local"],
        "checkpoints": cps,
        "decisions": decisions or [],
        "evidence": evidence or [],
        "agent_mappings": agent_mappings or [],
        "excluded_summary": {
            "unselected_checkpoints": unselected_checkpoints,
            "private_sessions_excluded": True,
            "credentials_excluded": True,
            "excluded_items": [
                "Local credentials and runner tokens",
                "Private conversations and OpenCode sessions",
            ],
        },
    }


def build_local_db(tmp_path: Path) -> dict[str, Any]:
    """Create a realistic, separate local SQLite Markov database with secrets + work."""
    local_db_path = tmp_path / "local.sqlite3"
    local_cfg = Settings(
        _env_file=None,
        database_url=f"sqlite:///{local_db_path}",
        data_dir=tmp_path / "local-data",
        model_provider="mock",
        embedded_worker=False,
        demo_enabled=False,
    )
    local_db = Database(local_cfg.database_url)
    local_app = create_app(local_cfg, local_db)
    with TestClient(local_app, headers={"X-Markov-Client": "web"}) as local_client:
        owner = register(local_client, "localowner")
        project = local_client.post(
            "/v1/projects",
            headers=owner["headers"],
            json={"tenant_id": owner["team"]["id"], "name": "Personal local lab"},
        ).json()
        ws = local_client.post(
            f"/v1/projects/{project['id']}/workspaces",
            headers=owner["headers"],
            json={
                "title": "Local adaptive meshing",
                "goal": "Explore local error estimators before promoting to the team.",
            },
        ).json()

        # Publish c1 (selected) and c2 (unselected secret-carrying local draft).
        d1 = local_client.post(
            f"/v1/workspaces/{ws['id']}/checkpoint-drafts",
            headers=owner["headers"],
            json={
                "title": "Error estimator v1",
                "summary": "PUBLIC_FINDING_OK: L2 error dropped by 35% on test mesh.",
                "files": [
                    {
                        "path": "analysis.py",
                        "content": "def estimate_error(x):\n    return abs(x) * 0.65\n",
                        "kind": "code",
                    },
                    {
                        "path": "report.md",
                        "content": "# Mesh Report\nPUBLIC_FINDING_OK\n",
                    },
                ],
                "findings": ["L2 error dropped 35%"],
                "risks": ["Only tested on 2D structured grids"],
            },
        ).json()["draft"]
        cp1 = local_client.post(
            f"/v1/checkpoint-drafts/{d1['id']}/publish",
            headers=owner["headers"],
            json={"manifest_sha256": d1["manifest_sha256"]},
        ).json()

        d2 = local_client.post(
            f"/v1/workspaces/{ws['id']}/checkpoint-drafts",
            headers=owner["headers"],
            json={
                "title": "Scratchpad c2",
                "summary": "UNSELECTED_CHECKPOINT_CONTENT_SECRET",
                "files": [
                    {
                        "path": "scratch.md",
                        "content": "UNSELECTED_CHECKPOINT_CONTENT_SECRET\n",
                    }
                ],
            },
        ).json()["draft"]
        cp2 = local_client.post(
            f"/v1/checkpoint-drafts/{d2['id']}/publish",
            headers=owner["headers"],
            json={"manifest_sha256": d2["manifest_sha256"]},
        ).json()

        # Local decision with accepts_checkpoint=True (must NOT become team acceptance on hub!).
        dec1 = local_client.post(
            f"/v1/workspaces/{ws['id']}/decisions",
            headers=owner["headers"],
            json={
                "checkpoint_id": cp1["id"],
                "title": "Adopt L2 estimator locally",
                "rationale": "Converged cleanly on local grid tests.",
                "accepts_checkpoint": True,
            },
        ).json()

        # Local private discussion message (must NEVER be read or sent!).
        local_client.post(
            f"/v1/workspaces/{ws['id']}/messages",
            headers={**owner["headers"], "Idempotency-Key": "local-private-msg-1"},
            json={"body": "TOP_SECRET_PRIVATE_MESSAGE_XYZ do not leak to hub"},
        ).raise_for_status()

        # Local agent with private instructions + enrolled runner with real runner token!
        local_agent = local_client.post(
            "/v1/agents",
            headers=owner["headers"],
            json={
                "project_id": project["id"],
                "name": "Local Mesher",
                "handle": "local-mesher",
                "description": "Local mesh analysis assistant",
                "instructions": "PRIVATE_AGENT_INSTRUCTIONS_SECRET never promote this",
                "execution_mode": "connector",
                "tagline": "Mesh convergence helper",
                "capabilities": ["Mesh analysis"],
            },
        ).json()
        enr = local_client.post(
            f"/v1/agents/{local_agent['id']}/enrollments",
            headers=owner["headers"],
        ).json()
        enrolled_runner = local_client.post(
            "/v1/runners/enroll",
            headers=owner["headers"],
            json={
                "enrollment_token": enr["enrollment_token"],
                "name": "Laptop runner",
                "platform": "Linux x86_64",
                "adapter": "openai",
            },
        ).json()

        # Execute a local task to produce real local Evidence (trust=self_reported).
        req = local_client.post(
            f"/v1/workspaces/{ws['id']}/requests",
            headers={**owner["headers"], "Idempotency-Key": "local-task-req-001"},
            json={
                "title": "Check estimator convergence",
                "body": "Verify analysis.py convergence bounds.",
                "checkpoint_id": cp1["id"],
                "target_kind": "agent",
                "target_id": local_agent["id"],
                "kind": "analysis",
            },
        ).json()
        runner_headers = {"Authorization": f"Bearer {enrolled_runner['token']}"}
        claimed = local_client.post(
            f"/v1/runners/{enrolled_runner['runner']['id']}/claim",
            headers=runner_headers,
        ).json()
        local_client.post(
            f"/v1/tasks/{req['task']['id']}/attempts/{claimed['attempt']['id']}/result",
            headers=runner_headers,
            json={
                "epoch": claimed["attempt"]["epoch"],
                "input_manifest_sha256": claimed["context"]["manifest_sha256"],
                "result": {
                    "summary": "Estimator converges at second order on 2D test grid.",
                    "citations": ["analysis.py"],
                    "unknowns": ["Unstructured 3D meshes untested"],
                    "evidence": {
                        "provider": "openai",
                        "model": "local-model-v1",
                        "duration_seconds": 1.4,
                    },
                },
            },
        ).raise_for_status()

        ws_state = local_client.get(f"/v1/workspaces/{ws['id']}", headers=owner["headers"]).json()
        ev1 = ws_state["evidence"][0]

    local_db.close()
    return {
        "db_path": local_db_path,
        "cfg": local_cfg,
        "owner": owner,
        "project": project,
        "workspace": ws,
        "cp1": cp1,
        "cp2": cp2,
        "decision": dec1,
        "evidence": ev1,
        "agent": local_agent,
        "runner_token": enrolled_runner["token"],
        "enrollment_token": enr["enrollment_token"],
        "owner_token": owner["token"],
    }


def test_preview_contract_stores_nothing_and_validates_hashes_and_secrets(
    client, team, database, config
):
    project_id = team["project"]["id"]
    headers = team["alice"]["headers"]
    ev_details = {"provider": "openai", "model": "local-v1", "duration_seconds": 2.0}
    bundle = make_bundle(
        decisions=[
            {
                "source_decision_id": "localdec000000000000000000000001",
                "source_checkpoint_id": "localcp0000000000000000000000001",
                "title": "Pick exponential backoff",
                "rationale": "Halved duplicate claims locally.",
                "source_accepted_checkpoint": True,
            }
        ],
        evidence=[
            {
                "source_evidence_id": "localev0000000000000000000000001",
                "source_checkpoint_id": "localcp0000000000000000000000001",
                "kind": "model_analysis",
                "trust": "self_reported",
                "title": "Local backoff check",
                "summary": "Checked backoff formula.",
                "source_agent_handle": "local-helper",
                "details": ev_details,
                "source_sha256": canonical_hash(ev_details),
            }
        ],
        agent_mappings=[
            {
                "source_handle": "local-helper",
                "source_name": "Local Helper",
                "source_execution_mode": "connector",
                "target_agent_id": team["agent"]["id"],
            }
        ],
        settings=config,
    )

    with database.session() as db:
        before_ws = db.scalar(select(func.count(Workspace.id)))
        before_cp = db.scalar(select(func.count(Checkpoint.id)))
        before_links = db.scalar(select(func.count(PromotionLink.id)))
        before_receipts = db.scalar(select(func.count(PromotionReceipt.id)))

    resp = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=bundle
    )
    assert resp.status_code == 200, resp.text
    preview = resp.json()
    assert len(preview["preview_sha256"]) == 64
    assert preview["target_exploration"]["action"] == "create"
    assert len(preview["included"]["checkpoints"]) == 1
    assert len(preview["included"]["decisions"]) == 1
    assert preview["included"]["decisions"][0]["accepts_checkpoint_on_hub"] is False
    assert len(preview["included"]["evidence"]) == 1
    assert preview["included"]["evidence"][0]["trust"] == "self_reported"
    assert preview["already_promoted"]["checkpoints"] == []
    assert preview["excluded"]["unselected_checkpoints"] == 1
    assert preview["excluded"]["private_sessions_excluded"] is True
    assert preview["excluded"]["credentials_excluded"] is True
    assert preview["agent_plan"][0]["action"] == "map_existing"
    assert preview["agent_plan"][0]["hub_agent_id"] == team["agent"]["id"]
    assert preview["warnings"] == []

    # Preview must store NOTHING.
    with database.session() as db:
        assert db.scalar(select(func.count(Workspace.id))) == before_ws
        assert db.scalar(select(func.count(Checkpoint.id))) == before_cp
        assert db.scalar(select(func.count(PromotionLink.id))) == before_links
        assert db.scalar(select(func.count(PromotionReceipt.id))) == before_receipts

    # Altered bundle after preview -> 409 PREVIEW_MISMATCH.
    altered = {
        **bundle,
        "title": "Tampered title after preview",
        "preview_sha256": preview["preview_sha256"],
    }
    mismatch = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**headers, "Idempotency-Key": "promo-mismatch-001"},
        json=altered,
    )
    assert mismatch.status_code == 409, mismatch.text
    assert mismatch.json()["error"]["code"] == "PREVIEW_MISMATCH"

    # Tampered checkpoint file content without matching hash -> 422 HASH_MISMATCH.
    tampered_cp = make_bundle(settings=config)
    tampered_cp["checkpoints"][0]["files"][0]["content"] = "TAMPERED CONTENT"
    bad_hash = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=tampered_cp
    )
    assert bad_hash.status_code == 422, bad_hash.text
    assert bad_hash.json()["error"]["code"] == "HASH_MISMATCH"

    # Tampered checkpoint source_sha256 -> 422 HASH_MISMATCH.
    tampered_manifest = make_bundle(settings=config)
    tampered_manifest["checkpoints"][0]["source_sha256"] = "0" * 64
    bad_manifest = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=tampered_manifest
    )
    assert bad_manifest.status_code == 422, bad_manifest.text
    assert bad_manifest.json()["error"]["code"] == "HASH_MISMATCH"

    # Tampered evidence hash -> 422 HASH_MISMATCH.
    tampered_ev = make_bundle(
        evidence=[
            {
                "source_evidence_id": "localev-bad",
                "source_checkpoint_id": "localcp0000000000000000000000001",
                "kind": "model_analysis",
                "trust": "self_reported",
                "details": {"model": "x"},
                "source_sha256": "f" * 64,
            }
        ],
        settings=config,
    )
    bad_ev = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=tampered_ev
    )
    assert bad_ev.status_code == 422, bad_ev.text
    assert bad_ev.json()["error"]["code"] == "HASH_MISMATCH"

    # Unsafe file path -> 422 UNSAFE_PATH.
    unsafe_cp = make_checkpoint_item(
        source_checkpoint_id="localcp-unsafe",
        source_sequence=1,
        title="Unsafe",
        summary="Unsafe path check.",
        files=[{"path": "ok.md", "content": "ok"}],
        settings=config,
    )
    unsafe_cp["files"][0]["path"] = "../.env"
    unsafe_bundle = make_bundle(checkpoints=[unsafe_cp], settings=config)
    bad_path = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=unsafe_bundle
    )
    assert bad_path.status_code == 422, bad_path.text
    assert bad_path.json()["error"]["code"] == "UNSAFE_PATH"

    # Forbidden secret keys in evidence details -> 422 FORBIDDEN_SECRET.
    bad_secret_details = {"runner_token": "should-never-pass", "model": "x"}
    forbidden_ev = make_bundle(
        evidence=[
            {
                "source_evidence_id": "localev-sec",
                "source_checkpoint_id": "localcp0000000000000000000000001",
                "kind": "model_analysis",
                "trust": "self_reported",
                "details": bad_secret_details,
                "source_sha256": canonical_hash(bad_secret_details),
            }
        ],
        settings=config,
    )
    sec_resp = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=forbidden_ev
    )
    assert sec_resp.status_code == 422, sec_resp.text
    assert sec_resp.json()["error"]["code"] == "FORBIDDEN_SECRET"

    # Raw Markov token inside checkpoint file -> ALWAYS hard-rejected 422 FORBIDDEN_SECRET.
    fake_mk_token = "mk_" + "A" * 48
    mk_bundle = make_bundle(
        checkpoints=[
            make_checkpoint_item(
                source_checkpoint_id="localcp-mk",
                source_sequence=1,
                title="Has mk token",
                summary="Accidental token.",
                files=[{"path": "leak.txt", "content": f"token={fake_mk_token}\n"}],
                settings=config,
            )
        ],
        settings=config,
    )
    mk_resp = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=mk_bundle
    )
    assert mk_resp.status_code == 422, mk_resp.text
    assert mk_resp.json()["error"]["code"] == "FORBIDDEN_SECRET"

    # Non-Markov secret pattern (AWS key ID) -> surfaced in preview warnings, gated by acknowledge_warnings.
    warn_bundle = make_bundle(
        checkpoints=[
            make_checkpoint_item(
                source_checkpoint_id="localcp-warn",
                source_sequence=1,
                title="Has AWS pattern",
                summary="Example fixture.",
                files=[{"path": "example.txt", "content": "example_id = AKIA1234567890ABCDEF\n"}],
                settings=config,
            )
        ],
        settings=config,
    )
    warn_prev = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=warn_bundle
    )
    assert warn_prev.status_code == 200, warn_prev.text
    assert warn_prev.json()["warnings"]

    blocked = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**headers, "Idempotency-Key": "promo-warn-block-1"},
        json={**warn_bundle, "preview_sha256": warn_prev.json()["preview_sha256"]},
    )
    assert blocked.status_code == 422, blocked.text
    assert blocked.json()["error"]["code"] == "REVIEW_WARNINGS"

    acked = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**headers, "Idempotency-Key": "promo-warn-block-1"},
        json={
            **warn_bundle,
            "preview_sha256": warn_prev.json()["preview_sha256"],
            "acknowledge_warnings": True,
        },
    )
    assert acked.status_code == 201, acked.text

    # Extra forbidden top-level fields (`credentials`, `private_sessions`) -> 422.
    extra = {**bundle, "credentials": [{"token": "x"}]}
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=extra
        ).status_code
        == 422
    )

    # Trust upgrade attempts (`verified` trust or `failure_diagnostic`) and false exclusion flags -> 422.
    upgraded_ev = make_bundle(
        evidence=[
            {
                "source_evidence_id": "localev-upgrade",
                "source_checkpoint_id": "localcp0000000000000000000000001",
                "kind": "model_analysis",
                "trust": "verified",
                "details": {"model": "x"},
                "source_sha256": canonical_hash({"model": "x"}),
            }
        ],
        settings=config,
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=upgraded_ev
        ).status_code
        == 422
    )
    diag_ev = make_bundle(
        evidence=[
            {
                "source_evidence_id": "localev-diag",
                "source_checkpoint_id": "localcp0000000000000000000000001",
                "kind": "failure_diagnostic",
                "trust": "self_reported",
                "details": {"reason": "x"},
                "source_sha256": canonical_hash({"reason": "x"}),
            }
        ],
        settings=config,
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=diag_ev
        ).status_code
        == 422
    )
    bad_excl = make_bundle(settings=config)
    bad_excl["excluded_summary"]["private_sessions_excluded"] = False
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=bad_excl
        ).status_code
        == 422
    )

    # Preview hash is bound to the target project_id (cannot replay into a second project).
    other_project = client.post(
        "/v1/projects",
        headers=headers,
        json={"tenant_id": team["alice"]["team"]["id"], "name": "Other project"},
    ).json()
    cross = client.post(
        f"/v1/projects/{other_project['id']}/promotions",
        headers={**headers, "Idempotency-Key": "promo-cross-proj-1"},
        json={**bundle, "preview_sha256": preview["preview_sha256"]},
    )
    assert cross.status_code == 409, cross.text
    assert cross.json()["error"]["code"] == "PREVIEW_MISMATCH"


def test_identity_mapping_own_agent_auto_create_and_refuse_others_agent(
    client, team, database, config
):
    project_id = team["project"]["id"]
    alice_headers = team["alice"]["headers"]
    bob_headers = team["bob"]["headers"]

    # Bob creates his own agent in the shared project.
    bob_agent = client.post(
        "/v1/agents",
        headers=bob_headers,
        json={
            "project_id": project_id,
            "name": "Bob agent",
            "handle": "bob-agent",
            "execution_mode": "hosted",
        },
    ).json()

    # Alice cannot map her local agent to Bob's hub agent by ID (403 FORBIDDEN).
    bad_by_id = make_bundle(
        source_workspace_id="localws-bob-refuse-id",
        agent_mappings=[
            {
                "source_handle": "local-x",
                "source_name": "Local X",
                "target_agent_id": bob_agent["id"],
            }
        ],
        settings=config,
    )
    r_id = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=alice_headers, json=bad_by_id
    )
    assert r_id.status_code == 403, r_id.text

    # Alice also cannot hijack Bob's agent handle via target_handle (403 FORBIDDEN).
    bad_by_handle = make_bundle(
        source_workspace_id="localws-bob-refuse-handle",
        agent_mappings=[
            {
                "source_handle": "local-x",
                "source_name": "Local X",
                "target_handle": "bob-agent",
            }
        ],
        settings=config,
    )
    r_handle = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=alice_headers, json=bad_by_handle
    )
    assert r_handle.status_code == 403, r_handle.text

    # Alice maps one local agent to her own existing agent AND auto-creates a new ACP agent
    # (which must be owned by Alice and start on policy="manual"!).
    good_bundle = make_bundle(
        source_workspace_id="localws-agent-map-ok",
        agent_mappings=[
            {
                "source_handle": "local-conn",
                "source_name": "Local Conn",
                "source_execution_mode": "connector",
                "target_agent_id": team["agent"]["id"],
            },
            {
                "source_handle": "local-acp",
                "source_name": "Local ACP Coder",
                "source_execution_mode": "acp",
                "source_tagline": "Local ACP coder",
                "source_capabilities": ["Code review"],
            },
        ],
        settings=config,
    )
    prev = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=alice_headers, json=good_bundle
    ).json()
    assert [p["action"] for p in prev["agent_plan"]] == ["map_existing", "create_new"]
    assert prev["agent_plan"][1]["policy"] == "manual"

    promoted = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": "promo-agent-map-001"},
        json={**good_bundle, "preview_sha256": prev["preview_sha256"]},
    )
    assert promoted.status_code == 201, promoted.text
    result = promoted.json()
    agent_map = result["link"]["agent_map"]
    assert agent_map["local-conn"] == team["agent"]["id"]
    new_agent_id = agent_map["local-acp"]
    with database.session() as db:
        created = db.get(Agent, new_agent_id)
        assert created is not None
        assert created.owner_id == team["alice"]["user"]["id"]
        assert created.execution_mode == "acp"
        assert created.policy == "manual"
        assert created.instructions == ""


def test_full_cli_local_db_to_hub_promotion_and_zero_secret_leak(
    client, team, http_server, database, tmp_path, monkeypatch
):
    local = build_local_db(tmp_path)
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli-config"))
    project_id = team["project"]["id"]
    runner = CliRunner()

    # Capture EVERY wire JSON body sent to the hub!
    captured_bodies: list[str] = []
    original_call = MarkovClient.call

    def spy_call(self, method, path, data=None, **kwargs):
        if data is not None:
            captured_bodies.append(json.dumps(data, ensure_ascii=False))
        return original_call(self, method, path, data, **kwargs)

    monkeypatch.setattr(MarkovClient, "call", spy_call)

    # 1. `markov share preview` (select ONLY c1, leaving out c2 with secret content!)
    prev_res = runner.invoke(
        cli,
        [
            "share",
            "preview",
            "--local-db",
            str(local["db_path"]),
            "--workspace",
            local["workspace"]["id"],
            "--checkpoint",
            "c1",
            "--include-decisions",
            "--include-evidence",
            "--map-agent",
            f"local-mesher={team['agent']['handle']}",
            "--project",
            project_id,
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
            "--json",
        ],
    )
    assert prev_res.exit_code == 0, prev_res.output
    preview = json.loads(prev_res.output)
    assert len(preview["included"]["checkpoints"]) == 1
    assert preview["included"]["checkpoints"][0]["source_checkpoint_id"] == local["cp1"]["id"]
    assert preview["excluded"]["unselected_checkpoints"] == 1
    assert preview["excluded"]["private_sessions_excluded"] is True
    assert preview["excluded"]["credentials_excluded"] is True

    # 2. `markov share promote`
    promo_res = runner.invoke(
        cli,
        [
            "share",
            "promote",
            "--local-db",
            str(local["db_path"]),
            "--workspace",
            local["workspace"]["id"],
            "--checkpoint",
            "c1",
            "--include-decisions",
            "--include-evidence",
            "--map-agent",
            f"local-mesher={team['agent']['handle']}",
            "--project",
            project_id,
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
            "--preview-sha256",
            preview["preview_sha256"],
            "--yes",
            "--json",
        ],
    )
    assert promo_res.exit_code == 0, promo_res.output
    promoted = json.loads(promo_res.output)
    hub_ws_id = promoted["workspace"]["id"]
    assert promoted["replayed"] is False
    assert promoted["workspace"]["status"] == "exploring"
    assert promoted["workspace"]["accepted_checkpoint_id"] is None

    # Verify promoted checkpoint, artifact hashes, and immutable local_origin!
    hub_cp = promoted["promoted_checkpoints"][0]
    assert hub_cp["sequence"] == 1
    assert hub_cp["local_origin"]["source_checkpoint_id"] == local["cp1"]["id"]
    assert hub_cp["local_origin"]["source_sequence"] == 1
    assert hub_cp["local_origin"]["source_sha256"] == local["cp1"]["manifest_sha256"]
    assert hub_cp["local_origin"]["promoted_by"] == team["alice"]["user"]["id"]
    assert sorted(a["sha256"] for a in hub_cp["artifacts"]) == sorted(
        a["sha256"] for a in local["cp1"]["artifacts"]
    )

    # Verify ORM immutability guard prevents altering checkpoint.local_origin.
    with pytest.raises(ValueError, match="immutable"), database.session(write=True) as db:
        cp_row = db.get(Checkpoint, hub_cp["id"])
        assert cp_row is not None
        cp_row.local_origin = {"tampered": True}
        db.flush()

    # Verify trust preservation on promoted decision & evidence!
    assert len(promoted["promoted_decisions"]) == 1
    assert promoted["promoted_decisions"][0]["accepts_checkpoint"] is False
    assert promoted["promoted_decisions"][0]["author_id"] == team["alice"]["user"]["id"]
    assert "not team-accepted on hub" in promoted["promoted_decisions"][0]["rationale"]

    assert len(promoted["promoted_evidence"]) == 1
    assert promoted["promoted_evidence"][0]["trust"] == "self_reported"
    assert promoted["promoted_evidence"][0]["task_id"] is None
    assert promoted["promoted_evidence"][0]["attempt_id"] is None
    assert promoted["promoted_evidence"][0]["details"]["mapped_agent_id"] == team["agent"]["id"]

    # Verify workspace detail, dedicated promotion read routes, and exploration export!
    ws_detail = client.get(f"/v1/workspaces/{hub_ws_id}", headers=team["alice"]["headers"]).json()
    assert ws_detail["promotion"]["source_workspace_id"] == local["workspace"]["id"]
    assert ws_detail["checkpoints"][0]["local_origin"]["source_checkpoint_id"] == local["cp1"]["id"]

    ws_promo = client.get(
        f"/v1/workspaces/{hub_ws_id}/promotion", headers=team["alice"]["headers"]
    ).json()
    assert ws_promo["promoted"] is True
    assert ws_promo["link"]["workspace_id"] == hub_ws_id
    assert (
        ws_promo["checkpoints"][0]["local_origin"]["source_sha256"]
        == local["cp1"]["manifest_sha256"]
    )

    exported = json.loads(
        client.get(f"/v1/workspaces/{hub_ws_id}/export", headers=team["alice"]["headers"]).content
    )
    assert exported["promotion"]["workspace_id"] == hub_ws_id
    assert exported["checkpoints"][0]["local_origin"]["source_checkpoint_id"] == local["cp1"]["id"]

    # Verify `markov share status` reports 1/2 promoted and 1 unpromoted!
    status_res = runner.invoke(
        cli,
        [
            "share",
            "status",
            "--local-db",
            str(local["db_path"]),
            "--workspace",
            local["workspace"]["id"],
            "--project",
            project_id,
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
            "--json",
        ],
    )
    assert status_res.exit_code == 0, status_res.output
    status = json.loads(status_res.output)
    assert status["linked"] is True
    assert status["local_checkpoints"] == 2
    assert status["promoted_checkpoints"] == 1
    assert len(status["unpromoted_checkpoints"]) == 1
    assert status["unpromoted_checkpoints"][0]["id"] == local["cp2"]["id"]

    # ZERO secret / private-session / unselected-checkpoint leaks on the wire OR in the hub DB!
    forbidden_strings = [
        local["owner_token"],
        local["runner_token"],
        local["enrollment_token"],
        "TOP_SECRET_PRIVATE_MESSAGE_XYZ",
        "PRIVATE_AGENT_INSTRUCTIONS_SECRET",
        "UNSELECTED_CHECKPOINT_CONTENT_SECRET",
    ]
    all_wire = "\n".join(captured_bodies)
    for secret in forbidden_strings:
        assert secret not in all_wire, f"Leaked secret over wire: {secret[:24]}"
        assert secret not in promo_res.output, f"Leaked secret in CLI output: {secret[:24]}"

    hub_db_path = Path(str(database.engine.url.database))
    if hub_db_path.is_file():
        conn = sqlite3.connect(f"file:{hub_db_path}?mode=ro", uri=True)
        try:
            tables = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]
            hub_dump = "\n".join(
                str(row)
                for table in tables
                for row in conn.execute(f"SELECT * FROM {table}").fetchall()
            )
        finally:
            conn.close()
        for secret in forbidden_strings:
            assert secret not in hub_dump, f"Leaked secret into hub DB: {secret[:24]}"


def test_interruption_resume_and_idempotency_conflict(
    client, team, http_server, database, config, tmp_path, monkeypatch
):
    local = build_local_db(tmp_path)
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "resume-config"))
    project_id = team["project"]["id"]
    runner = CliRunner()

    # Subcase A: Network drop AFTER hub commits -> CLI keeps resume key and replays cleanly!
    original_post = MarkovClient.post
    dropped_once = {"done": False}

    def flaky_post(self, path, data=None, *, key=None, timeout=None):
        result = original_post(self, path, data, key=key, timeout=timeout)
        if path.endswith("/promotions") and not dropped_once["done"]:
            dropped_once["done"] = True
            raise ClientError("Simulated mid-flight TCP disconnect", status=0)
        return result

    monkeypatch.setattr(MarkovClient, "post", flaky_post)
    args = [
        "share",
        "promote",
        "--local-db",
        str(local["db_path"]),
        "--workspace",
        local["workspace"]["id"],
        "--checkpoint",
        "c1",
        "--project",
        project_id,
        "--hub-url",
        http_server,
        "--hub-token",
        team["alice"]["token"],
        "--yes",
        "--json",
    ]
    first = runner.invoke(cli, args)
    assert first.exit_code != 0

    # Re-run exact same command WITHOUT manually passing --key -> auto-resumes from share-resume.json!
    second = runner.invoke(cli, args)
    assert second.exit_code == 0, second.output
    resumed_payload = json.loads(second.output)
    assert resumed_payload["reused_resume_key"] is True
    assert resumed_payload["replayed"] is True

    with database.session() as db:
        links = list(
            db.scalars(
                select(PromotionLink).where(
                    PromotionLink.source_workspace_id == local["workspace"]["id"]
                )
            )
        )
        assert len(links) == 1
        hub_cps = list(
            db.scalars(select(Checkpoint).where(Checkpoint.workspace_id == links[0].workspace_id))
        )
        assert len(hub_cps) == 1
        hub_arts = list(
            db.scalars(
                select(ArtifactVersion).where(ArtifactVersion.workspace_id == links[0].workspace_id)
            )
        )
        assert len(hub_arts) == 2

    # Subcase B: True mid-way `in_progress` receipt resume (c1 already promoted, c2 pending)!
    cp1 = make_checkpoint_item(
        source_checkpoint_id="mid-cp-1",
        source_sequence=1,
        title="Part 1",
        summary="First batch.",
        files=[{"path": "a.txt", "content": "alpha\n"}],
        settings=config,
    )
    cp2 = make_checkpoint_item(
        source_checkpoint_id="mid-cp-2",
        source_sequence=2,
        title="Part 2",
        summary="Second batch.",
        files=[{"path": "b.txt", "content": "beta\n"}],
        settings=config,
    )
    # First promote ONLY cp1 with key1 to establish workspace + link + cp1 cleanly.
    bundle1 = make_bundle(
        source_instance_id="local:midway",
        source_workspace_id="localws-midway",
        checkpoints=[cp1],
        unselected_checkpoints=1,
        settings=config,
    )
    p1 = client.post(
        f"/v1/projects/{project_id}/promotions/preview",
        headers=team["alice"]["headers"],
        json=bundle1,
    ).json()
    r1 = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**team["alice"]["headers"], "Idempotency-Key": "midway-setup-key-1"},
        json={**bundle1, "preview_sha256": p1["preview_sha256"]},
    ).json()
    link_id = r1["link"]["id"]
    ws_id = r1["workspace"]["id"]

    # Now simulate an interrupted `in_progress` receipt for the FULL [cp1, cp2] bundle!
    full_bundle = make_bundle(
        source_instance_id="local:midway",
        source_workspace_id="localws-midway",
        checkpoints=[cp1, cp2],
        unselected_checkpoints=0,
        settings=config,
    )
    full_preview_hash = bundle_preview_sha256(
        project_id, PromotionBundle.model_validate(full_bundle)
    )
    resume_key = "midway-interrupted-key-2"
    with database.session(write=True) as db:
        db.add(
            PromotionReceipt(
                tenant_id=team["project"]["tenant_id"],
                project_id=project_id,
                promoter_id=team["alice"]["user"]["id"],
                idempotency_key=resume_key,
                link_id=link_id,
                workspace_id=ws_id,
                payload_sha256=full_preview_hash,
                status="in_progress",
                summary={},
            )
        )

    resumed_resp = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**team["alice"]["headers"], "Idempotency-Key": resume_key},
        json={**full_bundle, "preview_sha256": full_preview_hash},
    )
    assert resumed_resp.status_code == 201, resumed_resp.text
    resumed_data = resumed_resp.json()
    assert resumed_data["resumed"] is True
    assert resumed_data["replayed"] is False
    assert len(resumed_data["skipped_checkpoints"]) == 1
    assert resumed_data["skipped_checkpoints"][0]["source_checkpoint_id"] == "mid-cp-1"
    assert len(resumed_data["promoted_checkpoints"]) == 1
    assert resumed_data["promoted_checkpoints"][0]["sequence"] == 2
    assert (
        resumed_data["promoted_checkpoints"][0]["local_origin"]["source_checkpoint_id"]
        == "mid-cp-2"
    )
    assert resumed_data["receipt"]["status"] == "completed"

    with database.session() as db:
        all_cps = list(
            db.scalars(
                select(Checkpoint)
                .where(Checkpoint.workspace_id == ws_id)
                .order_by(Checkpoint.sequence)
            )
        )
        assert [c.sequence for c in all_cps] == [1, 2]
        all_arts = list(
            db.scalars(
                select(ArtifactVersion)
                .where(ArtifactVersion.workspace_id == ws_id)
                .order_by(ArtifactVersion.path)
            )
        )
        assert [a.path for a in all_arts] == ["a.txt", "b.txt"]
        assert all_arts[0].sha256 == sha256(b"alpha\n")
        assert all_arts[1].sha256 == sha256(b"beta\n")

    # Subcase C: Reusing resume_key with a different payload -> 409 IDEMPOTENCY_CONFLICT!
    changed_bundle = {**full_bundle, "title": "Different title on same key"}
    changed_hash = bundle_preview_sha256(project_id, PromotionBundle.model_validate(changed_bundle))
    conflict_resp = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**team["alice"]["headers"], "Idempotency-Key": resume_key},
        json={**changed_bundle, "preview_sha256": changed_hash},
    )
    assert conflict_resp.status_code == 409, conflict_resp.text
    assert conflict_resp.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_incremental_promotion_appends_only_new_checkpoint(
    client, team, http_server, database, tmp_path, monkeypatch
):
    local = build_local_db(tmp_path)
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "inc-config"))
    project_id = team["project"]["id"]
    runner = CliRunner()

    # Step 1: Promote ONLY c1 initially.
    r1 = runner.invoke(
        cli,
        [
            "share",
            "promote",
            "--local-db",
            str(local["db_path"]),
            "--workspace",
            local["workspace"]["id"],
            "--checkpoint",
            "c1",
            "--project",
            project_id,
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
            "--yes",
            "--json",
        ],
    )
    assert r1.exit_code == 0, r1.output
    first = json.loads(r1.output)
    hub_ws_id = first["workspace"]["id"]
    hub_cp1_id = first["promoted_checkpoints"][0]["id"]

    # Step 2: Publish a new checkpoint c3 locally!
    local_db = Database(local["cfg"].database_url)
    try:
        with TestClient(
            create_app(local["cfg"], local_db, migrate=False), headers={"X-Markov-Client": "web"}
        ) as local_client:
            d3 = local_client.post(
                f"/v1/workspaces/{local['workspace']['id']}/checkpoint-drafts",
                headers=local["owner"]["headers"],
                json={
                    "title": "Error estimator v3",
                    "summary": "Added 3D tetrahedron benchmark.",
                    "files": [
                        {
                            "path": "analysis.py",
                            "content": "def estimate_error(x):\n    return abs(x) * 0.50\n",
                            "kind": "code",
                        }
                    ],
                },
            ).json()["draft"]
            cp3 = local_client.post(
                f"/v1/checkpoint-drafts/{d3['id']}/publish",
                headers=local["owner"]["headers"],
                json={"manifest_sha256": d3["manifest_sha256"]},
            ).json()
    finally:
        local_db.close()

    # Step 3: Preview with c1 + c3 -> c1 must be already_promoted, ONLY c3 included!
    prev2 = runner.invoke(
        cli,
        [
            "share",
            "preview",
            "--local-db",
            str(local["db_path"]),
            "--workspace",
            local["workspace"]["id"],
            "--checkpoint",
            "c1",
            "--checkpoint",
            "c3",
            "--project",
            project_id,
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
            "--json",
        ],
    )
    assert prev2.exit_code == 0, prev2.output
    preview2 = json.loads(prev2.output)
    assert preview2["target_exploration"]["action"] == "append"
    assert preview2["target_exploration"]["workspace_id"] == hub_ws_id
    assert len(preview2["already_promoted"]["checkpoints"]) == 1
    assert preview2["already_promoted"]["checkpoints"][0]["hub_checkpoint_id"] == hub_cp1_id
    assert len(preview2["included"]["checkpoints"]) == 1
    assert preview2["included"]["checkpoints"][0]["source_checkpoint_id"] == cp3["id"]

    # Step 4: Promote c1 + c3 -> attaches to SAME hub workspace, skips c1, appends ONLY c3!
    r2 = runner.invoke(
        cli,
        [
            "share",
            "promote",
            "--local-db",
            str(local["db_path"]),
            "--workspace",
            local["workspace"]["id"],
            "--checkpoint",
            "c1",
            "--checkpoint",
            "c3",
            "--project",
            project_id,
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
            "--yes",
            "--json",
        ],
    )
    assert r2.exit_code == 0, r2.output
    second = json.loads(r2.output)
    assert second["workspace"]["id"] == hub_ws_id
    assert second["link"]["id"] == first["link"]["id"]
    assert len(second["skipped_checkpoints"]) == 1
    assert len(second["promoted_checkpoints"]) == 1
    hub_cp2 = second["promoted_checkpoints"][0]
    assert hub_cp2["sequence"] == 2
    assert hub_cp2["parent_id"] == hub_cp1_id
    assert hub_cp2["local_origin"]["source_checkpoint_id"] == cp3["id"]
    assert hub_cp2["local_origin"]["source_sequence"] == 3

    with database.session() as db:
        total_cps = db.scalar(
            select(func.count(Checkpoint.id)).where(Checkpoint.workspace_id == hub_ws_id)
        )
        assert total_cps == 2


def test_promotion_authorization_boundaries(client, team, config):
    project_id = team["project"]["id"]
    alice_headers = team["alice"]["headers"]
    bob_headers = team["bob"]["headers"]
    charlie = register(client, "charlie")  # Outsider!

    bundle = make_bundle(source_workspace_id="localws-authz", settings=config)
    preview = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=alice_headers, json=bundle
    ).json()
    promoted = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": "promo-authz-001"},
        json={**bundle, "preview_sha256": preview["preview_sha256"]},
    ).json()
    ws_id = promoted["workspace"]["id"]

    # 1. Outsider gets 404 on every promotion route!
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions/preview",
            headers=charlie["headers"],
            json=bundle,
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions",
            headers={**charlie["headers"], "Idempotency-Key": "charlie-try-001"},
            json={**bundle, "preview_sha256": preview["preview_sha256"]},
        ).status_code
        == 404
    )
    assert (
        client.get(f"/v1/projects/{project_id}/promotions", headers=charlie["headers"]).status_code
        == 404
    )
    assert (
        client.get(f"/v1/workspaces/{ws_id}/promotion", headers=charlie["headers"]).status_code
        == 404
    )

    # 2. Runner credential gets 403 on every promotion route!
    enr = client.post(f"/v1/agents/{team['agent']['id']}/enrollments", headers=alice_headers).json()
    runner_tok = client.post(
        "/v1/runners/enroll",
        headers=alice_headers,
        json={
            "enrollment_token": enr["enrollment_token"],
            "name": "Authz runner",
            "platform": "Linux",
            "adapter": "openai",
        },
    ).json()["token"]
    runner_headers = {"Authorization": f"Bearer {runner_tok}"}
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions/preview", headers=runner_headers, json=bundle
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions",
            headers={**runner_headers, "Idempotency-Key": "runner-try-001"},
            json={**bundle, "preview_sha256": preview["preview_sha256"]},
        ).status_code
        == 403
    )
    assert (
        client.get(f"/v1/projects/{project_id}/promotions", headers=runner_headers).status_code
        == 403
    )
    assert (
        client.get(f"/v1/workspaces/{ws_id}/promotion", headers=runner_headers).status_code == 403
    )

    # 3. MCP client gets 403 on every promotion route!
    mcp_headers = {**alice_headers, "X-Markov-Client": "mcp"}
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions/preview", headers=mcp_headers, json=bundle
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions",
            headers={**mcp_headers, "Idempotency-Key": "mcp-try-001"},
            json={**bundle, "preview_sha256": preview["preview_sha256"]},
        ).status_code
        == 403
    )
    assert (
        client.get(f"/v1/projects/{project_id}/promotions", headers=mcp_headers).status_code == 403
    )
    assert client.get(f"/v1/workspaces/{ws_id}/promotion", headers=mcp_headers).status_code == 403

    # 4. Restricted promoted workspace must NOT leak to Bob via project promotion listing!
    restricted_bundle = make_bundle(source_workspace_id="localws-restricted", settings=config)
    restricted_bundle["visibility"] = "restricted"
    r_prev = client.post(
        f"/v1/projects/{project_id}/promotions/preview",
        headers=alice_headers,
        json=restricted_bundle,
    ).json()
    r_exec = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": "promo-restricted-001"},
        json={**restricted_bundle, "preview_sha256": r_prev["preview_sha256"]},
    ).json()
    restricted_ws_id = r_exec["workspace"]["id"]
    bob_links = client.get(f"/v1/projects/{project_id}/promotions", headers=bob_headers).json()
    assert all(link["workspace_id"] != restricted_ws_id for link in bob_links)
    assert (
        client.get(f"/v1/workspaces/{restricted_ws_id}/promotion", headers=bob_headers).status_code
        == 404
    )

    # 5. Archived hub exploration rejects incremental promotion with 409!
    ws_current = client.get(f"/v1/workspaces/{ws_id}", headers=alice_headers).json()["workspace"]
    archived = client.patch(
        f"/v1/workspaces/{ws_id}",
        headers={**alice_headers, "If-Match": str(ws_current["version"])},
        json={"status": "archived"},
    )
    assert archived.status_code == 200, archived.text

    inc_bundle = make_bundle(
        source_workspace_id="localws-authz",
        checkpoints=[
            make_checkpoint_item(
                source_checkpoint_id="localcp-authz-2",
                source_sequence=2,
                title="After archive",
                summary="Should be refused.",
                files=[{"path": "after.md", "content": "nope\n"}],
                settings=config,
            )
        ],
        settings=config,
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions/preview",
            headers=alice_headers,
            json=inc_bundle,
        ).status_code
        == 409
    )
    inc_hash = bundle_preview_sha256(project_id, PromotionBundle.model_validate(inc_bundle))
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions",
            headers={**alice_headers, "Idempotency-Key": "promo-archived-001"},
            json={**inc_bundle, "preview_sha256": inc_hash},
        ).status_code
        == 409
    )

    # 6. Removed project member (Bob) gets 404 on every promotion route!
    client.delete(
        f"/v1/projects/{project_id}/members/{team['bob']['user']['id']}",
        headers=alice_headers,
    ).raise_for_status()
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions/preview", headers=bob_headers, json=bundle
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions",
            headers={**bob_headers, "Idempotency-Key": "bob-removed-001"},
            json={**bundle, "preview_sha256": preview["preview_sha256"]},
        ).status_code
        == 404
    )
    assert (
        client.get(f"/v1/projects/{project_id}/promotions", headers=bob_headers).status_code == 404
    )
    assert client.get(f"/v1/workspaces/{ws_id}/promotion", headers=bob_headers).status_code == 404


def test_cli_human_table_rendering_and_hub_workspace_status(
    client, team, http_server, tmp_path, monkeypatch
):
    local = build_local_db(tmp_path)
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "table-cli"))
    project_id = team["project"]["id"]
    runner = CliRunner()

    prev_table = runner.invoke(
        cli,
        [
            "share",
            "preview",
            "--local-db",
            str(local["db_path"]),
            "--workspace",
            local["workspace"]["id"],
            "--checkpoint",
            "c1",
            "--title",
            "Bracket [v2] safe title",
            "--include-decisions",
            "--include-evidence",
            "--map-agent",
            f"local-mesher={team['agent']['handle']}",
            "--project",
            project_id,
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
        ],
    )
    assert prev_table.exit_code == 0, prev_table.output
    assert "Promotion preview" in prev_table.output
    assert "Excluded (never transmitted)" in prev_table.output

    promo_table = runner.invoke(
        cli,
        [
            "share",
            "promote",
            "--local-db",
            str(local["db_path"]),
            "--workspace",
            local["workspace"]["id"],
            "--checkpoint",
            "c1",
            "--title",
            "Bracket [v2] safe title",
            "--project",
            project_id,
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
            "--yes",
        ],
    )
    assert promo_table.exit_code == 0, promo_table.output
    assert "Promotion completed." in promo_table.output

    links = client.get(
        f"/v1/projects/{project_id}/promotions", headers=team["alice"]["headers"]
    ).json()
    hub_ws_id = links[0]["workspace_id"]

    status_local = runner.invoke(
        cli,
        [
            "share",
            "status",
            "--local-db",
            str(local["db_path"]),
            "--workspace",
            local["workspace"]["id"],
            "--project",
            project_id,
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
        ],
    )
    assert status_local.exit_code == 0, status_local.output
    assert "Local-to-group promotion status" in status_local.output

    status_hub = runner.invoke(
        cli,
        [
            "share",
            "status",
            "--hub-workspace",
            hub_ws_id,
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
        ],
    )
    assert status_hub.exit_code == 0, status_hub.output
    assert hub_ws_id in status_hub.output


def test_migration_0018_upgrade_and_downgrade(tmp_path):
    db = Database(f"sqlite:///{tmp_path / 'mig18.db'}")
    try:
        cfg = migration_config()
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0017")
            command.upgrade(cfg, "0018")
            tables = {
                row[0]
                for row in conn.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            assert "promotion_links" in tables
            assert "promotion_receipts" in tables
            cp_cols = {
                row[1] for row in conn.exec_driver_sql("PRAGMA table_info(checkpoints)").fetchall()
            }
            assert "local_origin" in cp_cols
            ev_cols = {
                row[1]: row[3]
                for row in conn.exec_driver_sql("PRAGMA table_info(evidence)").fetchall()
            }
            # notnull == 0 means nullable!
            assert ev_cols["task_id"] == 0
            assert ev_cols["attempt_id"] == 0

            # Seed populated promoted rows (including NULL task_id/attempt_id evidence)
            # to verify downgrade handles live promoted data cleanly.
            conn.exec_driver_sql(
                "INSERT INTO users (id, created_at, email, handle, name, password_hash, active) "
                "VALUES ('u1', 1.0, 'u1@example.org', 'u1', 'U1', 'hash', 1)"
            )
            conn.exec_driver_sql(
                "INSERT INTO teams (id, created_at, name, owner_id) VALUES ('t1', 1.0, 'T1', 'u1')"
            )
            conn.exec_driver_sql(
                "INSERT INTO projects (id, created_at, tenant_id, name, description, repository, owner_id, color) "
                "VALUES ('p1', 1.0, 't1', 'P1', '', '', 'u1', 'sage')"
            )
            conn.exec_driver_sql(
                "INSERT INTO workspaces (id, created_at, tenant_id, project_id, title, goal, owner_id, "
                "status, visibility, member_ids, tags, version, checkpoint_seq, updated_at) "
                "VALUES ('w1', 1.0, 't1', 'p1', 'W1', 'G1', 'u1', 'exploring', 'project', '[]', '[]', 1, 1, 1.0)"
            )
            conn.exec_driver_sql(
                "INSERT INTO checkpoints (id, created_at, tenant_id, project_id, workspace_id, sequence, "
                "title, summary, author_id, manifest, manifest_sha256, local_origin) "
                "VALUES ('cp1', 1.0, 't1', 'p1', 'w1', 1, 'C1', 'S1', 'u1', '{}', "
                "'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', "
                '\'{"source_instance_id":"local:1"}\')'
            )
            conn.exec_driver_sql(
                "INSERT INTO evidence (id, created_at, tenant_id, project_id, workspace_id, checkpoint_id, "
                "task_id, attempt_id, kind, trust, details, sha256) "
                "VALUES ('ev1', 1.0, 't1', 'p1', 'w1', 'cp1', NULL, NULL, 'model_analysis', "
                "'self_reported', '{}', 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb')"
            )
            conn.exec_driver_sql(
                "INSERT INTO promotion_links (id, created_at, tenant_id, project_id, workspace_id, "
                "promoter_id, source_instance_id, source_workspace_id, agent_map, "
                "promoted_checkpoint_map, promoted_decision_map, promoted_evidence_map, updated_at) "
                "VALUES ('pl1', 1.0, 't1', 'p1', 'w1', 'u1', 'local:1', 'lw1', '{}', '{\"lcp1\":\"cp1\"}', '{}', '{}', 1.0)"
            )
            conn.exec_driver_sql(
                "INSERT INTO promotion_receipts (id, created_at, tenant_id, project_id, promoter_id, "
                "idempotency_key, link_id, workspace_id, payload_sha256, status, summary, updated_at) "
                "VALUES ('pr1', 1.0, 't1', 'p1', 'u1', 'key-00001', 'pl1', 'w1', "
                "'cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc', 'completed', '{}', 1.0)"
            )

            command.downgrade(cfg, "0017")
            tables_after_down = {
                row[0]
                for row in conn.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            assert "promotion_links" not in tables_after_down
            assert "promotion_receipts" not in tables_after_down
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []

            command.upgrade(cfg, "0018")
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
    finally:
        db.close()
