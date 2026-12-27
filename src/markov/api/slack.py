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
    is_valid_slack_response_url,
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


async def _process_command_background(
    database: Database,
    config: Settings,
    *,
    team_id: str,
    channel_id: str,
    user_id: str,
    user_name: str,
    text: str,
    trigger_id: str,
    raw_seed: str,
    response_url: str,
    api_client: SlackApiClient | None,
) -> None:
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
                    raw_seed=raw_seed,
                )
        except Problem as error:
            return SlackCommandOutcome(
                response_type="ephemeral",
                text=error.message,
                blocks=[],
                ok=False,
                error=error.code,
                channel_id=channel_id,
                user_id=user_id,
            )

    try:
        outcome = await anyio.to_thread.run_sync(_run)
    except Exception:
        logger.warning("Background Slack command execution failed.")
        return
    if outcome.ok and outcome.thread_link_id and api_client is not None:
        with contextlib.suppress(Exception):
            await SlackNotifier(database, config).deliver_link(
                outcome.thread_link_id, client=api_client
            )
    elif not outcome.ok:
        client = api_client or SlackApiClient(config)
        with contextlib.suppress(Exception):
            if is_valid_slack_response_url(response_url):
                await client.post_response_url(
                    response_url, outcome.text, response_type="ephemeral"
                )
            elif api_client is not None and channel_id and user_id:
                await api_client.post_ephemeral(channel_id, user_id, outcome.text)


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


async def _process_interaction_background(
    database: Database,
    config: Settings,
    payload: dict[str, Any],
    raw_seed: str,
    api_client: SlackApiClient | None,
) -> None:
    def _run() -> SlackInteractionOutcome:
        with database.session(write=True) as db:
            return handle_slack_interaction(db, config, payload, raw_seed=raw_seed)

    try:
        outcome = await anyio.to_thread.run_sync(_run)
    except Problem as error:
        ch = str((payload.get("channel") or {}).get("id") or "")
        uid = str((payload.get("user") or {}).get("id") or "")
        if api_client is not None and ch and uid:
            with contextlib.suppress(Exception):
                await api_client.post_ephemeral(ch, uid, error.message)
        return
    except Exception:
        logger.warning("Background Slack interaction processing failed.")
        return

    if api_client is None or not outcome.ok or outcome.duplicate:
        return
    # Declined -> cancelled updates go through SlackNotifier so `last_notified_status`
    # advances ONLY after `chat.postMessage` succeeds (and retries cleanly on error).
    if outcome.status == "cancelled" and outcome.thread_link_id:
        with contextlib.suppress(Exception):
            await SlackNotifier(database, config).deliver_link(
                outcome.thread_link_id, client=api_client
            )
    elif outcome.channel_id:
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
                            "response_url": {"type": "string"},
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

    When Slack supplies a valid `https://hooks.slack.com/` `response_url` on `ask`/`run`,
    execution and root channel posting run asynchronously via `BackgroundTasks` with an
    immediate ephemeral acknowledgement. Ephemeral acks never carry interactive approval
    buttons — canonical Approve/Decline buttons live only on the durable root channel post.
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
    response_url = _form_field(fields, "response_url")
    subcommand = text.strip().split(None, 1)[0].casefold() if text.strip() else ""
    if subcommand == "link":
        request.app.state.limiter.check(f"slack_link_consume:{team_id}:{user_id}", 15)
    database = request.app.state.database
    api_client = _slack_api_client(request, config)

    # Fast <3s ack path for `ask`/`run` when Slack supplies an official response_url.
    # Never queues `/markov link` so raw one-use codes never enter background state.
    if subcommand in {"ask", "run"} and is_valid_slack_response_url(response_url):
        background.add_task(
            _process_command_background,
            database,
            config,
            team_id=team_id,
            channel_id=channel_id,
            user_id=user_id,
            user_name=user_name,
            text=text,
            trigger_id=trigger_id,
            raw_seed=raw_text_body,
            response_url=response_url,
            api_client=api_client,
        )
        return {
            "response_type": "ephemeral",
            "text": "Accepted — working on it…",
        }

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
    if outcome.thread_link_id:
        # Keep the ephemeral slash-command ack plain (text + hub link only, NO approval buttons);
        # canonical Approve/Decline buttons live only on the durable root channel post.
        payload["response_type"] = "ephemeral"
        payload.pop("blocks", None)
        if api_client is not None:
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
    """HMAC-verified Slack interactive action receiver; acks immediately and resolves off-loop."""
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
    api_client = _slack_api_client(request, config)
    background.add_task(
        _process_interaction_background,
        database,
        config,
        payload,
        raw_payload,
        api_client,
    )
    return {"ok": True}
