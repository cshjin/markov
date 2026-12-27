import asyncio
import json
import sys
import threading
import time
import uuid

import httpx
import pytest
from sqlalchemy import event, select
from sqlalchemy.orm.attributes import flag_modified
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload
from typer.testing import CliRunner

from markov.cli import app
from markov.drift import MAX_ITEMS, MAX_PATHS, describe, event_cursor, task_drift
from markov.models import Event, Task, Workspace
from markov.runner import OutboundRunner
from markov.security import sha256

PROPOSAL = "# Proposal\nA lost lease requires reconciliation."
SUMMARY_KEYS = {"material", "counts", "basis_sequence", "current_sequence"}


def publish(client, team, files, *, deleted=(), workspace=None, title="Update"):
    workspace_id = workspace or team["workspace"]["id"]
    draft = client.post(
        f"/v1/workspaces/{workspace_id}/checkpoint-drafts",
        headers=team["alice"]["headers"],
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
        headers=team["alice"]["headers"],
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


def answered_question(client, team, title, kind="clarification"):
    request = create_request(
        client,
        team,
        title=title,
        target_kind="human",
        target_id=team["alice"]["user"]["id"],
        kind=kind,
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


def codes(drift):
    return [item["code"] for item in drift["items"]]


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
    assert task["manifest"]["current_checkpoint"] == {"id": team["checkpoint"]["id"], "sequence": 1}
    publish(client, team, {"proposal.md": PROPOSAL, "notes.md": "Unrelated notes."})
    current = detail(client, team, task["id"]).json()
    # The legacy flag only says the checkpoint moved; drift says nothing frozen changed.
    assert current["stale"] is True
    drift = current["input_drift"]
    assert drift["material"] is False
    assert drift["basis"]["sequence"] == drift["frozen_current"]["sequence"] == 1
    assert drift["current"]["sequence"] == 2
    assert drift["items"] == [
        {
            "code": "checkpoint_advanced",
            "material": False,
            "checkpoints": 1,
            "file_inputs": 1,
            "inputs_affected": False,
            "added_paths": ["notes.md"],
            "added_paths_omitted": 0,
        }
    ]
    assert describe(drift) == "No material input drift (c1 -> c2): newer checkpoints only."


def test_changed_deleted_and_unselected_inputs(client, team):
    second = publish(
        client,
        team,
        {"proposal.md": PROPOSAL, "plan.md": "Plan v1.", "notes.md": "Notes v1."},
    )
    task = create_request(client, team, checkpoint_id=second["id"]).json()["task"]
    third = publish(
        client,
        team,
        {"proposal.md": PROPOSAL + "\nRevised.", "extra.md": "New material."},
        deleted=["plan.md"],
    )
    drift = drift_of(client, team, task["id"])
    assert drift["material"] is True
    assert drift["counts"] == {
        "checkpoint_advanced": 1,
        "input_changed": 1,
        "input_not_selected": 1,
        "input_removed": 1,
    }
    removed, changed, not_selected, advanced = drift["items"]
    assert removed == {
        "code": "input_removed",
        "material": True,
        "path": "plan.md",
        "frozen_sha256": sha256("Plan v1."),
        "deleted_in_sequence": third["sequence"],
    }
    current_artifact = next(a for a in third["artifacts"] if a["path"] == "proposal.md")
    assert changed == {
        "code": "input_changed",
        "material": True,
        "path": "proposal.md",
        "frozen_sha256": sha256(PROPOSAL),
        "current_sha256": sha256(PROPOSAL + "\nRevised."),
        "current_artifact_id": current_artifact["id"],
    }
    # Leaving a file out of a newer, possibly focused, checkpoint is not a deletion.
    assert not_selected == {
        "code": "input_not_selected",
        "material": False,
        "path": "notes.md",
        "frozen_sha256": sha256("Notes v1."),
    }
    assert advanced["inputs_affected"] is True and advanced["added_paths"] == ["extra.md"]
    listed = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"]
    ).json()
    assert next(t for t in listed["tasks"] if t["id"] == task["id"])["input_drift"] == drift
    assert describe(drift) == (
        "Inputs drifted after freezing (c2 -> c3): "
        "input changed x1, input not selected x1, input removed x1."
    )


def test_a_deletion_undone_later_is_not_reported_as_deleted(client, team):
    second = publish(client, team, {"proposal.md": PROPOSAL, "plan.md": "Plan v1."})
    task = create_request(client, team, checkpoint_id=second["id"]).json()["task"]
    publish(client, team, {"proposal.md": PROPOSAL}, deleted=["plan.md"])
    publish(client, team, {"proposal.md": PROPOSAL, "plan.md": "Plan v1."})
    assert codes(drift_of(client, team, task["id"])) == ["checkpoint_advanced"]
    publish(client, team, {"proposal.md": PROPOSAL})
    drift = drift_of(client, team, task["id"])
    assert codes(drift) == ["input_not_selected", "checkpoint_advanced"]
    assert drift["material"] is False


def test_a_task_on_an_older_checkpoint_drifts_only_after_later_publications(client, team):
    publish(client, team, {"proposal.md": PROPOSAL + "\nVersion two."})
    task = create_request(client, team, checkpoint_id=team["checkpoint"]["id"]).json()["task"]
    drift = task["input_drift"]
    # Choosing an older checkpoint is deliberate; nothing changed after freezing.
    assert drift["items"] == [] and drift["material"] is False
    assert drift["basis"]["sequence"] == 1 and drift["frozen_current"]["sequence"] == 2
    runner = enroll(client, team)
    work = claim(client, runner)
    route = f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}"
    epoch = {"epoch": work["attempt"]["epoch"]}
    acknowledged = client.post(route + "/ack", headers=runner["headers"], json=epoch).json()
    assert acknowledged["input_drift"]["material"] is False

    publish(client, team, {"proposal.md": PROPOSAL + "\nVersion two.", "notes.md": "Notes."})
    drift = drift_of(client, team, task["id"])
    assert codes(drift) == ["checkpoint_advanced"] and drift["material"] is False
    assert drift["items"][0]["checkpoints"] == 1 and drift["items"][0]["added_paths"] == [
        "notes.md"
    ]
    publish(client, team, {"proposal.md": PROPOSAL + "\nVersion three."})
    drift = drift_of(client, team, task["id"])
    assert drift["material"] is True and drift["items"][0]["code"] == "input_changed"
    assert drift["items"][0]["frozen_sha256"] == sha256(PROPOSAL)
    assert drift["items"][0]["current_sha256"] == sha256(PROPOSAL + "\nVersion three.")


def test_older_checkpoint_reverts_and_deletions_are_judged_against_freezing(client, team):
    publish(client, team, {"proposal.md": PROPOSAL + "\nVersion two."})
    reverted = create_request(client, team, checkpoint_id=team["checkpoint"]["id"]).json()["task"]
    # Restoring exactly what the task used is not drift.
    publish(client, team, {"proposal.md": PROPOSAL})
    assert codes(drift_of(client, team, reverted["id"])) == ["checkpoint_advanced"]

    focused = publish(client, team, {"notes.md": "A focused checkpoint."})
    deleted = create_request(client, team, checkpoint_id=team["checkpoint"]["id"]).json()["task"]
    assert deleted["input_drift"]["frozen_current"]["sequence"] == focused["sequence"]
    publish(client, team, {"notes.md": "Still focused."}, deleted=["proposal.md"])
    drift = drift_of(client, team, deleted["id"])
    assert drift["material"] is True
    assert drift["items"][0] == {
        "code": "input_removed",
        "material": True,
        "path": "proposal.md",
        "frozen_sha256": sha256(PROPOSAL),
        "deleted_in_sequence": focused["sequence"] + 1,
    }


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
    # Answering a decision request records a decision; it is reported once, as that.
    ruling = answered_question(client, team, "Choose the retry budget", kind="decision")
    drift = drift_of(client, team, task["id"])
    assert drift["material"] is True
    assert drift["counts"] == {"decision_added": 3, "decision_superseded": 1, "response_added": 1}
    superseded, new, decided, response, acceptance = drift["items"]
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
    assert decided["title"] == ruling["title"] and decided["material"] is True
    assert response == {
        "code": "response_added",
        "material": True,
        "request_id": late["id"],
        "title": "Answered after freezing",
    }
    # Accepting the frozen checkpoint is recorded, but it adds no constraint.
    assert acceptance["decision_id"] == accepted["id"] and acceptance["material"] is False


def test_a_later_decision_superseded_on_a_newer_checkpoint_still_counts(client, team):
    task = create_request(client, team).json()["task"]
    rule = decide(client, team, team["checkpoint"]["id"], "Do not change the public schema")
    newer = publish(client, team, {"proposal.md": PROPOSAL, "notes.md": "Unrelated."})
    revised = decide(
        client, team, newer["id"], "Bump the public schema to v2", supersedes_id=rule["id"]
    )
    drift = drift_of(client, team, task["id"])
    assert drift["material"] is True
    added = next(item for item in drift["items"] if item["code"] == "decision_added")
    assert added["decision_id"] == rule["id"]
    assert added["in_effect_id"] == revised["id"]
    assert added["in_effect_title"] == "Bump the public schema to v2"


def test_accepting_another_checkpoint_does_not_neutralize_a_later_decision(client, team):
    task = create_request(client, team).json()["task"]
    rule = decide(client, team, team["checkpoint"]["id"], "Do not change the public schema")
    newer = publish(client, team, {"proposal.md": PROPOSAL})
    decide(
        client,
        team,
        newer["id"],
        "Accept c2 instead",
        supersedes_id=rule["id"],
        accepts_checkpoint=True,
    )
    drift = drift_of(client, team, task["id"])
    added = next(item for item in drift["items"] if item["code"] == "decision_added")
    assert added["material"] is True and added["accepts_checkpoint"] is False
    assert drift["material"] is True


def test_a_tasks_own_question_is_not_drift_for_that_task(client, team):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    asked = client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/messages",
        headers=runner["headers"],
        json={
            "epoch": work["attempt"]["epoch"],
            "kind": "clarification",
            "body": "Which lease length applies?",
            "to": {"kind": "human", "id": team["alice"]["user"]["id"]},
        },
    )
    assert asked.status_code == 201, asked.text
    client.post(
        f"/v1/requests/{asked.json()['request']['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"response": "Sixty seconds.", "continue_agent": False},
    ).raise_for_status()
    other = create_request(client, team, title="Another task").json()["task"]
    late = answered_question(client, team, "A separate question")
    assert drift_of(client, team, task["id"])["counts"] == {"response_added": 1}
    assert drift_of(client, team, task["id"])["items"][0]["request_id"] == late["id"]
    assert drift_of(client, team, other["id"])["counts"] == {"response_added": 1}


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


def test_older_manifests_fall_back_to_publication_and_answer_times(client, team, database):
    checkpoint = team["checkpoint"]["id"]
    replaced = decide(client, team, checkpoint, "Use leases")
    decide(client, team, checkpoint, "Use fencing", supersedes_id=replaced["id"])
    answered_question(client, team, "Answered before freezing")
    publish(client, team, {"proposal.md": PROPOSAL + "\nVersion two."})
    task = create_request(client, team, checkpoint_id=checkpoint).json()["task"]
    with database.session(write=True) as db:
        row = db.get(Task, task["id"])
        assert row is not None
        # The first manifest schema recorded neither of these.
        del row.manifest["current_checkpoint"], row.manifest["human_responses"]
        for decision in row.manifest["decisions"]:
            del decision["superseded_by"]
        flag_modified(row, "manifest")
    time.sleep(0.01)
    assert drift_of(client, team, task["id"])["items"] == []
    late = answered_question(client, team, "Answered after freezing")
    drift = drift_of(client, team, task["id"])
    assert drift["frozen_current"]["sequence"] == 2
    assert drift["items"] == [
        {
            "code": "response_added",
            "material": True,
            "request_id": late["id"],
            "title": "Answered after freezing",
        }
    ]
    current = next(d for d in task["manifest"]["decisions"] if d["id"] != replaced["id"])
    after = decide(client, team, checkpoint, "Use epochs", supersedes_id=current["id"])
    superseded = drift_of(client, team, task["id"])["items"][0]
    assert superseded["code"] == "decision_superseded"
    assert superseded["superseded_by"] == after["id"]


def test_renewal_reports_a_summary_and_a_drift_stop_is_explicit(client, team, database):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    route = f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}"
    epoch = {"epoch": work["attempt"]["epoch"]}
    # A cursor belongs to one attempt; acknowledgement never accepts one.
    reused = client.post(
        route + "/ack", headers=runner["headers"], json={**epoch, "drift_cursor": 1}
    )
    assert reused.status_code == 422
    acknowledged = client.post(route + "/ack", headers=runner["headers"], json=epoch).json()
    assert acknowledged["input_drift"] == {
        "material": False,
        "counts": {},
        "basis_sequence": 1,
        "current_sequence": 1,
    }
    cursor = acknowledged["drift_cursor"]

    def renew(**extra):
        response = client.post(
            route + "/heartbeat", headers=runner["headers"], json={**epoch, **extra}
        )
        assert response.status_code == 200, response.text
        return response.json()

    # Nothing that can change drift happened: the last observation still holds.
    unchanged = renew(drift_cursor=cursor)
    assert unchanged["input_drift"] is None and unchanged["drift_cursor"] >= cursor
    client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team["bob"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={"body": "A comment does not change inputs."},
    ).raise_for_status()
    assert renew(drift_cursor=unchanged["drift_cursor"])["input_drift"] is None
    publish(client, team, {"proposal.md": PROPOSAL + "\nChanged while running."})
    renewed = renew(drift_cursor=unchanged["drift_cursor"])
    assert renewed["cancellation_requested"] is False
    assert set(renewed["input_drift"]) == SUMMARY_KEYS
    assert renewed["input_drift"]["material"] is True
    assert renewed["input_drift"]["counts"]["input_changed"] == 1
    assert renew()["input_drift"] == renewed["input_drift"]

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
    assert set(stopped.json()["input_drift"]) == SUMMARY_KEYS
    current = detail(client, team, task["id"]).json()
    assert current["failure_reason"] == "inputs_drifted"
    assert current["error"].startswith(
        "The runner stopped because this task's inputs changed after they were frozen."
    )
    assert [attempt["status"] for attempt in current["attempts"]] == ["failed"]
    assert claim(client, runner) == {"task": None}
    state = client.get(f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"])
    request = next(r for r in state.json()["requests"] if r["task_id"] == task["id"])
    assert request["status"] == "failed"
    with database.session() as db:
        stop = db.scalar(
            select(Event).where(
                Event.kind == "task.failed", Event.refs["task_id"].as_string() == task["id"]
            )
        )
        assert stop is not None and stop.refs["reason"] == "inputs_drifted"
        assert stop.refs["drift_at_stop"] == {
            "material": True,
            "counts": {"checkpoint_advanced": 1, "input_changed": 1},
            "basis_sequence": 1,
            "current_sequence": 2,
        }


def test_fresh_drift_sees_a_publication_after_the_workspace_was_loaded(client, team, database):
    if database.sqlite:
        pytest.skip("SQLite write transactions serialize; READ COMMITTED does not.")
    task = create_request(client, team).json()["task"]
    with database.session(write=True) as db:
        row = db.get(Task, task["id"])
        # Loaded, as check_lease does, before another session publishes and commits.
        loaded = db.get(Workspace, task["workspace_id"])
        assert row is not None and loaded is not None
        publish(client, team, {"proposal.md": PROPOSAL + "\nCommitted concurrently."})
        cursor = event_cursor(db)
        drift = task_drift(db, row, fresh=True)
        assert loaded.checkpoint_seq == 2
    assert drift["current"]["sequence"] == 2 and drift["material"] is True
    assert cursor >= drift["current"]["sequence"]


def test_runner_credentials_receive_drift_summaries_only(client, team):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    publish(
        client,
        team,
        {"proposal.md": PROPOSAL + "\nChanged.", "acquisition-target.md": "Sensitive name."},
    )
    decide(client, team, team["checkpoint"]["id"], "A later private decision title")
    work = claim(client, runner)
    assert set(work["task"]["input_drift"]) == SUMMARY_KEYS
    done = client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    )
    assert done.status_code == 200, done.text
    assert set(done.json()["input_drift"]) == SUMMARY_KEYS
    assert set(done.json()["result"]["drift_at_publication"]) == SUMMARY_KEYS | {"observed_at"}
    for leaked in ["acquisition-target.md", "A later private decision title"]:
        assert leaked not in done.text and leaked not in str(work)
    # People who can read the exploration see the full observation.
    published = detail(client, team, task["id"]).json()["result"]["drift_at_publication"]
    assert published["items"][0]["title"] == "A later private decision title"


def test_a_confirmed_cancellation_returns_a_summary(client, team):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    publish(client, team, {"proposal.md": PROPOSAL + "\nChanged.", "secret-plan.md": "Name."})
    client.post(f"/v1/tasks/{task['id']}/cancel", headers=team["bob"]["headers"]).raise_for_status()
    confirmed = client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/cancelled",
        headers=runner["headers"],
        json={"epoch": work["attempt"]["epoch"]},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "cancelled"
    assert set(confirmed.json()["input_drift"]) == SUMMARY_KEYS
    assert "secret-plan.md" not in confirmed.text


def test_publication_snapshot_is_immutable_and_review_records_drift(client, team, database):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    publish(client, team, {"proposal.md": PROPOSAL + "\nPublished during execution."})
    route = f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result"
    published = client.post(route, headers=runner["headers"], json=result_payload(work))
    assert published.status_code == 200, published.text
    snapshot = detail(client, team, task["id"]).json()["result"]["drift_at_publication"]
    assert snapshot["material"] is True and snapshot["observed_at"] > 0
    assert snapshot["current"]["sequence"] == 2
    summary = {
        "material": True,
        "counts": {"checkpoint_advanced": 1, "input_changed": 1},
        "basis_sequence": 1,
        "current_sequence": 2,
    }
    with database.session() as db:
        completed = db.scalar(
            select(Event).where(
                Event.kind == "task.completed", Event.refs["task_id"].as_string() == task["id"]
            )
        )
        assert completed is not None and completed.refs["drift_at_publication"] == summary

    publish(client, team, {"proposal.md": PROPOSAL + "\nChanged again after the result."})
    current = detail(client, team, task["id"]).json()
    assert current["input_drift"]["current"]["sequence"] == 3
    assert current["result"]["drift_at_publication"] == snapshot
    retried = client.post(route, headers=runner["headers"], json=result_payload(work))
    assert retried.status_code == 200, retried.text
    assert detail(client, team, task["id"]).json()["result"] == current["result"]

    reviewed = review(client, team, task["id"], "accepted")
    assert reviewed["latest_review"]["drift_at_review"] == {**summary, "current_sequence": 3}
    assert reviewed["result"]["drift_at_publication"] == snapshot


def test_material_items_come_first_and_lists_are_bounded(client, team):
    files = {f"src/module_{i:02d}.py": f"value = {i}\n" for i in range(50)}
    second = publish(client, team, files)
    task = create_request(client, team, checkpoint_id=second["id"]).json()["task"]
    decide(client, team, second["id"], "Freeze the interface")
    publish(client, team, {path: content + "# changed\n" for path, content in files.items()})
    drift = drift_of(client, team, task["id"])
    assert len(drift["items"]) == MAX_ITEMS and drift["omitted_items"] == 2
    assert drift["counts"] == {"checkpoint_advanced": 1, "decision_added": 1, "input_changed": 50}
    assert drift["items"][0]["code"] == "decision_added"

    other = create_request(client, team).json()["task"]
    publish(client, team, {f"new_{i:02d}.md": "New." for i in range(25)})
    advanced = next(
        item
        for item in drift_of(client, team, other["id"])["items"]
        if item["code"] == "checkpoint_advanced"
    )
    assert len(advanced["added_paths"]) == MAX_PATHS and advanced["added_paths_omitted"] == 5


def test_list_views_compute_drift_per_exploration(client, team):
    second = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={"title": "Second exploration", "goal": "Separate shared state."},
    ).json()
    publish(client, team, {"proposal.md": PROPOSAL}, workspace=second["id"], title="Other")
    other = client.post(
        f"/v1/workspaces/{second['id']}/requests",
        headers={**team["bob"]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Elsewhere",
            "body": "Review the other proposal.",
            "checkpoint_id": client.get(
                f"/v1/workspaces/{second['id']}", headers=team["bob"]["headers"]
            ).json()["workspace"]["current_checkpoint_id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
        },
    ).json()["task"]
    task = create_request(client, team).json()["task"]
    publish(client, team, {"proposal.md": PROPOSAL + "\nChanged here only."})
    dashboard = client.get(f"/v1/projects/{team['project']['id']}", headers=team["bob"]["headers"])
    by_id = {item["id"]: item["input_drift"] for item in dashboard.json()["tasks"]}
    assert by_id[task["id"]]["material"] is True and by_id[other["id"]]["items"] == []
    assert by_id[task["id"]] == drift_of(client, team, task["id"])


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


def test_task_detail_for_a_drifted_task_keeps_a_bounded_query_budget(client, team, database):
    runner = enroll(client, team)
    source = create_request(client, team, title="Source").json()["task"]
    complete(client, team, runner, source["id"])
    task = create_request(client, team, source_task_id=source["id"]).json()["task"]
    publish(client, team, {"notes.md": "Only notes."}, deleted=["proposal.md"])
    decide(client, team, team["checkpoint"]["id"], "A later decision")
    review(client, team, source["id"], "changes_requested")
    statements = []

    def capture(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(database.engine, "before_cursor_execute", capture)
    try:
        drift = drift_of(client, team, task["id"])
    finally:
        event.remove(database.engine, "before_cursor_execute", capture)
    assert drift["counts"] == {
        "checkpoint_advanced": 1,
        "decision_added": 1,
        "input_removed": 1,
        "source_review_changed": 1,
    }
    reads = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    assert len(reads) <= 28, reads
    assert all("WHERE" in statement.upper() for statement in reads)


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
        assert finished["failure_reason"] == "inputs_drifted"
    else:
        # The result is still bound to its frozen inputs; drift is recorded with it.
        assert finished["status"] == "succeeded" and marker.read_text() == "ran"
        assert finished["result"]["drift_at_publication"]["material"] is True


def test_science_and_slurm_runner_profiles_refuse_to_stop_on_drift(tmp_path):
    profile = tmp_path / "runner.json"
    for adapter in ("science", "slurm"):
        profile.write_text(
            json.dumps({"adapter": adapter, "runner_id": "r" * 32, "url": "http://127.0.0.1:9"})
        )
        outcome = CliRunner().invoke(
            app, ["runner", "start", "--profile", str(profile), "--once", "--stop-on-drift"]
        )
        assert outcome.exit_code != 0
        assert "do not accept --stop-on-drift" in str(outcome.exception)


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
    failures: list[BaseException] = []

    def publish_while_running() -> None:
        try:
            deadline = time.monotonic() + 30
            while not started.exists():
                if time.monotonic() > deadline:
                    raise TimeoutError("The recipe never started.")
                time.sleep(0.1)
            with httpx.Client(base_url=http_server, headers=team["alice"]["headers"]) as http:
                draft = http.post(
                    f"/v1/workspaces/{team['workspace']['id']}/checkpoint-drafts",
                    json={
                        "title": "Mid-run change",
                        "summary": "Published while the recipe runs.",
                        "files": [{"path": "proposal.md", "content": PROPOSAL + "\nMid-run."}],
                    },
                ).json()["draft"]
                http.post(
                    f"/v1/checkpoint-drafts/{draft['id']}/publish",
                    json={"manifest_sha256": draft["manifest_sha256"]},
                ).raise_for_status()
        except BaseException as error:
            failures.append(error)

    publisher = threading.Thread(target=publish_while_running)
    publisher.start()
    began = time.monotonic()
    asyncio.run(
        OutboundRunner({**profile, "url": http_server}, config, stop_on_drift=True).run(once=True)
    )
    publisher.join(timeout=30)
    if failures:
        raise failures[0]
    current = detail(client, team, task["id"], person="alice").json()
    assert current["status"] == "failed" and current["failure_reason"] == "inputs_drifted"
    assert started.exists() and not finished.exists()
    assert time.monotonic() - began < 35


def test_describe_reads_full_drift_and_summaries():
    assert describe(None) == ""
    assert describe({"counts": {}}) == ""
    summary = {
        "material": True,
        "counts": {"decision_added": 2},
        "basis_sequence": 3,
        "current_sequence": 3,
    }
    assert describe(summary) == "Inputs drifted after freezing (since c3): decision added x2."


def test_objection_disputes_after_freezing_cause_material_drift_and_wake_runners(
    client, team, database, config
):
    from test_objections import reviewed_task

    source, challenger, gap_finder = reviewed_task(client, team, database, config)
    source_id = source["id"]
    dispute_url = f"/v1/tasks/{source_id}/objections"

    # Pre-freezing dispute on obj-2 is frozen into open_objections and must NOT be drift.
    client.post(
        f"{dispute_url}/obj-2/disputes",
        headers=team["bob"]["headers"],
        json={"note": "Frozen before follow-up."},
    ).raise_for_status()

    # Switch to connector mode before freezing so the follow-up can be claimed by an
    # outbound connector runner and verify lease renewal sees objection.disputed via RELEVANT_EVENTS.
    with database.session(write=True) as db:
        from markov.models import Agent

        db.get(Agent, team["agent"]["id"]).execution_mode = "connector"

    followup = create_request(
        client, team, title="Follow-up on reviewed draft", source_task_id=source_id
    ).json()["task"]
    unrelated = create_request(client, team, title="Unrelated solo task").json()["task"]
    assert followup["input_drift"]["items"] == [] and followup["input_drift"]["material"] is False
    assert followup["manifest"]["dispute_cursor"] > 0

    runner = enroll(client, team)
    work = claim(client, runner)
    assert work["task"]["id"] == followup["id"]
    attempt_route = f"/v1/tasks/{followup['id']}/attempts/{work['attempt']['id']}"
    epoch = {"epoch": work["attempt"]["epoch"]}
    ack = client.post(attempt_route + "/ack", headers=runner["headers"], json=epoch).json()
    assert ack["input_drift"]["material"] is False
    cursor = ack["drift_cursor"]
    assert (
        client.post(
            attempt_route + "/heartbeat",
            headers=runner["headers"],
            json={**epoch, "drift_cursor": cursor},
        ).json()["input_drift"]
        is None
    )

    # Record new disputes AFTER freezing: one on previously undisputed obj-1 and a second on obj-2.
    secret_title_note = "Sensitive private disagreement detail"
    ev1 = client.post(
        f"{dispute_url}/obj-1/disputes",
        headers=team["alice"]["headers"],
        json={"note": secret_title_note},
    )
    assert ev1.status_code == 201, ev1.text
    ev2 = client.post(
        f"{dispute_url}/obj-2/disputes",
        headers=team["alice"]["headers"],
        json={"note": "Second disagreement after freezing."},
    )
    assert ev2.status_code == 201, ev2.text

    # Lease renewal immediately detects objection.disputed and returns a summary without titles/notes.
    renewed = client.post(
        attempt_route + "/heartbeat",
        headers=runner["headers"],
        json={**epoch, "drift_cursor": cursor},
    )
    assert renewed.status_code == 200, renewed.text
    assert set(renewed.json()["input_drift"]) == SUMMARY_KEYS
    assert renewed.json()["input_drift"]["material"] is True
    assert renewed.json()["input_drift"]["counts"] == {"objection_disputed": 2}
    assert secret_title_note not in renewed.text and source["title"] not in renewed.text

    # Human task view sees full material drift items, ordered alongside source_review_changed.
    current_source = detail(client, team, source_id).json()
    reviewed = client.post(
        f"/v1/tasks/{source_id}/review",
        headers={**team["bob"]["headers"], "If-Match": str(current_source["version"])},
        json={
            "status": "changes_requested",
            "criteria": [{"criterion_id": "ac-1", "status": "not_met"}],
        },
    )
    assert reviewed.status_code == 200, reviewed.text
    publish(client, team, {"proposal.md": PROPOSAL + "\nChanged later."})
    drift = drift_of(client, team, followup["id"])
    assert drift["material"] is True
    assert codes(drift) == [
        "source_review_changed",
        "objection_disputed",
        "objection_disputed",
        "input_changed",
        "checkpoint_advanced",
    ]
    disputed_items = [item for item in drift["items"] if item["code"] == "objection_disputed"]
    assert [
        (i["objection_id"], i["disputes"], i["status"], i["severity"]) for i in disputed_items
    ] == [
        ("obj-1", 1, "addressed", "blocker"),
        ("obj-2", 1, "rejected", "major"),
    ]
    assert disputed_items[0]["task_id"] == source_id
    assert disputed_items[0]["title"] == source["title"]
    assert disputed_items[0]["event_id"] == ev1.json()["id"]
    assert "obj-1" in disputed_items[0]["summary"]
    assert secret_title_note not in str(drift)

    # Unrelated tasks never receive objection_disputed drift.
    assert "objection_disputed" not in drift_of(client, team, unrelated["id"])["counts"]
    assert "objection disputed x2" in describe(drift)

    # Brief lists the drifted follow-up task.
    brief = client.get(
        f"/v1/workspaces/{team['workspace']['id']}/brief", headers=team["bob"]["headers"]
    ).json()
    brief_item = next(item for item in brief["input_drift"] if item["task_id"] == followup["id"])
    assert brief_item["counts"]["objection_disputed"] == 2
    assert challenger["id"] and gap_finder["id"]


def test_objection_disputed_drift_across_hops_and_legacy_manifests(client, team, database, config):
    from test_objections import reviewed_task, run

    source, challenger, gap_finder = reviewed_task(client, team, database, config)
    source_id = source["id"]
    # Pre-freezing dispute on obj-2 so open_objections has obj-2 (dispute_count=1) and obj-3 (0).
    client.post(
        f"/v1/tasks/{source_id}/objections/obj-2/disputes",
        headers=team["bob"]["headers"],
        json={"note": "Before hop 1."},
    ).raise_for_status()

    plain_hop1 = create_request(client, team, title="Plain hop 1", source_task_id=source_id).json()[
        "task"
    ]
    run(database, config, plain_hop1["id"])
    reviewed_hop1 = create_request(
        client,
        team,
        title="Reviewed hop 1",
        source_task_id=source_id,
        acceptance_criteria=["Name remaining gaps."],
        peer_agent_id=challenger["id"],
        gap_finder_agent_id=gap_finder["id"],
    ).json()["task"]
    run(database, config, reviewed_hop1["id"])
    plain_hop2 = create_request(
        client, team, title="Plain hop 2", source_task_id=plain_hop1["id"]
    ).json()["task"]
    after_reviewed = create_request(
        client, team, title="After reviewed hop", source_task_id=reviewed_hop1["id"]
    ).json()["task"]

    # Simulate a legacy manifest frozen before dispute_cursor existed.
    legacy = create_request(
        client, team, title="Legacy follow-up", source_task_id=source_id
    ).json()["task"]
    with database.session(write=True) as db:
        row = db.get(Task, legacy["id"])
        assert row is not None
        del row.manifest["dispute_cursor"]
        flag_modified(row, "manifest")
    assert drift_of(client, team, legacy["id"])["items"] == []

    # Dispute obj-3 (carried by plain_hop2) and obj-1 (NOT carried by plain_hop2) on `source`.
    client.post(
        f"/v1/tasks/{source_id}/objections/obj-3/disputes",
        headers=team["alice"]["headers"],
        json={"note": "Disputing carried obj-3."},
    ).raise_for_status()
    client.post(
        f"/v1/tasks/{source_id}/objections/obj-1/disputes",
        headers=team["alice"]["headers"],
        json={"note": "Disputing obj-1."},
    ).raise_for_status()

    # Direct follow-ups see both obj-1 and obj-3; plain_hop2 sees only inherited obj-3;
    # after_reviewed (past a task with its own critique round) sees neither from `source`.
    assert [i["objection_id"] for i in drift_of(client, team, plain_hop1["id"])["items"]] == [
        "obj-1",
        "obj-3",
    ]
    assert [i["objection_id"] for i in drift_of(client, team, plain_hop2["id"])["items"]] == [
        "obj-3"
    ]
    assert drift_of(client, team, after_reviewed["id"])["items"] == []
    assert [i["objection_id"] for i in drift_of(client, team, legacy["id"])["items"]] == [
        "obj-1",
        "obj-3",
    ]


def test_plain_followup_chain_refreshes_intervening_disputes_and_ignores_pending_seq(
    client, team, database, config
):
    from test_objections import reviewed_task, run

    from markov.events import emit
    from markov.objections import dispute_events_for

    source, _, _ = reviewed_task(client, team, database, config)
    source_id = source["id"]

    # Plain follow-up B freezes A's initial open objection (obj-3, 0 disputes).
    hop_b = create_request(client, team, title="Plain B", source_task_id=source_id).json()["task"]
    assert [(o["id"], o["dispute_count"]) for o in hop_b["manifest"]["open_objections"]] == [
        ("obj-3", 0)
    ]
    run(database, config, hop_b["id"])

    # Between B and C, people dispute both obj-3 (open) and obj-1 (previously addressed).
    client.post(
        f"/v1/tasks/{source_id}/objections/obj-3/disputes",
        headers=team["bob"]["headers"],
        json={"note": "Still missing lease expiry."},
    ).raise_for_status()
    client.post(
        f"/v1/tasks/{source_id}/objections/obj-1/disputes",
        headers=team["alice"]["headers"],
        json={"note": "The quoted revision omits fencing."},
    ).raise_for_status()

    # Plain follow-up C (source_task_id=B) refreshes from A's ledger + current disputes!
    hop_c = create_request(client, team, title="Plain C", source_task_id=hop_b["id"]).json()["task"]
    carried_c = hop_c["manifest"]["open_objections"]
    assert [(o["id"], o["dispute_count"]) for o in carried_c] == [("obj-1", 1), ("obj-3", 1)]
    assert carried_c[0]["disputes"] == ["The quoted revision omits fencing."]
    assert carried_c[1]["disputes"] == ["Still missing lease expiry."]
    # Nothing changed after C froze its inputs -> no false drift on C, while B does drift.
    assert hop_c["input_drift"]["items"] == [] and hop_c["input_drift"]["material"] is False
    assert [i["objection_id"] for i in drift_of(client, team, hop_b["id"])["items"]] == [
        "obj-1",
        "obj-3",
    ]

    # Legacy inherited manifest without dispute_cursor must NOT report pre-C disputes as drift.
    legacy_c = create_request(
        client, team, title="Legacy Plain C", source_task_id=hop_b["id"]
    ).json()["task"]
    with database.session(write=True) as db:
        row = db.get(Task, legacy_c["id"])
        assert row is not None
        del row.manifest["dispute_cursor"]
        # Simulate pre-fix stale inherited count (0) from B.
        for item in row.manifest["open_objections"]:
            item["disputes"] = []
            item["dispute_count"] = 0
        flag_modified(row, "manifest")
    assert drift_of(client, team, legacy_c["id"])["items"] == []

    # A later dispute AFTER C was created DOES trigger material drift on C (and legacy_c).
    time.sleep(0.01)
    client.post(
        f"/v1/tasks/{source_id}/objections/obj-3/disputes",
        headers=team["alice"]["headers"],
        json={"note": "Post-C disagreement on obj-3."},
    ).raise_for_status()
    drift_c = drift_of(client, team, hop_c["id"])
    assert drift_c["material"] is True
    assert [(i["objection_id"], i["disputes"]) for i in drift_c["items"]] == [("obj-3", 1)]
    assert [i["objection_id"] for i in drift_of(client, team, legacy_c["id"])["items"]] == ["obj-3"]

    # Low #7: uncommitted negative-seq disputes are consistently excluded when committed_only=True.
    with database.session(write=True) as db:
        ws = db.get(Workspace, team["workspace"]["id"])
        assert ws is not None
        before_count = len(dispute_events_for(db, ws.id, [source_id], committed_only=True))
        pending = emit(
            db,
            ws,
            "objection.disputed",
            "Pending same-tx dispute",
            team["bob"]["user"]["id"],
            refs={"task_id": source_id, "objection_id": "obj-2", "note": "Uncommitted"},
        )
        assert pending.seq < 0
        after_count = len(dispute_events_for(db, ws.id, [source_id], committed_only=True))
        assert after_count == before_count
        db.rollback()


def test_many_disputes_on_other_tasks_or_objections_never_hide_watched_disputes(
    client, team, database, config
):
    from test_objections import CRITERIA, reviewed_task, run

    watched, challenger, gap_finder = reviewed_task(client, team, database, config)
    noisy_created = create_request(
        client,
        team,
        title="Noisy sibling task",
        acceptance_criteria=CRITERIA,
        peer_agent_id=challenger["id"],
        gap_finder_agent_id=gap_finder["id"],
    )
    assert noisy_created.status_code == 201, noisy_created.text
    noisy_id = noisy_created.json()["task"]["id"]
    run(database, config, noisy_id)

    # Record an early dispute on watched/obj-2, followed by many disputes on obj-1 and noisy.
    client.post(
        f"/v1/tasks/{watched['id']}/objections/obj-2/disputes",
        headers=team["bob"]["headers"],
        json={"note": "Early watched obj-2 disagreement."},
    ).raise_for_status()
    for index in range(25):
        client.post(
            f"/v1/tasks/{watched['id']}/objections/obj-1/disputes",
            headers=team["bob"]["headers"],
            json={"note": f"Watched obj-1 dispute #{index}"},
        ).raise_for_status()
        client.post(
            f"/v1/tasks/{noisy_id}/objections/obj-1/disputes",
            headers=team["alice"]["headers"],
            json={"note": f"Noisy task dispute #{index}"},
        ).raise_for_status()

    fu_watched = create_request(
        client, team, title="Follow-up watched", source_task_id=watched["id"]
    ).json()["task"]
    fu_noisy = create_request(
        client, team, title="Follow-up noisy", source_task_id=noisy_id
    ).json()["task"]
    carried_by_id = {item["id"]: item for item in fu_watched["manifest"]["open_objections"]}
    assert set(carried_by_id) == {"obj-1", "obj-2", "obj-3"}
    assert carried_by_id["obj-2"]["disputes"] == ["Early watched obj-2 disagreement."]
    assert carried_by_id["obj-1"]["dispute_count"] == 25

    # Now record post-freeze disputes: 1 early on watched/obj-2, then 25 on noisy and watched/obj-1.
    client.post(
        f"/v1/tasks/{watched['id']}/objections/obj-2/disputes",
        headers=team["alice"]["headers"],
        json={"note": "Post-freeze obj-2 disagreement."},
    ).raise_for_status()
    for index in range(25):
        client.post(
            f"/v1/tasks/{watched['id']}/objections/obj-1/disputes",
            headers=team["alice"]["headers"],
            json={"note": f"Post-freeze watched obj-1 #{index}"},
        ).raise_for_status()
        client.post(
            f"/v1/tasks/{noisy_id}/objections/obj-1/disputes",
            headers=team["bob"]["headers"],
            json={"note": f"Post-freeze noisy obj-1 #{index}"},
        ).raise_for_status()

    ws_tasks = {
        item["id"]: item["input_drift"]
        for item in client.get(
            f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"]
        ).json()["tasks"]
    }
    assert [(i["objection_id"], i["disputes"]) for i in ws_tasks[fu_watched["id"]]["items"]] == [
        ("obj-1", 25),
        ("obj-2", 1),
    ]
    assert [(i["objection_id"], i["disputes"]) for i in ws_tasks[fu_noisy["id"]]["items"]] == [
        ("obj-1", 25)
    ]


def test_research_publication_superseded_causes_material_drift_and_wakes_runners(
    client, team, database
):
    from test_studio_catalog import catalog, publication

    from markov.models import Agent

    items = catalog(client, team)
    problem_v1 = items["problem"]
    spec_v1 = items["spec"]

    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "connector"

    watched = create_request(
        client,
        team,
        title="Analyze frozen research definitions",
        research_publication_ids=[problem_v1["id"], spec_v1["id"]],
    ).json()["task"]
    unrelated = create_request(client, team, title="Task without research refs").json()["task"]
    assert watched["input_drift"]["items"] == [] and watched["input_drift"]["material"] is False

    runner = enroll(client, team)
    work = claim(client, runner)
    assert work["task"]["id"] == watched["id"]
    attempt_route = f"/v1/tasks/{watched['id']}/attempts/{work['attempt']['id']}"
    epoch = {"epoch": work["attempt"]["epoch"]}
    ack = client.post(attempt_route + "/ack", headers=runner["headers"], json=epoch).json()
    assert ack["input_drift"]["material"] is False
    cursor = ack["drift_cursor"]

    # Publishing a publication with a DIFFERENT key (v1 and even v2) never causes false drift.
    other_v1 = publication(
        client,
        team,
        "other-problem-key",
        {**problem_v1["content"], "comparison_key": "other-v1"},
        title="Unrelated problem v1",
    )
    assert (
        client.post(
            attempt_route + "/heartbeat",
            headers=runner["headers"],
            json={**epoch, "drift_cursor": cursor},
        ).json()["input_drift"]
        is None
    )
    publication(
        client,
        team,
        "other-problem-key",
        {**problem_v1["content"], "comparison_key": "other-v2"},
        title="Unrelated problem v2",
        previous_id=other_v1["id"],
    )
    after_other = client.post(
        attempt_route + "/heartbeat",
        headers=runner["headers"],
        json={**epoch, "drift_cursor": cursor},
    ).json()
    assert after_other["input_drift"] is not None
    assert after_other["input_drift"]["material"] is False
    assert drift_of(client, team, watched["id"])["items"] == []
    cursor = after_other["drift_cursor"]

    # Superseding the frozen (kind, key) causes material drift and wakes the runner heartbeat.
    secret_title = "Sensitive revised problem title"
    problem_v2 = publication(
        client,
        team,
        problem_v1["key"],
        {**problem_v1["content"], "comparison_key": "revised-v2"},
        title=secret_title,
        previous_id=problem_v1["id"],
    )
    renewed = client.post(
        attempt_route + "/heartbeat",
        headers=runner["headers"],
        json={**epoch, "drift_cursor": cursor},
    )
    assert renewed.status_code == 200, renewed.text
    assert set(renewed.json()["input_drift"]) == SUMMARY_KEYS
    assert renewed.json()["input_drift"]["material"] is True
    assert renewed.json()["input_drift"]["counts"] == {"research_publication_superseded": 1}
    assert secret_title not in renewed.text and problem_v1["key"] not in renewed.text

    current = detail(client, team, watched["id"]).json()
    assert current["manifest_sha256"] == watched["manifest_sha256"]
    assert current["manifest"]["research_refs"] == watched["manifest"]["research_refs"]
    drift = current["input_drift"]
    assert drift["material"] is True
    assert drift["counts"] == {"research_publication_superseded": 1}
    assert drift["items"] == [
        {
            "code": "research_publication_superseded",
            "material": True,
            "kind": "problem",
            "key": problem_v1["key"],
            "frozen_version": 1,
            "current_version": 2,
            "current_id": problem_v2["id"],
            "title": secret_title,
            "summary": (
                f"Research problem {secret_title} ({problem_v1['key']}) advanced from v1 to v2."
            ),
        }
    ]
    assert "research publication superseded x1" in describe(drift)
    assert drift_of(client, team, unrelated["id"])["items"] == []

    # Publishing v3 updates the single drift item to report v1 -> v3.
    problem_v3 = publication(
        client,
        team,
        problem_v1["key"],
        {**problem_v1["content"], "comparison_key": "revised-v3"},
        title="Problem v3",
        previous_id=problem_v2["id"],
    )
    drift_v3 = drift_of(client, team, watched["id"])
    assert drift_v3["counts"] == {"research_publication_superseded": 1}
    assert drift_v3["items"][0]["frozen_version"] == 1
    assert drift_v3["items"][0]["current_version"] == 3
    assert drift_v3["items"][0]["current_id"] == problem_v3["id"]

    # Exploration brief surfaces the drifted task.
    brief = client.get(
        f"/v1/workspaces/{team['workspace']['id']}/brief", headers=team["bob"]["headers"]
    ).json()
    brief_item = next(item for item in brief["input_drift"] if item["task_id"] == watched["id"])
    assert brief_item["counts"]["research_publication_superseded"] == 1


def test_research_figure_annotation_after_freezing_causes_material_drift_and_wakes_runners(
    client, team, database
):
    from test_studio_catalog import catalog
    from test_studio_figures import figure
    from test_studio_runs import imported

    from markov.events import emit
    from markov.models import Agent, FigureAnnotation
    from markov.tasks import scope_fields

    items = catalog(client, team)
    result, _ = imported(client, team, items)
    plot = figure(client, team, items, [result["result"]["id"]], title="Convergence comparison")

    def add_annotation(body: str, person: str = "bob"):
        response = client.post(
            f"/v1/research/figures/{plot['id']}/annotations",
            headers={**team[person]["headers"], "Idempotency-Key": uuid.uuid4().hex},
            json={
                "body": body,
                "selection": {"kind": "points", "result_ids": [result["result"]["id"]]},
            },
        )
        assert response.status_code == 201, response.text
        return response.json()

    pre_ann = add_annotation("Pre-freeze annotation must never count as drift.")

    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "connector"

    # Task A: created via annotation handoff (freezes pre_ann + plot figure ref).
    ann_handoff = client.post(
        f"/v1/research/annotations/{pre_ann['id']}/requests",
        headers={**team["bob"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Analyze annotated figure",
            "body": "Explain the convergence slope.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "research_publication_ids": [result["result"]["id"]],
        },
    )
    assert ann_handoff.status_code == 201, ann_handoff.text
    task_a = ann_handoff.json()["task"]
    assert task_a["manifest"]["annotation_cursor"] > 0

    # Task B: freezes the figure publication ref directly (without source_annotation_id).
    task_b = create_request(
        client,
        team,
        title="Analyze figure ref directly",
        research_publication_ids=[plot["id"]],
    ).json()["task"]

    # Task C: simulate a legacy manifest frozen before annotation_cursor existed.
    task_c = create_request(
        client,
        team,
        title="Legacy figure task",
        research_publication_ids=[plot["id"]],
    ).json()["task"]
    with database.session(write=True) as db:
        row = db.get(Task, task_c["id"])
        assert row is not None
        del row.manifest["annotation_cursor"]
        flag_modified(row, "manifest")

    for tid in (task_a["id"], task_b["id"], task_c["id"]):
        assert drift_of(client, team, tid)["items"] == []

    runner = enroll(client, team)
    work = claim(client, runner)
    assert work["task"]["id"] == task_a["id"]
    attempt_route = f"/v1/tasks/{task_a['id']}/attempts/{work['attempt']['id']}"
    epoch = {"epoch": work["attempt"]["epoch"]}
    ack = client.post(attempt_route + "/ack", headers=runner["headers"], json=epoch).json()
    assert ack["input_drift"]["material"] is False
    cursor = ack["drift_cursor"]

    # Add two new annotations AFTER freezing (sleep briefly so legacy created_at > task.created_at).
    time.sleep(0.01)
    secret_body = "Private sensitive annotation body that must never leak"
    post_ann1 = add_annotation(secret_body, person="alice")
    post_ann2 = add_annotation("Second post-freeze note.", person="bob")
    assert post_ann1["id"] != post_ann2["id"]

    # Runner heartbeat wakes via research.figure.annotated and receives a leak-free summary.
    renewed = client.post(
        attempt_route + "/heartbeat",
        headers=runner["headers"],
        json={**epoch, "drift_cursor": cursor},
    )
    assert renewed.status_code == 200, renewed.text
    assert set(renewed.json()["input_drift"]) == SUMMARY_KEYS
    assert renewed.json()["input_drift"]["material"] is True
    assert renewed.json()["input_drift"]["counts"] == {"research_annotation_added": 1}
    assert secret_body not in renewed.text and plot["title"] not in renewed.text

    for tid in (task_a["id"], task_b["id"], task_c["id"]):
        drift = drift_of(client, team, tid)
        assert drift["material"] is True
        assert drift["counts"] == {"research_annotation_added": 1}
        item = drift["items"][0]
        assert item["code"] == "research_annotation_added"
        assert item["material"] is True
        assert item["figure_id"] == plot["id"]
        assert item["key"] == plot["key"]
        assert item["version"] == 1
        assert item["title"] == "Convergence comparison"
        assert item["annotations"] == 2
        assert item["latest_annotation_id"] == post_ann2["id"]
        assert item["event_id"]
        assert "2 new annotations" in item["summary"]
        assert secret_body not in str(drift)

    # Publishing v2 of the same figure reports BOTH codes in canonical ORDER.
    plot_v2 = figure(
        client,
        team,
        items,
        [result["result"]["id"]],
        previous_id=plot["id"],
        chart="line",
        title="Convergence comparison v2",
    )
    combined = drift_of(client, team, task_a["id"])
    assert codes(combined) == ["research_publication_superseded", "research_annotation_added"]
    assert combined["items"][0]["current_id"] == plot_v2["id"]
    assert combined["items"][0]["current_version"] == 2

    # Uncommitted negative-seq annotation events are excluded consistently from drift.
    with database.session(write=True) as db:
        ws = db.get(Workspace, team["workspace"]["id"])
        row_a = db.get(Task, task_a["id"])
        assert ws is not None and row_a is not None
        before_count = task_drift(db, row_a)["items"][1]["annotations"]
        pending_ann = FigureAnnotation(
            **scope_fields(ws),
            figure_id=plot["id"],
            author_id=team["alice"]["user"]["id"],
            body="Pending same-tx annotation",
            selection={"kind": "points", "result_ids": [result["result"]["id"]]},
            idempotency_key=uuid.uuid4().hex,
            payload_sha256=sha256("pending"),
        )
        db.add(pending_ann)
        db.flush()
        pending_ev = emit(
            db,
            ws,
            "research.figure.annotated",
            "Pending annotation",
            team["alice"]["user"]["id"],
            refs={"figure_id": plot["id"], "annotation_id": pending_ann.id},
        )
        assert pending_ev.seq < 0
        after_count = task_drift(db, row_a)["items"][1]["annotations"]
        assert after_count == before_count
        db.rollback()


def test_research_drift_is_isolated_across_explorations_and_batch_loaded(client, team, database):
    from test_studio_catalog import catalog, publication
    from test_studio_figures import figure
    from test_studio_runs import imported

    from markov.models import Agent

    items = catalog(client, team)
    result, _ = imported(client, team, items)
    plot = figure(client, team, items, [result["result"]["id"]], title="Primary figure")

    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "connector"

    primary_tasks = [
        create_request(
            client,
            team,
            title=f"Primary research task #{i}",
            research_publication_ids=[items["problem"]["id"], plot["id"]],
        ).json()["task"]
        for i in range(6)
    ]

    # Build a sibling exploration with the EXACT same (kind, key) publications and figure!
    sibling = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={"title": "Sibling exploration", "goal": "Isolated research space."},
    ).json()
    sibling_cp = publish(
        client, team, {"proposal.md": PROPOSAL}, workspace=sibling["id"], title="Sibling c1"
    )
    sibling_team = {**team, "workspace": sibling, "checkpoint": sibling_cp}
    sibling_items = catalog(client, sibling_team)
    sibling_result, _ = imported(client, sibling_team, sibling_items)
    sibling_plot = figure(
        client, sibling_team, sibling_items, [sibling_result["result"]["id"]], title="Sibling fig"
    )
    # Supersede the same problem key and annotate the sibling figure in the sibling exploration.
    publication(
        client,
        sibling_team,
        sibling_items["problem"]["key"],
        {**sibling_items["problem"]["content"], "comparison_key": "sibling-v2"},
        title="Sibling problem v2",
        previous_id=sibling_items["problem"]["id"],
    )
    client.post(
        f"/v1/research/figures/{sibling_plot['id']}/annotations",
        headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "body": "Sibling annotation",
            "selection": {"kind": "points", "result_ids": [sibling_result["result"]["id"]]},
        },
    ).raise_for_status()

    # Cross-workspace isolation: primary exploration sees ZERO drift!
    for task in primary_tasks:
        assert drift_of(client, team, task["id"])["items"] == []

    # Research decision v1 wakes runner heartbeat via research.decision.published (decision_added).
    runner = enroll(client, team)
    work = claim(client, runner)
    assert work["task"]["id"] == primary_tasks[0]["id"]
    attempt_route = f"/v1/tasks/{primary_tasks[0]['id']}/attempts/{work['attempt']['id']}"
    epoch = {"epoch": work["attempt"]["epoch"]}
    ack = client.post(attempt_route + "/ack", headers=runner["headers"], json=epoch).json()
    cursor = ack["drift_cursor"]
    dec = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/research/decisions",
        headers=team["alice"]["headers"],
        json={
            "key": "step-choice",
            "title": "Prefer 1000 steps",
            "checkpoint_id": team["checkpoint"]["id"],
            "publication_ids": [plot["id"]],
            "choice": "keep",
            "rationale": "Meets accuracy budget.",
        },
    )
    assert dec.status_code == 201, dec.text
    renewed = client.post(
        attempt_route + "/heartbeat",
        headers=runner["headers"],
        json={**epoch, "drift_cursor": cursor},
    ).json()
    assert renewed["input_drift"] is not None
    assert renewed["input_drift"]["counts"]["decision_added"] == 1

    # Now trigger research drift in primary exploration and check batch-loading query budget.
    publication(
        client,
        team,
        items["problem"]["key"],
        {**items["problem"]["content"], "comparison_key": "primary-v2"},
        title="Primary problem v2",
        previous_id=items["problem"]["id"],
    )
    client.post(
        f"/v1/research/figures/{plot['id']}/annotations",
        headers={**team["bob"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "body": "Primary post-freeze note",
            "selection": {"kind": "points", "result_ids": [result["result"]["id"]]},
        },
    ).raise_for_status()

    statements: list[str] = []

    def capture(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(database.engine, "before_cursor_execute", capture)
    try:
        ws_view = client.get(
            f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"]
        )
        assert ws_view.status_code == 200, ws_view.text
    finally:
        event.remove(database.engine, "before_cursor_execute", capture)

    by_id = {item["id"]: item["input_drift"] for item in ws_view.json()["tasks"]}
    for task in primary_tasks:
        assert by_id[task["id"]]["counts"] == {
            "decision_added": 1,
            "research_annotation_added": 1,
            "research_publication_superseded": 1,
        }
    reads = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    pub_reads = [s for s in reads if "research_publications" in s.lower()]
    ann_reads = [s for s in reads if "figure_annotations" in s.lower()]
    # Batch-loaded ONCE per exploration (not once per task) with no IN (...) list.
    assert len(pub_reads) == 1 and " IN " not in pub_reads[0].upper()
    assert len(ann_reads) == 1 and " IN " not in ann_reads[0].upper()
    assert all("WHERE" in statement.upper() for statement in reads)


def test_deliberately_freezing_historical_research_publication_drifts_only_on_later_versions(
    client, team, database
):
    from test_studio_catalog import catalog, publication

    items = catalog(client, team)
    problem_v1 = items["problem"]
    problem_v2 = publication(
        client,
        team,
        problem_v1["key"],
        {**problem_v1["content"], "comparison_key": "historical-v2"},
        title="Problem v2",
        previous_id=problem_v1["id"],
    )

    # (a) Deliberately freeze v1 while v2 already exists -> ZERO immediate drift.
    historical = create_request(
        client,
        team,
        title="Inspect historical v1",
        research_publication_ids=[problem_v1["id"]],
    ).json()["task"]
    assert historical["manifest"]["research_baselines"] == {f"problem:{problem_v1['key']}": 2}
    assert historical["input_drift"]["items"] == []
    assert historical["input_drift"]["material"] is False

    # (b) Freeze BOTH v1 and v2 while v2 is current -> ZERO immediate drift.
    both = create_request(
        client,
        team,
        title="Compare v1 and v2",
        research_publication_ids=[problem_v1["id"], problem_v2["id"]],
    ).json()["task"]
    assert both["manifest"]["research_baselines"] == {f"problem:{problem_v1['key']}": 2}
    assert both["input_drift"]["items"] == []
    assert both["input_drift"]["material"] is False

    # (c) Legacy manifest lacking research_baselines also avoids false immediate drift.
    legacy = create_request(
        client,
        team,
        title="Legacy historical v1",
        research_publication_ids=[problem_v1["id"]],
    ).json()["task"]
    with database.session(write=True) as db:
        row = db.get(Task, legacy["id"])
        assert row is not None
        del row.manifest["research_baselines"]
        flag_modified(row, "manifest")
    assert drift_of(client, team, legacy["id"])["items"] == []

    # Publishing v3 AFTER freezing causes a single material drift item on each task.
    time.sleep(0.01)
    problem_v3 = publication(
        client,
        team,
        problem_v1["key"],
        {**problem_v1["content"], "comparison_key": "historical-v3"},
        title="Problem v3",
        previous_id=problem_v2["id"],
    )

    hist_drift = drift_of(client, team, historical["id"])
    assert hist_drift["material"] is True
    assert hist_drift["counts"] == {"research_publication_superseded": 1}
    assert hist_drift["items"][0]["frozen_version"] == 1
    assert hist_drift["items"][0]["current_version"] == 3
    assert hist_drift["items"][0]["current_id"] == problem_v3["id"]

    both_drift = drift_of(client, team, both["id"])
    assert both_drift["material"] is True
    assert both_drift["counts"] == {"research_publication_superseded": 1}
    assert len(both_drift["items"]) == 1
    assert both_drift["items"][0]["frozen_version"] == 2
    assert both_drift["items"][0]["current_version"] == 3
    assert both_drift["items"][0]["current_id"] == problem_v3["id"]

    legacy_drift = drift_of(client, team, legacy["id"])
    assert legacy_drift["material"] is True
    assert legacy_drift["counts"] == {"research_publication_superseded": 1}
    assert legacy_drift["items"][0]["frozen_version"] == 1
    assert legacy_drift["items"][0]["current_version"] == 3


def test_malformed_research_manifest_entries_and_negative_annotation_cursor_never_crash(
    client, team, database
):
    from test_studio_catalog import catalog, publication
    from test_studio_figures import figure
    from test_studio_runs import imported

    from markov.events import emit
    from markov.models import FigureAnnotation
    from markov.tasks import scope_fields

    items = catalog(client, team)
    result, _ = imported(client, team, items)
    plot = figure(client, team, items, [result["result"]["id"]], title="Malformed check figure")
    task = create_request(
        client,
        team,
        title="Task with corrupted legacy research manifest",
        research_publication_ids=[plot["id"]],
    ).json()["task"]

    with database.session(write=True) as db:
        row = db.get(Task, task["id"])
        assert row is not None
        row.manifest["research_refs"] = [
            None,
            "not-a-dict",
            {"version": "bad"},
            {"kind": "problem", "key": items["problem"]["key"], "version": "bad"},
            {"kind": "problem", "key": items["problem"]["key"], "version": True},
            {"kind": "problem", "key": items["problem"]["key"], "version": 0},
            {
                "id": plot["id"],
                "kind": "figure",
                "key": plot["key"],
                "version": 1,
                "sha256": plot["sha256"],
            },
        ]
        row.manifest["research_annotations"] = [
            None,
            "not-a-dict",
            {"id": 123, "figure_id": plot["id"]},
        ]
        row.manifest["research_baselines"] = {
            f"problem:{items['problem']['key']}": "bad",
            f"figure:{plot['key']}": True,
        }
        row.manifest["annotation_cursor"] = -2
        flag_modified(row, "manifest")

    # Superseding problem does not crash on malformed refs; malformed entries are ignored cleanly.
    publication(
        client,
        team,
        items["problem"]["key"],
        {**items["problem"]["content"], "comparison_key": "after-corrupt"},
        title="Problem v2",
        previous_id=items["problem"]["id"],
    )
    assert drift_of(client, team, task["id"])["items"] == []

    # Even with annotation_cursor == -2, uncommitted negative-seq events (e.g. seq == -1)
    # are unconditionally excluded by Event.seq > 0.
    with database.session(write=True) as db:
        ws = db.get(Workspace, team["workspace"]["id"])
        row = db.get(Task, task["id"])
        assert ws is not None and row is not None
        pending_ann = FigureAnnotation(
            **scope_fields(ws),
            figure_id=plot["id"],
            author_id=team["alice"]["user"]["id"],
            body="Uncommitted negative-seq annotation",
            selection={"kind": "points", "result_ids": [result["result"]["id"]]},
            idempotency_key=uuid.uuid4().hex,
            payload_sha256=sha256("pending-neg"),
        )
        db.add(pending_ann)
        db.flush()
        pending_ev = emit(
            db,
            ws,
            "research.figure.annotated",
            "Pending annotation",
            team["alice"]["user"]["id"],
            refs={"figure_id": plot["id"], "annotation_id": pending_ann.id},
        )
        assert pending_ev.seq == -1
        assert task_drift(db, row)["items"] == []
        db.rollback()

    # A real committed post-freeze annotation still triggers drift via legacy timestamp fallback.
    time.sleep(0.01)
    client.post(
        f"/v1/research/figures/{plot['id']}/annotations",
        headers={**team["bob"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "body": "Committed post-freeze annotation",
            "selection": {"kind": "points", "result_ids": [result["result"]["id"]]},
        },
    ).raise_for_status()
    drift = drift_of(client, team, task["id"])
    assert drift["material"] is True
    assert drift["counts"] == {"research_annotation_added": 1}
