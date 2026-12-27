"""Slack app v1 HTTP API: human management routes and HMAC-signed inbound webhook routes."""

from __future__ import annotations

import contextlib
import json
import logging
from typing import Any, Literal
from urllib.parse import parse_qs

import anyio
from fastapi import APIRouter, BackgroundTasks, Query, Request
from fastapi.responses import PlainTextResponse

from markov.api.dependencies import DB, Config, Human
from markov.config import Settings
from markov.db import Database
from markov.errors import Problem
from markov.schemas import SlackChannelBindingCreate
from markov.slack import (
    SlackApiClient,
    SlackCommandOutcome,
    SlackInteractionOutcome,
    SlackNotifier,
    bind_channel,
    build_slack_manifest,
    build_slack_manifest_yaml,
    create_link_code,
    delete_user_slack_identity,
    handle_slack_command,
    handle_slack_event,
    handle_slack_interaction,
    list_workspace_bindings,
    slack_status_view,
    unbind_channel,
    verify_slack_signature,
)
from markov.views import record

logger = logging.getLogger("markov.slack.api")
router = APIRouter(prefix="/v1", tags=["slack integration"])


def _form_field(fields: dict[str, list[str]], key: str) -> str:
    values = fields.get(key)
    return values[0] if values else ""


def _slack_api_client(request: Request, config: Settings) -> SlackApiClient | None:
    override = getattr(request.app.state, "slack_api_client", None)
    if override is not None:
        return override
    if config.slack_bot_token:
        return SlackApiClient(config)
    return None


async def _verified_raw_body(request: Request, config: Config) -> bytes:
    raw = await request.body()
    verify_slack_signature(
        config.slack_signing_secret,
        request.headers.get("x-slack-request-timestamp"),
        request.headers.get("x-slack-signature"),
        raw,
    )
    return raw


async def _deliver_link_background(
    database: Database,
    config: Settings,
    link_id: str,
    api_client: SlackApiClient,
) -> None:
    with contextlib.suppress(Exception):
        await SlackNotifier(database, config).deliver_link(link_id, client=api_client)


async def _process_event_background(
    database: Database,
    config: Settings,
    payload: dict[str, Any],
    raw_seed: str,
    api_client: SlackApiClient | None,
) -> None:
    def _run() -> dict[str, Any]:
        with database.session(write=True) as db:
            return handle_slack_event(db, config, payload, raw_seed=raw_seed)

    try:
        result = await anyio.to_thread.run_sync(_run)
    except Exception:
        logger.warning("Background Slack event callback failed.")
        return
    if (
        api_client is not None
        and result.get("hint")
        and result.get("channel_id")
        and result.get("user_id")
    ):
        with contextlib.suppress(Exception):
            await api_client.post_ephemeral(
                str(result["channel_id"]),
                str(result["user_id"]),
                str(result["hint"]),
            )


async def _post_interaction_background(
    api_client: SlackApiClient,
    outcome: SlackInteractionOutcome,
) -> None:
    with contextlib.suppress(Exception):
        await api_client.post_message(
            outcome.channel_id,
            outcome.text,
            blocks=outcome.blocks,
            thread_ts=outcome.thread_ts or None,
        )


@router.get("/slack/status")
def get_slack_status(user: Human, db: DB, config: Config) -> dict[str, Any]:
    return slack_status_view(db, user.id, config)


@router.post("/slack/link-codes", status_code=201)
def post_slack_link_code(user: Human, db: DB, request: Request) -> dict[str, Any]:
    request.app.state.limiter.check(f"slack_link:{user.id}", 15)
    return create_link_code(db, user.id, client_header=request.headers.get("x-markov-client"))


@router.delete("/slack/identities/{identity_id}")
def delete_slack_identity(
    identity_id: str, user: Human, db: DB, request: Request
) -> dict[str, Any]:
    delete_user_slack_identity(
        db, user.id, identity_id, client_header=request.headers.get("x-markov-client")
    )
    return {"ok": True, "id": identity_id}


@router.get(
    "/slack/manifest",
    response_model=None,
    responses={
        200: {
            "description": "Slack App manifest in JSON (with embedded YAML) or raw YAML.",
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "mode": {"type": "string", "enum": ["socket", "http"]},
                            "app_url": {"type": "string"},
                            "manifest": {"type": "object"},
                            "yaml": {"type": "string"},
                        },
                    }
                },
                "application/yaml": {"schema": {"type": "string"}},
            },
        }
    },
)
def get_slack_manifest(
    user: Human,
    config: Config,
    mode: Literal["socket", "http"] = Query(default="socket"),
    format: Literal["json", "yaml"] = Query(default="json"),
    app_url: str | None = Query(default=None, max_length=500),
    app_name: str = Query(default="Markov", min_length=1, max_length=40),
) -> dict[str, Any] | PlainTextResponse:
    del user  # Authenticated human credential required.
    target_url = app_url or config.app_url
    yaml_text = build_slack_manifest_yaml(app_url=target_url, mode=mode, app_name=app_name)
    if format == "yaml":
        return PlainTextResponse(yaml_text, media_type="application/yaml")
    manifest = build_slack_manifest(app_url=target_url, mode=mode, app_name=app_name)
    return {
        "mode": mode,
        "app_url": target_url.rstrip("/"),
        "manifest": manifest,
        "yaml": yaml_text,
    }


@router.get("/workspaces/{workspace_id}/slack-bindings")
def get_workspace_slack_bindings(workspace_id: str, user: Human, db: DB) -> list[dict[str, Any]]:
    return list_workspace_bindings(db, user.id, workspace_id)


@router.post("/workspaces/{workspace_id}/slack-bindings", status_code=201)
def post_workspace_slack_binding(
    workspace_id: str,
    data: SlackChannelBindingCreate,
    user: Human,
    db: DB,
    request: Request,
) -> dict[str, Any]:
    binding = bind_channel(
        db,
        user.id,
        workspace_id,
        data,
        client_header=request.headers.get("x-markov-client"),
    )
    return record(binding)


@router.delete("/slack-bindings/{binding_id}")
def delete_workspace_slack_binding(
    binding_id: str, user: Human, db: DB, request: Request
) -> dict[str, Any]:
    binding = unbind_channel(
        db, user.id, binding_id, client_header=request.headers.get("x-markov-client")
    )
    return {"ok": True, "id": binding.id}


@router.post(
    "/slack/commands",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/x-www-form-urlencoded": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "team_id": {"type": "string"},
                            "channel_id": {"type": "string"},
                            "user_id": {"type": "string"},
                            "user_name": {"type": "string"},
                            "command": {"type": "string"},
                            "text": {"type": "string"},
                            "trigger_id": {"type": "string"},
                        },
                    }
                }
            },
        }
    },
)
async def slack_commands(
    request: Request, config: Config, background: BackgroundTasks
) -> dict[str, Any]:
    """HMAC-verified Slack `/markov` slash command receiver; all DB work runs off the ASGI loop.

    Outbound Slack `chat.postMessage` for `ask`/`run` runs via `BackgroundTasks` (and `SlackNotifier`
    retry claims) so the webhook acknowledges well within Slack's 3-second window and captures the
    root message `ts` for threaded completion updates.
    """
    raw_body = await _verified_raw_body(request, config)
    try:
        raw_text_body = raw_body.decode("utf-8")
    except UnicodeDecodeError as error:
        raise Problem(400, "INVALID_PAYLOAD", "Slack command body must be UTF-8.") from error
    fields = parse_qs(raw_text_body, keep_blank_values=True)
    team_id = _form_field(fields, "team_id")
    channel_id = _form_field(fields, "channel_id")
    user_id = _form_field(fields, "user_id")
    user_name = _form_field(fields, "user_name")
    text = _form_field(fields, "text")
    trigger_id = _form_field(fields, "trigger_id")
    if text.strip().lower().startswith("link"):
        request.app.state.limiter.check(f"slack_link_consume:{team_id}:{user_id}", 15)
    database = request.app.state.database

    def _run() -> SlackCommandOutcome:
        try:
            with database.session(write=True) as db:
                return handle_slack_command(
                    db,
                    config,
                    slack_team_id=team_id,
                    slack_channel_id=channel_id,
                    slack_user_id=user_id,
                    slack_username=user_name,
                    raw_text=text,
                    trigger_id=trigger_id,
                    raw_seed=raw_text_body,
                )
        except Problem as error:
            return SlackCommandOutcome(
                response_type="ephemeral",
                text=error.message,
                blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": error.message}}],
                ok=False,
                error=error.code,
                channel_id=channel_id,
                user_id=user_id,
            )

    outcome = await anyio.to_thread.run_sync(_run)
    payload = outcome.to_http_payload()
    api_client = _slack_api_client(request, config)
    if outcome.thread_link_id and api_client is not None:
        # Post the canonical in-channel root message asynchronously via transactional claim
        # so we capture its `ts` for threaded updates and never double-post in-channel.
        payload["response_type"] = "ephemeral"
        background.add_task(
            _deliver_link_background,
            database,
            config,
            outcome.thread_link_id,
            api_client,
        )
    return payload


@router.post(
    "/slack/events",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string"},
                            "challenge": {"type": "string"},
                            "team_id": {"type": "string"},
                            "event_id": {"type": "string"},
                            "event": {"type": "object"},
                        },
                    }
                }
            },
        }
    },
)
async def slack_events(
    request: Request, config: Config, background: BackgroundTasks
) -> dict[str, Any]:
    """HMAC-verified Slack Events API receiver; acknowledges immediately and runs off-loop.

    Plain `@mentions` record discussion only and never create work requests or tasks.
    """
    raw_body = await _verified_raw_body(request, config)
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise Problem(400, "INVALID_JSON", "Invalid Slack event JSON payload.") from error
    if not isinstance(payload, dict):
        raise Problem(400, "INVALID_JSON", "Slack event payload must be a JSON object.")
    if payload.get("type") == "url_verification":
        return {"challenge": str(payload.get("challenge") or "")}
    if payload.get("type") != "event_callback":
        return {"ok": True}

    database = request.app.state.database
    raw_seed = raw_body.decode("utf-8", errors="replace")
    api_client = _slack_api_client(request, config)
    background.add_task(
        _process_event_background,
        database,
        config,
        payload,
        raw_seed,
        api_client,
    )
    return {"ok": True, "accepted": True}


@router.post(
    "/slack/interactions",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/x-www-form-urlencoded": {
                    "schema": {
                        "type": "object",
                        "required": ["payload"],
                        "properties": {"payload": {"type": "string"}},
                    }
                }
            },
        }
    },
)
async def slack_interactions(
    request: Request, config: Config, background: BackgroundTasks
) -> dict[str, Any]:
    """HMAC-verified Slack interactive action receiver for version-bound approval buttons."""
    raw_body = await _verified_raw_body(request, config)
    try:
        raw_text_body = raw_body.decode("utf-8")
    except UnicodeDecodeError as error:
        raise Problem(400, "INVALID_PAYLOAD", "Slack interaction body must be UTF-8.") from error
    fields = parse_qs(raw_text_body, keep_blank_values=True)
    raw_payload = _form_field(fields, "payload")
    if not raw_payload:
        raise Problem(400, "INVALID_PAYLOAD", "Missing Slack interaction payload.")
    try:
        payload = json.loads(raw_payload)
    except ValueError as error:
        raise Problem(400, "INVALID_JSON", "Invalid Slack interaction JSON payload.") from error
    if not isinstance(payload, dict):
        raise Problem(400, "INVALID_JSON", "Slack interaction payload must be a JSON object.")

    database = request.app.state.database

    def _run() -> SlackInteractionOutcome:
        with database.session(write=True) as db:
            return handle_slack_interaction(db, config, payload, raw_seed=raw_payload)

    outcome = await anyio.to_thread.run_sync(_run)
    api_client = _slack_api_client(request, config)
    if outcome.ok and not outcome.duplicate and outcome.channel_id and api_client is not None:
        background.add_task(_post_interaction_background, api_client, outcome)
    return outcome.to_http_payload()
