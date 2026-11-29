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
    assert create_skill(client, team).status_code == 409

    second = publish(client, team, skill, first["id"])
    assert second.status_code == 201, second.text
    assert second.json()["sequence"] == 2 and second.json()["supersedes_id"] == first["id"]
    # A retry of the same publication returns it; a stale one is refused.
    assert publish(client, team, skill, first["id"]).json()["id"] == second.json()["id"]
    stale = publish(client, team, skill, first["id"], content="Something else.")
    assert stale.status_code == 409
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
        content = b"# Imported units\n"

        def raise_for_status(self) -> None:
            return None

    def fake_get(url: str, **_: object) -> Response:
        fetched.append(url)
        return Response()

    monkeypatch.setattr("markov.skill_cli.httpx.get", fake_get)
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
