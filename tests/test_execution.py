import asyncio
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select
from test_collaboration import create_request

from markov.models import Attempt, Task
from markov.providers import ModelError
from markov.tasks import expire_leases
from markov.worker import HostedWorker


def enroll(client, team, *, recipes=None, name="Test runner"):
    response = client.post(
        f"/v1/agents/{team['agent']['id']}/enrollments", headers=team["alice"]["headers"]
    )
    assert response.status_code == 201, response.text
    enrolled = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": response.json()["enrollment_token"],
            "name": name,
            "platform": "Linux test",
            "adapter": "recipes" if recipes else "openai",
            "recipes": recipes or [],
        },
    )
    assert enrolled.status_code == 201, enrolled.text
    data = enrolled.json()
    return {**data, "headers": {"Authorization": f"Bearer {data['token']}"}}


def claim(client, runner):
    return client.post(
        f"/v1/runners/{runner['runner']['id']}/claim", headers=runner["headers"]
    ).json()


def result_payload(work, **overrides):
    return {
        "epoch": work["attempt"]["epoch"],
        "input_manifest_sha256": work["context"]["manifest_sha256"],
        "result": {
            "summary": "The proposal requires explicit reconciliation.",
            "citations": ["proposal.md"],
            "unknowns": ["No tests were run."],
            "evidence": {"model": "runner-model"},
        },
        **overrides,
    }


def test_atomic_claim_fencing_and_idempotent_result(client, team):
    task_response = create_request(client, team)
    assert task_response.status_code == 201
    first_runner, second_runner = enroll(client, team), enroll(client, team, name="Second runner")
    with ThreadPoolExecutor(max_workers=2) as pool:
        claimed = list(
            pool.map(lambda runner: claim(client, runner), [first_runner, second_runner])
        )
    assert sum(work["task"] is not None for work in claimed) == 1
    winner = next(i for i, work in enumerate(claimed) if work["task"])
    work = claimed[winner]
    runner = [first_runner, second_runner][winner]
    route = f"/v1/tasks/{work['task']['id']}/attempts/{work['attempt']['id']}/result"
    assert (
        client.post(
            route,
            headers=runner["headers"],
            json=result_payload(work, epoch=work["attempt"]["epoch"] + 1),
        ).status_code
        == 409
    )
    response = client.post(route, headers=runner["headers"], json=result_payload(work))
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "succeeded"
    assert response.json()["result"]["trust"] == "self_reported"
    repeat = client.post(route, headers=runner["headers"], json=result_payload(work))
    assert repeat.status_code == 200 and repeat.json()["result"] == response.json()["result"]
    changed = result_payload(work)
    changed["result"]["summary"] = "A different result cannot overwrite the first one."
    assert client.post(route, headers=runner["headers"], json=changed).status_code == 409
    task = client.get(f"/v1/tasks/{work['task']['id']}", headers=team["alice"]["headers"]).json()
    assert len(task["evidence"]) == 1 and len(task["artifacts"]) == 1


def test_runner_tokens_are_scoped_and_revocable(client, team):
    runner = enroll(client, team)
    other = enroll(client, team, name="Other")
    create_request(client, team)
    work = claim(client, runner)
    assert client.get("/v1/me", headers=runner["headers"]).status_code == 403
    assert (
        client.get(
            f"/v1/artifacts/{team['checkpoint']['artifacts'][0]['id']}", headers=runner["headers"]
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/runners/{other['runner']['id']}/heartbeat", headers=runner["headers"]
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/runners/{runner['runner']['id']}/revoke", headers=team["bob"]["headers"]
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/runners/{runner['runner']['id']}/revoke", headers=team["alice"]["headers"]
        ).status_code
        == 200
    )
    route = f"/v1/tasks/{work['task']['id']}/attempts/{work['attempt']['id']}"
    assert (
        client.post(route + "/heartbeat", headers=runner["headers"], json={"epoch": 1}).status_code
        == 401
    )
    assert (
        client.post(
            route + "/result", headers=runner["headers"], json=result_payload(work)
        ).status_code
        == 401
    )


def test_lost_attempts_require_reconciliation_not_reexecution(client, team, database):
    create_request(client, team)
    runner = enroll(client, team)
    work = claim(client, runner)
    with database.session(write=True) as db:
        attempt = db.get(Attempt, work["attempt"]["id"])
        attempt.expires_at = time.time() - 1
        assert expire_leases(db) == 1
    assert claim(client, runner)["task"] is None
    task_id = work["task"]["id"]
    task = client.get(f"/v1/tasks/{task_id}", headers=team["alice"]["headers"]).json()
    assert task["status"] == "reconciling" and task["result"] is None
    result = client.post(
        f"/v1/tasks/{task_id}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    )
    assert result.status_code == 409
    assert (
        client.post(
            f"/v1/tasks/{task_id}/reconcile",
            headers=team["bob"]["headers"],
            json={"outcome": "failed", "note": "Not my execution environment."},
        ).status_code
        == 403
    )
    resolved = client.post(
        f"/v1/tasks/{task_id}/reconcile",
        headers=team["alice"]["headers"],
        json={
            "outcome": "failed",
            "note": "Checked the local process; no usable result was produced.",
        },
    )
    assert resolved.status_code == 200 and resolved.json()["status"] == "failed"
    assert claim(client, runner)["task"] is None


def test_cancellation_is_not_reported_until_runner_confirms(client, team):
    create_request(client, team)
    runner = enroll(client, team)
    work = claim(client, runner)
    task_id = work["task"]["id"]
    cancel = client.post(f"/v1/tasks/{task_id}/cancel", headers=team["bob"]["headers"])
    assert cancel.json()["status"] == "cancellation_requested"
    route = f"/v1/tasks/{task_id}/attempts/{work['attempt']['id']}"
    heartbeat = client.post(route + "/heartbeat", headers=runner["headers"], json={"epoch": 1})
    assert heartbeat.json()["cancellation_requested"] is True
    assert (
        client.post(
            route + "/result", headers=runner["headers"], json=result_payload(work)
        ).status_code
        == 409
    )
    confirmed = client.post(route + "/cancelled", headers=runner["headers"], json={"epoch": 1})
    assert confirmed.json()["status"] == "cancelled"


def test_named_recipe_requires_exact_owner_approval(client, team):
    recipe = {
        "id": "unit-tests",
        "name": "Unit tests",
        "argv": ["python", "-m", "pytest"],
        "workspace": "/specific/project",
        "timeout_seconds": 30,
    }
    runner = enroll(client, team, recipes=[recipe])
    request = create_request(
        client, team, kind="experiment", runner_id=runner["runner"]["id"], recipe_id="unit-tests"
    )
    assert request.status_code == 201, request.text
    task = request.json()["task"]
    assert task["status"] == "approval_required"
    assert claim(client, runner)["task"] is None
    assert task["manifest"]["operation"]["recipe"]["argv"] == recipe["argv"]
    approved = client.post(
        f"/v1/approvals/{task['approval']['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"approved": True, "manifest_sha256": task["manifest_sha256"]},
    )
    assert approved.status_code == 200
    work = claim(client, runner)
    invalid = client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    )
    assert invalid.status_code == 422


def test_real_provider_failure_is_not_hidden_by_mock(client, team, config, database, monkeypatch):
    from markov.models import Agent

    with database.session(write=True) as db:
        agent = db.get(Agent, team["agent"]["id"])
        agent.execution_mode = "hosted"
    created = create_request(client, team)
    task_id = created.json()["task"]["id"]

    async def broken_provider(*args, **kwargs):
        raise ModelError("Configured model service is unavailable.")

    monkeypatch.setattr("markov.worker.analyze", broken_provider)
    worker = HostedWorker(database, config)
    claims = worker.tick()
    assert len(claims) == 1
    asyncio.run(worker.run_claimed(*claims[0]))
    state = client.get(f"/v1/tasks/{task_id}", headers=team["alice"]["headers"]).json()
    assert state["status"] == "failed" and state["result"] is None
    assert state["error"] == "Configured model service is unavailable."


def test_actual_mock_worker_returns_sources_and_separate_review(client, team, config, database):
    from markov.models import Agent

    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"
    created = create_request(client, team)
    task_id = created.json()["task"]["id"]
    worker = HostedWorker(database, config)
    claims = worker.tick()
    asyncio.run(worker.run_claimed(*claims[0]))
    result = client.get(f"/v1/tasks/{task_id}", headers=team["alice"]["headers"]).json()
    assert result["status"] == "succeeded"
    assert result["result"]["trust"] == "synthetic"
    assert result["result"]["validation_status"] == "not_run"
    assert result["review_status"] == "unreviewed"
    assert result["result"]["citations"] == ["proposal.md"]
    review = client.post(
        f"/v1/tasks/{task_id}/review",
        headers={**team["bob"]["headers"], "If-Match": str(result["version"])},
        json={"status": "accepted"},
    )
    assert review.status_code == 200 and review.json()["review_status"] == "accepted"
    assert review.json()["result"]["trust"] == "synthetic"
    stale_review = client.post(
        f"/v1/tasks/{task_id}/review",
        headers={**team["bob"]["headers"], "If-Match": str(result["version"])},
        json={"status": "changes_requested"},
    )
    assert stale_review.status_code == 409


def test_expired_approval_cannot_be_claimed(client, team, database):
    from markov.models import Approval

    client.patch(
        f"/v1/agents/{team['agent']['id']}",
        headers=team["alice"]["headers"],
        json={"policy": "manual"},
    )
    created = create_request(client, team).json()["task"]
    client.post(
        f"/v1/approvals/{created['approval']['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"approved": True, "manifest_sha256": created["manifest_sha256"]},
    )
    runner = enroll(client, team)
    with database.session(write=True) as db:
        db.get(Approval, created["approval"]["id"]).expires_at = time.time() - 1
    assert claim(client, runner)["task"] is None
    with database.session() as db:
        assert db.get(Task, created["id"]).status == "approval_required"
        assert list(db.scalars(select(Attempt).where(Attempt.task_id == created["id"]))) == []


async def test_provider_surfaces_upstream_error_details():
    from unittest.mock import patch

    import httpx

    from markov.config import Settings
    from markov.providers import ModelError, analyze

    settings = Settings(
        model_provider="openai",
        model_base_url="http://mock-upstream/v1",
        model_name="test-model",
    )
    package = {
        "manifest": {
            "goal": "Test goal",
            "workspace": {"id": "w1", "title": "Test", "goal": "Goal"},
            "checkpoint": {"id": "c1", "sequence": 1, "title": "C1", "summary": "S", "sha256": "h"},
            "decisions": [],
            "constraints": [],
            "output_contract": [],
            "agent": {"id": "a1", "name": "Agent", "handle": "agent", "instructions": ""},
            "limits": {"context_max_chars": 10000, "max_output_tokens": 1000},
        },
        "sources": [],
        "omitted": [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"message": "Model 'test-model' context length exceeded."}},
        )

    transport = httpx.MockTransport(handler)

    class MockClient(httpx.AsyncClient):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    with (
        patch("httpx.AsyncClient", MockClient),
        pytest.raises(ModelError, match="Model 'test-model' context length exceeded"),
    ):
        await analyze(settings, package)

