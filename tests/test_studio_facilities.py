import json
import time

import pytest
from test_studio_catalog import catalog, confirm
from test_studio_pairings import paired

from markov.client import ClientError
from markov.domain_plugins import plugin_for
from markov.facilities import normalized_slurm_state
from markov.facility_runner import FacilityRunner
from markov.security import canonical_hash
from markov.slurm_adapter import SlurmAdapter


def facility_plan(client, team, tmp_path):
    items = catalog(client, team)
    for key in ("contract", "problem", "error", "cost"):
        confirm(client, team, items[key])
    argv = ["/reviewed/python", "-m", "markov.facility_entrypoint", "{input}", "{output}"]
    profile = {
        "id": "reviewed",
        "name": "Test Slurm profile",
        "facility": "fixture",
        "cluster": "test-cluster",
        "account": "fixture-account",
        "qos": "debug",
        "constraint": "cpu",
        "execution_profile_sha256": canonical_hash({"argv": argv, "stage_root": str(tmp_path)}),
        "max_nodes": 1,
        "max_walltime_seconds": 1800,
        "max_gpus_per_node": 0,
    }
    definition = {"stage_root": str(tmp_path), "argv": argv, "profile": profile}
    runner, pairing = paired(
        client,
        team,
        adapter="slurm",
        facility_profiles=[profile],
        actions=["submit_job", "cancel_job", "publish_result"],
    )
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/research/campaigns",
        headers=team["bob"]["headers"],
        json={
            "title": "Fixture facility plan",
            "pairing_id": pairing["id"],
            "runs": [{"spec_id": items["spec"]["id"], "estimates": {"node_hours": 0.5}}],
            "budget_limits": {"node_hours": 0.5},
            "expires_at": time.time() + 1800,
            "facility": {"profile_id": "reviewed", "nodes": 1, "walltime_seconds": 1800},
        },
    )
    assert response.status_code == 201, response.text
    plan = response.json()
    approved = client.post(
        f"/v1/research/campaigns/{plan['id']}/approve",
        headers=team["alice"]["headers"],
        json={"manifest_sha256": plan["manifest_sha256"]},
    )
    assert approved.status_code == 200, approved.text
    return items, runner, approved.json(), definition


def prepared_job(client, runner):
    response = client.post("/v1/runner/facility/claim", headers=runner["headers"])
    assert response.status_code == 200, response.text
    return response.json()


def test_submission_intent_is_one_use_and_timeout_never_resubmits(client, team, tmp_path):
    _, runner, _, definition = facility_plan(client, team, tmp_path)
    work = prepared_job(client, runner)
    job = work["job"]
    route = f"/v1/runner/facility/jobs/{job['id']}"
    assert client.post(
        route + "/begin-submission",
        headers=runner["headers"],
        json={"manifest_sha256": job["manifest_sha256"]},
    ).json()["may_submit"]
    assert not client.post(
        route + "/begin-submission",
        headers=runner["headers"],
        json={"manifest_sha256": job["manifest_sha256"]},
    ).json()["may_submit"]
    calls = []

    def timeout(argv):
        calls.append(argv)
        raise ClientError("Uncertain submission timeout", code="OUTCOME_UNCERTAIN")

    adapter = SlurmAdapter(definition, execute=timeout)
    adapter.stage_inputs(job["operation_id"], job["manifest"], work["package"])
    with pytest.raises(ClientError):
        adapter.submit_job(job["operation_id"], job["manifest"])
    with pytest.raises(ClientError, match="may already have submitted"):
        adapter.submit_job(job["operation_id"], job["manifest"])
    assert len(calls) == 1
    assert "--export=PATH,LANG,LC_ALL" in calls[0]
    assert "--account=fixture-account" in calls[0]
    assert client.post("/v1/runner/facility/claim", headers=runner["headers"]).json()["job"] is None


def test_cancel_is_pending_until_observed_and_missing_output_is_separate(client, team, tmp_path):
    items, runner, _, _ = facility_plan(client, team, tmp_path)
    work = prepared_job(client, runner)
    job = work["job"]
    route = f"/v1/runner/facility/jobs/{job['id']}"
    client.post(
        route + "/begin-submission",
        headers=runner["headers"],
        json={"manifest_sha256": job["manifest_sha256"]},
    )
    observation = {
        "operation_id": job["operation_id"],
        "scheduler_id": "123",
        "raw_state": "RUNNING",
        "observed_at": time.time(),
    }
    observed = client.post(
        route + "/observations", headers=runner["headers"], json=observation
    ).json()
    forbidden = client.post(
        f"/v1/research/facility-jobs/{job['id']}/cancel-requests",
        headers={**team["bob"]["headers"], "If-Match": str(observed["version"])},
    )
    assert forbidden.status_code == 403
    cancel = client.post(
        f"/v1/research/facility-jobs/{job['id']}/cancel-requests",
        headers={**team["alice"]["headers"], "If-Match": str(observed["version"])},
    )
    assert cancel.status_code == 200, cancel.text
    assert cancel.json()["status"] == "running" and not cancel.json()["cancellation_confirmed"]
    assert client.post(route + "/begin-cancel", headers=runner["headers"]).json()["may_cancel"]
    assert not client.post(route + "/begin-cancel", headers=runner["headers"]).json()["may_cancel"]
    # A completion can legitimately win the race with a cancellation request.
    response = client.post(
        route + "/observations",
        headers=runner["headers"],
        json={**observation, "raw_state": "COMPLETED", "observed_at": time.time()},
    )
    assert response.status_code == 200
    result = client.post(
        route + "/outputs",
        headers=runner["headers"],
        json={
            "epoch": job["manifest"]["epoch"],
            "spec_sha256": job["manifest"]["spec_sha256"],
            "output": {
                "execution_status": "completed",
                "raw_output": None,
                "environment": items["spec"]["content"]["environment"],
            },
        },
    )
    assert result.status_code == 200, result.text
    assert result.json()["job"]["status"] == "completed"
    assert result.json()["job"]["collection_status"] == "missing"
    assert result.json()["result"]["content"]["validity_status"] == "unchecked"


def test_cancel_before_submission_never_authorizes_scheduler_write(client, team, tmp_path):
    _, runner, _, _ = facility_plan(client, team, tmp_path)
    job = prepared_job(client, runner)["job"]
    cancelled = client.post(
        f"/v1/research/facility-jobs/{job['id']}/cancel-requests",
        headers={**team["alice"]["headers"], "If-Match": str(job["version"])},
    )
    assert cancelled.json()["status"] == "cancelled"
    assert not client.post(
        f"/v1/runner/facility/jobs/{job['id']}/begin-submission",
        headers=runner["headers"],
        json={"manifest_sha256": job["manifest_sha256"]},
    ).json()["may_submit"]


def test_facility_monitor_round_trip_with_fake_scheduler_and_actual_numerics(
    client, team, tmp_path, http_server
):
    _, runner, plan, definition = facility_plan(client, team, tmp_path)
    operations = []

    def scheduler(argv):
        if argv[0] == "sbatch":
            operation = next(
                arg.split(":", 1)[1] for arg in argv if arg.startswith("--comment=markov:")
            )
            operations.append(operation)
            package = json.loads((tmp_path / operation / "input.json").read_text())
            output = plugin_for(package).execute(package)
            (tmp_path / operation / "result.json").write_text(output.raw_output)
            return "123;test-cluster\n"
        if argv[0] == "sacct":
            return f"123|COMPLETED|markov:{operations[0]}|5|1|\n"
        raise AssertionError(argv)

    adapter = SlurmAdapter(definition, execute=scheduler)
    monitor = FacilityRunner({"url": http_server, "token": runner["token"]}, {"reviewed": adapter})
    try:
        assert monitor.tick() == []
        completed = monitor.tick(allow_submit=True)
    finally:
        monitor.close()
    assert len(operations) == 1
    assert completed[0]["result"]["content"]["validity_status"] == "valid"
    current = client.get(
        f"/v1/research/campaigns/{plan['id']}", headers=team["alice"]["headers"]
    ).json()
    assert current["budgets"]["node_hours"]["actual"] == pytest.approx(5 / 3600)
    assert current["budgets"]["usd"]["actual"] is None
    assert current["budgets"]["usd"]["unknown_runs"] == 1


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("COMPLETED", "completed"),
        ("CANCELLED by 17", "cancelled"),
        ("OUT_OF_MEMORY", "failed"),
        ("RESV_DEL_HOLD", "held"),
        ("NEW_UNKNOWN_STATE", "unknown"),
        ("   ", "unknown"),
    ],
)
def test_slurm_states_keep_unknown_and_cancellation_distinct(raw, expected):
    assert normalized_slurm_state(raw) == expected
