"""`markov skill`: publish, import and bind a project's skills. Skill text is never executed."""

import json
import re
from pathlib import Path, PurePosixPath
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
import typer
from rich.console import Console

from markov.client import ClientError, MarkovClient
from markov.security import sha256
from markov.skills import MAX_CONTENT

app = typer.Typer(
    no_args_is_help=True,
    help="Publish, import and bind project skills: methods agents receive as text.",
)
console = Console()
# Warnings go to stderr, so JSON output stays parseable in a pipe.
notice = Console(stderr=True)
GITHUB_BLOB = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/blob/([^/]+)/(.+)$")
COMMIT = re.compile(r"^[0-9a-f]{7,40}$")


def output(data: Any) -> None:
    console.print_json(json.dumps(data, ensure_ascii=False))


def read_text(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ClientError(f"Cannot read {path} as UTF-8 text.") from error
    if len(text) > MAX_CONTENT:
        raise ClientError(f"{path} is larger than a skill file may be ({MAX_CONTENT} characters).")
    return text


def supporting(
    attach: list[Path] | None, carried: list[dict[str, Any]] | None = None
) -> list[dict[str, str]]:
    """The previous version's files, with attached files added or replaced by path."""
    files = {f["path"]: {"path": f["path"], "content": f["content"]} for f in carried or []}
    for path in attach or []:
        name = PurePosixPath(path.as_posix())
        if path.is_absolute() or name.is_absolute() or ".." in name.parts or ":" in str(name):
            raise ClientError(f"Attach supporting files by relative path: {path}")
        files[str(name)] = {"path": str(name), "content": read_text(path)}
    return list(files.values())


def fetch(url: str, commit: str | None) -> tuple[str, dict[str, Any]]:
    """Fetch skill text on this computer; the server only records where it came from."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ClientError("Import skills from an HTTPS address.")
    if parts.username or parts.password:
        raise ClientError("Remove the credentials from the address; it is shown to the project.")
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url):
        raise ClientError("The address contains spaces or control characters.")
    # A query string can hold an access token, and the source is shown to the project. Only
    # this form appears in messages, too.
    recorded = parts._replace(query="", fragment="").geturl()
    raw = url
    blob = GITHUB_BLOB.match(url)
    if blob:
        owner, repository, ref, path = blob.groups()
        raw = f"https://raw.githubusercontent.com/{owner}/{repository}/{ref}/{path}"
        if not commit and COMMIT.match(ref):
            commit = ref
    too_large = ClientError(f"{recorded} is larger than a skill may be ({MAX_CONTENT} characters).")
    try:
        # No redirects: the address that is recorded is the address that was read.
        with httpx.stream("GET", raw, timeout=30, follow_redirects=False) as response:
            if not response.is_success:
                raise ClientError(f"Cannot import {recorded}: HTTP {response.status_code}.")
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > MAX_CONTENT * 4:
                    raise too_large
        text = bytes(body).decode("utf-8")
    except httpx.HTTPError as error:
        # The error's own text can repeat the full address, query string included.
        raise ClientError(f"Cannot reach {parts.hostname}: {type(error).__name__}.") from None
    except UnicodeDecodeError:
        raise ClientError(f"{recorded} is not UTF-8 text.") from None
    if len(text) > MAX_CONTENT:
        raise too_large
    if recorded != url:
        notice.print("[yellow]The query string and fragment were not recorded.[/yellow]")
    provenance: dict[str, Any] = {
        "kind": "imported",
        "source_url": recorded,
        "sha256": sha256(text),
    }
    if commit:
        provenance["commit"] = commit
    else:
        notice.print(
            "[yellow]No commit was recorded; the source can change. Use --commit or a URL "
            "that names one.[/yellow]"
        )
    return text, provenance


def latest(client: MarkovClient, skill: str) -> dict[str, Any]:
    current = client.get(f"/skills/{skill}")["latest"]
    if not current:
        raise ClientError("This skill has no published version.")
    return dict(current)


def review_source(task: str | None) -> dict[str, Any]:
    return {"provenance": {"kind": "review", "task_id": task}} if task else {}


@app.command("list")
def list_skills(project: Annotated[str, typer.Option("--project")]) -> None:
    """List the project's skills and their latest versions."""
    with MarkovClient() as client:
        output(client.get(f"/projects/{project}/skills"))


@app.command("show")
def show(
    skill: Annotated[str | None, typer.Argument(help="The skill's ID.")] = None,
    version: Annotated[
        str | None, typer.Option("--version", help="An exact version ID, as in a task manifest.")
    ] = None,
) -> None:
    """Show a skill, its latest SKILL.md text and its version history, or one exact version."""
    if not (skill or version):
        raise ClientError("Name a skill, or an exact version with --version.")
    with MarkovClient() as client:
        if not version:
            output(client.get(f"/skills/{skill}"))
            return
        exact = client.get(f"/skill-versions/{version}")
        if skill and exact["skill_id"] != skill:
            raise ClientError(f"{version} is not a version of {skill}.")
        output(exact)


@app.command("create")
def create(
    project: Annotated[str, typer.Option("--project")],
    handle: Annotated[str, typer.Option()],
    title: Annotated[str, typer.Option()],
    file: Annotated[Path, typer.Option("--file", help="The SKILL.md text.")],
    description: str = "",
    attach: Annotated[
        list[Path] | None, typer.Option("--attach", help="A supporting text file; repeatable.")
    ] = None,
    from_review: Annotated[
        str | None,
        typer.Option(
            "--from-review", help="Record that this text comes from your review of a task."
        ),
    ] = None,
) -> None:
    """Create a skill in a project, with its first version. You become its owner."""
    data = {
        "handle": handle,
        "title": title,
        "description": description,
        "content": read_text(file),
        "files": supporting(attach),
        **review_source(from_review),
    }
    with MarkovClient() as client:
        output(client.post(f"/projects/{project}/skills", data))


@app.command("publish")
def publish(
    skill: str,
    file: Annotated[Path, typer.Option("--file", help="The new SKILL.md text.")],
    attach: Annotated[
        list[Path] | None,
        typer.Option(
            "--attach",
            help="A supporting text file; repeatable. The previous version's files are kept.",
        ),
    ] = None,
    drop_files: Annotated[
        bool, typer.Option("--drop-files", help="Do not keep the previous version's files.")
    ] = False,
    from_review: Annotated[
        str | None,
        typer.Option(
            "--from-review", help="Record that this text comes from your review of a task."
        ),
    ] = None,
) -> None:
    """Publish a new version from the latest one. Earlier versions never change."""
    with MarkovClient() as client:
        current = latest(client, skill)
        data = {
            "supersedes_id": current["id"],
            "content": read_text(file),
            "files": supporting(attach, None if drop_files else current["files"]),
            **review_source(from_review),
        }
        output(client.post(f"/skills/{skill}/versions", data))


@app.command("import")
def import_skill(
    url: str,
    project: Annotated[str | None, typer.Option("--project")] = None,
    handle: str | None = None,
    title: str | None = None,
    skill: Annotated[
        str | None, typer.Option("--skill", help="Publish as a new version of this skill.")
    ] = None,
    commit: Annotated[
        str | None, typer.Option(help="The source commit, when the URL does not name one.")
    ] = None,
    drop_files: Annotated[
        bool,
        typer.Option("--drop-files", help="With --skill: do not keep the previous files."),
    ] = False,
) -> None:
    """Import SKILL.md text from an HTTPS URL, recording its source, commit and hash."""
    if not skill and not (project and handle and title):
        raise ClientError("Give --project, --handle and --title, or --skill for a new version.")
    text, provenance = fetch(url, commit)
    with MarkovClient() as client:
        if skill:
            current = latest(client, skill)
            data: dict[str, Any] = {
                "supersedes_id": current["id"],
                "content": text,
                "files": supporting(None, None if drop_files else current["files"]),
                "provenance": provenance,
            }
            output(client.post(f"/skills/{skill}/versions", data))
            return
        data = {"handle": handle, "title": title, "content": text, "provenance": provenance}
        output(client.post(f"/projects/{project}/skills", data))


@app.command("bind")
def bind(
    agent: Annotated[str, typer.Option("--agent")],
    skill: Annotated[str, typer.Option("--skill")],
    version: Annotated[
        str | None, typer.Option(help="Pin this version; otherwise each task takes the latest.")
    ] = None,
    required: Annotated[
        bool, typer.Option(help="Fail a task visibly when the skill does not fit its context.")
    ] = False,
) -> None:
    """Bind a skill to your agent. Only the agent's owner can."""
    with MarkovClient() as client:
        current = client.get(f"/agents/{agent}/skills")
        bindings = [
            {"skill_id": b["skill_id"], "version_id": b["version_id"], "required": b["required"]}
            for b in current
            if b["skill_id"] != skill
        ]
        bindings.append({"skill_id": skill, "version_id": version, "required": required})
        output(client.call("PUT", f"/agents/{agent}/skills", {"bindings": bindings}))


@app.command("unbind")
def unbind(
    agent: Annotated[str, typer.Option("--agent")],
    skill: Annotated[str, typer.Option("--skill")],
) -> None:
    """Remove a skill from your agent. Tasks already created keep the versions they froze."""
    with MarkovClient() as client:
        current = client.get(f"/agents/{agent}/skills")
        bindings = [
            {"skill_id": b["skill_id"], "version_id": b["version_id"], "required": b["required"]}
            for b in current
            if b["skill_id"] != skill
        ]
        output(client.call("PUT", f"/agents/{agent}/skills", {"bindings": bindings}))
