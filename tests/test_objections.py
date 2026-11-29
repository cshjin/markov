"""The objection ledger: critique seats, dispositions, disputes and follow-ups."""

import asyncio

import pytest
from conftest import register
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload
from test_phase1 import _make_agent

import markov.worker as worker_module
from markov.errors import Problem
from markov.models import Agent, Message
from markov.objections import validate_ledger
from markov.schemas import Disposition, ObjectionLedger, ObjectionTarget
from markov.security import canonical_hash
from markov.worker import HostedWorker

CRITERIA = ["Name the failure cases that remain untested."]


def hosted(database, team):
    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"


def critics(client, team, *handles):
    return [
        _make_agent(client, team["project"], team["alice"]["headers"], handle) for handle in handles
    ]


def run(database, config, task_id):
    worker = HostedWorker(database, config)
    [claimed] = [item for item in worker.tick() if item[1] == task_id]
    asyncio.run(worker.run_claimed(*claimed))


def reviewed_task(client, team, database, config):
    hosted(database, team)
    challenger, gap_finder = critics(client, team, "challenger", "gap-finder")
    created = create_request(
        client,
        team,
        acceptance_criteria=CRITERIA,
        peer_agent_id=challenger["id"],
        gap_finder_agent_id=gap_finder["id"],
    )
    assert created.status_code == 201, created.text
    task = created.json()["task"]
    run(database, config, task["id"])
    detail = client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"]).json()
    return detail, challenger, gap_finder


def manifest(**overrides):
    return {
        "objection_protocol": "1.0",
        "peer": {"id": "challenger-agent", "handle": "challenger"},
        "gap_finder": {"id": "gap-agent", "handle": "gap-finder"},
        "inputs": [{"path": "proposal.md"}],
        "decisions": [{"id": "d1"}],
        "acceptance_criteria": [{"id": "ac-1", "description": "Name the gaps."}],
        **overrides,
    }


def ledger(objections=None, dispositions=None):
    return ObjectionLedger.model_validate(
        {
            "objections": objections
            if objections is not None
            else [
                {
                    "id": "obj-1",
                    "seat": "challenger",
                    "agent_id": "challenger-agent",
                    "kind": "overreach",
                    "severity": "blocker",
                    "target": {"kind": "criterion", "criterion_id": "ac-1"},
                    "rationale": "The conclusion is stronger than the data.",
                    "citations": ["proposal.md", "decision:d1"],
                },
                {
                    "id": "obj-2",
                    "seat": "gap_finder",
                    "agent_id": "gap-agent",
                    "kind": "missing_coverage",
                    "severity": "minor",
                    "target": {"kind": "input", "path": "proposal.md"},
                    "rationale": "The proposal's second section is not discussed.",
                },
            ],
            "dispositions": dispositions
            if dispositions is not None
            else [
                {"objection_id": "obj-1", "status": "rejected", "rationale": "Within scope."},
                {"objection_id": "obj-2", "status": "addressed", "passage": "Section two"},
            ],
        }
    )


def rejected(code, *args):
    with pytest.raises(Problem) as error:
        validate_ledger(*args)
    assert error.value.code == code, error.value.message
    return error.value.message


def test_objection_and_disposition_schemas_are_strict():
    for bad in (
        {"kind": "claim"},
        {"kind": "claim", "quote": "x", "path": "proposal.md"},
        {"kind": "input", "criterion_id": "ac-1"},
    ):
        with pytest.raises(ValueError):
            ObjectionTarget.model_validate(bad)
    with pytest.raises(ValueError):
        Disposition(objection_id="obj-1", status="addressed")
    with pytest.raises(ValueError):
        Disposition(objection_id="obj-1", status="rejected", rationale=" ")
    assert Disposition(objection_id="obj-1", status="open").status == "open"
    with pytest.raises(ValueError):
        ledger(
            objections=[
                {
                    "id": "obj-1",
                    "seat": "challenger",
                    "agent_id": "challenger-agent",
                    "kind": "vibes",
                    "severity": "blocker",
                    "target": {"kind": "claim", "quote": "x"},
                    "rationale": "x",
                }
            ],
            dispositions=[],
        )


def test_publication_checks_citations_targets_and_completeness():
    state = validate_ledger(manifest(), ledger(), "We add Section two of the proposal.")
    assert state == {
        "objections": 2,
        "dispositions": {"addressed": 1, "rejected": 1, "open": 0},
        "open_blockers": [],
        "rejected_blockers": ["obj-1"],
        "unlocated_passages": [],
    }
    assert validate_ledger(manifest(), ledger(), "Nothing quoted.")["unlocated_passages"] == [
        "obj-2"
    ]
    base = ledger().model_dump()
    cited = [{**base["objections"][0], "citations": ["secrets.txt"]}, base["objections"][1]]
    rejected("INVALID_CITATION", manifest(), ledger(cited, base["dispositions"]), "")
    criterion = [
        {**base["objections"][0], "target": {"kind": "criterion", "criterion_id": "ac-9"}},
        base["objections"][1],
    ]
    rejected("UNKNOWN_CRITERION", manifest(), ledger(criterion, base["dispositions"]), "")
    path = [
        base["objections"][0],
        {**base["objections"][1], "target": {"kind": "input", "path": "x"}},
    ]
    rejected("INVALID_TARGET", manifest(), ledger(path, base["dispositions"]), "")
    seat = [{**base["objections"][0], "agent_id": "someone-else"}, base["objections"][1]]
    rejected("INVALID_LEDGER", manifest(), ledger(seat, base["dispositions"]), "")
    missing = rejected(
        "INCOMPLETE_LEDGER", manifest(), ledger(dispositions=base["dispositions"][:1]), ""
    )
    assert "obj-2" in missing and "never dropped silently" in missing
    extra = [*base["dispositions"], {"objection_id": "obj-7", "status": "open"}]
    rejected("INVALID_LEDGER", manifest(), ledger(dispositions=extra), "")
    twice = [base["dispositions"][0], base["dispositions"][0], base["dispositions"][1]]
    rejected("INVALID_LEDGER", manifest(), ledger(dispositions=twice), "")
    rejected("LEDGER_REQUIRED", manifest(), None, "")
    rejected("INVALID_LEDGER", manifest(objection_protocol=None), ledger(), "")
    assert validate_ledger(manifest(objection_protocol=None), None, "") is None


def test_a_runner_cannot_attach_a_ledger_to_a_task_without_seats(client, team):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    assert work["task"]["id"] == task["id"]
    payload = result_payload(work)
    payload["result"]["ledger"] = {"objections": [], "dispositions": []}
    response = client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=payload,
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_LEDGER"
    plain = client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    )
    assert plain.status_code == 200, plain.text
    assert "ledger" not in plain.json()["result"]


def test_challenger_and_gap_finder_object_and_the_synthesis_answers_each(
    client, team, database, config
):
    detail, challenger, gap_finder = reviewed_task(client, team, database, config)
    frozen = detail["manifest"]
    assert frozen["collaboration_mode"] == "peer_review"
    assert frozen["objection_protocol"] == "1.0"
    assert [(seat["role"], seat["agent_id"]) for seat in frozen["seats"]] == [
        ("lead", team["agent"]["id"]),
        ("challenger", challenger["id"]),
        ("gap_finder", gap_finder["id"]),
    ]
    assert frozen["limits"]["max_agent_rounds"] == 4
    assert detail["status"] == "succeeded", detail["error"]
    result = detail["result"]
    assert result["trust"] == "synthetic"  # A ledger never raises trust.
    objections = result["ledger"]["objections"]
    assert [(o["id"], o["seat"], o["agent_id"], o["kind"], o["severity"]) for o in objections] == [
        ("obj-1", "challenger", challenger["id"], "unsupported_claim", "blocker"),
        ("obj-2", "challenger", challenger["id"], "overreach", "major"),
        ("obj-3", "gap_finder", gap_finder["id"], "missing_coverage", "minor"),
    ]
    assert objections[1]["target"] == {
        "kind": "criterion",
        "quote": None,
        "path": None,
        "criterion_id": "ac-1",
    }
    assert objections[2]["target"]["path"] == "proposal.md"
    assert [(d["objection_id"], d["status"]) for d in result["ledger"]["dispositions"]] == [
        ("obj-1", "addressed"),
        ("obj-2", "rejected"),
        ("obj-3", "open"),
    ]
    assert result["ledger_state"]["unlocated_passages"] == []
    assert result["ledger_state"]["dispositions"] == {"addressed": 1, "rejected": 1, "open": 1}
    calls = detail["evidence"][0]["details"]["calls"]
    assert len(calls) == 4
    # Each seat's messages are attributed to that seat.
    with database.session() as db:
        messages = list(
            db.query(Message)
            .filter(Message.task_id == detail["id"], Message.intent.like("peer_review_%"))
            .order_by(Message.created_at)
        )
    requested = [
        (m.actor_id, m.recipients[0]["id"], m.provenance["role"])
        for m in messages
        if m.intent == "peer_review_requested"
    ]
    assert requested == [
        (team["agent"]["id"], challenger["id"], "challenger"),
        (team["agent"]["id"], gap_finder["id"], "gap_finder"),
    ]
    submitted = {
        m.actor_id: (m.provenance["role"], m.provenance["objection_ids"], m.body)
        for m in messages
        if m.intent == "peer_review_submitted"
    }
    assert submitted[challenger["id"]][:2] == ("challenger", ["obj-1", "obj-2"])
    assert submitted[gap_finder["id"]][:2] == ("gap_finder", ["obj-3"])
    assert "obj-3 (minor, missing coverage) on proposal.md" in submitted[gap_finder["id"]][2]


def test_disputes_are_append_only_and_follow_ups_carry_unresolved_objections(
    client, team, database, config
):
    detail, _, _ = reviewed_task(client, team, database, config)
    task_id = detail["id"]
    route = f"/v1/tasks/{task_id}/objections"
    before = canonical_hash(detail["result"])
    disputed = client.post(
        f"{route}/obj-2/disputes",
        headers=team["bob"]["headers"],
        json={"note": "The draft does overreach on the first criterion."},
    )
    assert disputed.status_code == 201, disputed.text
    assert disputed.json()["status"] == "rejected"
    assert disputed.json()["author_id"] == team["bob"]["user"]["id"]
    assert (
        client.post(
            f"{route}/obj-2/disputes", headers=team["alice"]["headers"], json={"note": "Agreed."}
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"{route}/obj-9/disputes", headers=team["bob"]["headers"], json={"note": "x"}
        ).status_code
        == 404
    )
    carol = register(client, "carol")
    invitation = client.post(
        f"/v1/projects/{team['project']['id']}/invitations",
        headers=team["alice"]["headers"],
        json={},
    ).json()["token"]
    client.post("/v1/invitations/accept", headers=carol["headers"], json={"token": invitation})
    assert (
        client.post(
            f"{route}/obj-2/disputes", headers=carol["headers"], json={"note": "x"}
        ).status_code
        == 403
    )
    after = client.get(f"/v1/tasks/{task_id}", headers=team["bob"]["headers"]).json()
    assert canonical_hash(after["result"]) == before
    assert [(d["objection_id"], d["author_id"]) for d in after["objection_disputes"]] == [
        ("obj-2", team["bob"]["user"]["id"]),
        ("obj-2", team["alice"]["user"]["id"]),
    ]
    brief = client.get(
        f"/v1/workspaces/{team['workspace']['id']}/brief", headers=team["bob"]["headers"]
    ).json()
    assert [(o["objection_id"], o["status"], o["disputed"]) for o in brief["open_objections"]] == [
        ("obj-2", "rejected", True),
        ("obj-3", "open", False),
    ]

    follow_up = create_request(
        client, team, title="Address the open objections", source_task_id=task_id
    )
    assert follow_up.status_code == 201, follow_up.text
    carried = follow_up.json()["task"]["manifest"]["open_objections"]
    assert [(o["id"], o["disposition"]["status"]) for o in carried] == [
        ("obj-2", "rejected"),
        ("obj-3", "open"),
    ]
    assert carried[0]["disputes"] == [
        "The draft does overreach on the first criterion.",
        "Agreed.",
    ]
    assert carried[1]["source_task_id"] == task_id


def test_a_missing_disposition_fails_the_task_visibly(client, team, database, config, monkeypatch):
    real = worker_module.analyze

    async def forgetful(settings, package, **kwargs):
        reply = await real(settings, package, **kwargs)
        if (kwargs.get("collaboration") or {}).get("disposition_contract"):
            reply.extra["dispositions"] = reply.extra["dispositions"][:1]
        return reply

    monkeypatch.setattr(worker_module, "analyze", forgetful)
    detail, _, _ = reviewed_task(client, team, database, config)
    assert detail["status"] == "failed" and detail["result"] is None
    assert "obj-2, obj-3" in detail["error"] and "never dropped silently" in detail["error"]


def test_gap_finder_seats_are_validated_and_work_with_roundtables(client, team, database):
    hosted(database, team)
    challenger, gap_finder, member = critics(client, team, "critic", "gaps", "member")
    for chosen in (team["agent"]["id"], challenger["id"]):
        same = create_request(
            client, team, peer_agent_id=challenger["id"], gap_finder_agent_id=chosen
        )
        assert same.status_code == 422, same.text
    manual = _make_agent(
        client, team["project"], team["alice"]["headers"], "manual-gaps", policy="manual"
    )
    assert create_request(client, team, gap_finder_agent_id=manual["id"]).status_code == 422
    person = create_request(
        client,
        team,
        target_kind="human",
        target_id=team["alice"]["user"]["id"],
        kind="review",
        gap_finder_agent_id=gap_finder["id"],
    )
    assert person.status_code == 422
    clash = create_request(
        client, team, roundtable_agent_ids=[member["id"]], gap_finder_agent_id=member["id"]
    )
    assert clash.status_code == 422
    table = create_request(
        client, team, roundtable_agent_ids=[member["id"]], gap_finder_agent_id=gap_finder["id"]
    )
    assert table.status_code == 201, table.text
    frozen = table.json()["task"]["manifest"]
    assert frozen["collaboration_mode"] == "roundtable"
    assert [seat["role"] for seat in frozen["seats"]] == ["lead", "independent", "gap_finder"]
    assert frozen["objection_protocol"] == "1.0" and frozen["peer"] is None
    assert frozen["limits"]["max_agent_rounds"] == 4
    solo = create_request(client, team).json()["task"]["manifest"]
    assert solo["objection_protocol"] is None and solo["open_objections"] == []
    assert solo["seats"] == [
        {"role": "lead", "agent_id": team["agent"]["id"], "handle": "alice-agent"}
    ]
