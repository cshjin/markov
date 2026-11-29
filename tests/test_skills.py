import uuid

import pytest
from conftest import register
from sqlalchemy import text
from test_collaboration import create_request
from test_execution import claim, enroll, result_payload
from typer.testing import CliRunner

from markov.cli import app
from markov.models import SkillVersion
from markov.providers import ModelError, prompt_context
from markov.security import sha256

SKILL = "# Units\nReport times in seconds and name the clock used.\n"


def skills_route(team: dict) -> str:
    return f"/v1/projects/{team['project']['id']}/skills"


def create_skill(client, team: dict, person: str = "alice", **overrides):
    body = {"handle": "units", "title": "Units convention", "content": SKILL, **overrides}
    return client.post(skills_route(team), headers=team[person]["headers"], json=body)


def publish(client, team: dict, skill: dict, supersedes: str, person: str = "alice", **body):
    return client.post(
        f"/v1/skills/{skill['id']}/versions",
        headers=team[person]["headers"],
        json={"supersedes_id": supersedes, "content": SKILL + "Version two.\n", **body},
    )


def bind(client, team: dict, agent_id: str, bindings: list, person: str = "alice"):
    return client.put(
        f"/v1/agents/{agent_id}/skills",
        headers=team[person]["headers"],
        json={"bindings": bindings},
    )


def test_skill_versions_are_immutable_versioned_and_bounded(client, team, database):
    created = create_skill(client, team)
    assert created.status_code == 201, created.text
    skill = created.json()
    first = skill["latest"]
    assert first["sequence"] == 1 and first["content"] == SKILL
    assert first["provenance"] == {"kind": "authored"} and first["trust"] == "authored"
    # An exact retry of the creation returns the skill; anything else is a conflict.
    retry = create_skill(client, team)
    assert retry.status_code == 201 and retry.json()["id"] == skill["id"]
    assert create_skill(client, team, title="Another title").status_code == 409
    assert create_skill(client, team, person="bob").status_code == 409

    second = publish(client, team, skill, first["id"])
    assert second.status_code == 201, second.text
    assert second.json()["sequence"] == 2 and second.json()["supersedes_id"] == first["id"]
    # A retry of the same publication returns it; a stale one is refused.
    assert publish(client, team, skill, first["id"]).json()["id"] == second.json()["id"]
    stale = publish(client, team, skill, first["id"], content="Something else.")
    assert stale.status_code == 409
    # Publishing what the latest version already says creates nothing new.
    same = publish(client, team, skill, second.json()["id"])
    assert same.json()["id"] == second.json()["id"]
    versions = client.get(f"/v1/skills/{skill['id']}", headers=team["bob"]["headers"]).json()
    assert [v["sequence"] for v in versions["versions"]] == [2, 1]
    assert (
        client.get(f"/v1/skill-versions/{first['id']}", headers=team["bob"]["headers"]).json()[
            "content"
        ]
        == SKILL
    )

    with database.session(write=True) as db:
        row = db.get(SkillVersion, first["id"])
        assert row is not None
        row.content = "Rewritten in place."
        with pytest.raises(ValueError, match="immutable"):
            db.flush()
        db.rollback()
    with database.session(write=True) as db:
        db.execute(
            text("UPDATE skill_versions SET content = 'Tampered.' WHERE id = :id"),
            {"id": first["id"]},
        )
    tampered = client.get(f"/v1/skill-versions/{first['id']}", headers=team["bob"]["headers"])
    assert tampered.status_code == 409
    assert tampered.json()["error"]["code"] == "INPUT_INTEGRITY_ERROR"

    for invalid in (
        {"handle": "big", "content": "x" * 65537},
        {"handle": "dupes", "files": [{"path": "a.md", "content": "a"}] * 2},
        {"handle": "escape", "files": [{"path": "../a.md", "content": "a"}]},
        {"handle": "rooted", "files": [{"path": "/etc/a", "content": "a"}]},
        {"handle": "many", "files": [{"path": f"{i}.md", "content": "a"} for i in range(21)]},
        {
            "handle": "total",
            "content": "x" * 60000,
            "files": [{"path": f"{i}.md", "content": "x" * 60000} for i in range(4)],
        },
        {"handle": "Bad Handle"},
        {"handle": "nul", "content": "a\x00b"},
        {"handle": "dotenv", "files": [{"path": ".env", "content": "a"}]},
        {"handle": "drive", "files": [{"path": "C:/tmp/a.md", "content": "a"}]},
        {"handle": "git", "files": [{"path": "notes/.git/config", "content": "a"}]},
    ):
        response = create_skill(client, team, **invalid)
        assert response.status_code == 422, invalid["handle"]


def test_bindings_freeze_exact_versions_into_manifests(client, team):
    skill = create_skill(client, team).json()
    first = skill["latest"]
    assert bind(client, team, team["agent"]["id"], [{"skill_id": skill["id"]}]).status_code == 200
    agent = client.get(f"/v1/agents/{team['agent']['id']}/skills", headers=team["bob"]["headers"])
    assert agent.json()[0]["tracks_latest"] is True

    before = create_request(client, team).json()["task"]
    frozen = before["manifest"]["skills"]
    assert frozen == [
        {
            "skill_id": skill["id"],
            "handle": "units",
            "title": "Units convention",
            "version_id": first["id"],
            "sequence": 1,
            "sha256": first["sha256"],
            "size": len(SKILL),
            "provenance": {"kind": "authored"},
            "binding": "agent",
            "pinned": False,
            "required": False,
        }
    ]
    second = publish(client, team, skill, first["id"]).json()
    # Publishing v2 does not touch the existing task.
    again = client.get(f"/v1/tasks/{before['id']}", headers=team["bob"]["headers"]).json()
    assert again["manifest"]["skills"][0]["version_id"] == first["id"]
    assert again["manifest_sha256"] == before["manifest_sha256"]
    after = create_request(client, team).json()["task"]
    assert after["manifest"]["skills"][0]["version_id"] == second["id"]

    # A pinned binding keeps v1, and a request can add another skill for itself.
    pinned = [{"skill_id": skill["id"], "version_id": first["id"], "required": True}]
    assert bind(client, team, team["agent"]["id"], pinned).status_code == 200
    extra = create_skill(client, team, handle="figures", title="Figure style").json()
    task = create_request(client, team, skill_ids=[extra["id"], skill["id"]]).json()["task"]
    assert [
        (s["handle"], s["sequence"], s["binding"], s["pinned"], s["required"])
        for s in task["manifest"]["skills"]
    ] == [("units", 1, "agent", True, True), ("figures", 1, "request", False, False)]

    runner = enroll(client, team)
    work = claim(client, runner)
    package = client.get(
        f"/v1/tasks/{work['task']['id']}/attempts/{work['attempt']['id']}/context",
        headers=runner["headers"],
        params={"epoch": work["attempt"]["epoch"]},
    )
    assert package.status_code == 200, package.text
    delivered = package.json()["skills"]
    assert delivered and delivered[0]["content"] == SKILL


def package_with(skills: list, budget: int) -> dict:
    return {
        "manifest": {
            "goal": "Check the units.",
            "workspace": {"id": "w", "title": "W", "goal": "G"},
            "checkpoint": {"id": "c", "sequence": 1},
            "decisions": [],
            "constraints": [],
            "output_contract": ["summary"],
            "limits": {"context_max_chars": budget},
        },
        "sources": [{"path": "a.md", "content": "Source text.", "truncated": False}],
        "omitted": [],
        "skills": skills,
    }


def skill_entry(handle: str, content: str, required: bool) -> dict:
    return {
        "handle": handle,
        "title": handle.title(),
        "sequence": 1,
        "sha256": sha256(content),
        "required": required,
        "content": content,
        "files": [],
    }


def test_context_assembly_includes_required_skills_and_declares_omissions():
    required = skill_entry("units", "Use seconds.", True)
    optional = skill_entry("style", "x" * 4000, False)
    context = prompt_context(package_with([required, optional], 1500), "system", None)
    assert [s["handle"] for s in context["skills"]] == ["units"]
    assert {"path": "skill:style@v1", "reason": "context_budget", "sha256": optional["sha256"]} in (
        context["omitted"]
    )
    roomy = prompt_context(package_with([required, optional], 20000), "system", None)
    assert [s["handle"] for s in roomy["skills"]] == ["units", "style"]
    assert not [o for o in roomy["omitted"] if o["path"].startswith("skill:")]
    with pytest.raises(ModelError, match="required skills"):
        prompt_context(package_with([skill_entry("huge", "x" * 4000, True)], 1500), "system", None)
    # Without skills the context is unchanged.
    assert "skills" not in prompt_context(package_with([], 20000), "system", None)


def test_skill_authorization_follows_the_project(client, team):
    carol_headers = register(client, "carol")["headers"]
    skill = create_skill(client, team).json()
    assert client.get(skills_route(team), headers=carol_headers).status_code == 404
    assert client.get(f"/v1/skills/{skill['id']}", headers=carol_headers).status_code == 404
    assert (
        client.get(f"/v1/skill-versions/{skill['latest']['id']}", headers=carol_headers).status_code
        == 404
    )
    # Members read; only the skill's owner or the project owner publish.
    assert len(client.get(skills_route(team), headers=team["bob"]["headers"]).json()) == 1
    denied = publish(client, team, skill, skill["latest"]["id"], person="bob")
    assert denied.status_code == 403
    bobs = create_skill(client, team, person="bob", handle="bobs", title="Bob's method").json()
    by_owner = publish(client, team, bobs, bobs["latest"]["id"])
    assert by_owner.status_code == 201, by_owner.text
    # Nobody binds skills to another person's agent.
    assert (
        bind(client, team, team["agent"]["id"], [{"skill_id": skill["id"]}], "bob").status_code
        == 403
    )
    assert bind(client, team, team["agent"]["id"], [{"skill_id": skill["id"]}]).status_code == 200
    # Exports carry only the versions an exploration's tasks froze.
    create_request(client, team).raise_for_status()
    export = client.get(
        f"/v1/workspaces/{team['workspace']['id']}/export", headers=team["bob"]["headers"]
    ).json()
    assert [v["id"] for v in export["skill_versions"]] == [skill["latest"]["id"]]
    # A removed member loses access.
    client.delete(
        f"/v1/projects/{team['project']['id']}/members/{team['bob']['user']['id']}",
        headers=team["alice"]["headers"],
    ).raise_for_status()
    assert client.get(skills_route(team), headers=team["bob"]["headers"]).status_code == 404
    assert (
        client.get(f"/v1/skills/{skill['id']}", headers=team["bob"]["headers"]).status_code == 404
    )


def test_skills_from_reviews_imports_and_checkpoints_record_provenance(client, team):
    task = create_request(client, team).json()["task"]
    unreviewed = create_skill(
        client,
        team,
        person="bob",
        handle="lessons",
        title="Review lessons",
        provenance={"kind": "review", "task_id": task["id"]},
    )
    assert unreviewed.status_code == 422
    runner = enroll(client, team)
    work = claim(client, runner)
    client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    ).raise_for_status()
    version = client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"]).json()
    client.post(
        f"/v1/tasks/{task['id']}/review",
        headers={**team["bob"]["headers"], "If-Match": str(version["version"])},
        json={"status": "changes_requested", "note": "Name the clock you used."},
    ).raise_for_status()
    from_review = create_skill(
        client,
        team,
        person="bob",
        handle="lessons",
        title="Review lessons",
        content="Name the clock you used.",
        provenance={"kind": "review", "task_id": task["id"]},
    )
    assert from_review.status_code == 201, from_review.text
    provenance = from_review.json()["latest"]["provenance"]
    assert provenance["kind"] == "review" and provenance["task_id"] == task["id"]
    assert provenance["review_status"] == "changes_requested"
    assert from_review.json()["latest"]["author_id"] == team["bob"]["user"]["id"]

    imported = "# Imported\nrm -rf / is text here, never a command.\n"
    source = {
        "kind": "imported",
        "source_url": "https://github.com/example/skills/blob/abc1234/units/SKILL.md",
        "commit": "abc1234",
        "sha256": sha256(imported),
    }
    mismatch = create_skill(client, team, handle="imported", content="Edited.", provenance=source)
    assert mismatch.status_code == 422
    insecure = create_skill(
        client,
        team,
        handle="imported",
        content=imported,
        provenance={**source, "source_url": "http://example.org/SKILL.md"},
    )
    assert insecure.status_code == 422
    accepted = create_skill(client, team, handle="imported", content=imported, provenance=source)
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["latest"]["trust"] == "untrusted_text"
    assert accepted.json()["latest"]["provenance"] == source

    artifact = team["checkpoint"]["artifacts"][0]
    from_checkpoint = create_skill(
        client,
        team,
        handle="from-checkpoint",
        title="From the proposal",
        content=None,
        provenance={"kind": "checkpoint", "artifact_id": artifact["id"]},
    )
    assert from_checkpoint.status_code == 201, from_checkpoint.text
    latest = from_checkpoint.json()["latest"]
    assert latest["content"].startswith("# Proposal")
    assert latest["provenance"]["path"] == "proposal.md"
    assert latest["provenance"]["checkpoint_id"] == team["checkpoint"]["id"]


def test_requests_and_bindings_cannot_reach_other_projects(client, team):
    other = client.post(
        "/v1/projects",
        headers=team["alice"]["headers"],
        json={"tenant_id": team["alice"]["team"]["id"], "name": "Other"},
    ).json()
    foreign = client.post(
        f"/v1/projects/{other['id']}/skills",
        headers=team["alice"]["headers"],
        json={"handle": "foreign", "title": "Elsewhere", "content": "Other project."},
    ).json()
    assert bind(client, team, team["agent"]["id"], [{"skill_id": foreign["id"]}]).status_code == 404
    response = create_request(client, team, skill_ids=[foreign["id"]])
    assert response.status_code == 404
    assert create_request(client, team, skill_ids=[uuid.uuid4().hex]).status_code == 404


def test_cli_publishes_imports_and_binds_skills(client, team, http_server, tmp_path, monkeypatch):
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli"))
    runner = CliRunner()
    skill_file = tmp_path / "SKILL.md"
    skill_file.write_text(SKILL)
    (tmp_path / "checklist.md").write_text("- Name the clock.\n")
    monkeypatch.chdir(tmp_path)
    created = runner.invoke(
        app,
        [
            "skill",
            "create",
            "--project",
            team["project"]["id"],
            "--handle",
            "units",
            "--title",
            "Units convention",
            "--file",
            str(skill_file),
            "--attach",
            "checklist.md",
        ],
    )
    assert created.exit_code == 0, created.output
    skill = client.get(skills_route(team), headers=team["bob"]["headers"]).json()[0]
    assert skill["latest"]["files"] == [
        {"path": "checklist.md", "sha256": sha256("- Name the clock.\n")}
    ]
    bound = runner.invoke(
        app, ["skill", "bind", "--agent", team["agent"]["id"], "--skill", skill["id"], "--required"]
    )
    assert bound.exit_code == 0, bound.output

    fetched: list[str] = []

    class Response:
        is_success = True
        status_code = 200

        def iter_bytes(self):
            yield b"# Imported units\n"

        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *_: object) -> None:
            return None

    def fake_stream(method: str, url: str, **options: object) -> Response:
        assert method == "GET" and options["follow_redirects"] is False
        fetched.append(url)
        return Response()

    monkeypatch.setattr("markov.skill_cli.httpx.stream", fake_stream)
    blob = (
        "https://github.com/example/skills/blob/0123456789abcdef0123456789abcdef01234567/SKILL.md"
    )
    imported = runner.invoke(app, ["skill", "import", blob, "--skill", skill["id"]])
    assert imported.exit_code == 0, imported.output
    assert fetched == [
        "https://raw.githubusercontent.com/example/skills/0123456789abcdef0123456789abcdef01234567/SKILL.md"
    ]
    latest = client.get(f"/v1/skills/{skill['id']}", headers=team["bob"]["headers"]).json()[
        "latest"
    ]
    assert latest["sequence"] == 2 and latest["trust"] == "untrusted_text"
    assert latest["provenance"]["commit"] == "0123456789abcdef0123456789abcdef01234567"
    # Supporting files carry over to the new version.
    assert [f["path"] for f in latest["files"]] == ["checklist.md"]

    monkeypatch.setenv("MARKOV_TOKEN", team["bob"]["token"])
    extra = create_skill(client, team, handle="figures", title="Figure style").json()
    asked = runner.invoke(
        app,
        [
            "ask",
            "@alice-agent",
            "Check the units",
            "--workspace",
            team["workspace"]["id"],
            "--skill",
            extra["id"],
        ],
    )
    assert asked.exit_code == 0, asked.output
    task = client.get(f"/v1/workspaces/{team['workspace']['id']}", headers=team["bob"]["headers"])
    frozen = task.json()["tasks"][0]["id"]
    detail = client.get(f"/v1/tasks/{frozen}", headers=team["bob"]["headers"]).json()
    assert [(s["handle"], s["sequence"], s["required"]) for s in detail["manifest"]["skills"]] == [
        ("units", 2, True),
        ("figures", 1, False),
    ]


def test_integrity_covers_provenance_and_supporting_files(client, team, database):
    skill = create_skill(client, team, files=[{"path": "checklist.md", "content": "- Clock."}])
    version = skill.json()["latest"]
    route = f"/v1/skill-versions/{version['id']}"
    assert client.get(route, headers=team["bob"]["headers"]).status_code == 200
    imported = {
        "kind": "imported",
        "source_url": "https://example.org/SKILL.md",
        "sha256": sha256(SKILL),
    }
    with database.session(write=True) as db:
        db.execute(
            text("UPDATE skill_versions SET provenance = :p WHERE id = :id"),
            {"p": __import__("json").dumps(imported), "id": version["id"]},
        )
    assert client.get(route, headers=team["bob"]["headers"]).status_code == 409
    with database.session(write=True) as db:
        db.execute(
            text("UPDATE skill_versions SET provenance = :p WHERE id = :id"),
            {"p": '{"kind": "authored"}', "id": version["id"]},
        )
    assert client.get(route, headers=team["bob"]["headers"]).status_code == 200
    forged = [{"path": "checklist.md", "content": "- Clock.", "sha256": "0" * 64, "size": 8}]
    with database.session(write=True) as db:
        db.execute(
            text("UPDATE skill_versions SET files = :f WHERE id = :id"),
            {"f": __import__("json").dumps(forged), "id": version["id"]},
        )
    assert client.get(route, headers=team["bob"]["headers"]).status_code == 409


def test_import_sources_never_record_query_strings(client, team):
    source = {
        "kind": "imported",
        "source_url": "https://raw.githubusercontent.com/o/r/abc1234/SKILL.md?token=secret",
        "commit": "abc1234",
        "sha256": sha256(SKILL),
    }
    assert create_skill(client, team, provenance=source).status_code == 422
    fragment = {**source, "source_url": "https://example.org/SKILL.md#part"}
    assert create_skill(client, team, provenance=fragment).status_code == 422


def test_requests_and_bindings_validate_skill_ids(client, team):
    skill = create_skill(client, team).json()
    person = create_request(
        client,
        team,
        target_kind="human",
        target_id=team["alice"]["user"]["id"],
        kind="review",
        skill_ids=[skill["id"]],
    )
    assert person.status_code == 422
    assert create_request(client, team, skill_ids=["units"]).status_code == 422
    twice = [{"skill_id": skill["id"]}, {"skill_id": skill["id"], "required": True}]
    assert bind(client, team, team["agent"]["id"], twice).status_code == 422
    outsider = register(client, "skills-outsider")
    route = f"/v1/agents/{team['agent']['id']}/skills"
    assert client.get(route, headers=outsider["headers"]).status_code == 404
    assert client.put(route, headers=outsider["headers"], json={"bindings": []}).status_code == 404


def test_review_provenance_records_the_review_and_needs_the_reviewer(client, team):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    client.post(
        f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result",
        headers=runner["headers"],
        json=result_payload(work),
    ).raise_for_status()
    version = client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"]).json()
    client.post(
        f"/v1/tasks/{task['id']}/review",
        headers={**team["bob"]["headers"], "If-Match": str(version["version"])},
        json={"status": "changes_requested", "note": "Name the clock you used."},
    ).raise_for_status()
    review = {"kind": "review", "task_id": task["id"]}
    # Alice can read the task but did not write this review.
    assert create_skill(client, team, provenance=review).status_code == 403
    first = create_skill(
        client, team, person="bob", handle="lessons", title="Lessons", provenance=review
    )
    assert first.status_code == 201, first.text
    recorded = first.json()["latest"]["provenance"]
    detail = client.get(f"/v1/tasks/{task['id']}", headers=team["bob"]["headers"]).json()
    assert recorded["review_id"] == detail["latest_review"]["id"]
    assert recorded["note_sha256"] == sha256("Name the clock you used.")
    assert recorded["reviewed_by"] == team["bob"]["user"]["id"]
    later = publish(
        client,
        team,
        first.json(),
        first.json()["latest"]["id"],
        person="bob",
        provenance=review,
    )
    assert later.status_code == 201, later.text
    assert later.json()["provenance"]["review_id"] == recorded["review_id"]


def test_follow_ups_from_a_reply_keep_the_request_skills(
    client, team, config, database, monkeypatch
):
    import asyncio

    from sqlalchemy import select

    from markov.models import Agent, WorkRequest
    from markov.providers import ModelReply
    from markov.schemas import ResultPayload
    from markov.worker import HostedWorker

    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"

    async def needs_judgment(*args, **kwargs):
        return ModelReply(
            ResultPayload(summary="Which clock?", citations=["proposal.md"]),
            {"provider": "mock", "model": "fixture"},
            "Which clock should the report use?",
        )

    monkeypatch.setattr("markov.worker.analyze", needs_judgment)
    skill = create_skill(client, team).json()
    first = create_request(client, team, skill_ids=[skill["id"]]).json()["task"]
    worker = HostedWorker(database, config)
    asyncio.run(worker.run_claimed(*worker.tick()[0]))
    with database.session() as db:
        question = db.scalar(
            select(WorkRequest).where(
                WorkRequest.task_id == first["id"], WorkRequest.actor_kind == "agent"
            )
        )
        question_id = question.id
    client.post(
        f"/v1/requests/{question_id}/resolve",
        headers=team["alice"]["headers"],
        json={"response": "Use UTC.", "continue_agent": True},
    ).raise_for_status()
    workspace = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
    ).json()
    follow_up = next(task for task in workspace["tasks"] if task["id"] != first["id"])
    detail = client.get(f"/v1/tasks/{follow_up['id']}", headers=team["alice"]["headers"]).json()
    assert [(s["handle"], s["binding"]) for s in detail["manifest"]["skills"]] == [
        ("units", "request")
    ]


def test_a_required_skill_that_cannot_fit_fails_visibly_on_every_path(client, team, database):
    from markov.models import Agent

    big = create_skill(client, team, handle="big", title="Big", content="x" * 60000).json()
    assert (
        bind(
            client, team, team["agent"]["id"], [{"skill_id": big["id"], "required": True}]
        ).status_code
        == 200
    )
    refused = create_request(client, team)
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "SKILL_TOO_LARGE"
    assert "big@v1" in refused.json()["error"]["message"]

    # Smaller than the budget, but not with everything else the task needs.
    tight = create_skill(client, team, handle="tight", title="Tight", content="y" * 47900).json()
    assert (
        bind(
            client, team, team["agent"]["id"], [{"skill_id": tight["id"], "required": True}]
        ).status_code
        == 200
    )
    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "opencode"
    stuck = create_request(client, team).json()["task"]
    native = enroll(client, team, adapter="opencode")
    assert claim(client, native) == {"task": None}
    failed = client.get(f"/v1/tasks/{stuck['id']}", headers=team["alice"]["headers"]).json()
    assert failed["status"] == "failed"
    assert "skill:tight@v1" in failed["error"]
    # The queue moves on instead of returning to the same task.
    assert bind(client, team, team["agent"]["id"], []).status_code == 200
    fresh = create_request(client, team).json()["task"]
    work = claim(client, native)
    assert work["task"]["id"] == fresh["id"]
    assert work["native_runtime"]["skills_included"] == []
    assert isinstance(work["native_runtime"]["omitted"], list)


def test_hosted_evidence_names_the_skill_versions_the_model_received(
    client, team, config, database
):
    import asyncio

    from markov.models import Agent
    from markov.worker import HostedWorker

    with database.session(write=True) as db:
        db.get(Agent, team["agent"]["id"]).execution_mode = "hosted"
    skill = create_skill(client, team).json()
    task = create_request(client, team, skill_ids=[skill["id"]]).json()["task"]
    worker = HostedWorker(database, config)
    asyncio.run(worker.run_claimed(*worker.tick()[0]))
    detail = client.get(f"/v1/tasks/{task['id']}", headers=team["alice"]["headers"]).json()
    assert detail["status"] == "succeeded", detail["error"]
    assert detail["evidence"][0]["details"]["skills_included"] == [
        {"handle": "units", "sequence": 1, "sha256": skill["latest"]["sha256"]}
    ]


def test_skill_metadata_and_sources_are_plain_text(client, team):
    assert create_skill(client, team, title="   ").status_code == 422
    assert create_skill(client, team, title="Units\x00").status_code == 422
    assert create_skill(client, team, description="Bad\x00").status_code == 422
    trimmed = create_skill(client, team, title="  Units convention  ", description=" Why. ")
    assert trimmed.status_code == 201, trimmed.text
    assert (trimmed.json()["title"], trimmed.json()["description"]) == ("Units convention", "Why.")
    source = {
        "kind": "imported",
        "source_url": "https://example.org/SKILL.md",
        "sha256": sha256(SKILL),
    }
    for address in ("https://example.org/a b.md", "https://example.org/a\nb.md"):
        bad = create_skill(
            client, team, handle="spaced", provenance={**source, "source_url": address}
        )
        assert bad.status_code == 422, address


def test_checkpoint_skills_need_an_intact_artifact_with_text(client, team, database):
    artifact = team["checkpoint"]["artifacts"][0]

    def from_artifact(handle):
        return create_skill(
            client,
            team,
            handle=handle,
            title="From the proposal",
            content=None,
            provenance={"kind": "checkpoint", "artifact_id": artifact["id"]},
        )

    with database.session(write=True) as db:
        db.execute(
            text("UPDATE artifact_versions SET content = :c WHERE id = :id"),
            {"c": "Tampered.", "id": artifact["id"]},
        )
    tampered = from_artifact("tampered")
    assert tampered.status_code == 409
    assert tampered.json()["error"]["code"] == "INPUT_INTEGRITY_ERROR"
    with database.session(write=True) as db:
        db.execute(
            text("UPDATE artifact_versions SET content = '', sha256 = :h WHERE id = :id"),
            {"h": sha256(""), "id": artifact["id"]},
        )
    assert from_artifact("empty").status_code == 422


def test_a_malformed_supporting_file_is_an_integrity_error(client, team, database):
    version = create_skill(client, team).json()["latest"]
    with database.session(write=True) as db:
        db.execute(
            text("UPDATE skill_versions SET files = :f WHERE id = :id"),
            {"f": '[{"path": "checklist.md"}]', "id": version["id"]},
        )
    response = client.get(f"/v1/skill-versions/{version['id']}", headers=team["bob"]["headers"])
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INPUT_INTEGRITY_ERROR"


def test_delivery_records_from_runners_keep_their_shape(client, team):
    task = create_request(client, team).json()["task"]
    runner = enroll(client, team)
    work = claim(client, runner)
    route = f"/v1/tasks/{task['id']}/attempts/{work['attempt']['id']}/result"
    for bad in ({"omitted": "everything"}, {"skills_included": [1, 2]}):
        payload = result_payload(work)
        payload["result"]["evidence"] = {**payload["result"].get("evidence", {}), **bad}
        assert client.post(route, headers=runner["headers"], json=payload).status_code == 422
    payload = result_payload(work)
    payload["result"]["evidence"] = {
        **payload["result"].get("evidence", {}),
        "omitted": [{"path": "skill:units@v1", "reason": "context_budget"}],
        "skills_included": [],
    }
    assert client.post(route, headers=runner["headers"], json=payload).status_code == 200


def test_skill_cli_checks_before_fetching_and_keeps_secrets_out_of_messages(
    client, team, http_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])
    monkeypatch.setenv("MARKOV_CLIENT_CONFIG_DIR", str(tmp_path / "cli"))
    runner = CliRunner()
    fetched: list[str] = []

    class Response:
        def __init__(self, status: int, chunks: list[bytes]) -> None:
            self.status_code, self.chunks = status, chunks
            self.is_success = 200 <= status < 300

        def iter_bytes(self):
            yield from self.chunks

        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *_: object) -> None:
            return None

    answers: list[Response] = []

    def fake_stream(method: str, url: str, **options: object) -> Response:
        fetched.append(url)
        return answers.pop(0)

    monkeypatch.setattr("markov.skill_cli.httpx.stream", fake_stream)

    def said(result) -> str:
        # `markov` prints a ClientError; the test runner keeps it as the exception.
        return result.output + str(result.exception or "")

    secret = "https://example.org/SKILL.md?token=s3cret"
    # Missing flags are reported before anything is fetched.
    missing = runner.invoke(app, ["skill", "import", secret])
    assert missing.exit_code != 0 and fetched == []
    with_credentials = runner.invoke(
        app, ["skill", "import", "https://user:pw@example.org/SKILL.md", "--skill", "x" * 32]
    )
    assert with_credentials.exit_code != 0 and fetched == []
    # A refused or oversized download names the address without its query string.
    answers.append(Response(403, []))
    refused = runner.invoke(app, ["skill", "import", secret, "--skill", "0" * 32])
    assert refused.exit_code != 0 and "HTTP 403" in said(refused)
    assert "s3cret" not in said(refused)
    answers.append(Response(200, [b"\xc3" + b"a" * 300000]))
    oversized = runner.invoke(app, ["skill", "import", secret, "--skill", "0" * 32])
    assert oversized.exit_code != 0 and "larger than a skill" in said(oversized)
    assert "s3cret" not in said(oversized)

    skill = create_skill(client, team, files=[{"path": "checklist.md", "content": "- Clock."}])
    skill = skill.json()
    answers.append(Response(200, [b"# Imported again\n"]))
    dropped = runner.invoke(
        app,
        ["skill", "import", secret, "--skill", skill["id"], "--drop-files", "--commit", "abc1234"],
    )
    assert dropped.exit_code == 0, dropped.output
    latest = client.get(f"/v1/skills/{skill['id']}", headers=team["bob"]["headers"]).json()
    assert latest["latest"]["files"] == [] and latest["latest"]["sequence"] == 2
    # Warnings go to stderr; stdout is one JSON document.
    import json

    assert json.loads(dropped.stdout)["sequence"] == 2
    assert "query string" in dropped.stderr

    [first] = [v["id"] for v in latest["versions"] if v["sequence"] == 1]
    shown = runner.invoke(app, ["skill", "show", "--version", first])
    assert shown.exit_code == 0 and json.loads(shown.stdout)["sequence"] == 1
    other = create_skill(client, team, handle="figures", title="Figures").json()
    mismatch = runner.invoke(app, ["skill", "show", other["id"], "--version", first])
    assert mismatch.exit_code != 0

    asked = runner.invoke(
        app,
        [
            "ask",
            "@alice-agent",
            "Check the units",
            "--workspace",
            team["workspace"]["id"],
            "--skill",
            "no-such-skill",
        ],
    )
    assert asked.exit_code != 0 and "not a skill in this project" in said(asked)
