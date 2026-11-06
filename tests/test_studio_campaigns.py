import time
from concurrent.futures import ThreadPoolExecutor

from test_studio_catalog import catalog, confirm
from test_studio_pairings import paired


def campaign(client, team, *, count=2, approve=True, adapter="science", **extra):
    items = catalog(client, team)
    recipe = {
        "id": "numerical",
        "name": "Placeholder enrollment",
        "workspace": "/selected/project",
        "argv": ["not-executed"],
    }
    runner, pairing = paired(
        client,
        team,
        actions=["local_compute", "publish_result"],
        recipes=[recipe] if adapter == "recipes" else None,
        adapter=adapter,
    )
    for key in ("contract", "problem", "error", "cost"):
        confirm(client, team, items[key])
    data = {
        "title": "Finite comparison",
        "pairing_id": pairing["id"],
        "runs": [
            {"spec_id": items["spec"]["id"], "estimates": {"cpu_seconds": 1}} for _ in range(count)
        ],
        "budget_limits": {"cpu_seconds": count},
        "expires_at": time.time() + 1800,
        **extra,
    }
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/research/campaigns",
        headers=team["bob"]["headers"],
        json=data,
    )
    assert response.status_code == 201, response.text
    plan = response.json()
    if approve:
        response = client.post(
            f"/v1/research/campaigns/{plan['id']}/approve",
            headers=team["alice"]["headers"],
            json={"manifest_sha256": plan["manifest_sha256"]},
        )
        assert response.status_code == 200, response.text
        plan = response.json()
    return items, runner, pairing, plan


def test_campaign_approval_is_atomic_idempotent_and_owner_bound(client, team):
    _, _, _, plan = campaign(client, team, approve=False)
    route = f"/v1/research/campaigns/{plan['id']}/approve"
    data = {"manifest_sha256": plan["manifest_sha256"]}
    assert client.post(route, headers=team["bob"]["headers"], json=data).status_code == 403
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: client.post(route, headers=team["alice"]["headers"], json=data), range(2)
            )
        )
    assert all(r.status_code == 200 for r in results)
    assert [r["id"] for r in results[0].json()["runs"]] == [
        r["id"] for r in results[1].json()["runs"]
    ]
    budget = results[0].json()["budgets"]["cpu_seconds"]
    assert budget == {
        "planned": 2.0,
        "reserved": 2.0,
        "actual": 0.0,
        "unknown_runs": 0,
        "limit": 2.0,
        "exceeded": False,
    }


def test_budget_units_unknown_estimates_and_stop_are_explicit(client, team):
    items, _, pairing, plan = campaign(client, team)
    route = f"/v1/workspaces/{team['workspace']['id']}/research/campaigns"
    data = {
        "title": "Over budget",
        "pairing_id": pairing["id"],
        "runs": [{"spec_id": items["spec"]["id"], "estimates": {"cpu_seconds": 5}}],
        "budget_limits": {"cpu_seconds": 1},
        "expires_at": time.time() + 600,
    }
    assert (
        client.post(route, headers=team["alice"]["headers"], json=data).json()["error"]["code"]
        == "BUDGET_EXCEEDED"
    )
    assert (
        client.post(
            route, headers=team["alice"]["headers"], json={**data, "budget_limits": {"usd": 1}}
        ).json()["error"]["code"]
        == "BUDGET_UNKNOWN"
    )
    stopped = client.post(
        f"/v1/research/campaigns/{plan['id']}/stop",
        headers={**team["alice"]["headers"], "If-Match": str(plan["version"])},
    )
    assert stopped.status_code == 200
    assert stopped.json()["budgets"]["cpu_seconds"]["reserved"] == 0
    assert all(r["status"] == "cancelled" for r in stopped.json()["runs"])


def test_scope_change_invalidates_campaign_approval(client, team):
    _, _, pairing, plan = campaign(client, team, approve=False)
    route = f"/v1/pairings/{pairing['id']}"
    assert (
        client.post(
            route + "/pause", headers={**team["alice"]["headers"], "If-Match": "1"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            route + "/resume", headers={**team["alice"]["headers"], "If-Match": "2"}
        ).status_code
        == 200
    )
    response = client.post(
        f"/v1/research/campaigns/{plan['id']}/approve",
        headers=team["alice"]["headers"],
        json={"manifest_sha256": plan["manifest_sha256"]},
    )
    assert response.status_code == 409
