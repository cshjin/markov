import json

import pytest
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload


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
