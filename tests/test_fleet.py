import asyncio
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from conftest import register
from sqlalchemy import func, select
from test_execution import claim, enroll, result_payload

from markov.models import Agent, ArtifactVersion, Attempt, FleetMember, Task
from markov.security import canonical_hash
from markov.worker import HostedWorker


def create_fleet(client, team, **overrides):
    response = client.post(
        "/v1/fleets",
        headers=team["alice"]["headers"],
        json={
            "project_id": team["project"]["id"],
            "handle": "fleet-" + uuid.uuid4().hex[:8],
            "name": "Personal fleet",
            **overrides,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def squad(client, team):
    fleet = create_fleet(client, team)
    agents = [team["agent"]]
    for i in range(2):
        response = client.post(
            "/v1/agents",
            headers=team["alice"]["headers"],
            json={
                "project_id": team["project"]["id"],
                "name": f"Specialist {i}",
                "handle": f"specialist-{i}",
                "execution_mode": "connector",
            },
        )
        assert response.status_code == 201, response.text
        agents.append(response.json())
    for agent in agents:
        response = client.post(
            f"/v1/fleets/{fleet['id']}/members",
            headers=team["alice"]["headers"],
            json={"agent_id": agent["id"]},
        )
        assert response.status_code == 201, response.text
    return {**team, "fleet": fleet, "agents": agents}


def item(squad, index=0, **overrides):
    return {
        "target_agent_id": squad["agents"][index]["id"],
        "title": "Analyze recovery",
        "body": "Review the shared proposal.",
        "kind": "analysis",
        **overrides,
    }


def submit(client, squad, *, items=None, key=None, **overrides):
    return client.post(
        f"/v1/fleets/{squad['fleet']['id']}/delegations",
        headers={**squad["alice"]["headers"], "Idempotency-Key": key or str(uuid.uuid4())},
        json={
            "workspace_id": squad["workspace"]["id"],
            "checkpoint_id": squad["checkpoint"]["id"],
            "items": items if items is not None else [item(squad)],
            **overrides,
        },
    )


def root(client, squad, index=0):
    response = submit(client, squad, items=[item(squad, index)])
    assert response.status_code == 201, response.text
    runner = enroll(client, {**squad, "agent": squad["agents"][index]})
    work = claim(client, runner)
    assert work["task"] is not None, work
    return runner, work


def route(work):
    return f"/v1/tasks/{work['task']['id']}/attempts/{work['attempt']['id']}"


def delegate(client, squad, runner, work, index=1, key=None, **overrides):
    return client.post(
        route(work) + "/delegations",
        headers={**runner["headers"], "Idempotency-Key": key or str(uuid.uuid4())},
        json={**item(squad, index), "epoch": work["attempt"]["epoch"], **overrides},
    )


def complete(client, runner, work, summary="Published fleet result"):
    payload = result_payload(work)
    payload["result"].update(summary=summary, unknowns=[])
    response = client.post(route(work) + "/result", headers=runner["headers"], json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def patch_fleet(client, squad, **changes):
    url = f"/v1/fleets/{squad['fleet']['id']}"
    current = client.get(url, headers=squad["alice"]["headers"]).json()
    response = client.patch(
        url,
        headers={**squad["alice"]["headers"], "If-Match": str(current["version"])},
        json=changes,
    )
    assert response.status_code == 200, response.text
    return response.json()


def patch_workspace(client, squad, **changes):
    url = f"/v1/workspaces/{squad['workspace']['id']}"
    current = client.get(url, headers=squad["alice"]["headers"]).json()["workspace"]
    response = client.patch(
        url,
        headers={**squad["alice"]["headers"], "If-Match": str(current["version"])},
        json=changes,
    )
    assert response.status_code == 200, response.text


def checkpoint(client, squad, workspace_id):
    draft = client.post(
        f"/v1/workspaces/{workspace_id}/checkpoint-drafts",
        headers=squad["alice"]["headers"],
        json={
            "title": "Next checkpoint",
            "summary": "A new version",
            "files": [{"path": "proposal.md", "content": "Updated proposal"}],
        },
    ).json()["draft"]
    response = client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=squad["alice"]["headers"],
        json={"manifest_sha256": draft["manifest_sha256"]},
    )
    assert response.status_code == 200, response.text
    return response.json()


def parallel(*calls):
    barrier = Barrier(len(calls))

    def invoke(call):
        barrier.wait(timeout=10)
        return call()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(invoke, calls))


def test_fleet_delegations_freeze_criteria_and_pool_review_feedback(client, squad):
    conditions = ["State the evidence limitations."]
    submitted = submit(client, squad, items=[item(squad, acceptance_criteria=conditions)])
    assert submitted.status_code == 201, submitted.text
    runner = enroll(client, squad)
    work = claim(client, runner)
    assert work["context"]["manifest"]["acceptance_criteria"] == [
        {"id": "ac-1", "description": conditions[0]}
    ]
    child = delegate(client, squad, runner, work, acceptance_criteria=["Identify a missing check."])
    assert child.status_code == 201, child.text
    child_runner = enroll(client, {**squad, "agent": squad["agents"][1]})
    child_work = claim(client, child_runner)
    assert (
        child_work["context"]["manifest"]["acceptance_criteria"][0]["description"]
        == "Identify a missing check."
    )
    completed = complete(client, runner, work)
    review = client.post(
        f"/v1/tasks/{completed['id']}/review",
        headers={**squad["alice"]["headers"], "If-Match": str(completed["version"])},
        json={
            "status": "changes_requested",
            "note": "The experiment was not run.",
            "criteria": [{"criterion_id": "ac-1", "status": "not_met"}],
        },
    )
    assert review.status_code == 200, review.text
    followup = submit(client, squad, items=[item(squad, 2)]).json()["delegations"][0]["task"]
    next_runner = enroll(client, {**squad, "agent": squad["agents"][2]})
    next_work = claim(client, next_runner)
    assert next_work["task"]["id"] == followup["id"]
    source = next_work["context"]["manifest"]["prior_results"][0]
    assert source["task_id"] == completed["id"]
    assert source["review_status"] == "changes_requested"
    assert source["review"]["note"] == "The experiment was not run."
    assert source["review"]["criteria"][0]["status"] == "not_met"


def test_pool_review_changes_appear_as_drift_and_runners_see_summaries(client, squad):
    runner, work = root(client, squad)
    completed = complete(client, runner, work)
    followup = submit(client, squad, items=[item(squad, 2)]).json()["delegations"][0]["task"]
    frozen = client.get(f"/v1/tasks/{followup['id']}", headers=squad["bob"]["headers"]).json()
    assert frozen["manifest"]["prior_results"][0]["review_status"] == "unreviewed"
    review = client.post(
        f"/v1/tasks/{completed['id']}/review",
        headers={**squad["alice"]["headers"], "If-Match": str(completed["version"])},
        json={"status": "changes_requested", "note": "Check the pool result."},
    )
    assert review.status_code == 200, review.text
    detail = client.get(f"/v1/tasks/{followup['id']}", headers=squad["bob"]["headers"]).json()
    assert detail["input_drift"]["material"] is True
    assert detail["input_drift"]["items"][0] == {
        "code": "source_review_changed",
        "material": True,
        "task_id": completed["id"],
        "title": completed["title"],
        "frozen_review_status": "unreviewed",
        "current_review_status": "changes_requested",
    }
    listed = client.get(
        f"/v1/fleets/{squad['fleet']['id']}/tasks", headers=squad["alice"]["headers"]
    ).json()
    assert (
        next(t for t in listed if t["id"] == followup["id"])["input_drift"]
        == (detail["input_drift"])
    )
    next_runner = enroll(client, {**squad, "agent": squad["agents"][2]})
    next_work = claim(client, next_runner)
    assert next_work["task"]["input_drift"] == {
        "material": True,
        "counts": {"source_review_changed": 1},
        "basis_sequence": 1,
        "current_sequence": 1,
    }


def test_fleet_task_detail_attributes_the_actual_delegating_agent(client, squad):
    runner, work = root(client, squad)
    child = delegate(client, squad, runner, work).json()["task"]
    detail = client.get(f"/v1/tasks/{child['id']}", headers=squad["bob"]["headers"]).json()
    assert detail["requested_by"] == {
        "kind": "agent",
        "id": squad["agents"][0]["id"],
        "on_behalf_of": squad["alice"]["user"]["id"],
    }
    assert detail["requester_id"] == squad["alice"]["user"]["id"]
    assert detail["manifest"]["parent_task_id"] == work["task"]["id"]
    assert canonical_hash(detail["manifest"]) == detail["manifest_sha256"]
    outsider = register(client, "outsider")
    assert client.get(f"/v1/tasks/{child['id']}", headers=outsider["headers"]).status_code == 404


def test_exploration_export_scopes_fleet_metadata_and_rechecks_owner_access(
    client, squad, database
):
    from markov.models import ProjectMember

    runner, work = root(client, squad)
    complete(client, runner, work)
    unrelated = create_fleet(client, squad, name="Unrelated fleet metadata")
    private = client.post(
        f"/v1/projects/{squad['project']['id']}/workspaces",
        headers=squad["alice"]["headers"],
        json={
            "title": "Hidden exploration",
            "goal": "Private research",
            "visibility": "restricted",
        },
    ).json()
    cp = checkpoint(client, squad, private["id"])
    private_runner, private_work = root(
        client, {**squad, "workspace": private, "checkpoint": cp}, 1
    )
    complete(client, private_runner, private_work, "Unshared result sentinel")
    url = f"/v1/workspaces/{squad['workspace']['id']}/export"
    response = client.get(url, headers=squad["bob"]["headers"])
    assert response.status_code == 200
    exported = response.json()
    assert [fleet["id"] for fleet in exported["fleets"]] == [squad["fleet"]["id"]]
    assert {member["agent_id"] for member in exported["fleets"][0]["members"]} == {
        agent["id"] for agent in squad["agents"]
    }
    for absent in (
        unrelated["id"],
        private["id"],
        private_work["task"]["id"],
        "Unshared result sentinel",
    ):
        assert absent not in response.text
    with database.session(write=True) as db:
        membership = db.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == squad["project"]["id"],
                ProjectMember.user_id == squad["alice"]["user"]["id"],
            )
        )
        membership.active = False
    after = client.get(url, headers=squad["bob"]["headers"])
    assert after.status_code == 200 and after.json()["fleets"] == []
    assert after.json()["tasks"][0]["fleet_id"] == squad["fleet"]["id"]


def test_fleet_crud_authorization_and_versions(client, squad):
    fid = squad["fleet"]["id"]
    path = f"/v1/fleets/{fid}"
    before = client.get(path, headers=squad["alice"]["headers"]).json()
    assert before["member_count"] == 3
    assert (
        client.patch(
            path,
            headers={**squad["bob"]["headers"], "If-Match": str(before["version"])},
            json={"status": "paused"},
        ).status_code
        == 403
    )
    removed = client.delete(
        path + f"/members/{squad['agents'][2]['id']}", headers=squad["alice"]["headers"]
    )
    assert removed.status_code == 200
    assert (
        client.patch(
            path,
            headers={**squad["alice"]["headers"], "If-Match": str(before["version"])},
            json={"status": "paused"},
        ).status_code
        == 409
    )
    assert patch_fleet(client, squad, name="Renamed")["name"] == "Renamed"
    outsider = register(client, "outsider")
    for url in [path, path + "/tasks", f"/v1/fleets?project_id={squad['project']['id']}"]:
        assert client.get(url, headers=outsider["headers"]).status_code == 404
    assert (
        client.post(
            path + "/members",
            headers=squad["bob"]["headers"],
            json={"agent_id": squad["agents"][2]["id"]},
        ).status_code
        == 403
    )


def test_restricted_tasks_filtered_before_limit_and_audience_changes(client, squad):
    public = submit(client, squad).json()["delegations"][0]["task"]
    private = client.post(
        f"/v1/projects/{squad['project']['id']}/workspaces",
        headers=squad["alice"]["headers"],
        json={
            "title": "Private work",
            "goal": "Private goal",
            "visibility": "restricted",
            "member_ids": [],
        },
    ).json()
    cp = checkpoint(client, squad, private["id"])
    secret = {**squad, "workspace": private, "checkpoint": cp}
    runner, work = root(client, secret, 1)
    complete(client, runner, work, "Confidential result")
    path = f"/v1/fleets/{squad['fleet']['id']}/tasks"
    response = client.get(path + "?limit=1", headers=squad["bob"]["headers"])
    assert [t["id"] for t in response.json()] == [public["id"]]
    assert "Confidential" not in response.text
    assert (
        client.get(
            path + f"?workspace_id={private['id']}", headers=squad["bob"]["headers"]
        ).status_code
        == 404
    )
    assert (
        client.get(f"/v1/tasks/{work['task']['id']}", headers=squad["bob"]["headers"]).status_code
        == 404
    )
    pool = f"/v1/fleets/{squad['fleet']['id']}/context-pool?workspace_id={private['id']}&checkpoint_id={cp['id']}"
    assert client.get(pool, headers=squad["bob"]["headers"]).status_code == 404
    patch_workspace(client, squad, visibility="restricted", member_ids=[])
    assert client.get(path, headers=squad["bob"]["headers"]).json() == []


def test_fleet_workspace_project_scope(client, squad):
    project = client.post(
        "/v1/projects",
        headers=squad["alice"]["headers"],
        json={"tenant_id": squad["alice"]["team"]["id"], "name": "Other project"},
    ).json()
    workspace = client.post(
        f"/v1/projects/{project['id']}/workspaces",
        headers=squad["alice"]["headers"],
        json={"title": "Other work", "goal": "Other goal"},
    ).json()
    cp = checkpoint(client, squad, workspace["id"])
    assert (
        submit(client, squad, workspace_id=workspace["id"], checkpoint_id=cp["id"]).status_code
        == 404
    )
    path = f"/v1/fleets/{squad['fleet']['id']}"
    assert (
        client.get(
            path + f"/tasks?workspace_id={workspace['id']}", headers=squad["alice"]["headers"]
        ).status_code
        == 404
    )
    assert (
        client.get(
            path + f"/context-pool?workspace_id={workspace['id']}&checkpoint_id={cp['id']}",
            headers=squad["alice"]["headers"],
        ).status_code
        == 404
    )


def test_pool_inputs_consumed_and_frozen_across_later_publications(client, squad):
    runner, work = root(client, squad)
    complete(client, runner, work, "First shared result")
    followup = submit(client, squad, items=[item(squad, 1)]).json()["delegations"][0]["task"]
    third_runner, third_work = root(client, squad, 2)
    complete(client, third_runner, third_work, "Published after followup froze")
    reader = enroll(client, {**squad, "agent": squad["agents"][1]})
    consumed = claim(client, reader)
    assert consumed["task"]["id"] == followup["id"], consumed
    refs = consumed["context"]["manifest"]["fleet_pool_refs"]
    assert len(refs) == 1 and refs[0]["task_id"] == work["task"]["id"]
    assert "First shared result" in str(consumed["context"]["sources"])
    assert "Published after followup froze" not in str(consumed["context"])
    read = client.get(
        route(consumed) + f"/context?epoch={consumed['attempt']['epoch']}",
        headers=reader["headers"],
    )
    assert read.status_code == 200 and read.json() == consumed["context"]
    complete(client, reader, consumed)
    cp = checkpoint(client, squad, squad["workspace"]["id"])
    next_task = submit(client, squad, checkpoint_id=cp["id"]).json()["delegations"][0]["task"]
    detail = client.get(f"/v1/tasks/{next_task['id']}", headers=squad["alice"]["headers"]).json()
    assert detail["manifest"]["fleet_pool_refs"] == []


@pytest.mark.parametrize("corruption", ["fleet", "workspace", "checkpoint", "content", "reference"])
def test_pool_integrity_verifies_source_scope_and_hash(client, squad, database, corruption):
    runner, work = root(client, squad)
    complete(client, runner, work)
    followup = submit(client, squad, items=[item(squad, 1)]).json()["delegations"][0]["task"]
    other_workspace = client.post(
        f"/v1/projects/{squad['project']['id']}/workspaces",
        headers=squad["alice"]["headers"],
        json={"title": "Other", "goal": "Other"},
    ).json()
    other_cp = checkpoint(client, squad, other_workspace["id"])
    with database.session(write=True) as db:
        source = db.get(Task, work["task"]["id"])
        if corruption == "fleet":
            source.fleet_id = None
        elif corruption == "workspace":
            source.workspace_id = other_workspace["id"]
        elif corruption == "checkpoint":
            source.checkpoint_id = other_cp["id"]
        elif corruption == "content":
            db.scalar(
                select(ArtifactVersion).where(ArtifactVersion.task_id == source.id)
            ).content = "Corrupt"
        else:
            target = db.get(Task, followup["id"])
            manifest = dict(target.manifest)
            manifest["fleet_pool_refs"][0]["task_id"] = followup["id"]
            target.manifest = manifest
            target.manifest_sha256 = canonical_hash(manifest)
    reader = enroll(client, {**squad, "agent": squad["agents"][1]})
    response = client.post(f"/v1/runners/{reader['runner']['id']}/claim", headers=reader["headers"])
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "INPUT_INTEGRITY_ERROR"


def test_pool_omissions_are_explicit_and_do_not_block_smaller_results(client, squad, config):
    config.fleet_pool_max_chars = 2000
    runner, work = root(client, squad)
    complete(client, runner, work, "small result")
    runner2, work2 = root(client, squad, 1)
    complete(client, runner2, work2, "x" * 3000)
    reader, next_work = root(client, squad, 2)
    context = next_work["context"]
    assert [ref["task_id"] for ref in context["manifest"]["fleet_pool_refs"]] == [
        work["task"]["id"]
    ]
    assert context["omitted"][0]["reason"] == "fleet_pool_budget"
    assert context["omitted"][0]["task_id"] == work2["task"]["id"]
    complete(client, reader, next_work)
    config.fleet_pool_max_items = 1
    config.fleet_pool_max_chars = 40000
    pool = client.get(
        f"/v1/fleets/{squad['fleet']['id']}/context-pool",
        headers=squad["alice"]["headers"],
        params={
            "workspace_id": squad["workspace"]["id"],
            "checkpoint_id": squad["checkpoint"]["id"],
        },
    ).json()
    assert len(pool["artifacts"]) == 1
    assert pool["artifacts"][0]["task_id"] == next_work["task"]["id"]
    assert len(pool["omitted"]) == 2
    assert {r["reason"] for r in pool["omitted"]} == {"fleet_pool_items"}


@pytest.mark.parametrize(
    "policy",
    [
        {"auto_accept_analysis": False},
        {"require_approval_for": ["analysis"]},
    ],
)
def test_effective_policy_requires_exact_approval_for_both_paths(client, squad, policy):
    runner, work = root(client, squad)
    patch_fleet(client, squad, delegation_policy=policy)
    human = submit(client, squad, items=[item(squad, 2)]).json()["delegations"][0]["task"]
    child = delegate(client, squad, runner, work).json()["task"]
    for task in [human, child]:
        assert task["status"] == "approval_required" and task["approval"]
        approved = client.post(
            f"/v1/approvals/{task['approval']['id']}/resolve",
            headers=squad["alice"]["headers"],
            json={"manifest_sha256": task["manifest_sha256"], "approved": True},
        )
        assert approved.status_code == 200
    child_runner = enroll(client, {**squad, "agent": squad["agents"][1]})
    assert claim(client, child_runner)["task"]["id"] == child["id"]


def test_policy_defaults_ceiling_validation_and_runtime_tightening(client, squad, config):
    config.fleet_default_auto_accept_analysis = False
    task = submit(client, squad).json()["delegations"][0]["task"]
    assert task["status"] == "approval_required"
    config.fleet_default_auto_accept_analysis = True
    queued = submit(client, squad, items=[item(squad, 1)]).json()["delegations"][0]["task"]
    patch_fleet(
        client,
        squad,
        delegation_policy={"auto_accept_analysis": False, "max_fleet_tasks_per_checkpoint": 2},
    )
    reader = enroll(client, {**squad, "agent": squad["agents"][1]})
    assert claim(client, reader)["task"] is None
    assert (
        client.get(f"/v1/tasks/{queued['id']}", headers=squad["alice"]["headers"]).json()["status"]
        == "approval_required"
    )
    assert submit(client, squad).status_code == 429
    for invalid in [
        {"unknown": True},
        {"context_pool": {"mode": "all"}},
        {"max_delegation_depth": 2},
        {"auto_accept_experiment": True},
        {"max_fleet_tasks_per_checkpoint": 0},
    ]:
        response = client.post(
            "/v1/fleets",
            headers=squad["alice"]["headers"],
            json={
                "project_id": squad["project"]["id"],
                "handle": "invalid",
                "name": "Invalid",
                "delegation_policy": invalid,
            },
        )
        assert response.status_code == 422, response.text
    config.max_fleet_tasks_per_checkpoint = 2
    current = patch_fleet(client, squad, delegation_policy={"max_fleet_tasks_per_checkpoint": 200})
    assert current["effective_policy"]["max_fleet_tasks_per_checkpoint"] == 2
    assert submit(client, squad).status_code == 429


def test_manual_agent_and_recipe_remain_approval_bound(client, squad):
    runner, work = root(client, squad)
    client.patch(
        f"/v1/agents/{squad['agents'][1]['id']}",
        headers=squad["alice"]["headers"],
        json={"policy": "manual"},
    ).raise_for_status()
    child = delegate(client, squad, runner, work).json()["task"]
    assert child["status"] == "approval_required"
    recipe = {
        "id": "tests",
        "name": "Tests",
        "argv": ["python", "-m", "pytest"],
        "workspace": "/test/project",
        "timeout_seconds": 30,
    }
    executor = enroll(client, {**squad, "agent": squad["agents"][2]}, recipes=[recipe])
    response = delegate(
        client,
        squad,
        runner,
        work,
        2,
        kind="experiment",
        runner_id=executor["runner"]["id"],
        recipe_id="tests",
    )
    task = response.json()["task"]
    assert response.status_code == 201 and task["status"] == "approval_required"
    assert claim(client, executor)["task"] is None
    assert (
        client.post(
            f"/v1/approvals/{task['approval']['id']}/resolve",
            headers=squad["alice"]["headers"],
            json={"approved": True, "manifest_sha256": "0" * 64},
        ).status_code
        == 409
    )


@pytest.mark.parametrize("hosted", [False, True])
def test_pause_blocks_already_queued_claims_then_resume(client, squad, config, database, hosted):
    if hosted:
        with database.session(write=True) as db:
            db.get(Agent, squad["agents"][0]["id"]).execution_mode = "hosted"
    task = submit(client, squad).json()["delegations"][0]["task"]
    runner = enroll(client, squad)
    patch_fleet(client, squad, status="paused")
    assert claim(client, runner)["task"] is None
    worker = HostedWorker(database, config)
    assert worker.tick() == []
    patch_fleet(client, squad, status="active")
    if hosted:
        claims = worker.tick()
        assert len(claims) == 1
        asyncio.run(worker.run_claimed(*claims[0]))
        assert (
            client.get(f"/v1/tasks/{task['id']}", headers=squad["alice"]["headers"]).json()[
                "status"
            ]
            == "succeeded"
        )
    else:
        assert claim(client, runner)["task"]["id"] == task["id"]


def test_removed_member_cannot_claim_or_delegate(client, squad):
    runner, work = root(client, squad)
    child = delegate(client, squad, runner, work).json()["task"]
    reader = enroll(client, {**squad, "agent": squad["agents"][1]})
    for index in [0, 1]:
        response = client.delete(
            f"/v1/fleets/{squad['fleet']['id']}/members/{squad['agents'][index]['id']}",
            headers=squad["alice"]["headers"],
        )
        assert response.status_code == 200
    assert claim(client, reader)["task"] is None
    assert delegate(client, squad, runner, work).status_code == 422
    assert (
        client.get(f"/v1/tasks/{child['id']}", headers=squad["alice"]["headers"]).json()["status"]
        == "queued"
    )


def test_cancelled_parent_and_archived_workspace_reject_new_work(client, squad):
    runner, work = root(client, squad)
    patch_workspace(client, squad, status="archived")
    assert submit(client, squad).status_code == 409
    assert delegate(client, squad, runner, work).status_code == 409
    patch_workspace(client, squad, status="exploring")
    client.post(
        f"/v1/tasks/{work['task']['id']}/cancel", headers=squad["alice"]["headers"]
    ).raise_for_status()
    response = delegate(client, squad, runner, work)
    assert (
        response.status_code == 409 and response.json()["error"]["code"] == "CANCELLATION_REQUESTED"
    )


def test_single_hop_and_client_epoch_enforced(client, squad):
    runner, work = root(client, squad)
    assert (
        delegate(client, squad, runner, work, epoch=work["attempt"]["epoch"] + 1).status_code == 409
    )
    assert delegate(client, squad, runner, work, 0).status_code == 422
    child = delegate(client, squad, runner, work).json()["task"]
    child_runner = enroll(client, {**squad, "agent": squad["agents"][1]})
    child_work = claim(client, child_runner)
    assert child_work["task"]["id"] == child["id"]
    response = delegate(client, squad, child_runner, child_work, 2)
    assert (
        response.status_code == 422
        and response.json()["error"]["code"] == "DELEGATION_DEPTH_EXCEEDED"
    )


def test_batch_idempotency_whole_payload_full_keys_and_budget(client, squad, config):
    config.max_fleet_tasks_per_checkpoint = 2
    items = [item(squad), item(squad, 1)]
    key = "a" * 80
    first = submit(client, squad, items=items, key=key)
    assert first.status_code == 201
    again = submit(client, squad, items=items, key=key)
    assert again.status_code == 201 and again.json() == first.json()
    for changed in [[item(squad)], [item(squad, title="Changed"), item(squad, 1)], items[::-1]]:
        assert submit(client, squad, items=changed, key=key).status_code == 409
    config.max_fleet_tasks_per_checkpoint = 20
    one = submit(client, squad, key="b" * 32 + "-one").json()
    two = submit(client, squad, key="b" * 32 + "-two").json()
    assert one["delegations"][0]["task"]["id"] != two["delegations"][0]["task"]["id"]


def test_runner_idempotency_budget_and_payload(client, squad, config):
    config.max_fleet_tasks_per_checkpoint = 2
    runner, work = root(client, squad)
    first = delegate(client, squad, runner, work, key="child-operation")
    assert first.status_code == 201
    again = delegate(client, squad, runner, work, key="child-operation")
    assert again.status_code == 201 and again.json() == first.json()
    assert (
        delegate(client, squad, runner, work, key="child-operation", title="Changed").status_code
        == 409
    )
    config.max_fleet_tasks_per_checkpoint = 20
    second = delegate(client, squad, runner, work, key="different-operation")
    assert second.json()["task"]["id"] != first.json()["task"]["id"]


def test_batch_failure_rolls_back_requests_messages_and_budget(client, squad):
    response = submit(
        client,
        squad,
        items=[item(squad), item(squad, 1, target_agent_id="missing")],
        key="atomic-batch",
    )
    assert response.status_code == 404
    state = client.get(
        f"/v1/workspaces/{squad['workspace']['id']}", headers=squad["alice"]["headers"]
    ).json()
    assert state["tasks"] == state["requests"] == state["messages"] == []
    assert not any(e["kind"] == "fleet.delegation.created" for e in state["events"])
    assert submit(client, squad, key="atomic-batch").status_code == 201


def test_runner_observation_is_lease_bound_and_only_direct_children(client, squad, database):
    runner, work = root(client, squad)
    child = delegate(client, squad, runner, work).json()["task"]
    other_runner, other_work = root(client, squad, 2)
    other_child = delegate(client, squad, other_runner, other_work, 0).json()["task"]
    reader = enroll(client, {**squad, "agent": squad["agents"][1]})
    consumed = claim(client, reader)
    complete(client, reader, consumed, "Child answer")
    url = route(work) + "/delegations?epoch=1"
    response = client.get(url, headers=runner["headers"])
    assert response.status_code == 200, response.text
    observed = response.json()["delegations"]
    assert [t["id"] for t in observed] == [child["id"]]
    assert observed[0]["result"]["summary"] == "Child answer"
    assert other_child["id"] not in response.text
    assert "manifest" not in observed[0] and "approval" not in observed[0]
    assert client.get(url, headers=other_runner["headers"]).status_code == 404
    assert client.get(url, headers=squad["alice"]["headers"]).status_code == 403
    assert (
        client.get(route(work) + "/delegations?epoch=2", headers=runner["headers"]).status_code
        == 409
    )
    with database.session(write=True) as db:
        db.get(Attempt, work["attempt"]["id"]).expires_at = time.time() - 1
    assert client.get(url, headers=runner["headers"]).status_code == 409
    assert delegate(client, squad, runner, work).status_code == 409


def test_runner_revocation_and_owner_membership_loss(client, squad):
    runner, work = root(client, squad)
    delegate(client, squad, runner, work).raise_for_status()
    client.post(
        f"/v1/runners/{runner['runner']['id']}/revoke", headers=squad["alice"]["headers"]
    ).raise_for_status()
    assert (
        client.get(route(work) + "/delegations?epoch=1", headers=runner["headers"]).status_code
        == 401
    )
    # Fleet reads must also honor the owner's current membership, not only caller access.
    bob_fleet = client.post(
        "/v1/fleets",
        headers=squad["bob"]["headers"],
        json={"project_id": squad["project"]["id"], "handle": "bob-fleet", "name": "Bob"},
    ).json()
    client.delete(
        f"/v1/projects/{squad['project']['id']}/members/{squad['bob']['user']['id']}",
        headers=squad["alice"]["headers"],
    ).raise_for_status()
    assert (
        client.get(f"/v1/fleets/{bob_fleet['id']}", headers=squad["alice"]["headers"]).status_code
        == 404
    )


def test_shared_handle_namespace_both_orders_and_invitation(client, squad):
    create_fleet(client, squad, handle="reserved-handle")
    assert (
        client.post(
            "/v1/agents",
            headers=squad["alice"]["headers"],
            json={
                "project_id": squad["project"]["id"],
                "handle": "reserved-handle",
                "name": "Collision",
            },
        ).status_code
        == 409
    )
    for handle in [squad["agents"][0]["handle"], "alice"]:
        assert (
            client.post(
                "/v1/fleets",
                headers=squad["alice"]["headers"],
                json={"project_id": squad["project"]["id"], "handle": handle, "name": "Collision"},
            ).status_code
            == 409
        )
    newcomer = register(client, "newcomer")
    create_fleet(client, squad, handle="newcomer")
    invitation = client.post(
        f"/v1/projects/{squad['project']['id']}/invitations",
        headers=squad["alice"]["headers"],
        json={},
    ).json()
    assert (
        client.post(
            "/v1/invitations/accept",
            headers=newcomer["headers"],
            json={"token": invitation["token"]},
        ).status_code
        == 409
    )


def test_concurrent_single_agent_membership(client, team, database):
    fleets = [create_fleet(client, team), create_fleet(client, team)]
    responses = parallel(
        *[
            lambda fleet=fleet: client.post(
                f"/v1/fleets/{fleet['id']}/members",
                headers=team["alice"]["headers"],
                json={"agent_id": team["agent"]["id"]},
            )
            for fleet in fleets
        ]
    )
    assert sorted(r.status_code for r in responses) == [201, 422]
    with database.session() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(FleetMember)
                .where(FleetMember.agent_id == team["agent"]["id"])
            )
            == 1
        )


def test_concurrent_cross_agent_fleet_budget_and_identical_retry(client, squad, config):
    config.max_fleet_tasks_per_checkpoint = 1
    responses = parallel(
        lambda: submit(client, squad, items=[item(squad, 0)]),
        lambda: submit(client, squad, items=[item(squad, 1)]),
    )
    assert sorted(r.status_code for r in responses) == [201, 429]
    config.max_fleet_tasks_per_checkpoint = 2
    responses = parallel(
        lambda: submit(client, squad, key="same-operation"),
        lambda: submit(client, squad, key="same-operation"),
    )
    assert [r.status_code for r in responses] == [201, 201]
    assert responses[0].json() == responses[1].json()


def test_concurrent_bidirectional_delegation_and_shared_quota(client, squad, config):
    runner_a, work_a = root(client, squad, 0)
    runner_b, work_b = root(client, squad, 1)
    responses = parallel(
        lambda: delegate(client, squad, runner_a, work_a, 1),
        lambda: delegate(client, squad, runner_b, work_b, 0),
    )
    assert [r.status_code for r in responses] == [201, 201]
    config.max_fleet_tasks_per_checkpoint = 5
    responses = parallel(
        lambda: delegate(client, squad, runner_a, work_a, 2),
        lambda: delegate(client, squad, runner_b, work_b, 2),
    )
    assert sorted(r.status_code for r in responses) == [201, 429]
