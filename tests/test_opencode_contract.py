from test_collaboration import create_request
from test_execution import claim, enroll, result_payload

from markov.security import sha256


def test_native_mode_freezes_shared_context_and_explicit_provider_limit_policy(client, team):
    created = client.post(
        "/v1/agents",
        headers=team["alice"]["headers"],
        json={
            "project_id": team["project"]["id"],
            "name": "Native runtime",
            "handle": "native-runtime",
            "execution_mode": "opencode",
        },
    )
    assert created.status_code == 201
    scoped = {**team, "agent": created.json()}
    requested = create_request(client, scoped).json()["task"]
    assert requested["manifest"]["operation"]["runtime"] == "opencode"
    assert requested["manifest"]["limits"]["max_output_tokens"] is None
    assert requested["manifest"]["limits"]["output_token_policy"] == "native_provider_configuration"
    generic = enroll(client, scoped)
    assert claim(client, generic)["task"] is None
    native = enroll(client, scoped, adapter="opencode")
    work = claim(client, native)
    prompt = work["native_runtime"]
    assert len(prompt["prompt"]) <= work["context"]["manifest"]["limits"]["context_max_chars"]
    assert sha256(prompt["prompt"]) == prompt["prompt_sha256"]
    assert "proposal.md" in prompt["prompt"]
    assert (
        team["alice"]["token"] not in prompt["prompt"] and native["token"] not in prompt["prompt"]
    )
    done = client.post(
        f"/v1/tasks/{work['task']['id']}/attempts/{work['attempt']['id']}/result",
        headers=native["headers"],
        json=result_payload(work),
    )
    assert done.status_code == 200 and done.json()["result"]["trust"] == "self_reported"


def test_native_endpoint_cannot_claim_a_different_analysis_contract(client, team):
    requested = create_request(client, team).json()["task"]
    enrollment = client.post(
        f"/v1/agents/{team['agent']['id']}/enrollments", headers=team["alice"]["headers"]
    ).json()
    invalid = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": enrollment["enrollment_token"],
            "name": "Wrong adapter",
            "platform": "local",
            "adapter": "opencode",
        },
    )
    assert invalid.status_code == 422
    assert (
        client.get(f"/v1/tasks/{requested['id']}", headers=team["alice"]["headers"]).json()[
            "status"
        ]
        == "queued"
    )
