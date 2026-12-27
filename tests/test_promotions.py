"""Integration, CLI, security, resume, incremental, and migration tests for Issue #83."""

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from conftest import register
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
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
    Evidence,
    Project,
    PromotionLink,
    PromotionReceipt,
    Workspace,
)
from markov.promotions import PromotionBundle, bundle_payload_sha256
from markov.schemas import Snapshot, SnapshotFile
from markov.security import canonical_hash, sha256
from markov.share_cli import _resolve_local_db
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

    # Preview hash is bound to the target project_id (cannot replay into a second project),
    # and referencing Project 1's agent ID in Project 2 returns 404.
    other_project = client.post(
        "/v1/projects",
        headers=headers,
        json={"tenant_id": team["alice"]["team"]["id"], "name": "Other project"},
    ).json()
    cross_agent = client.post(
        f"/v1/projects/{other_project['id']}/promotions",
        headers={**headers, "Idempotency-Key": "promo-cross-agent-1"},
        json={**bundle, "preview_sha256": preview["preview_sha256"]},
    )
    assert cross_agent.status_code == 404, cross_agent.text

    plain_bundle = make_bundle(source_workspace_id="localws-cross-proj", settings=config)
    plain_preview = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=plain_bundle
    ).json()
    cross = client.post(
        f"/v1/projects/{other_project['id']}/promotions",
        headers={**headers, "Idempotency-Key": "promo-cross-proj-1"},
        json={**plain_bundle, "preview_sha256": plain_preview["preview_sha256"]},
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
    full_preview = client.post(
        f"/v1/projects/{project_id}/promotions/preview",
        headers=team["alice"]["headers"],
        json=full_bundle,
    ).json()
    full_payload_hash = bundle_payload_sha256(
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
                payload_sha256=full_payload_hash,
                status="in_progress",
                summary={"preview_sha256": full_preview["preview_sha256"]},
            )
        )

    resumed_resp = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**team["alice"]["headers"], "Idempotency-Key": resume_key},
        json={**full_bundle, "preview_sha256": full_preview["preview_sha256"]},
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
    changed_prev = client.post(
        f"/v1/projects/{project_id}/promotions/preview",
        headers=team["alice"]["headers"],
        json=changed_bundle,
    ).json()
    conflict_resp = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**team["alice"]["headers"], "Idempotency-Key": resume_key},
        json={**changed_bundle, "preview_sha256": changed_prev["preview_sha256"]},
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
    inc_hash = bundle_payload_sha256(project_id, PromotionBundle.model_validate(inc_bundle))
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


def test_migration_0020_upgrade_and_downgrade(tmp_path):
    db = Database(f"sqlite:///{tmp_path / 'mig20.db'}")
    try:
        cfg = migration_config()
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0019")
            command.upgrade(cfg, "0020")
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

            command.downgrade(cfg, "0019")
            tables_after_down = {
                row[0]
                for row in conn.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            assert "promotion_links" not in tables_after_down
            assert "promotion_receipts" not in tables_after_down
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []

            command.upgrade(cfg, "0020")
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
    finally:
        db.close()


def test_h1_provenance_conflict_rejected_on_already_promoted_records(client, team, config):
    """H1: Resubmitting an already-promoted source ID with altered manifest/sequence/content -> 409 PROVENANCE_CONFLICT."""
    project_id = team["project"]["id"]
    headers = team["alice"]["headers"]

    cp_a = make_checkpoint_item(
        source_checkpoint_id="h1-cp-same-id",
        source_sequence=1,
        title="Original A",
        summary="Original manifest A.",
        files=[{"path": "a.md", "content": "version A\n"}],
        settings=config,
    )
    ev_a_details = {"model": "local-a", "duration_seconds": 1.0}
    bundle_a = make_bundle(
        source_instance_id="local:h1-inst",
        source_workspace_id="localws-h1",
        checkpoints=[cp_a],
        decisions=[
            {
                "source_decision_id": "h1-dec-1",
                "source_checkpoint_id": "h1-cp-same-id",
                "title": "Decision A",
                "rationale": "Original rationale A.",
            }
        ],
        evidence=[
            {
                "source_evidence_id": "h1-ev-1",
                "source_checkpoint_id": "h1-cp-same-id",
                "kind": "model_analysis",
                "trust": "self_reported",
                "title": "Ev A",
                "summary": "Summary A",
                "details": ev_a_details,
                "source_sha256": canonical_hash(ev_a_details),
            }
        ],
        settings=config,
    )
    prev_a = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=bundle_a
    )
    assert prev_a.status_code == 200, prev_a.text
    exec_a = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**headers, "Idempotency-Key": "h1-initial-001"},
        json={**bundle_a, "preview_sha256": prev_a.json()["preview_sha256"]},
    )
    assert exec_a.status_code == 201, exec_a.text

    # 1. Valid differing manifest B under the SAME source_checkpoint_id -> 409 PROVENANCE_CONFLICT!
    cp_b = make_checkpoint_item(
        source_checkpoint_id="h1-cp-same-id",
        source_sequence=1,
        title="Mutated B",
        summary="Valid differing manifest B.",
        files=[{"path": "a.md", "content": "version B\n"}],
        settings=config,
    )
    bundle_b = make_bundle(
        source_instance_id="local:h1-inst",
        source_workspace_id="localws-h1",
        checkpoints=[cp_b],
        settings=config,
    )
    prev_b = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=bundle_b
    )
    assert prev_b.status_code == 409, prev_b.text
    assert prev_b.json()["error"]["code"] == "PROVENANCE_CONFLICT"

    exec_b = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**headers, "Idempotency-Key": "h1-conflict-cp-1"},
        json={**bundle_b, "preview_sha256": "a" * 64},
    )
    assert exec_b.status_code == 409, exec_b.text
    assert exec_b.json()["error"]["code"] == "PROVENANCE_CONFLICT"

    # 2. Same manifest hash but altered source_sequence -> 409 PROVENANCE_CONFLICT!
    cp_seq = {**cp_a, "source_sequence": 2}
    bundle_seq = make_bundle(
        source_instance_id="local:h1-inst",
        source_workspace_id="localws-h1",
        checkpoints=[cp_seq],
        settings=config,
    )
    prev_seq = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=bundle_seq
    )
    assert prev_seq.status_code == 409, prev_seq.text
    assert prev_seq.json()["error"]["code"] == "PROVENANCE_CONFLICT"

    # 3. Altered decision under same source_decision_id -> 409 PROVENANCE_CONFLICT!
    bundle_dec = make_bundle(
        source_instance_id="local:h1-inst",
        source_workspace_id="localws-h1",
        checkpoints=[cp_a],
        decisions=[
            {
                "source_decision_id": "h1-dec-1",
                "source_checkpoint_id": "h1-cp-same-id",
                "title": "Decision A",
                "rationale": "Tampered rationale B.",
            }
        ],
        settings=config,
    )
    prev_dec = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=bundle_dec
    )
    assert prev_dec.status_code == 409, prev_dec.text
    assert prev_dec.json()["error"]["code"] == "PROVENANCE_CONFLICT"

    # 4. Altered evidence under same source_evidence_id -> 409 PROVENANCE_CONFLICT!
    ev_b_details = {"model": "local-b", "duration_seconds": 9.9}
    bundle_ev = make_bundle(
        source_instance_id="local:h1-inst",
        source_workspace_id="localws-h1",
        checkpoints=[cp_a],
        evidence=[
            {
                "source_evidence_id": "h1-ev-1",
                "source_checkpoint_id": "h1-cp-same-id",
                "kind": "model_analysis",
                "trust": "self_reported",
                "title": "Ev A",
                "summary": "Summary A",
                "details": ev_b_details,
                "source_sha256": canonical_hash(ev_b_details),
            }
        ],
        settings=config,
    )
    prev_ev = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=bundle_ev
    )
    assert prev_ev.status_code == 409, prev_ev.text
    assert prev_ev.json()["error"]["code"] == "PROVENANCE_CONFLICT"


def test_h2_project_lock_uses_postgresql_for_no_key_update():
    """H2: Verify PostgreSQL SQL compiles to FOR NO KEY UPDATE (never FOR UPDATE)."""
    stmt = (
        select(Project)
        .where(Project.id == "proj1")
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    compiled = str(stmt.compile(dialect=postgresql.dialect()))
    assert "FOR NO KEY UPDATE" in compiled
    assert "FOR UPDATE" not in compiled


def test_h2_postgresql_concurrent_promotion_and_checkpoint_publish_no_deadlock(
    client, team, database, config
):
    """H2: Concurrent promotion and ordinary checkpoint publication must not deadlock (40P01) on PostgreSQL."""
    if database.sqlite:
        pytest.skip("SQLite serializes write transactions with BEGIN IMMEDIATE.")

    from markov.promotions import PromotionExecute, execute_promotion, preview_promotion
    from markov.snapshots import create_draft, publish_draft

    project_id = team["project"]["id"]
    alice_id = team["alice"]["user"]["id"]

    # Seed initial linked promotion exploration.
    cp1 = make_checkpoint_item(
        source_checkpoint_id="pg-cp-1",
        source_sequence=1,
        title="PG initial",
        summary="Seed link.",
        files=[{"path": "seed.md", "content": "seed\n"}],
        settings=config,
    )
    b1 = make_bundle(
        source_instance_id="local:pg-conc",
        source_workspace_id="localws-pg-conc",
        checkpoints=[cp1],
        settings=config,
    )
    p1 = client.post(
        f"/v1/projects/{project_id}/promotions/preview",
        headers=team["alice"]["headers"],
        json=b1,
    ).json()
    r1 = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**team["alice"]["headers"], "Idempotency-Key": "pg-seed-001"},
        json={**b1, "preview_sha256": p1["preview_sha256"]},
    ).json()
    linked_ws_id = r1["workspace"]["id"]
    sibling_ws_id = team["workspace"]["id"]

    errors: list[BaseException] = []
    for round_idx in range(5):
        cp_next = make_checkpoint_item(
            source_checkpoint_id=f"pg-cp-next-{round_idx}",
            source_sequence=round_idx + 2,
            title=f"PG promo {round_idx}",
            summary="Incremental promotion during concurrent checkpoint publish.",
            files=[{"path": f"p{round_idx}.md", "content": f"promo {round_idx}\n"}],
            settings=config,
        )
        inc_bundle = make_bundle(
            source_instance_id="local:pg-conc",
            source_workspace_id="localws-pg-conc",
            checkpoints=[cp_next],
            settings=config,
        )
        with database.session() as db:
            prev = preview_promotion(
                db, alice_id, project_id, PromotionBundle.model_validate(inc_bundle), config, "cli"
            )
        with database.session(write=True) as db:
            draft, _ = create_draft(
                db,
                alice_id,
                sibling_ws_id,
                Snapshot(
                    title=f"Ordinary publish {round_idx}",
                    summary="Concurrent ordinary publish.",
                    files=[SnapshotFile(path=f"o{round_idx}.md", content=f"ord {round_idx}\n")],
                ),
                config,
            )
            draft_id, draft_hash = draft.id, draft.manifest_sha256

        barrier = threading.Barrier(2)

        def run_promo(b=inc_bundle, h=prev["preview_sha256"], idx=round_idx, br=barrier) -> None:
            try:
                br.wait(timeout=5)
                with database.session(write=True) as db:
                    execute_promotion(
                        db,
                        alice_id,
                        project_id,
                        PromotionExecute.model_validate({**b, "preview_sha256": h}),
                        f"pg-promo-round-{idx}",
                        config,
                        "cli",
                    )
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        def run_ordinary(d_id=draft_id, d_hash=draft_hash, br=barrier) -> None:
            try:
                br.wait(timeout=5)
                with database.session(write=True) as db:
                    publish_draft(db, alice_id, d_id, d_hash, False, config)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        t1 = threading.Thread(target=run_promo)
        t2 = threading.Thread(target=run_ordinary)
        t1.start()
        t2.start()
        t1.join(timeout=20)
        t2.join(timeout=20)
        assert not t1.is_alive() and not t2.is_alive()
        assert errors == [], f"Deadlock or error in round {round_idx}: {errors}"

    with database.session() as db:
        assert (
            db.scalar(
                select(func.count(Checkpoint.id)).where(Checkpoint.workspace_id == linked_ws_id)
            )
            == 6
        )


def test_h3_preview_hash_binds_execution_plan_and_completed_replay_survives_later_changes(
    client, team, config
):
    """H3: Two members previewing `create` concurrently -> second gets 409 PREVIEW_MISMATCH;
    completed receipt replay still succeeds after later hub state changes."""
    project_id = team["project"]["id"]
    alice_headers = team["alice"]["headers"]
    bob_headers = team["bob"]["headers"]

    bundle = make_bundle(
        source_instance_id="local:h3-race",
        source_workspace_id="localws-h3-race",
        settings=config,
    )
    alice_prev = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=alice_headers, json=bundle
    ).json()
    bob_prev = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=bob_headers, json=bundle
    ).json()
    assert alice_prev["target_exploration"]["action"] == "create"
    assert bob_prev["target_exploration"]["action"] == "create"

    # Alice executes first -> creates hub workspace + PromotionLink.
    alice_exec = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": "h3-alice-create-1"},
        json={**bundle, "preview_sha256": alice_prev["preview_sha256"]},
    )
    assert alice_exec.status_code == 201, alice_exec.text
    hub_ws_id = alice_exec.json()["workspace"]["id"]

    # Bob executes second with his stale `create` preview hash -> MUST fail 409 PREVIEW_MISMATCH
    # instead of silently appending into Alice's newly created workspace!
    bob_exec = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**bob_headers, "Idempotency-Key": "h3-bob-create-1"},
        json={**bundle, "preview_sha256": bob_prev["preview_sha256"]},
    )
    assert bob_exec.status_code == 409, bob_exec.text
    assert bob_exec.json()["error"]["code"] == "PREVIEW_MISMATCH"

    # Even after hub state changes (an ordinary checkpoint published on the linked workspace),
    # replaying Alice's completed Idempotency-Key + exact payload MUST still return her saved receipt!
    draft = client.post(
        f"/v1/workspaces/{hub_ws_id}/checkpoint-drafts",
        headers=alice_headers,
        json={
            "title": "Later hub checkpoint",
            "summary": "Hub state moved on.",
            "files": [{"path": "later.md", "content": "later\n"}],
        },
    ).json()["draft"]
    client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=alice_headers,
        json={"manifest_sha256": draft["manifest_sha256"]},
    ).raise_for_status()

    replay = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": "h3-alice-create-1"},
        json={**bundle, "preview_sha256": alice_prev["preview_sha256"]},
    )
    assert replay.status_code == 201, replay.text
    assert replay.json()["replayed"] is True
    assert replay.json()["workspace"]["id"] == hub_ws_id


def test_h4_cli_preserves_non_alphabetical_manifest_file_order(
    client, team, http_server, tmp_path, monkeypatch
):
    """H4: Local checkpoints with non-alphabetical file order (z.md before a.md) promote with exact hash match."""
    local_db_path = tmp_path / "h4-local.sqlite3"
    local_cfg = Settings(
        _env_file=None,
        database_url=f"sqlite:///{local_db_path}",
        data_dir=tmp_path / "h4-data",
        model_provider="mock",
        embedded_worker=False,
        demo_enabled=False,
    )
    local_db = Database(local_cfg.database_url)
    with TestClient(create_app(local_cfg, local_db), headers={"X-Markov-Client": "web"}) as lc:
        owner = register(lc, "orderowner")
        proj = lc.post(
            "/v1/projects",
            headers=owner["headers"],
            json={"tenant_id": owner["team"]["id"], "name": "Order Lab"},
        ).json()
        ws = lc.post(
            f"/v1/projects/{proj['id']}/workspaces",
            headers=owner["headers"],
            json={"title": "Order study", "goal": "Verify exact manifest file ordering."},
        ).json()
        # Explicitly publish z.md BEFORE a.md (non-alphabetical order, like demo c2!).
        d1 = lc.post(
            f"/v1/workspaces/{ws['id']}/checkpoint-drafts",
            headers=owner["headers"],
            json={
                "title": "Non-alphabetical checkpoint",
                "summary": "Files ordered z.md -> m.py -> a.md.",
                "files": [
                    {"path": "z.md", "content": "# Z first\n"},
                    {"path": "m.py", "content": "print('middle')\n", "kind": "code"},
                    {"path": "a.md", "content": "# A last\n"},
                ],
            },
        ).json()["draft"]
        cp1 = lc.post(
            f"/v1/checkpoint-drafts/{d1['id']}/publish",
            headers=owner["headers"],
            json={"manifest_sha256": d1["manifest_sha256"]},
        ).json()
    local_db.close()

    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "h4-cli"))
    runner = CliRunner()
    prev = runner.invoke(
        cli,
        [
            "share",
            "preview",
            "--local-db",
            str(local_db_path),
            "--workspace",
            ws["id"],
            "--checkpoint",
            "c1",
            "--project",
            team["project"]["id"],
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
            "--json",
        ],
    )
    assert prev.exit_code == 0, prev.output
    preview_data = json.loads(prev.output)
    assert [f["path"] for f in preview_data["included"]["checkpoints"][0]["files"]] == [
        "z.md",
        "m.py",
        "a.md",
    ]
    assert preview_data["included"]["checkpoints"][0]["source_sha256"] == cp1["manifest_sha256"]

    promo = runner.invoke(
        cli,
        [
            "share",
            "promote",
            "--local-db",
            str(local_db_path),
            "--workspace",
            ws["id"],
            "--checkpoint",
            "c1",
            "--project",
            team["project"]["id"],
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
            "--yes",
            "--json",
        ],
    )
    assert promo.exit_code == 0, promo.output
    promoted = json.loads(promo.output)
    hub_cp = promoted["promoted_checkpoints"][0]
    assert [f["path"] for f in hub_cp["manifest"]["files"]] == ["z.md", "m.py", "a.md"]
    assert hub_cp["local_origin"]["source_sha256"] == cp1["manifest_sha256"]


def test_h5_deterministic_map_agent_handle_replays_cleanly_after_lost_201(
    client, team, http_server, database, tmp_path, monkeypatch
):
    """H5: Lost 201 on `--map-agent local-mesher=team-analyst` (new handle) replays with zero conflict or second receipt."""
    local = build_local_db(tmp_path)
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "h5-cli"))
    project_id = team["project"]["id"]
    runner = CliRunner()

    original_post = MarkovClient.post
    dropped = {"once": False}

    def drop_201_once(self, path, data=None, *, key=None, timeout=None):
        result = original_post(self, path, data, key=key, timeout=timeout)
        if path.endswith("/promotions") and not dropped["once"]:
            dropped["once"] = True
            raise ClientError("Simulated lost HTTP 201 after hub commit", status=0)
        return result

    monkeypatch.setattr(MarkovClient, "post", drop_201_once)

    cmd = [
        "share",
        "promote",
        "--local-db",
        str(local["db_path"]),
        "--workspace",
        local["workspace"]["id"],
        "--checkpoint",
        "c1",
        "--include-evidence",
        "--map-agent",
        "local-mesher=team-analyst",
        "--project",
        project_id,
        "--hub-url",
        http_server,
        "--hub-token",
        team["alice"]["token"],
        "--yes",
        "--json",
    ]
    first = runner.invoke(cli, cmd)
    assert first.exit_code != 0

    # Re-run exact identical CLI command after `@team-analyst` was already created by Run 1!
    second = runner.invoke(cli, cmd)
    assert second.exit_code == 0, second.output
    replayed = json.loads(second.output)
    assert replayed["reused_resume_key"] is True
    assert replayed["replayed"] is True

    with database.session() as db:
        receipts = list(
            db.scalars(
                select(PromotionReceipt).where(
                    PromotionReceipt.project_id == project_id,
                    PromotionReceipt.promoter_id == team["alice"]["user"]["id"],
                )
            )
        )
        assert len(receipts) == 1
        team_analysts = list(
            db.scalars(
                select(Agent).where(Agent.project_id == project_id, Agent.handle == "team-analyst")
            )
        )
        assert len(team_analysts) == 1
        assert team_analysts[0].owner_id == team["alice"]["user"]["id"]
        assert team_analysts[0].policy == "manual"


def test_m1_decision_supersession_preserved_in_brief_and_task_manifest(
    client, team, http_server, tmp_path, monkeypatch
):
    """M1: Promoting an effective + superseded decision pair preserves supersedes_id in Hub Brief & task manifest."""
    local_db_path = tmp_path / "m1-local.sqlite3"
    local_cfg = Settings(
        _env_file=None,
        database_url=f"sqlite:///{local_db_path}",
        data_dir=tmp_path / "m1-data",
        model_provider="mock",
        embedded_worker=False,
        demo_enabled=False,
    )
    local_db = Database(local_cfg.database_url)
    with TestClient(create_app(local_cfg, local_db), headers={"X-Markov-Client": "web"}) as lc:
        owner = register(lc, "decowner")
        proj = lc.post(
            "/v1/projects",
            headers=owner["headers"],
            json={"tenant_id": owner["team"]["id"], "name": "Decision Lab"},
        ).json()
        ws = lc.post(
            f"/v1/projects/{proj['id']}/workspaces",
            headers=owner["headers"],
            json={"title": "Solver choice", "goal": "Record superseded and effective choices."},
        ).json()
        d1 = lc.post(
            f"/v1/workspaces/{ws['id']}/checkpoint-drafts",
            headers=owner["headers"],
            json={
                "title": "Solver notes",
                "summary": "Comparing direct vs iterative solvers.",
                "files": [{"path": "solver.md", "content": "# Solver\nGMRES vs LU\n"}],
            },
        ).json()["draft"]
        cp1 = lc.post(
            f"/v1/checkpoint-drafts/{d1['id']}/publish",
            headers=owner["headers"],
            json={"manifest_sha256": d1["manifest_sha256"]},
        ).json()
        dec1 = lc.post(
            f"/v1/workspaces/{ws['id']}/decisions",
            headers=owner["headers"],
            json={
                "checkpoint_id": cp1["id"],
                "title": "Use direct LU",
                "rationale": "Simple initial baseline.",
            },
        ).json()
        dec2 = lc.post(
            f"/v1/workspaces/{ws['id']}/decisions",
            headers=owner["headers"],
            json={
                "checkpoint_id": cp1["id"],
                "title": "Switch to preconditioned GMRES",
                "rationale": "LU ran out of memory above 1M unknowns.",
                "supersedes_id": dec1["id"],
            },
        ).json()
    local_db.close()

    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "m1-cli"))
    runner = CliRunner()
    res = runner.invoke(
        cli,
        [
            "share",
            "promote",
            "--local-db",
            str(local_db_path),
            "--workspace",
            ws["id"],
            "--checkpoint",
            "c1",
            "--include-decisions",
            "--project",
            team["project"]["id"],
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
            "--yes",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    promoted = json.loads(res.output)
    hub_ws_id = promoted["workspace"]["id"]
    hub_cp_id = promoted["promoted_checkpoints"][0]["id"]
    hub_dec1_id = promoted["link"]["promoted_decision_map"][dec1["id"]]
    hub_dec2_id = promoted["link"]["promoted_decision_map"][dec2["id"]]

    # Verify Hub Exploration Brief shows ONLY dec2 as in_effect and dec1 as superseded!
    brief = client.get(f"/v1/workspaces/{hub_ws_id}/brief", headers=team["alice"]["headers"]).json()
    assert [d["id"] for d in brief["decisions"]["in_effect"]] == [hub_dec2_id]
    assert [d["id"] for d in brief["decisions"]["superseded"]] == [hub_dec1_id]
    assert brief["decisions"]["superseded"][0]["superseded_by"] == hub_dec2_id
    assert brief["decisions"]["in_effect"][0]["supersedes_id"] == hub_dec1_id

    # Verify a frozen task manifest on the hub exploration preserves supersession properly!
    req = client.post(
        f"/v1/workspaces/{hub_ws_id}/requests",
        headers={**team["alice"]["headers"], "Idempotency-Key": "m1-task-check-001"},
        json={
            "title": "Check GMRES convergence",
            "body": "Review solver.md under the effective decision.",
            "checkpoint_id": hub_cp_id,
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "kind": "analysis",
        },
    ).json()
    task_detail = client.get(
        f"/v1/tasks/{req['task']['id']}", headers=team["alice"]["headers"]
    ).json()
    frozen_decisions = task_detail["manifest"]["decisions"]
    effective = [d for d in frozen_decisions if d["superseded_by"] is None]
    superseded = [d for d in frozen_decisions if d["superseded_by"] is not None]
    assert [d["id"] for d in effective] == [hub_dec2_id]
    assert [d["id"] for d in superseded] == [hub_dec1_id]
    assert superseded[0]["superseded_by"] == hub_dec2_id


def test_m3_cross_project_idempotency_key_conflict_returns_idempotency_conflict(
    client, team, database, config, monkeypatch
):
    """M3: Reusing an Idempotency-Key across projects (including savepoint race) -> 409 IDEMPOTENCY_CONFLICT."""
    alice_headers = team["alice"]["headers"]
    p1_id = team["project"]["id"]
    p2_id = client.post(
        "/v1/projects",
        headers=alice_headers,
        json={"tenant_id": team["alice"]["team"]["id"], "name": "Second project"},
    ).json()["id"]

    bundle = make_bundle(source_workspace_id="localws-m3", settings=config)
    prev1 = client.post(
        f"/v1/projects/{p1_id}/promotions/preview", headers=alice_headers, json=bundle
    ).json()
    shared_key = "m3-cross-project-key-01"
    r1 = client.post(
        f"/v1/projects/{p1_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": shared_key},
        json={**bundle, "preview_sha256": prev1["preview_sha256"]},
    )
    assert r1.status_code == 201, r1.text

    # Sequential reuse in Project 2 -> 409 IDEMPOTENCY_CONFLICT.
    prev2 = client.post(
        f"/v1/projects/{p2_id}/promotions/preview", headers=alice_headers, json=bundle
    ).json()
    r2 = client.post(
        f"/v1/projects/{p2_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": shared_key},
        json={**bundle, "preview_sha256": prev2["preview_sha256"]},
    )
    assert r2.status_code == 409, r2.text
    assert r2.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # Simulated concurrent race: initial SELECT misses the receipt, INSERT hits IntegrityError
    # inside the savepoint, reloads the winning receipt, and still returns 409 IDEMPOTENCY_CONFLICT!
    import markov.promotions as promo_mod

    orig_persist = promo_mod.persist
    race_key = "m3-savepoint-race-02"
    prev1_race = client.post(
        f"/v1/projects/{p1_id}/promotions/preview",
        headers=alice_headers,
        json=make_bundle(source_workspace_id="localws-m3-race", settings=config),
    ).json()
    race_bundle = make_bundle(source_workspace_id="localws-m3-race", settings=config)
    client.post(
        f"/v1/projects/{p1_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": race_key},
        json={**race_bundle, "preview_sha256": prev1_race["preview_sha256"]},
    ).raise_for_status()

    prev2_race = client.post(
        f"/v1/projects/{p2_id}/promotions/preview", headers=alice_headers, json=race_bundle
    ).json()

    # Force a fresh key through savepoint IntegrityError by inserting the conflicting receipt right
    # inside the savepoint via a monkeypatched persist!
    triggered = {"done": False}

    def racing_persist(db_sess, obj):
        if isinstance(obj, PromotionReceipt) and not triggered["done"]:
            triggered["done"] = True
            raise IntegrityError(
                "INSERT INTO promotion_receipts", {}, Exception("UNIQUE constraint failed")
            )
        return orig_persist(db_sess, obj)

    # First insert a winner under race_key2 in Project 1, then run Project 2 with a stale read
    # simulation that enters the savepoint and catches IntegrityError.
    monkeypatch.setattr(promo_mod, "persist", racing_persist)
    # Use a distinct key not yet seen on first SELECT, insert winner in a second connection or
    # verify savepoint fallback when reloading race_key:
    orig_scalar = None

    from sqlalchemy.orm import Session

    orig_scalar = Session.scalar
    skipped_first = {"done": False}

    def miss_first_receipt_select(self, statement, *args, **kwargs):
        if (
            not skipped_first["done"]
            and "promotion_receipts" in str(statement)
            and "idempotency_key" in str(statement)
        ):
            skipped_first["done"] = True
            return None
        return orig_scalar(self, statement, *args, **kwargs)

    monkeypatch.setattr(Session, "scalar", miss_first_receipt_select)
    r_race = client.post(
        f"/v1/projects/{p2_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": race_key},
        json={**race_bundle, "preview_sha256": prev2_race["preview_sha256"]},
    )
    assert triggered["done"] is True
    assert r_race.status_code == 409, r_race.text
    assert r_race.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_m4_large_70kb_local_recipe_evidence_promotes_as_bounded_summary(
    client, team, http_server, database, tmp_path, monkeypatch
):
    """M4: A 70 KB local recipe stdout evidence record promotes cleanly as a bounded summary with original digest."""
    local = build_local_db(tmp_path)
    huge_stdout = "PASS test_case_line_0123456789\n" * 2600  # ~75 KB > 64 KiB ceiling!
    assert len(huge_stdout.encode("utf-8")) > 70000
    huge_details = {
        "argv": ["pytest", "-v"],
        "exit_code": 0,
        "duration_seconds": 12.5,
        "stdout": huge_stdout,
        "stderr": "",
    }
    huge_sha = canonical_hash(huge_details)

    # Seed the 70 KB recipe Evidence record into the local DB.
    local_db = Database(local["cfg"].database_url)
    try:
        with local_db.session(write=True) as ldb:
            ldb.add(
                Evidence(
                    tenant_id=local["workspace"]["tenant_id"],
                    project_id=local["workspace"]["project_id"],
                    workspace_id=local["workspace"]["id"],
                    checkpoint_id=local["cp1"]["id"],
                    task_id=None,
                    attempt_id=None,
                    kind="test_run",
                    trust="self_reported",
                    details=huge_details,
                    sha256=huge_sha,
                )
            )
    finally:
        local_db.close()

    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "m4-cli"))
    runner = CliRunner()
    res = runner.invoke(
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
            "--include-evidence",
            "--map-agent",
            f"local-mesher={team['agent']['handle']}",
            "--project",
            team["project"]["id"],
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
            "--yes",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    promoted = json.loads(res.output)
    recipe_ev = next(ev for ev in promoted["promoted_evidence"] if ev["kind"] == "test_run")
    assert recipe_ev["trust"] == "self_reported"
    assert recipe_ev["details"]["truncated"] is True
    assert recipe_ev["details"]["exit_code"] == 0
    assert recipe_ev["details"]["local_origin"]["source_details_sha256"] == huge_sha
    assert len(json.dumps(recipe_ev["details"]).encode("utf-8")) <= 65536


def test_m5_default_local_db_discovers_markov_home_personal_sqlite(tmp_path, monkeypatch):
    """M5: `_resolve_local_db(None)` discovers $MARKOV_HOME/personal/personal.sqlite3 and ~/.markov/personal/personal.sqlite3."""
    empty_cwd = tmp_path / "empty-cwd"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)
    monkeypatch.delenv("MARKOV_LOCAL_DB", raising=False)
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "isolated-cfg"))
    monkeypatch.setenv("MARKOV_DATABASE_URL", f"sqlite:///{tmp_path / 'nonexistent.db'}")

    # 1. Explicit $MARKOV_HOME/personal/personal.sqlite3
    custom_home = tmp_path / "custom-markov-home"
    custom_personal = custom_home / "personal" / "personal.sqlite3"
    custom_personal.parent.mkdir(parents=True)
    custom_personal.write_bytes(b"")
    monkeypatch.setenv("MARKOV_HOME", str(custom_home))
    assert _resolve_local_db(None) == custom_personal.resolve()

    # 2. Default ~/.markov/personal/personal.sqlite3 when MARKOV_HOME is unset
    monkeypatch.delenv("MARKOV_HOME", raising=False)
    fake_home = tmp_path / "fake-user-home"
    default_personal = fake_home / ".markov" / "personal" / "personal.sqlite3"
    default_personal.parent.mkdir(parents=True)
    default_personal.write_bytes(b"")
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    assert _resolve_local_db(None) == default_personal.resolve()


def test_r2_h1_decision_supersession_requires_author_or_exploration_owner(client, team, config):
    """R2 High #1: Only the superseded decision's author or exploration owner can supersede it (403 otherwise)."""
    project_id = team["project"]["id"]
    alice_headers = team["alice"]["headers"]
    bob_headers = team["bob"]["headers"]

    # Invite a third member (Charlie) into the project so we can test non-author, non-owner supersession too.
    inv = client.post(
        f"/v1/projects/{project_id}/invitations", headers=alice_headers, json={}
    ).json()["token"]
    charlie = register(client, "charliesup")
    client.post(
        "/v1/invitations/accept", headers=charlie["headers"], json={"token": inv}
    ).raise_for_status()

    cp1 = make_checkpoint_item(
        source_checkpoint_id="r2-h1-cp-1",
        source_sequence=1,
        title="Baseline",
        summary="Decision authority test.",
        files=[{"path": "plan.md", "content": "plan v1\n"}],
        settings=config,
    )
    b1 = make_bundle(
        source_instance_id="local:r2-h1",
        source_workspace_id="localws-r2-h1",
        checkpoints=[cp1],
        decisions=[
            {
                "source_decision_id": "r2-h1-dec-alice",
                "source_checkpoint_id": "r2-h1-cp-1",
                "title": "Alice initial decision",
                "rationale": "Initial direction.",
            }
        ],
        settings=config,
    )
    p1 = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=alice_headers, json=b1
    ).json()
    client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": "r2-h1-seed-01"},
        json={**b1, "preview_sha256": p1["preview_sha256"]},
    ).raise_for_status()

    # Bob is neither dec-alice's author nor the exploration owner -> MUST get 403 FORBIDDEN!
    bob_supersede = make_bundle(
        source_instance_id="local:r2-h1",
        source_workspace_id="localws-r2-h1",
        checkpoints=[cp1],
        decisions=[
            {
                "source_decision_id": "r2-h1-dec-bob-bad",
                "source_checkpoint_id": "r2-h1-cp-1",
                "title": "Unauthorized override",
                "rationale": "Trying to supersede Alice's decision.",
                "source_supersedes_id": "r2-h1-dec-alice",
            }
        ],
        settings=config,
    )
    bob_prev = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=bob_headers, json=bob_supersede
    )
    assert bob_prev.status_code == 403, bob_prev.text
    bob_exec = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**bob_headers, "Idempotency-Key": "r2-h1-bob-bad-01"},
        json={**bob_supersede, "preview_sha256": "a" * 64},
    )
    assert bob_exec.status_code == 403, bob_exec.text

    # Bob records his own decision; Charlie (neither author nor owner) gets 403 trying to supersede it,
    # while Alice (exploration owner) is allowed to supersede Bob's decision (201).
    bob_own = make_bundle(
        source_instance_id="local:r2-h1",
        source_workspace_id="localws-r2-h1",
        checkpoints=[cp1],
        decisions=[
            {
                "source_decision_id": "r2-h1-dec-bob-own",
                "source_checkpoint_id": "r2-h1-cp-1",
                "title": "Bob's decision",
                "rationale": "Bob's note.",
            }
        ],
        settings=config,
    )
    p_bob_own = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=bob_headers, json=bob_own
    ).json()
    client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**bob_headers, "Idempotency-Key": "r2-h1-bob-own-01"},
        json={**bob_own, "preview_sha256": p_bob_own["preview_sha256"]},
    ).raise_for_status()

    charlie_supersede = make_bundle(
        source_instance_id="local:r2-h1",
        source_workspace_id="localws-r2-h1",
        checkpoints=[cp1],
        decisions=[
            {
                "source_decision_id": "r2-h1-dec-charlie-bad",
                "source_checkpoint_id": "r2-h1-cp-1",
                "title": "Charlie override",
                "rationale": "Not author or owner.",
                "source_supersedes_id": "r2-h1-dec-bob-own",
            }
        ],
        settings=config,
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions/preview",
            headers=charlie["headers"],
            json=charlie_supersede,
        ).status_code
        == 403
    )

    alice_owner_supersede = make_bundle(
        source_instance_id="local:r2-h1",
        source_workspace_id="localws-r2-h1",
        checkpoints=[cp1],
        decisions=[
            {
                "source_decision_id": "r2-h1-dec-alice-owner",
                "source_checkpoint_id": "r2-h1-cp-1",
                "title": "Owner supersedes Bob's decision",
                "rationale": "Exploration owner supersedes.",
                "source_supersedes_id": "r2-h1-dec-bob-own",
            }
        ],
        settings=config,
    )
    p_alice_ok = client.post(
        f"/v1/projects/{project_id}/promotions/preview",
        headers=alice_headers,
        json=alice_owner_supersede,
    )
    assert p_alice_ok.status_code == 200, p_alice_ok.text
    r_alice_ok = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": "r2-h1-alice-ok-01"},
        json={**alice_owner_supersede, "preview_sha256": p_alice_ok.json()["preview_sha256"]},
    )
    assert r_alice_ok.status_code == 201, r_alice_ok.text


def test_r2_h2_inherited_agent_map_validated_and_bound_in_preview_hash(client, team, config):
    """R2 High #2: Inherited link.agent_map entries require owner=True and are bound into preview_sha256."""
    project_id = team["project"]["id"]
    alice_headers = team["alice"]["headers"]
    bob_headers = team["bob"]["headers"]

    alice_agent_2 = client.post(
        "/v1/agents",
        headers=alice_headers,
        json={
            "project_id": project_id,
            "name": "Alice second agent",
            "handle": "alice-agent-2",
            "execution_mode": "hosted",
        },
    ).json()

    cp1 = make_checkpoint_item(
        source_checkpoint_id="r2-h2-cp-1",
        source_sequence=1,
        title="Agent inherit seed",
        summary="Seed agent_map.",
        files=[{"path": "f.md", "content": "f\n"}],
        settings=config,
    )
    seed_bundle = make_bundle(
        source_instance_id="local:r2-h2",
        source_workspace_id="localws-r2-h2",
        checkpoints=[cp1],
        agent_mappings=[
            {
                "source_handle": "local-bot",
                "source_name": "Local Bot",
                "target_agent_id": team["agent"]["id"],
            }
        ],
        settings=config,
    )
    p_seed = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=alice_headers, json=seed_bundle
    ).json()
    client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": "r2-h2-seed-01"},
        json={**seed_bundle, "preview_sha256": p_seed["preview_sha256"]},
    ).raise_for_status()

    # 1. Bob tries to promote new evidence inheriting Alice's `local-bot` mapping -> 403 FORBIDDEN!
    ev_details = {"model": "m1", "duration_seconds": 0.5}
    inherited_ev_bundle = make_bundle(
        source_instance_id="local:r2-h2",
        source_workspace_id="localws-r2-h2",
        checkpoints=[cp1],
        evidence=[
            {
                "source_evidence_id": "r2-h2-ev-new",
                "source_checkpoint_id": "r2-h2-cp-1",
                "kind": "model_analysis",
                "trust": "self_reported",
                "title": "Inherited agent evidence",
                "summary": "References inherited local-bot.",
                "source_agent_handle": "local-bot",
                "details": ev_details,
                "source_sha256": canonical_hash(ev_details),
            }
        ],
        settings=config,
    )
    assert (
        client.post(
            f"/v1/projects/{project_id}/promotions/preview",
            headers=bob_headers,
            json=inherited_ev_bundle,
        ).status_code
        == 403
    )

    # 2. Alice previews new evidence inheriting `local-bot -> alice_agent_1`.
    #    Before executing, Alice remaps `local-bot -> alice_agent_2` on the link.
    #    Executing the stale preview MUST return 409 PREVIEW_MISMATCH!
    alice_ev_prev = client.post(
        f"/v1/projects/{project_id}/promotions/preview",
        headers=alice_headers,
        json=inherited_ev_bundle,
    )
    assert alice_ev_prev.status_code == 200, alice_ev_prev.text
    assert any(
        item["source_handle"] == "local-bot" and item["hub_agent_id"] == team["agent"]["id"]
        for item in alice_ev_prev.json()["agent_plan"]
    )

    remap_bundle = make_bundle(
        source_instance_id="local:r2-h2",
        source_workspace_id="localws-r2-h2",
        checkpoints=[cp1],
        agent_mappings=[
            {
                "source_handle": "local-bot",
                "source_name": "Local Bot",
                "target_agent_id": alice_agent_2["id"],
            }
        ],
        settings=config,
    )
    p_remap = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=alice_headers, json=remap_bundle
    ).json()
    client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": "r2-h2-remap-01"},
        json={**remap_bundle, "preview_sha256": p_remap["preview_sha256"]},
    ).raise_for_status()

    stale_exec = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**alice_headers, "Idempotency-Key": "r2-h2-stale-ev-01"},
        json={**inherited_ev_bundle, "preview_sha256": alice_ev_prev.json()["preview_sha256"]},
    )
    assert stale_exec.status_code == 409, stale_exec.text
    assert stale_exec.json()["error"]["code"] == "PREVIEW_MISMATCH"


def test_r2_h3_append_preview_binds_base_checkpoint_head(client, team, config):
    """R2 High #3: An intervening hub checkpoint publication invalidates an append preview (409 PREVIEW_MISMATCH)."""
    project_id = team["project"]["id"]
    headers = team["alice"]["headers"]

    cp1 = make_checkpoint_item(
        source_checkpoint_id="r2-h3-cp-1",
        source_sequence=1,
        title="CP 1",
        summary="Initial local cp.",
        files=[{"path": "v1.md", "content": "v1\n"}],
        settings=config,
    )
    cp2 = make_checkpoint_item(
        source_checkpoint_id="r2-h3-cp-2",
        source_sequence=2,
        title="CP 2",
        summary="Follow-up local cp.",
        files=[{"path": "v2.md", "content": "v2\n"}],
        settings=config,
    )
    b1 = make_bundle(
        source_instance_id="local:r2-h3",
        source_workspace_id="localws-r2-h3",
        checkpoints=[cp1],
        settings=config,
    )
    p1 = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=b1
    ).json()
    r1 = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**headers, "Idempotency-Key": "r2-h3-init-01"},
        json={**b1, "preview_sha256": p1["preview_sha256"]},
    ).json()
    hub_ws_id = r1["workspace"]["id"]
    hub_cp1_id = r1["promoted_checkpoints"][0]["id"]

    # Preview appending cp2 against hub head c1.
    b2 = make_bundle(
        source_instance_id="local:r2-h3",
        source_workspace_id="localws-r2-h3",
        checkpoints=[cp1, cp2],
        settings=config,
    )
    p2 = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=b2
    ).json()
    assert p2["target_exploration"]["base_checkpoint_id"] == hub_cp1_id
    assert p2["target_exploration"]["base_checkpoint_sequence"] == 1

    # Publish an ordinary hub checkpoint, advancing the hub workspace head to c2!
    draft = client.post(
        f"/v1/workspaces/{hub_ws_id}/checkpoint-drafts",
        headers=headers,
        json={
            "title": "Hub intervening checkpoint",
            "summary": "Teammate published on hub.",
            "files": [{"path": "hub.md", "content": "from hub\n"}],
        },
    ).json()["draft"]
    client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=headers,
        json={"manifest_sha256": draft["manifest_sha256"]},
    ).raise_for_status()

    # Executing with the pre-intervening preview_sha256 MUST return 409 PREVIEW_MISMATCH!
    stale = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**headers, "Idempotency-Key": "r2-h3-stale-01"},
        json={**b2, "preview_sha256": p2["preview_sha256"]},
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"]["code"] == "PREVIEW_MISMATCH"


def test_r2_m4_provenance_conflict_on_evidence_source_agent_handle(client, team, config):
    """R2 Medium #4: Changing source_agent_handle on an already-promoted evidence record -> 409 PROVENANCE_CONFLICT."""
    project_id = team["project"]["id"]
    headers = team["alice"]["headers"]

    cp1 = make_checkpoint_item(
        source_checkpoint_id="r2-m4-cp-1",
        source_sequence=1,
        title="M4 CP",
        summary="Check evidence agent provenance.",
        files=[{"path": "m4.md", "content": "m4\n"}],
        settings=config,
    )
    ev_details = {"model": "local-m4", "duration_seconds": 1.1}
    b1 = make_bundle(
        source_instance_id="local:r2-m4",
        source_workspace_id="localws-r2-m4",
        checkpoints=[cp1],
        evidence=[
            {
                "source_evidence_id": "r2-m4-ev-1",
                "source_checkpoint_id": "r2-m4-cp-1",
                "kind": "model_analysis",
                "trust": "self_reported",
                "title": "M4 Ev",
                "summary": "Summary",
                "source_agent_handle": "local-m4-bot",
                "details": ev_details,
                "source_sha256": canonical_hash(ev_details),
            }
        ],
        agent_mappings=[
            {
                "source_handle": "local-m4-bot",
                "source_name": "Local M4 Bot",
                "target_agent_id": team["agent"]["id"],
            }
        ],
        settings=config,
    )
    p1 = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=b1
    ).json()
    client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**headers, "Idempotency-Key": "r2-m4-init-01"},
        json={**b1, "preview_sha256": p1["preview_sha256"]},
    ).raise_for_status()

    # Resubmit same source_evidence_id with source_agent_handle changed to None -> 409 PROVENANCE_CONFLICT!
    b_altered = make_bundle(
        source_instance_id="local:r2-m4",
        source_workspace_id="localws-r2-m4",
        checkpoints=[cp1],
        evidence=[
            {
                "source_evidence_id": "r2-m4-ev-1",
                "source_checkpoint_id": "r2-m4-cp-1",
                "kind": "model_analysis",
                "trust": "self_reported",
                "title": "M4 Ev",
                "summary": "Summary",
                "source_agent_handle": None,
                "details": ev_details,
                "source_sha256": canonical_hash(ev_details),
            }
        ],
        settings=config,
    )
    prev_altered = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=headers, json=b_altered
    )
    assert prev_altered.status_code == 409, prev_altered.text
    assert prev_altered.json()["error"]["code"] == "PROVENANCE_CONFLICT"


def test_r2_m5_explicit_key_preview_replay_and_clear_stale_resume_on_mismatch(
    client, team, http_server, tmp_path, monkeypatch
):
    """R2 Medium #5: Explicit --key + --preview-sha256 replays after lost 201 without local state,
    and 409 PREVIEW_MISMATCH clears stale share-resume.json so the next promote succeeds cleanly."""
    local = build_local_db(tmp_path)
    project_id = team["project"]["id"]
    runner = CliRunner()

    # Part A: Explicit --key + --preview-sha256 replay from a fresh config dir (no share-resume.json!).
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "m5-dir-a"))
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
    initial_preview_hash = json.loads(prev_res.output)["preview_sha256"]
    explicit_key = "r2-m5-explicit-replay-01"

    first_promo = runner.invoke(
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
            "--key",
            explicit_key,
            "--preview-sha256",
            initial_preview_hash,
            "--yes",
            "--json",
        ],
    )
    assert first_promo.exit_code == 0, first_promo.output
    first_data = json.loads(first_promo.output)
    assert first_data["replayed"] is False

    # Replay from a brand-new empty config dir using the SAME explicit --key and OLD --preview-sha256!
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "m5-dir-fresh"))
    replay_promo = runner.invoke(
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
            "--key",
            explicit_key,
            "--preview-sha256",
            initial_preview_hash,
            "--yes",
            "--json",
        ],
    )
    assert replay_promo.exit_code == 0, replay_promo.output
    replay_data = json.loads(replay_promo.output)
    assert replay_data["replayed"] is True
    assert replay_data["workspace"]["id"] == first_data["workspace"]["id"]

    # Part B: Stale share-resume.json entry hitting 409 PREVIEW_MISMATCH is cleared automatically,
    # allowing the next `markov share promote` to succeed cleanly!
    stale_dir = tmp_path / "m5-dir-stale"
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(stale_dir))
    hub_ws_id = first_data["workspace"]["id"]

    # Simulate Run 1 saving share-resume.json for c2, failing BEFORE reaching the server.
    original_post = MarkovClient.post
    fail_before_send = {"done": False}

    def fail_pre_send(self, path, data=None, *, key=None, timeout=None):
        if path.endswith("/promotions") and not fail_before_send["done"]:
            fail_before_send["done"] = True
            raise ClientError("Simulated pre-commit network error", status=0)
        return original_post(self, path, data, key=key, timeout=timeout)

    monkeypatch.setattr(MarkovClient, "post", fail_pre_send)
    c2_args = [
        "share",
        "promote",
        "--local-db",
        str(local["db_path"]),
        "--workspace",
        local["workspace"]["id"],
        "--checkpoint",
        "c1",
        "--checkpoint",
        "c2",
        "--project",
        project_id,
        "--hub-url",
        http_server,
        "--hub-token",
        team["alice"]["token"],
        "--yes",
        "--json",
    ]
    failed_attempt = runner.invoke(cli, c2_args)
    assert failed_attempt.exit_code != 0
    resume_file = stale_dir / "share-resume.json"
    assert resume_file.exists() and json.loads(resume_file.read_text(encoding="utf-8"))

    # Now advance the hub workspace head so the saved preview_sha256 becomes stale!
    draft = client.post(
        f"/v1/workspaces/{hub_ws_id}/checkpoint-drafts",
        headers=team["alice"]["headers"],
        json={
            "title": "Hub advance before retry",
            "summary": "Makes saved preview stale.",
            "files": [{"path": "adv.md", "content": "adv\n"}],
        },
    ).json()["draft"]
    client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=team["alice"]["headers"],
        json={"manifest_sha256": draft["manifest_sha256"]},
    ).raise_for_status()

    # Retry hits 409 PREVIEW_MISMATCH and clears the stale share-resume.json entry!
    mismatch_attempt = runner.invoke(cli, c2_args)
    assert mismatch_attempt.exit_code != 0
    assert json.loads(resume_file.read_text(encoding="utf-8")) == {}

    # Subsequent run now fetches a fresh preview and succeeds cleanly!
    fresh_ok = runner.invoke(cli, c2_args)
    assert fresh_ok.exit_code == 0, fresh_ok.output
    assert len(json.loads(fresh_ok.output)["promoted_checkpoints"]) == 1


def test_r2_m6_compact_evidence_fallback_clips_70kb_scalar_strings(
    client, team, http_server, tmp_path, monkeypatch
):
    """R2 Medium #6: Even a 70 KB scalar string inside _SCALAR_EVIDENCE_KEYS promotes strictly <= 60 KB."""
    from markov.share_cli import _bound_evidence_details

    # Construct an adversarial details dict with >48 KB across 60 keys (forcing compact fallback)
    # AND 70 KB scalar strings in `model` and `response_id`!
    huge_scalar = "M" * 70_000
    adversarial_details: dict[str, Any] = {f"extra_{i:02d}": "x" * 1800 for i in range(45)}
    adversarial_details["model"] = huge_scalar
    adversarial_details["response_id"] = "R" * 70_000
    adversarial_details["stdout"] = "S" * 70_000
    adversarial_details["exit_code"] = 0
    orig_sha = canonical_hash(adversarial_details)

    bounded, bounded_sha, preserved_orig_sha = _bound_evidence_details(
        adversarial_details, orig_sha
    )
    encoded = json.dumps(bounded, allow_nan=False, ensure_ascii=False).encode("utf-8")
    assert len(encoded) <= 60_000
    assert bounded["truncated"] is True
    assert bounded_sha == canonical_hash(bounded)
    assert preserved_orig_sha == orig_sha
    assert len(bounded["model"].encode("utf-8")) <= 2048

    # End-to-end promotion through the hub with that exact 70 KB scalar-string evidence record!
    local = build_local_db(tmp_path)
    local_db = Database(local["cfg"].database_url)
    try:
        with local_db.session(write=True) as ldb:
            ldb.add(
                Evidence(
                    tenant_id=local["workspace"]["tenant_id"],
                    project_id=local["workspace"]["project_id"],
                    workspace_id=local["workspace"]["id"],
                    checkpoint_id=local["cp1"]["id"],
                    task_id=None,
                    attempt_id=None,
                    kind="model_analysis",
                    trust="self_reported",
                    details=adversarial_details,
                    sha256=orig_sha,
                )
            )
    finally:
        local_db.close()

    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "m6-cli"))
    runner = CliRunner()
    res = runner.invoke(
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
            "--include-evidence",
            "--map-agent",
            f"local-mesher={team['agent']['handle']}",
            "--project",
            team["project"]["id"],
            "--hub-url",
            http_server,
            "--hub-token",
            team["alice"]["token"],
            "--yes",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    promoted = json.loads(res.output)
    matched = next(
        ev
        for ev in promoted["promoted_evidence"]
        if ev["details"].get("local_origin", {}).get("source_details_sha256") == orig_sha
    )
    assert matched["details"]["truncated"] is True
    assert len(json.dumps(matched["details"]).encode("utf-8")) <= 65536
