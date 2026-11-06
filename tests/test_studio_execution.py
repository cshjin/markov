import asyncio
import time
from concurrent.futures import ThreadPoolExecutor

from test_studio_campaigns import campaign

from markov.domain_plugins import plugin_for
from markov.models import RunAttempt
from markov.research_execution import expire_run_leases
from markov.studio_runner import StudioRunner


def test_actual_numerical_runner_round_trip(
    client, team, http_server, config, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "local-config"))
    items, runner, _, plan = campaign(client, team, adapter="science", count=1)
    profile = {
        "url": http_server,
        "token": runner["token"],
        "runner_id": runner["runner"]["id"],
        "working_copies": {"local-copy-01": str(tmp_path)},
    }
    asyncio.run(StudioRunner(profile, config).run(once=True))
    run = client.get(
        f"/v1/research/runs/{plan['runs'][0]['id']}", headers=team["bob"]["headers"]
    ).json()
    assert run["status"] == "finished"
    attempt = run["attempts"][0]
    assert (
        attempt["execution_status"],
        attempt["parse_status"],
        attempt["validity_status"],
        attempt["review_status"],
    ) == ("completed", "parsed", "valid", "unreviewed")
    result = client.get(
        f"/v1/research/publications/{run['result_id']}", headers=team["bob"]["headers"]
    ).json()
    assert 0 < result["content"]["metrics"][items["error"]["id"]] < 0.1
    assert result["content"]["origin"] == "owner_managed"
    assert result["content"]["reproduction"] == "not_independently_reproduced"
    assert list((tmp_path / "local-config" / "research-outbox").glob("*.json")) == []
    current = client.get(
        f"/v1/research/campaigns/{plan['id']}", headers=team["alice"]["headers"]
    ).json()
    assert current["budgets"]["cpu_seconds"]["actual"] > 0
    assert current["budgets"]["cpu_seconds"]["reserved"] == 0


def test_paired_claim_is_unique_and_result_is_idempotent(client, team):
    _, runner, _, _ = campaign(client, team, adapter="science", count=1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(
                lambda _: client.post("/v1/runner/research/claim", headers=runner["headers"]),
                range(2),
            )
        )
    work = next(r.json() for r in responses if r.json().get("run"))
    assert sum(bool(r.json().get("run")) for r in responses) == 1
    output = plugin_for(work["package"]).execute(work["package"])
    data = {
        "epoch": work["attempt"]["epoch"],
        "spec_sha256": work["package"]["spec"]["sha256"],
        "output": output.model_dump(),
    }
    route = f"/v1/runner/research/runs/{work['run']['id']}/attempts/{work['attempt']['id']}/result"
    first = client.post(route, headers=runner["headers"], json=data)
    assert first.status_code == 200, first.text
    assert (
        client.post(route, headers=runner["headers"], json=data).json()["result"]["id"]
        == first.json()["result"]["id"]
    )
    assert (
        client.post(route, headers=runner["headers"], json={**data, "epoch": 2}).status_code == 409
    )
    assert client.post(route, headers=team["alice"]["headers"], json=data).status_code == 403


def test_lease_expiry_and_pairing_revoke_fence_output(client, team, database):
    _, runner, pairing, _ = campaign(client, team, adapter="science", count=2)
    work = client.post("/v1/runner/research/claim", headers=runner["headers"]).json()
    route = f"/v1/runner/research/runs/{work['run']['id']}/attempts/{work['attempt']['id']}/result"
    output = plugin_for(work["package"]).execute(work["package"])
    data = {
        "epoch": 1,
        "spec_sha256": work["package"]["spec"]["sha256"],
        "output": output.model_dump(),
    }
    with database.session(write=True) as db:
        db.get(RunAttempt, work["attempt"]["id"]).lease_expires_at = time.time() - 1
    with database.session(write=True) as db:
        expire_run_leases(db)
    response = client.post(route, headers=runner["headers"], json=data)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "LEASE_EXPIRED"
    assert client.post("/v1/runner/research/claim", headers=runner["headers"]).json()["run"] is None
    stopped = client.post(
        f"/v1/pairings/{pairing['id']}/revoke",
        headers={**team["alice"]["headers"], "If-Match": "1"},
    )
    assert stopped.status_code == 200
    assert (
        client.post(route, headers=runner["headers"], json=data).json()["error"]["code"]
        == "PAIRING_INACTIVE"
    )
