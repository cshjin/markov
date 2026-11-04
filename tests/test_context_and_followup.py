import asyncio
import json

import pytest
from sqlalchemy import select
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload

from markov.models import Agent, WorkRequest
from markov.providers import ModelError, ModelReply, prompt_context
from markov.schemas import ResultPayload
from markov.tasks import context_package
from markov.worker import HostedWorker


def test_context_budget_preserves_constraints_and_declares_excerpts(client, team, database):
    from markov.models import Task

    task_id = create_request(client, team).json()["task"]["id"]
    with database.session() as db:
        task = db.get(Task, task_id)
        package = context_package(db, task, team["alice"]["user"]["id"])
    package["manifest"]["limits"]["context_max_chars"] = 3000
    package["sources"][0]["content"] = 'line with escaped characters: \\"\n' * 2000
    context = prompt_context(package, "System rules that must remain intact.", None)
    assert (
        len(json.dumps(context, ensure_ascii=False)) + len("System rules that must remain intact.")
        <= 3000
    )
    assert context["constraints"] == package["manifest"]["constraints"]
    assert context["sources"][0]["truncated"] is True
    assert context["omitted"][0]["reason"] == "partial_excerpt"
    package["manifest"]["goal"] = "mandatory goal " * 1000
    with pytest.raises(ModelError, match="mandatory context was not silently dropped"):
        prompt_context(package, "System rules", None)


def test_agent_question_human_reply_creates_frozen_followup(
    client, team, database, config, monkeypatch
):
    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"

    async def needs_judgment(*args, **kwargs):
        return ModelReply(
            ResultPayload(
                summary="The proposal needs an accountable reconciliation owner.",
                citations=["proposal.md"],
                unknowns=["Who owns reconciliation?"],
            ),
            {
                "provider": "mock",
                "model": "clarification-fixture",
                "input_tokens": 0,
                "output_tokens": 0,
                "cost_usd": 0,
            },
            "Should the agent owner handle reconciliation?",
        )

    monkeypatch.setattr("markov.worker.analyze", needs_judgment)
    first = create_request(
        client, team, acceptance_criteria=["Identify the accountable reconciliation owner."]
    ).json()["task"]
    worker = HostedWorker(database, config)
    asyncio.run(worker.run_claimed(*worker.tick()[0]))
    with database.session() as db:
        question = db.scalar(
            select(WorkRequest).where(
                WorkRequest.actor_kind == "agent", WorkRequest.task_id == first["id"]
            )
        )
        question_id = question.id
    answered = client.post(
        f"/v1/requests/{question_id}/resolve",
        headers=team["alice"]["headers"],
        json={
            "response": "Yes. The agent owner is responsible for reconciling lost attempts.",
            "continue_agent": True,
        },
    )
    assert answered.status_code == 200, answered.text
    workspace = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
    ).json()
    followup = next(task for task in workspace["tasks"] if task["id"] != first["id"])
    detail = client.get(f"/v1/tasks/{followup['id']}", headers=team["alice"]["headers"]).json()
    assert detail["manifest"]["source_task_id"] == first["id"]
    assert detail["manifest"]["acceptance_criteria"] == first["manifest"]["acceptance_criteria"]
    assert detail["manifest"]["human_responses"][0]["response"].startswith("Yes.")
    assert any(ref["source_task_id"] == first["id"] for ref in detail["manifest"]["inputs"])
    assert detail["manifest_sha256"] != first["manifest_sha256"]
    assert (
        client.post(
            f"/v1/requests/{question_id}/resolve",
            headers=team["alice"]["headers"],
            json={"response": "Repeated", "continue_agent": True},
        ).status_code
        == 409
    )


def test_human_decision_becomes_citable_shared_state(client, team):
    requested = create_request(
        client, team, target_kind="human", target_id=team["alice"]["user"]["id"], kind="decision"
    ).json()["request"]
    client.post(
        f"/v1/requests/{requested['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"response": "Keep manual reconciliation in version one."},
    )
    new_task = create_request(client, team).json()["task"]
    assert (
        new_task["manifest"]["decisions"][0]["rationale"]
        == "Keep manual reconciliation in version one."
    )
    assert new_task["manifest"]["human_responses"][0]["request_id"] == requested["id"]


@pytest.mark.parametrize("kind", ["clarification", "decision", "review"])
@pytest.mark.parametrize("continuation", ["auto", "manual", "disabled"])
def test_runner_human_request_continuation(client, team, database, kind, continuation):
    first = create_request(
        client, team, acceptance_criteria=["Explain who must reconcile a lost attempt."]
    ).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    route = f"/v1/tasks/{first['id']}/attempts/{work['attempt']['id']}"
    question_text = "Should the agent owner handle reconciliation?"
    sent = client.post(
        route + "/messages",
        headers=runner["headers"],
        json={
            "epoch": work["attempt"]["epoch"],
            "kind": kind,
            "body": question_text,
            "to": {"kind": "human", "id": team["alice"]["user"]["id"]},
        },
    )
    assert sent.status_code == 201, sent.text
    question = sent.json()["request"]
    assert question["task_id"] == first["id"]
    with database.session() as db:
        assert db.get(WorkRequest, question["id"]).task_id == first["id"]
    completed = client.post(route + "/result", headers=runner["headers"], json=result_payload(work))
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "succeeded"
    if continuation == "manual":
        client.patch(
            f"/v1/agents/{team['agent']['id']}",
            headers=team["alice"]["headers"],
            json={"policy": "manual"},
        ).raise_for_status()
    response_text = "Yes. The agent owner must reconcile lost attempts."
    answered = client.post(
        f"/v1/requests/{question['id']}/resolve",
        headers=team["alice"]["headers"],
        json={"response": response_text, "continue_agent": continuation != "disabled"},
    )
    assert answered.status_code == 200, answered.text
    state = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
    ).json()
    followups = [task for task in state["tasks"] if task["id"] != first["id"]]
    if continuation == "disabled":
        assert followups == []
        return
    assert len(followups) == 1
    detail = client.get(f"/v1/tasks/{followups[0]['id']}", headers=team["alice"]["headers"]).json()
    assert detail["agent_id"] == first["agent_id"]
    assert detail["manifest"]["acceptance_criteria"] == first["manifest"]["acceptance_criteria"]
    assert detail["checkpoint_id"] == first["checkpoint_id"]
    assert detail["status"] == ("approval_required" if continuation == "manual" else "queued")
    assert detail["manifest"]["source_task_id"] == first["id"]
    assert detail["manifest"]["human_responses"] == [
        {
            "request_id": question["id"],
            "question": question_text,
            "response": response_text,
            "kind": kind,
            "responded_by": team["alice"]["user"]["id"],
        }
    ]
    assert any(ref["source_task_id"] == first["id"] for ref in detail["manifest"]["inputs"])
    if kind == "decision":
        assert detail["manifest"]["decisions"][0]["rationale"] == response_text
