"""The exploration brief: deterministic catch-up, the last-viewed marker and cited summaries."""

import json
import uuid

import pytest
from conftest import register
from sqlalchemy import func, select, update
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload

import markov.api.brief as brief_api
import markov.brief as brief_module
from markov.models import Base, ExplorationView
from markov.providers import ModelError


def get_brief(client, headers, workspace_id, since=None):
    query = f"?since={since}" if since is not None else ""
    return client.get(f"/v1/workspaces/{workspace_id}/brief{query}", headers=headers)


def brief(client, team, who="alice", since=None):
    response = get_brief(client, team[who]["headers"], team["workspace"]["id"], since)
    assert response.status_code == 200, response.text
    return response.json()


def publish(client, headers, workspace_id, title, files):
    draft = client.post(
        f"/v1/workspaces/{workspace_id}/checkpoint-drafts",
        headers=headers,
        json={"title": title, "summary": f"{title}. Nothing was run.", "files": files},
    ).json()["draft"]
    response = client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=headers,
        json={"manifest_sha256": draft["manifest_sha256"]},
    )
    assert response.status_code == 200, response.text
    return response.json()


def decide(client, team, title, checkpoint_id, who="alice", **extra):
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/decisions",
        headers=team[who]["headers"],
        json={
            "title": title,
            "rationale": f"Because {title.lower()}.",
            "checkpoint_id": checkpoint_id,
            **extra,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def say(client, team, body, who="bob"):
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/messages",
        headers={**team[who]["headers"], "Idempotency-Key": str(uuid.uuid4())},
        json={"body": body},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_brief_says_what_is_settled_what_is_open_and_who_owes_it(client, team):
    alice_id, bob_id = team["alice"]["user"]["id"], team["bob"]["user"]["id"]
    first = team["checkpoint"]
    accepted = decide(
        client, team, "Accept the initial proposal", first["id"], accepts_checkpoint=True
    )
    finished = create_request(client, team, title="Check the lease rules").json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    assert work["task"]["id"] == finished["id"]
    done = client.post(
        f"/v1/tasks/{finished['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    )
    assert done.status_code == 200, done.text
    queued = create_request(client, team, title="List untested failure cases").json()["task"]
    question = create_request(
        client,
        team,
        title="Pick the lease length",
        target_kind="human",
        target_id=alice_id,
        kind="decision",
    ).json()["request"]
    second = publish(
        client,
        team["alice"]["headers"],
        team["workspace"]["id"],
        "Revised proposal",
        [
            {"path": "proposal.md", "content": "# Proposal\nLeases last 30 seconds."},
            {"path": "plan.md", "content": "Test lease expiry first."},
        ],
    )
    replaced = decide(client, team, "Use 60 second leases", second["id"], who="bob")
    current = decide(
        client, team, "Use 30 second leases", second["id"], who="bob", supersedes_id=replaced["id"]
    )

    data = brief(client, team)
    assert data["schema_version"] == "1.0" and data["cursor"] > 0
    assert data["exploration"]["title"] == "Scheduler redesign"
    checkpoints = data["checkpoints"]
    assert checkpoints["count"] == 2
    assert checkpoints["current"]["id"] == second["id"]
    assert checkpoints["accepted"]["id"] == first["id"]
    assert checkpoints["difference"] == {
        "from": {"checkpoint_id": first["id"], "sequence": 1},
        "to": {"checkpoint_id": second["id"], "sequence": 2},
        "later_checkpoints": 1,
        "added": ["plan.md"],
        "changed": ["proposal.md"],
        "not_in_current": [],
        "counts": {"added": 1, "changed": 1, "not_in_current": 0, "unchanged": 0},
    }
    decisions = data["decisions"]
    assert [d["id"] for d in decisions["in_effect"]] == [current["id"], accepted["id"]]
    assert [d["id"] for d in decisions["superseded"]] == [replaced["id"]]
    assert decisions["superseded"][0]["superseded_by"] == current["id"]
    assert decisions["in_effect"][0]["checkpoint_sequence"] == 2

    groups = {group["addressee"]["id"]: group for group in data["open_requests"]}
    assert set(groups) == {alice_id, team["agent"]["id"]}
    human = groups[alice_id]
    assert human["addressee"]["kind"] == "human"
    assert [item["request_id"] for item in human["requests"]] == [question["id"]]
    assert human["requests"][0]["readiness"]["code"] == "awaiting_answer"
    agent = groups[team["agent"]["id"]]["requests"]
    assert [item["task_id"] for item in agent] == [queued["id"]]
    assert agent[0]["status"] == "queued" and agent[0]["readiness"]["code"]
    assert agent[0]["requester_id"] == bob_id

    [review] = data["awaiting_review"]
    assert review["task_id"] == finished["id"]
    assert review["reviewer_ids"] == sorted({alice_id, bob_id})
    assert review["material_drift"] is True
    drifted = {item["task_id"]: item for item in data["input_drift"]}
    assert set(drifted) == {finished["id"], queued["id"]}
    assert "proposal.md" not in drifted[queued["id"]]["summary"]  # counts, never paths
    assert drifted[queued["id"]]["counts"]["input_changed"] == 1

    kinds = [event["kind"] for event in data["recent_activity"]]
    assert kinds[0] == "decision.recorded" and "checkpoint.published" in kinds
    assert data["since"] is None and data["last_viewed"] is None
    assert {p["id"] for p in data["principals"]} >= {alice_id, bob_id, team["agent"]["id"]}
    # Every reader gets the same records; readiness is phrased for the reader's access.
    assert brief(client, team, "bob")["decisions"] == decisions


def test_the_last_viewed_marker_is_personal_and_only_moves_forward(client, team, database):
    workspace = team["workspace"]["id"]
    first = brief(client, team, since="last_viewed")
    assert first["last_viewed"] is None
    assert first["since"]["marker"] is None and first["since"]["after"] == 0
    # Alice's own actions are not news to her.
    assert all(
        event["actor_id"] != team["alice"]["user"]["id"] for event in first["since"]["events"]
    )
    seen = client.post(
        f"/v1/workspaces/{workspace}/viewed",
        headers=team["alice"]["headers"],
        json={"cursor": first["cursor"]},
    )
    assert seen.status_code == 200, seen.text
    assert seen.json()["seq"] == first["cursor"]

    say(client, team, "Alice wrote this herself.", who="alice")
    message = say(client, team, "The 30 second lease looks too short.")
    decision = decide(client, team, "Keep 30 second leases", team["checkpoint"]["id"], who="bob")
    later = brief(client, team, since="last_viewed")
    since = later["since"]
    assert since["after"] == first["cursor"] and since["reset"] is False
    assert since["marker"]["seq"] == first["cursor"]
    assert since["counts"] == {"message.created": 1, "decision.recorded": 1}
    assert since["total"] == 2 and since["truncated"] is False
    assert [event["kind"] for event in since["events"]] == ["decision.recorded", "message.created"]
    # Only records the brief lists are marked; the discussion itself is not listed.
    assert decision["id"] in since["changed_ids"] and message["id"] not in since["changed_ids"]
    assert later["last_viewed"]["seq"] == first["cursor"]
    explicit = brief(client, team, since=str(first["cursor"]))["since"]
    assert explicit["after"] == first["cursor"] and explicit["marker"] is None
    assert explicit["events"] == since["events"]

    backwards = client.post(
        f"/v1/workspaces/{workspace}/viewed",
        headers=team["alice"]["headers"],
        json={"cursor": 0},
    ).json()
    assert backwards["seq"] == first["cursor"]
    ahead = client.post(
        f"/v1/workspaces/{workspace}/viewed",
        headers=team["alice"]["headers"],
        json={"cursor": 10**12},
    ).json()
    assert ahead["seq"] == ahead["cursor"] == later["cursor"]
    # Bob's marker is his own.
    assert brief(client, team, "bob")["last_viewed"] is None

    # A restored database can restart the sequence below a stored marker.
    with database.session(write=True) as db:
        db.execute(update(ExplorationView).values(seq=2**31 - 1))
    restarted = brief(client, team, since="last_viewed")["since"]
    assert restarted["reset"] is True and restarted["after"] == 0
    assert restarted["total"] >= 2
    repaired = client.post(
        f"/v1/workspaces/{workspace}/viewed",
        headers=team["alice"]["headers"],
        json={"cursor": 3},
    ).json()
    assert repaired["seq"] == 3
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(ExplorationView)) == 1


def assert_hidden(client, headers, workspace_id):
    assert get_brief(client, headers, workspace_id).status_code == 404
    assert (
        client.post(
            f"/v1/workspaces/{workspace_id}/viewed", headers=headers, json={"cursor": 1}
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/workspaces/{workspace_id}/brief/summary", headers=headers, json={}
        ).status_code
        == 404
    )


def test_brief_marker_and_summary_follow_current_access(client, team):
    outsider = register(client, "brief-outsider")
    workspace = team["workspace"]["id"]
    assert_hidden(client, outsider["headers"], workspace)

    restricted = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={"title": "Private", "goal": "Only Alice reads this.", "visibility": "restricted"},
    ).json()
    assert get_brief(client, team["alice"]["headers"], restricted["id"]).status_code == 200
    assert_hidden(client, team["bob"]["headers"], restricted["id"])

    assert get_brief(client, team["bob"]["headers"], workspace).status_code == 200
    state = client.get(f"/v1/workspaces/{workspace}", headers=team["alice"]["headers"]).json()
    narrowed = client.patch(
        f"/v1/workspaces/{workspace}",
        headers={**team["alice"]["headers"], "If-Match": str(state["workspace"]["version"])},
        json={"visibility": "restricted", "member_ids": []},
    )
    assert narrowed.status_code == 200, narrowed.text
    assert_hidden(client, team["bob"]["headers"], workspace)

    restored = client.patch(
        f"/v1/workspaces/{workspace}",
        headers={**team["alice"]["headers"], "If-Match": str(narrowed.json()["version"])},
        json={"member_ids": [team["bob"]["user"]["id"]]},
    )
    assert restored.status_code == 200, restored.text
    assert get_brief(client, team["bob"]["headers"], workspace).status_code == 200
    removed = client.delete(
        f"/v1/projects/{team['project']['id']}/members/{team['bob']['user']['id']}",
        headers=team["alice"]["headers"],
    )
    assert removed.status_code == 200, removed.text
    assert_hidden(client, team["bob"]["headers"], workspace)


def table_counts(database):
    with database.session() as db:
        return {
            table.name: db.scalar(select(func.count()).select_from(table))
            for table in Base.metadata.sorted_tables
        }


def test_model_summary_keeps_only_citations_from_this_exploration(
    client, team, database, monkeypatch
):
    decision = decide(client, team, "Use leases", team["checkpoint"]["id"])
    message = say(client, team, "Please confirm the lease length.")
    sibling = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={"title": "Sibling", "goal": "Another exploration in the same project."},
    ).json()
    sibling_checkpoint = publish(
        client,
        team["alice"]["headers"],
        sibling["id"],
        "Sibling proposal",
        [{"path": "sibling.md", "content": "sibling_secret_marker"}],
    )
    outsider = register(client, "summary-outsider")
    project = client.post(
        "/v1/projects",
        headers=outsider["headers"],
        json={"tenant_id": outsider["team"]["id"], "name": "Elsewhere"},
    ).json()
    elsewhere = client.post(
        f"/v1/projects/{project['id']}/workspaces",
        headers=outsider["headers"],
        json={"title": "Elsewhere", "goal": "Another team's work."},
    ).json()
    foreign = publish(
        client,
        outsider["headers"],
        elsewhere["id"],
        "Foreign proposal",
        [{"path": "foreign.md", "content": "foreign_secret_marker"}],
    )
    seen: list[dict] = []

    async def fake_summary(settings, material):
        seen.append(material)
        return {
            "summary": (
                f"The team works from c1 [checkpoint:{team['checkpoint']['id']}] and decided to "
                f"use leases [decision:{decision['id']}]. Bob asked a question "
                f"[message:{message['id']}]. Elsewhere [checkpoint:{foreign['id']}], next door "
                f"[checkpoint:{sibling_checkpoint['id']}] and nowhere [task:{'0' * 32}] "
                f"[decision:not-an-id]."
            )
        }

    monkeypatch.setattr(brief_api, "summarize_brief", fake_summary)
    before = table_counts(database)
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/brief/summary",
        headers=team["bob"]["headers"],
        json={},
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert table_counts(database) == before
    assert result["label"] == "Model summary — not evidence"
    assert [c["ref"] for c in result["citations"]] == [
        f"checkpoint:{team['checkpoint']['id']}",
        f"decision:{decision['id']}",
        f"message:{message['id']}",
    ]
    assert result["citations"][0]["label"] == "c1 · Initial proposal"
    assert result["citations"][1]["label"] == "Use leases"
    assert result["rejected_citations"] == [
        {"ref": f"checkpoint:{foreign['id']}", "reason": "not_in_exploration"},
        {"ref": f"checkpoint:{sibling_checkpoint['id']}", "reason": "not_in_exploration"},
        {"ref": f"task:{'0' * 32}", "reason": "not_in_exploration"},
        {"ref": "decision:not-an-id", "reason": "not_in_exploration"},
    ]
    assert result["text"].count("[citation removed]") == 4
    assert foreign["id"] not in result["text"] and sibling_checkpoint["id"] not in result["text"]
    assert result["since"] is None and result["cursor"] > 0
    # The model saw only this exploration, as Bob can read it.
    [material] = seen
    sent = json.dumps(material)
    assert "sibling_secret_marker" not in sent and "Sibling proposal" not in sent
    assert "foreign_secret_marker" not in sent and "Foreign proposal" not in sent
    assert [m["id"] for m in material["messages"]] == [message["id"]]
    assert material["decisions_in_effect"][0]["id"] == decision["id"]


def test_model_summary_uses_the_adapter_and_never_falls_back(client, team, monkeypatch):
    decide(client, team, "Use leases", team["checkpoint"]["id"])
    url = f"/v1/workspaces/{team['workspace']['id']}/brief/summary"
    mocked = client.post(url, headers=team["alice"]["headers"], json={"since": "last_viewed"})
    assert mocked.status_code == 200, mocked.text
    result = mocked.json()
    assert result["model"] == {"provider": "mock", "name": "deterministic-v1"}
    assert result["rejected_citations"] == [] and len(result["citations"]) == 2
    assert result["since"] == 0

    async def unavailable(settings, material):
        raise ModelError("Could not reach the configured model endpoint.")

    monkeypatch.setattr(brief_api, "summarize_brief", unavailable)
    response = client.post(url, headers=team["alice"]["headers"], json={})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SUMMARY_UNAVAILABLE"
    assert "Could not reach" in response.json()["error"]["message"]

    async def empty(settings, material):
        return {"summary": "  "}

    monkeypatch.setattr(brief_api, "summarize_brief", empty)
    response = client.post(url, headers=team["alice"]["headers"], json={})
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "SUMMARY_INVALID"
    assert (
        client.post(url, headers=team["alice"]["headers"], json={"since": "yesterday"}).status_code
        == 422
    )


@pytest.mark.parametrize("route", ["brief/summary", "request-draft"])
def test_no_write_session_is_held_while_the_model_answers(
    client, team, database, monkeypatch, route
):
    say(client, team, "Should the lease be 30 or 60 seconds?")
    writes: list[bool] = []

    async def answer(*args, **kwargs):
        # With SQLite, this waits for any writer lock the request still holds.
        with database.session(write=True):
            writes.append(True)
        return {"summary": "No citations.", "title": "Pick a lease", "body": "Decide."}

    import markov.api.workspaces as workspaces_api

    monkeypatch.setattr(brief_api, "summarize_brief", answer)
    monkeypatch.setattr(workspaces_api, "suggest_request", answer)
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/{route}",
        headers=team["alice"]["headers"],
        json={},
    )
    assert response.status_code == 200, response.text
    assert writes == [True]


def test_concurrent_marks_never_move_the_marker_back(client, team):
    from concurrent.futures import ThreadPoolExecutor

    for index in range(6):
        say(client, team, f"Note {index}.")
    cursor = brief(client, team)["cursor"]
    route = f"/v1/workspaces/{team['workspace']['id']}/viewed"
    positions = list(range(1, cursor + 1)) * 2

    def mark(position):
        return client.post(route, headers=team["alice"]["headers"], json={"cursor": position})

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(mark, positions))
    assert all(result.status_code == 200 for result in results)
    assert brief(client, team)["last_viewed"]["seq"] == cursor


def test_the_cursor_belongs_to_the_exploration(client, team):
    before = brief(client, team)["cursor"]
    outsider = register(client, "cursor-outsider")
    project = client.post(
        "/v1/projects",
        headers=outsider["headers"],
        json={"tenant_id": outsider["team"]["id"], "name": "Elsewhere"},
    ).json()
    client.post(
        f"/v1/projects/{project['id']}/workspaces",
        headers=outsider["headers"],
        json={"title": "Busy elsewhere", "goal": "Another team's activity."},
    ).raise_for_status()
    # Another team's activity does not move this exploration's position.
    assert brief(client, team)["cursor"] == before
    say(client, team, "Here, though, something happened.")
    assert brief(client, team)["cursor"] > before


def test_near_miss_citations_are_checked_and_rewritten(client, team, monkeypatch):
    decision = decide(client, team, "Use leases", team["checkpoint"]["id"])
    other = client.post(
        f"/v1/projects/{team['project']['id']}/workspaces",
        headers=team["alice"]["headers"],
        json={"title": "Sibling", "goal": "Another exploration."},
    ).json()
    sibling = publish(client, team["alice"]["headers"], other["id"], "Elsewhere", [])
    checkpoint = team["checkpoint"]["id"]

    async def sloppy(settings, material):
        return {
            "summary": (
                f"A [Checkpoint:{checkpoint}] B [decision: {decision['id']} ] "
                f"C [checkpoint:{sibling['id']}, decision:{decision['id']}] "
                f"D [CHECKPOINT:{sibling['id']}] E [1] F [see above]"
            )
        }

    monkeypatch.setattr(brief_api, "summarize_brief", sloppy)
    result = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/brief/summary",
        headers=team["alice"]["headers"],
        json={},
    ).json()
    assert result["text"] == (
        f"A [checkpoint:{checkpoint}] B [decision:{decision['id']}] "
        f"C [decision:{decision['id']}] D [citation removed] E [1] F [see above]"
    )
    assert [r["ref"] for r in result["rejected_citations"]] == [f"checkpoint:{sibling['id']}"]


def test_brief_details_follow_access_and_report_totals(client, team, monkeypatch):
    first = create_request(client, team, title="First").json()["task"]
    create_request(client, team, title="Second").raise_for_status()
    monkeypatch.setattr(brief_module, "MAX_REQUESTS", 1)
    data = brief(client, team)
    assert data["totals"]["open_requests"] == 2 and data["truncated"]["open_requests"] is True
    assert [i["task_id"] for g in data["open_requests"] for i in g["requests"]] == [first["id"]]
    runner = enroll(client, team)
    monkeypatch.setattr(brief_module, "MAX_REQUESTS", 100)
    work = claim(client, runner)
    client.post(
        f"/v1/tasks/{work['task']['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    ).raise_for_status()
    # Bob requested the work but has lost access, so he cannot review it any more.
    client.delete(
        f"/v1/projects/{team['project']['id']}/members/{team['bob']['user']['id']}",
        headers=team["alice"]["headers"],
    ).raise_for_status()
    [review] = brief(client, team)["awaiting_review"]
    assert review["reviewer_ids"] == [team["alice"]["user"]["id"]]


def test_the_summary_fits_the_context_budget_and_says_what_it_left_out(client, team):
    for index in range(40):
        say(client, team, f"Message {index}: " + "long discussion " * 120)
    result = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/brief/summary",
        headers=team["alice"]["headers"],
        json={},
    )
    assert result.status_code == 200, result.text
    assert result.json()["omitted"]["messages"] > 0


def test_access_lost_while_the_model_answers_hides_the_summary(client, team, database, monkeypatch):
    from markov.models import ProjectMember

    async def slow(settings, material):
        # Bob is removed from the project while the model is still answering.
        with database.session(write=True) as db:
            db.execute(
                update(ProjectMember)
                .where(ProjectMember.user_id == team["bob"]["user"]["id"])
                .values(active=False)
            )
        return {"summary": "Too late."}

    monkeypatch.setattr(brief_api, "summarize_brief", slow)
    response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/brief/summary",
        headers=team["bob"]["headers"],
        json={},
    )
    assert response.status_code == 404


def test_model_answers_are_parsed_with_or_without_fences(monkeypatch):
    import asyncio

    from markov.config import Settings
    from markov.providers import json_object, suggest_request, summarize_brief

    assert json_object('Here you go:\n```json\n{"title": "T"}\n```') == {"title": "T"}
    assert json_object('Sure. {"summary": "S"} Done.') == {"summary": "S"}
    assert json_object("No JSON at all.") is None

    # Fenced JSON containing nested ```mermaid / ```markdown code blocks and LaTeX inside strings
    nested_mermaid = (
        "```json\n"
        + json.dumps(
            {
                "summary": (
                    "### Flow\n```mermaid\ngraph LR\n  A[Start] --> B[End]\n```\n\n"
                    r"Budget: $$\sum_{i=1}^k t_i$$"
                ),
                "citations": ["context-contract.md"],
                "unknowns": [],
            },
            indent=2,
        )
        + "\n```"
    )
    parsed_mermaid = json_object(nested_mermaid)
    assert parsed_mermaid is not None
    assert "```mermaid" in parsed_mermaid["summary"]
    assert r"$$\sum_{i=1}^k t_i$$" in parsed_mermaid["summary"]
    assert parsed_mermaid["citations"] == ["context-contract.md"]

    # Preamble with stray braces + fenced JSON containing nested code + trailing unrelated code fence
    complex_answer = (
        "Note {draft}:\n```JSON\n"
        + json.dumps({"summary": "Example:\n```python\nprint('hi')\n```", "citations": []})
        + "\n```\nExtra:\n```bash\necho done\n```"
    )
    parsed_complex = json_object(complex_answer)
    assert parsed_complex is not None
    assert "```python" in parsed_complex["summary"]

    # Pathological input stays bounded
    assert json_object("{" * 20000) is None
    settings = Settings(_env_file=None, model_provider="openai")

    async def answer(*args, **kwargs):
        assert kwargs["max_tokens"] == settings.model_max_tokens
        return '```json\n{"title": "Check leases", "body": "Look again.", "kind": "analysis"}\n```'

    monkeypatch.setattr("markov.providers._complete", answer)
    draft = asyncio.run(suggest_request(settings, [], goal="g", checkpoint_label="c1"))
    assert draft["title"] == "Check leases"  # a compliant draft has no summary key

    async def summary(*args, **kwargs):
        assert kwargs["max_tokens"] == settings.model_max_tokens
        return 'Sure:\n{"summary": "Settled [decision:abc]."}'

    monkeypatch.setattr("markov.providers._complete", summary)
    assert asyncio.run(summarize_brief(settings, {}))["summary"] == "Settled [decision:abc]."


def test_the_brief_command_prints_and_marks(client, team, http_server, tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from markov.cli import app

    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli"))
    say(client, team, "Bob has a question about leases.")
    runner = CliRunner()
    text = runner.invoke(app, ["brief", team["workspace"]["id"], "--since-last", "--summary"])
    assert text.exit_code == 0, text.output
    assert "Settled" in text.output and "Model summary — not evidence" in text.output
    marked = runner.invoke(app, ["brief", team["workspace"]["id"], "--mark-seen", "--json"])
    assert marked.exit_code == 0, marked.output
    assert json.loads(marked.output)["cursor"] > 0  # one parseable JSON document
    assert brief(client, team)["last_viewed"]["seq"] > 0


def summarize(client, team, who="alice", **body):
    return client.post(
        f"/v1/workspaces/{team['workspace']['id']}/brief/summary",
        headers=team[who]["headers"],
        json=body,
    )


def test_every_citation_form_is_checked(client, team, monkeypatch):
    decision = decide(client, team, "Use leases", team["checkpoint"]["id"])
    checkpoint = team["checkpoint"]["id"]
    foreign = uuid.uuid4().hex

    async def creative(settings, material):
        return {
            "summary": (
                f"A [see checkpoint:{checkpoint}] B [checkpoint:{checkpoint} and "
                f"decision:{foreign}] C [checkpoint:{checkpoint} decision:{decision['id']}] "
                f"D (checkpoint:{foreign}) E decision: {decision['id']} F [see task: draft it] "
                f"G [Decision:{decision['id'].upper()}]"
            )
        }

    monkeypatch.setattr(brief_api, "summarize_brief", creative)
    result = summarize(client, team).json()
    assert result["text"] == (
        f"A [checkpoint:{checkpoint}] B [checkpoint:{checkpoint}] "
        f"C [checkpoint:{checkpoint}] [decision:{decision['id']}] "
        f"D ([citation removed]) E [decision:{decision['id']}] F [see task: draft it] "
        f"G [decision:{decision['id']}]"
    )
    assert [r["ref"] for r in result["rejected_citations"]] == [
        f"decision:{foreign}",
        f"checkpoint:{foreign}",
    ]


def test_summaries_fail_visibly_on_unusable_or_unsafe_answers(client, team, config, monkeypatch):
    import asyncio

    from markov.providers import json_object, summarize_brief

    assert json_object("Use { braces in prose without closing them.") is None
    assert json_object("Unbalanced } then {") is None
    assert json_object("[" * 100000) is None
    settings = config.model_copy(update={"model_provider": "openai"})

    async def no_summary(*args, **kwargs):
        return '{"summary": null, "text": "Elsewhere."}'

    monkeypatch.setattr("markov.providers._complete", no_summary)
    assert asyncio.run(summarize_brief(settings, {})) == {"summary": ""}

    async def prose(*args, **kwargs):
        return "Plain prose is { still a summary."

    monkeypatch.setattr("markov.providers._complete", prose)
    assert asyncio.run(summarize_brief(settings, {}))["summary"].startswith("Plain prose")

    async def empty(settings, material):
        return {"summary": ""}

    monkeypatch.setattr(brief_api, "summarize_brief", empty)
    assert summarize(client, team).json()["error"]["code"] == "SUMMARY_INVALID"

    async def noisy(settings, material):
        return {"summary": "Clear\x1b[2J the screen\x07 and\tkeep\nlines."}

    monkeypatch.setattr(brief_api, "summarize_brief", noisy)
    assert summarize(client, team).json()["text"] == "Clear[2J the screen and\tkeep\nlines."

    from markov.providers import BRIEF_SYSTEM

    # Not even the shortest brief fits a budget this small.
    monkeypatch.setattr(config, "context_max_chars", len(BRIEF_SYSTEM) + 100)
    too_large = summarize(client, team)
    assert too_large.status_code == 422
    assert too_large.json()["error"]["code"] == "BRIEF_TOO_LARGE"


def test_the_summary_is_told_which_window_it_covers(client, team, monkeypatch):
    seen: list[dict] = []

    async def record(settings, material):
        seen.append(material)
        return {"summary": "Nothing to add."}

    monkeypatch.setattr(brief_api, "summarize_brief", record)
    cursor = brief(client, team)["cursor"]
    say(client, team, "A new question about leases.")
    summarize(client, team, since=str(cursor)).raise_for_status()
    summarize(client, team).raise_for_status()
    window, whole = seen
    assert window["since"] == {"after": cursor, "total": 1, "counts": {"message.created": 1}}
    assert "since" not in whole


def test_a_revoked_credential_gets_no_summary(client, team, database, monkeypatch):
    from markov.models import Credential
    from markov.security import sha256

    async def revoke_meanwhile(settings, material):
        with database.session(write=True) as db:
            db.execute(
                update(Credential)
                .where(Credential.token_hash == sha256(team["bob"]["token"]))
                .values(revoked_at=1.0)
            )
        return {"summary": "Too late."}

    monkeypatch.setattr(brief_api, "summarize_brief", revoke_meanwhile)
    assert summarize(client, team, "bob").status_code == 401


def test_runner_credentials_cannot_read_or_mark_briefs(client, team):
    runner = enroll(client, team)
    workspace = team["workspace"]["id"]
    assert get_brief(client, runner["headers"], workspace).status_code == 403
    assert (
        client.post(
            f"/v1/workspaces/{workspace}/viewed", headers=runner["headers"], json={"cursor": 1}
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/workspaces/{workspace}/brief/summary", headers=runner["headers"], json={}
        ).status_code
        == 403
    )


def test_a_question_an_agent_asked_is_answered_on_the_request(
    client, team, database, config, http_server, tmp_path, monkeypatch
):
    import asyncio

    from typer.testing import CliRunner

    from markov.cli import app
    from markov.models import Agent
    from markov.providers import ModelReply
    from markov.schemas import ResultPayload
    from markov.worker import HostedWorker

    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"

    async def asks(*args, **kwargs):
        return ModelReply(
            ResultPayload(summary="Which clock?", citations=["proposal.md"]),
            {"provider": "mock", "model": "fixture"},
            "Which clock should the report use?",
        )

    monkeypatch.setattr("markov.worker.analyze", asks)
    task = create_request(client, team).json()["task"]
    asyncio.run(
        HostedWorker(database, config).run_claimed(*HostedWorker(database, config).tick()[0])
    )
    groups = brief(client, team)["open_requests"]
    [question] = [g for g in groups if g["addressee"]["kind"] == "human"]
    [item] = question["requests"]
    # The question names the task it came from, yet a person answers it on the request.
    assert item["task_id"] == task["id"] and item["readiness"]["code"] == "awaiting_answer"
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli"))
    shown = CliRunner().invoke(app, ["brief", team["workspace"]["id"]])
    assert shown.exit_code == 0, shown.output
    assert item["request_id"] in shown.output


def test_complete_transport_max_tokens_and_error_cases(monkeypatch):
    import asyncio
    import json

    import httpx
    import pytest

    from markov.config import Settings
    from markov.providers import ModelError, _complete, suggest_request, summarize_brief

    seen_payloads: list[dict] = []
    responses: list[httpx.Response] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_payloads.append(json.loads(request.content))
        return responses.pop(0)

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient

    def patched_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    monkeypatch.setattr("markov.providers.httpx.AsyncClient", patched_client)
    settings = Settings(
        _env_file=None,
        model_provider="openai",
        model_base_url="http://model.test/v1",
        model_api_key="test-key",
        model_name="reasoning-model",
        model_max_tokens=6144,
    )

    # 1. Non-default model_max_tokens reaches the HTTP payload for both callers and _complete default.
    responses.extend(
        [
            httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": '{"title": "Check", "body": "Do check."}'},
                        }
                    ]
                },
            ),
            httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": '{"summary": "All settled."}'},
                        }
                    ]
                },
            ),
            httpx.Response(
                200,
                json={"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]},
            ),
        ]
    )
    assert (
        asyncio.run(suggest_request(settings, [], goal="g", checkpoint_label="c1"))["title"]
        == "Check"
    )
    assert asyncio.run(summarize_brief(settings, {}))["summary"] == "All settled."
    assert (
        asyncio.run(
            _complete(settings, "sys", "usr", truncated="trunc", empty="empty", timeout="timeout")
        )
        == "ok"
    )
    assert [payload["max_tokens"] for payload in seen_payloads] == [6144, 6144, 6144]

    # 2. Reasoning exhaustion (finish_reason == "length" with empty content) hits empty_budget.
    responses.append(
        httpx.Response(
            200,
            json={"choices": [{"finish_reason": "length", "message": {"content": ""}}]},
        )
    )
    with pytest.raises(ModelError, match="reasoning exhausted the output budget"):
        asyncio.run(suggest_request(settings, [], goal="g", checkpoint_label="c1"))

    # 3. Partial truncation (finish_reason == "length" with non-empty content) hits truncated.
    responses.append(
        httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "length", "message": {"content": '{"title": "Par'}}]
            },
        )
    )
    with pytest.raises(ModelError, match="exhausted the output budget while drafting"):
        asyncio.run(suggest_request(settings, [], goal="g", checkpoint_label="c1"))

    # 4. Non-length empty completion hits plain empty without blaming MARKOV_MODEL_MAX_TOKENS.
    responses.append(
        httpx.Response(
            200,
            json={"choices": [{"finish_reason": "stop", "message": {"content": "   "}}]},
        )
    )
    with pytest.raises(ModelError) as exc_info:
        asyncio.run(summarize_brief(settings, {}))
    assert str(exc_info.value) == "The model returned no summary."
    assert "MARKOV_MODEL_MAX_TOKENS" not in str(exc_info.value)

    # 5. Upstream HTTP error surfaces bounded detail without leaking the API key.
    responses.append(
        httpx.Response(
            502,
            json={"error": {"message": "upstream failed with test-key"}},
        )
    )
    with pytest.raises(ModelError) as http_err:
        asyncio.run(suggest_request(settings, [], goal="g", checkpoint_label="c1"))
    assert "HTTP 502" in str(http_err.value)
    assert "test-key" not in str(http_err.value)
