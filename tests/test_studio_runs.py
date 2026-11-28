import json
import uuid

from test_studio_catalog import catalog


def imported(
    client, team, items, *, metrics=None, raw=None, status="completed", spec=None, **extra
):
    spec = spec or items["spec"]
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/research/runs",
        headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={"spec_id": spec["id"], "title": "Imported computation"},
    )
    assert response.status_code == 201, response.text
    run = response.json()
    data = {
        "raw_output": raw
        if raw is not None
        else json.dumps(
            {"metrics": metrics or {items["error"]["id"]: 0.02, items["cost"]["id"]: 10}}
        ),
        "execution_status": status,
        "exit_code": 0,
        "environment": spec["content"]["environment"],
        "reason": "Import explicitly provided output",
        **extra,
    }
    response = client.post(
        f"/v1/research/runs/{run['id']}/imports",
        headers={**team["alice"]["headers"], "If-Match": str(run["version"])},
        json=data,
    )
    assert response.status_code == 201, response.text
    return response.json(), data


def test_result_publication_is_immutable_idempotent_and_not_verification(client, team):
    items = catalog(client, team)
    result, data = imported(client, team, items)
    run, bundle = result["run"], result["result"]
    assert bundle["content"]["origin"] == "human_upload"
    assert bundle["content"]["validity_status"] == "needs_review"
    retry = client.post(
        f"/v1/research/runs/{run['id']}/imports",
        headers={**team["alice"]["headers"], "If-Match": "1"},
        json=data,
    )
    assert retry.json()["result"]["id"] == bundle["id"]
    changed = client.post(
        f"/v1/research/runs/{run['id']}/imports",
        headers={**team["alice"]["headers"], "If-Match": "1"},
        json={**data, "raw_output": "{}"},
    )
    assert changed.status_code == 409
    assessment = client.post(
        f"/v1/research/runs/{run['id']}/assess",
        headers={**team["alice"]["headers"], "If-Match": str(run["version"])},
        json={
            "result_id": bundle["id"],
            "status": "accepted_with_risk",
            "note": "Await domain review.",
        },
    )
    assert assessment.status_code == 200
    original = client.get(
        f"/v1/research/publications/{bundle['id']}", headers=team["bob"]["headers"]
    ).json()
    assert original["sha256"] == bundle["sha256"]
    assert original["content"]["review_status_at_publication"] == "unreviewed"
    assert (
        client.get(
            f"/v1/artifacts/{bundle['content']['raw_artifact_id']}", headers=team["bob"]["headers"]
        ).json()["content"]
        == data["raw_output"]
    )


def test_missing_failed_nonfinite_outputs_never_become_zero_error(client, team):
    items = catalog(client, team)
    for output, parse, validity in [
        (None, "not_attempted", "unchecked"),
        ("{}", "failed", "unchecked"),
        (json.dumps({"metrics": {items["error"]["id"]: None}}), "parsed", "invalid"),
        ('{"metrics":{"' + items["error"]["id"] + '": NaN}}', "failed", "unchecked"),
    ]:
        result, _ = imported(client, team, items, raw="placeholder")
        run = result["run"]
        response = client.post(
            f"/v1/research/runs/{run['id']}/imports",
            headers={**team["alice"]["headers"], "If-Match": str(run["version"])},
            json={
                "raw_output": output,
                "execution_status": "completed",
                "exit_code": 0,
                "environment": items["spec"]["content"]["environment"],
                "reason": "Retry same frozen input",
            },
        )
        assert response.status_code == 201, response.text
        content = response.json()["result"]["content"]
        assert content["execution_status"] == "completed"
        assert content["parse_status"] == parse
        assert content["validity_status"] == validity
        assert content["metrics"][items["error"]["id"]] is None
        assert len(response.json()["run"]["attempts"]) == 2


def test_uncertain_import_blocks_automatic_retry(client, team):
    items = catalog(client, team)
    result, data = imported(client, team, items, status="unknown")
    run = result["run"]
    assert run["status"] == "reconciliation_required"
    response = client.post(
        f"/v1/research/runs/{run['id']}/imports",
        headers={**team["alice"]["headers"], "If-Match": str(run["version"])},
        json=data,
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "OUTCOME_UNCERTAIN"
