"""Human and connector entry points for the same collaboration API."""

import asyncio
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import time
import uuid
import webbrowser
from pathlib import Path
from typing import Annotated, Any

import httpx
import typer
from dotenv import set_key
from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table
from sqlalchemy.engine import make_url

from markov import __version__
from markov.capture import CaptureError, capture_snapshot
from markov.client import (
    ClientError,
    MarkovClient,
    config_dir,
    read_private_json,
    write_private_json,
)
from markov.config import get_settings
from markov.db import Database
from markov.errors import Problem
from markov.migration import upgrade_database
from markov.runner import load_recipes, run_profile
from markov.schemas import Snapshot
from markov.seed import seed_demo
from markov.snapshots import prepare_snapshot
from markov.worker import HostedWorker

app = typer.Typer(
    no_args_is_help=True,
    help="Markov — move work, not messages.",
    pretty_exceptions_show_locals=False,
)
checkpoint_app = typer.Typer(
    no_args_is_help=True, help="Preview and publish selected, uncommitted text files."
)
runner_app = typer.Typer(
    no_args_is_help=True, help="Enroll and run an outbound-only execution endpoint."
)
task_app = typer.Typer(
    no_args_is_help=True, help="Inspect, approve, cancel, or reconcile delegated work."
)
agent_app = typer.Typer(no_args_is_help=True, help="Create stable personal agent identities.")
workspace_app = typer.Typer(
    no_args_is_help=True, help="Create and inspect collaborative explorations."
)
app.add_typer(checkpoint_app, name="checkpoint")
app.add_typer(runner_app, name="runner")
app.add_typer(task_app, name="task")
app.add_typer(agent_app, name="agent")
app.add_typer(workspace_app, name="workspace")
console = Console(highlight=False)


def output(data: Any) -> None:
    console.print_json(json.dumps(data, ensure_ascii=False))


@app.callback(invoke_without_command=True)
def options(version: Annotated[bool, typer.Option("--version", is_eager=True)] = False) -> None:
    if version:
        console.print(f"Markov {__version__}")
        raise typer.Exit()


@app.command()
def init(
    demo: Annotated[
        bool, typer.Option(help="Create an opt-in example team and two agents.")
    ] = False,
) -> None:
    """Create local configuration, apply migrations, and optionally seed a demo."""
    env = Path(".env")
    if not env.exists():
        example = Path(".env.example")
        content = (
            example.read_text(encoding="utf-8")
            if example.exists()
            else "MARKOV_DATABASE_URL=sqlite:///.markov/markov.db\nMARKOV_MODEL_BASE_URL=http://localhost:11445/v1\nMARKOV_MODEL_NAME=muse-spark-bf16\nMARKOV_DEMO_ENABLED=false\n"
        )
        env.write_text(content, encoding="utf-8")
    os.chmod(env, 0o600)
    if demo:
        set_key(str(env), "MARKOV_DEMO_ENABLED", "true", quote_mode="never")
    get_settings.cache_clear()
    settings = get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    database = Database(settings.database_url)
    try:
        upgrade_database(database.engine)
        parsed = make_url(settings.database_url)
        if (
            parsed.get_backend_name() == "sqlite"
            and parsed.database
            and Path(parsed.database).exists()
        ):
            os.chmod(parsed.database, 0o600)
        if demo:
            result = seed_demo(database, settings)
            console.print(
                f"[green]Demo {result['status']}.[/green] Project: {result['project_id']}"
            )
    finally:
        database.close()
    console.print("[green]Markov is initialized.[/green] Start with: uv run markov serve")


@app.command()
def serve(host: str | None = None, port: int | None = None, reload: bool = False) -> None:
    """Serve the built web app and API, with the optional embedded hosted worker."""
    import uvicorn

    settings = get_settings()
    console.print(f"[green]Markov[/green] → http://{host or settings.host}:{port or settings.port}")
    uvicorn.run(
        "markov.main:app",
        host=host or settings.host,
        port=port or settings.port,
        reload=reload,
        access_log=False,
    )


@app.command()
def up(demo: bool = False, rebuild: bool = False) -> None:
    """One-command local startup: initialize, build the frontend if needed, serve."""
    init(demo=demo)
    web = Path(__file__).resolve().parents[2] / "web"
    if not (web / "dist" / "index.html").exists() or rebuild:
        if not shutil.which("npm") or not (web / "package.json").exists():
            raise ClientError(
                "Run this command from a cloned repository with Node 22.12+ or 24 LTS installed. No sudo is required."
            )
        subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=web, check=True)
        subprocess.run(["npm", "run", "build"], cwd=web, check=True)
    serve()


@app.command()
def migrate() -> None:
    """Apply the explicit database migration chain."""
    database = Database(get_settings().database_url)
    try:
        upgrade_database(database.engine)
    finally:
        database.close()
    console.print("[green]Database is at the latest revision.[/green]")


@app.command()
def seed(
    demo: Annotated[
        bool, typer.Option(help="Required: create explicitly labeled example data.")
    ] = False,
) -> None:
    """Seed the optional demo. Existing example data is never overwritten."""
    if not demo:
        raise ClientError("Use --demo and enable MARKOV_DEMO_ENABLED, or run `markov init --demo`.")
    settings = get_settings()
    database = Database(settings.database_url)
    try:
        upgrade_database(database.engine)
        output(seed_demo(database, settings))
    finally:
        database.close()


@app.command()
def worker() -> None:
    """Run hosted analysis and lease recovery as a separate process."""
    settings = get_settings()
    database = Database(settings.database_url)
    upgrade_database(database.engine)
    try:
        asyncio.run(HostedWorker(database, settings).run())
    finally:
        database.close()


@app.command()
def login(
    url: str | None = None,
    token: Annotated[
        str | None,
        typer.Option(
            envvar="MARKOV_TOKEN", help="Use an existing API token instead of browser pairing."
        ),
    ] = None,
    no_browser: bool = False,
) -> None:
    """Sign in with a browser-approved device code; no remote password copying."""
    with MarkovClient(url=url, token=token or "not-yet-authorized") as client:
        if token:
            me = client.get("/me")
        else:
            started = client.post("/auth/device/start", {"name": f"CLI on {platform.node()}"})
            console.print(f"Open [bold]{started['verification_uri']}[/bold]")
            console.print(f"Enter code: [bold green]{started['user_code']}[/bold green]")
            if not no_browser:
                webbrowser.open(started["verification_uri"])
            deadline = time.monotonic() + started["expires_in"]
            while time.monotonic() < deadline:
                time.sleep(started["interval"])
                state = client.post("/auth/device/token", {"device_code": started["device_code"]})
                if state["status"] == "approved":
                    token = state["token"]
                    break
            if not token:
                raise ClientError("Device authorization expired. Run login again.")
            client.http.headers["Authorization"] = f"Bearer {token}"
            me = client.get("/me")
        write_private_json(config_dir() / "client.json", {"url": client.url, "token": token})
        console.print(
            f"[green]Connected[/green] as @{me['user']['handle']}. Credentials stored privately in {config_dir()}."
        )


@app.command()
def logout() -> None:
    """Revoke the CLI credential and remove the local login file."""
    with MarkovClient() as client:
        client.post("/auth/logout")
    (config_dir() / "client.json").unlink(missing_ok=True)
    console.print("Signed out. Runner credentials are managed separately.")


@app.command()
def projects() -> None:
    """List projects your current identity can access."""
    with MarkovClient() as client:
        output(client.get("/projects"))


@app.command()
def inbox() -> None:
    """Read your own and your agents' durable inboxes."""
    with MarkovClient() as client:
        output(client.get("/inbox"))


@workspace_app.command("list")
def list_workspaces(project: Annotated[str, typer.Option("--project")]) -> None:
    with MarkovClient() as client:
        output(client.get(f"/projects/{project}")["workspaces"])


@workspace_app.command("show")
def show_workspace(workspace_id: str) -> None:
    with MarkovClient() as client:
        output(client.get(f"/workspaces/{workspace_id}"))


@workspace_app.command("create")
def create_workspace(
    project: Annotated[str, typer.Option("--project")],
    title: Annotated[str, typer.Option()],
    goal: Annotated[str, typer.Option()],
    private: bool = False,
) -> None:
    with MarkovClient() as client:
        output(
            client.post(
                f"/projects/{project}/workspaces",
                {
                    "title": title,
                    "goal": goal,
                    "visibility": "restricted" if private else "project",
                },
            )
        )


@agent_app.command("create")
def create_agent(
    project: Annotated[str, typer.Option("--project")],
    name: Annotated[str, typer.Option()],
    handle: Annotated[str, typer.Option()],
    connector: bool = False,
    manual: bool = False,
) -> None:
    with MarkovClient() as client:
        output(
            client.post(
                "/agents",
                {
                    "project_id": project,
                    "name": name,
                    "handle": handle.lstrip("@"),
                    "execution_mode": "connector" if connector else "hosted",
                    "policy": "manual" if manual else "auto",
                },
            )
        )


@app.command()
def ask(
    agent: str,
    question: str,
    workspace: Annotated[str, typer.Option("--workspace", "-w")],
    checkpoint: str | None = None,
    peer: str | None = None,
    wait: bool = False,
    acceptance: Annotated[
        list[str] | None,
        typer.Option(
            "--acceptance", help="Observable completion condition; repeat up to 12 times."
        ),
    ] = None,
) -> None:
    """Address an agent directly, using a fixed checkpoint and a bounded task."""
    with MarkovClient() as client:
        result = client.ask(
            workspace,
            agent,
            question,
            checkpoint_id=checkpoint,
            peer=peer,
            acceptance_criteria=acceptance,
        )
        task = result["task"]
        console.print(
            f"[green]Handed off[/green] → task {task['id']} · c{task['checkpoint_sequence']} · {task['status']}"
        )
        if wait:
            wait_task(client, task["id"])
        else:
            output(result)


@app.command("request")
def request_work(
    body: str,
    to: Annotated[str, typer.Option("--to")],
    workspace: Annotated[str, typer.Option("--workspace", "-w")],
    kind: str = "clarification",
    title: str | None = None,
    checkpoint: str | None = None,
    runner: str | None = None,
    recipe: str | None = None,
    acceptance: Annotated[
        list[str] | None,
        typer.Option(
            "--acceptance", help="Agent task completion condition; repeat up to 12 times."
        ),
    ] = None,
) -> None:
    """Ask a person for judgment, or an agent for a named experiment."""
    with MarkovClient() as client:
        state = client.get(f"/workspaces/{workspace}")
        target = next(
            (p for p in state["principals"] if p["id"] == to or p["handle"] == to.lstrip("@")), None
        )
        if not target:
            raise ClientError("The addressed participant is not in this exploration.")
        data: dict[str, Any] = {
            "title": title or body.splitlines()[0][:160],
            "body": body,
            "checkpoint_id": checkpoint or state["workspace"]["current_checkpoint_id"],
            "target_kind": target["kind"],
            "target_id": target["id"],
            "kind": kind,
        }
        if acceptance:
            data["acceptance_criteria"] = acceptance
        if runner:
            data["runner_id"] = runner
        if recipe:
            data["recipe_id"] = recipe
        output(client.post(f"/workspaces/{workspace}/requests", data, key=str(uuid.uuid4())))


@app.command()
def say(message: str, workspace: Annotated[str, typer.Option("--workspace", "-w")]) -> None:
    """Share a message. @mentions notify and never execute work implicitly."""
    with MarkovClient() as client:
        state = client.get(f"/workspaces/{workspace}")
        output(
            client.post(
                f"/workspaces/{workspace}/messages",
                {"body": message, "checkpoint_id": state["workspace"]["current_checkpoint_id"]},
                key=str(uuid.uuid4()),
            )
        )


def wait_task(client: MarkovClient, task_id: str, timeout: int = 1800) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = client.get(f"/tasks/{task_id}")
        if task["status"] not in {"queued", "running", "cancellation_requested"}:
            output(
                {
                    "id": task_id,
                    "status": task["status"],
                    "evidence": task.get("evidence"),
                    "error": task.get("error"),
                }
            )
            if task.get("result"):
                console.print(Markdown(task["result"]["summary"]))
            return
        time.sleep(3)
    raise ClientError("Stopped waiting; the task remains tracked on the platform.")


@task_app.command("status")
def task_status(task_id: str, wait: bool = False) -> None:
    with MarkovClient() as client:
        if wait:
            wait_task(client, task_id)
        else:
            output(client.get(f"/tasks/{task_id}"))


@task_app.command("approve")
def task_approve(
    task_id: str, yes: Annotated[bool, typer.Option("--yes", "-y")] = False, note: str = ""
) -> None:
    with MarkovClient() as client:
        task = client.get(f"/tasks/{task_id}")
        if not task.get("approval") or task["status"] != "approval_required":
            raise ClientError("This task has no pending approval.")
        output(
            {
                "title": task["title"],
                "operation": task["manifest"]["operation"],
                "inputs": task["manifest"]["inputs"],
                "acceptance_criteria": task["manifest"].get("acceptance_criteria", []),
                "limits": task["manifest"]["limits"],
                "manifest_sha256": task["manifest_sha256"],
            }
        )
        if not yes and not typer.confirm("Approve this exact action and input manifest?"):
            raise typer.Exit()
        output(
            client.post(
                f"/approvals/{task['approval']['id']}/resolve",
                {"approved": True, "manifest_sha256": task["manifest_sha256"], "note": note},
            )
        )


@task_app.command("cancel")
def task_cancel(task_id: str) -> None:
    with MarkovClient() as client:
        output(client.post(f"/tasks/{task_id}/cancel"))


@task_app.command("reconcile")
def task_reconcile(
    task_id: str, outcome: Annotated[str, typer.Option()], note: Annotated[str, typer.Option()]
) -> None:
    with MarkovClient() as client:
        output(client.post(f"/tasks/{task_id}/reconcile", {"outcome": outcome, "note": note}))


@checkpoint_app.command("preview")
def checkpoint_preview(
    title: Annotated[str, typer.Option()],
    summary: Annotated[str, typer.Option()],
    root: Path = Path("."),
    file: Annotated[
        list[str] | None,
        typer.Option(
            "--file", "-f", help="Explicit relative path; repeat for every included file."
        ),
    ] = None,
    delete: Annotated[list[str] | None, typer.Option("--delete")] = None,
    out: Path = Path(".markov/snapshot.json"),
) -> None:
    """Capture locally. Nothing is uploaded by this command."""
    snapshot = capture_snapshot(
        root, file or [], title=title, summary=summary, deleted_paths=delete
    )
    _, manifest, warnings = prepare_snapshot(snapshot, get_settings())
    write_private_json(out, snapshot.model_dump())
    table = Table(title="Selected snapshot — local preview")
    for column in ["Path", "Bytes", "SHA-256"]:
        table.add_column(column)
    for selected in manifest["files"]:
        table.add_row(selected["path"], str(selected["size"]), selected["sha256"][:16])
    console.print(table)
    for warning in warnings:
        console.print(warning, style="yellow", markup=False)
    console.print(f"Saved private preview: {out}. Inspect it before `markov checkpoint publish`.")


@checkpoint_app.command("publish")
def checkpoint_publish(
    workspace: Annotated[str, typer.Option("--workspace", "-w")],
    preview: Path = Path(".markov/snapshot.json"),
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
    acknowledge_warnings: bool = False,
) -> None:
    """Preview the audience, then explicitly publish an immutable checkpoint."""
    snapshot = Snapshot.model_validate(read_private_json(preview))
    with MarkovClient() as client:
        state = client.get(f"/workspaces/{workspace}")
        if snapshot.base_checkpoint_id is None:
            snapshot.base_checkpoint_id = state["workspace"]["current_checkpoint_id"]
        console.print(f"Exploration: {state['workspace']['title']}", markup=False)
        console.print(
            f"Audience: {state['workspace']['visibility']}; {len(snapshot.files)} explicitly selected file(s)."
        )
        if not yes and not typer.confirm("Upload this preview for review and publication?"):
            raise typer.Exit()
        data = client.post(f"/workspaces/{workspace}/checkpoint-drafts", snapshot.model_dump())
        output(
            {
                "manifest": data["manifest"],
                "warnings": data["warnings"],
                "sha256": data["draft"]["manifest_sha256"],
            }
        )
        if data["warnings"] and not acknowledge_warnings:
            raise ClientError(
                "Publication paused. Review the local content and rerun with --acknowledge-warnings if sharing is intended."
            )
        if not yes and not typer.confirm("Publish this exact checkpoint to that audience?"):
            raise typer.Exit()
        output(
            client.post(
                f"/checkpoint-drafts/{data['draft']['id']}/publish",
                {
                    "manifest_sha256": data["draft"]["manifest_sha256"],
                    "acknowledge_warnings": acknowledge_warnings,
                },
            )
        )


@runner_app.command("enroll")
def enroll_runner(
    agent: str | None = None,
    enrollment_token: Annotated[str | None, typer.Option(envvar="MARKOV_ENROLLMENT_TOKEN")] = None,
    url: str | None = None,
    name: str | None = None,
    recipes: Path | None = None,
    profile: Path | None = None,
) -> None:
    """Bind this machine to an agent using a one-use owner authorization."""
    target = profile or config_dir() / "runner.json"
    if target.exists():
        raise ClientError(
            f"A runner profile already exists at {target}. Use --profile with a new path to preserve it."
        )
    definitions = load_recipes(recipes) if recipes else []
    with MarkovClient(url=url) as client:
        if not enrollment_token:
            if not agent:
                raise ClientError(
                    "Specify --agent after login, or --enrollment-token from the web UI."
                )
            enrollment_token = client.post(f"/agents/{agent}/enrollments")["enrollment_token"]
        enrolled = client.post(
            "/runners/enroll",
            {
                "enrollment_token": enrollment_token,
                "name": name or platform.node() or "My runner",
                "platform": f"{platform.system()} {platform.machine()}",
                "adapter": "recipes" if recipes else "openai",
                "recipes": definitions,
            },
        )
        write_private_json(
            target,
            {
                "url": client.url,
                "runner_id": enrolled["runner"]["id"],
                "token": enrolled["token"],
                "recipes": definitions,
                "expires_at": enrolled["expires_at"],
            },
        )
        console.print(f"[green]Runner enrolled.[/green] ID: {enrolled['runner']['id']}")
        console.print(f"Private profile: {target}\nStart: markov runner start --profile {target}")


@runner_app.command("start")
def start_runner(profile: Path | None = None, once: bool = False) -> None:
    """Receive one task at a time. Runs only the enrolled adapter and recipes."""
    run_profile(profile, once=once)


@runner_app.command("revoke")
def revoke_runner(runner_id: str) -> None:
    with MarkovClient() as client:
        output(client.post(f"/runners/{runner_id}/revoke"))


@runner_app.command("retry-result")
def retry_result(attempt_id: str, profile: Path | None = None) -> None:
    """Retry a stored result upload, never re-execute its command."""
    data = read_private_json(config_dir() / "runner-outbox" / f"{attempt_id}.json")
    saved = read_private_json(profile or config_dir() / "runner.json")
    if not data or not saved or data["runner_id"] != saved["runner_id"]:
        raise ClientError("No matching stored result and runner profile were found.")
    with MarkovClient(url=saved["url"], token=saved["token"], source="runner") as client:
        output(client.post(data["route"], data["payload"]))
    (config_dir() / "runner-outbox" / f"{attempt_id}.json").unlink()


@app.command()
def mcp() -> None:
    """Expose authenticated collaboration tools over MCP stdio."""
    from markov.mcp_server import server

    server.run(transport="stdio")


@app.command()
def doctor() -> None:
    """Inspect local configuration and probe the configured model catalog."""
    settings = get_settings()
    console.print(f"Python {platform.python_version()} · Markov {__version__}")
    console.print(f"Model: {settings.model_name} ({settings.model_provider})")
    console.print(f"Storage: {make_url(settings.database_url).get_backend_name()}")
    if settings.model_provider == "mock":
        console.print("Deterministic mock adapter enabled; no real model call will be made.")
        return
    headers = (
        {"Authorization": f"Bearer {settings.model_api_key}"} if settings.model_api_key else {}
    )
    try:
        response = httpx.get(
            settings.model_base_url.rstrip("/") + "/models",
            headers=headers,
            timeout=15,
            trust_env=False,
        )
        response.raise_for_status()
        available = any(
            model["id"] == settings.model_name for model in response.json().get("data", [])
        )
        console.print(
            "[green]Configured model is available.[/green]"
            if available
            else "Endpoint reachable; the model was not listed in its catalog."
        )
    except (httpx.HTTPError, ValueError) as error:
        raise ClientError(
            "Cannot read the model catalog. Check MARKOV_MODEL_BASE_URL and credentials."
        ) from error


@app.command()
def backup(out: Path = Path("backups")) -> None:
    """Create a consistent SQLite backup, including all artifact contents."""
    parsed = make_url(get_settings().database_url)
    if (
        parsed.get_backend_name() != "sqlite"
        or not parsed.database
        or not Path(parsed.database).is_file()
    ):
        raise ClientError(
            "This command needs a file-backed SQLite database. Use pg_dump for PostgreSQL."
        )
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = out / f"markov-{time.strftime('%Y%m%d-%H%M%S')}.sqlite3"
    if target.exists():
        raise ClientError(
            "A backup with this timestamp already exists. Choose another output directory."
        )
    with (
        sqlite3.connect(f"file:{Path(parsed.database).resolve()}?mode=ro", uri=True) as source,
        sqlite3.connect(target) as destination,
    ):
        source.backup(destination)
        if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ClientError("Backup integrity check failed.")
    os.chmod(target, 0o600)
    console.print(f"[green]Consistent backup created and checked:[/green] {target}")


@app.command("export-api")
def export_api(out: Path = Path("docs/openapi.json")) -> None:
    """Export the generated, versioned HTTP contract."""
    from markov.main import app as api_app

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(api_app.openapi(), indent=2) + "\n", encoding="utf-8")
    console.print(f"OpenAPI contract: {out}")


def main() -> None:
    try:
        app()
    except (ClientError, CaptureError, Problem, ValueError) as error:
        console.print(f"Error: {error}", style="red", markup=False)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        console.print("Stopped. Work already submitted remains tracked in Markov.")
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
