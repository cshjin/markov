import copy
import json

import pytest
from conftest import register
from sqlalchemy import select
from test_collaboration import create_request, request_body
from test_execution import claim, enroll, result_payload
from typer.testing import CliRunner

from markov.cli import app
from markov.models import Event, Task, WorkRequest
from markov.providers import ModelError, prompt_context
from markov.reviews import latest_review
from markov.security import canonical_hash

CONDITIONS = ["Cite the affected source files.", "List remaining untested assumptions."]


def finish(client, team, **overrides):
    created = create_request(client, team, acceptance_criteria=CONDITIONS, **overrides)
    assert created.status_code == 201, created.text
    runner = enroll(client, team)
    work = claim(client, runner)
    completed = client.post(
        f"/v1/tasks/{work['task']['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    )
    assert completed.status_code == 200, completed.text
    # Runner credentials see a drift summary; reviewers see the stored result.
    current = client.get(f"/v1/tasks/{work['task']['id']}", headers=team["bob"]["headers"])
    assert current.status_code == 200, current.text
    return current.json()


def assess(client, team, task, status="accepted", **overrides):
    return client.post(
        f"/v1/tasks/{task['id']}/review",
        headers={**team["bob"]["headers"], "If-Match": str(task["version"])},
        json={
            "status": status,
            "criteria": [
                {"criterion_id": "ac-1", "status": "met", "note": "proposal.md"},
                {"criterion_id": "ac-2", "status": "met", "note": "Unknowns are listed."},
            ],
            **overrides,
        },
    )


@pytest.mark.parametrize(
    "criteria",
    [
        [""],
        ["  "],
        ["Same condition", " SAME  condition "],
        ["x" * 501],
        [str(i) for i in range(13)],
        None,
    ],
)
def test_invalid_criteria_never_create_work(client, team, criteria):
    rejected = create_request(client, team, acceptance_criteria=criteria)
    assert rejected.status_code == 422, rejected.text
    state = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
    ).json()
    assert state["tasks"] == [] and state["requests"] == []


def test_criteria_freeze_with_inputs_and_idempotent_handoff(client, team):
    route = f"/v1/workspaces/{team['workspace']['id']}/requests"
    headers = {**team["bob"]["headers"], "Idempotency-Key": "acceptance-contract-v1"}
    body = request_body(team, acceptance_criteria=CONDITIONS)
    first = client.post(route, headers=headers, json=body).json()["task"]
    expected = [{"id": f"ac-{i}", "description": text} for i, text in enumerate(CONDITIONS, 1)]
    assert first["manifest"]["acceptance_criteria"] == expected
    assert canonical_hash(first["manifest"]) == first["manifest_sha256"]
    repeated = client.post(route, headers=headers, json=body)
    assert repeated.json()["task"]["id"] == first["id"]
    assert (
        client.post(
            route, headers=headers, json={**body, "acceptance_criteria": ["Changed condition."]}
        ).status_code
        == 409
    )

    draft = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/checkpoint-drafts",
        headers=team["alice"]["headers"],
        json={"title": "New checkpoint", "summary": "Changed inputs", "files": []},
    ).json()["draft"]
    client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=team["alice"]["headers"],
        json={"manifest_sha256": draft["manifest_sha256"]},
    ).raise_for_status()
    client.patch(
        f"/v1/agents/{team['agent']['id']}",
        headers=team["alice"]["headers"],
        json={"instructions": "A later shared role cannot change existing tasks."},
    ).raise_for_status()
    runner = enroll(client, team)
    work = claim(client, runner)
    assert work["context"]["manifest"] == first["manifest"]
    actual = prompt_context(work["context"], "System instructions", None)
    assert actual["acceptance_criteria"] == expected
    assert actual["sources"][0]["content"].startswith("# Proposal")
    detail = client.get(f"/v1/tasks/{first['id']}", headers=team["bob"]["headers"]).json()
    assert detail["stale"] is True and detail["manifest_sha256"] == first["manifest_sha256"]


def test_mandatory_acceptance_criteria_are_not_silently_clipped(client, team):
    created = create_request(
        client, team, acceptance_criteria=[f"Criterion {i}: " + "x" * 470 for i in range(12)]
    ).json()["task"]
    work = claim(client, enroll(client, team))
    assert work["task"]["id"] == created["id"]
    package = copy.deepcopy(work["context"])
    package["manifest"]["limits"]["context_max_chars"] = 3000
    with pytest.raises(ModelError, match="mandatory context was not silently dropped"):
        prompt_context(package, "System", None)


@pytest.mark.parametrize(
    ("criteria", "code"),
    [
        ([], "INVALID_ASSESSMENT"),
        ([{"criterion_id": "ac-1", "status": "met"}] * 2, "INVALID_ASSESSMENT"),
        (
            [{"criterion_id": "ac-1", "status": "met"}, {"criterion_id": "ac-3", "status": "met"}],
            "INVALID_ASSESSMENT",
        ),
        (
            [
                {"criterion_id": "ac-1", "status": "met"},
                {"criterion_id": "ac-2", "status": "not_met"},
            ],
            "CRITERIA_NOT_MET",
        ),
        (
            [
                {"criterion_id": "ac-1", "status": "met"},
                {"criterion_id": "ac-2", "status": "not_assessed"},
            ],
            "CRITERIA_NOT_MET",
        ),
    ],
)
def test_acceptance_requires_each_frozen_condition(client, team, criteria, code):
    task = finish(client, team)
    rejected = assess(client, team, task, criteria=criteria)
    assert rejected.status_code == 422 and rejected.json()["error"]["code"] == code
    current = client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"]).json()
    assert current["review_status"] == "unreviewed" and current["latest_review"] is None
    assert current["result"] == task["result"] and current["version"] == task["version"]


def test_review_feedback_is_audited_and_frozen_for_followups(client, team, database):
    task = finish(client, team)
    result = copy.deepcopy(task["result"])
    reviewed = assess(
        client,
        team,
        task,
        status="changes_requested",
        note="Explain the unsupported latency claim.",
        criteria=[
            {"criterion_id": "ac-1", "status": "met"},
            {"criterion_id": "ac-2", "status": "not_met", "note": "State the missing experiment."},
        ],
    )
    assert reviewed.status_code == 200, reviewed.text
    changed = reviewed.json()
    review = changed["latest_review"]
    assert review["reviewed_by"] == team["bob"]["user"]["id"]
    assert review["created_at"] >= task["finished_at"]
    assert review["input_manifest_sha256"] == task["manifest_sha256"]
    assert review["evidence_id"] == result["evidence_id"]
    assert review["result_sha256"] == canonical_hash(result)
    assert changed["result"] == result
    notices = client.get("/v1/inbox", headers=team["alice"]["headers"]).json()
    assert any(
        item["refs"].get("task_id") == task["id"] and item["kind"] == "reply" for item in notices
    )

    followup = create_request(
        client, team, source_task_id=task["id"], acceptance_criteria=CONDITIONS
    ).json()["task"]
    frozen = followup["manifest"]["prior_results"][0]
    assert frozen["review_status"] == "changes_requested"
    assert frozen["review"]["note"] == "Explain the unsupported latency claim."
    assert frozen["review"]["criteria"][1]["status"] == "not_met"
    assert frozen["trust"] == "self_reported" and frozen["validation_status"] == "not_run"
    assert frozen["task_id"] == task["id"]
    assert assess(client, team, task).status_code == 409
    accepted = assess(client, team, changed)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["result"] == result
    with database.session() as db:
        events = list(
            db.scalars(
                select(Event).where(Event.kind == "result.reviewed").order_by(Event.created_at)
            )
        )
        assert len(events) == 2
        assert events[0].refs["review_status"] == "changes_requested"
        assert events[0].refs["criteria"][1]["status"] == "not_met"
        assert events[1].refs["review_status"] == "accepted"
    detail = client.get(f"/v1/tasks/{followup['id']}", headers=team["bob"]["headers"]).json()
    assert detail["manifest"] == followup["manifest"]
    work = claim(client, enroll(client, team, name="Follow-up runner"))
    context = prompt_context(work["context"], "System", None)
    assert context["prior_results"][0] == frozen


def test_review_authority_and_current_audience_are_enforced(client, team):
    task = finish(client, team)
    outsider = register(client, "outsider")
    assert assess(client, {**team, "bob": outsider}, task).status_code == 404
    invitation = client.post(
        f"/v1/projects/{team['project']['id']}/invitations",
        headers=team["alice"]["headers"],
        json={},
    ).json()["token"]
    client.post(
        "/v1/invitations/accept", headers=outsider["headers"], json={"token": invitation}
    ).raise_for_status()
    assert assess(client, {**team, "bob": outsider}, task).status_code == 403
    state = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
    ).json()
    client.patch(
        f"/v1/workspaces/{team['workspace']['id']}",
        headers={**team["alice"]["headers"], "If-Match": str(state["workspace"]["version"])},
        json={"visibility": "restricted", "member_ids": []},
    ).raise_for_status()
    assert assess(client, team, task).status_code == 404


def test_review_snapshot_cannot_mix_in_a_later_assessment(client, team, database):
    task = finish(client, team)
    first = assess(client, team, task, status="changes_requested", note="First assessment.").json()
    with database.session() as db:
        observed_task = db.get(Task, task["id"])
        db.expunge(observed_task)
    second = assess(client, team, first, note="Later assessment.")
    assert second.status_code == 200, second.text
    # A PostgreSQL read-committed writer can load the source task before another
    # reviewer commits, then query its events afterwards. Keep the source version.
    with database.session() as db:
        frozen = latest_review(db, observed_task)
    assert frozen["id"] == first["latest_review"]["id"]
    assert frozen["note"] == "First assessment."
    assert frozen["review_status"] == observed_task.review_status == "changes_requested"


def test_legacy_task_and_idempotency_remain_compatible(client, team, database):
    body = request_body(team)
    route = f"/v1/workspaces/{team['workspace']['id']}/requests"
    headers = {**team["bob"]["headers"], "Idempotency-Key": "legacy-request-contract"}
    created = client.post(route, headers=headers, json=body).json()["task"]
    with database.session(write=True) as db:
        task = db.get(Task, created["id"])
        manifest = dict(task.manifest)
        manifest.pop("acceptance_criteria")
        manifest.pop("prior_results")
        task.manifest = manifest
        task.manifest_sha256 = canonical_hash(manifest)
        request = db.get(WorkRequest, task.request_id)
        # These are exactly the defaults serialized by the pre-criteria request schema.
        legacy = {
            **body,
            "runner_id": None,
            "recipe_id": None,
            "peer_agent_id": None,
            "source_task_id": None,
        }
        legacy.pop("roundtable_agent_ids", None)
        request.payload_sha256 = canonical_hash({"workspace_id": team["workspace"]["id"], **legacy})
    assert client.post(route, headers=headers, json=body).json()["task"]["id"] == created["id"]
    runner = enroll(client, team)
    work = claim(client, runner)
    completed = client.post(
        f"/v1/tasks/{created['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    ).json()
    reviewed = assess(client, team, completed, criteria=[])
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["review_status"] == "accepted"


def test_human_requests_cannot_silently_drop_task_criteria(client, team):
    response = create_request(
        client,
        team,
        target_kind="human",
        target_id=team["alice"]["user"]["id"],
        kind="review",
        acceptance_criteria=CONDITIONS,
    )
    assert response.status_code == 422


def test_cli_transmits_observable_conditions(client, team, http_server, tmp_path, monkeypatch):
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["bob"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli"))
    outcome = CliRunner().invoke(
        app,
        [
            "ask",
            "@alice-agent",
            "Review recovery",
            "--workspace",
            team["workspace"]["id"],
            "--checkpoint",
            team["checkpoint"]["id"],
            "--acceptance",
            CONDITIONS[0],
            "--acceptance",
            CONDITIONS[1],
        ],
    )
    assert outcome.exit_code == 0, outcome.output
    state = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"]
    ).json()
    assert len(state["tasks"]) == 1
    detail = client.get(
        f"/v1/tasks/{state['tasks'][0]['id']}", headers=team["bob"]["headers"]
    ).json()
    assert [item["description"] for item in detail["manifest"]["acceptance_criteria"]] == CONDITIONS
    assert json.dumps(detail["manifest"]).find(team["bob"]["token"]) == -1
