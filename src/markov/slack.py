"""Slack app v1 transport: one thin @Markov app keeping Markov as sole system of record.

Security invariants:
- Slack workspace membership alone grants zero access; every user links explicitly via a
  short-lived (15 min), one-use SHA-256-hashed link code.
- Plain Slack @mentions and channel messages record discussion only and NEVER create work
  requests or tasks.
- Explicit `/markov ask` and `/markov run` route through `submit_request` with current
  `policy.py` authorization, frozen checkpoints, and deterministic idempotency keys.
- Approval buttons bind exact `approval_id` + `manifest_sha256` and enforce the exact named
  agent owner through `approve_task`.
- All inbound webhooks verify constant-time HMAC-SHA256 signatures with a 300s replay window
  and deduplicate retries durably in `slack_deliveries`.
- Server-only `MARKOV_SLACK_*` tokens never enter `/v1/config`, `/v1/slack/status`, manifests,
  task contexts, events, or logs.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import re
import secrets
import shlex
import ssl
import struct
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

import anyio
import httpx
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from markov.collaboration import MENTION, principals, send_message, submit_request
from markov.config import Settings
from markov.db import Database, persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import (
    Agent,
    Approval,
    Checkpoint,
    Runner,
    SlackChannelBinding,
    SlackDelivery,
    SlackIdentity,
    SlackLinkCode,
    SlackThreadLink,
    Task,
    User,
    WorkRequest,
    Workspace,
    new_id,
)
from markov.policy import (
    can_see_workspace,
    require_slack_mutation_client,
    resolve_slack_channel_workspace,
    resolve_slack_user,
    slack_binding_manage_access,
    slack_identity_access,
    slack_workspace_bind_access,
    workspace_access,
)
from markov.realtime import broker
from markov.schemas import MessageCreate, RequestCreate, SlackChannelBindingCreate
from markov.security import sha256
from markov.snapshots import redact_secrets
from markov.tasks import ACTIVE, approve_task, scope_fields
from markov.views import record

logger = logging.getLogger("markov.slack")

LINK_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
LINK_CODE_LENGTH = 10
LINK_CODE_TTL_SECONDS = 15 * 60
SLACK_TIMESTAMP_RE = re.compile(r"^\d{1,15}$")
HEX_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SLACK_USER_TOKEN = re.compile(r"<@([UW][A-Z0-9_]+)(?:\|([^>]+))?>")
SLACK_CHANNEL_TOKEN = re.compile(r"<#([CG][A-Z0-9_]+)(?:\|([^>]+))?>")
SLACK_LINK_TOKEN = re.compile(r"<(https?://[^|>]+)\|([^>]+)>")
SLACK_BARE_LINK = re.compile(r"<(https?://[^>]+)>")
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_MAX_MESSAGE_BYTES = 1024 * 1024
NOTIFIABLE_TASK_STATUSES = frozenset(
    {"approval_required", "succeeded", "failed", "cancelled", "reconciling"}
)


@dataclass(frozen=True)
class SlackCommandOutcome:
    response_type: Literal["ephemeral", "in_channel"]
    text: str
    blocks: list[dict[str, Any]]
    ok: bool = True
    error: str | None = None
    duplicate: bool = False
    thread_link_id: str | None = None
    channel_id: str = ""
    user_id: str = ""
    task_id: str | None = None
    request_id: str | None = None
    approval_id: str | None = None

    def to_http_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "response_type": self.response_type,
            "text": self.text,
            "ok": self.ok,
        }
        if self.blocks:
            payload["blocks"] = self.blocks
        if self.error:
            payload["error"] = self.error
        if self.duplicate:
            payload["duplicate"] = True
        if self.request_id:
            payload["request_id"] = self.request_id
        if self.task_id:
            payload["task_id"] = self.task_id
        if self.approval_id:
            payload["approval_id"] = self.approval_id
        return payload


@dataclass(frozen=True)
class SlackInteractionOutcome:
    ok: bool
    text: str
    blocks: list[dict[str, Any]]
    duplicate: bool = False
    task_id: str | None = None
    status: str | None = None
    approval_id: str | None = None
    thread_link_id: str | None = None
    channel_id: str = ""
    user_id: str = ""
    thread_ts: str = ""

    def to_http_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": self.ok,
            "text": self.text,
        }
        if self.blocks:
            payload["blocks"] = self.blocks
        if self.duplicate:
            payload["duplicate"] = True
        if self.task_id:
            payload["task_id"] = self.task_id
        if self.status:
            payload["status"] = self.status
        if self.approval_id:
            payload["approval_id"] = self.approval_id
        return payload


def normalize_link_code(raw: str) -> str:
    cleaned = re.sub(r"[^A-Z0-9]", "", raw.strip().upper())
    if cleaned.startswith("MK") and len(cleaned) == LINK_CODE_LENGTH + 2:
        cleaned = cleaned[2:]
    return cleaned


def slack_idempotency_key(dedup_key: str) -> str:
    candidate = f"slack:{dedup_key}"
    if len(candidate) <= 100:
        return candidate
    return f"slack:{sha256(dedup_key)[:40]}"


def _bounded_dedup_key(prefix: str, raw: str) -> str:
    candidate = f"{prefix}:{raw}"
    if len(candidate) <= 160:
        return candidate
    return f"{prefix}:{sha256(raw)}"


def verify_slack_signature(
    signing_secret: str,
    timestamp: str | None,
    signature: str | None,
    raw_body: bytes,
    *,
    now: float | None = None,
    max_skew_seconds: int = 300,
) -> None:
    """Verify Slack's HMAC-SHA256 webhook signature in constant time with replay-window enforcement."""
    if not signing_secret:
        raise Problem(
            503,
            "SLACK_NOT_CONFIGURED",
            "Configure MARKOV_SLACK_SIGNING_SECRET on the server before receiving Slack webhooks.",
        )
    if not timestamp or not signature:
        raise Problem(401, "SLACK_SIGNATURE_MISSING", "Missing Slack signature headers.")
    ts_clean = timestamp.strip()
    if not SLACK_TIMESTAMP_RE.fullmatch(ts_clean):
        raise Problem(401, "SLACK_SIGNATURE_INVALID", "Invalid Slack request timestamp.")
    sent_at = int(ts_clean)
    current = time.time() if now is None else now
    if abs(current - sent_at) > max_skew_seconds:
        raise Problem(
            401,
            "SLACK_SIGNATURE_EXPIRED",
            "Slack request timestamp is outside the allowed replay window.",
        )
    basestring = f"v0:{ts_clean}:".encode() + raw_body
    expected = (
        "v0=" + hmac.new(signing_secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()
    )
    if not hmac.compare_digest(expected, signature):
        raise Problem(401, "SLACK_SIGNATURE_INVALID", "Slack request signature check failed.")


def is_valid_slack_response_url(url: str | None) -> bool:
    """Only allow official Slack HTTPS response_url hooks (prevents SSRF)."""
    if not url:
        return False
    parsed = urlsplit(url.strip())
    return (
        parsed.scheme == "https"
        and parsed.hostname == "hooks.slack.com"
        and parsed.port in {None, 443}
        and parsed.username is None
        and parsed.password is None
        and parsed.path.startswith("/")
        and len(parsed.path) > 1
    )


def format_webhook_urls(app_url: str) -> dict[str, str]:
    base = app_url.rstrip("/")
    return {
        "commands": f"{base}/v1/slack/commands",
        "events": f"{base}/v1/slack/events",
        "interactions": f"{base}/v1/slack/interactions",
    }


def validate_manifest_app_url(app_url: str) -> str:
    cleaned = app_url.strip()
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise Problem(422, "INVALID_APP_URL", "app_url must be a valid http:// or https:// URL.")
    if parsed.username or parsed.password:
        raise Problem(422, "INVALID_APP_URL", "app_url must not contain embedded credentials.")
    return cleaned.rstrip("/")


def build_slack_manifest(
    *,
    app_url: str = "http://localhost:8000",
    mode: Literal["socket", "http"] = "socket",
    app_name: str = "Markov",
    slash_command: str = "/markov",
) -> dict[str, Any]:
    """Build a Slack App manifest without any secrets or tokens."""
    safe_name = app_name.strip()[:40] or "Markov"
    base = validate_manifest_app_url(app_url)
    use_socket = mode == "socket"
    urls = format_webhook_urls(base)
    command_spec: dict[str, Any] = {
        "command": slash_command if slash_command.startswith("/") else f"/{slash_command}",
        "description": "Link Markov accounts, check status, and file bounded work requests",
        "usage_hint": "ask @agent <question> | run <recipe> @agent [note] | status | checkpoint | link <code>",
        "should_escape": True,
    }
    if not use_socket:
        command_spec["url"] = urls["commands"]

    interactivity: dict[str, Any] = {"is_enabled": True}
    if not use_socket:
        interactivity["request_url"] = urls["interactions"]

    events: dict[str, Any] = {
        "bot_events": [
            "app_mention",
            "message.channels",
            "message.groups",
        ]
    }
    if not use_socket:
        events["request_url"] = urls["events"]

    return {
        "display_information": {
            "name": safe_name,
            "description": "Shared state and version-bound personal agents for Markov collaborations",
            "background_color": "#173e35",
        },
        "features": {
            "bot_user": {
                "display_name": safe_name,
                "always_online": True,
            },
            "slash_commands": [command_spec],
        },
        "oauth_config": {
            "scopes": {
                "bot": [
                    "app_mentions:read",
                    "channels:history",
                    "groups:history",
                    "chat:write",
                    "commands",
                ]
            }
        },
        "settings": {
            "event_subscriptions": events,
            "interactivity": interactivity,
            "org_deploy_enabled": False,
            "socket_mode_enabled": use_socket,
            "token_rotation_enabled": False,
        },
    }


def _yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    # Always quote YAML string scalars so numeric/boolean-like strings (e.g. "2026")
    # always parse back as strings in YAML 1.1 and 1.2 parsers.
    return json.dumps(str(value), ensure_ascii=False)


def _dump_yaml(value: Any, indent: int = 0) -> list[str]:
    pad = " " * indent
    if isinstance(value, dict):
        lines: list[str] = []
        for k, v in value.items():
            if isinstance(v, (dict, list)):
                lines.append(f"{pad}{k}:")
                lines.extend(_dump_yaml(v, indent + 2))
            else:
                lines.append(f"{pad}{k}: {_yaml_scalar(v)}")
        return lines
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, dict):
                entries = list(item.items())
                first_k, first_v = entries[0]
                if isinstance(first_v, (dict, list)):
                    lines.append(f"{pad}- {first_k}:")
                    lines.extend(_dump_yaml(first_v, indent + 4))
                else:
                    lines.append(f"{pad}- {first_k}: {_yaml_scalar(first_v)}")
                for rest_k, rest_v in entries[1:]:
                    if isinstance(rest_v, (dict, list)):
                        lines.append(f"{pad}  {rest_k}:")
                        lines.extend(_dump_yaml(rest_v, indent + 4))
                    else:
                        lines.append(f"{pad}  {rest_k}: {_yaml_scalar(rest_v)}")
            else:
                lines.append(f"{pad}- {_yaml_scalar(item)}")
        return lines
    return [f"{pad}{_yaml_scalar(value)}"]


def build_slack_manifest_yaml(
    *,
    app_url: str = "http://localhost:8000",
    mode: Literal["socket", "http"] = "socket",
    app_name: str = "Markov",
) -> str:
    manifest = build_slack_manifest(app_url=app_url, mode=mode, app_name=app_name)
    return "\n".join(_dump_yaml(manifest)) + "\n"


def slack_status_view(db: Session, user_id: str, settings: Settings) -> dict[str, Any]:
    """Safe status response: transport-specific readiness booleans, URLs, and caller's own linked identities; zero tokens."""
    identities = list_user_slack_identities(db, user_id)
    signing_configured = bool(settings.slack_signing_secret)
    bot_configured = bool(settings.slack_bot_token)
    app_token_configured = bool(settings.slack_app_token)
    socket_ready = app_token_configured and bot_configured
    http_ready = signing_configured and bot_configured
    missing: list[str] = []
    if settings.slack_socket_mode:
        if not app_token_configured:
            missing.append("MARKOV_SLACK_APP_TOKEN")
        if not bot_configured:
            missing.append("MARKOV_SLACK_BOT_TOKEN")
        configured = socket_ready
    else:
        if not signing_configured:
            missing.append("MARKOV_SLACK_SIGNING_SECRET")
        if not bot_configured:
            missing.append("MARKOV_SLACK_BOT_TOKEN")
        configured = http_ready
    return {
        "configured": configured,
        "signing_configured": signing_configured,
        "bot_configured": bot_configured,
        "app_token_configured": app_token_configured,
        "socket_mode": bool(settings.slack_socket_mode),
        "socket_ready": socket_ready,
        "http_ready": http_ready,
        "missing": missing,
        "webhook_urls": format_webhook_urls(settings.app_url),
        "identities": identities,
    }


def list_user_slack_identities(db: Session, user_id: str) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(SlackIdentity)
        .where(SlackIdentity.user_id == user_id)
        .order_by(SlackIdentity.created_at.desc())
    )
    return [record(row) for row in rows]


def create_link_code(
    db: Session, user_id: str, *, client_header: str | None = None
) -> dict[str, Any]:
    """Generate a 15-minute one-use link code, storing only its SHA-256 hash."""
    require_slack_mutation_client(client_header)
    raw = "".join(secrets.choice(LINK_CODE_ALPHABET) for _ in range(LINK_CODE_LENGTH))
    formatted = f"MK-{raw[:5]}-{raw[5:]}"
    expires_at = time.time() + LINK_CODE_TTL_SECONDS
    persist(
        db,
        SlackLinkCode(
            user_id=user_id,
            code_hash=sha256(raw),
            expires_at=expires_at,
        ),
    )
    return {
        "code": formatted,
        "command": f"/markov link {formatted}",
        "expires_at": expires_at,
    }


def delete_user_slack_identity(
    db: Session, user_id: str, identity_id: str, *, client_header: str | None = None
) -> None:
    require_slack_mutation_client(client_header)
    identity = slack_identity_access(db, user_id, identity_id)
    db.delete(identity)
    db.flush()


def list_workspace_bindings(db: Session, user_id: str, workspace_id: str) -> list[dict[str, Any]]:
    workspace = workspace_access(db, user_id, workspace_id)
    rows = db.scalars(
        select(SlackChannelBinding)
        .where(SlackChannelBinding.workspace_id == workspace.id)
        .order_by(SlackChannelBinding.created_at.asc())
    )
    return [record(row) for row in rows]


def bind_channel(
    db: Session,
    user_id: str,
    workspace_id: str,
    data: SlackChannelBindingCreate,
    *,
    client_header: str | None = None,
) -> SlackChannelBinding:
    workspace = slack_workspace_bind_access(
        db, user_id, workspace_id, client_header, check_archived=True
    )
    existing = db.scalar(
        select(SlackChannelBinding).where(
            SlackChannelBinding.slack_team_id == data.slack_team_id,
            SlackChannelBinding.slack_channel_id == data.slack_channel_id,
        )
    )
    if existing:
        if existing.workspace_id == workspace.id:
            raise conflict("This Slack channel is already bound to this exploration.")
        raise conflict("This Slack channel is already bound to another exploration.")
    channel_name = data.channel_name.lstrip("#").strip()
    try:
        with db.begin_nested():
            binding = persist(
                db,
                SlackChannelBinding(
                    **scope_fields(workspace),
                    slack_team_id=data.slack_team_id,
                    slack_channel_id=data.slack_channel_id,
                    channel_name=channel_name,
                    rich_previews=data.rich_previews,
                    created_by=user_id,
                ),
            )
    except IntegrityError:
        raise conflict("This Slack channel is already bound.") from None
    label = f"#{channel_name}" if channel_name else data.slack_channel_id
    emit(
        db,
        workspace,
        "slack.channel_bound",
        f"Bound Slack channel {label}",
        user_id,
        refs={
            "binding_id": binding.id,
            "slack_team_id": binding.slack_team_id,
            "slack_channel_id": binding.slack_channel_id,
            "channel_name": binding.channel_name,
        },
    )
    return binding


def unbind_channel(
    db: Session,
    user_id: str,
    binding_id: str,
    *,
    client_header: str | None = None,
) -> SlackChannelBinding:
    binding, workspace = slack_binding_manage_access(db, user_id, binding_id, client_header)
    label = f"#{binding.channel_name}" if binding.channel_name else binding.slack_channel_id
    refs = {
        "binding_id": binding.id,
        "slack_team_id": binding.slack_team_id,
        "slack_channel_id": binding.slack_channel_id,
        "channel_name": binding.channel_name,
    }
    db.delete(binding)
    db.flush()
    emit(
        db,
        workspace,
        "slack.channel_unbound",
        f"Unbound Slack channel {label}",
        user_id,
        refs=refs,
    )
    return binding


def _claim_delivery(
    db: Session, dedup_key: str, kind: str
) -> tuple[SlackDelivery | None, SlackDelivery | None]:
    """Claim a durable deduplication row. Returns (new_delivery, None) or (None, existing)."""
    try:
        with db.begin_nested():
            delivery = persist(
                db,
                SlackDelivery(
                    dedup_key=dedup_key,
                    kind=kind,
                    status="processing",
                    response_summary="",
                ),
            )
            return delivery, None
    except IntegrityError:
        existing = db.scalar(
            select(SlackDelivery)
            .where(SlackDelivery.dedup_key == dedup_key)
            .execution_options(populate_existing=True)
        )
        if existing is None:
            raise
        return None, existing


def _consume_link_code(
    db: Session,
    slack_team_id: str,
    slack_user_id: str,
    raw_code: str,
    *,
    slack_username: str = "",
) -> User:
    if not slack_team_id or not slack_user_id:
        raise Problem(400, "INVALID_LINK_REQUEST", "Missing Slack workspace or user identifier.")
    normalized = normalize_link_code(raw_code)
    if len(normalized) < 6:
        raise Problem(
            400,
            "INVALID_LINK_CODE",
            "This link code is invalid, expired, or already used. Generate a new one in Markov.",
        )
    now = time.time()
    code_row = db.scalar(
        select(SlackLinkCode)
        .where(SlackLinkCode.code_hash == sha256(normalized))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not code_row or code_row.consumed_at is not None or code_row.expires_at <= now:
        raise Problem(
            400,
            "INVALID_LINK_CODE",
            "This link code is invalid, expired, or already used. Generate a new one in Markov.",
        )
    user = db.get(User, code_row.user_id, populate_existing=True)
    if not user or not user.active:
        raise Problem(403, "SLACK_USER_INACTIVE", "The Markov account for this code is inactive.")
    existing = db.scalar(
        select(SlackIdentity)
        .where(
            SlackIdentity.slack_team_id == slack_team_id,
            SlackIdentity.slack_user_id == slack_user_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    safe_username = slack_username.strip()[:128]
    if existing:
        if existing.user_id != user.id:
            raise conflict(
                "This Slack account is already linked to another Markov account. Unlink it in Markov first."
            )
        if safe_username:
            existing.slack_username = safe_username
    else:
        persist(
            db,
            SlackIdentity(
                user_id=user.id,
                slack_team_id=slack_team_id,
                slack_user_id=slack_user_id,
                slack_username=safe_username,
            ),
        )
    code_row.consumed_at = now
    db.flush()
    return user


def _workspace_url(app_url: str, workspace_id: str, suffix: str = "") -> str:
    return f"{app_url.rstrip('/')}/explorations/{workspace_id}{suffix}"


def _short_excerpt(text: str, limit: int = 360) -> str:
    cleaned = " ".join(redact_secrets(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def _approval_action_value(approval_id: str, manifest_sha256: str) -> str:
    return json.dumps(
        {"approval_id": approval_id, "manifest_sha256": manifest_sha256},
        separators=(",", ":"),
        sort_keys=True,
    )


def _approval_buttons_block(approval_id: str, manifest_sha256: str) -> dict[str, Any]:
    value = _approval_action_value(approval_id, manifest_sha256)
    return {
        "type": "actions",
        "block_id": f"markov_approval_{approval_id}",
        "elements": [
            {
                "type": "button",
                "action_id": "markov_approve",
                "style": "primary",
                "text": {"type": "plain_text", "text": "Approve exact manifest"},
                "value": value,
            },
            {
                "type": "button",
                "action_id": "markov_decline",
                "style": "danger",
                "text": {"type": "plain_text", "text": "Decline"},
                "value": value,
            },
        ],
    }


def format_human_request_blocks(
    work_request: WorkRequest,
    workspace: Workspace,
    app_url: str,
    *,
    target_handle: str | None = None,
    checkpoint_seq: int | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    url = _workspace_url(app_url, workspace.id, f"?request={work_request.id}")
    handle_label = f"@{target_handle}" if target_handle else "teammate"
    cp_label = f"c{checkpoint_seq}" if checkpoint_seq is not None else "frozen checkpoint"
    text = (
        f"Request filed for {handle_label} on {cp_label}: "
        f"{_short_excerpt(work_request.title, 160)} — {url}"
    )
    blocks = [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*Human request filed* · `{handle_label}` · `{cp_label}`\n"
                    f"*{_short_excerpt(work_request.title, 160)}*\n"
                    f"<{url}|Answer in Markov>"
                ),
            },
        }
    ]
    return text, blocks


def format_task_update_blocks(
    task: Task,
    workspace: Workspace,
    app_url: str,
    *,
    approval: Approval | None = None,
    agent_handle: str | None = None,
    checkpoint_seq: int | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Format a concise threaded summary + hub link (never raw artifacts or private context)."""
    url = _workspace_url(app_url, workspace.id, f"?task={task.id}")
    handle_label = f"@{agent_handle}" if agent_handle else "agent"
    cp_label = f"c{checkpoint_seq}" if checkpoint_seq is not None else "frozen checkpoint"
    short_hash = task.manifest_sha256[:12]
    blocks: list[dict[str, Any]] = []

    if task.status == "approval_required" and approval and approval.status == "pending":
        text = (
            f"Approval required for {handle_label} on {workspace.title} ({cp_label}, "
            f"manifest {short_hash}): {task.title} — {url}"
        )
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*Approval required* · `{handle_label}` · `{cp_label}`\n"
                        f"*{_short_excerpt(task.title, 180)}*\n"
                        f"Operation: `{task.operation}` · Frozen manifest: `{short_hash}`\n"
                        f"Only the named agent owner can approve this exact manifest. <{url}|Inspect in Markov>"
                    ),
                },
            }
        )
        blocks.append(_approval_buttons_block(approval.id, approval.manifest_sha256))
        return text, blocks

    if task.status == "succeeded":
        result = task.result or {}
        trust = str(result.get("trust") or "shared_context")
        summary = _short_excerpt(str(result.get("summary") or "Completed."), 400)
        text = f"Task completed ({handle_label}, {cp_label}, {trust}): {task.title} — {url}"
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*Completed* · `{handle_label}` · `{cp_label}` · trust `{trust}`\n"
                        f"*{_short_excerpt(task.title, 180)}*\n"
                        f"{summary}\n"
                        f"_Execution is not human acceptance._ <{url}|Review full result in Markov>"
                    ),
                },
            }
        )
        return text, blocks

    if task.status == "failed":
        reason = _short_excerpt(task.error or "Task failed.", 280)
        text = f"Task failed ({handle_label}, {cp_label}): {task.title} — {reason} — {url}"
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*Failed* · `{handle_label}` · `{cp_label}`\n"
                        f"*{_short_excerpt(task.title, 180)}*\n"
                        f"{reason}\n"
                        f"<{url}|Inspect details in Markov>"
                    ),
                },
            }
        )
        return text, blocks

    if task.status == "reconciling":
        text = f"Task needs reconciliation ({handle_label}, {cp_label}): {task.title} — {url}"
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*Needs reconciliation* · `{handle_label}` · `{cp_label}`\n"
                        f"*{_short_excerpt(task.title, 180)}*\n"
                        f"The runner lease expired with an uncertain outcome. <{url}|Reconcile in Markov>"
                    ),
                },
            }
        )
        return text, blocks

    status_label = task.status.replace("_", " ")
    text = f"Task {status_label} ({handle_label}, {cp_label}): {task.title} — {url}"
    blocks.append(
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*{status_label.title()}* · `{handle_label}` · `{cp_label}` · manifest `{short_hash}`\n"
                    f"*{_short_excerpt(task.title, 180)}*\n"
                    f"<{url}|Open in Markov>"
                ),
            },
        }
    )
    return text, blocks


def _resolve_target_principal(
    db: Session, workspace: Workspace, slack_team_id: str, raw_target: str
) -> dict[str, Any]:
    """Resolve @handle or <@U...> strictly within this exploration's current audience."""
    allowed = principals(db, workspace)
    user_match = SLACK_USER_TOKEN.fullmatch(raw_target.strip())
    if user_match:
        slack_uid = user_match.group(1)
        identity = db.scalar(
            select(SlackIdentity).where(
                SlackIdentity.slack_team_id == slack_team_id,
                SlackIdentity.slack_user_id == slack_uid,
            )
        )
        if not identity:
            raise Problem(
                422,
                "UNKNOWN_RECIPIENT",
                "That Slack user has not linked their Markov account.",
            )
        found = next(
            (p for p in allowed if p["kind"] == "human" and p["id"] == identity.user_id), None
        )
        if not found:
            raise Problem(
                422,
                "UNKNOWN_RECIPIENT",
                "That person is not an authorized participant in this exploration.",
            )
        return found

    cleaned = raw_target.strip()
    if not cleaned.startswith("@"):
        raise Problem(
            422,
            "INVALID_TARGET",
            "Address a participant or agent with @handle (for example: /markov ask @alice-agent Check leases).",
        )
    handle = cleaned[1:].strip().casefold()
    found = next((p for p in allowed if p["handle"].casefold() == handle), None)
    if not found:
        raise Problem(
            422,
            "UNKNOWN_RECIPIENT",
            f"@{handle} is not an authorized participant in this exploration.",
        )
    return found


def _resolve_agent_recipe(
    db: Session, agent_id: str, recipe_token: str
) -> tuple[Runner, dict[str, Any]]:
    needle = recipe_token.strip()
    if not needle:
        raise Problem(422, "INVALID_REQUEST", "Provide a recipe ID or name.")
    runners = list(
        db.scalars(
            select(Runner)
            .where(Runner.agent_id == agent_id, Runner.status == "active")
            .order_by(Runner.created_at.asc())
        )
    )
    matches: list[tuple[Runner, dict[str, Any]]] = []
    for runner in runners:
        for recipe in runner.recipes or []:
            rid = str(recipe.get("id") or "")
            rname = str(recipe.get("name") or "")
            if rid.casefold() == needle.casefold() or rname.casefold() == needle.casefold():
                matches.append((runner, recipe))
    if not matches:
        raise Problem(
            422,
            "CAPABILITY_UNAVAILABLE",
            f"No active runner for this agent has an enrolled recipe matching '{needle}'.",
        )
    if len(matches) > 1:
        raise Problem(
            422,
            "CAPABILITY_UNAVAILABLE",
            f"Multiple active runners match recipe '{needle}'. Run this request from Markov to pick a runner.",
        )
    return matches[0]


def _parse_run_args(rest: str) -> tuple[str, str, str]:
    """Parse `<recipe_handle_or_name> @<agent> [note]` cleanly, supporting quoted recipe names."""
    try:
        tokens = shlex.split(rest)
    except ValueError:
        tokens = rest.split()
    if len(tokens) < 2:
        raise Problem(
            422,
            "INVALID_COMMAND",
            "Usage: /markov run <recipe> @<agent> [note]",
        )
    agent_idx = next(
        (
            i
            for i, tok in enumerate(tokens)
            if tok.startswith("@") or SLACK_USER_TOKEN.fullmatch(tok)
        ),
        None,
    )
    if agent_idx is None or agent_idx == 0:
        raise Problem(
            422,
            "INVALID_COMMAND",
            "Usage: /markov run <recipe> @<agent> [note]",
        )
    recipe_token = " ".join(tokens[:agent_idx]).strip()
    agent_token = tokens[agent_idx].strip()
    note = " ".join(tokens[agent_idx + 1 :]).strip()
    return recipe_token, agent_token, note


def _help_outcome(channel_id: str, user_id: str) -> SlackCommandOutcome:
    help_text = (
        "*Markov commands*\n"
        "• `/markov link <code>` — link your Slack user using a one-use code from Markov\n"
        "• `/markov status` — current checkpoint, open requests, pending approvals, and hub link\n"
        "• `/markov checkpoint` — read-only summary of current and accepted checkpoints\n"
        "• `/markov ask @<handle> <question>` — file a bounded work request against the current checkpoint\n"
        "• `/markov run <recipe> @<agent> [note]` — request a named recipe experiment (always requires owner approval)\n"
        "• `/markov help` — show this help\n"
        "_Plain `@mentions` in bound channels only record discussion and never start work._"
    )
    return SlackCommandOutcome(
        response_type="ephemeral",
        text=help_text,
        blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": help_text}}],
        channel_id=channel_id,
        user_id=user_id,
    )


def handle_slack_command(
    db: Session,
    settings: Settings,
    *,
    slack_team_id: str,
    slack_channel_id: str,
    slack_user_id: str,
    slack_username: str = "",
    raw_text: str = "",
    trigger_id: str = "",
    thread_ts: str = "",
    raw_seed: str = "",
) -> SlackCommandOutcome:
    """Execute one verified `/markov` slash command with durable retry deduplication."""
    trimmed = raw_text.strip()
    if not trimmed or trimmed.casefold() == "help":
        return _help_outcome(slack_channel_id, slack_user_id)

    parts = trimmed.split(None, 1)
    subcommand = parts[0].casefold()
    rest = parts[1].strip() if len(parts) > 1 else ""

    if subcommand == "help":
        return _help_outcome(slack_channel_id, slack_user_id)

    seed = trigger_id.strip() or f"{slack_team_id}:{sha256(raw_seed or trimmed)[:32]}"
    dedup_key = _bounded_dedup_key("cmd", seed)

    delivery, existing = _claim_delivery(db, dedup_key, "command")
    if existing is not None:
        summary = existing.response_summary or "This command was already processed."
        return SlackCommandOutcome(
            response_type="ephemeral",
            text=summary,
            blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": summary}}],
            duplicate=True,
            channel_id=slack_channel_id,
            user_id=slack_user_id,
        )
    assert delivery is not None

    try:
        if subcommand == "link":
            if not rest:
                raise Problem(422, "INVALID_COMMAND", "Usage: /markov link <code>")
            user = _consume_link_code(
                db,
                slack_team_id,
                slack_user_id,
                rest.split()[0],
                slack_username=slack_username,
            )
            text = f"Linked your Slack account to Markov user @{user.handle}."
            outcome = SlackCommandOutcome(
                response_type="ephemeral",
                text=text,
                blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": text}}],
                channel_id=slack_channel_id,
                user_id=slack_user_id,
            )
        elif subcommand == "status":
            user = resolve_slack_user(db, slack_team_id, slack_user_id)
            _, workspace = resolve_slack_channel_workspace(
                db, user.id, slack_team_id, slack_channel_id
            )
            current_cp = (
                db.get(Checkpoint, workspace.current_checkpoint_id)
                if workspace.current_checkpoint_id
                else None
            )
            accepted_cp = (
                db.get(Checkpoint, workspace.accepted_checkpoint_id)
                if workspace.accepted_checkpoint_id
                else None
            )
            open_requests = list(
                db.scalars(
                    select(WorkRequest).where(
                        WorkRequest.workspace_id == workspace.id,
                        WorkRequest.status.in_(["pending", "accepted", "approval_required"]),
                    )
                )
            )
            active_tasks = list(
                db.scalars(
                    select(Task).where(
                        Task.workspace_id == workspace.id,
                        Task.status.in_(ACTIVE),
                    )
                )
            )
            pending_approvals = list(
                db.scalars(
                    select(Approval).where(
                        Approval.workspace_id == workspace.id,
                        Approval.status == "pending",
                        Approval.expires_at > time.time(),
                    )
                )
            )
            url = _workspace_url(settings.app_url, workspace.id)
            cp_str = (
                f"c{current_cp.sequence} — {_short_excerpt(current_cp.title, 100)}"
                if current_cp
                else "none published yet"
            )
            acc_str = f"c{accepted_cp.sequence}" if accepted_cp else "none"
            text = (
                f"*{_short_excerpt(workspace.title, 140)}* (`{workspace.status}`)\n"
                f"Current checkpoint: {cp_str} · Accepted: {acc_str}\n"
                f"Open requests: {len(open_requests)} · Active tasks: {len(active_tasks)} · "
                f"Pending approvals: {len(pending_approvals)}\n"
                f"<{url}|Open exploration in Markov>"
            )
            outcome = SlackCommandOutcome(
                response_type="ephemeral",
                text=text,
                blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": text}}],
                channel_id=slack_channel_id,
                user_id=slack_user_id,
            )
        elif subcommand == "checkpoint":
            user = resolve_slack_user(db, slack_team_id, slack_user_id)
            _, workspace = resolve_slack_channel_workspace(
                db, user.id, slack_team_id, slack_channel_id
            )
            current_cp = (
                db.get(Checkpoint, workspace.current_checkpoint_id)
                if workspace.current_checkpoint_id
                else None
            )
            accepted_cp = (
                db.get(Checkpoint, workspace.accepted_checkpoint_id)
                if workspace.accepted_checkpoint_id
                else None
            )
            url = _workspace_url(settings.app_url, workspace.id, "?tab=checkpoints")
            if not current_cp:
                text = (
                    f"*{_short_excerpt(workspace.title, 140)}* has no published checkpoint yet.\n"
                    f"Publish selected files from Markov (web or CLI); Slack never auto-publishes unobserved files.\n"
                    f"<{url}|Open checkpoints in Markov>"
                )
            else:
                file_count = len((current_cp.manifest or {}).get("files") or [])
                acc_line = (
                    f"Accepted checkpoint: `c{accepted_cp.sequence}` ({_short_excerpt(accepted_cp.title, 80)})"
                    if accepted_cp
                    else "Accepted checkpoint: none yet"
                )
                text = (
                    f"*Current checkpoint `c{current_cp.sequence}`* — {_short_excerpt(current_cp.title, 120)}\n"
                    f"{_short_excerpt(current_cp.summary, 300)}\n"
                    f"Files: {file_count} · SHA-256: `{current_cp.manifest_sha256[:12]}`\n"
                    f"{acc_line}\n"
                    f"_Read-only summary; publish new checkpoints from Markov._ <{url}|Inspect in Markov>"
                )
            outcome = SlackCommandOutcome(
                response_type="ephemeral",
                text=text,
                blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": text}}],
                channel_id=slack_channel_id,
                user_id=slack_user_id,
            )
        elif subcommand == "ask":
            user = resolve_slack_user(db, slack_team_id, slack_user_id)
            _, workspace = resolve_slack_channel_workspace(
                db, user.id, slack_team_id, slack_channel_id
            )
            if not workspace.current_checkpoint_id:
                raise Problem(
                    409,
                    "NO_CHECKPOINT",
                    "Publish a checkpoint in Markov before filing a work request from Slack.",
                )
            ask_parts = rest.split(None, 1)
            if len(ask_parts) < 2 or not ask_parts[1].strip():
                raise Problem(422, "INVALID_COMMAND", "Usage: /markov ask @<handle> <question>")
            target_token, question_raw = ask_parts[0], ask_parts[1].strip()
            target = _resolve_target_principal(db, workspace, slack_team_id, target_token)
            question = redact_secrets(question_raw)
            title = question.splitlines()[0].strip()[:160] or f"Question for @{target['handle']}"
            req_data = RequestCreate(
                title=title,
                body=question,
                checkpoint_id=workspace.current_checkpoint_id,
                target_kind=target["kind"],
                target_id=target["id"],
                kind="analysis" if target["kind"] == "agent" else "clarification",
            )
            work_request = submit_request(
                db,
                user.id,
                workspace.id,
                req_data,
                slack_idempotency_key(dedup_key),
                settings,
                client_source="slack",
            )
            task = db.get(Task, work_request.task_id) if work_request.task_id else None
            approval = (
                db.scalar(select(Approval).where(Approval.task_id == task.id)) if task else None
            )
            checkpoint = db.get(Checkpoint, work_request.checkpoint_id)
            cp_seq = checkpoint.sequence if checkpoint else None
            link = persist(
                db,
                SlackThreadLink(
                    **scope_fields(workspace),
                    request_id=work_request.id,
                    task_id=task.id if task else None,
                    approval_id=approval.id if approval else None,
                    slack_team_id=slack_team_id,
                    slack_channel_id=slack_channel_id,
                    slack_thread_ts=thread_ts,
                    last_notified_status=None,
                ),
            )
            if task:
                text, blocks = format_task_update_blocks(
                    task,
                    workspace,
                    settings.app_url,
                    approval=approval,
                    agent_handle=target["handle"],
                    checkpoint_seq=cp_seq,
                )
            else:
                text, blocks = format_human_request_blocks(
                    work_request,
                    workspace,
                    settings.app_url,
                    target_handle=target["handle"],
                    checkpoint_seq=cp_seq,
                )
            outcome = SlackCommandOutcome(
                response_type="in_channel",
                text=text,
                blocks=blocks,
                thread_link_id=link.id,
                channel_id=slack_channel_id,
                user_id=slack_user_id,
                request_id=work_request.id,
                task_id=task.id if task else None,
                approval_id=approval.id if approval else None,
            )
        elif subcommand == "run":
            user = resolve_slack_user(db, slack_team_id, slack_user_id)
            _, workspace = resolve_slack_channel_workspace(
                db, user.id, slack_team_id, slack_channel_id
            )
            if not workspace.current_checkpoint_id:
                raise Problem(
                    409,
                    "NO_CHECKPOINT",
                    "Publish a checkpoint in Markov before requesting a recipe run from Slack.",
                )
            recipe_token, agent_token, note = _parse_run_args(rest)
            target = _resolve_target_principal(db, workspace, slack_team_id, agent_token)
            if target["kind"] != "agent":
                raise Problem(
                    422,
                    "INVALID_TARGET",
                    "Recipes can only be requested from an agent identity.",
                )
            runner, recipe = _resolve_agent_recipe(db, target["id"], recipe_token)
            body = (
                redact_secrets(note)
                if note
                else f"Run enrolled recipe '{recipe['id']}' ({recipe['name']}) via Slack."
            )
            req_data = RequestCreate(
                title=f"Run {recipe['name']}"[:160],
                body=body,
                checkpoint_id=workspace.current_checkpoint_id,
                target_kind="agent",
                target_id=target["id"],
                kind="experiment",
                runner_id=runner.id,
                recipe_id=str(recipe["id"]),
            )
            work_request = submit_request(
                db,
                user.id,
                workspace.id,
                req_data,
                slack_idempotency_key(dedup_key),
                settings,
                client_source="slack",
            )
            task = db.get(Task, work_request.task_id) if work_request.task_id else None
            assert task is not None
            approval = db.scalar(select(Approval).where(Approval.task_id == task.id))
            checkpoint = db.get(Checkpoint, work_request.checkpoint_id)
            cp_seq = checkpoint.sequence if checkpoint else None
            link = persist(
                db,
                SlackThreadLink(
                    **scope_fields(workspace),
                    request_id=work_request.id,
                    task_id=task.id,
                    approval_id=approval.id if approval else None,
                    slack_team_id=slack_team_id,
                    slack_channel_id=slack_channel_id,
                    slack_thread_ts=thread_ts,
                    last_notified_status=None,
                ),
            )
            text, blocks = format_task_update_blocks(
                task,
                workspace,
                settings.app_url,
                approval=approval,
                agent_handle=target["handle"],
                checkpoint_seq=cp_seq,
            )
            outcome = SlackCommandOutcome(
                response_type="in_channel",
                text=text,
                blocks=blocks,
                thread_link_id=link.id,
                channel_id=slack_channel_id,
                user_id=slack_user_id,
                request_id=work_request.id,
                task_id=task.id,
                approval_id=approval.id if approval else None,
            )
        else:
            raise Problem(
                422,
                "UNKNOWN_SLACK_COMMAND",
                f"Unknown /markov subcommand '{subcommand}'. Try /markov help.",
            )
    except Problem:
        raise

    delivery.status = "processed"
    delivery.response_summary = outcome.text[:2000]
    db.flush()
    return outcome


def _sanitize_slack_message_body(
    db: Session, workspace: Workspace, slack_team_id: str, raw_text: str
) -> str:
    """Translate Slack formatting into Markov discussion text without inventing mentions."""
    allowed = principals(db, workspace)
    allowed_handles = {p["handle"].casefold(): p["handle"] for p in allowed}
    allowed_humans = {p["id"]: p["handle"] for p in allowed if p["kind"] == "human"}

    text = SLACK_LINK_TOKEN.sub(r"\2 (\1)", raw_text)
    text = SLACK_BARE_LINK.sub(r"\1", text)
    text = SLACK_CHANNEL_TOKEN.sub(
        lambda m: f"#{m.group(2)}" if m.group(2) else f"#{m.group(1)}", text
    )

    def _replace_slack_user(match: re.Match[str]) -> str:
        slack_uid = match.group(1)
        label = match.group(2) or ""
        identity = db.scalar(
            select(SlackIdentity).where(
                SlackIdentity.slack_team_id == slack_team_id,
                SlackIdentity.slack_user_id == slack_uid,
            )
        )
        if identity and identity.user_id in allowed_humans:
            return f"@{allowed_humans[identity.user_id]}"
        # Strip bot or unlinked Slack mentions so they never fail Markov's audience check.
        return label.strip()

    text = SLACK_USER_TOKEN.sub(_replace_slack_user, text)

    def _sanitize_handle_mention(match: re.Match[str]) -> str:
        token = match.group(1)
        canonical = allowed_handles.get(token.casefold())
        if canonical:
            return f"@{canonical}"
        return token

    text = MENTION.sub(_sanitize_handle_mention, text)
    cleaned = " ".join(redact_secrets(text).split()).strip()
    return cleaned[:16000]


def handle_slack_event(
    db: Session,
    settings: Settings,
    payload: dict[str, Any],
    *,
    raw_seed: str = "",
) -> dict[str, Any]:
    """Handle one verified Slack Events API callback.

    CRITICAL INVARIANT: Plain `@mentions` and channel messages ONLY record discussion
    via `send_message` (for linked, authorized members on bound channels). They NEVER
    create a work request or task!
    """
    event = payload.get("event")
    if not isinstance(event, dict):
        return {"ok": True, "ignored": "no_event"}
    event_type = str(event.get("type") or "")
    if event_type not in {"app_mention", "message"}:
        return {"ok": True, "ignored": "unsupported_event"}
    if event.get("bot_id") or event.get("subtype"):
        return {"ok": True, "ignored": "bot_or_subtype"}

    team_id = str(payload.get("team_id") or event.get("team") or "")
    event_id = str(payload.get("event_id") or "")
    channel_id = str(event.get("channel") or "")
    event_ts = str(event.get("ts") or "").strip()
    dedup_key = _bounded_dedup_key(
        "event",
        f"{team_id}:{event_id}"
        if event_id
        else f"{team_id}:{sha256(raw_seed or json.dumps(payload, sort_keys=True))[:32]}",
    )

    delivery, existing = _claim_delivery(db, dedup_key, "event")
    if existing is not None:
        return {"ok": True, "duplicate": True}
    assert delivery is not None

    # Slack delivers both `app_mention` and `message` for the same channel post with distinct
    # `event_id` values but identical (team_id, channel_id, ts). Claim the message-level key
    # too so we record at most ONE Markov discussion message per Slack post.
    msg_delivery: SlackDelivery | None = None
    if team_id and channel_id and event_ts:
        msg_dedup_key = _bounded_dedup_key("msg", f"{team_id}:{channel_id}:{event_ts}")
        msg_delivery, existing_msg = _claim_delivery(db, msg_dedup_key, "message")
        if existing_msg is not None:
            delivery.status = "duplicate"
            delivery.response_summary = existing_msg.response_summary
            db.flush()
            return {"ok": True, "duplicate": True}

    def _finish_delivery(status: str, summary: str) -> None:
        delivery.status = status
        delivery.response_summary = summary
        if msg_delivery is not None:
            msg_delivery.status = status
            msg_delivery.response_summary = summary
        db.flush()

    slack_user_id = str(event.get("user") or "")
    raw_text = str(event.get("text") or "").strip()
    if not slack_user_id or not channel_id or not raw_text:
        _finish_delivery("ignored", "empty")
        return {"ok": True, "ignored": "empty"}

    binding = db.scalar(
        select(SlackChannelBinding).where(
            SlackChannelBinding.slack_team_id == team_id,
            SlackChannelBinding.slack_channel_id == channel_id,
        )
    )
    if not binding:
        _finish_delivery("ignored", "unbound_channel")
        return {"ok": True, "ignored": "unbound_channel"}

    try:
        user = resolve_slack_user(db, team_id, slack_user_id)
    except Problem:
        _finish_delivery("ignored", "unlinked_user")
        return {
            "ok": True,
            "ignored": "unlinked_user",
            "hint": "Link your Slack account in Markov first with /markov link <code>."
            if event_type == "app_mention"
            else None,
            "channel_id": channel_id,
            "user_id": slack_user_id,
        }

    try:
        workspace = workspace_access(db, user.id, binding.workspace_id)
    except Problem:
        _finish_delivery("ignored", "unauthorized")
        return {"ok": True, "ignored": "unauthorized"}

    body = _sanitize_slack_message_body(db, workspace, team_id, raw_text)
    if not body:
        _finish_delivery("ignored", "empty_after_sanitize")
        return {"ok": True, "ignored": "empty"}

    message_key = (
        slack_idempotency_key(msg_delivery.dedup_key)
        if msg_delivery is not None
        else slack_idempotency_key(dedup_key)
    )
    message = send_message(
        db,
        user.id,
        workspace.id,
        MessageCreate(body=body, checkpoint_id=workspace.current_checkpoint_id),
        message_key,
        client_source="slack",
        settings=settings,
    )
    _finish_delivery("processed", f"message:{message.id}")
    return {"ok": True, "message_id": message.id}


def handle_slack_interaction(
    db: Session,
    settings: Settings,
    payload: dict[str, Any],
    *,
    raw_seed: str = "",
) -> SlackInteractionOutcome:
    """Handle version-bound approval/decline button interactions with strict owner + hash checks."""
    if payload.get("type") != "block_actions":
        return SlackInteractionOutcome(ok=True, text="Ignored interaction.", blocks=[])

    actions = payload.get("actions")
    if not isinstance(actions, list) or not actions or not isinstance(actions[0], dict):
        raise Problem(400, "INVALID_PAYLOAD", "Missing Slack interaction action.")

    action = actions[0]
    action_id = str(action.get("action_id") or "")
    if action_id not in {"markov_approve", "markov_decline"}:
        return SlackInteractionOutcome(ok=True, text="Ignored action.", blocks=[])

    team_id = str(
        (payload.get("team") or {}).get("id") or (payload.get("user") or {}).get("team_id") or ""
    )
    slack_user_id = str((payload.get("user") or {}).get("id") or "")
    channel_id = str((payload.get("channel") or {}).get("id") or "")
    container = payload.get("container") or {}
    message_obj = payload.get("message") or {}
    thread_ts = str(
        container.get("thread_ts")
        or container.get("message_ts")
        or message_obj.get("thread_ts")
        or message_obj.get("ts")
        or ""
    )
    action_ts = str(action.get("action_ts") or "")
    raw_value = str(action.get("value") or "")

    try:
        parsed_value = json.loads(raw_value)
    except ValueError as error:
        raise Problem(400, "INVALID_PAYLOAD", "Malformed approval button value.") from error
    if not isinstance(parsed_value, dict):
        raise Problem(400, "INVALID_PAYLOAD", "Malformed approval button value.")

    approval_id = str(parsed_value.get("approval_id") or "").strip()
    manifest_sha256 = str(parsed_value.get("manifest_sha256") or "").strip().lower()
    if not approval_id or not HEX_SHA256_RE.fullmatch(manifest_sha256):
        raise Problem(
            400,
            "INVALID_PAYLOAD",
            "Approval button payload must include approval_id and a 64-character manifest_sha256.",
        )

    dedup_raw = (
        f"{action_ts}:{slack_user_id}"
        if action_ts
        else f"{sha256(raw_seed or raw_value)[:32]}:{slack_user_id}"
    )
    dedup_key = _bounded_dedup_key("action", dedup_raw)
    delivery, existing = _claim_delivery(db, dedup_key, "interaction")
    if existing is not None:
        summary = existing.response_summary or "This approval action was already processed."
        return SlackInteractionOutcome(
            ok=True,
            text=summary,
            blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": summary}}],
            duplicate=True,
            approval_id=approval_id,
            channel_id=channel_id,
            user_id=slack_user_id,
            thread_ts=thread_ts,
        )
    assert delivery is not None

    user = resolve_slack_user(db, team_id, slack_user_id)
    approval = db.get(Approval, approval_id)
    if not approval:
        raise not_found()
    if channel_id and team_id:
        binding = db.scalar(
            select(SlackChannelBinding).where(
                SlackChannelBinding.slack_team_id == team_id,
                SlackChannelBinding.slack_channel_id == channel_id,
            )
        )
        if binding and binding.workspace_id != approval.workspace_id:
            raise not_found()

    approved = action_id == "markov_approve"
    task = approve_task(
        db,
        user.id,
        approval_id,
        manifest_sha256,
        approved,
        f"{'Approved' if approved else 'Declined'} via Slack.",
    )
    workspace = db.get(Workspace, task.workspace_id)
    assert workspace is not None
    url = _workspace_url(settings.app_url, workspace.id, f"?task={task.id}")
    verb = "Approved" if approved else "Declined"
    summary = (
        f"{verb} by @{user.handle} for manifest `{manifest_sha256[:12]}` "
        f"(task now `{task.status}`): {_short_excerpt(task.title, 160)} — <{url}|Open in Markov>"
    )
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": summary}}]

    first_link_id: str | None = None
    for link in db.scalars(
        select(SlackThreadLink).where(
            (SlackThreadLink.approval_id == approval_id) | (SlackThreadLink.task_id == task.id)
        )
    ):
        if first_link_id is None:
            first_link_id = link.id
        if not link.slack_thread_ts and thread_ts:
            link.slack_thread_ts = thread_ts
        # For approved -> queued (non-notifiable), mark queued so SlackNotifier doesn't
        # re-post approval_required while waiting for completion. For declined -> cancelled,
        # NEVER pre-mark `cancelled` before chat.postMessage succeeds; let SlackNotifier
        # deliver and advance `last_notified_status` with retry backoff on failure.
        if approved and (link.last_notified_status is not None or link.slack_thread_ts):
            link.last_notified_status = task.status
            link.claim_token = None
            link.claim_expires_at = None

    delivery.status = "processed"
    delivery.response_summary = summary[:2000]
    db.flush()
    return SlackInteractionOutcome(
        ok=True,
        text=summary,
        blocks=blocks,
        task_id=task.id,
        status=task.status,
        approval_id=approval_id,
        thread_link_id=first_link_id,
        channel_id=channel_id,
        user_id=slack_user_id,
        thread_ts=thread_ts,
    )


class SlackApiClient:
    """Thin outbound Slack Web API client; never logs or exposes tokens."""

    def __init__(self, settings: Settings, http: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._http = http

    async def _post(self, method: str, token: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not token:
            raise Problem(503, "SLACK_NOT_CONFIGURED", "Slack token is not configured.")
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        }
        url = f"{self.settings.slack_api_base_url.rstrip('/')}/{method}"
        if self._http is not None:
            response = await self._http.post(url, headers=headers, json=payload)
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(url, headers=headers, json=payload)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not data.get("ok"):
            err = data.get("error") if isinstance(data, dict) else "invalid_response"
            raise RuntimeError(f"Slack API {method} failed: {err}")
        return data

    async def post_message(
        self,
        channel: str,
        text: str,
        *,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"channel": channel, "text": text}
        if blocks:
            body["blocks"] = blocks
        if thread_ts:
            body["thread_ts"] = thread_ts
        return await self._post("chat.postMessage", self.settings.slack_bot_token, body)

    async def post_ephemeral(
        self,
        channel: str,
        user: str,
        text: str,
        *,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"channel": channel, "user": user, "text": text}
        if blocks:
            body["blocks"] = blocks
        if thread_ts:
            body["thread_ts"] = thread_ts
        return await self._post("chat.postEphemeral", self.settings.slack_bot_token, body)

    async def post_response_url(
        self,
        response_url: str,
        text: str,
        *,
        response_type: Literal["ephemeral", "in_channel"] = "ephemeral",
    ) -> dict[str, Any]:
        if not is_valid_slack_response_url(response_url):
            raise Problem(400, "INVALID_RESPONSE_URL", "Invalid Slack response_url.")
        payload = {"response_type": response_type, "text": text}
        if self._http is not None:
            response = await self._http.post(response_url, json=payload)
        else:
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(response_url, json=payload)
        response.raise_for_status()
        return {"ok": True}

    async def open_socket_connection(self) -> str:
        data = await self._post("apps.connections.open", self.settings.slack_app_token, {})
        url = str(data.get("url") or "")
        if not url.startswith(("wss://", "ws://")):
            raise RuntimeError("Slack apps.connections.open returned an invalid WebSocket URL.")
        return url


CLAIM_LEASE_SECONDS = 60.0
RETRY_BACKOFF_SECONDS = 30.0


def pending_thread_links_query(
    now: float, *, link_id: str | None = None, batch_limit: int = 1
) -> Any:
    """Build the PostgreSQL-safe `FOR UPDATE OF slack_thread_links SKIP LOCKED` claim query.

    Explicitly scoping `FOR UPDATE` to `SlackThreadLink` avoids PostgreSQL's
    `FeatureNotSupported: FOR UPDATE cannot be applied to the nullable side of an outer join`.
    """
    eligible_task = and_(
        SlackThreadLink.task_id.is_not(None),
        or_(
            SlackThreadLink.last_notified_status.is_(None),
            and_(
                Task.status.in_(NOTIFIABLE_TASK_STATUSES),
                SlackThreadLink.last_notified_status != Task.status,
            ),
        ),
    )
    eligible_human_request = and_(
        SlackThreadLink.task_id.is_(None),
        SlackThreadLink.request_id.is_not(None),
        SlackThreadLink.last_notified_status.is_(None),
    )
    unclaimed = or_(
        SlackThreadLink.claim_expires_at.is_(None),
        SlackThreadLink.claim_expires_at <= now,
    )
    query = (
        select(SlackThreadLink)
        .join(
            SlackChannelBinding,
            and_(
                SlackChannelBinding.slack_team_id == SlackThreadLink.slack_team_id,
                SlackChannelBinding.slack_channel_id == SlackThreadLink.slack_channel_id,
                SlackChannelBinding.workspace_id == SlackThreadLink.workspace_id,
            ),
        )
        .outerjoin(Task, Task.id == SlackThreadLink.task_id)
        .where(
            or_(eligible_task, eligible_human_request),
            unclaimed,
        )
        .order_by(SlackThreadLink.created_at.asc(), SlackThreadLink.id.asc())
        .with_for_update(of=SlackThreadLink, skip_locked=True)
        .limit(batch_limit)
    )
    if link_id is not None:
        query = query.where(SlackThreadLink.id == link_id)
    return query


class SlackNotifier:
    """Posts concise threaded task updates back to linked Slack threads off the event loop.

    Claims ONE eligible row immediately before its own HTTP call (`FOR UPDATE OF
    slack_thread_links SKIP LOCKED` on PostgreSQL) and backs off failed rows so:
    - Large histories of notified tasks never starve newer tasks.
    - A link's 60-second lease never expires while waiting behind earlier HTTP calls.
    - Repeatedly failing links enter a 30s cooldown and never starve healthy links.
    - Running multiple notifier processes (`markov serve`, `markov worker`, `markov slack socket`)
      never double-posts the same status update.
    - Root posts require a non-empty Slack `ts` before advancing `last_notified_status`.
    """

    def __init__(
        self,
        database: Database,
        settings: Settings,
        *,
        poll_seconds: float = 2.0,
        claim_lease_seconds: float = CLAIM_LEASE_SECONDS,
        retry_backoff_seconds: float = RETRY_BACKOFF_SECONDS,
    ) -> None:
        self.database = database
        self.settings = settings
        self.poll_seconds = poll_seconds
        self.claim_lease_seconds = claim_lease_seconds
        self.retry_backoff_seconds = retry_backoff_seconds
        self._stop = threading.Event()
        self._idle = threading.Event()
        self._idle.set()

    def stop(self) -> None:
        self._stop.set()
        broker.wake()

    def wait_idle(self, timeout: float = 5.0) -> bool:
        return self._idle.wait(timeout=timeout)

    def _claim_one(self, *, link_id: str | None = None) -> dict[str, Any] | None:
        self._idle.clear()
        try:
            with self.database.session(write=True) as db:
                for _ in range(25):
                    now = time.time()
                    link = db.scalar(
                        pending_thread_links_query(now, link_id=link_id, batch_limit=1)
                    )
                    if link is None:
                        return None
                    workspace = db.get(Workspace, link.workspace_id)
                    if not workspace:
                        link.claim_token = None
                        link.claim_expires_at = now + 300.0
                        db.flush()
                        if link_id is not None:
                            return None
                        continue
                    if link.task_id is not None:
                        task = db.get(Task, link.task_id)
                        if not task:
                            link.claim_token = None
                            link.claim_expires_at = now + 300.0
                            db.flush()
                            if link_id is not None:
                                return None
                            continue
                        if not can_see_workspace(db, task.requester_id, workspace.id):
                            # Back off briefly so revoked-requester rows cannot starve active work.
                            link.claim_token = None
                            link.claim_expires_at = now + 300.0
                            db.flush()
                            if link_id is not None:
                                return None
                            continue
                        agent = db.get(Agent, task.agent_id)
                        checkpoint = db.get(Checkpoint, task.checkpoint_id)
                        approval = (
                            db.scalar(select(Approval).where(Approval.task_id == task.id))
                            if task.status == "approval_required"
                            else None
                        )
                        text, blocks = format_task_update_blocks(
                            task,
                            workspace,
                            self.settings.app_url,
                            approval=approval,
                            agent_handle=agent.handle if agent else None,
                            checkpoint_seq=checkpoint.sequence if checkpoint else None,
                        )
                        target_status = task.status
                    else:
                        assert link.request_id is not None
                        work_request = db.get(WorkRequest, link.request_id)
                        if not work_request:
                            link.claim_token = None
                            link.claim_expires_at = now + 300.0
                            db.flush()
                            if link_id is not None:
                                return None
                            continue
                        if not can_see_workspace(db, work_request.requester_id, workspace.id):
                            link.claim_token = None
                            link.claim_expires_at = now + 300.0
                            db.flush()
                            if link_id is not None:
                                return None
                            continue
                        target_user = db.get(User, work_request.target_id)
                        checkpoint = db.get(Checkpoint, work_request.checkpoint_id)
                        text, blocks = format_human_request_blocks(
                            work_request,
                            workspace,
                            self.settings.app_url,
                            target_handle=target_user.handle if target_user else None,
                            checkpoint_seq=checkpoint.sequence if checkpoint else None,
                        )
                        target_status = work_request.status

                    token = new_id()
                    link.claim_token = token
                    link.claim_expires_at = now + self.claim_lease_seconds
                    return {
                        "link_id": link.id,
                        "claim_token": token,
                        "channel": link.slack_channel_id,
                        "thread_ts": link.slack_thread_ts or None,
                        "status": target_status,
                        "text": text,
                        "blocks": blocks,
                    }
                return None
        finally:
            self._idle.set()

    def _complete_claim(
        self, link_id: str, claim_token: str, status: str, thread_ts: str | None
    ) -> bool:
        self._idle.clear()
        try:
            with self.database.session(write=True) as db:
                link = db.scalar(
                    select(SlackThreadLink)
                    .where(SlackThreadLink.id == link_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if not link or link.claim_token != claim_token:
                    return False
                cleaned_ts = (thread_ts or "").strip()
                if not link.slack_thread_ts:
                    # Root posts MUST capture a non-empty Slack ts before advancing status.
                    if not cleaned_ts:
                        link.claim_token = None
                        link.claim_expires_at = time.time() + self.retry_backoff_seconds
                        return False
                    link.slack_thread_ts = cleaned_ts
                link.last_notified_status = status
                link.claim_token = None
                link.claim_expires_at = None
                return True
        finally:
            self._idle.set()

    def _release_claim(
        self,
        link_id: str,
        claim_token: str,
        *,
        backoff_seconds: float | None = None,
    ) -> None:
        self._idle.clear()
        try:
            delay = self.retry_backoff_seconds if backoff_seconds is None else backoff_seconds
            with self.database.session(write=True) as db:
                link = db.scalar(
                    select(SlackThreadLink)
                    .where(SlackThreadLink.id == link_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if link and link.claim_token == claim_token:
                    link.claim_token = None
                    link.claim_expires_at = (time.time() + delay) if delay > 0 else None
        finally:
            self._idle.set()

    async def _deliver_one(self, item: dict[str, Any], api: SlackApiClient) -> bool:
        try:
            response = await api.post_message(
                item["channel"],
                item["text"],
                blocks=item["blocks"],
                thread_ts=item["thread_ts"],
            )
        except Exception:
            logger.warning(
                "Failed to deliver Slack thread update for link_id=%s; backing off %.0fs for retry.",
                item["link_id"],
                self.retry_backoff_seconds,
            )
            with contextlib.suppress(Exception):
                await anyio.to_thread.run_sync(
                    self._release_claim, item["link_id"], item["claim_token"]
                )
            return False
        posted_ts = str(response.get("ts") or "").strip() or None
        if not item["thread_ts"] and not posted_ts:
            logger.warning(
                "Slack chat.postMessage returned empty ts for root post link_id=%s; retrying after backoff.",
                item["link_id"],
            )
            with contextlib.suppress(Exception):
                await anyio.to_thread.run_sync(
                    self._release_claim, item["link_id"], item["claim_token"]
                )
            return False
        return await anyio.to_thread.run_sync(
            self._complete_claim,
            item["link_id"],
            item["claim_token"],
            item["status"],
            posted_ts,
        )

    async def deliver_link(self, link_id: str, *, client: SlackApiClient | None = None) -> int:
        """Transactionally claim and deliver one specific Slack thread link."""
        if not self.settings.slack_bot_token and client is None:
            return 0
        item = await anyio.to_thread.run_sync(lambda: self._claim_one(link_id=link_id))
        if item is None:
            return 0
        api = client or SlackApiClient(self.settings)
        return 1 if await self._deliver_one(item, api) else 0

    async def tick_once(
        self,
        *,
        client: SlackApiClient | None = None,
        max_deliveries: int = 50,
    ) -> int:
        """Claim and deliver one link at a time so leases never expire waiting on earlier HTTP calls."""
        if not self.settings.slack_bot_token and client is None:
            return 0
        api = client or SlackApiClient(self.settings)
        sent = 0
        max_attempts = max(max_deliveries * 2, max_deliveries + 50)
        for _ in range(max_attempts):
            if sent >= max_deliveries:
                break
            item = await anyio.to_thread.run_sync(self._claim_one)
            if item is None:
                break
            if await self._deliver_one(item, api):
                sent += 1
        return sent

    async def run(self) -> None:
        while not self._stop.is_set():
            gen = broker.generation()
            try:
                await self.tick_once()
            except Exception:
                logger.warning("SlackNotifier tick failed; will retry.")
            if self._stop.is_set():
                break
            await asyncio.to_thread(broker.wait, self.poll_seconds, gen)


def _encode_ws_frame(
    opcode: int, payload: bytes, *, masked: bool = True, fin: bool = True
) -> bytes:
    header = bytearray([(0x80 if fin else 0x00) | (opcode & 0x0F)])
    mask_bit = 0x80 if masked else 0x00
    length = len(payload)
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))
    if not masked:
        return bytes(header) + payload
    mask = secrets.token_bytes(4)
    masked_payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return bytes(header) + mask + masked_payload


class _AsyncWebSocket:
    """Minimal stdlib RFC 6455 client for Slack Socket Mode (`wss://` / `ws://`)."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        self._closed = False
        self._close_sent = False

    @classmethod
    async def connect(cls, url: str, *, timeout: float = 15.0) -> _AsyncWebSocket:
        parsed = urlsplit(url)
        if parsed.scheme not in {"ws", "wss"} or not parsed.hostname:
            raise ValueError("WebSocket URL must use ws:// or wss://.")
        use_tls = parsed.scheme == "wss"
        port = parsed.port or (443 if use_tls else 80)
        ssl_ctx = ssl.create_default_context() if use_tls else None
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(parsed.hostname, port, ssl=ssl_ctx),
            timeout=timeout,
        )
        try:
            key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
            target = parsed.path or "/"
            if parsed.query:
                target = f"{target}?{parsed.query}"
            host_header = (
                f"{parsed.hostname}:{port}" if parsed.port is not None else parsed.hostname
            )
            request_lines = (
                f"GET {target} HTTP/1.1\r\n"
                f"Host: {host_header}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            )
            writer.write(request_lines.encode("ascii"))
            await asyncio.wait_for(writer.drain(), timeout=timeout)
            raw_headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=timeout)
            lines = raw_headers.decode("latin-1").split("\r\n")
            if not lines or "101" not in lines[0]:
                raise RuntimeError(
                    f"WebSocket handshake rejected: {lines[0] if lines else 'empty'}"
                )
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            expected_accept = base64.b64encode(
                hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            if not hmac.compare_digest(headers.get("sec-websocket-accept", ""), expected_accept):
                raise RuntimeError("WebSocket handshake Sec-WebSocket-Accept mismatch.")
            return cls(reader, writer)
        except BaseException:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            raise

    async def send_json(self, data: dict[str, Any]) -> None:
        encoded = json.dumps(data, separators=(",", ":")).encode("utf-8")
        self._writer.write(_encode_ws_frame(0x1, encoded, masked=True))
        await self._writer.drain()

    async def _send_close_once(self) -> None:
        if self._close_sent:
            return
        self._close_sent = True
        with contextlib.suppress(Exception):
            self._writer.write(_encode_ws_frame(0x8, b"", masked=True))
            await self._writer.drain()

    async def _read_exact_or_stop(self, n: int, stop_event: asyncio.Event | None) -> bytes | None:
        if stop_event is None:
            return await self._reader.readexactly(n)
        if stop_event.is_set():
            return None
        read_task = asyncio.create_task(self._reader.readexactly(n))
        stop_task = asyncio.create_task(stop_event.wait())
        try:
            done, pending = await asyncio.wait(
                {read_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            if stop_task in done:
                return None
            return read_task.result()
        except asyncio.CancelledError:
            read_task.cancel()
            stop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.gather(read_task, stop_task, return_exceptions=True)
            raise

    async def _read_frame(
        self, stop_event: asyncio.Event | None = None
    ) -> tuple[bool, int, bytes] | None:
        head = await self._read_exact_or_stop(2, stop_event)
        if head is None:
            return None
        fin = bool(head[0] & 0x80)
        opcode = head[0] & 0x0F
        masked = bool(head[1] & 0x80)
        length = head[1] & 0x7F
        if length == 126:
            ext = await self._read_exact_or_stop(2, stop_event)
            if ext is None:
                return None
            length = struct.unpack("!H", ext)[0]
        elif length == 127:
            ext = await self._read_exact_or_stop(8, stop_event)
            if ext is None:
                return None
            length = struct.unpack("!Q", ext)[0]
        if length > WS_MAX_MESSAGE_BYTES:
            raise RuntimeError("WebSocket frame exceeds maximum allowed size.")
        mask = b""
        if masked:
            raw_mask = await self._read_exact_or_stop(4, stop_event)
            if raw_mask is None:
                return None
            mask = raw_mask
        payload = b""
        if length:
            raw_payload = await self._read_exact_or_stop(length, stop_event)
            if raw_payload is None:
                return None
            payload = raw_payload
        if masked:
            payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        return fin, opcode, payload

    async def recv_text(self, *, stop_event: asyncio.Event | None = None) -> str | None:
        fragments: list[bytes] = []
        total = 0
        while True:
            try:
                frame = await self._read_frame(stop_event)
            except asyncio.IncompleteReadError:
                return None
            if frame is None:
                return None
            fin, opcode, payload = frame
            if opcode == 0x8:  # Close -> reply once and return cleanly.
                await self._send_close_once()
                return None
            if opcode == 0x9:  # Ping -> Pong
                self._writer.write(_encode_ws_frame(0xA, payload[:125], masked=True))
                await self._writer.drain()
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode in {0x0, 0x1, 0x2}:
                total += len(payload)
                if total > WS_MAX_MESSAGE_BYTES:
                    raise RuntimeError("Fragmented WebSocket message exceeds maximum size.")
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8")

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._send_close_once()
        self._writer.close()
        with contextlib.suppress(Exception):
            await self._writer.wait_closed()


class SlackSocketClient:
    """Outbound Socket Mode client for firewalled/HPC deployments.

    Opens `apps.connections.open` with `slack_app_token`, acknowledges envelopes immediately,
    and dispatches `slash_commands`, `events_api`, and `interactive` concurrently on a bounded
    task pool through the exact same handlers as the signed HTTP webhooks.
    """

    def __init__(
        self,
        database: Database,
        settings: Settings,
        *,
        api_client: SlackApiClient | None = None,
        max_concurrency: int = 8,
    ) -> None:
        self.database = database
        self.settings = settings
        self.api_client = api_client or SlackApiClient(settings)
        self._stop = asyncio.Event()
        self._envelope_semaphore = asyncio.Semaphore(max(1, max_concurrency))
        self._envelope_tasks: set[asyncio.Task[Any]] = set()

    def stop(self) -> None:
        self._stop.set()

    async def _drain_tasks(self, *, cancel: bool = False) -> None:
        if not self._envelope_tasks:
            return
        tasks = list(self._envelope_tasks)
        if cancel:
            for task in tasks:
                task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _process_envelope_payload(
        self,
        envelope: dict[str, Any],
        *,
        api_client: SlackApiClient | None = None,
    ) -> dict[str, Any]:
        env_type = str(envelope.get("type") or "")
        envelope_id = str(envelope.get("envelope_id") or "")
        raw_payload = envelope.get("payload")
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
        api = api_client or self.api_client
        can_post = bool(self.settings.slack_bot_token or api_client is not None)

        if env_type == "slash_commands":

            def _run_cmd() -> SlackCommandOutcome:
                try:
                    with self.database.session(write=True) as db:
                        return handle_slack_command(
                            db,
                            self.settings,
                            slack_team_id=str(payload.get("team_id") or ""),
                            slack_channel_id=str(payload.get("channel_id") or ""),
                            slack_user_id=str(payload.get("user_id") or ""),
                            slack_username=str(payload.get("user_name") or ""),
                            raw_text=str(payload.get("text") or ""),
                            trigger_id=str(payload.get("trigger_id") or envelope_id),
                            raw_seed=json.dumps(payload, sort_keys=True),
                        )
                except Problem as error:
                    return SlackCommandOutcome(
                        response_type="ephemeral",
                        text=error.message,
                        blocks=[
                            {
                                "type": "section",
                                "text": {"type": "mrkdwn", "text": error.message},
                            }
                        ],
                        ok=False,
                        error=error.code,
                        channel_id=str(payload.get("channel_id") or ""),
                        user_id=str(payload.get("user_id") or ""),
                    )

            outcome = await anyio.to_thread.run_sync(_run_cmd)
            if can_post and outcome.channel_id:
                try:
                    if outcome.thread_link_id and outcome.response_type == "in_channel":
                        await SlackNotifier(self.database, self.settings).deliver_link(
                            outcome.thread_link_id, client=api
                        )
                    elif outcome.user_id:
                        await api.post_ephemeral(
                            outcome.channel_id,
                            outcome.user_id,
                            outcome.text,
                            blocks=outcome.blocks,
                        )
                except Exception:
                    logger.warning("Failed to post Socket Mode command response.")
            return {"type": env_type, **outcome.to_http_payload()}

        if env_type == "events_api":

            def _run_event() -> dict[str, Any]:
                with self.database.session(write=True) as db:
                    return handle_slack_event(
                        db,
                        self.settings,
                        payload,
                        raw_seed=envelope_id or json.dumps(payload, sort_keys=True),
                    )

            result = await anyio.to_thread.run_sync(_run_event)
            if (
                can_post
                and result.get("hint")
                and result.get("channel_id")
                and result.get("user_id")
            ):
                with contextlib.suppress(Exception):
                    await api.post_ephemeral(
                        str(result["channel_id"]),
                        str(result["user_id"]),
                        str(result["hint"]),
                    )
            return {"type": env_type, **result}

        if env_type == "interactive":

            def _run_interaction() -> SlackInteractionOutcome:
                with self.database.session(write=True) as db:
                    return handle_slack_interaction(
                        db,
                        self.settings,
                        payload,
                        raw_seed=envelope_id or json.dumps(payload, sort_keys=True),
                    )

            try:
                inter_outcome = await anyio.to_thread.run_sync(_run_interaction)
            except Problem as error:
                ch = str((payload.get("channel") or {}).get("id") or "")
                uid = str((payload.get("user") or {}).get("id") or "")
                if can_post and ch and uid:
                    with contextlib.suppress(Exception):
                        await api.post_ephemeral(ch, uid, error.message)
                return {
                    "type": env_type,
                    "ok": False,
                    "status": error.status,
                    "error": error.code,
                    "message": error.message,
                }
            # Never post duplicate thread replies when Slack retries an interaction.
            # For declined -> cancelled tasks with a thread link, route through SlackNotifier
            # so `last_notified_status` advances ONLY after `chat.postMessage` succeeds.
            if can_post and not inter_outcome.duplicate:
                if inter_outcome.status == "cancelled" and inter_outcome.thread_link_id:
                    with contextlib.suppress(Exception):
                        await SlackNotifier(self.database, self.settings).deliver_link(
                            inter_outcome.thread_link_id, client=api
                        )
                elif inter_outcome.channel_id:
                    with contextlib.suppress(Exception):
                        await api.post_message(
                            inter_outcome.channel_id,
                            inter_outcome.text,
                            blocks=inter_outcome.blocks,
                            thread_ts=inter_outcome.thread_ts or None,
                        )
            return {"type": env_type, **inter_outcome.to_http_payload()}

        return {"type": env_type, "ok": True, "ignored": True}

    async def handle_envelope(
        self,
        envelope: dict[str, Any],
        *,
        send_ack: Callable[[dict[str, Any]], Awaitable[None]],
        api_client: SlackApiClient | None = None,
    ) -> dict[str, Any]:
        env_type = str(envelope.get("type") or "")
        envelope_id = str(envelope.get("envelope_id") or "")

        if env_type == "hello":
            return {"type": "hello", "ok": True}
        if env_type == "disconnect":
            return {"type": "disconnect", "ok": True}

        if envelope_id:
            await send_ack({"envelope_id": envelope_id})

        return await self._process_envelope_payload(envelope, api_client=api_client)

    async def _acquire_slot(self) -> bool:
        """Acquire a concurrency permit before acking an envelope; interrupt cleanly on stop."""
        if self._stop.is_set():
            return False
        acquire_task = asyncio.create_task(self._envelope_semaphore.acquire())
        stop_task = asyncio.create_task(self._stop.wait())
        try:
            done, pending = await asyncio.wait(
                {acquire_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            if stop_task in done:
                if acquire_task in done and not acquire_task.cancelled():
                    self._envelope_semaphore.release()
                return False
            return True
        except asyncio.CancelledError:
            acquire_task.cancel()
            stop_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.gather(acquire_task, stop_task, return_exceptions=True)
            raise

    async def _dispatch_envelope_with_release(self, envelope: dict[str, Any]) -> None:
        try:
            await self._process_envelope_payload(envelope, api_client=self.api_client)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(
                "Slack Socket Mode background envelope dispatch failed for type=%s",
                envelope.get("type"),
            )
        finally:
            self._envelope_semaphore.release()

    async def run_once(self) -> None:
        ws_url = await self.api_client.open_socket_connection()
        ws = await _AsyncWebSocket.connect(ws_url)
        try:
            while not self._stop.is_set():
                raw = await ws.recv_text(stop_event=self._stop)
                if raw is None:
                    break
                try:
                    envelope = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(envelope, dict):
                    continue
                env_type = str(envelope.get("type") or "")
                if env_type == "hello":
                    continue
                if env_type == "disconnect":
                    break
                # Back-pressure the WebSocket reader to at most `max_concurrency` in-flight
                # envelopes BEFORE acknowledging `envelope_id`, so shutdown never cancels an
                # unbounded backlog of already-acked envelopes.
                if not await self._acquire_slot():
                    break
                envelope_id = str(envelope.get("envelope_id") or "")
                try:
                    if envelope_id:
                        await ws.send_json({"envelope_id": envelope_id})
                    task = asyncio.create_task(self._dispatch_envelope_with_release(envelope))
                    self._envelope_tasks.add(task)
                    task.add_done_callback(self._envelope_tasks.discard)
                except BaseException:
                    self._envelope_semaphore.release()
                    raise
        finally:
            await ws.close()
            await self._drain_tasks(cancel=self._stop.is_set())

    async def run(self) -> None:
        if not self.settings.slack_app_token or not self.settings.slack_bot_token:
            missing = []
            if not self.settings.slack_app_token:
                missing.append("MARKOV_SLACK_APP_TOKEN (xapp-...)")
            if not self.settings.slack_bot_token:
                missing.append("MARKOV_SLACK_BOT_TOKEN (xoxb-...)")
            raise Problem(
                503,
                "SLACK_NOT_CONFIGURED",
                f"Configure {' and '.join(missing)} before running Socket Mode.",
            )
        backoff = 1.0
        try:
            while not self._stop.is_set():
                try:
                    await self.run_once()
                    backoff = 1.0
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning(
                        "Slack Socket Mode connection closed; reconnecting in %.1fs.", backoff
                    )
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                    backoff = min(backoff * 2.0, 30.0)
        finally:
            await self._drain_tasks(cancel=True)
