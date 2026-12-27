import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor

from test_studio_campaigns import campaign

from markov.client import ClientError, read_private_json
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
    # A bounded computation can finish within one process-clock tick on Windows.
    assert current["budgets"]["cpu_seconds"]["actual"] >= 0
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


def test_runner_acknowledges_publication_stop_and_preserves_computed_output(
    client, team, http_server, config, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "private"))
    _, runner, _, plan = campaign(client, team, adapter="science", count=1)

    class StoppedRunner(StudioRunner):
        async def compute(self, work):
            payload = await super().compute(work)
            response = client.post(
                f"/v1/research/runs/{work['run']['id']}/cancel",
                headers={**team["alice"]["headers"], "If-Match": str(work["run"]["version"])},
            )
            assert response.status_code == 200
            return payload

    profile = {
        "url": http_server,
        "token": runner["token"],
        "runner_id": runner["runner"]["id"],
        "working_copies": {"local-copy-01": str(tmp_path)},
    }
    asyncio.run(StoppedRunner(profile, config).run(once=True))
    run = client.get(
        f"/v1/research/runs/{plan['runs'][0]['id']}", headers=team["alice"]["headers"]
    ).json()
    assert run["attempts"][0]["execution_status"] == "cancelled"
    preserved = read_private_json(next((tmp_path / "private" / "research-stopped").glob("*.json")))
    assert preserved["output"]["execution_status"] == "completed"
    assert preserved["output"]["raw_output"]


def test_lost_heartbeat_preserves_outbox_and_recovery_never_recomputes(
    client, team, http_server, config, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "private"))
    _, runner, _, plan = campaign(client, team, adapter="science", count=1)
    profile = {
        "url": http_server,
        "token": runner["token"],
        "runner_id": runner["runner"]["id"],
        "working_copies": {"local-copy-01": str(tmp_path)},
    }

    class Disconnected(StudioRunner):
        async def call(self, path, data=None):
            if path.endswith("/heartbeat"):
                raise ClientError("Connection lost after computing.")
            return await super().call(path, data)

    import pytest

    with pytest.raises(ClientError, match="Connection lost"):
        asyncio.run(Disconnected(profile, config).run(once=True))
    assert len(list((tmp_path / "private" / "research-outbox").glob("*.json"))) == 1

    class Recovery(StudioRunner):
        async def compute(self, work):
            raise AssertionError("Recovery must upload the stored output, not recompute it.")

    asyncio.run(Recovery(profile, config).run(once=True))
    run = client.get(
        f"/v1/research/runs/{plan['runs'][0]['id']}", headers=team["alice"]["headers"]
    ).json()
    assert len(run["attempts"]) == 1 and run["result_id"]
    assert list((tmp_path / "private" / "research-outbox").glob("*.json")) == []


def test_the_numerical_plugin_refuses_configurations_it_does_not_implement(client, team):
    import copy

    import pytest

    from markov.errors import Problem

    _, runner, _, _ = campaign(client, team, adapter="science", count=1)
    work = client.post("/v1/runner/research/claim", headers=runner["headers"]).json()
    package = work["package"]
    plugin = plugin_for(package)
    plugin.validate(package)

    def refused(changes, code="INVALID_SCIENTIFIC_CONFIGURATION"):
        """Apply {item: {field: value}} edits to a copy; execution must refuse it."""
        broken = copy.deepcopy(package)
        for item, fields in changes.items():
            for path, value in fields.items():
                *parents, leaf = path.split(".")
                target = broken[item]["content"]
                for parent in parents:
                    target = target[parent]
                target[leaf] = value
        with pytest.raises(Problem) as error:
            plugin.execute(broken)
        assert error.value.code == code, error.value.message
        return error.value.message

    assert "dimensionless" in refused({"problem": {"unit_system": "SI"}})
    refused({"problem": {"definition.rate": -1}})
    refused({"problem": {"definition.time": float("inf")}})
    refused({"candidate": {"configuration.steps": 0}})
    refused({"candidate": {"configuration.steps": "10"}})
    refused({"candidate": {"method": "runge-kutta-4"}})
    refused({"spec": {"parameters": {"tolerance": 1e-6}}})
    unstable = {"problem": {"definition.rate": 10, "definition.time": 10}}
    assert "rate*time/steps" in refused({**unstable, "candidate": {"configuration.steps": 1}})
    bindings = dict(package["spec"]["content"]["metric_bindings"])
    bindings.pop("steps")
    refused({"spec": {"metric_bindings": bindings}})
    refused({"contract": {"validator": "another-validator"}}, code="CAPABILITY_UNAVAILABLE")
    mismatched = copy.deepcopy(package)
    for metric in mismatched["metrics"]:
        metric["content"]["unit"] = "seconds"
    with pytest.raises(Problem) as error:
        plugin.execute(mismatched)
    assert error.value.code == "INVALID_SCIENTIFIC_CONFIGURATION"
    unknown = copy.deepcopy(package)
    unknown["contract"]["content"]["plugin"] = "not-installed-v1"
    with pytest.raises(Problem) as error:
        plugin_for(unknown)
    assert error.value.code == "CAPABILITY_UNAVAILABLE"
    implemented = copy.deepcopy(package)
    implemented["metrics"][0]["content"]["implementation"] = "another-error-v1"
    with pytest.raises(Problem) as error:
        plugin.execute(implemented)
    assert error.value.code == "INVALID_SCIENTIFIC_CONFIGURATION"
    # A spec frozen for another environment is refused before computing anything.
    elsewhere = {**package["spec"]["content"]["environment"], "sha256": "f" * 64}
    refused({"spec": {"environment": elsewhere}}, code="ENVIRONMENT_MISMATCH")

    # The installed validator rejects output that does not match the analytic checks.
    output = plugin.execute(package)
    assert plugin.validate_result(package, output)[0] == "valid"
    raw = json.loads(output.raw_output)
    tampered = output.model_copy(update={"raw_output": json.dumps({**raw, "value": 0.5})})
    assert plugin.validate_result(package, tampered)[0] == "invalid"
    unreadable = output.model_copy(update={"raw_output": "not json"})
    status, notes = plugin.validate_result(package, unreadable)
    assert status == "invalid" and "could not interpret" in notes[0]


def test_the_server_refuses_to_start_an_unimplemented_configuration(client, team, monkeypatch):
    import test_studio_campaigns
    from test_studio_catalog import catalog, publication

    def with_another_method(client, team):
        items = catalog(client, team)
        candidate = publication(
            client,
            team,
            "rk4-10",
            {**items["candidate"]["content"], "method": "runge-kutta-4"},
        )
        spec = publication(
            client,
            team,
            "rk4-spec",
            {**items["spec"]["content"], "candidate_id": candidate["id"]},
        )
        return {**items, "candidate": candidate, "spec": spec}

    monkeypatch.setattr(test_studio_campaigns, "catalog", with_another_method)
    _, runner, _, plan = campaign(client, team, adapter="science", count=1)
    claimed = client.post("/v1/runner/research/claim", headers=runner["headers"])
    assert claimed.status_code == 422, claimed.text
    assert claimed.json()["error"]["code"] == "INVALID_SCIENTIFIC_CONFIGURATION"
    run = client.get(
        f"/v1/research/runs/{plan['runs'][0]['id']}", headers=team["alice"]["headers"]
    ).json()
    assert run["status"] == "ready" and run["attempts"] == []
