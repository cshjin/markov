import uuid
import xml.etree.ElementTree as ET

from test_studio_catalog import catalog, publication
from test_studio_runs import imported


def figure(client, team, items, result_ids, **extra):
    data = {
        "key": "comparison",
        "title": "Error versus cost",
        "result_ids": result_ids,
        "x_metric_id": items["cost"]["id"],
        "y_metric_id": items["error"]["id"],
        "include_unreviewed": True,
        **extra,
    }
    route = f"/v1/workspaces/{team['workspace']['id']}/research/figures"
    preview = client.post(route + "/preview", headers=team["alice"]["headers"], json=data)
    assert preview.status_code == 200, preview.text
    response = client.post(
        route,
        headers=team["alice"]["headers"],
        json={**data, "manifest_sha256": preview.json()["manifest_sha256"]},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_figure_has_exact_provenance_log_exclusions_and_safe_svg(client, team):
    items = catalog(client, team)
    positive, _ = imported(client, team, items)
    zero, _ = imported(
        client, team, items, metrics={items["error"]["id"]: 0, items["cost"]["id"]: 10}
    )
    failed, _ = imported(client, team, items, status="failed")
    plot = figure(
        client,
        team,
        items,
        [r["result"]["id"] for r in (positive, zero, failed)],
        y_scale="log",
        title='<script>alert("x")</script>',
    )
    assert len(plot["content"]["rows"]) == 1
    assert {e["reason"] for e in plot["content"]["excluded"]} == {
        "nonpositive_log_value",
        "execution_not_completed",
    }
    assert plot["content"]["rows"][0]["spec_id"] == items["spec"]["id"]
    svg = client.get(
        f"/v1/research/figures/{plot['id']}/export.svg", headers=team["bob"]["headers"]
    )
    assert svg.status_code == 200
    root = ET.fromstring(svg.text)
    assert root.tag.endswith("svg") and "<script>" not in svg.text
    assert plot["sha256"] in svg.text
    exported = client.get(
        f"/v1/research/figures/{plot['id']}/export.json", headers=team["bob"]["headers"]
    ).json()
    assert exported["content"] == plot["content"]


def test_annotations_are_semantic_and_bind_exact_figure_version(client, team):
    items = catalog(client, team)
    result, _ = imported(client, team, items)
    plot = figure(client, team, items, [result["result"]["id"]], chart="line")
    route = f"/v1/research/figures/{plot['id']}/annotations"
    data = {
        "body": "Check convergence here.",
        "selection": {"kind": "region", "x_min": 0, "x_max": 20, "y_min": 0, "y_max": 1},
    }
    headers = {**team["bob"]["headers"], "Idempotency-Key": uuid.uuid4().hex}
    response = client.post(route, headers=headers, json=data)
    assert response.status_code == 201, response.text
    annotation = response.json()
    assert annotation["selection"]["result_ids"] == [result["result"]["id"]]
    assert annotation["selection"]["coordinate_system"]["x_metric_id"] == items["cost"]["id"]
    assert client.post(route, headers=headers, json=data).json()["id"] == annotation["id"]
    revised = figure(
        client, team, items, [result["result"]["id"]], previous_id=plot["id"], chart="scatter"
    )
    assert (
        client.get(f"/v1/research/figures/{revised['id']}/annotations", headers=headers).json()
        == []
    )
    assert (
        client.post(
            route,
            headers={**headers, "Idempotency-Key": uuid.uuid4().hex},
            json={
                "body": "Bad",
                "selection": {"kind": "points", "result_ids": ["0" * 32]},
            },
        ).status_code
        == 422
    )


def test_figure_rejects_mixed_inputs_and_filters_never_create_runs(client, team):
    items = catalog(client, team)
    result, _ = imported(client, team, items)
    before = client.get(
        f"/v1/workspaces/{team['workspace']['id']}/research/runs", headers=team["alice"]["headers"]
    ).json()
    plot = figure(client, team, items, [result["result"]["id"]], include_unreviewed=False)
    assert plot["content"]["rows"] == []
    assert plot["content"]["excluded"][0]["reason"] == "validity_unconfirmed"
    after = client.get(
        f"/v1/workspaces/{team['workspace']['id']}/research/runs", headers=team["alice"]["headers"]
    ).json()
    assert before == after
    changed_spec = publication(
        client,
        team,
        "different-precision",
        {
            **items["spec"]["content"],
            "parameters": {"precision": "different"},
        },
    )
    other, _ = imported(client, team, items, spec=changed_spec)
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/research/figures/preview",
        headers=team["alice"]["headers"],
        json={
            "key": "mixed",
            "title": "Mixed precision",
            "result_ids": [result["result"]["id"], other["result"]["id"]],
            "x_metric_id": items["cost"]["id"],
            "y_metric_id": items["error"]["id"],
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INCOMPARABLE_RESULTS"


def test_extreme_finite_metrics_export_without_nonfinite_geometry(client, team):
    items = catalog(client, team)
    result, _ = imported(
        client, team, items, metrics={items["cost"]["id"]: 1.7e308, items["error"]["id"]: 1.7e308}
    )
    plot = figure(client, team, items, [result["result"]["id"]], y_scale="log")
    response = client.get(
        f"/v1/research/figures/{plot['id']}/export.svg", headers=team["alice"]["headers"]
    )
    assert response.status_code == 200
    assert "nan" not in response.text.lower() and "infinity" not in response.text.lower()
