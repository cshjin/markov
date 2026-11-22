import asyncio
import sys
import threading
import time
import uuid

import pytest
from sqlalchemy import select
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload

from markov.drift import describe
from markov.models import Event
from markov.runner import OutboundRunner
from markov.security import sha256

PROPOSAL = "# Proposal\nA lost lease requires reconciliation."


def publish(client, team, files, *, deleted=(), workspace=None, title="Update", headers=None):
    workspace_id = workspace or team["workspace"]["id"]
    headers = headers or team["alice"]["headers"]
    draft = client.post(
        f"/v1/workspaces/{workspace_id}/checkpoint-drafts",
        headers=headers,
        json={
            "title": title,
            "summary": "Shared for drift tests.",
            "files": [{"path": path, "content": content} for path, content in files.items()],
            "deleted_paths": list(deleted),
        },
    )
    assert draft.status_code == 201, draft.text
    published = client.post(
        f"/v1/checkpoint-drafts/{draft.json()['draft']['id']}/publish",
        headers=headers,
        json={"manifest_sha256": draft.json()["draft"]["manifest_sha256"]},
    )
    assert published.status_code == 200, published.text
    return published.json()


def decide(client, team, checkpoint_id, title, **fields):
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/decisions",
        headers=team["alice"]["headers"],
        json={"title": title, "rationale": f"{title}.", "checkpoint_id": checkpoint_id, **fields},
    )
    assert response.status_code == 201, response.text
    return response.json()


def answered_question(client, team, title):
    request = create_request(
        client,
        team,
        title=title,
        target_kind="human",
        target_id=team["alice"]["user"]["id"],
        kind="clarification",
    ).json()["request"]
    client.post(
        f"/v1/requests/{request['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"response": "Answered."},
    ).raise_for_status()
    return request


def detail(client, team, task_id, person="bob"):
    return client.get(f"/v1/tasks/{task_id}", headers=team[person]["headers"])


def drift_of(client, team, task_id, person="bob"):
    response = detail(client, team, task_id, person=person)
    assert response.status_code == 200, response.text
    return response.json()["input_drift"]


def team_current(client, team):
    state = client.get(f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"])
    return state.json()["workspace"]["current_checkpoint_id"]


def complete(client, team, runner, task_id):
    work = claim(client, runner)
    assert work["task"]["id"] == task_id
    done = client.post(
        f"/v1/tasks/{task_id}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    )
    assert done.status_code == 200, done.text
    return done.json()


def review(client, team, task_id, status):
    current = detail(client, team, task_id).json()
    response = client.post(
        f"/v1/tasks/{task_id}/review",
        headers={**team["bob"]["headers"], "If-Match": str(current["version"])},
        json={"status": status, "criteria": []},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_unchanged_state_has_no_drift_and_untouched_inputs_are_immaterial(client, team):
    task = create_request(client, team).json()["task"]
    assert task["input_drift"]["items"] == [] and task["input_drift"]["material"] is False
    publish(client, team, {"proposal.md": PROPOSAL, "notes.md": "Unrelated notes."})
    current = detail(client, team, task["id"]).json()
    # The legacy flag only says the checkpoint moved; drift says nothing frozen changed.
    assert current["stale"] is True
    drift = current["input_drift"]
    assert drift["material"] is False
    assert drift["basis"]["sequence"] == 1 and drift["current"]["sequence"] == 2
    assert drift["items"] == [
        {
            "code": "checkpoint_advanced",
            "material": False,
            "checkpoints": 1,
            "inputs_affected": False,
            "added_paths": ["notes.md"],
            "added_paths_omitted": 0,
        }
    ]
    assert describe(drift) == "No material input drift (c1 -> c2): newer checkpoints only."


def test_changed_and_removed_inputs_are_material(client, team):
    publish(
        client,
        team,
        {"proposal.md": PROPOSAL, "plan.md": "Plan v1.", "notes.md": "Notes v1."},
    )
    task = create_request(client, team, checkpoint_id=team_current(client, team)).json()["task"]
    third = publish(
        client,
        team,
        {"proposal.md": PROPOSAL + "\nRevised.", "extra.md": "New material."},
        deleted=["plan.md"],
    )
    drift = drift_of(client, team, task["id"])
    assert drift["material"] is True
    assert drift["counts"] == {"checkpoint_advanced": 1, "input_changed": 1, "input_removed": 2}
    advanced, notes, plan, proposal = drift["items"]
    assert advanced["inputs_affected"] is True and advanced["added_paths"] == ["extra.md"]
    # An input that was simply not selected again differs from an explicit deletion.
    assert notes == {
        "code": "input_removed",
        "material": True,
        "path": "notes.md",
        "frozen_sha256": sha256("Notes v1."),
        "deleted_in_sequence": None,
    }
    assert plan["code"] == "input_removed" and plan["deleted_in_sequence"] == third["sequence"]
    current_artifact = next(a for a in third["artifacts"] if a["path"] == "proposal.md")
    assert proposal == {
        "code": "input_changed",
        "material": True,
        "path": "proposal.md",
        "frozen_sha256": sha256(PROPOSAL),
        "current_sha256": sha256(PROPOSAL + "\nRevised."),
        "current_artifact_id": current_artifact["id"],
    }
    listed = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"]
    ).json()
    assert next(t for t in listed["tasks"] if t["id"] == task["id"])["input_drift"] == drift
    assert describe(drift) == (
        "Inputs drifted after freezing (c2 -> c3): input changed x1, input removed x2."
    )


def test_later_decisions_and_answers_are_reported_once(client, team):
    checkpoint = team["checkpoint"]["id"]
    first = decide(client, team, checkpoint, "Use leases")
    answered_question(client, team, "Answered before freezing")
    task = create_request(client, team).json()["task"]
    second = decide(client, team, checkpoint, "Use fencing tokens", supersedes_id=first["id"])
    third = decide(client, team, checkpoint, "Use fencing epochs", supersedes_id=second["id"])
    added = decide(client, team, checkpoint, "Measure reconciliation time")
    accepted = decide(client, team, checkpoint, "Accept c1", accepts_checkpoint=True)
    late = answered_question(client, team, "Answered after freezing")
    drift = drift_of(client, team, task["id"])
    assert drift["material"] is True
    assert drift["counts"] == {"decision_added": 2, "decision_superseded": 1, "response_added": 1}
    superseded, new, acceptance, response = drift["items"]
    assert superseded == {
        "code": "decision_superseded",
        "material": True,
        "decision_id": first["id"],
        "title": "Use leases",
        "superseded_by": second["id"],
        "superseded_by_title": "Use fencing tokens",
        "in_effect_id": third["id"],
        "in_effect_title": "Use fencing epochs",
    }
    assert new["decision_id"] == added["id"] and new["material"] is True
    # Accepting the frozen checkpoint is recorded, but it adds no constraint.
    assert acceptance["decision_id"] == accepted["id"] and acceptance["material"] is False
    assert response == {
        "code": "response_added",
        "material": True,
        "request_id": late["id"],
        "title": "Answered after freezing",
    }


def test_source_review_changes_are_one_hop(client, team):
    runner = enroll(client, team)
    source = create_request(client, team, title="Source").json()["task"]
    complete(client, team, runner, source["id"])
    middle = create_request(client, team, title="Middle", source_task_id=source["id"]).json()
    complete(client, team, runner, middle["task"]["id"])
    downstream = create_request(client, team, source_task_id=middle["task"]["id"]).json()["task"]
    review(client, team, source["id"], "changes_requested")
    drift = drift_of(client, team, middle["task"]["id"])
    assert drift["items"] == [
        {
            "code": "source_review_changed",
            "material": True,
            "task_id": source["id"],
            "title": "Source",
            "frozen_review_status": "unreviewed",
            "current_review_status": "changes_requested",
        }
    ]
    assert drift_of(client, team, downstream["id"])["items"] == []
    review(client, team, source["id"], "accepted")
    drift = drift_of(client, team, middle["task"]["id"])
    assert drift["material"] is False
    assert drift["items"][0]["current_review_status"] == "accepted"


def test_renewal_reports_drift_and_a_drift_stop_is_explicit(client, team, database):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    route = f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}"
    epoch = {"epoch": work["attempt"]["epoch"]}
    acknowledged = client.post(route + "/ack", headers=runner["headers"], json=epoch).json()
    assert acknowledged["input_drift"]["items"] == []
    publish(client, team, {"proposal.md": PROPOSAL + "\nChanged while running."})
    renewed = client.post(route + "/heartbeat", headers=runner["headers"], json=epoch)
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["cancellation_requested"] is False
    assert renewed.json()["input_drift"]["material"] is True
    assert renewed.json()["input_drift"]["counts"]["input_changed"] == 1
    unknown = client.post(
        route + "/failure",
        headers=runner["headers"],
        json={**epoch, "error": "Stopping.", "reason": "changed_my_mind"},
    )
    assert unknown.status_code == 422
    stopped = client.post(
        route + "/failure",
        headers=runner["headers"],
        json={**epoch, "error": "input changed x1.", "reason": "inputs_drifted"},
    )
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["status"] == "failed"
    assert stopped.json()["error"].startswith(
        "The runner stopped because this task's inputs changed after they were frozen."
    )
    current = detail(client, team, task["id"]).json()
    assert [attempt["status"] for attempt in current["attempts"]] == ["failed"]
    assert claim(client, runner) == {"task": None}
    state = client.get(f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"])
    request = next(r for r in state.json()["requests"] if r["task_id"] == task["id"])
    assert request["status"] == "failed"
    with database.session() as db:
        event = db.scalar(
            select(Event).where(
                Event.kind == "task.failed", Event.refs["task_id"].as_string() == task["id"]
            )
        )
        assert event is not None
        assert event.refs["reason"] == "inputs_drifted"
        assert event.refs["drift_at_stop"] == {
            "material": True,
            "counts": {"checkpoint_advanced": 1, "input_changed": 1},
            "basis_sequence": 1,
            "current_sequence": 2,
        }


def test_publication_snapshot_is_immutable_and_review_records_drift(client, team, database):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    publish(client, team, {"proposal.md": PROPOSAL + "\nPublished during execution."})
    route = f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result"
    published = client.post(route, headers=runner["headers"], json=result_payload(work))
    assert published.status_code == 200, published.text
    snapshot = published.json()["result"]["drift_at_publication"]
    assert snapshot["material"] is True and snapshot["observed_at"] > 0
    assert snapshot["current"]["sequence"] == 2
    summary = {
        "material": True,
        "counts": {"checkpoint_advanced": 1, "input_changed": 1},
        "basis_sequence": 1,
        "current_sequence": 2,
    }
    with database.session() as db:
        event = db.scalar(
            select(Event).where(
                Event.kind == "task.completed", Event.refs["task_id"].as_string() == task["id"]
            )
        )
        assert event is not None and event.refs["drift_at_publication"] == summary

    publish(client, team, {"proposal.md": PROPOSAL + "\nChanged again after the result."})
    current = detail(client, team, task["id"]).json()
    assert current["input_drift"]["current"]["sequence"] == 3
    assert current["result"]["drift_at_publication"] == snapshot
    retried = client.post(route, headers=runner["headers"], json=result_payload(work))
    assert retried.status_code == 200 and retried.json()["result"] == current["result"]

    reviewed = review(client, team, task["id"], "accepted")
    assert reviewed["latest_review"]["drift_at_review"] == {**summary, "current_sequence": 3}
    assert reviewed["result"]["drift_at_publication"] == snapshot


def test_drift_stays_within_the_exploration_audience(client, team):
    task = create_request(client, team).json()["task"]
    private = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={"title": "Private", "goal": "Owner-only notes.", "visibility": "restricted"},
    ).json()
    hidden = publish(
        client, team, {"proposal.md": "Private change."}, workspace=private["id"], title="Hidden"
    )
    hidden_task = client.post(
        f"/v1/workspaces/{private['id']}/requests",
        headers={**team["alice"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Hidden analysis",
            "body": "Owner-only work.",
            "checkpoint_id": hidden["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
        },
    )
    assert hidden_task.status_code == 201, hidden_task.text
    hidden_id = hidden_task.json()["task"]["id"]
    # Activity elsewhere never appears in this exploration's drift.
    assert drift_of(client, team, task["id"])["items"] == []
    assert detail(client, team, hidden_id).status_code == 404
    dashboard = client.get(f"/v1/projects/{team['project']['id']}", headers=team["bob"]["headers"])
    assert hidden_id not in {t["id"] for t in dashboard.json()["tasks"]}
    assert "Hidden" not in dashboard.text

    ws_id = team["workspace"]["id"]
    state = client.get(f"/v1/workspaces/{ws_id}", headers=team["alice"]["headers"]).json()
    client.patch(
        f"/v1/workspaces/{ws_id}",
        headers={**team["alice"]["headers"], "If-Match": str(state["workspace"]["version"])},
        json={"visibility": "restricted", "member_ids": []},
    ).raise_for_status()
    publish(client, team, {"proposal.md": PROPOSAL + "\nAfter Bob left."})
    response = detail(client, team, task["id"])
    assert response.status_code == 404 and "After Bob left" not in response.text
    assert drift_of(client, team, task["id"], person="alice")["material"] is True


def recipe_task(client, team, tmp_path, argv):
    recipe = {
        "id": "drift",
        "name": "Drift check",
        "workspace": str(tmp_path),
        "argv": argv,
        "timeout_seconds": 60,
        "description": "A test command for input drift",
    }
    enrolled = enroll(client, team, recipes=[recipe])
    task = create_request(
        client, team, kind="experiment", runner_id=enrolled["runner"]["id"], recipe_id="drift"
    ).json()["task"]
    client.post(
        f"/v1/approvals/{task['approval']['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"approved": True, "manifest_sha256": task["manifest_sha256"]},
    ).raise_for_status()
    profile = {
        "url": None,
        "token": enrolled["token"],
        "runner_id": enrolled["runner"]["id"],
        "recipes": [recipe],
    }
    return task, profile


@pytest.mark.parametrize("stop_on_drift", [True, False])
def test_outbound_runner_stops_only_when_asked(
    client, team, http_server, config, tmp_path, monkeypatch, capsys, stop_on_drift
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    marker = tmp_path / "ran.txt"
    task, profile = recipe_task(
        client,
        team,
        tmp_path,
        [sys.executable, "-c", f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')"],
    )
    publish(client, team, {"proposal.md": PROPOSAL + "\nChanged before the claim."})
    runner = OutboundRunner({**profile, "url": http_server}, config, stop_on_drift=stop_on_drift)
    asyncio.run(runner.run(once=True))
    finished = detail(client, team, task["id"], person="alice").json()
    assert "Inputs drifted after freezing (c1 -> c2): input changed x1." in capsys.readouterr().out
    if stop_on_drift:
        assert finished["status"] == "failed" and not marker.exists()
        assert "inputs changed after they were frozen" in finished["error"]
    else:
        # The result is still bound to its frozen inputs; drift is recorded with it.
        assert finished["status"] == "succeeded" and marker.read_text() == "ran"
        assert finished["result"]["drift_at_publication"]["material"] is True


def test_outbound_runner_stops_a_running_recipe_on_drift(
    client, team, http_server, config, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "client"))
    config.lease_seconds = 10
    started, finished = tmp_path / "started.txt", tmp_path / "finished.txt"
    script = (
        "import pathlib, time; "
        f"pathlib.Path({str(started)!r}).write_text('1'); time.sleep(40); "
        f"pathlib.Path({str(finished)!r}).write_text('1')"
    )
    task, profile = recipe_task(client, team, tmp_path, [sys.executable, "-c", script])

    def publish_while_running() -> None:
        deadline = time.monotonic() + 30
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        publish(client, team, {"proposal.md": PROPOSAL + "\nChanged mid-run."})

    publisher = threading.Thread(target=publish_while_running)
    publisher.start()
    began = time.monotonic()
    asyncio.run(
        OutboundRunner({**profile, "url": http_server}, config, stop_on_drift=True).run(once=True)
    )
    publisher.join(timeout=30)
    current = detail(client, team, task["id"], person="alice").json()
    assert current["status"] == "failed" and started.exists() and not finished.exists()
    assert "inputs changed after they were frozen" in current["error"]
    assert time.monotonic() - began < 35


def test_describe_is_empty_without_drift():
    assert describe(None) == ""
    assert describe({"counts": {}}) == ""
