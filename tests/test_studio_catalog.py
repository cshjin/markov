from concurrent.futures import ThreadPoolExecutor


def publication(client, team, key, content, **extra):
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/research/publications",
        headers=team["alice"]["headers"],
        json={"key": key, "title": key, "content": content, **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()


def catalog(client, team):
    from markov.domain_plugins import numerical_environment

    contract = publication(
        client,
        team,
        "decay-contract",
        {
            "type": "contract",
            "plugin": "decay-euler-v1",
            "validator": "decay-euler-v1",
            "description": "Explicit Euler integration of y'=-rate*y; illustrative analytic reference.",
        },
    )
    problem = publication(
        client,
        team,
        "decay",
        {
            "type": "problem",
            "definition": {"rate": 1, "time": 1, "initial": 1},
            "unit_system": "dimensionless",
            "comparison_key": "decay-y-at-1",
        },
    )
    candidate = publication(
        client,
        team,
        "euler-10",
        {
            "type": "candidate",
            "problem_id": problem["id"],
            "method": "explicit-euler",
            "configuration": {"steps": 10},
        },
    )
    error = publication(
        client,
        team,
        "absolute-error",
        {
            "type": "metric",
            "unit": "1",
            "direction": "minimize",
            "definition": "abs(y_numeric - initial*exp(-rate*time))",
            "reference": "analytic exponential",
            "implementation": "absolute-error-decay-v1",
        },
    )
    cost = publication(
        client,
        team,
        "steps",
        {
            "type": "metric",
            "unit": "steps",
            "direction": "minimize",
            "definition": "Number of explicit Euler integration steps",
            "reference": "candidate configuration",
            "implementation": "euler-step-count-v1",
        },
    )
    spec = publication(
        client,
        team,
        "euler-spec",
        {
            "type": "spec",
            "contract_id": contract["id"],
            "problem_id": problem["id"],
            "candidate_id": candidate["id"],
            "metric_ids": [error["id"], cost["id"]],
            "metric_bindings": {"absolute_error": error["id"], "steps": cost["id"]},
            "checkpoint_id": team["checkpoint"]["id"],
            "environment": numerical_environment(),
        },
    )
    return {
        "contract": contract,
        "problem": problem,
        "candidate": candidate,
        "error": error,
        "cost": cost,
        "spec": spec,
    }


def confirm(client, team, item):
    response = client.post(
        f"/v1/research/publications/{item['id']}/confirm",
        headers=team["alice"]["headers"],
        json={"sha256": item["sha256"], "note": "Confirmed for software example only."},
    )
    assert response.status_code == 200, response.text


def test_catalog_freezes_inputs_and_serializes_new_versions(client, team):
    items = catalog(client, team)
    assert len(items["spec"]["input_refs"]) == 6
    original = items["problem"]
    content = {**original["content"], "comparison_key": "changed"}
    route = f"/v1/workspaces/{team['workspace']['id']}/research/publications"
    data = {
        "key": original["key"],
        "title": "Revised",
        "content": content,
        "previous_id": original["id"],
    }
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda i: client.post(
                    route, headers=team["alice"]["headers"], json={**data, "title": str(i)}
                ),
                range(2),
            )
        )
    assert sorted(r.status_code for r in results) == [201, 409]
    unchanged = client.get(
        f"/v1/research/publications/{original['id']}", headers=team["bob"]["headers"]
    ).json()
    assert unchanged["content"] == original["content"]
    spec = client.get(
        f"/v1/research/publications/{items['spec']['id']}", headers=team["bob"]["headers"]
    ).json()
    assert spec["input_refs"][1]["sha256"] == original["sha256"]
    assert (
        client.patch(
            f"/v1/research/publications/{original['id']}",
            headers=team["alice"]["headers"],
            json={"title": "overwrite"},
        ).status_code
        == 405
    )


def test_cross_space_references_and_confirmation_authority(client, team):
    items = catalog(client, team)
    headers = team["alice"]["headers"]
    another = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=headers,
        json={
            "title": "Private study",
            "goal": "Separate",
            "visibility": "restricted",
            "member_ids": [],
        },
    ).json()
    response = client.post(
        f"/v1/workspaces/{another['id']}/research/publications",
        headers=headers,
        json={"key": "bad", "title": "Bad", "content": items["spec"]["content"]},
    )
    assert response.status_code == 404
    private = client.post(
        f"/v1/workspaces/{another['id']}/research/publications",
        headers=headers,
        json={"key": "private", "title": "Private", "content": items["problem"]["content"]},
    ).json()
    assert (
        client.get(
            f"/v1/research/publications/{private['id']}", headers=team["bob"]["headers"]
        ).status_code
        == 404
    )
    contract = items["contract"]
    assert (
        client.post(
            f"/v1/research/publications/{contract['id']}/confirm",
            headers=team["bob"]["headers"],
            json={"sha256": contract["sha256"], "note": "Can't authorize"},
        ).status_code
        == 403
    )
    confirm(client, team, contract)
    result = client.get(f"/v1/research/publications/{contract['id']}", headers=headers).json()
    assert result["confirmation"]["author_id"] == team["alice"]["user"]["id"]
    assert result["sha256"] == contract["sha256"]


def test_catalog_rejects_nonfinite_and_unknown_fields(client, team):
    route = f"/v1/workspaces/{team['workspace']['id']}/research/publications"
    response = client.post(
        route,
        headers={**team["alice"]["headers"], "Content-Type": "application/json"},
        content='{"key":"bad","title":"bad","content":{"type":"problem","definition":{"x":NaN},"unit_system":"1","comparison_key":"x"}}',
    )
    assert response.status_code == 422
    assert (
        client.post(
            route,
            headers=team["alice"]["headers"],
            json={
                "key": "bad",
                "title": "bad",
                "content": {
                    "type": "contract",
                    "plugin": "manual-json-v1",
                    "description": "manual",
                    "shell": "rm -rf /",
                },
            },
        ).status_code
        == 422
    )
