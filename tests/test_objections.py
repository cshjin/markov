"""The objection ledger: critique seats, dispositions, disputes and follow-ups."""

import asyncio

import httpx
import pytest
from conftest import register
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload
from test_phase1 import _make_agent

import markov.brief as brief_module
import markov.worker as worker_module
from markov.errors import Problem
from markov.models import Agent, Message, Task
from markov.objections import normalize_dispositions, normalize_objections, validate_ledger
from markov.schemas import Disposition, ObjectionLedger, ObjectionTarget, ResultPayload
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
        "seats": [],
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
    # Draft, two critiques, the revision and at most one repair of dispositions.
    assert frozen["limits"]["max_agent_rounds"] == 5
    assert detail["status"] == "succeeded", detail["error"]
    result = detail["result"]
    assert result["trust"] == "synthetic"  # A ledger never raises trust.
    objections = result["ledger"]["objections"]
    assert [(o["id"], o["seat"], o["agent_id"], o["kind"], o["severity"]) for o in objections] == [
        ("obj-1", "challenger", challenger["id"], "unsupported_claim", "blocker"),
        ("obj-2", "challenger", challenger["id"], "overreach", "major"),
        ("obj-3", "gap_finder", gap_finder["id"], "missing_coverage", "blocker"),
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
    state = result["ledger_state"]
    assert state["unlocated_passages"] == [] and state["open_blockers"] == ["obj-3"]
    assert state["dispositions"] == {"addressed": 1, "rejected": 1, "open": 1}
    assert [(o["role"], o["structured"], o["raised"]) for o in state["seats"]] == [
        ("challenger", True, 2),
        ("gap_finder", True, 1),
    ]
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
    assert "obj-3 (blocker, missing coverage) on proposal.md" in submitted[gap_finder["id"]][2]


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


def patch_analyze(monkeypatch, change):
    real = worker_module.analyze

    async def patched(settings, package, **kwargs):
        reply = await real(settings, package, **kwargs)
        change(reply, kwargs.get("collaboration") or {})
        return reply

    monkeypatch.setattr(worker_module, "analyze", patched)


def test_a_missing_disposition_fails_the_task_visibly(client, team, database, config, monkeypatch):
    def forgetful(reply, collaboration):
        if collaboration.get("disposition_contract"):
            reply.extra["dispositions"] = []

    patch_analyze(monkeypatch, forgetful)
    detail, _, _ = reviewed_task(client, team, database, config)
    assert detail["status"] == "failed" and detail["result"] is None
    assert detail["failure_reason"] == "incomplete_ledger"
    assert detail["artifacts"] == []
    assert "obj-1, obj-2, obj-3" in detail["error"]
    assert "never dropped silently" in detail["error"]
    assert len(detail["evidence"]) == 1
    diagnostic = detail["evidence"][0]
    assert diagnostic["kind"] == "failure_diagnostic"
    assert diagnostic["trust"] == "synthetic"
    details = diagnostic["details"]
    assert details["error_code"] == "INCOMPLETE_LEDGER"
    assert details["published"] is False
    assert details["raised_objections"] == 3
    assert details["usable_dispositions"] == 0
    assert details["missing_objection_ids"] == ["obj-1", "obj-2", "obj-3"]
    assert details["discarded_summary_preview"]
    assert details["rounds"] == 5


def test_incomplete_ledger_diagnostic_is_bounded_redacted_and_never_published(
    client, team, database, config, monkeypatch
):
    from markov.models import Event
    from markov.objections import MAX_DIAGNOSTIC_PREVIEW

    secret_early = "sk-" + "A" * 40
    secret_boundary = "sk-" + "B" * 40
    prefix = "Revised synthesis preview. " + ("x" * (MAX_DIAGNOSTIC_PREVIEW - 40))

    def broken(reply, collaboration):
        if collaboration.get("mode") == "synthesize":
            reply.result.summary = f"{prefix} {secret_boundary} tail {secret_early}"
            # Keep only obj-3; obj-1 is malformed and obj-2 is missing.
            reply.extra["dispositions"] = [
                {"objection_id": "obj-1", "status": "addressed"},
                {"objection_id": "obj-3", "status": "open", "rationale": "Needs a test."},
            ]
        if collaboration.get("mode") == "dispositions":
            reply.extra["dispositions"] = [
                {"objection_id": "obj-1", "status": "addressed"},
            ]

    patch_analyze(monkeypatch, broken)
    detail, _, _ = reviewed_task(client, team, database, config)
    assert detail["status"] == "failed" and detail["result"] is None
    assert detail["failure_reason"] == "incomplete_ledger"
    assert detail["artifacts"] == []
    assert secret_early not in detail["error"] and secret_boundary not in detail["error"]
    assert len(detail["evidence"]) == 1
    diagnostic = detail["evidence"][0]
    assert diagnostic["kind"] == "failure_diagnostic"
    assert diagnostic["trust"] == "synthetic"
    details = diagnostic["details"]
    assert details["published"] is False
    assert details["raised_objections"] == 3
    assert details["usable_dispositions"] == 1
    assert details["missing_objection_ids"] == ["obj-1", "obj-2"]
    assert details["problems"] == ["obj-1: addressed without the revised passage"]
    assert details["discarded_summary_truncated"] is True
    assert len(details["discarded_summary_preview"]) <= MAX_DIAGNOSTIC_PREVIEW
    assert details["discarded_summary_preview"].endswith("…")
    assert secret_early not in str(diagnostic) and secret_boundary not in str(diagnostic)
    with database.session() as db:
        result_messages = list(
            db.query(Message).filter(Message.task_id == detail["id"], Message.intent == "result")
        )
        failed_event = (
            db.query(Event)
            .filter(Event.kind == "task.failed", Event.refs["task_id"].as_string() == detail["id"])
            .one()
        )
    assert result_messages == []
    assert failed_event.refs["reason"] == "incomplete_ledger"
    assert failed_event.refs["evidence_id"] == diagnostic["id"]
    assert failed_event.refs["missing_objection_ids"] == ["obj-1", "obj-2"]
    assert failed_event.refs["raised_objections"] == 3


def test_one_repair_call_recovers_missing_or_malformed_dispositions(
    client, team, database, config, monkeypatch
):
    def sloppy(reply, collaboration):
        if collaboration.get("mode") == "synthesize":
            answers = reply.extra["dispositions"]
            answers[0].pop("passage")  # addressed, but without the revised passage
            answers[1]["status"] = " Rejected"  # case and spacing are forgiven
            answers.pop(2)  # obj-3 is not answered at all
            answers.append(dict(answers[1]))  # an exact duplicate is merged
            answers.append({"objection_id": "obj-9", "status": "open"})  # nobody raised it

    patch_analyze(monkeypatch, sloppy)
    detail, _, _ = reviewed_task(client, team, database, config)
    assert detail["status"] == "succeeded", detail["error"]
    ledger = detail["result"]["ledger"]
    assert sorted(d["objection_id"] for d in ledger["dispositions"]) == ["obj-1", "obj-2", "obj-3"]
    assert {d["objection_id"]: d["status"] for d in ledger["dispositions"]}["obj-2"] == "rejected"
    assert len(detail["evidence"][0]["details"]["calls"]) == 5  # one repair call
    unknowns = " ".join(detail["result"]["unknowns"])
    assert "obj-9, which no seat raised" in unknowns and "duplicate answer to obj-2" in unknowns


def test_a_seat_without_structured_objections_is_recorded_as_such(
    client, team, database, config, monkeypatch
):
    def prose_only(reply, collaboration):
        if collaboration.get("role") == "challenger":
            reply.extra.pop("objections", None)
            reply.result.summary = "BLOCKER: the conclusion overreaches the data."

    patch_analyze(monkeypatch, prose_only)
    detail, challenger, _ = reviewed_task(client, team, database, config)
    assert detail["status"] == "succeeded", detail["error"]
    seats = {o["role"]: o for o in detail["result"]["ledger_state"]["seats"]}
    assert seats["challenger"]["structured"] is False and seats["gap_finder"]["structured"]
    assert any(
        "challenger (@challenger) returned no structured objections" in item
        for item in detail["result"]["unknowns"]
    )
    with database.session() as db:
        body = next(
            m.body
            for m in db.query(Message).filter(
                Message.task_id == detail["id"], Message.actor_id == challenger["id"]
            )
        )
    assert body.endswith("No structured objections were returned.")


def test_objections_from_a_model_are_cleaned_and_counted():
    seat = {"role": "challenger", "agent": {"id": "a1", "handle": "critic"}}
    frozen = manifest()
    good = {
        "kind": "overreach",
        "severity": "major",
        "target": {"kind": "input", "path": "proposal.md"},
        "rationale": "Too strong.",
    }
    raw = [
        {**good, "citations": 5},  # not a list: no citations, noted
        {**good, "citations": "proposal.md"},  # a single string is one citation
        {**good, "citations": ["proposal.md", "secret.txt"]},
        {**good, "kind": "vibes"},
        {**good, "target": {"kind": "criterion", "criterion_id": "ac-9"}},
        {**good, "target": "proposal.md"},
        "not an object",
        *[good] * 10,
    ]
    raised, notes, outcome = normalize_objections(raw, seat, frozen, 1)
    assert [o["id"] for o in raised] == [f"obj-{i}" for i in range(1, 9)]
    assert raised[0]["citations"] == [] and raised[1]["citations"] == ["proposal.md"]
    assert raised[2]["citations"] == ["proposal.md"]
    assert outcome == {
        "role": "challenger",
        "agent_id": "a1",
        "structured": True,
        "raised": 8,
        "dropped": 3 + 1 + 5,
    }
    assert any("3 malformed objection(s)" in note for note in notes)
    assert any("1 objection(s) aimed outside" in note for note in notes)
    assert any("5 objection(s) beyond 8" in note for note in notes)
    assert any("removed from 2 objection(s)" in note for note in notes)
    missing, notes, outcome = normalize_objections(None, seat, frozen, 1)
    assert missing == [] and outcome["structured"] is False and "no structured" in notes[0]
    answers, problems, notes = normalize_dispositions(
        [
            {"objection_id": "OBJ-1 ", "status": "Open"},
            {"objection_id": "obj-2", "status": "addressed"},
            {"objection_id": "obj-3", "status": "open"},
            {"objection_id": "obj-3", "status": "rejected", "rationale": "No."},
        ],
        ["obj-1", "obj-2", "obj-3"],
    )
    assert answers == [
        {"objection_id": "obj-1", "status": "open", "passage": None, "rationale": None}
    ]
    assert problems == [
        "obj-2: addressed without the revised passage",
        "obj-3: two different answers",
    ]


def test_old_manifests_keep_the_prose_review(client, team, database, config):
    hosted(database, team)
    [challenger] = critics(client, team, "legacy-peer")
    task_id = create_request(client, team, peer_agent_id=challenger["id"]).json()["task"]["id"]
    with database.session(write=True) as db:
        task = db.get(Task, task_id)
        frozen = dict(task.manifest)
        for key in ("gap_finder", "seats", "objection_protocol", "open_objections"):
            frozen.pop(key)
        task.manifest = frozen
        task.manifest_sha256 = canonical_hash(frozen)
    run(database, config, task_id)
    detail = client.get(f"/v1/tasks/{task_id}", headers=team["bob"]["headers"]).json()
    assert detail["status"] == "succeeded", detail["error"]
    assert "ledger" not in detail["result"] and "ledger_state" not in detail["result"]
    assert detail["evidence"][0]["details"]["rounds"] == 3


def test_an_unavailable_gap_finder_blocks_claims_and_explains_why(client, team, database, config):
    hosted(database, team)
    [gap_finder] = critics(client, team, "pausable-gaps")
    task = create_request(client, team, gap_finder_agent_id=gap_finder["id"]).json()["task"]
    with database.session(write=True) as db:
        db.get(Agent, gap_finder["id"]).paused = True
    worker = HostedWorker(database, config)
    assert [item for item in worker.tick() if item[1] == task["id"]] == []
    detail = client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"]).json()
    assert detail["readiness"]["code"] == "peer_unavailable"
    with database.session(write=True) as db:
        db.get(Agent, gap_finder["id"]).paused = False
    # Critique seats run only on the hosted worker, never on a connector.
    connector = enroll(client, team)
    assert claim(client, connector)["task"] is None


def test_a_roundtable_with_a_gap_finder_runs_every_stage(client, team, database, config):
    hosted(database, team)
    gap_finder, member = critics(client, team, "table-gaps", "table-member")
    created = create_request(
        client, team, roundtable_agent_ids=[member["id"]], gap_finder_agent_id=gap_finder["id"]
    )
    task = created.json()["task"]
    limits = task["manifest"]["limits"]
    assert limits["max_agent_rounds"] == 6
    assert limits["max_runtime_seconds"] == min(6 * config.model_timeout_seconds + 30, 1800)
    run(database, config, task["id"])
    detail = client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"]).json()
    assert detail["status"] == "succeeded", detail["error"]
    assert detail["evidence"][0]["details"]["rounds"] == 5
    assert [o["seat"] for o in detail["result"]["ledger"]["objections"]] == ["gap_finder"]
    listed = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"]
    ).json()["tasks"]
    assert next(t for t in listed if t["id"] == task["id"])["collaboration"] == {
        "mode": "roundtable",
        "roles": ["lead", "independent", "gap_finder"],
    }


def test_follow_ups_carry_bounded_objections_through_plain_follow_ups(
    client, team, database, config
):
    detail, _, _ = reviewed_task(client, team, database, config)
    route = f"/v1/tasks/{detail['id']}/objections/obj-3/disputes"
    for index in range(5):
        client.post(
            route, headers=team["bob"]["headers"], json={"note": f"{index}" + "x" * 5000}
        ).raise_for_status()
    first = create_request(client, team, title="Plain follow-up", source_task_id=detail["id"])
    carried = first.json()["task"]["manifest"]["open_objections"]
    assert [o["id"] for o in carried] == ["obj-3"]
    assert carried[0]["dispute_count"] == 5 and len(carried[0]["disputes"]) == 3
    assert all(len(note) <= 1000 for note in carried[0]["disputes"])
    assert carried[0]["disputes"][0].startswith("2")  # the latest three
    run(database, config, first.json()["task"]["id"])
    second = create_request(
        client, team, title="Second hop", source_task_id=first.json()["task"]["id"]
    )
    assert [o["id"] for o in second.json()["task"]["manifest"]["open_objections"]] == ["obj-3"]


def test_newer_plain_results_do_not_hide_open_objections_in_the_brief(
    client, team, database, config, monkeypatch
):
    reviewed_task(client, team, database, config)
    plain = create_request(client, team, title="Plain").json()["task"]
    run(database, config, plain["id"])
    monkeypatch.setattr(brief_module, "MAX_REVIEWS", 1)
    brief = client.get(
        f"/v1/workspaces/{team['workspace']['id']}/brief", headers=team["bob"]["headers"]
    ).json()
    assert [o["objection_id"] for o in brief["open_objections"]] == ["obj-3"]


def test_ledger_text_is_redacted_like_the_summary(client, team, database, config, monkeypatch):
    secret = "sk-" + "A" * 40

    def leak(reply, collaboration):
        if not collaboration:
            reply.result.summary = f"Use key {secret} for the scheduler.\n\nMore text."
        if collaboration.get("role") == "challenger":
            reply.result.summary += f" The draft exposes {secret}."
            reply.extra["objections"][0]["rationale"] = f"Key {secret} is in the draft."

    patch_analyze(monkeypatch, leak)
    detail, _, _ = reviewed_task(client, team, database, config)
    assert detail["status"] == "succeeded", detail["error"]
    assert secret not in str(detail["result"])
    # The seats' exchange is posted to the discussion, which is redacted too.
    with database.session() as db:
        bodies = [m.body for m in db.query(Message).filter(Message.task_id == detail["id"])]
    assert len(bodies) >= 3 and secret not in " ".join(bodies)


def test_results_without_a_ledger_keep_their_wire_shape_and_hash():
    result = ResultPayload(summary="s", citations=["a"], unknowns=[], evidence={"x": 1})
    legacy = {"summary": "s", "citations": ["a"], "unknowns": [], "evidence": {"x": 1}}
    assert result.published() == legacy
    assert canonical_hash(result.published()) == canonical_hash(legacy)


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
    assert frozen["limits"]["max_agent_rounds"] == 6
    solo = create_request(client, team).json()["task"]["manifest"]
    assert solo["objection_protocol"] is None and solo["open_objections"] == []
    assert solo["seats"] == [
        {"role": "lead", "agent_id": team["agent"]["id"], "handle": "alice-agent"}
    ]


def test_a_repair_that_repeats_every_answer_adds_no_false_notes(
    client, team, database, config, monkeypatch
):
    def repeats(reply, collaboration):
        if collaboration.get("mode") == "synthesize":
            reply.extra["dispositions"].pop(2)  # obj-3 needs the repair call
        if collaboration.get("mode") == "dispositions":
            # A real model often answers every objection again, not only the missing one.
            reply.extra["dispositions"] = [
                {"objection_id": "obj-1", "status": "open", "rationale": "Changed its mind."},
                {"objection_id": "obj-2", "status": "rejected", "rationale": "Out of scope."},
                {"objection_id": "obj-3", "status": "open", "rationale": "Needs a person."},
            ]

    patch_analyze(monkeypatch, repeats)
    detail, _, _ = reviewed_task(client, team, database, config)
    assert detail["status"] == "succeeded", detail["error"]
    statuses = {d["objection_id"]: d["status"] for d in detail["result"]["ledger"]["dispositions"]}
    # Only the missing answer is taken from the repair; the synthesis keeps its own.
    assert statuses == {"obj-1": "addressed", "obj-2": "rejected", "obj-3": "open"}
    unknowns = " ".join(detail["result"]["unknowns"])
    assert "no seat raised" not in unknowns and "duplicate" not in unknowns


def model_answers(monkeypatch, *contents):
    from test_provider_errors import intercept_provider

    queue = list(contents)

    def handler(request):
        content = queue.pop(0)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
        )

    intercept_provider(monkeypatch, handler)


def model_package():
    return {
        "manifest": {
            "goal": "Review the shared proposal",
            "workspace": {"id": "w1", "title": "Test", "goal": "Review"},
            "checkpoint": {
                "id": "c1",
                "sequence": 1,
                "title": "C1",
                "summary": "Proposal",
                "sha256": "hash",
            },
            "decisions": [],
            "constraints": ["shared_only"],
            "output_contract": [],
            "agent": {"id": "a1", "name": "Agent", "handle": "agent", "instructions": ""},
            "limits": {"context_max_chars": 10000, "max_output_tokens": 1000},
        },
        "sources": [],
        "omitted": [],
    }


def test_real_model_answers_keep_their_objections_and_dispositions(monkeypatch):
    from markov.config import Settings
    from markov.providers import analyze

    settings = Settings(
        _env_file=None,
        model_provider="openai",
        model_api_key="",
        model_base_url="http://upstream.invalid/v1",
        model_name="fixture-model",
    )
    model_answers(
        monkeypatch,
        # A repair answer has no summary: it answers only the missing dispositions.
        '{"dispositions": [{"objection_id": "obj-3", "status": "open", "rationale": "Why."}]}',
        # A critique in a fence after a preamble.
        'Here is my review.\n```json\n{"summary": "Weak.", "objections": [{"kind": "gap"}]}\n```',
        "Plain prose with an unclosed { brace.",
    )
    repair = asyncio.run(analyze(settings, model_package(), collaboration={"mode": "dispositions"}))
    assert repair.extra["dispositions"][0]["objection_id"] == "obj-3"
    critique = asyncio.run(analyze(settings, model_package(), collaboration={"role": "challenger"}))
    assert critique.result.summary == "Weak." and critique.extra["objections"] == [{"kind": "gap"}]
    prose = asyncio.run(analyze(settings, model_package(), collaboration={"role": "challenger"}))
    assert prose.extra == {} and prose.result.summary.startswith("Plain prose")


def test_a_follow_up_with_its_own_round_passes_on_only_its_own_objections(
    client, team, database, config
):
    detail, challenger, gap_finder = reviewed_task(client, team, database, config)
    follow_up = create_request(
        client,
        team,
        title="Address obj-3",
        source_task_id=detail["id"],
        acceptance_criteria=CRITERIA,
        peer_agent_id=challenger["id"],
        gap_finder_agent_id=gap_finder["id"],
    ).json()["task"]
    assert [o["source_task_id"] for o in follow_up["manifest"]["open_objections"]] == [detail["id"]]
    run(database, config, follow_up["id"])
    second = create_request(client, team, title="Next", source_task_id=follow_up["id"]).json()
    carried = second["task"]["manifest"]["open_objections"]
    # The follow-up's seats saw the inherited objection; only its own ledger counts now.
    assert carried and {o["source_task_id"] for o in carried} == {follow_up["id"]}


def test_people_outside_the_exploration_cannot_dispute(client, team, database, config):
    detail, _, _ = reviewed_task(client, team, database, config)
    dave = register(client, "dave")
    response = client.post(
        f"/v1/tasks/{detail['id']}/objections/obj-3/disputes",
        headers=dave["headers"],
        json={"note": "From outside."},
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] != "OBJECTION_NOT_FOUND"


def test_open_objections_are_bounded_in_the_summary_input(
    client, team, database, config, monkeypatch
):
    import markov.api.brief as brief_api

    detail, _, _ = reviewed_task(client, team, database, config)
    many = [
        {
            "task_id": detail["id"],
            "objection_id": f"obj-{index}",
            "severity": "blocker",
            "kind": "unsupported_claim",
            "target": "q" * 1000,
            "status": "open",
            "disputed": False,
        }
        for index in range(50)
    ]
    original = brief_module._open_objections
    monkeypatch.setattr(
        brief_module, "_open_objections", lambda db, workspace_id: original(db, workspace_id) + many
    )
    seen = []

    async def record(settings, material):
        seen.append(material)
        return {"summary": "Fine."}

    monkeypatch.setattr(brief_api, "summarize_brief", record)
    monkeypatch.setattr(config, "context_max_chars", 12000)
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/brief/summary",
        headers=team["bob"]["headers"],
        json={},
    )
    assert response.status_code == 200, response.text
    [material] = seen
    assert material["omitted"].get("open_objections", 0) > 0
    assert all(len(item["target"]) <= 200 for item in material["open_objections"])


def test_seat_outcomes_are_unique_and_model_labels_are_normalized():
    seat = {"role": "challenger", "agent": {"id": "a1", "handle": "critic"}}
    raw = [
        {
            "kind": "Unsupported claim",
            "severity": " Blocker",
            "target": {"kind": "Claim", "quote": "  " + "z" * 1500, "note": "extra key"},
            "rationale": "Too strong.",
            "citations": ["proposal.md", "elsewhere.md"],
        },
        {
            "kind": "missing-coverage",
            "severity": "major",
            "target": {"kind": "criterion", "criterion_id": "AC-1"},
            "rationale": "Untested.",
        },
    ]
    accepted, notes, outcome = normalize_objections(raw, seat, manifest(), 1)
    assert [(o["kind"], o["severity"]) for o in accepted] == [
        ("unsupported_claim", "blocker"),
        ("missing_coverage", "major"),
    ]
    assert len(accepted[0]["target"]["quote"]) == 1000
    assert accepted[1]["target"]["criterion_id"] == "ac-1"
    assert outcome["dropped"] == 0
    assert len(notes) == 1 and "removed from 1 objection(s)" in notes[0]
    # A ledger names each seat once.
    outcome = {"role": "challenger", "agent_id": "challenger-agent", "structured": True}
    twice = ObjectionLedger.model_validate(
        {
            **ledger().model_dump(),
            "seats": [
                {**outcome, "raised": 1, "dropped": 0},
                {**outcome, "raised": 0, "dropped": 0},
            ],
        }
    )
    rejected("INVALID_LEDGER", manifest(), twice, "Section two")


def test_manifests_frozen_before_the_collaboration_mode_keep_their_pattern():
    from markov.views import collaboration_view

    assert collaboration_view({"peer": {"id": "p"}}) == {
        "mode": "peer_review",
        "roles": ["lead", "challenger"],
    }
    assert collaboration_view({"roundtable": [{"id": "r"}]})["mode"] == "roundtable"
    assert collaboration_view({}) == {"mode": "solo", "roles": ["lead"]}


def test_dispute_idempotency_replay_conflict_scoping_and_client(
    client, team, database, config, http_server
):
    from markov.client import ClientError, MarkovClient

    detail, _, _ = reviewed_task(client, team, database, config)
    task_id = detail["id"]
    route = f"/v1/tasks/{task_id}/objections"
    key = "dispute-retry-key-001"
    bob_headers = {**team["bob"]["headers"], "Idempotency-Key": key}
    first = client.post(f"{route}/obj-2/disputes", headers=bob_headers, json={"note": "Disagree."})
    assert first.status_code == 201, first.text
    replay = client.post(f"{route}/obj-2/disputes", headers=bob_headers, json={"note": "Disagree."})
    assert replay.status_code == 201, replay.text
    assert replay.json() == first.json()

    # Same key + different note returns 409 IDEMPOTENCY_CONFLICT.
    diff_note = client.post(
        f"{route}/obj-2/disputes", headers=bob_headers, json={"note": "Changed my note."}
    )
    assert diff_note.status_code == 409
    assert diff_note.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # Same key + different objection on the SAME task returns 409 IDEMPOTENCY_CONFLICT.
    diff_obj = client.post(
        f"{route}/obj-3/disputes", headers=bob_headers, json={"note": "Disagree."}
    )
    assert diff_obj.status_code == 409
    assert diff_obj.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # Idempotency is scoped to (actor, task): reusing the key on a DIFFERENT task succeeds.
    other_created = create_request(
        client,
        team,
        title="Second reviewed task",
        acceptance_criteria=CRITERIA,
        peer_agent_id=detail["manifest"]["peer"]["id"],
        gap_finder_agent_id=detail["manifest"]["gap_finder"]["id"],
    )
    assert other_created.status_code == 201, other_created.text
    other_id = other_created.json()["task"]["id"]
    run(database, config, other_id)
    other_dispute = client.post(
        f"/v1/tasks/{other_id}/objections/obj-2/disputes",
        headers=bob_headers,
        json={"note": "Disagree on second task."},
    )
    assert other_dispute.status_code == 201, other_dispute.text
    assert other_dispute.json()["id"] != first.json()["id"]

    # A different person may use the same key independently.
    alice = client.post(
        f"{route}/obj-2/disputes",
        headers={**team["alice"]["headers"], "Idempotency-Key": key},
        json={"note": "Alice disagrees too."},
    )
    assert alice.status_code == 201, alice.text
    assert alice.json()["id"] != first.json()["id"]

    # Invalid keys are rejected; missing keys remain backwards-compatible.
    for bad in ("short", "        "):
        invalid = client.post(
            f"{route}/obj-2/disputes",
            headers={**team["bob"]["headers"], "Idempotency-Key": bad},
            json={"note": "x"},
        )
        assert invalid.status_code == 422
        assert invalid.json()["error"]["code"] == "INVALID_IDEMPOTENCY_KEY"
    no_key = client.post(
        f"{route}/obj-2/disputes", headers=team["bob"]["headers"], json={"note": "No key."}
    )
    assert no_key.status_code == 201

    # MarkovClient sends an Idempotency-Key and retains it when a caller retries with the key.
    with MarkovClient(http_server, team["bob"]["token"]) as mc:
        retry_key = "client-dispute-retry-001"
        one = mc.dispute_objection(task_id, "obj-1", "Client disagreement.", key=retry_key)
        two = mc.dispute_objection(task_id, "obj-1", "Client disagreement.", key=retry_key)
        assert one == two
        with pytest.raises(ClientError) as err:
            mc.dispute_objection(task_id, "obj-1", "Different client note.", key=retry_key)
        assert err.value.status == 409 and err.value.code == "IDEMPOTENCY_CONFLICT"
        auto_one = mc.dispute_objection(task_id, "obj-3", "Fresh automatic key 1.")
        auto_two = mc.dispute_objection(task_id, "obj-3", "Fresh automatic key 2.")
        assert auto_one["id"] != auto_two["id"]

    # Exactly the non-replayed disputes were recorded (first, alice, no_key, one, auto_one, auto_two).
    after = client.get(f"/v1/tasks/{task_id}", headers=team["bob"]["headers"]).json()
    assert len(after["objection_disputes"]) == 6


def test_carried_open_objections_record_omissions_without_false_drift(
    client, team, database, config, monkeypatch
):
    import markov.drift as drift_module
    import markov.objections as objections_module

    detail, _, _ = reviewed_task(client, team, database, config)
    task_id = detail["id"]
    for oid in ("obj-1", "obj-2"):
        client.post(
            f"/v1/tasks/{task_id}/objections/{oid}/disputes",
            headers=team["bob"]["headers"],
            json={"note": f"Disputing {oid} before follow-up."},
        ).raise_for_status()
    # All 3 objections are now unresolved; cap carrying at 1 so 2 are omitted.
    monkeypatch.setattr(objections_module, "MAX_CARRIED", 1)
    monkeypatch.setattr(drift_module, "MAX_CARRIED", 1)
    first = create_request(client, team, title="Truncated carry", source_task_id=task_id).json()[
        "task"
    ]
    assert [o["id"] for o in first["manifest"]["open_objections"]] == ["obj-1"]
    assert first["manifest"]["open_objections_omitted"] == 2
    # Pre-existing disputes on omitted objections must NOT trigger false drift.
    assert first["input_drift"]["items"] == [] and first["input_drift"]["material"] is False
    run(database, config, first["id"])
    # A plain follow-up passes on both the carried objection and the omission count.
    second = create_request(client, team, title="Second hop", source_task_id=first["id"]).json()[
        "task"
    ]
    assert [o["id"] for o in second["manifest"]["open_objections"]] == ["obj-1"]
    assert second["manifest"]["open_objections_omitted"] == 2
    # A new dispute on an omitted objection AFTER freezing DOES trigger material drift on `first`.
    client.post(
        f"/v1/tasks/{task_id}/objections/obj-2/disputes",
        headers=team["alice"]["headers"],
        json={"note": "Later disagreement on obj-2."},
    ).raise_for_status()
    drifted = client.get(f"/v1/tasks/{first['id']}", headers=team["bob"]["headers"]).json()
    assert drifted["input_drift"]["material"] is True
    assert drifted["input_drift"]["counts"] == {"objection_disputed": 1}
    assert drifted["input_drift"]["items"][0]["objection_id"] == "obj-2"


def test_incomplete_ledger_handles_malformed_metadata_and_stays_off_evidence_tab(
    client, team, database, config, monkeypatch
):
    from markov.objections import MAX_DIAGNOSTIC_MODEL_CHARS

    # Attach a project skill so hosted metadata includes skills_included for SkillReceipt.
    skill = client.post(
        f"/v1/projects/{team['project']['id']}/skills",
        headers=team["alice"]["headers"],
        json={
            "handle": "units-diag",
            "title": "Units for diagnostics",
            "content": "# Units\nReport seconds.",
        },
    )
    assert skill.status_code == 201, skill.text
    skill_id = skill.json()["id"]
    hosted(database, team)
    challenger, gap_finder = critics(client, team, "diag-challenger", "diag-gaps")

    # Case 1: 100k-char model string is bounded to MAX_DIAGNOSTIC_MODEL_CHARS.
    def huge_model(reply, collaboration):
        if collaboration.get("disposition_contract"):
            reply.extra["dispositions"] = []
        if collaboration.get("mode") == "synthesize":
            reply.metadata["model"] = "m" * 100_000

    patch_analyze(monkeypatch, huge_model)
    created1 = create_request(
        client,
        team,
        title="Huge model metadata failure",
        acceptance_criteria=CRITERIA,
        peer_agent_id=challenger["id"],
        gap_finder_agent_id=gap_finder["id"],
        skill_ids=[skill_id],
    )
    assert created1.status_code == 201, created1.text
    task1_id = created1.json()["task"]["id"]
    run(database, config, task1_id)
    detail1 = client.get(f"/v1/tasks/{task1_id}", headers=team["bob"]["headers"]).json()
    assert detail1["status"] == "failed" and detail1["result"] is None
    assert len(detail1["evidence"]) == 1
    details1 = detail1["evidence"][0]["details"]
    assert len(details1["model"]) == MAX_DIAGNOSTIC_MODEL_CHARS
    assert any(item.get("handle") == "units-diag" for item in details1.get("skills_included", []))

    # Workspace Evidence tab excludes failure_diagnostic; exploration export keeps it.
    ws_view = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"]
    ).json()
    assert all(item["kind"] != "failure_diagnostic" for item in ws_view["evidence"])
    exported = client.get(
        f"/v1/workspaces/{team['workspace']['id']}/export", headers=team["bob"]["headers"]
    ).json()
    assert any(
        item["task_id"] == task1_id and item["kind"] == "failure_diagnostic"
        for item in exported["evidence"]
    )

    # Case 2: dict-valued model + NaN/Inf floats still fail cleanly with valid diagnostic JSON.
    def nonfinite_metadata(reply, collaboration):
        if collaboration.get("disposition_contract"):
            reply.extra["dispositions"] = []
        reply.metadata["model"] = {"nested": "bad"}
        reply.metadata["provider"] = ["not-a-string"]
        reply.metadata["cost_usd"] = float("nan")
        reply.metadata["duration_seconds"] = float("inf")
        reply.metadata["input_tokens"] = -5

    patch_analyze(monkeypatch, nonfinite_metadata)
    created2 = create_request(
        client,
        team,
        title="Nonfinite metadata failure",
        acceptance_criteria=CRITERIA,
        peer_agent_id=challenger["id"],
        gap_finder_agent_id=gap_finder["id"],
    )
    assert created2.status_code == 201, created2.text
    task2_id = created2.json()["task"]["id"]
    run(database, config, task2_id)
    detail2 = client.get(f"/v1/tasks/{task2_id}", headers=team["bob"]["headers"]).json()
    assert detail2["status"] == "failed" and detail2["result"] is None
    assert detail2["attempts"][0]["status"] == "failed"
    assert len(detail2["evidence"]) == 1
    details2 = detail2["evidence"][0]["details"]
    assert details2["model"] is None
    assert details2["provider"] is None
    assert details2["cost_usd"] is None
    assert details2["duration_seconds"] is None
    assert details2["input_tokens"] is None
    assert details2["published"] is False


def test_incomplete_ledger_redacts_pem_bodies_auth_headers_and_unknown_status(
    client, team, database, config, monkeypatch
):
    pem_block = (
        "-----BEGIN PRIVATE KEY-----\n"
        "PLACEHOLDER_BODY_LINE\n"
        "SECOND_KEY_BODY_LINE\n"
        "-----END PRIVATE KEY-----"
    )
    aws_key = "AKIAIOSFODNN7EXAMPLE"

    def leaky(reply, collaboration):
        if collaboration.get("mode") == "synthesize":
            reply.result.summary = (
                f"Intro {pem_block}\n"
                "Authorization: Bearer supersecretvalue12345\n"
                "Authorization: Token tok_secret_123456\n"
                "Authorization: ApiKey key_secret_789012\n"
                "api_key=my_secret_api_key_value\n"
                "\x1b[31mSafe trailing note.\x00"
            )
            reply.extra["dispositions"] = [
                {"objection_id": "obj-1", "status": aws_key},
                {"objection_id": "obj-2", "status": "Authorization: Token tok_secret_123456"},
                {"objection_id": "obj-3", "status": "Authorization: ApiKey key_secret_789012"},
            ]
        if collaboration.get("mode") == "dispositions":
            reply.extra["dispositions"] = []

    patch_analyze(monkeypatch, leaky)
    detail, _, _ = reviewed_task(client, team, database, config)
    assert detail["status"] == "failed" and detail["result"] is None
    blob = detail["error"] + " " + str(detail["evidence"])
    for forbidden in (
        "PLACEHOLDER_BODY_LINE",
        "SECOND_KEY_BODY_LINE",
        "supersecretvalue12345",
        "tok_secret_123456",
        "key_secret_789012",
        "my_secret_api_key_value",
        aws_key,
        aws_key.lower(),
        "\x00",
        "\x1b",
    ):
        assert forbidden not in blob
    preview = detail["evidence"][0]["details"]["discarded_summary_preview"]
    assert "Safe trailing note." in preview
    assert "[REDACTED CREDENTIAL]" in preview
    assert "[REDACTED]" in preview


def test_repair_preserves_initial_problems_and_ignores_already_answered_objections(
    client, team, database, config, monkeypatch
):
    phase = {"step": 1}

    def scripted(reply, collaboration):
        if phase["step"] == 1:
            # Case 1: Empty repair (with a mangled repeat of already-answered obj-3) keeps
            # obj-1's original problem and never blames obj-3.
            if collaboration.get("mode") == "synthesize":
                reply.extra["dispositions"] = [
                    {"objection_id": "obj-1", "status": "addressed"},  # missing passage
                    {"objection_id": "obj-3", "status": "open", "rationale": "Needs test."},
                ]
            if collaboration.get("mode") == "dispositions":
                reply.extra["dispositions"] = [
                    {"objection_id": "obj-3", "status": "addressed"},  # mangled already-answered
                ]
        else:
            # Case 2: Repair mangles already-answered obj-1 while validly answering missing obj-3.
            if collaboration.get("mode") == "synthesize":
                reply.extra["dispositions"].pop(2)  # only obj-3 missing
            if collaboration.get("mode") == "dispositions":
                reply.extra["dispositions"] = [
                    {"objection_id": "obj-1", "status": "addressed"},  # mangled repeat, ignored
                    {"objection_id": "obj-3", "status": "open", "rationale": "Needs human check."},
                ]

    patch_analyze(monkeypatch, scripted)
    detail1, challenger, gap_finder = reviewed_task(client, team, database, config)
    assert detail1["status"] == "failed" and detail1["result"] is None
    details1 = detail1["evidence"][0]["details"]
    assert details1["missing_objection_ids"] == ["obj-1", "obj-2"]
    assert details1["problems"] == ["obj-1: addressed without the revised passage"]
    assert "obj-3" not in " ".join(details1["problems"])

    phase["step"] = 2
    created2 = create_request(
        client,
        team,
        title="Repair ignores mangled repeat",
        acceptance_criteria=CRITERIA,
        peer_agent_id=challenger["id"],
        gap_finder_agent_id=gap_finder["id"],
    )
    assert created2.status_code == 201, created2.text
    task2_id = created2.json()["task"]["id"]
    run(database, config, task2_id)
    detail2 = client.get(f"/v1/tasks/{task2_id}", headers=team["bob"]["headers"]).json()
    assert detail2["status"] == "succeeded", detail2["error"]
    statuses = {d["objection_id"]: d["status"] for d in detail2["result"]["ledger"]["dispositions"]}
    assert statuses == {"obj-1": "addressed", "obj-2": "rejected", "obj-3": "open"}
    assert "no seat raised" not in " ".join(detail2["result"]["unknowns"])


def test_repair_model_error_preserves_incomplete_ledger_diagnostic(
    client, team, database, config, monkeypatch
):
    from markov.providers import ModelError

    real = worker_module.analyze

    async def failing_repair(settings, package, **kwargs):
        collaboration = kwargs.get("collaboration") or {}
        if collaboration.get("mode") == "dispositions":
            raise ModelError("timed out")
        reply = await real(settings, package, **kwargs)
        if collaboration.get("mode") == "synthesize":
            reply.result.summary = "Initial synthesis preview before repair timeout."
            reply.extra["dispositions"] = [
                {"objection_id": "obj-1", "status": "addressed"},  # missing passage
                {"objection_id": "obj-3", "status": "open", "rationale": "Needs verification."},
            ]
        return reply

    monkeypatch.setattr(worker_module, "analyze", failing_repair)
    detail, _, _ = reviewed_task(client, team, database, config)
    assert detail["status"] == "failed" and detail["result"] is None
    assert detail["failure_reason"] == "incomplete_ledger"
    assert "obj-1, obj-2" in detail["error"]
    assert "repair call failed: timed out" in detail["error"]
    assert len(detail["evidence"]) == 1
    diagnostic = detail["evidence"][0]
    assert diagnostic["kind"] == "failure_diagnostic"
    details = diagnostic["details"]
    assert details["published"] is False
    assert details["raised_objections"] == 3
    assert details["usable_dispositions"] == 1
    assert details["missing_objection_ids"] == ["obj-1", "obj-2"]
    assert details["problems"] == [
        "obj-1: addressed without the revised passage",
        "repair call failed: timed out",
    ]
    assert (
        "Initial synthesis preview before repair timeout." in details["discarded_summary_preview"]
    )
