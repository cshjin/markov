import asyncio
import json

import pytest
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload

from markov.models import Agent
from markov.providers import ModelReply
from markov.schemas import ResultPayload
from markov.worker import HostedWorker


@pytest.mark.parametrize(
    "invalid",
    [
        {"duration_seconds": float("nan")},
        {"cost_usd": float("inf")},
        {"duration_seconds": "not a number"},
        {"model": {"invalid": "object"}},
        {"stdout": "\ud800"},
    ],
)
def test_invalid_runner_metrics_are_rejected_without_poisoning_shared_state(client, team, invalid):
    create_request(client, team)
    runner = enroll(client, team)
    work = claim(client, runner)
    payload = result_payload(work)
    payload["result"]["evidence"] = invalid
    route = f"/v1/tasks/{work['task']['id']}/attempts/{work['attempt']['id']}/result"
    rejected = client.post(
        route,
        headers={**runner["headers"], "Content-Type": "application/json"},
        content=json.dumps(payload),
    )
    assert rejected.status_code == 422
    state = client.get(f"/v1/tasks/{work['task']['id']}", headers=team["alice"]["headers"]).json()
    assert state["status"] == "running"
    assert state["evidence"] == []
    accepted = client.post(route, headers=runner["headers"], json=result_payload(work))
    assert accepted.status_code == 200 and accepted.json()["status"] == "succeeded"


def test_nullable_runner_metrics_remain_unknown(client, team):
    create_request(client, team)
    runner = enroll(client, team)
    work = claim(client, runner)
    payload = result_payload(work)
    payload["result"]["evidence"] = {
        "duration_seconds": None,
        "input_tokens": None,
        "output_tokens": None,
        "cost_usd": None,
        "exit_code": None,
    }
    completed = client.post(
        f"/v1/tasks/{work['task']['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=payload,
    )
    assert completed.status_code == 200, completed.text
    task = client.get(f"/v1/tasks/{work['task']['id']}", headers=team["bob"]["headers"]).json()
    assert task["evidence"][0]["details"]["duration_seconds"] is None
    assert task["evidence"][0]["details"]["cost_usd"] is None
    assert task["result"]["validation_status"] == "not_run"


@pytest.mark.parametrize("duration", [None, "absent"])
def test_hosted_peer_aggregation_does_not_invent_missing_duration(
    client, team, database, config, monkeypatch, duration
):
    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"
    peer = client.post(
        "/v1/agents",
        headers=team["alice"]["headers"],
        json={
            "project_id": team["project"]["id"],
            "name": "Peer",
            "handle": "peer",
            "execution_mode": "hosted",
        },
    ).json()

    async def unknown_metrics(*_args, **_kwargs):
        metadata = {"provider": "mock", "model": "nullable-metrics-fixture"}
        if duration is None:
            metadata["duration_seconds"] = None
        return ModelReply(
            ResultPayload(summary="No execution was performed.", citations=["proposal.md"]),
            metadata,
        )

    monkeypatch.setattr("markov.worker.analyze", unknown_metrics)
    task = create_request(client, team, peer_agent_id=peer["id"]).json()["task"]
    worker = HostedWorker(database, config)
    asyncio.run(worker.run_claimed(*worker.tick()[0]))
    completed = client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"]).json()
    assert completed["status"] == "succeeded"
    metrics = completed["evidence"][0]["details"]
    assert metrics["duration_seconds"] is None and metrics["cost_usd"] is None
    assert metrics["rounds"] == 3


def test_null_recipe_streams_do_not_turn_into_text_none(client, team):
    recipe = {
        "id": "check",
        "name": "Check",
        "argv": ["python", "check.py"],
        "workspace": "/example/project",
    }
    runner = enroll(client, team, recipes=[recipe])
    task = create_request(
        client, team, kind="experiment", runner_id=runner["runner"]["id"], recipe_id="check"
    ).json()["task"]
    client.post(
        f"/v1/approvals/{task['approval']['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"approved": True, "manifest_sha256": task["manifest_sha256"]},
    ).raise_for_status()
    work = claim(client, runner)
    payload = result_payload(work)
    approved = work["context"]["manifest"]["operation"]["recipe"]
    payload["result"]["evidence"] = {
        "argv": approved["argv"],
        "recipe_sha256": approved["sha256"],
        "exit_code": 1,
        "stdout": None,
        "stderr": None,
    }
    completed = client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=payload,
    )
    assert completed.status_code == 200
    current = client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"]).json()
    assert current["status"] == "succeeded" and current["result"]["validation_status"] == "failed"
    assert current["evidence"][0]["details"]["stdout"] == ""
    assert current["evidence"][0]["details"]["stderr"] == ""
