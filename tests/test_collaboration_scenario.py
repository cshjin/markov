"""Deterministic two-person scenario with real Git capture, HTTP and subprocesses."""

import asyncio
import json
import subprocess
import sys
import time

from test_collaboration import create_request
from test_execution import claim, enroll

from markov.capture import capture_snapshot
from markov.models import Runner
from markov.runner import OutboundRunner


def test_unpushed_exploration_handoff_and_evidence_cycle(
    client, team, database, config, http_server, tmp_path, monkeypatch
):
    root = tmp_path / "local-exploration"
    root.mkdir()
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "runner-config"))

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(root), *args], check=True, text=True, capture_output=True
        ).stdout.strip()

    git("init", "-q")
    (root / "check.py").write_text("print('baseline')\n", encoding="utf-8")
    git("add", "check.py")
    git(
        "-c",
        "user.name=Scenario",
        "-c",
        "user.email=scenario@example.org",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "Fixture baseline",
    )
    baseline = git("rev-parse", "HEAD")
    (root / "check.py").write_text(
        "import sys\nprint('recovery check failed')\nsys.exit(3)\n", encoding="utf-8"
    )
    (root / "notes.md").write_text(
        "The candidate must disclose a failed recovery check.\n", encoding="utf-8"
    )
    private = "FICTIONAL_PRIVATE_CONTEXT_NOT_FOR_SHARING"
    (root / "private-session.txt").write_text(private, encoding="utf-8")
    snapshot = capture_snapshot(
        root,
        ["check.py", "notes.md"],
        title="Unpushed candidate",
        summary="A selected experiment awaiting execution.",
        settings=config,
    )
    assert snapshot.base_commit == baseline
    assert {file.path for file in snapshot.files} == {"check.py", "notes.md"}
    assert private not in snapshot.model_dump_json()
    draft = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/checkpoint-drafts",
        headers=team["alice"]["headers"],
        json=snapshot.model_dump(),
    ).json()["draft"]
    assert (
        client.get(
            f"/v1/checkpoint-drafts/{draft['id']}", headers=team["bob"]["headers"]
        ).status_code
        == 404
    )
    published = client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=team["alice"]["headers"],
        json={"manifest_sha256": draft["manifest_sha256"]},
    ).json()
    scenario = {**team, "checkpoint": published}
    client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team["bob"]["headers"], "Idempotency-Key": "scenario-mention-only"},
        json={"body": "@alice-agent please see this candidate."},
    ).raise_for_status()
    state = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"]
    ).json()
    assert state["tasks"] == []
    runner = enroll(client, team)
    analysis = create_request(
        client,
        scenario,
        acceptance_criteria=["Identify the selected sources without claiming a test run."],
    ).json()["task"]
    with database.session(write=True) as db:
        db.get(Runner, runner["runner"]["id"]).last_seen = (
            time.time() - config.runner_offline_seconds - 1
        )
    observed = client.get(f"/v1/tasks/{analysis['id']}", headers=team["bob"]["headers"]).json()
    assert observed["status"] == "queued" and observed["readiness"]["code"] == "runner_offline"
    asyncio.run(
        OutboundRunner(
            {
                "url": http_server,
                "token": runner["token"],
                "runner_id": runner["runner"]["id"],
                "recipes": [],
            },
            config,
        ).run(once=True)
    )
    analyzed = client.get(f"/v1/tasks/{analysis['id']}", headers=team["bob"]["headers"]).json()
    assert analyzed["status"] == "succeeded" and analyzed["result"]["trust"] == "synthetic"
    assert analyzed["result"]["validation_status"] == "not_run"
    assert set(analyzed["result"]["citations"]) == {"check.py", "notes.md"}
    assert analyzed["manifest"] == analysis["manifest"]
    client.post(
        f"/v1/tasks/{analysis['id']}/review",
        headers={**team["bob"]["headers"], "If-Match": str(analyzed["version"])},
        json={
            "status": "accepted",
            "criteria": [{"criterion_id": "ac-1", "status": "met"}],
            "note": "Fixture source coverage is correct; this is not an experiment.",
        },
    ).raise_for_status()

    recipe = {
        "id": "recovery",
        "name": "Recovery check",
        "argv": [sys.executable, "check.py"],
        "workspace": str(root),
        "timeout_seconds": 10,
        "description": "Run the selected recovery candidate and share its exit code.",
    }
    endpoint = enroll(client, team, recipes=[recipe])
    experiment = create_request(
        client,
        scenario,
        kind="experiment",
        runner_id=endpoint["runner"]["id"],
        recipe_id="recovery",
        acceptance_criteria=["The recovery command exits successfully."],
    ).json()["task"]
    assert experiment["status"] == "approval_required" and claim(client, endpoint)["task"] is None
    assert (
        client.post(
            f"/v1/approvals/{experiment['approval']['id']}/resolve",
            headers=team["bob"]["headers"],
            json={"approved": True, "manifest_sha256": experiment["manifest_sha256"]},
        ).status_code
        == 403
    )
    client.post(
        f"/v1/approvals/{experiment['approval']['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"approved": True, "manifest_sha256": experiment["manifest_sha256"]},
    ).raise_for_status()
    asyncio.run(
        OutboundRunner(
            {
                "url": http_server,
                "token": endpoint["token"],
                "runner_id": endpoint["runner"]["id"],
                "recipes": [recipe],
            },
            config,
        ).run(once=True)
    )
    result = client.get(f"/v1/tasks/{experiment['id']}", headers=team["bob"]["headers"]).json()
    assert result["status"] == "succeeded"
    assert (
        result["result"]["validation_status"] == "failed"
        and result["result"]["trust"] == "self_reported"
    )
    evidence = result["evidence"][0]["details"]
    assert evidence["exit_code"] == 3 and "recovery check failed" in evidence["stdout"]
    assert (
        set(evidence["matched_inputs"]) == {"check.py", "notes.md"}
        and evidence["missing_inputs"] == []
    )
    reviewed = client.post(
        f"/v1/tasks/{result['id']}/review",
        headers={**team["bob"]["headers"], "If-Match": str(result["version"])},
        json={
            "status": "changes_requested",
            "note": "Diagnose the nonzero recovery exit.",
            "criteria": [
                {
                    "criterion_id": "ac-1",
                    "status": "not_met",
                    "note": "The recipe reported exit code 3.",
                }
            ],
        },
    ).json()
    followup = create_request(
        client,
        scenario,
        source_task_id=result["id"],
        acceptance_criteria=["Explain the failed experiment using the frozen evidence."],
    ).json()["task"]
    assert followup["manifest"]["prior_results"][0]["review"] == reviewed["latest_review"]
    assert followup["manifest"]["prior_results"][0]["validation_status"] == "failed"
    followup_snapshot = snapshot.model_dump()
    followup_snapshot.update(
        title="Failure recorded for follow-up",
        summary=result["result"]["summary"],
        source_task_id=result["id"],
        base_checkpoint_id=published["id"],
    )
    next_draft = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/checkpoint-drafts",
        headers=team["alice"]["headers"],
        json=followup_snapshot,
    ).json()["draft"]
    next_checkpoint = client.post(
        f"/v1/checkpoint-drafts/{next_draft['id']}/publish",
        headers=team["alice"]["headers"],
        json={"manifest_sha256": next_draft["manifest_sha256"]},
    ).json()
    assert next_checkpoint["sequence"] == published["sequence"] + 1
    assert next_checkpoint["manifest_sha256"] != published["manifest_sha256"]
    export = client.get(
        f"/v1/workspaces/{team['workspace']['id']}/export", headers=team["bob"]["headers"]
    )
    assert export.status_code == 200 and private not in export.text
    assert private not in json.dumps(followup["manifest"])
    search = client.get(
        f"/v1/search?project_id={team['project']['id']}&q={private}", headers=team["bob"]["headers"]
    )
    assert search.json() == []
    assert git("rev-parse", "HEAD") == baseline
    assert "check.py" in git("diff", "--name-only")
