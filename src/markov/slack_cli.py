"""CLI subcommands for the Slack app v1 transport (`markov slack manifest|socket`)."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Annotated, Literal

import typer
from pydantic import ValidationError
from pydantic_settings import SettingsError

from markov.client import ClientError
from markov.config import Settings, format_settings_error, get_settings
from markov.db import Database
from markov.errors import Problem
from markov.migration import upgrade_database
from markov.slack import (
    SlackNotifier,
    SlackSocketClient,
    build_slack_manifest,
    build_slack_manifest_yaml,
)

app = typer.Typer(
    no_args_is_help=True,
    help="Generate Slack app manifests and run the outbound Socket Mode listener.",
)


def _load_settings() -> Settings:
    try:
        return get_settings()
    except ValidationError as error:
        raise ClientError(f"Invalid configuration: {format_settings_error(error)}") from None
    except SettingsError as error:
        cause = type(error.__cause__).__name__ if error.__cause__ else "parse error"
        raise ClientError(f"Invalid configuration: could not parse settings ({cause}).") from None


@app.command("manifest")
def slack_manifest_cmd(
    mode: Annotated[
        Literal["socket", "http"],
        typer.Option(
            "--mode", help="Transport mode: socket (recommended for HPC/firewalls) or http."
        ),
    ] = "socket",
    app_url: Annotated[
        str | None,
        typer.Option("--app-url", help="Markov hub URL for HTTP webhook routes."),
    ] = None,
    name: Annotated[
        str,
        typer.Option("--name", help="Slack app display name."),
    ] = "Markov",
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Print manifest JSON instead of YAML."),
    ] = False,
) -> None:
    """Print a ready-to-paste Slack App manifest (contains zero tokens or secrets)."""
    settings = _load_settings()
    target_url = app_url or settings.app_url
    try:
        if as_json:
            typer.echo(
                json.dumps(
                    build_slack_manifest(app_url=target_url, mode=mode, app_name=name),
                    indent=2,
                    ensure_ascii=False,
                )
            )
        else:
            typer.echo(
                build_slack_manifest_yaml(app_url=target_url, mode=mode, app_name=name),
                nl=False,
            )
    except Problem as error:
        raise ClientError(error.message, error.status, error.code) from error


@app.command("socket")
def slack_socket_cmd() -> None:
    """Run the outbound Slack Socket Mode listener and threaded result notifier."""
    settings = _load_settings()
    missing: list[str] = []
    if not settings.slack_app_token:
        missing.append("MARKOV_SLACK_APP_TOKEN (xapp-...)")
    if not settings.slack_bot_token:
        missing.append("MARKOV_SLACK_BOT_TOKEN (xoxb-...)")
    if missing:
        raise ClientError(
            f"{' and '.join(missing)} required to run Socket Mode. "
            "Configure them in .env on the server."
        )
    database = Database(settings.database_url)
    upgrade_database(database.engine)

    async def _run() -> None:
        socket_client = SlackSocketClient(database, settings)
        notifier = SlackNotifier(database, settings)
        tasks = [
            asyncio.create_task(socket_client.run()),
            asyncio.create_task(notifier.run()),
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            socket_client.stop()
            notifier.stop()
            for task in tasks:
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(*tasks, return_exceptions=True)

    try:
        typer.echo("Starting Markov Slack Socket Mode listener. Press Ctrl+C to stop.")
        asyncio.run(_run())
    except KeyboardInterrupt:
        pass
    finally:
        database.close()
