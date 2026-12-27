"""Human and connector entry points for the same collaboration API."""

import asyncio
import difflib
import json
import math
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import time
import uuid
import webbrowser
from decimal import ROUND_FLOOR, Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

import httpx
import typer
from dotenv import set_key
from pydantic import ValidationError
from pydantic_settings import SettingsError
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.table import Table
from rich.text import Text
from sqlalchemy.engine import make_url

from markov import __version__
from markov.access import (
    DEFAULT_PORTS,
    LOOPBACK_HOSTS,
    PortInUse,
    bare_host,
    bind_listener,
    browser_url,
    free_port_near,
    local_profile_overrides,
    port_in_use,
    remote_session,
    tunnel_command,
    url_host,
)
from markov.acp import load_acp_profiles, mark_acp_profile_ready, run_version_probe
from markov.acp_contract import ACP_OPERATIONS, acp_profile_hash
from markov.brief_cli import brief as brief_command
from markov.capture import CaptureError, capture_snapshot
from markov.client import (
    ClientError,
    MarkovClient,
    config_dir,
    read_private_json,
    write_private_json,
)
from markov.comment_cli import app as comment_app
from markov.config import Settings, format_settings_error, get_settings
from markov.db import Database
from markov.drift import describe
from markov.errors import Problem
from markov.git_refs import inspect_local_git
from markov.migration import upgrade_database
from markov.runner import load_recipes, run_profile
from markov.schemas import FleetDelegationCreate, FleetPolicy, Snapshot
from markov.seed import seed_demo
from markov.session_cli import app as session_app
from markov.share_cli import app as share_app
from markov.skill_cli import app as skill_app
from markov.slack_cli import app as slack_app
from markov.snapshots import prepare_snapshot
from markov.standing_cli import app as standing_app
from markov.studio_cli import app as studio_app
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
agent_app = typer.Typer(
    no_args_is_help=True, help="Create, audit, and suspend stable personal agent identities."
)
project_app = typer.Typer(
    no_args_is_help=True, help="Inspect project outcomes and trigger emergency governance controls."
)
fleet_app = typer.Typer(
    no_args_is_help=True,
    help="Group your agents, inspect shared results, and delegate bounded work.",
)
workspace_app = typer.Typer(
    no_args_is_help=True, help="Create and inspect collaborative explorations."
)
app.add_typer(checkpoint_app, name="checkpoint")
app.add_typer(runner_app, name="runner")
app.add_typer(task_app, name="task")
app.add_typer(agent_app, name="agent")
app.add_typer(project_app, name="project")
app.add_typer(fleet_app, name="fleet")
app.add_typer(workspace_app, name="workspace")
app.add_typer(studio_app, name="studio")
app.add_typer(skill_app, name="skill")
app.add_typer(standing_app, name="standing")
app.add_typer(comment_app, name="comment")
app.add_typer(share_app, name="share")
app.add_typer(slack_app, name="slack")
app.add_typer(session_app, name="session")
app.command("brief")(brief_command)
console = Console(highlight=False)


def output(data: Any) -> None:
    console.print_json(json.dumps(data, ensure_ascii=False))


def _load_settings() -> Settings:
    """Load Settings and format any configuration errors without echoing secret values."""
    try:
        return get_settings()
    except ValidationError as error:
        raise ClientError(f"Invalid configuration: {format_settings_error(error)}") from None
    except SettingsError as error:
        cause = type(error.__cause__).__name__ if error.__cause__ else "parse error"
        raise ClientError(
            f"Invalid configuration: could not parse environment or .env setting ({cause}). "
            "Check MARKOV_MODEL_PROFILES JSON syntax."
        ) from None


@app.callback(invoke_without_command=True)
def options(version: Annotated[bool, typer.Option("--version", is_eager=True)] = False) -> None:
    if version:
        console.print(f"Markov {__version__}")
        raise typer.Exit()


DemoOption = Annotated[
    bool | None,
    typer.Option(
        "--demo/--no-demo",
        help="Turn the password-free demo entrance on (seeding example work) or off. "
        "Default: leave it as configured.",
    ),
]


@app.command()
def init(demo: DemoOption = None) -> None:
    """Create local configuration, apply migrations, and optionally seed a demo."""
    initialize(demo)
    console.print("[green]Markov is initialized.[/green] Start with: uv run markov serve")


def initialize(demo: bool | None) -> None:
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
    if demo is not None:
        set_key(str(env), "MARKOV_DEMO_ENABLED", "true" if demo else "false", quote_mode="never")
    get_settings.cache_clear()
    settings = _load_settings()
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
        if demo or (demo is None and settings.demo_enabled):
            # Idempotent: a demo enabled in .env always has its example work.
            result = seed_demo(database, settings)
            console.print(
                f"[green]Demo {result['status'].replace('_', ' ')}.[/green] "
                f"Project: {result['project_id']}"
            )
    finally:
        database.close()


HostOption = Annotated[
    str | None, typer.Option(help="Interface to bind. Default: MARKOV_HOST (127.0.0.1).")
]
PortOption = Annotated[
    int | None,
    typer.Option(help="Port to serve. Default: MARKOV_PORT (8000). Pick another if it is taken."),
]


def port_message(host: str, port: int) -> str:
    free = free_port_near(host, port)
    choice = f"--port {free}" if free else "--port"
    return (
        f"Port {port} is already in use on this machine, by another Markov server or "
        f"another person's service. Choose a free port with {choice}."
    )


def public_url(url: str) -> str:
    """A URL without credentials or query parameters, safe to print."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, "", ""))


def model_status(settings: Settings, timeout: float = 3) -> str:
    """'available', 'unlisted' (endpoint answers without this model) or 'unreachable'."""
    headers = (
        {"Authorization": f"Bearer {settings.model_api_key}"} if settings.model_api_key else {}
    )
    try:
        response = httpx.get(
            settings.model_base_url.rstrip("/") + "/models",
            headers=headers,
            timeout=timeout,
            trust_env=False,
        )
        response.raise_for_status()
        models = {model.get("id") for model in response.json().get("data", [])}
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError, TypeError):
        return "unreachable"
    return "available" if settings.model_name in models else "unlisted"


def access_notes(settings: Settings, port: int, url: str) -> list[str]:
    """Situations in which the printed address is not the whole story."""
    notes = []
    app = urlsplit(settings.app_url)
    try:
        app_port = app.port or DEFAULT_PORTS.get(app.scheme)
    except ValueError:
        app_port = None
    if app.hostname in LOOPBACK_HOSTS and app_port != port:
        notes.append(
            f"Sign-in and device-login links use MARKOV_APP_URL={public_url(settings.app_url)}, "
            f"not this port. Keep it only if a proxy or tunnel serves that address; otherwise "
            f"set it to {url} in .env."
        )
    if remote_session(os.environ):
        if settings.demo_enabled:
            notes.append(
                "Demo sign-in needs no password, and other people logged in to this machine "
                "can reach this server. Use the demo only on your own computer or a node "
                "allocated to you alone; turn it off with `markov up --no-demo`."
            )
        if settings.allow_registration:
            spend = (
                ""
                if settings.model_provider == "mock" and not settings.has_real_model_profile()
                else " and use the configured model through their own agents"
            )
            notes.append(
                f"Other people logged in to this machine can also create an account here{spend}. "
                "Once your colleagues have signed up, set MARKOV_ALLOW_REGISTRATION=false in "
                ".env and restart; existing accounts can still accept invitations."
            )
    return notes


def print_access(settings: Settings, host: str, port: int) -> None:
    """Tell the person exactly how to open this server and connect a terminal client."""
    url = browser_url(host, port)
    rows: list[tuple[str, str, str]] = [("Open", url, "bold green")]
    tunnel = tunnel_command(host, port)
    if tunnel:
        rows.append(("From a laptop", tunnel, ""))
        rows.append(
            ("", f"Run it on your laptop, keep it open, then open http://localhost:{port}.", "dim")
        )
    rows.append(("Terminal client", f"markov login --url {url}", ""))
    endpoint = f"{settings.model_name} at {public_url(settings.model_base_url)}"
    real_profiles = [
        key
        for key in settings.model_profiles
        if settings.resolve_model_profile(key).model_provider != "mock"
    ]
    if settings.model_provider == "mock":
        if real_profiles:
            rows.append(
                (
                    "Hosted agents",
                    "Instance default uses deterministic mock adapter; named profile(s) "
                    f"({', '.join(real_profiles)}) call configured real model endpoint(s).",
                    "",
                )
            )
        else:
            rows.append(("Hosted agents", "Deterministic mock adapter; no model is called.", ""))
    elif not settings.embedded_worker:
        rows.append(("Hosted agents", f"{endpoint}, called by a separate `markov worker`.", ""))
    else:
        status = model_status(settings)
        if status == "available":
            rows.append(("Hosted agents", endpoint, ""))
        else:
            problem = (
                "answers, but does not list this model"
                if status == "unlisted"
                else "is not reachable"
            )
            rows.append(
                (
                    "Hosted agents",
                    f"{endpoint} {problem}. Agent tasks will fail visibly until this is "
                    "fixed; check with `markov doctor`.",
                    "yellow",
                )
            )
    database = make_url(settings.database_url)
    rows.append(
        (
            "Shared data",
            str(Path(database.database).resolve())
            if database.get_backend_name() == "sqlite" and database.database
            else database.render_as_string(hide_password=True),
            "",
        )
    )
    console.print(f"\n[green]Markov {__version__}[/green] is serving {url_host(host)}:{port}\n")
    for label, value, style in rows:
        # soft_wrap keeps each command on one line, so copying it never splits it.
        console.print(
            Text(f"  {label:<17}", style="bold") + Text(value, style=style), soft_wrap=True
        )
    for note in access_notes(settings, port, url):
        console.print(Text(f"\n  {note}", style="yellow"), soft_wrap=True)
    console.print("\nStop with Ctrl+C. Shared work stays in the database between restarts.\n")


@app.command()
def serve(host: HostOption = None, port: PortOption = None, reload: bool = False) -> None:
    """Serve the built web app and API, with the optional embedded hosted worker."""
    import uvicorn

    settings = _load_settings()
    host = settings.host if host is None else host
    port = settings.port if port is None else port
    sock = None
    try:
        if reload:
            # The reloader binds in its own process; check first for a clear message.
            if port_in_use(host, port):
                raise PortInUse(port)
        else:
            sock = bind_listener(host, port)
    except PortInUse as error:
        raise ClientError(port_message(host, port)) from error
    except OSError as error:
        raise ClientError(
            f"Cannot listen on {url_host(host)}:{port}: {error.strerror or error}."
        ) from error
    try:
        overrides = local_profile_overrides(settings, port)
        if overrides:
            # Child processes (uvicorn --reload) inherit the same, explicit environment.
            os.environ.update(overrides)
            get_settings.cache_clear()
        print_access(_load_settings(), host, port)
        if sock is None:
            uvicorn.run(
                "markov.main:app", host=bare_host(host), port=port, reload=True, access_log=False
            )
        else:
            server = uvicorn.Server(uvicorn.Config("markov.main:app", access_log=False))
            server.run(sockets=[sock])
    finally:
        if sock is not None:
            sock.close()


@app.command()
def up(
    demo: DemoOption = None,
    rebuild: bool = False,
    host: HostOption = None,
    port: PortOption = None,
) -> None:
    """One command: create .env if needed, migrate, build the web app if needed, and serve."""
    initialize(demo)
    settings = _load_settings()
    host = settings.host if host is None else host
    port = settings.port if port is None else port
    if port_in_use(host, port):
        # Fail before a build that can take minutes; serve binds for real afterwards.
        raise ClientError(port_message(host, port))
    web = Path(__file__).resolve().parents[2] / "web"
    if not (web / "dist" / "index.html").exists() or rebuild:
        if not shutil.which("npm") or not (web / "package.json").exists():
            raise ClientError(
                "Run this command from a cloned repository with Node 22.12+ or 24 LTS installed. No sudo is required."
            )
        subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=web, check=True)
        subprocess.run(["npm", "run", "build"], cwd=web, check=True)
    serve(host=host, port=port)


@app.command()
def migrate() -> None:
    """Apply the explicit database migration chain."""
    database = Database(_load_settings().database_url)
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
    settings = _load_settings()
    database = Database(settings.database_url)
    try:
        upgrade_database(database.engine)
        output(seed_demo(database, settings))
    finally:
        database.close()


@app.command()
def worker() -> None:
    """Run hosted analysis, lease recovery, and Slack thread delivery as a separate process."""
    import contextlib

    from markov.slack import SlackNotifier

    settings = _load_settings()
    database = Database(settings.database_url)
    upgrade_database(database.engine)

    async def _run() -> None:
        hosted = HostedWorker(database, settings)
        notifier = SlackNotifier(database, settings) if settings.slack_bot_token else None
        tasks = [asyncio.create_task(hosted.run())]
        if notifier is not None:
            tasks.append(asyncio.create_task(notifier.run()))
        try:
            await asyncio.gather(*tasks)
        finally:
            if notifier is not None:
                notifier.stop()
            for task in tasks:
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(*tasks, return_exceptions=True)
            if notifier is not None:
                await asyncio.to_thread(notifier.wait_idle, 5.0)

    try:
        asyncio.run(_run())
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
def inbox(
    digest: Annotated[
        bool,
        typer.Option("--digest", help="Show the grouped 'Today' digest of open inbox items."),
    ] = False,
    project: Annotated[
        str | None, typer.Option("--project", help="Limit digest to one project ID.")
    ] = None,
) -> None:
    """Read your own and your agents' durable inboxes."""
    with MarkovClient() as client:
        if digest:
            query = "?" + urlencode({"project_id": project}) if project else ""
            output(client.get(f"/inbox/digest{query}"))
        else:
            output(client.get("/inbox"))


def _format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds:.1f}s"
    if seconds < 3600:
        return f"{seconds / 60:.1f}m"
    if seconds < 86400:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


def _format_cost(cost: float | None, *, lower_bound: bool) -> str:
    if cost is None or not isinstance(cost, (int, float)) or isinstance(cost, bool):
        return "cost unreported"
    try:
        as_float = float(cost)
    except (TypeError, ValueError, OverflowError):
        return "cost unreported"
    if not math.isfinite(as_float) or as_float < 0.0 or as_float > 1e12:
        return "cost unreported"
    try:
        dec = Decimal(str(as_float))
    except InvalidOperation:
        return "cost unreported"
    if not lower_bound:
        if Decimal("0") < dec < Decimal("0.0001"):
            return f"${as_float:.6g}"
        return f"${as_float:.4f}"
    if dec <= Decimal("0"):
        return "≥ $0.0000"
    decimals = 4 if dec >= Decimal("0.0001") else 6 if dec >= Decimal("0.000001") else 8
    quantum = Decimal(10) ** -decimals
    try:
        floored = dec.quantize(quantum, rounding=ROUND_FLOOR)
    except InvalidOperation:
        return "cost unreported"
    return f"≥ ${floored:.{decimals}f}"


def _format_usage(usage: dict[str, Any]) -> str:
    incomplete = bool(usage.get("incomplete_usage"))
    prefix = "≥ " if incomplete else ""
    in_tok = usage.get("input_tokens")
    out_tok = usage.get("output_tokens")
    cost = usage.get("cost_usd")
    if in_tok is None and out_tok is None:
        token_part = "tokens unreported"
    else:
        in_str = f"{prefix}{in_tok:,} in" if in_tok is not None else "in unreported"
        out_str = f"{prefix}{out_tok:,} out" if out_tok is not None else "out unreported"
        token_part = f"{in_str} / {out_str}"
    cost_part = _format_cost(cost, lower_bound=incomplete)
    unreported = int(usage.get("unreported_tasks") or 0)
    suffix = f" ({unreported} task(s) unreported)" if incomplete else ""
    return f"{token_part} · {cost_part}{suffix}"


def _resolve_project_id(client: MarkovClient, project: str | None) -> str:
    if project:
        return project
    accessible = client.get("/projects")
    if len(accessible) == 1:
        return str(accessible[0]["id"])
    if not accessible:
        raise ClientError("You do not belong to any project yet.")
    raise ClientError("You belong to multiple projects; specify --project ID.")


def _resolve_agent_id(client: MarkovClient, target: str, project: str | None) -> str:
    if not target.startswith("@") and re.fullmatch(r"[0-9a-f]{32}", target):
        return target
    handle = target.lstrip("@")
    if project:
        detail = client.get(f"/projects/{quote(project, safe='')}")
        matched = [a for a in detail.get("agents", []) if a.get("handle") == handle]
        if len(matched) == 1:
            return str(matched[0]["id"])
        raise ClientError(f"No agent @{handle} found in project {project}.")
    accessible = client.get("/projects")
    found: list[str] = []
    for proj in accessible:
        detail = client.get(f"/projects/{quote(proj['id'], safe='')}")
        for agent in detail.get("agents", []):
            if agent.get("handle") == handle:
                found.append(str(agent["id"]))
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        raise ClientError(f"Multiple projects contain @{handle}; specify --project ID.")
    raise ClientError(f"No agent matching '{target}' was found in your accessible projects.")


@project_app.command("outcomes")
def project_outcomes_cmd(
    project: Annotated[
        str | None,
        typer.Option("--project", help="Project ID (defaults to your sole accessible project)."),
    ] = None,
    days: Annotated[
        int, typer.Option("--days", min=1, max=3650, help="Rolling window in days.")
    ] = 30,
    workspace: Annotated[
        str | None, typer.Option("--workspace", "-w", help="Limit to one visible exploration.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of text.")] = False,
) -> None:
    """Inspect work completed, human review outcomes, failure classes, and reported usage."""
    with MarkovClient() as client:
        project_id = _resolve_project_id(client, project)
        query: dict[str, Any] = {"days": days}
        if workspace:
            query["workspace_id"] = workspace
        data = client.get(f"/projects/{quote(project_id, safe='')}/outcomes?" + urlencode(query))
    if as_json:
        output(data)
        return
    tasks = data["tasks"]
    console.print(
        f"[bold]Project outcomes[/bold] · Tasks created in the last {data['window_days']} days · "
        f"{data['visible_explorations']} visible exploration(s)"
    )
    console.print(
        f"  Accepted: [green]{tasks['accepted']}[/green] · "
        f"Awaiting review: {tasks['awaiting_review']} · "
        f"Changes requested: {tasks['changes_requested']}"
    )
    console.print(
        f"  Succeeded: {tasks['succeeded']} · Failed: {tasks['failed']} · "
        f"Cancelled: {tasks['cancelled']} · Reconciling: {tasks['reconciling']} · "
        f"Active: {tasks['active']} · Total: {tasks['total']}"
    )
    attempts = f"{data['attempts_per_task']:.2f}" if data["attempts_per_task"] is not None else "—"
    console.print(
        f"  Attempts / finished task: {attempts} · "
        f"Median time to decision: {_format_duration(data['median_time_to_decision_seconds'])}"
    )
    console.print(Text(f"  Usage: {_format_usage(data['usage'])}"))
    failures = [(cls, cnt) for cls, cnt in data["failure_classes"].items() if cnt > 0]
    if failures:
        fail_table = Table(title="Failure classes")
        fail_table.add_column("Class")
        fail_table.add_column("Count", justify="right")
        for cls, cnt in sorted(failures, key=lambda pair: (-pair[1], pair[0])):
            fail_table.add_row(Text(cls), str(cnt))
        console.print(fail_table)
    else:
        console.print("  Failure classes: none recorded in this window.")
    if data["by_agent"]:
        agent_table = Table(title="Outcomes by agent (visible explorations)")
        for col in ["Agent", "Accepted", "Awaiting", "Changes", "Failed", "Cancelled", "Usage"]:
            agent_table.add_column(
                col, justify="right" if col not in {"Agent", "Usage"} else "left"
            )
        for row in data["by_agent"]:
            t = row["tasks"]
            agent_table.add_row(
                Text(f"@{row['handle']}"),
                str(t["accepted"]),
                str(t["awaiting_review"]),
                str(t["changes_requested"]),
                str(t["failed"]),
                str(t["cancelled"]),
                Text(_format_usage(row["usage"])),
            )
        console.print(agent_table)


@project_app.command("emergency-stop")
def project_emergency_stop_cmd(
    reason: Annotated[
        str,
        typer.Option(
            "--reason", "-r", help="Required audited reason for activating the emergency stop."
        ),
    ],
    project: Annotated[
        str | None,
        typer.Option("--project", help="Project ID (defaults to your sole accessible project)."),
    ] = None,
    keep_runners: Annotated[
        bool,
        typer.Option(
            "--keep-runners",
            help="Pause agents without revoking enrolled runner credentials.",
        ),
    ] = False,
    keep_tasks: Annotated[
        bool,
        typer.Option("--keep-tasks", help="Leave queued and running tasks untouched."),
    ] = False,
    keep_standing: Annotated[
        bool,
        typer.Option("--keep-standing", help="Leave active standing requests active."),
    ] = False,
    keep_pairings: Annotated[
        bool,
        typer.Option("--keep-pairings", help="Leave active working-copy pairings active."),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of text.")] = False,
) -> None:
    """Activate the audited project emergency kill switch (project or team owner only)."""
    with MarkovClient() as client:
        project_id = _resolve_project_id(client, project)
        data = client.post(
            f"/projects/{quote(project_id, safe='')}/kill-switch",
            {
                "reason": reason,
                "revoke_runners": not keep_runners,
                "cancel_active_tasks": not keep_tasks,
                "pause_standing_requests": not keep_standing,
                "pause_pairings": not keep_pairings,
            },
        )
    if as_json:
        output(data)
        return
    console.print(
        f"[red]Emergency stop activated[/red] for project [bold]{escape(data['project_id'])}[/bold]"
    )
    console.print(Text(f"  Reason: {data['reason']}"))
    console.print(
        f"  Agents paused: {data['paused_agents']} · "
        f"Runners revoked: {data['revoked_runners']} · "
        f"Tasks cancelled: {data['cancelled_tasks']} · "
        f"Running stops requested: {data['cancellation_requested_tasks']}"
    )
    console.print(
        f"  Standing requests paused: {data['paused_standing_requests']} · "
        f"Pairings paused: {data['paused_pairings']}"
    )
    console.print(f"  Audit event: {data['event_id']}")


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


@workspace_app.command("bind-git")
def bind_workspace_git(
    workspace_id: str,
    repo: Annotated[
        str | None,
        typer.Option("--repo", help="Git repository URL (GitHub, GitLab, or generic HTTPS/SSH)."),
    ] = None,
    branch: Annotated[str | None, typer.Option("--branch", help="Git branch name.")] = None,
    commit: Annotated[
        str | None, typer.Option("--commit", help="Git commit SHA (7–64 hex characters).")
    ] = None,
    subdir: Annotated[
        str | None,
        typer.Option("--subdir", help="Optional relative subdirectory inside the repository."),
    ] = None,
    from_local: Annotated[
        Path | None,
        typer.Option(
            "--from-local",
            help="Auto-inspect a local Git repository (for example `.`) and bind its sanitized remote, branch, commit, and subdir.",
        ),
    ] = None,
    clear: Annotated[
        bool, typer.Option("--clear", help="Unbind the Git repository from this exploration.")
    ] = False,
    version: Annotated[
        int | None,
        typer.Option(
            min=1, help="Expected exploration version for If-Match; defaults to a fresh read."
        ),
    ] = None,
) -> None:
    """Bind or clear a Git/GitHub repository reference on an exploration (stores zero credentials)."""
    ws_path = f"/workspaces/{quote(workspace_id, safe='')}"
    if clear:
        if any(value is not None for value in (repo, branch, commit, subdir, from_local)):
            raise ClientError(
                "Do not combine --clear with --repo, --branch, --commit, --subdir, or --from-local."
            )
        with MarkovClient() as client:
            expected = (
                version if version is not None else client.get(ws_path)["workspace"]["version"]
            )
            output(
                client.call(
                    "PATCH",
                    f"{ws_path}/git-binding",
                    {"clear": True},
                    headers={"If-Match": str(expected)},
                )
            )
        return

    resolved_repo = repo
    resolved_branch = branch
    resolved_commit = commit
    resolved_subdir = subdir
    if from_local is not None:
        info = inspect_local_git(from_local, include_status=False)
        if not info["is_git_repo"]:
            raise ClientError(f"{from_local} is not inside a Git working tree.")
        if not resolved_repo:
            resolved_repo = info["repo_url"]
        if resolved_branch is None:
            resolved_branch = info["branch"]
        if resolved_commit is None:
            resolved_commit = info["commit"]
        if resolved_subdir is None:
            resolved_subdir = info["subdir"]
        if not resolved_repo:
            raise ClientError(
                "No supported origin remote URL was found in the local Git repository. Pass --repo URL explicitly."
            )

    if not resolved_repo:
        raise ClientError("Specify --repo URL, --from-local PATH, or --clear.")

    payload: dict[str, Any] = {"repo_url": resolved_repo}
    if resolved_branch is not None:
        payload["branch"] = resolved_branch
    if resolved_commit is not None:
        payload["commit"] = resolved_commit
    if resolved_subdir is not None:
        payload["subdir"] = resolved_subdir

    with MarkovClient() as client:
        expected = version if version is not None else client.get(ws_path)["workspace"]["version"]
        output(
            client.call(
                "PATCH",
                f"{ws_path}/git-binding",
                payload,
                headers={"If-Match": str(expected)},
            )
        )


@agent_app.command("create")
def create_agent(
    project: Annotated[str, typer.Option("--project")],
    name: Annotated[str, typer.Option()],
    handle: Annotated[str, typer.Option()],
    connector: bool = False,
    acp: bool = False,
    manual: bool = False,
    policy: Annotated[
        str | None,
        typer.Option(
            "--policy",
            help="Acceptance policy: auto, owner_only, or manual.",
        ),
    ] = None,
    model_profile: Annotated[
        str | None,
        typer.Option(
            "--model-profile",
            help="Server-configured hosted model profile key (hosted agents only; omit for instance default).",
        ),
    ] = None,
) -> None:
    if connector and acp:
        raise ClientError("Choose either --connector or --acp, not both.")
    if manual and policy is not None:
        raise ClientError("Use either --manual or --policy, not both.")
    if policy is not None and policy not in {"auto", "owner_only", "manual"}:
        raise ClientError("Policy must be one of: auto, owner_only, manual.")
    execution_mode = "acp" if acp else "connector" if connector else "hosted"
    resolved_policy = "manual" if (manual or acp) else (policy or "auto")
    payload: dict[str, Any] = {
        "project_id": project,
        "name": name,
        "handle": handle.lstrip("@"),
        "execution_mode": execution_mode,
        "policy": resolved_policy,
    }
    if model_profile is not None:
        payload["model_profile"] = None if model_profile in {"", "default"} else model_profile
    with MarkovClient() as client:
        output(client.post("/agents", payload))


@agent_app.command("update")
def update_agent(
    agent_id: str,
    name: str | None = None,
    description: str | None = None,
    instructions: str | None = None,
    tagline: str | None = None,
    policy: Annotated[
        str | None,
        typer.Option(
            "--policy",
            help="Acceptance policy: auto, owner_only, or manual.",
        ),
    ] = None,
    model_profile: Annotated[
        str | None,
        typer.Option(
            "--model-profile",
            help="Server-configured hosted model profile key, or 'default' to reset to the instance default.",
        ),
    ] = None,
    paused: Annotated[bool | None, typer.Option("--paused/--active")] = None,
) -> None:
    """Update your agent identity's delegation policy, hosted model profile, or card."""
    if policy is not None and policy not in {"auto", "owner_only", "manual"}:
        raise ClientError("Policy must be one of: auto, owner_only, manual.")
    payload: dict[str, Any] = {}
    if name is not None:
        payload["name"] = name
    if description is not None:
        payload["description"] = description
    if instructions is not None:
        payload["instructions"] = instructions
    if tagline is not None:
        payload["tagline"] = tagline
    if policy is not None:
        payload["policy"] = policy
    if model_profile is not None:
        payload["model_profile"] = None if model_profile in {"", "default"} else model_profile
    if paused is not None:
        payload["paused"] = paused
    if not payload:
        raise ClientError(
            "Provide at least one field to update (--policy, --model-profile, --name, --paused/--active, etc.)."
        )
    with MarkovClient() as client:
        output(client.call("PATCH", "/agents/" + quote(agent_id, safe=""), payload))


@agent_app.command("audit")
def agent_audit_cmd(
    agent: Annotated[str, typer.Argument(help="Agent ID or @handle.")],
    project: Annotated[
        str | None, typer.Option("--project", help="Project ID when resolving a @handle.")
    ] = None,
    limit: Annotated[
        int, typer.Option("--limit", min=1, max=200, help="Maximum timeline entries.")
    ] = 50,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of text.")] = False,
) -> None:
    """Inspect an agent identity's authorized audit timeline across visible explorations."""
    with MarkovClient() as client:
        agent_id = _resolve_agent_id(client, agent, project)
        data = client.get(
            f"/agents/{quote(agent_id, safe='')}/audit?" + urlencode({"limit": limit})
        )
    if as_json:
        output(data)
        return
    info = data["agent"]
    summary = data["summary"]
    t = summary["tasks"]
    r = summary["runners"]
    state = "paused" if info["paused"] else "active"
    console.print(
        f"[bold]{escape(info['name'])}[/bold] (@{escape(info['handle'])}) · "
        f"{info['execution_mode']} · {info['policy']} · {state}"
    )
    console.print(
        f"  Visible explorations: {summary['visible_explorations']} · "
        f"Accepted: {t['accepted']} · Succeeded: {t['succeeded']} · "
        f"Awaiting review: {t['awaiting_review']} · Failed: {t['failed']} · Active: {t['active']}"
    )
    console.print(
        f"  Runners: {r['online']} online / {r['active']} active / {r['revoked']} revoked · "
        f"Approvals requested: {summary['approvals_requested']} · "
        f"Standing firings: {summary['standing_firings']}"
    )
    if not data["entries"]:
        console.print("  No audit events recorded yet.")
        return
    table = Table(title="Authorized audit timeline")
    table.add_column("Time")
    table.add_column("Kind")
    table.add_column("Exploration")
    table.add_column("Summary")
    for entry in data["entries"]:
        ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry["at"]))
        ws_label = entry["workspace_title"] or "Project"
        table.add_row(ts, Text(entry["kind"]), Text(ws_label), Text(entry["summary"]))
    console.print(table)


@agent_app.command("suspend")
def agent_suspend_cmd(
    agent: Annotated[str, typer.Argument(help="Agent ID or @handle.")],
    reason: Annotated[
        str,
        typer.Option("--reason", "-r", help="Required audited reason for suspending this agent."),
    ],
    project: Annotated[
        str | None, typer.Option("--project", help="Project ID when resolving a @handle.")
    ] = None,
    keep_runners: Annotated[
        bool,
        typer.Option(
            "--keep-runners",
            help="Pause the agent without revoking its enrolled runner credentials.",
        ),
    ] = False,
    keep_tasks: Annotated[
        bool,
        typer.Option("--keep-tasks", help="Leave queued and running tasks untouched."),
    ] = False,
    keep_standing: Annotated[
        bool,
        typer.Option(
            "--keep-standing",
            help="Leave active standing requests naming this agent active.",
        ),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of text.")] = False,
) -> None:
    """Instantly suspend an agent with an audited receipt (agent, project, or team owner)."""
    with MarkovClient() as client:
        agent_id = _resolve_agent_id(client, agent, project)
        data = client.post(
            f"/agents/{quote(agent_id, safe='')}/suspend",
            {
                "reason": reason,
                "revoke_runners": not keep_runners,
                "cancel_active_tasks": not keep_tasks,
                "pause_standing_requests": not keep_standing,
            },
        )
    if as_json:
        output(data)
        return
    info = data["agent"]
    console.print(
        f"[yellow]Suspended[/yellow] [bold]{escape(info['name'])}[/bold] (@{escape(info['handle'])})"
    )
    console.print(Text(f"  Reason: {data['reason']}"))
    console.print(
        f"  Runners revoked: {data['revoked_runners']} · "
        f"Tasks cancelled: {data['cancelled_tasks']} · "
        f"Running stops requested: {data['cancellation_requested_tasks']} · "
        f"Standing requests paused: {data['paused_standing_requests']}"
    )
    console.print(f"  Audit event: {data['event_id']}")


def fleet_path(fleet_id: str) -> str:
    return "/fleets/" + quote(fleet_id, safe="")


def fleet_policy_file(path: Path) -> dict[str, Any]:
    if not path.is_file() or path.stat().st_size > 65536:
        raise ClientError("Choose a policy JSON file no larger than 64 KiB.")
    return FleetPolicy.model_validate(json.loads(path.read_text(encoding="utf-8"))).model_dump(
        exclude_unset=True
    )


def fleet_agent_id(agents: list[dict[str, Any]], target: str) -> str:
    if not target.startswith("@") and re.fullmatch(r"[0-9a-f]{32}", target):
        # Explicit IDs also permit an unchanged idempotent replay after a member
        # was removed. New delegation still checks membership on the server.
        return target
    matched = [agent for agent in agents if agent["handle"] == target.lstrip("@")]
    if len(matched) != 1:
        raise ClientError("Choose a stable agent ID or an unambiguous @handle in this project.")
    return str(matched[0]["id"])


@fleet_app.command("create")
def create_fleet(
    project: Annotated[str, typer.Option("--project")],
    handle: Annotated[str, typer.Option()],
    name: Annotated[str, typer.Option()],
    description: str = "",
    policy_file: Path | None = None,
) -> None:
    """Create your explicit fleet in an authorized project."""
    data: dict[str, Any] = {
        "project_id": project,
        "handle": handle.lstrip("@"),
        "name": name,
        "description": description,
    }
    if policy_file:
        data["delegation_policy"] = fleet_policy_file(policy_file)
    with MarkovClient() as client:
        output(client.post("/fleets", data))


@fleet_app.command("list")
def list_fleets(project: Annotated[str, typer.Option("--project")]) -> None:
    with MarkovClient() as client:
        output(client.get("/fleets?" + urlencode({"project_id": project})))


@fleet_app.command("show")
def show_fleet(
    fleet: Annotated[str, typer.Option("--fleet")],
    workspace: str | None = None,
    checkpoint: str | None = None,
) -> None:
    """Inspect members/effective policy, optionally with exploration tasks and pool."""
    if checkpoint and not workspace:
        raise ClientError("A checkpoint-scoped pool also requires --workspace.")
    with MarkovClient() as client:
        data = client.get(fleet_path(fleet))
        if workspace:
            data["tasks"] = client.get(
                fleet_path(fleet) + "/tasks?" + urlencode({"workspace_id": workspace})
            )
        if checkpoint:
            data["context_pool"] = client.get(
                fleet_path(fleet)
                + "/context-pool?"
                + urlencode({"workspace_id": workspace, "checkpoint_id": checkpoint})
            )
        output(data)


@fleet_app.command("update")
def update_fleet(
    fleet: Annotated[str, typer.Option("--fleet")],
    name: str | None = None,
    description: str | None = None,
    policy_file: Path | None = None,
    paused: Annotated[bool | None, typer.Option("--paused/--active")] = None,
    version: Annotated[
        int | None, typer.Option(min=1, help="Expected version; defaults to a fresh read.")
    ] = None,
) -> None:
    """Update your fleet with an optimistic version check. A policy file replaces saved policy."""
    data: dict[str, Any] = {}
    if name is not None:
        data["name"] = name
    if description is not None:
        data["description"] = description
    if policy_file:
        data["delegation_policy"] = fleet_policy_file(policy_file)
    if paused is not None:
        data["status"] = "paused" if paused else "active"
    if not data:
        raise ClientError("Choose a name, description, policy file, --paused or --active.")
    with MarkovClient() as client:
        expected = version if version is not None else client.get(fleet_path(fleet))["version"]
        output(
            client.call(
                "PATCH",
                fleet_path(fleet),
                data,
                headers={"If-Match": str(expected)},
            )
        )


@fleet_app.command("add-member")
def add_fleet_member(
    fleet: Annotated[str, typer.Option("--fleet")], agent: Annotated[str, typer.Option("--agent")]
) -> None:
    with MarkovClient() as client:
        current = client.get(fleet_path(fleet))
        project = client.get(f"/projects/{current['project_id']}")
        output(
            client.post(
                fleet_path(fleet) + "/members",
                {"agent_id": fleet_agent_id(project["agents"], agent)},
            )
        )


@fleet_app.command("remove-member")
def remove_fleet_member(
    fleet: Annotated[str, typer.Option("--fleet")], agent: Annotated[str, typer.Option("--agent")]
) -> None:
    with MarkovClient() as client:
        current = client.get(fleet_path(fleet))
        agent_id = fleet_agent_id(current["members"], agent)
        output(client.call("DELETE", fleet_path(fleet) + "/members/" + quote(agent_id, safe="")))


@fleet_app.command("tasks")
def fleet_tasks(
    fleet: Annotated[str, typer.Option("--fleet")],
    workspace: str | None = None,
    status: str | None = None,
    limit: Annotated[int, typer.Option(min=1, max=300)] = 100,
) -> None:
    query: dict[str, Any] = {"limit": limit}
    if workspace:
        query["workspace_id"] = workspace
    if status:
        query["status"] = status
    with MarkovClient() as client:
        output(client.get(fleet_path(fleet) + "/tasks?" + urlencode(query)))


@fleet_app.command("pool")
def fleet_pool(
    fleet: Annotated[str, typer.Option("--fleet")],
    workspace: Annotated[str, typer.Option("--workspace")],
    checkpoint: Annotated[str, typer.Option("--checkpoint")],
) -> None:
    with MarkovClient() as client:
        output(
            client.get(
                fleet_path(fleet)
                + "/context-pool?"
                + urlencode({"workspace_id": workspace, "checkpoint_id": checkpoint})
            )
        )


@fleet_app.command("delegate")
def fleet_delegate(
    fleet: Annotated[str, typer.Option("--fleet")],
    workspace: Annotated[str, typer.Option("--workspace")],
    checkpoint: Annotated[str, typer.Option("--checkpoint")],
    target: Annotated[
        list[str], typer.Option("--target", help="Agent ID or @handle; repeat to fan out analysis.")
    ],
    title: Annotated[str, typer.Option()],
    body: Annotated[str, typer.Option()],
    kind: str = "analysis",
    runner: str | None = None,
    recipe: str | None = None,
    acp_profile: str | None = None,
    acceptance: Annotated[list[str] | None, typer.Option("--acceptance")] = None,
    key: Annotated[
        str | None,
        typer.Option("--key", help="Reuse the same key and exact payload when retrying."),
    ] = None,
) -> None:
    """Submit an atomic owner-initiated batch; named experiments still need approval."""
    if kind == "experiment" and len(target) != 1:
        raise ClientError(
            "Select one target and its enrolled runner/recipe or ACP profile for an experiment."
        )
    with MarkovClient() as client:
        current = client.get(fleet_path(fleet))
        project = client.get(f"/projects/{current['project_id']}")
        targets = [fleet_agent_id(project["agents"], value) for value in target]
        if len(set(targets)) != len(targets):
            raise ClientError("Select each agent once in this batch.")
        data = FleetDelegationCreate.model_validate(
            {
                "workspace_id": workspace,
                "checkpoint_id": checkpoint,
                "items": [
                    {
                        "target_agent_id": agent_id,
                        "kind": kind,
                        "title": title,
                        "body": body,
                        "runner_id": runner,
                        "recipe_id": recipe,
                        "acp_profile": acp_profile,
                        "acceptance_criteria": acceptance or [],
                    }
                    for agent_id in targets
                ],
            }
        ).model_dump()
        request_key = key or str(uuid.uuid4())
        try:
            result = client.post(fleet_path(fleet) + "/delegations", data, key=request_key)
        except ClientError as error:
            if error.status == 0 or error.status >= 500:
                raise ClientError(
                    f"{error} Delivery is unconfirmed. Retry the unchanged batch with --key {request_key}.",
                    error.status,
                    error.code,
                ) from error
            raise
        output({"idempotency_key": request_key, **result})


def _parse_section_option(value: str, heading: str | None = None) -> dict[str, Any]:
    match = re.fullmatch(r"([^:\s]+):([0-9]+)(?:-([0-9]+))?", value.strip())
    if not match:
        raise ClientError("Use --section ARTIFACT_ID:START-END (for example: abc123:10-18).")
    artifact_id = match.group(1)
    line_start = int(match.group(2))
    line_end = int(match.group(3)) if match.group(3) is not None else line_start
    if line_start < 1 or line_end < line_start:
        raise ClientError("Section line range must satisfy 1 <= START <= END.")
    target: dict[str, Any] = {
        "artifact_id": artifact_id,
        "line_start": line_start,
        "line_end": line_end,
    }
    if heading is not None and heading.strip():
        target["heading"] = heading.strip()[:200]
    return target


@app.command()
def ask(
    agent: str,
    question: str,
    workspace: Annotated[str, typer.Option("--workspace", "-w")],
    checkpoint: str | None = None,
    peer: Annotated[
        str | None, typer.Option(help="A hosted agent that challenges the draft.")
    ] = None,
    gap_finder: Annotated[
        str | None,
        typer.Option(help="A hosted agent that looks for what the draft misses."),
    ] = None,
    roundtable: Annotated[
        list[str] | None,
        typer.Option(
            "--roundtable",
            help="Hosted agents asked for independent answers before synthesis; repeat up to 3 times.",
        ),
    ] = None,
    wait: bool = False,
    acceptance: Annotated[
        list[str] | None,
        typer.Option(
            "--acceptance", help="Observable completion condition; repeat up to 12 times."
        ),
    ] = None,
    skill: Annotated[
        list[str] | None,
        typer.Option(
            "--skill",
            help="A project skill (ID or handle) for this request only; repeat up to 10 times.",
        ),
    ] = None,
    section: Annotated[
        str | None,
        typer.Option(
            "--section",
            help="Target a checkpoint artifact line range as ARTIFACT_ID:START-END.",
        ),
    ] = None,
    section_heading: Annotated[
        str | None,
        typer.Option(
            "--section-heading",
            help="Optional heading label for --section (<= 200 chars).",
        ),
    ] = None,
    runner: Annotated[
        str | None,
        typer.Option(
            "--runner", help="Runner ID for ACP analysis when selecting a specific runner."
        ),
    ] = None,
    acp_profile: Annotated[
        str | None,
        typer.Option("--acp-profile", help="Enrolled ACP read profile name."),
    ] = None,
    reply_to: Annotated[
        str | None,
        typer.Option(
            "--reply-to",
            help="Attach this request inside an existing discussion thread by parent message ID.",
        ),
    ] = None,
) -> None:
    """Address an agent directly, using a fixed checkpoint and a bounded task."""
    if section_heading and not section:
        raise ClientError("--section-heading requires --section.")
    section_target = _parse_section_option(section, section_heading) if section else None
    with MarkovClient() as client:
        result = client.ask(
            workspace,
            agent,
            question,
            checkpoint_id=checkpoint,
            peer=peer,
            gap_finder=gap_finder,
            roundtable=roundtable,
            acceptance_criteria=acceptance,
            section_target=section_target,
            parent_message_id=reply_to,
            skill_ids=skill,
            runner_id=runner,
            acp_profile=acp_profile,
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
    acp_profile: str | None = None,
    section: Annotated[
        str | None,
        typer.Option(
            "--section",
            help="Target a checkpoint artifact line range as ARTIFACT_ID:START-END (analysis requests only).",
        ),
    ] = None,
    section_heading: Annotated[
        str | None,
        typer.Option(
            "--section-heading",
            help="Optional heading label for --section (<= 200 chars).",
        ),
    ] = None,
    acceptance: Annotated[
        list[str] | None,
        typer.Option(
            "--acceptance", help="Agent task completion condition; repeat up to 12 times."
        ),
    ] = None,
    reply_to: Annotated[
        str | None,
        typer.Option(
            "--reply-to",
            help="Attach this request inside an existing discussion thread by parent message ID.",
        ),
    ] = None,
) -> None:
    """Ask a person for judgment, or an agent for a named experiment."""
    if section_heading and not section:
        raise ClientError("--section-heading requires --section.")
    section_target = _parse_section_option(section, section_heading) if section else None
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
        if section_target:
            data["section_target"] = section_target
        if reply_to:
            data["parent_message_id"] = reply_to
        if runner:
            data["runner_id"] = runner
        if recipe:
            data["recipe_id"] = recipe
        if acp_profile:
            data["acp_profile"] = acp_profile
        output(client.post(f"/workspaces/{workspace}/requests", data, key=str(uuid.uuid4())))


@app.command()
def say(
    message: str,
    workspace: Annotated[str, typer.Option("--workspace", "-w")],
    reply_to: Annotated[
        str | None,
        typer.Option(
            "--reply-to",
            help="Reply inside an existing discussion thread by parent message ID.",
        ),
    ] = None,
) -> None:
    """Share a message. @mentions notify and never execute work implicitly."""
    with MarkovClient() as client:
        state = client.get(f"/workspaces/{workspace}")
        payload: dict[str, Any] = {
            "body": message,
            "checkpoint_id": state["workspace"]["current_checkpoint_id"],
        }
        if reply_to:
            payload["parent_message_id"] = reply_to
        output(
            client.post(
                f"/workspaces/{workspace}/messages",
                payload,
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
                    "input_drift": describe(task.get("input_drift")) or None,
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
        manifest = task["manifest"]
        raw_seats: list[tuple[str, dict[str, Any]]] = []
        if isinstance(manifest.get("agent"), dict):
            raw_seats.append(("lead", manifest["agent"]))
        for member in manifest.get("roundtable") or []:
            if isinstance(member, dict):
                raw_seats.append(("independent", member))
        if isinstance(manifest.get("peer"), dict):
            raw_seats.append(("challenger", manifest["peer"]))
        if isinstance(manifest.get("gap_finder"), dict):
            raw_seats.append(("gap_finder", manifest["gap_finder"]))
        hosted_seats = [
            {
                "role": role,
                "handle": seat.get("handle"),
                "model_profile": seat.get("model_profile"),
                "model_name": seat.get("model_name"),
                "max_output_tokens": seat.get("max_output_tokens"),
            }
            for role, seat in raw_seats
            if seat.get("model_name") is not None or seat.get("model_profile") is not None
        ]
        output(
            {
                "title": task["title"],
                "operation": manifest["operation"],
                **({"seats": hosted_seats} if hosted_seats else {}),
                "inputs": manifest["inputs"],
                "skills": [
                    {
                        "handle": s["handle"],
                        "sequence": s["sequence"],
                        "imported": s.get("provenance", {}).get("kind") == "imported",
                    }
                    for s in manifest.get("skills", [])
                ],
                "acceptance_criteria": manifest.get("acceptance_criteria", []),
                "limits": manifest["limits"],
                "manifest_sha256": task["manifest_sha256"],
                "input_drift": describe(task.get("input_drift")) or None,
            }
        )
        if task["operation"] in ACP_OPERATIONS:
            warning = (
                "Warning: acp_execute runs commands and edits chosen by a model that read the "
                "request text, and nothing is sandboxed. The policy governs only what Markov allows."
                if task["operation"] == "acp_execute"
                else "Warning: acp_read launches a tool-using coding agent on the runner's computer. "
                "It is read-only by policy and detection, not by OS isolation."
            )
            console.print(warning, style="yellow", markup=False)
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


@task_app.command("preview-edit")
def task_preview_edit(
    task_id: str,
    title: Annotated[str | None, typer.Option("--title", help="Optional checkpoint title.")] = None,
    summary: Annotated[
        str | None, typer.Option("--summary", help="Optional checkpoint summary.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print the full JSON preview.")] = False,
) -> None:
    """Create an author-only checkpoint draft from a task result's proposed section edit."""
    body: dict[str, Any] = {}
    if title is not None:
        body["title"] = title
    if summary is not None:
        body["summary"] = summary
    with MarkovClient() as client:
        result = client.post(
            f"/tasks/{quote(task_id, safe='')}/proposed-edit/preview-draft",
            body,
        )
        ws_state = (
            client.get(f"/workspaces/{quote(result['draft']['workspace_id'], safe='')}")
            if not as_json
            else None
        )
    if as_json:
        output(result)
        return
    draft = result["draft"]
    diff = result["diff"]
    span = (
        f"L{diff['line_start']}"
        if diff["line_start"] == diff["line_end"]
        else f"L{diff['line_start']}–L{diff['line_end']}"
    )
    console.print(f"[green]Draft checkpoint created:[/green] {draft['id']}")
    if ws_state and isinstance(ws_state.get("workspace"), dict):
        ws = ws_state["workspace"]
        console.print(
            f"  Exploration: {ws.get('title', draft['workspace_id'])} · audience: {ws.get('visibility', 'unknown')}",
            markup=False,
        )
    console.print(f"  File: {diff['path']} ({span})", markup=False)
    if diff.get("rationale"):
        console.print(f"  Rationale: {diff['rationale']}", markup=False)
    console.print(f"  Manifest SHA-256: {draft['manifest_sha256']}", markup=False)
    diff_lines = list(
        difflib.unified_diff(
            diff["before"].splitlines(),
            diff["after"].splitlines(),
            fromfile=f"a/{diff['path']}",
            tofile=f"b/{diff['path']}",
            lineterm="",
            n=3,
        )
    )
    max_diff_lines = 120
    if diff_lines:
        console.print("\n--- Proposed diff (not yet published) ---", markup=False)
        for line in diff_lines[:max_diff_lines]:
            console.print(line, markup=False)
        if len(diff_lines) > max_diff_lines:
            console.print(
                f"... and {len(diff_lines) - max_diff_lines} more diff line(s); rerun with --json for full before/after text.",
                markup=False,
            )
    elif diff["before"] != diff["after"]:
        console.print("  Diff: line-ending changes only (LF/CRLF).", markup=False)
    else:
        console.print("  Diff: no text changes.", markup=False)
    for warning in result.get("warnings") or []:
        console.print(f"  Warning: {warning}", style="yellow", markup=False)
    console.print(
        "\nPublish explicitly after reviewing the diff above:\n"
        f"  markov checkpoint publish --draft {draft['id']} --sha256 {draft['manifest_sha256']}",
        markup=False,
    )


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
    body, manifest, warnings = prepare_snapshot(snapshot, _load_settings())
    write_private_json(out, body)
    table = Table(title="Selected snapshot — local preview")
    for column in ["Path", "Bytes", "SHA-256"]:
        table.add_column(column)
    for selected in manifest["files"]:
        table.add_row(selected["path"], str(selected["size"]), selected["sha256"][:16])
    console.print(table)
    git_bits = [
        bit
        for bit in (
            f"repo {snapshot.repository}" if snapshot.repository else "",
            f"branch {snapshot.git_branch}" if snapshot.git_branch else "",
            f"commit {snapshot.base_commit[:7]}" if snapshot.base_commit else "",
            f"subdir {snapshot.git_subdir}" if snapshot.git_subdir else "",
        )
        if bit
    ]
    if git_bits:
        console.print(f"Git metadata: {' · '.join(git_bits)}", markup=False)
    if snapshot.git_dirty is True:
        console.print(
            "Note: local working tree has uncommitted changes or untracked captured files (git_dirty=true). "
            "Snapshot files may differ from the remote commit; Markov never pushes to or assumes local commits exist on GitHub.",
            style="yellow",
            markup=False,
        )
    elif snapshot.git_dirty is None and (snapshot.base_commit or snapshot.repository):
        console.print(
            "Note: Git working-tree cleanliness could not be determined; snapshot files may differ from the recorded commit.",
            style="yellow",
            markup=False,
        )
    elif snapshot.base_commit:
        console.print(
            "Note: Git baseline recorded from your local repository only; Markov does not push commits or verify remote state.",
            markup=False,
        )
    for warning in warnings:
        console.print(warning, style="yellow", markup=False)
    console.print(f"Saved private preview: {out}. Inspect it before `markov checkpoint publish`.")


@checkpoint_app.command("publish")
def checkpoint_publish(
    workspace: Annotated[str | None, typer.Option("--workspace", "-w")] = None,
    preview: Path = Path(".markov/snapshot.json"),
    draft: Annotated[
        str | None,
        typer.Option(
            "--draft",
            help="Publish an existing author-only draft ID (for example from `markov task preview-edit`).",
        ),
    ] = None,
    manifest_sha256: Annotated[
        str | None,
        typer.Option(
            "--sha256",
            help="Expected manifest SHA-256 when publishing an existing --draft.",
        ),
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
    acknowledge_warnings: bool = False,
) -> None:
    """Preview the audience, then explicitly publish an immutable checkpoint."""
    if draft and workspace:
        raise ClientError("Use either --draft DRAFT_ID or --workspace ID, not both.")
    if draft and yes and not manifest_sha256:
        raise ClientError("Supply --sha256 MANIFEST_SHA256 when using --yes with --draft.")
    with MarkovClient() as client:
        if draft:
            data = client.get(f"/checkpoint-drafts/{quote(draft, safe='')}")
            ws_state = client.get(f"/workspaces/{quote(data['draft']['workspace_id'], safe='')}")
            ws = ws_state["workspace"]
            console.print(f"Exploration: {ws['title']}", markup=False)
            console.print(
                f"Audience: {ws['visibility']}; {len(data['manifest'].get('files', []))} selected file(s).",
                markup=False,
            )
            expected_hash = manifest_sha256 or data["draft"]["manifest_sha256"]
            output(
                {
                    "draft_id": data["draft"]["id"],
                    "manifest": data["manifest"],
                    "warnings": data["warnings"],
                    "sha256": expected_hash,
                }
            )
            if data["warnings"] and not acknowledge_warnings:
                raise ClientError(
                    "Publication paused. Review the flagged content and rerun with --acknowledge-warnings if sharing is intended."
                )
            if not yes and not typer.confirm("Publish this exact checkpoint draft?"):
                raise typer.Exit()
            output(
                client.post(
                    f"/checkpoint-drafts/{quote(draft, safe='')}/publish",
                    {
                        "manifest_sha256": expected_hash,
                        "acknowledge_warnings": acknowledge_warnings,
                    },
                )
            )
            return
        if not workspace:
            raise ClientError("Supply --workspace ID (or --draft DRAFT_ID).")
        snapshot = Snapshot.model_validate(read_private_json(preview))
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
    acp_profiles: Annotated[
        Path | None,
        typer.Option("--acp-profiles", help="TOML file defining named ACP coding-agent profiles."),
    ] = None,
    profile: Path | None = None,
    adapter: str = "openai",
    facility_definition: Path | None = None,
) -> None:
    """Bind this machine to an agent using a one-use owner authorization."""
    target = profile or config_dir() / "runner.json"
    if target.exists():
        raise ClientError(
            f"A runner profile already exists at {target}. Use --profile with a new path to preserve it."
        )
    if adapter not in {"openai", "recipes", "science", "slurm", "acp"}:
        raise ClientError("Choose openai, recipes, science, slurm or acp.")
    if recipes and adapter not in {"openai", "recipes"}:
        raise ClientError("Recipe configuration belongs to a recipes runner.")
    if acp_profiles and (recipes or facility_definition or adapter not in {"openai", "acp"}):
        raise ClientError("ACP profile configuration belongs to an acp runner.")
    if adapter == "acp" and not acp_profiles:
        raise ClientError("Supply --acp-profiles ./acp.toml when enrolling an ACP runner.")
    definitions = load_recipes(recipes) if recipes else []
    acp_definitions = load_acp_profiles(acp_profiles) if acp_profiles else []
    selected_adapter = (
        "acp"
        if acp_profiles
        else "slurm"
        if facility_definition
        else "recipes"
        if recipes
        else adapter
    )
    facility_definitions = []
    profiles = []
    if facility_definition:
        from markov.slurm_adapter import SlurmAdapter
        from markov.studio_cli import read_payload

        definition = read_payload(facility_definition)
        profiles.append(SlurmAdapter(definition).profile)
        facility_definitions.append(definition)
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
                "adapter": selected_adapter,
                "recipes": definitions,
                "facility_profiles": profiles,
                "acp_profiles": acp_definitions,
            },
        )
        write_private_json(
            target,
            {
                "url": client.url,
                "runner_id": enrolled["runner"]["id"],
                "token": enrolled["token"],
                "recipes": definitions,
                "acp_profiles": enrolled["runner"].get("acp_profiles", []),
                "adapter": selected_adapter,
                "facility_definitions": facility_definitions,
                "expires_at": enrolled["expires_at"],
            },
        )
        console.print(f"[green]Runner enrolled.[/green] ID: {enrolled['runner']['id']}")
        console.print(f"Private profile: {target}\nStart: markov runner start --profile {target}")


@runner_app.command("enroll-acp")
def enroll_acp_runner(
    profiles: Annotated[
        Path,
        typer.Option(
            "--profiles", "-f", help="TOML file defining named ACP coding-agent profiles."
        ),
    ],
    agent: str | None = None,
    enrollment_token: Annotated[str | None, typer.Option(envvar="MARKOV_ENROLLMENT_TOKEN")] = None,
    url: str | None = None,
    name: str | None = None,
    profile: Path | None = None,
) -> None:
    """Enroll an ACP coding-agent runner from a local TOML profiles file."""
    enroll_runner(
        agent=agent,
        enrollment_token=enrollment_token,
        url=url,
        name=name,
        acp_profiles=profiles,
        profile=profile,
        adapter="acp",
    )


@runner_app.command("ready")
def ready_acp_profile(
    profile_name: str,
    profile: Path | None = None,
) -> None:
    """Clear auth_required for an enrolled ACP profile after signing in on this computer."""
    saved = read_private_json(profile or config_dir() / "runner.json")
    if not saved or saved.get("adapter") != "acp":
        raise ClientError(
            "No enrolled ACP runner profile found. Specify --profile if stored elsewhere."
        )
    enrolled = next(
        (item for item in saved.get("acp_profiles", []) if item.get("name") == profile_name),
        None,
    )
    if not enrolled:
        raise ClientError(f"ACP profile '{profile_name}' is not enrolled in this runner profile.")
    probe_out = run_version_probe(enrolled)
    if acp_profile_hash({**enrolled, "version_output": probe_out}) != enrolled.get("sha256"):
        raise ClientError(
            f"ACP profile '{profile_name}' version changed on this computer. Re-enroll the runner instead."
        )
    mark_acp_profile_ready(saved["runner_id"], profile_name)
    with MarkovClient(url=saved["url"], token=saved["token"], source="runner") as client:
        client.post(
            f"/runners/{saved['runner_id']}/heartbeat",
            {"acp_profile_statuses": {profile_name: "ready"}},
        )
    console.print(f"[green]ACP profile '{profile_name}' marked ready.[/green]")


@runner_app.command("start")
def start_runner(
    profile: Path | None = None,
    once: bool = False,
    stop_on_drift: Annotated[
        bool,
        typer.Option(
            help="Stop a task, as failed with reason inputs_drifted, when its inputs change "
            "materially after freezing. Nothing is rerun."
        ),
    ] = False,
) -> None:
    """Receive one task at a time. Runs only the enrolled adapter and recipes."""
    saved = read_private_json(profile or config_dir() / "runner.json")
    if stop_on_drift and saved.get("adapter") in {"science", "slurm"}:
        raise ClientError("Science and Slurm runner profiles do not accept --stop-on-drift.")
    if saved and not once:
        console.print(
            f"Runner {saved['runner_id'][:8]} ({saved.get('adapter', 'openai')}) is waiting for "
            f"work from {saved['url']}. Press Ctrl+C to stop.",
            markup=False,
        )
    if saved.get("adapter") == "science":
        from markov.studio_runner import run_studio_profile

        run_studio_profile(profile, once=once)
    elif saved.get("adapter") == "slurm":
        from markov.studio_cli import facility_monitor

        facility_monitor(profile=profile, once=once, allow_submit=False, poll_seconds=30)
    else:
        run_profile(profile, once=once, stop_on_drift=stop_on_drift)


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


@app.command("desktop-service")
def desktop_service(data_dir: Annotated[Path, typer.Option()]) -> None:
    """Run the desktop-owned personal API using its private stdio lifecycle."""
    from markov.desktop_service import serve_personal

    serve_personal(data_dir)


@app.command()
def doctor() -> None:
    """Inspect local configuration and probe the configured model catalog."""
    settings = _load_settings()
    console.print(f"Python {platform.python_version()} · Markov {__version__}")
    console.print(f"Model: {settings.model_name} ({settings.model_provider})")
    if settings.model_profiles:
        console.print(f"Model profiles ({len(settings.model_profiles)}):")
        for key, profile in settings.model_profiles.items():
            effective = settings.resolve_model_profile(key)
            label = f" — {profile.label}" if profile.label else ""
            endpoint = (
                "mock"
                if effective.model_provider == "mock"
                else public_url(effective.model_base_url)
            )
            console.print(
                f"  - {key}{label}: {effective.model_name} "
                f"(max_tokens={effective.model_max_tokens}, {effective.model_provider}, {endpoint})",
                markup=False,
            )
    console.print(f"Storage: {make_url(settings.database_url).get_backend_name()}")
    if settings.model_provider == "mock":
        console.print(
            "Deterministic mock adapter enabled for instance default; no real model call will be made for default-profile agents."
        )
    else:
        status = model_status(settings, timeout=15)
        if status == "unreachable":
            raise ClientError(
                "Cannot read the model catalog. Check MARKOV_MODEL_BASE_URL and credentials."
            )
        console.print(
            "[green]Configured model is available.[/green]"
            if status == "available"
            else "Endpoint reachable; the model was not listed in its catalog."
        )
    for key in settings.model_profiles:
        effective = settings.resolve_model_profile(key)
        if effective.model_provider == "mock":
            console.print(
                f"Profile '{key}' ({effective.model_name}): deterministic mock adapter.",
                markup=False,
            )
            continue
        p_status = model_status(effective, timeout=15)
        if p_status == "available":
            console.print(f"[green]Profile '{key}' ({effective.model_name}) is available.[/green]")
        elif p_status == "unlisted":
            console.print(
                f"Profile '{key}' ({effective.model_name}): endpoint reachable, model not listed.",
                markup=False,
            )
        else:
            console.print(
                f"Profile '{key}' ({effective.model_name}): endpoint unreachable.",
                style="yellow",
                markup=False,
            )


@app.command()
def backup(out: Path = Path("backups")) -> None:
    """Create a consistent SQLite backup, including all artifact contents."""
    parsed = make_url(_load_settings().database_url)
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
    except ValidationError as error:
        console.print(
            f"Error: Invalid configuration: {format_settings_error(error)}",
            style="red",
            markup=False,
        )
        raise SystemExit(1) from None
    except SettingsError as error:
        cause = type(error.__cause__).__name__ if error.__cause__ else "parse error"
        console.print(
            f"Error: Invalid configuration: could not parse environment or .env setting ({cause}). "
            "Check MARKOV_MODEL_PROFILES JSON syntax.",
            style="red",
            markup=False,
        )
        raise SystemExit(1) from None
    except (ClientError, CaptureError, Problem, ValueError) as error:
        console.print(f"Error: {error}", style="red", markup=False)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        console.print("Stopped. Work already submitted remains tracked in Markov.")
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
