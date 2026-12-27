import uuid

from test_studio_catalog import catalog, publication
from test_studio_figures import figure
from test_studio_runs import imported

from markov.models import Task
from markov.tasks import context_package


def test_annotation_directly_hands_exact_research_state_to_agent(client, team, database):
    items = catalog(client, team)
    result, _ = imported(client, team, items)
    plot = figure(client, team, items, [result["result"]["id"]])
    headers = {**team["bob"]["headers"], "Idempotency-Key": uuid.uuid4().hex}
    annotation = client.post(
        f"/v1/research/figures/{plot['id']}/annotations",
        headers=headers,
        json={
            "body": "Please check convergence",
            "selection": {"kind": "points", "result_ids": [result["result"]["id"]]},
        },
    ).json()
    response = client.post(
        f"/v1/research/annotations/{annotation['id']}/requests",
        headers={**headers, "Idempotency-Key": uuid.uuid4().hex},
        json={
            "title": "Analyze selected result",
            "body": "Propose a convergence experiment; do not execute it.",
            "checkpoint_id": team["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": team["agent"]["id"],
            "research_publication_ids": [items["spec"]["id"], result["result"]["id"]],
        },
    )
    assert response.status_code == 201, response.text
    task = response.json()["task"]
    assert task["operation"] == "analyze"
    assert task["manifest"]["research_annotations"][0]["id"] == annotation["id"]
    with database.session() as db:
        stored = db.get(Task, task["id"])
        package = context_package(db, stored, team["alice"]["user"]["id"])
        assert {
            source["publication_id"] for source in package["sources"] if "publication_id" in source
        } == {items["spec"]["id"], result["result"]["id"], plot["id"]}
    old = items["problem"]
    publication(
        client,
        team,
        old["key"],
        {**old["content"], "comparison_key": "revised"},
        previous_id=old["id"],
    )
    stale = client.get(f"/v1/research/publications/{plot['id']}", headers=headers).json()
    assert stale["possibly_stale"] and old["id"] in stale["superseded_input_ids"]
    task_after = client.get(f"/v1/tasks/{task['id']}", headers=headers).json()
    assert task_after["manifest_sha256"] == task["manifest_sha256"]
    # Directly superseding a frozen figure or adding a post-freeze annotation surfaces input drift
    # while leaving the frozen manifest and hash untouched.
    revised_plot = figure(
        client,
        team,
        items,
        [result["result"]["id"]],
        previous_id=plot["id"],
        chart="line",
    )
    later_annotation = client.post(
        f"/v1/research/figures/{plot['id']}/annotations",
        headers={**team["alice"]["headers"], "Idempotency-Key": uuid.uuid4().hex},
        json={
            "body": "Follow-up convergence observation after handoff.",
            "selection": {"kind": "points", "result_ids": [result["result"]["id"]]},
        },
    )
    assert later_annotation.status_code == 201, later_annotation.text
    drifted = client.get(f"/v1/tasks/{task['id']}", headers=headers).json()
    assert drifted["manifest_sha256"] == task["manifest_sha256"]
    assert drifted["input_drift"]["material"] is True
    assert drifted["input_drift"]["counts"] == {
        "research_annotation_added": 1,
        "research_publication_superseded": 1,
    }
    assert drifted["input_drift"]["items"][0]["current_id"] == revised_plot["id"]
    assert (
        drifted["input_drift"]["items"][1]["latest_annotation_id"] == later_annotation.json()["id"]
    )


def test_research_checkpoint_preserves_decisions_and_explicit_scope(client, team):
    items = catalog(client, team)
    result, _ = imported(client, team, items)
    plot = figure(client, team, items, [result["result"]["id"]])
    prefix = f"/v1/workspaces/{team['workspace']['id']}/research"
    headers = team["alice"]["headers"]
    decision = client.post(
        prefix + "/decisions",
        headers=headers,
        json={
            "key": "next-step",
            "title": "Add convergence study",
            "checkpoint_id": team["checkpoint"]["id"],
            "publication_ids": [plot["id"]],
            "choice": "recompute",
            "rationale": "Need a smaller time step.",
        },
    )
    assert decision.status_code == 201, decision.text
    data = {
        "key": "study-state",
        "title": "Handoff",
        "publication_ids": [
            items["spec"]["id"],
            result["result"]["id"],
            plot["id"],
            decision.json()["id"],
        ],
        "evaluation_rules": "Software example; domain review pending.",
        "open_questions": ["Convergence?"],
    }
    preview = client.post(prefix + "/checkpoints/preview", headers=headers, json=data).json()
    checkpoint = client.post(
        prefix + "/checkpoints",
        headers=headers,
        json={**data, "manifest_sha256": preview["manifest_sha256"]},
    )
    assert checkpoint.status_code == 201, checkpoint.text
    shared = client.get(
        f"/v1/research/publications/{checkpoint.json()['id']}", headers=team["bob"]["headers"]
    ).json()
    assert shared["content"]["open_questions"] == ["Convergence?"]
    assert len(shared["content"]["publications"]) == 4
    assert "private" not in shared["content"].get("sources", {})
