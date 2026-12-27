"""Comprehensive tests for Issue #91: Slack app v1 integration and PR #98 review fixes."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from typing import Any
from urllib.parse import urlencode

import pytest
from alembic import command
from conftest import register
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from sqlalchemy.dialects import postgresql
from typer.testing import CliRunner

from markov.cli import app as cli_app
from markov.config import Settings, get_settings
from markov.db import Database, persist
from markov.errors import Problem
from markov.main import create_app
from markov.migration import migration_config, upgrade_database
from markov.models import (
    Approval,
    Message,
    SlackChannelBinding,
    SlackDelivery,
    SlackIdentity,
    SlackLinkCode,
    SlackThreadLink,
    Task,
    WorkRequest,
    new_id,
)
from markov.security import sha256
from markov.slack import (
    WS_GUID,
    SlackApiClient,
    SlackNotifier,
    SlackSocketClient,
    _AsyncWebSocket,
    _encode_ws_frame,
    build_slack_manifest_yaml,
    handle_slack_event,
    handle_slack_interaction,
    is_valid_slack_response_url,
    normalize_link_code,
    pending_thread_links_query,
    verify_slack_signature,
)
from markov.snapshots import redact_secrets

SIGNING_SECRET = "test-slack-signing-secret-v1"
SYNTHETIC_BOT_TOKEN = "xoxb-synthetic-test-000000000001"
SYNTHETIC_APP_TOKEN = "xapp-1-A0000000000-0000000000000-0123456789abcdef0123456789abcdef"


class _FakeSlackApi(SlackApiClient):
    """Deterministic in-memory Slack Web API stub for webhook, notifier, and Socket Mode tests."""

    def __init__(
        self,
        settings: Settings,
        *,
        fail_next_posts: int = 0,
        fail_channels: set[str] | None = None,
        empty_ts_next_posts: int = 0,
        post_delay_seconds: float = 0.0,
        socket_url: str = "",
        on_post_start: Any = None,
    ) -> None:
        super().__init__(settings)
        self.posted: list[dict[str, Any]] = []
        self.ephemerals: list[dict[str, Any]] = []
        self.response_url_posts: list[dict[str, Any]] = []
        self.fail_next_posts = fail_next_posts
        self.fail_channels = set(fail_channels or set())
        self.empty_ts_next_posts = empty_ts_next_posts
        self.post_delay_seconds = post_delay_seconds
        self.socket_url = socket_url
        self.on_post_start = on_post_start

    async def post_message(
        self,
        channel: str,
        text: str,
        *,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
    ) -> dict[str, Any]:
        if self.on_post_start is not None:
            self.on_post_start(channel, thread_ts)
        if self.post_delay_seconds > 0:
            await asyncio.sleep(self.post_delay_seconds)
        if channel in self.fail_channels:
            raise RuntimeError(f"Simulated persistent Slack failure on channel {channel}")
        if self.fail_next_posts > 0:
            self.fail_next_posts -= 1
            raise RuntimeError("Simulated transient Slack API 500 error")
        if self.empty_ts_next_posts > 0:
            self.empty_ts_next_posts -= 1
            return {"ok": True, "ts": ""}
        ts = f"1750000999.{len(self.posted) + 1:06d}"
        self.posted.append(
            {
                "channel": channel,
                "text": text,
                "blocks": blocks,
                "thread_ts": thread_ts,
                "ts": ts,
            }
        )
        return {"ok": True, "ts": ts}

    async def post_response_url(
        self,
        response_url: str,
        text: str,
        *,
        response_type: str = "ephemeral",
    ) -> dict[str, Any]:
        if not is_valid_slack_response_url(response_url):
            raise Problem(400, "INVALID_RESPONSE_URL", "Invalid Slack response_url.")
        self.response_url_posts.append(
            {"url": response_url, "text": text, "response_type": response_type}
        )
        return {"ok": True}

    async def post_ephemeral(
        self,
        channel: str,
        user: str,
        text: str,
        *,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
    ) -> dict[str, Any]:
        if self.post_delay_seconds > 0:
            await asyncio.sleep(self.post_delay_seconds)
        self.ephemerals.append(
            {
                "channel": channel,
                "user": user,
                "text": text,
                "blocks": blocks,
                "thread_ts": thread_ts,
            }
        )
        return {"ok": True}

    async def open_socket_connection(self) -> str:
        if not self.socket_url:
            raise RuntimeError("No fake socket_url configured.")
        return self.socket_url


def sign_slack_request(
    raw_body: bytes,
    *,
    secret: str = SIGNING_SECRET,
    timestamp: int | None = None,
) -> dict[str, str]:
    ts = str(int(time.time()) if timestamp is None else timestamp)
    basestring = f"v0:{ts}:".encode() + raw_body
    sig = "v0=" + hmac.new(secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()
    return {
        "X-Slack-Request-Timestamp": ts,
        "X-Slack-Signature": sig,
    }


@pytest.fixture
def config(tmp_path) -> Settings:
    """Override conftest's config while honoring MARKOV_TEST_DATABASE_URL for PostgreSQL CI."""
    return Settings(
        _env_file=None,
        database_url=os.environ.get(
            "MARKOV_TEST_DATABASE_URL", f"sqlite:///{tmp_path / 'slack.db'}"
        ),
        data_dir=tmp_path,
        model_provider="mock",
        embedded_worker=False,
        demo_enabled=False,
        app_url="https://markov.example.org",
        allowed_origins=["http://localhost:8000", "https://markov.example.org"],
        slack_signing_secret=SIGNING_SECRET,
        slack_bot_token=SYNTHETIC_BOT_TOKEN,
        slack_app_token=SYNTHETIC_APP_TOKEN,
        slack_socket_mode=True,
    )


@pytest.fixture
def slack_env(config: Settings, database: Database):
    """Uses shared conftest `database` fixture so both SQLite and PostgreSQL CI run every test."""
    fake_api = _FakeSlackApi(config)
    app = create_app(config, database)
    app.state.slack_api_client = fake_api
    with (
        TestClient(app, headers={"X-Markov-Client": "web"}) as human_client,
        TestClient(app) as webhook_client,
    ):
        alice = register(human_client, "alice")
        project = human_client.post(
            "/v1/projects",
            headers=alice["headers"],
            json={"tenant_id": alice["team"]["id"], "name": "Scheduler"},
        ).json()
        inv = human_client.post(
            f"/v1/projects/{project['id']}/invitations",
            headers=alice["headers"],
            json={},
        ).json()["token"]
        bob = register(human_client, "bob")
        assert (
            human_client.post(
                "/v1/invitations/accept", headers=bob["headers"], json={"token": inv}
            ).status_code
            == 200
        )
        outsider = register(human_client, "carol")
        workspace = human_client.post(
            f"/v1/projects/{project['id']}/workspaces",
            headers=alice["headers"],
            json={
                "title": "Lease recovery",
                "goal": "Verify lease fencing without duplicate effects.",
            },
        ).json()
        draft = human_client.post(
            f"/v1/workspaces/{workspace['id']}/checkpoint-drafts",
            headers=alice["headers"],
            json={
                "title": "Initial lease design",
                "summary": "Document lease epoch fencing. No tests executed yet.",
                "files": [
                    {
                        "path": "lease.md",
                        "content": "# Lease design\nSECRET_ARTIFACT_CONTENT_NEVER_DUMP_TO_SLACK",
                    }
                ],
            },
        ).json()["draft"]
        checkpoint = human_client.post(
            f"/v1/checkpoint-drafts/{draft['id']}/publish",
            headers=alice["headers"],
            json={"manifest_sha256": draft["manifest_sha256"]},
        ).json()
        auto_agent = human_client.post(
            "/v1/agents",
            headers=alice["headers"],
            json={
                "project_id": project["id"],
                "name": "Alice Auto",
                "handle": "alice-auto",
                "execution_mode": "hosted",
                "policy": "auto",
            },
        ).json()
        owner_only_agent = human_client.post(
            "/v1/agents",
            headers=alice["headers"],
            json={
                "project_id": project["id"],
                "name": "Alice Guarded",
                "handle": "alice-guarded",
                "execution_mode": "hosted",
                "policy": "owner_only",
            },
        ).json()
        manual_agent = human_client.post(
            "/v1/agents",
            headers=alice["headers"],
            json={
                "project_id": project["id"],
                "name": "Alice Manual",
                "handle": "alice-manual",
                "execution_mode": "hosted",
                "policy": "manual",
            },
        ).json()
        recipe_agent = human_client.post(
            "/v1/agents",
            headers=alice["headers"],
            json={
                "project_id": project["id"],
                "name": "Alice Runner",
                "handle": "alice-runner",
                "execution_mode": "connector",
                "policy": "auto",
            },
        ).json()
        enroll_token = human_client.post(
            f"/v1/agents/{recipe_agent['id']}/enrollments",
            headers=alice["headers"],
            json={},
        ).json()["enrollment_token"]
        enrolled = human_client.post(
            "/v1/runners/enroll",
            json={
                "enrollment_token": enroll_token,
                "name": "Lab Linux",
                "platform": "Linux",
                "adapter": "recipes",
                "recipes": [
                    {
                        "id": "unit_tests",
                        "name": "Unit tests",
                        "argv": ["python", "-m", "pytest"],
                        "workspace": ".",
                        "timeout_seconds": 60,
                        "description": "Run unit tests",
                    }
                ],
            },
        ).json()
        yield {
            "app": app,
            "config": config,
            "db": database,
            "fake_api": fake_api,
            "client": human_client,
            "webhook": webhook_client,
            "alice": alice,
            "bob": bob,
            "outsider": outsider,
            "project": project,
            "workspace": workspace,
            "checkpoint": checkpoint,
            "auto_agent": auto_agent,
            "owner_only_agent": owner_only_agent,
            "manual_agent": manual_agent,
            "recipe_agent": recipe_agent,
            "runner": enrolled["runner"],
            "runner_headers": {"Authorization": f"Bearer {enrolled['token']}"},
        }


def _post_command(
    webhook: TestClient,
    *,
    text_cmd: str,
    team_id: str = "T01234ABCDE",
    channel_id: str = "C01234ABCDE",
    user_id: str = "U_ALICE",
    user_name: str = "alice",
    trigger_id: str | None = None,
    response_url: str | None = None,
    secret: str = SIGNING_SECRET,
    timestamp: int | None = None,
):
    fields: dict[str, str] = {
        "team_id": team_id,
        "channel_id": channel_id,
        "user_id": user_id,
        "user_name": user_name,
        "command": "/markov",
        "text": text_cmd,
        "trigger_id": trigger_id or f"trig_{secrets.token_hex(8)}",
    }
    if response_url is not None:
        fields["response_url"] = response_url
    body = urlencode(fields).encode("utf-8")
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        **sign_slack_request(body, secret=secret, timestamp=timestamp),
    }
    return webhook.post("/v1/slack/commands", content=body, headers=headers)


def _post_event(
    webhook: TestClient,
    payload: dict[str, Any],
    *,
    secret: str = SIGNING_SECRET,
    timestamp: int | None = None,
):
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        **sign_slack_request(body, secret=secret, timestamp=timestamp),
    }
    return webhook.post("/v1/slack/events", content=body, headers=headers)


def _post_interaction(
    webhook: TestClient,
    payload: dict[str, Any],
    *,
    secret: str = SIGNING_SECRET,
    timestamp: int | None = None,
):
    body = urlencode({"payload": json.dumps(payload)}).encode("utf-8")
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        **sign_slack_request(body, secret=secret, timestamp=timestamp),
    }
    return webhook.post("/v1/slack/interactions", content=body, headers=headers)


def _link_user(
    client: TestClient,
    webhook: TestClient,
    person: dict[str, Any],
    *,
    team_id: str = "T01234ABCDE",
    slack_user_id: str = "U_ALICE",
    slack_username: str = "alice",
) -> str:
    res = client.post("/v1/slack/link-codes", headers=person["headers"])
    assert res.status_code == 201, res.text
    code = res.json()["code"]
    cmd = _post_command(
        webhook,
        text_cmd=f"link {code}",
        team_id=team_id,
        user_id=slack_user_id,
        user_name=slack_username,
    )
    assert cmd.status_code == 200, cmd.text
    assert cmd.json()["ok"] is True
    return code


# ---------------------------------------------------------------------------
# 1. HMAC-SHA256 signature verification & replay window
# ---------------------------------------------------------------------------


def test_verify_slack_signature_unit_and_http(slack_env, tmp_path):
    now = 1_750_000_000.0
    body = b"team_id=T1&text=help"
    headers = sign_slack_request(body, secret=SIGNING_SECRET, timestamp=int(now))
    verify_slack_signature(
        SIGNING_SECRET,
        headers["X-Slack-Request-Timestamp"],
        headers["X-Slack-Signature"],
        body,
        now=now,
    )

    with pytest.raises(Problem) as exc:
        verify_slack_signature(
            "", headers["X-Slack-Request-Timestamp"], headers["X-Slack-Signature"], body, now=now
        )
    assert exc.value.status == 503
    assert exc.value.code == "SLACK_NOT_CONFIGURED"

    with pytest.raises(Problem) as exc:
        verify_slack_signature(SIGNING_SECRET, None, None, body, now=now)
    assert exc.value.status == 401

    for delta in (-301, 301):
        stale_headers = sign_slack_request(body, secret=SIGNING_SECRET, timestamp=int(now + delta))
        with pytest.raises(Problem) as exc:
            verify_slack_signature(
                SIGNING_SECRET,
                stale_headers["X-Slack-Request-Timestamp"],
                stale_headers["X-Slack-Signature"],
                body,
                now=now,
            )
        assert exc.value.status == 401
        assert exc.value.code == "SLACK_SIGNATURE_EXPIRED"

    webhook = slack_env["webhook"]
    bad_secret = _post_command(webhook, text_cmd="help", secret="wrong-secret")
    assert bad_secret.status_code == 401
    assert bad_secret.json()["error"]["code"] == "SLACK_SIGNATURE_INVALID"

    stale = _post_command(webhook, text_cmd="help", timestamp=int(time.time()) - 600)
    assert stale.status_code == 401
    assert stale.json()["error"]["code"] == "SLACK_SIGNATURE_EXPIRED"

    raw = b"team_id=T1&text=help"
    tampered_headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        **sign_slack_request(raw, secret=SIGNING_SECRET),
    }
    tampered = webhook.post(
        "/v1/slack/commands", content=raw + b"&tamper=1", headers=tampered_headers
    )
    assert tampered.status_code == 401

    challenge = _post_event(webhook, {"type": "url_verification", "challenge": "abc123"})
    assert challenge.status_code == 200
    assert challenge.json() == {"challenge": "abc123"}

    unsigned_challenge = webhook.post(
        "/v1/slack/events", json={"type": "url_verification", "challenge": "abc123"}
    )
    assert unsigned_challenge.status_code == 401

    unconfigured_cfg = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'noslack.db'}",
        data_dir=tmp_path,
        model_provider="mock",
        embedded_worker=False,
    )
    unconfigured_db = Database(unconfigured_cfg.database_url)
    try:
        with TestClient(create_app(unconfigured_cfg, unconfigured_db)) as raw_client:
            res = raw_client.post(
                "/v1/slack/events",
                json={"type": "url_verification", "challenge": "nope"},
            )
            assert res.status_code == 503
            assert res.json()["error"]["code"] == "SLACK_NOT_CONFIGURED"
    finally:
        unconfigured_db.close()


# ---------------------------------------------------------------------------
# 2. One-use hashed link codes, identity linking/unlinking & unlinked refusal
# ---------------------------------------------------------------------------


def test_link_code_hashed_one_use_expiry_and_identity_lifecycle(slack_env):
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    bob = slack_env["bob"]
    db = slack_env["db"]

    unlinked = _post_command(webhook, text_cmd="status", user_id="U_UNLINKED")
    assert unlinked.status_code == 200
    assert unlinked.json()["ok"] is False
    assert unlinked.json()["error"] == "SLACK_USER_UNLINKED"
    assert (
        "Link your Slack account in Markov first with /markov link <code>."
        in unlinked.json()["text"]
    )

    created = client.post("/v1/slack/link-codes", headers=alice["headers"])
    assert created.status_code == 201
    code = created.json()["code"]
    assert code.startswith("MK-")
    assert created.json()["expires_at"] > time.time() + 600

    with db.session() as session:
        rows = list(session.scalars(select(SlackLinkCode)))
        assert len(rows) == 1
        assert rows[0].code_hash == sha256(normalize_link_code(code))
        assert code not in rows[0].code_hash
        assert rows[0].consumed_at is None

    assert (
        client.post(
            "/v1/slack/link-codes", headers={**alice["headers"], "X-Markov-Client": "mcp"}
        ).status_code
        == 403
    )
    assert (
        client.post("/v1/slack/link-codes", headers=slack_env["runner_headers"]).status_code == 403
    )

    linked = _post_command(
        webhook, text_cmd=f"link {code}", user_id="U_ALICE", user_name="alice_slk"
    )
    assert linked.status_code == 200
    assert linked.json()["ok"] is True
    assert "@alice" in linked.json()["text"]

    reused = _post_command(webhook, text_cmd=f"link {code}", user_id="U_BOB2")
    assert reused.status_code == 200
    assert reused.json()["ok"] is False
    assert reused.json()["error"] == "INVALID_LINK_CODE"

    exp_code = client.post("/v1/slack/link-codes", headers=bob["headers"]).json()["code"]
    with db.session(write=True) as session:
        row = session.scalar(
            select(SlackLinkCode).where(
                SlackLinkCode.code_hash == sha256(normalize_link_code(exp_code))
            )
        )
        assert row is not None
        row.expires_at = time.time() - 5
    expired_try = _post_command(webhook, text_cmd=f"link {exp_code}", user_id="U_BOB")
    assert expired_try.status_code == 200
    assert expired_try.json()["ok"] is False
    assert expired_try.json()["error"] == "INVALID_LINK_CODE"

    bob_code = client.post("/v1/slack/link-codes", headers=bob["headers"]).json()["code"]
    conflict_try = _post_command(webhook, text_cmd=f"link {bob_code}", user_id="U_ALICE")
    assert conflict_try.status_code == 200
    assert conflict_try.json()["ok"] is False
    assert conflict_try.json()["error"] == "STALE_VERSION"

    status = client.get("/v1/slack/status", headers=alice["headers"]).json()
    assert status["socket_ready"] is True
    assert status["http_ready"] is True
    assert status["missing"] == []
    assert len(status["identities"]) == 1
    identity_id = status["identities"][0]["id"]
    assert status["identities"][0]["slack_username"] == "alice_slk"

    assert (
        client.delete(f"/v1/slack/identities/{identity_id}", headers=bob["headers"]).status_code
        == 404
    )
    assert (
        client.delete(
            f"/v1/slack/identities/{identity_id}",
            headers={**alice["headers"], "X-Markov-Client": "mcp"},
        ).status_code
        == 403
    )
    assert (
        client.delete(f"/v1/slack/identities/{identity_id}", headers=alice["headers"]).status_code
        == 200
    )
    with db.session() as session:
        assert len(list(session.scalars(select(SlackIdentity)))) == 0


# ---------------------------------------------------------------------------
# 3. Channel binding authorization matrix
# ---------------------------------------------------------------------------


def test_channel_binding_authorization_matrix(slack_env):
    client = slack_env["client"]
    alice = slack_env["alice"]
    bob = slack_env["bob"]
    outsider = slack_env["outsider"]
    ws_id = slack_env["workspace"]["id"]
    project_id = slack_env["project"]["id"]

    payload = {
        "slack_team_id": "T01234ABCDE",
        "slack_channel_id": "C01234ABCDE",
        "channel_name": "#lease-recovery",
    }

    assert (
        client.get(
            f"/v1/workspaces/{ws_id}/slack-bindings", headers=outsider["headers"]
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings", headers=outsider["headers"], json=payload
        ).status_code
        == 404
    )
    assert (
        client.get(f"/v1/workspaces/{ws_id}/slack-bindings", headers=bob["headers"]).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings", headers=bob["headers"], json=payload
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers={**alice["headers"], "X-Markov-Client": "mcp"},
            json=payload,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=slack_env["runner_headers"],
            json=payload,
        ).status_code
        == 403
    )

    bound = client.post(
        f"/v1/workspaces/{ws_id}/slack-bindings", headers=alice["headers"], json=payload
    )
    assert bound.status_code == 201, bound.text
    binding_id = bound.json()["id"]
    assert bound.json()["channel_name"] == "lease-recovery"
    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings", headers=alice["headers"], json=payload
        ).status_code
        == 409
    )

    assert (
        client.delete(f"/v1/slack-bindings/{binding_id}", headers=outsider["headers"]).status_code
        == 404
    )
    assert (
        client.delete(f"/v1/slack-bindings/{binding_id}", headers=bob["headers"]).status_code == 403
    )
    assert (
        client.delete(
            f"/v1/slack-bindings/{binding_id}",
            headers={**alice["headers"], "X-Markov-Client": "mcp"},
        ).status_code
        == 403
    )

    bob_ws = client.post(
        f"/v1/projects/{project_id}/workspaces",
        headers=bob["headers"],
        json={"title": "Bob space", "goal": "Project owner bind check."},
    ).json()
    proj_owner_bind = client.post(
        f"/v1/workspaces/{bob_ws['id']}/slack-bindings",
        headers=alice["headers"],
        json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C99999BOBWS"},
    )
    assert proj_owner_bind.status_code == 201
    assert (
        client.delete(
            f"/v1/slack-bindings/{proj_owner_bind.json()['id']}", headers=alice["headers"]
        ).status_code
        == 200
    )

    archived = client.patch(
        f"/v1/workspaces/{bob_ws['id']}",
        headers={**bob["headers"], "If-Match": str(bob_ws["version"])},
        json={"status": "archived"},
    )
    assert archived.status_code == 200
    arch_bind = client.post(
        f"/v1/workspaces/{bob_ws['id']}/slack-bindings",
        headers=bob["headers"],
        json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C99999ARCHV"},
    )
    assert arch_bind.status_code == 409
    assert arch_bind.json()["error"]["code"] == "WORKSPACE_ARCHIVED"

    assert (
        client.delete(f"/v1/slack-bindings/{binding_id}", headers=alice["headers"]).status_code
        == 200
    )
    with slack_env["db"].session() as session:
        assert len(list(session.scalars(select(SlackChannelBinding)))) == 0


# ---------------------------------------------------------------------------
# 4. /markov commands, approvals, membership revocation, plain @mentions & M5 scoping
# ---------------------------------------------------------------------------


def test_commands_plain_mentions_approvals_and_membership_revocation(slack_env):
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    bob = slack_env["bob"]
    ws_id = slack_env["workspace"]["id"]
    db = slack_env["db"]
    fake_api: _FakeSlackApi = slack_env["fake_api"]

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={
                "slack_team_id": "T01234ABCDE",
                "slack_channel_id": "C01234ABCDE",
                "channel_name": "lease-recovery",
            },
        ).status_code
        == 201
    )
    _link_user(client, webhook, alice, slack_user_id="U_ALICE", slack_username="alice")
    _link_user(client, webhook, bob, slack_user_id="U_BOB", slack_username="bob")

    help_res = _post_command(webhook, text_cmd="help")
    assert help_res.status_code == 200
    assert "/markov ask" in help_res.json()["text"]

    status_res = _post_command(webhook, text_cmd="status")
    assert status_res.status_code == 200
    assert "Lease recovery" in status_res.json()["text"]
    assert f"https://markov.example.org/explorations/{ws_id}" in status_res.json()["text"]

    cp_res = _post_command(webhook, text_cmd="checkpoint")
    assert cp_res.status_code == 200
    assert "c1" in cp_res.json()["text"]
    assert "SECRET_ARTIFACT_CONTENT_NEVER_DUMP_TO_SLACK" not in cp_res.text

    # H4: /v1/slack/events acknowledges immediately and records discussion ONLY -> ZERO tasks!
    ev_res = _post_event(
        webhook,
        {
            "type": "event_callback",
            "team_id": "T01234ABCDE",
            "event_id": "Ev_MENTION_001",
            "event": {
                "type": "app_mention",
                "user": "U_BOB",
                "channel": "C01234ABCDE",
                "text": "<@U_MARKOV_BOT> hey @alice-auto what do you think?",
                "ts": "1750000001.000100",
            },
        },
    )
    assert ev_res.status_code == 200
    assert ev_res.json() == {"ok": True, "accepted": True}
    with db.session() as session:
        assert len(list(session.scalars(select(WorkRequest)))) == 0
        assert len(list(session.scalars(select(Task)))) == 0
        msgs = list(session.scalars(select(Message)))
        assert len(msgs) == 1
        assert msgs[0].provenance.get("client") == "slack"
        assert "@alice-auto" in msgs[0].body

    # Bot messages are ignored.
    bot_ev = _post_event(
        webhook,
        {
            "type": "event_callback",
            "team_id": "T01234ABCDE",
            "event_id": "Ev_BOT_001",
            "event": {
                "type": "message",
                "bot_id": "B01234",
                "channel": "C01234ABCDE",
                "text": "Bot echo",
                "ts": "1750000002.000100",
            },
        },
    )
    assert bot_ev.status_code == 200
    with db.session() as session:
        assert len(list(session.scalars(select(Message)))) == 1

    # /markov ask @alice-auto -> fast ephemeral ack + background root post capturing thread_ts + M5 tenant/project!
    ask_auto = _post_command(
        webhook,
        text_cmd="ask @alice-auto Audit lease renewal edge cases.",
        user_id="U_BOB",
        trigger_id="trig_ask_auto_1",
    )
    assert ask_auto.status_code == 200
    ask_auto_json = ask_auto.json()
    assert ask_auto_json["ok"] is True
    assert ask_auto_json["response_type"] == "ephemeral"
    assert ask_auto_json["task_id"]
    with db.session() as session:
        t = session.get(Task, ask_auto_json["task_id"])
        assert t is not None
        assert t.status == "queued"
        wr = session.get(WorkRequest, t.request_id)
        assert wr is not None
        assert wr.idempotency_key.startswith("slack:")
        link = session.scalar(select(SlackThreadLink).where(SlackThreadLink.task_id == t.id))
        assert link is not None
        # M5: ProjectScoped fields populated!
        assert link.tenant_id == slack_env["project"]["tenant_id"]
        assert link.project_id == slack_env["project"]["id"]
        # H3: Background chat.postMessage captured the real root ts!
        assert link.slack_thread_ts == fake_api.posted[-1]["ts"]
        assert link.last_notified_status == "queued"

    reserved = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice["headers"], "Idempotency-Key": "slack:forged-key"},
        json={
            "title": "Forged",
            "body": "Should be rejected",
            "checkpoint_id": slack_env["checkpoint"]["id"],
            "target_kind": "agent",
            "target_id": slack_env["auto_agent"]["id"],
            "kind": "analysis",
        },
    )
    assert reserved.status_code == 422
    assert reserved.json()["error"]["code"] == "RESERVED_IDEMPOTENCY_KEY"

    # owner_only: Alice auto-accepts; Bob requires Alice's exact approval.
    owner_ask = _post_command(
        webhook,
        text_cmd="ask @alice-guarded Check fencing epochs.",
        user_id="U_ALICE",
        trigger_id="trig_owner_only_alice",
    )
    assert owner_ask.status_code == 200
    assert owner_ask.json()["ok"] is True
    assert owner_ask.json().get("approval_id") is None

    teammate_ask = _post_command(
        webhook,
        text_cmd="ask @alice-guarded Review retry idempotency.",
        user_id="U_BOB",
        trigger_id="trig_owner_only_bob",
    )
    assert teammate_ask.status_code == 200
    tm_json = teammate_ask.json()
    assert tm_json["ok"] is True
    assert tm_json["response_type"] == "ephemeral"
    # H3: Ephemeral slash-command ack has plain text + hub link ONLY — ZERO approval buttons!
    assert "blocks" not in tm_json
    assert f"https://markov.example.org/explorations/{ws_id}" in tm_json["text"]
    approval_id = tm_json["approval_id"]
    task_id = tm_json["task_id"]
    assert approval_id and task_id
    # Canonical approval buttons live ONLY on the durable root channel post created by SlackNotifier!
    root_blocks = fake_api.posted[-1]["blocks"]
    action_block = next(b for b in root_blocks if b["type"] == "actions")
    approve_btn = next(e for e in action_block["elements"] if e["action_id"] == "markov_approve")
    btn_payload = json.loads(approve_btn["value"])
    assert btn_payload["approval_id"] == approval_id
    assert len(btn_payload["manifest_sha256"]) == 64

    # H4: /v1/slack/interactions acks immediately (`200 {"ok": True}`) and enforces exact owner/hash off-loop.
    # Wrong user (Bob) -> refused (403 in handler, ephemeral error posted, task stays approval_required).
    wrong_payload = {
        "type": "block_actions",
        "team": {"id": "T01234ABCDE"},
        "user": {"id": "U_BOB"},
        "channel": {"id": "C01234ABCDE"},
        "actions": [
            {
                "action_id": "markov_approve",
                "action_ts": "1750000010.000100",
                "value": approve_btn["value"],
            }
        ],
    }
    with db.session(write=True) as session:
        with pytest.raises(Problem) as exc:
            handle_slack_interaction(session, slack_env["config"], wrong_payload)
        assert exc.value.status == 403
        assert exc.value.code == "FORBIDDEN"
        session.rollback()
    wrong_user_click = _post_interaction(webhook, wrong_payload)
    assert wrong_user_click.status_code == 200
    assert wrong_user_click.json() == {"ok": True}
    assert "Only the named agent owner" in fake_api.ephemerals[-1]["text"]

    # Tampered manifest_sha256 -> refused (409 in handler, ephemeral error posted, task unchanged).
    tampered_payload = {
        "type": "block_actions",
        "team": {"id": "T01234ABCDE"},
        "user": {"id": "U_ALICE"},
        "channel": {"id": "C01234ABCDE"},
        "actions": [
            {
                "action_id": "markov_approve",
                "action_ts": "1750000011.000100",
                "value": json.dumps({"approval_id": approval_id, "manifest_sha256": "0" * 64}),
            }
        ],
    }
    with db.session(write=True) as session:
        with pytest.raises(Problem) as exc:
            handle_slack_interaction(session, slack_env["config"], tampered_payload)
        assert exc.value.status == 409
        session.rollback()
    tampered_click = _post_interaction(webhook, tampered_payload)
    assert tampered_click.status_code == 200
    assert "exact frozen action and input manifest" in fake_api.ephemerals[-1]["text"]
    with db.session() as session:
        assert session.get(Task, task_id).status == "approval_required"

    # Named agent owner (Alice) clicking Approve with exact manifest_sha256 -> succeeds!
    valid_click = _post_interaction(
        webhook,
        {
            "type": "block_actions",
            "team": {"id": "T01234ABCDE"},
            "user": {"id": "U_ALICE"},
            "channel": {"id": "C01234ABCDE"},
            "actions": [
                {
                    "action_id": "markov_approve",
                    "action_ts": "1750000012.000100",
                    "value": approve_btn["value"],
                }
            ],
        },
    )
    assert valid_click.status_code == 200, valid_click.text
    assert valid_click.json() == {"ok": True}
    with db.session() as session:
        assert session.get(Task, task_id).status == "queued"
        assert session.get(Approval, approval_id).status == "approved"

    # /markov run <recipe> @<agent> -> plain button-free ephemeral ack; canonical buttons on root post;
    # Alice declines via button and SlackNotifier delivers the cancelled thread reply.
    run_res = _post_command(
        webhook,
        text_cmd="run unit_tests @alice-runner Run lease suite after refactor.",
        user_id="U_ALICE",
        trigger_id="trig_run_recipe_1",
    )
    assert run_res.status_code == 200
    run_json = run_res.json()
    assert run_json["ok"] is True
    assert "blocks" not in run_json
    recipe_approval_id = run_json["approval_id"]
    recipe_task_id = run_json["task_id"]
    run_root = fake_api.posted[-1]
    run_actions = next(b for b in run_root["blocks"] if b["type"] == "actions")
    decline_btn = next(e for e in run_actions["elements"] if e["action_id"] == "markov_decline")
    decline_click = _post_interaction(
        webhook,
        {
            "type": "block_actions",
            "team": {"id": "T01234ABCDE"},
            "user": {"id": "U_ALICE"},
            "channel": {"id": "C01234ABCDE"},
            "container": {"thread_ts": run_root["ts"]},
            "actions": [
                {
                    "action_id": "markov_decline",
                    "action_ts": "1750000015.000100",
                    "value": decline_btn["value"],
                }
            ],
        },
    )
    assert decline_click.status_code == 200
    assert decline_click.json() == {"ok": True}
    with db.session() as session:
        assert session.get(Task, recipe_task_id).status == "cancelled"
        assert session.get(Approval, recipe_approval_id).status == "declined"
        rlink = session.scalar(
            select(SlackThreadLink).where(SlackThreadLink.task_id == recipe_task_id)
        )
        assert rlink is not None
        assert rlink.last_notified_status == "cancelled"

    # Removing Bob revokes Slack command and event access immediately.
    assert (
        client.delete(
            f"/v1/projects/{slack_env['project']['id']}/members/{bob['user']['id']}",
            headers=alice["headers"],
        ).status_code
        == 200
    )
    bob_after = _post_command(
        webhook,
        text_cmd="ask @alice-auto Should fail now.",
        user_id="U_BOB",
        trigger_id="trig_bob_removed",
    )
    assert bob_after.json()["ok"] is False
    assert bob_after.json()["error"] == "NOT_FOUND"

    with db.session() as session:
        msg_count_before = len(list(session.scalars(select(Message))))
    _post_event(
        webhook,
        {
            "type": "event_callback",
            "team_id": "T01234ABCDE",
            "event_id": "Ev_BOB_REMOVED",
            "event": {
                "type": "message",
                "user": "U_BOB",
                "channel": "C01234ABCDE",
                "text": "Removed member should not record messages",
                "ts": "1750000020.000100",
            },
        },
    )
    with db.session() as session:
        assert len(list(session.scalars(select(Message)))) == msg_count_before


# ---------------------------------------------------------------------------
# 5. Durable retry deduplication, M1 dual app_mention+message dedup, and M2 no duplicate posts
# ---------------------------------------------------------------------------


def test_retry_dedup_dual_app_mention_message_and_no_duplicate_interaction_post(slack_env):
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    db = slack_env["db"]
    fake_api: _FakeSlackApi = slack_env["fake_api"]

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C01234ABCDE"},
        ).status_code
        == 201
    )

    # Rejected attempt rolls back cleanly and does not poison subsequent valid call.
    before_link = _post_command(
        webhook, text_cmd="status", user_id="U_ALICE", trigger_id="trig_reusable_after_reject"
    )
    assert before_link.json()["ok"] is False
    _link_user(client, webhook, alice, slack_user_id="U_ALICE", slack_username="alice")
    after_link = _post_command(
        webhook, text_cmd="status", user_id="U_ALICE", trigger_id="trig_reusable_after_reject"
    )
    assert after_link.json()["ok"] is True

    # Command retry with same trigger_id creates exactly ONE WorkRequest / Task.
    first_cmd = _post_command(
        webhook,
        text_cmd="ask @alice-manual Check retries.",
        user_id="U_ALICE",
        trigger_id="trig_dedup_001",
    )
    second_cmd = _post_command(
        webhook,
        text_cmd="ask @alice-manual Check retries.",
        user_id="U_ALICE",
        trigger_id="trig_dedup_001",
    )
    assert first_cmd.status_code == 200 and second_cmd.status_code == 200
    assert first_cmd.json()["ok"] is True
    assert second_cmd.json()["duplicate"] is True
    with db.session() as session:
        assert len(list(session.scalars(select(WorkRequest)))) == 1
        assert len(list(session.scalars(select(Task)))) == 1

    # M1: Slack sending BOTH `app_mention` AND `message` for the same post (distinct event_ids,
    # identical team_id + channel_id + ts) records EXACTLY ONE Markov Message!
    dual_ts = "1750000100.000100"
    _post_event(
        webhook,
        {
            "type": "event_callback",
            "team_id": "T01234ABCDE",
            "event_id": "Ev_DUAL_MENTION",
            "event": {
                "type": "app_mention",
                "user": "U_ALICE",
                "channel": "C01234ABCDE",
                "text": "<@U_BOT> Dual-delivered Slack post.",
                "ts": dual_ts,
            },
        },
    )
    _post_event(
        webhook,
        {
            "type": "event_callback",
            "team_id": "T01234ABCDE",
            "event_id": "Ev_DUAL_MESSAGE",
            "event": {
                "type": "message",
                "user": "U_ALICE",
                "channel": "C01234ABCDE",
                "text": "<@U_BOT> Dual-delivered Slack post.",
                "ts": dual_ts,
            },
        },
    )
    # Exact event_id retry too.
    with db.session(write=True) as session:
        dup_result = handle_slack_event(
            session,
            slack_env["config"],
            {
                "type": "event_callback",
                "team_id": "T01234ABCDE",
                "event_id": "Ev_DUAL_MENTION",
                "event": {
                    "type": "app_mention",
                    "user": "U_ALICE",
                    "channel": "C01234ABCDE",
                    "text": "<@U_BOT> Dual-delivered Slack post.",
                    "ts": dual_ts,
                },
            },
        )
        assert dup_result["duplicate"] is True

    with db.session() as session:
        discussion_msgs = [
            m for m in session.scalars(select(Message)) if m.body == "Dual-delivered Slack post."
        ]
        assert len(discussion_msgs) == 1
        deliveries = list(session.scalars(select(SlackDelivery)))
        assert any(d.dedup_key == "cmd:trig_dedup_001" for d in deliveries)
        assert any(d.dedup_key == "event:T01234ABCDE:Ev_DUAL_MENTION" for d in deliveries)
        assert any(d.dedup_key == f"msg:T01234ABCDE:C01234ABCDE:{dual_ts}" for d in deliveries)

    # M2: Duplicate interaction returns 200 ack and NEVER calls post_message a second time!
    root_blocks = fake_api.posted[-1]["blocks"]
    action_block = next(b for b in root_blocks if b["type"] == "actions")
    approve_btn = next(e for e in action_block["elements"] if e["action_id"] == "markov_approve")
    inter_payload = {
        "type": "block_actions",
        "team": {"id": "T01234ABCDE"},
        "user": {"id": "U_ALICE"},
        "channel": {"id": "C01234ABCDE"},
        "actions": [
            {
                "action_id": "markov_approve",
                "action_ts": "1750000200.000100",
                "value": approve_btn["value"],
            }
        ],
    }
    posts_before = len(fake_api.posted)
    i1 = _post_interaction(webhook, inter_payload)
    posts_after_first = len(fake_api.posted)
    i2 = _post_interaction(webhook, inter_payload)
    posts_after_dup = len(fake_api.posted)
    assert i1.status_code == 200 and i2.status_code == 200
    assert i1.json() == {"ok": True} and i2.json() == {"ok": True}
    assert posts_after_first == posts_before + 1
    assert posts_after_dup == posts_after_first
    with db.session() as session:
        assert session.get(Task, first_cmd.json()["task_id"]).status == "queued"


# ---------------------------------------------------------------------------
# 6. H1 (no task #106 starvation), H2 (concurrent claim dedup), H3 (root post retry + threading)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_notifier_no_starvation_after_105_completed_links_h1(slack_env):
    """H1: 105 already-notified completed links must never starve newly finished task #106."""
    client = slack_env["client"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    proj = slack_env["project"]
    cp_id = slack_env["checkpoint"]["id"]
    agent_id = slack_env["auto_agent"]["id"]
    db = slack_env["db"]
    cfg = slack_env["config"]

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C01234ABCDE"},
        ).status_code
        == 201
    )

    # Seed 105 already-notified succeeded tasks + 1 newly finished unnotified task #106.
    with db.session(write=True) as session:
        for i in range(106):
            req = persist(
                session,
                WorkRequest(
                    tenant_id=proj["tenant_id"],
                    project_id=proj["id"],
                    workspace_id=ws_id,
                    checkpoint_id=cp_id,
                    requester_id=alice["user"]["id"],
                    actor_id=alice["user"]["id"],
                    target_kind="agent",
                    target_id=agent_id,
                    kind="analysis",
                    title=f"Historical task #{i + 1}",
                    body=f"Goal {i + 1}",
                    status="completed",
                    idempotency_key=f"slack:seed-h1-{i:04d}",
                    payload_sha256=sha256(f"seed-h1-{i}"),
                ),
            )
            task = persist(
                session,
                Task(
                    tenant_id=proj["tenant_id"],
                    project_id=proj["id"],
                    workspace_id=ws_id,
                    request_id=req.id,
                    checkpoint_id=cp_id,
                    requester_id=alice["user"]["id"],
                    agent_id=agent_id,
                    title=f"Task #{i + 1}",
                    goal=f"Goal {i + 1}",
                    operation="analyze",
                    status="succeeded",
                    manifest={"task_id": new_id()},
                    manifest_sha256=sha256(f"manifest-{i}"),
                    result={"summary": f"Summary for task #{i + 1}", "trust": "shared_context"},
                ),
            )
            is_last = i == 105
            persist(
                session,
                SlackThreadLink(
                    tenant_id=proj["tenant_id"],
                    project_id=proj["id"],
                    workspace_id=ws_id,
                    request_id=req.id,
                    task_id=task.id,
                    slack_team_id="T01234ABCDE",
                    slack_channel_id="C01234ABCDE",
                    slack_thread_ts=f"1750000000.{i + 1:06d}",
                    last_notified_status="queued" if is_last else "succeeded",
                ),
            )
        task_106_id = task.id

    api = _FakeSlackApi(cfg)
    notifier = SlackNotifier(db, cfg)
    sent = await notifier.tick_once(client=api)
    assert sent == 1
    assert len(api.posted) == 1
    assert "Task #106" in api.posted[0]["text"]
    assert f"?task={task_106_id}" in api.posted[0]["text"]
    assert api.posted[0]["thread_ts"] == "1750000000.000106"


@pytest.mark.asyncio
async def test_notifier_concurrent_claims_never_double_post_h2(slack_env):
    """H2: Two concurrent SlackNotifier instances must post at most ONCE via transactional claims."""
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    db = slack_env["db"]
    cfg = slack_env["config"]

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C01234ABCDE"},
        ).status_code
        == 201
    )
    _link_user(client, webhook, alice, slack_user_id="U_ALICE", slack_username="alice")

    # Disable webhook auto-post temporarily so the link starts unclaimed (`last_notified_status=None`).
    slack_env["app"].state.slack_api_client = None
    cfg_no_bot = cfg.model_copy(update={"slack_bot_token": ""})
    slack_env["app"].state.settings = cfg_no_bot
    try:
        res = _post_command(
            webhook,
            text_cmd="ask @alice-manual Race test.",
            user_id="U_ALICE",
            trigger_id="trig_h2_race",
        )
        assert res.status_code == 200 and res.json()["ok"] is True
    finally:
        slack_env["app"].state.settings = cfg
        slack_env["app"].state.slack_api_client = slack_env["fake_api"]

    slow_api = _FakeSlackApi(cfg, post_delay_seconds=0.15)
    notifier_a = SlackNotifier(db, cfg)
    notifier_b = SlackNotifier(db, cfg)
    sent_a, sent_b = await asyncio.gather(
        notifier_a.tick_once(client=slow_api),
        notifier_b.tick_once(client=slow_api),
    )
    assert sent_a + sent_b == 1
    assert len(slow_api.posted) == 1


@pytest.mark.asyncio
async def test_initial_post_failure_recovers_and_threads_completion_h3(slack_env):
    """H3: Failed initial chat.postMessage releases claim and retries; completion threads under root ts."""
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    db = slack_env["db"]
    cfg = slack_env["config"]
    fake_api: _FakeSlackApi = slack_env["fake_api"]

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C01234ABCDE"},
        ).status_code
        == 201
    )
    _link_user(client, webhook, alice, slack_user_id="U_ALICE", slack_username="alice")

    # Simulate Slack 500 during the initial background post after `/markov ask @alice-manual`.
    fake_api.fail_next_posts = 1
    res = _post_command(
        webhook,
        text_cmd="ask @alice-manual Recover approval buttons after Slack 500.",
        user_id="U_ALICE",
        trigger_id="trig_h3_recover",
    )
    assert res.status_code == 200 and res.json()["ok"] is True
    task_id = res.json()["task_id"]

    # Initial post failed: link must remain unnotified with retry backoff (`claim_token=None`).
    with db.session() as session:
        link = session.scalar(select(SlackThreadLink).where(SlackThreadLink.task_id == task_id))
        assert link is not None
        assert link.last_notified_status is None
        assert link.slack_thread_ts == ""
        assert link.claim_token is None
        assert link.claim_expires_at is not None and link.claim_expires_at > time.time()
    assert len(fake_api.posted) == 0

    # Immediate tick during 30s cooldown skips the failing link cleanly; once cooldown expires,
    # empty `ts` from Slack is ALSO treated as retryable (status stays None!).
    notifier = SlackNotifier(db, cfg, retry_backoff_seconds=30.0)
    assert await notifier.tick_once(client=fake_api) == 0

    with db.session(write=True) as session:
        link = session.scalar(select(SlackThreadLink).where(SlackThreadLink.task_id == task_id))
        assert link is not None
        link.claim_expires_at = time.time() - 1.0
    fake_api.empty_ts_next_posts = 1
    assert await notifier.tick_once(client=fake_api) == 0
    with db.session() as session:
        link = session.scalar(select(SlackThreadLink).where(SlackThreadLink.task_id == task_id))
        assert link is not None
        assert link.last_notified_status is None
        assert link.slack_thread_ts == ""
        assert link.claim_token is None
        assert link.claim_expires_at is not None and link.claim_expires_at > time.time()

    # Cooldown elapses and Slack returns a valid root `ts`: root post + approval buttons succeed!
    with db.session(write=True) as session:
        link = session.scalar(select(SlackThreadLink).where(SlackThreadLink.task_id == task_id))
        assert link is not None
        link.claim_expires_at = time.time() - 1.0
    assert await notifier.tick_once(client=fake_api) == 1
    assert len(fake_api.posted) == 1
    root_post = fake_api.posted[0]
    root_ts = root_post["ts"]
    assert root_post["thread_ts"] is None
    assert any(b.get("type") == "actions" for b in (root_post["blocks"] or []))

    with db.session() as session:
        link = session.scalar(select(SlackThreadLink).where(SlackThreadLink.task_id == task_id))
        assert link is not None
        assert link.slack_thread_ts == root_ts
        assert link.last_notified_status == "approval_required"

    # Task finishes later -> completion reply MUST thread under captured root_ts!
    with db.session(write=True) as session:
        task = session.get(Task, task_id)
        assert task is not None
        task.status = "succeeded"
        task.result = {"summary": "Recovered and verified.", "trust": "shared_context"}

    assert await notifier.tick_once(client=fake_api) == 1
    assert len(fake_api.posted) == 2
    assert fake_api.posted[1]["thread_ts"] == root_ts
    assert "Recovered and verified." in json.dumps(fake_api.posted[1]["blocks"])


def test_pending_thread_links_query_compiles_for_update_of_table_on_postgresql():
    """Blocking PG fix: outer-joined claim query MUST lock `OF slack_thread_links SKIP LOCKED`."""
    stmt = pending_thread_links_query(1_750_000_000.0, batch_limit=1)
    compiled = str(stmt.compile(dialect=postgresql.dialect()))
    assert "LEFT OUTER JOIN tasks" in compiled
    assert "FOR UPDATE OF slack_thread_links SKIP LOCKED" in compiled


@pytest.mark.asyncio
async def test_notifier_claims_one_by_one_and_backoff_skips_50_failing_links(slack_env):
    """H1 + H2: 50 failing links back off so healthy link #51 delivers on the very first tick,
    and each claim is taken immediately before its own HTTP call (never upfront for the whole batch)."""
    client = slack_env["client"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    proj = slack_env["project"]
    cp_id = slack_env["checkpoint"]["id"]
    agent_id = slack_env["auto_agent"]["id"]
    db = slack_env["db"]
    cfg = slack_env["config"]

    for ch in ("C_FAIL", "C_HEALTHY"):
        assert (
            client.post(
                f"/v1/workspaces/{ws_id}/slack-bindings",
                headers=alice["headers"],
                json={"slack_team_id": "T01234ABCDE", "slack_channel_id": ch},
            ).status_code
            == 201
        )

    with db.session(write=True) as session:
        healthy_link_id = ""
        for i in range(51):
            req = persist(
                session,
                WorkRequest(
                    tenant_id=proj["tenant_id"],
                    project_id=proj["id"],
                    workspace_id=ws_id,
                    checkpoint_id=cp_id,
                    requester_id=alice["user"]["id"],
                    actor_id=alice["user"]["id"],
                    target_kind="agent",
                    target_id=agent_id,
                    kind="analysis",
                    title=f"Backoff task #{i + 1}",
                    body=f"Goal {i + 1}",
                    status="completed",
                    idempotency_key=f"slack:backoff-{i:04d}",
                    payload_sha256=sha256(f"backoff-{i}"),
                ),
            )
            task = persist(
                session,
                Task(
                    tenant_id=proj["tenant_id"],
                    project_id=proj["id"],
                    workspace_id=ws_id,
                    request_id=req.id,
                    checkpoint_id=cp_id,
                    requester_id=alice["user"]["id"],
                    agent_id=agent_id,
                    title=f"Backoff Task #{i + 1}",
                    goal=f"Goal {i + 1}",
                    operation="analyze",
                    status="succeeded",
                    manifest={"task_id": new_id()},
                    manifest_sha256=sha256(f"bmanifest-{i}"),
                    result={"summary": f"Result #{i + 1}", "trust": "shared_context"},
                ),
            )
            is_healthy = i == 50
            link = persist(
                session,
                SlackThreadLink(
                    tenant_id=proj["tenant_id"],
                    project_id=proj["id"],
                    workspace_id=ws_id,
                    request_id=req.id,
                    task_id=task.id,
                    slack_team_id="T01234ABCDE",
                    slack_channel_id="C_HEALTHY" if is_healthy else "C_FAIL",
                    slack_thread_ts=f"1750000100.{i + 1:06d}",
                    last_notified_status="queued",
                ),
            )
            if is_healthy:
                healthy_link_id = link.id

    observed_active_claims: list[int] = []

    def _check_single_claim(_channel: str, _thread_ts: str | None) -> None:
        with db.session() as session:
            active = len(
                list(
                    session.scalars(
                        select(SlackThreadLink).where(SlackThreadLink.claim_token.is_not(None))
                    )
                )
            )
            observed_active_claims.append(active)

    api = _FakeSlackApi(cfg, fail_channels={"C_FAIL"}, on_post_start=_check_single_claim)
    notifier = SlackNotifier(db, cfg, retry_backoff_seconds=30.0)
    sent = await notifier.tick_once(client=api)

    # Healthy link #51 delivered on the VERY FIRST tick despite 50 failing links ahead of it!
    assert sent == 1
    assert len(api.posted) == 1
    assert api.posted[0]["channel"] == "C_HEALTHY"
    assert "Backoff Task #51" in api.posted[0]["text"]
    # H2: At most ONE link held an active claim_token during every single HTTP call!
    assert observed_active_claims and all(c == 1 for c in observed_active_claims)
    with db.session() as session:
        healthy_row = session.get(SlackThreadLink, healthy_link_id)
        assert healthy_row is not None and healthy_row.last_notified_status == "succeeded"
        failing_rows = list(
            session.scalars(
                select(SlackThreadLink).where(SlackThreadLink.slack_channel_id == "C_FAIL")
            )
        )
        assert len(failing_rows) == 50
        assert all(
            r.claim_token is None
            and r.claim_expires_at is not None
            and r.claim_expires_at > time.time()
            for r in failing_rows
        )


@pytest.mark.asyncio
async def test_decline_failure_does_not_premark_cancelled_and_retries_cleanly(slack_env):
    """Declining an approval must NOT pre-mark `last_notified_status='cancelled'` before Slack accepts the post."""
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    db = slack_env["db"]
    cfg = slack_env["config"]
    fake_api: _FakeSlackApi = slack_env["fake_api"]

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C01234ABCDE"},
        ).status_code
        == 201
    )
    _link_user(client, webhook, alice, slack_user_id="U_ALICE", slack_username="alice")

    ask_res = _post_command(
        webhook,
        text_cmd="ask @alice-manual Decline retry test.",
        user_id="U_ALICE",
        trigger_id="trig_decline_retry",
    )
    assert ask_res.status_code == 200 and ask_res.json()["ok"] is True
    task_id = ask_res.json()["task_id"]
    root_post = fake_api.posted[-1]
    root_ts = root_post["ts"]
    action_block = next(b for b in root_post["blocks"] if b["type"] == "actions")
    decline_btn = next(e for e in action_block["elements"] if e["action_id"] == "markov_decline")

    # Fail the outbound Slack post when Alice clicks Decline!
    fake_api.fail_next_posts = 1
    decline_res = _post_interaction(
        webhook,
        {
            "type": "block_actions",
            "team": {"id": "T01234ABCDE"},
            "user": {"id": "U_ALICE"},
            "channel": {"id": "C01234ABCDE"},
            "container": {"thread_ts": root_ts},
            "actions": [
                {
                    "action_id": "markov_decline",
                    "action_ts": "1750000900.000100",
                    "value": decline_btn["value"],
                }
            ],
        },
    )
    assert decline_res.status_code == 200
    with db.session() as session:
        assert session.get(Task, task_id).status == "cancelled"
        link = session.scalar(select(SlackThreadLink).where(SlackThreadLink.task_id == task_id))
        assert link is not None
        # MUST NOT have pre-marked 'cancelled' since chat.postMessage failed!
        assert link.last_notified_status == "approval_required"
        assert link.claim_token is None
        assert link.claim_expires_at is not None and link.claim_expires_at > time.time()
    # Expire backoff and verify SlackNotifier delivers the cancelled reply cleanly.
    with db.session(write=True) as session:
        link = session.scalar(select(SlackThreadLink).where(SlackThreadLink.task_id == task_id))
        assert link is not None
        link.claim_expires_at = time.time() - 1.0

    notifier = SlackNotifier(db, cfg)
    assert await notifier.tick_once(client=fake_api) == 1
    assert fake_api.posted[-1]["thread_ts"] == root_ts
    assert "cancelled" in fake_api.posted[-1]["text"].lower()
    with db.session() as session:
        link = session.scalar(select(SlackThreadLink).where(SlackThreadLink.task_id == task_id))
        assert link is not None and link.last_notified_status == "cancelled"


def test_slash_command_response_url_fast_ack_and_ssrf_guard(slack_env):
    """H4: Official https://hooks.slack.com/ response_url uses immediate async ack; untrusted hosts rejected."""
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    db = slack_env["db"]
    fake_api: _FakeSlackApi = slack_env["fake_api"]

    assert is_valid_slack_response_url("https://hooks.slack.com/commands/T01234/1/secret") is True
    assert is_valid_slack_response_url("http://hooks.slack.com/commands/T01234/1/secret") is False
    assert is_valid_slack_response_url("https://evil.example.org/commands/1") is False
    assert is_valid_slack_response_url("https://user:pass@hooks.slack.com/commands/1") is False

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C01234ABCDE"},
        ).status_code
        == 201
    )
    _link_user(client, webhook, alice, slack_user_id="U_ALICE", slack_username="alice")

    # Valid Slack response_url returns immediate ephemeral ack and runs ask + root post in background.
    fast_res = _post_command(
        webhook,
        text_cmd="ask @alice-manual Async response_url question.",
        user_id="U_ALICE",
        trigger_id="trig_fast_resp_url",
        response_url="https://hooks.slack.com/commands/T01234/1/validtoken",
    )
    assert fast_res.status_code == 200
    assert fast_res.json() == {
        "response_type": "ephemeral",
        "text": "Accepted — working on it…",
    }
    assert len(fake_api.posted) == 1
    assert any(b.get("type") == "actions" for b in (fake_api.posted[0]["blocks"] or []))
    with db.session() as session:
        assert len(list(session.scalars(select(Task)))) == 1

    # Unlinked user with response_url receives ephemeral error via response_url!
    err_res = _post_command(
        webhook,
        text_cmd="ask @alice-manual Should report unlinked via response_url.",
        user_id="U_UNLINKED_FAST",
        trigger_id="trig_fast_unlinked",
        response_url="https://hooks.slack.com/commands/T01234/2/validtoken",
    )
    assert err_res.status_code == 200
    assert err_res.json()["text"] == "Accepted — working on it…"
    assert len(fake_api.response_url_posts) == 1
    assert (
        "Link your Slack account in Markov first with /markov link <code>."
        in fake_api.response_url_posts[0]["text"]
    )


# ---------------------------------------------------------------------------
# 7. Socket Mode concurrent envelope dispatch (H4), duplicate interaction guard (M2),
#    and RFC 6455 fragmented/126-len/clean-close/cancellable WebSocket (M3)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_socket_mode_envelope_dispatch_and_duplicate_interaction_guard(slack_env):
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    db = slack_env["db"]
    cfg = slack_env["config"]

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C01234ABCDE"},
        ).status_code
        == 201
    )
    _link_user(client, webhook, alice, slack_user_id="U_ALICE", slack_username="alice")

    fake_api = _FakeSlackApi(cfg)
    socket_client = SlackSocketClient(db, cfg, api_client=fake_api)
    acks: list[dict[str, Any]] = []

    async def send_ack(ack_payload: dict[str, Any]) -> None:
        acks.append(ack_payload)

    assert (await socket_client.handle_envelope({"type": "hello"}, send_ack=send_ack))[
        "type"
    ] == "hello"
    assert (await socket_client.handle_envelope({"type": "disconnect"}, send_ack=send_ack))[
        "type"
    ] == "disconnect"

    cmd_res = await socket_client.handle_envelope(
        {
            "type": "slash_commands",
            "envelope_id": "env_cmd_1",
            "payload": {
                "team_id": "T01234ABCDE",
                "channel_id": "C01234ABCDE",
                "user_id": "U_ALICE",
                "user_name": "alice",
                "text": "ask @alice-manual Socket mode question.",
                "trigger_id": "trig_sock_1",
            },
        },
        send_ack=send_ack,
    )
    assert {"envelope_id": "env_cmd_1"} in acks
    assert cmd_res["ok"] is True
    assert len(fake_api.posted) == 1
    root_ts = fake_api.posted[0]["ts"]
    task_id = cmd_res["task_id"]

    with db.session() as session:
        link = session.scalar(select(SlackThreadLink).where(SlackThreadLink.task_id == task_id))
        assert link is not None
        assert link.slack_thread_ts == root_ts
        assert link.last_notified_status == "approval_required"

    # Plain @mention over Socket Mode records discussion ONLY (0 new tasks).
    ev_res = await socket_client.handle_envelope(
        {
            "type": "events_api",
            "envelope_id": "env_ev_1",
            "payload": {
                "type": "event_callback",
                "team_id": "T01234ABCDE",
                "event_id": "Ev_SOCK_MENTION",
                "event": {
                    "type": "app_mention",
                    "user": "U_ALICE",
                    "channel": "C01234ABCDE",
                    "text": "<@U_MARKOV_BOT> plain mention over socket mode",
                    "ts": "1750000300.000100",
                },
            },
        },
        send_ack=send_ack,
    )
    assert {"envelope_id": "env_ev_1"} in acks
    assert ev_res["ok"] is True and ev_res.get("message_id")
    with db.session() as session:
        assert len(list(session.scalars(select(Task)))) == 1

    # Approve via Socket Mode, then replay same interaction -> M2: ZERO duplicate post_message!
    action_block = next(b for b in cmd_res["blocks"] if b["type"] == "actions")
    approve_btn = next(e for e in action_block["elements"] if e["action_id"] == "markov_approve")
    inter_env = {
        "type": "interactive",
        "envelope_id": "env_inter_1",
        "payload": {
            "type": "block_actions",
            "team": {"id": "T01234ABCDE"},
            "user": {"id": "U_ALICE"},
            "channel": {"id": "C01234ABCDE"},
            "container": {"thread_ts": root_ts},
            "actions": [
                {
                    "action_id": "markov_approve",
                    "action_ts": "1750000400.000100",
                    "value": approve_btn["value"],
                }
            ],
        },
    }
    inter_res = await socket_client.handle_envelope(inter_env, send_ack=send_ack)
    assert inter_res["ok"] is True and inter_res["status"] == "queued"
    posts_after_approve = len(fake_api.posted)

    dup_inter_res = await socket_client.handle_envelope(
        {**inter_env, "envelope_id": "env_inter_dup"}, send_ack=send_ack
    )
    assert dup_inter_res["duplicate"] is True
    assert len(fake_api.posted) == posts_after_approve

    # Task completion -> SlackNotifier posts threaded summary once, never dumps raw artifact,
    # and stops posting once channel is unbound.
    with db.session(write=True) as session:
        task = session.get(Task, task_id)
        assert task is not None
        task.status = "succeeded"
        task.result = {
            "summary": "Lease fencing verified across retry boundaries.",
            "trust": "shared_context",
            "citations": ["lease.md"],
            "unknowns": [],
        }
    notifier = SlackNotifier(db, cfg)
    assert await notifier.tick_once(client=fake_api) == 1
    assert await notifier.tick_once(client=fake_api) == 0
    completion_post = fake_api.posted[-1]
    assert completion_post["thread_ts"] == root_ts
    assert (
        f"https://markov.example.org/explorations/{ws_id}?task={task_id}" in completion_post["text"]
    )
    assert "SECRET_ARTIFACT_CONTENT_NEVER_DUMP_TO_SLACK" not in json.dumps(completion_post)

    with db.session(write=True) as session:
        task = session.get(Task, task_id)
        assert task is not None
        task.status = "failed"
        task.error = "Should not post after unbind"
        for b in session.scalars(select(SlackChannelBinding)):
            session.delete(b)
    assert await notifier.tick_once(client=fake_api) == 0


@pytest.mark.asyncio
async def test_socket_mode_concurrent_envelope_ack_does_not_block_on_slow_http_h4(slack_env):
    """H4: A slow outbound Slack HTTP call in envelope #1 must NOT block acking envelope #2."""
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    db = slack_env["db"]
    cfg = slack_env["config"]

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C01234ABCDE"},
        ).status_code
        == 201
    )
    _link_user(client, webhook, alice, slack_user_id="U_ALICE", slack_username="alice")

    ack_times: dict[str, float] = {}

    async def server_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_req = await reader.readuntil(b"\r\n\r\n")
            key = next(
                line.split(":", 1)[1].strip()
                for line in raw_req.decode("latin-1").split("\r\n")
                if line.lower().startswith("sec-websocket-key:")
            )
            accept = base64.b64encode(
                hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            writer.write(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )
            await writer.drain()

            env1 = {
                "type": "slash_commands",
                "envelope_id": "env_slow_1",
                "payload": {
                    "team_id": "T01234ABCDE",
                    "channel_id": "C01234ABCDE",
                    "user_id": "U_ALICE",
                    "user_name": "alice",
                    "text": "ask @alice-auto Slow outbound call.",
                    "trigger_id": "trig_slow_1",
                },
            }
            env2 = {
                "type": "events_api",
                "envelope_id": "env_fast_2",
                "payload": {
                    "type": "event_callback",
                    "team_id": "T01234ABCDE",
                    "event_id": "Ev_FAST_2",
                    "event": {
                        "type": "message",
                        "user": "U_ALICE",
                        "channel": "C01234ABCDE",
                        "text": "Fast second envelope",
                        "ts": "1750000888.000100",
                    },
                },
            }
            started = time.monotonic()
            writer.write(_encode_ws_frame(0x1, json.dumps(env1).encode(), masked=False))
            writer.write(_encode_ws_frame(0x1, json.dumps(env2).encode(), masked=False))
            await writer.drain()

            # Read both acks and verify envelope #2 is acked BEFORE env1's 0.6s HTTP delay completes!
            for _ in range(2):
                head = await reader.readexactly(2)
                length = head[1] & 0x7F
                if length == 126:
                    length = struct.unpack("!H", await reader.readexactly(2))[0]
                mask = await reader.readexactly(4)
                payload = await reader.readexactly(length)
                unmasked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
                ack = json.loads(unmasked.decode("utf-8"))
                ack_times[ack["envelope_id"]] = time.monotonic() - started

            writer.write(_encode_ws_frame(0x1, b'{"type":"disconnect"}', masked=False))
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(server_handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    slow_api = _FakeSlackApi(cfg, post_delay_seconds=0.6, socket_url=f"ws://127.0.0.1:{port}/link")
    socket_client = SlackSocketClient(db, cfg, api_client=slow_api)
    async with server:
        await socket_client.run_once()

    assert set(ack_times) == {"env_slow_1", "env_fast_2"}
    assert ack_times["env_fast_2"] < 0.35
    assert len(slow_api.posted) == 1


@pytest.mark.asyncio
async def test_socket_mode_bounded_concurrency_acquires_slot_before_ack(slack_env):
    """H4: Socket Mode acquires a semaphore slot BEFORE acking so at most max_concurrency
    envelopes are ever acked and in-flight simultaneously."""
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    db = slack_env["db"]
    cfg = slack_env["config"]

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C01234ABCDE"},
        ).status_code
        == 201
    )
    _link_user(client, webhook, alice, slack_user_id="U_ALICE", slack_username="alice")

    ack_times: dict[str, float] = {}

    async def server_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_req = await reader.readuntil(b"\r\n\r\n")
            key = next(
                line.split(":", 1)[1].strip()
                for line in raw_req.decode("latin-1").split("\r\n")
                if line.lower().startswith("sec-websocket-key:")
            )
            accept = base64.b64encode(
                hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            writer.write(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )
            await writer.drain()

            started = time.monotonic()
            for idx in (1, 2, 3):
                env = {
                    "type": "slash_commands",
                    "envelope_id": f"env_cap_{idx}",
                    "payload": {
                        "team_id": "T01234ABCDE",
                        "channel_id": "C01234ABCDE",
                        "user_id": "U_ALICE",
                        "user_name": "alice",
                        "text": f"ask @alice-auto Bounded slot {idx}.",
                        "trigger_id": f"trig_cap_{idx}",
                    },
                }
                writer.write(_encode_ws_frame(0x1, json.dumps(env).encode(), masked=False))
            await writer.drain()

            for _ in range(3):
                head = await reader.readexactly(2)
                length = head[1] & 0x7F
                if length == 126:
                    length = struct.unpack("!H", await reader.readexactly(2))[0]
                mask = await reader.readexactly(4)
                payload = await reader.readexactly(length)
                unmasked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
                ack = json.loads(unmasked.decode("utf-8"))
                ack_times[ack["envelope_id"]] = time.monotonic() - started

            writer.write(_encode_ws_frame(0x1, b'{"type":"disconnect"}', masked=False))
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(server_handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    slow_api = _FakeSlackApi(cfg, post_delay_seconds=0.35, socket_url=f"ws://127.0.0.1:{port}/link")
    socket_client = SlackSocketClient(db, cfg, api_client=slow_api, max_concurrency=2)
    async with server:
        await socket_client.run_once()

    assert set(ack_times) == {"env_cap_1", "env_cap_2", "env_cap_3"}
    # Envelopes #1 and #2 ack immediately; #3 waits until one of the 2 permits releases (>= 0.25s)!
    assert ack_times["env_cap_1"] < 0.2
    assert ack_times["env_cap_2"] < 0.2
    assert ack_times["env_cap_3"] >= 0.25
    assert len(slow_api.posted) == 3


@pytest.mark.asyncio
async def test_stdlib_rfc6455_websocket_fragmented_126len_single_close_and_stop_m3():
    """M3: Fragmented frames, 126-length (>125 bytes), exactly ONE Close reply, and cancellable stop()."""
    received_texts: list[str] = []
    close_frames_from_client = 0
    long_server_msg = json.dumps({"type": "hello", "padding": "x" * 260})
    long_client_ack = {"envelope_id": "env_" + "y" * 220}

    async def server_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal close_frames_from_client
        try:
            raw_req = await reader.readuntil(b"\r\n\r\n")
            key = next(
                line.split(":", 1)[1].strip()
                for line in raw_req.decode("latin-1").split("\r\n")
                if line.lower().startswith("sec-websocket-key:")
            )
            accept = base64.b64encode(
                hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            writer.write(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )
            await writer.drain()

            # 1. Ping + fragmented text frame across 3 fragments.
            writer.write(_encode_ws_frame(0x9, b"hb", masked=False))
            writer.write(_encode_ws_frame(0x1, b'{"frag":', masked=False, fin=False))
            writer.write(_encode_ws_frame(0x0, b'"ok",', masked=False, fin=False))
            writer.write(_encode_ws_frame(0x0, b'"n":3}', masked=False, fin=True))
            # 2. >125-byte extended 16-bit (126) text frame.
            writer.write(_encode_ws_frame(0x1, long_server_msg.encode(), masked=False))
            await writer.drain()

            # Read client pong + >125-byte masked client ack, then initiate server Close.
            while len(received_texts) < 1:
                head = await reader.readexactly(2)
                opcode = head[0] & 0x0F
                assert bool(head[1] & 0x80) is True
                length = head[1] & 0x7F
                if length == 126:
                    length = struct.unpack("!H", await reader.readexactly(2))[0]
                mask = await reader.readexactly(4)
                payload = await reader.readexactly(length)
                unmasked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
                if opcode == 0x1:
                    received_texts.append(unmasked.decode("utf-8"))

            writer.write(_encode_ws_frame(0x8, b"", masked=False))
            await writer.drain()

            # Drain until EOF and verify client sent EXACTLY ONE Close frame (no duplicate Close!).
            while True:
                try:
                    head = await reader.readexactly(2)
                except asyncio.IncompleteReadError:
                    break
                opcode = head[0] & 0x0F
                length = head[1] & 0x7F
                masked = bool(head[1] & 0x80)
                if length == 126:
                    length = struct.unpack("!H", await reader.readexactly(2))[0]
                if masked:
                    await reader.readexactly(4)
                if length:
                    await reader.readexactly(length)
                if opcode == 0x8:
                    close_frames_from_client += 1
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(server_handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        ws = await _AsyncWebSocket.connect(f"ws://127.0.0.1:{port}/link")
        try:
            assert await ws.recv_text() == '{"frag":"ok","n":3}'
            assert await ws.recv_text() == long_server_msg
            await ws.send_json(long_client_ack)
            assert await ws.recv_text() is None
        finally:
            await ws.close()

    assert received_texts == [json.dumps(long_client_ack, separators=(",", ":"))]
    assert close_frames_from_client == 1

    # Also verify stop_event immediately interrupts an idle recv_text().
    async def idle_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_req = await reader.readuntil(b"\r\n\r\n")
            key = next(
                line.split(":", 1)[1].strip()
                for line in raw_req.decode("latin-1").split("\r\n")
                if line.lower().startswith("sec-websocket-key:")
            )
            accept = base64.b64encode(
                hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            writer.write(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )
            await writer.drain()
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    import contextlib

    server2 = await asyncio.start_server(idle_server, "127.0.0.1", 0)
    port2 = server2.sockets[0].getsockname()[1]
    async with server2:
        ws2 = await _AsyncWebSocket.connect(f"ws://127.0.0.1:{port2}/idle")
        stop = asyncio.Event()
        try:
            t0 = time.monotonic()
            asyncio.get_running_loop().call_later(0.05, stop.set)
            assert await ws2.recv_text(stop_event=stop) is None
            assert time.monotonic() - t0 < 0.5
        finally:
            await ws2.close()


# ---------------------------------------------------------------------------
# 8. Restricted audience & cross-channel approval isolation
# ---------------------------------------------------------------------------


def test_restricted_audience_and_cross_channel_approval_isolation(slack_env):
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    bob = slack_env["bob"]
    project_id = slack_env["project"]["id"]
    ws_id = slack_env["workspace"]["id"]

    restricted_ws = client.post(
        f"/v1/projects/{project_id}/workspaces",
        headers=alice["headers"],
        json={
            "title": "Restricted study",
            "goal": "Alice only.",
            "visibility": "restricted",
            "member_ids": [],
        },
    ).json()
    r_draft = client.post(
        f"/v1/workspaces/{restricted_ws['id']}/checkpoint-drafts",
        headers=alice["headers"],
        json={"title": "R1", "summary": "Restricted summary", "files": []},
    ).json()["draft"]
    client.post(
        f"/v1/checkpoint-drafts/{r_draft['id']}/publish",
        headers=alice["headers"],
        json={"manifest_sha256": r_draft["manifest_sha256"]},
    )

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C_PUBLIC"},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/v1/workspaces/{restricted_ws['id']}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C_RESTRICTED"},
        ).status_code
        == 201
    )
    _link_user(client, webhook, alice, slack_user_id="U_ALICE", slack_username="alice")
    _link_user(client, webhook, bob, slack_user_id="U_BOB", slack_username="bob")

    bob_status = _post_command(
        webhook,
        text_cmd="status",
        channel_id="C_RESTRICTED",
        user_id="U_BOB",
        trigger_id="trig_bob_restr_status",
    )
    assert bob_status.json()["ok"] is False
    assert bob_status.json()["error"] == "NOT_FOUND"
    assert "Restricted study" not in bob_status.text

    bob_ask = _post_command(
        webhook,
        text_cmd="ask @alice-auto Leak restricted checkpoint?",
        channel_id="C_RESTRICTED",
        user_id="U_BOB",
        trigger_id="trig_bob_restr_ask",
    )
    assert bob_ask.json()["ok"] is False
    assert bob_ask.json()["error"] == "NOT_FOUND"

    alice_ask = _post_command(
        webhook,
        text_cmd="ask @alice-manual Check restricted data.",
        channel_id="C_RESTRICTED",
        user_id="U_ALICE",
        trigger_id="trig_alice_restr_ask",
    )
    assert alice_ask.json()["ok"] is True
    assert "blocks" not in alice_ask.json()
    fake_api: _FakeSlackApi = slack_env["fake_api"]
    action_block = next(b for b in fake_api.posted[-1]["blocks"] if b["type"] == "actions")
    approve_btn = next(e for e in action_block["elements"] if e["action_id"] == "markov_approve")

    unlinked_payload = {
        "type": "block_actions",
        "team": {"id": "T01234ABCDE"},
        "user": {"id": "U_STRANGER"},
        "channel": {"id": "C_RESTRICTED"},
        "actions": [
            {
                "action_id": "markov_approve",
                "action_ts": "1750000500.000100",
                "value": approve_btn["value"],
            }
        ],
    }
    with slack_env["db"].session(write=True) as session:
        with pytest.raises(Problem) as exc:
            handle_slack_interaction(session, slack_env["config"], unlinked_payload)
        assert exc.value.status == 403
        assert exc.value.code == "SLACK_USER_UNLINKED"
        session.rollback()
    unlinked_click = _post_interaction(webhook, unlinked_payload)
    assert unlinked_click.status_code == 200
    assert (
        "Link your Slack account in Markov first with /markov link <code>."
        in fake_api.ephemerals[-1]["text"]
    )

    cross_payload = {
        "type": "block_actions",
        "team": {"id": "T01234ABCDE"},
        "user": {"id": "U_ALICE"},
        "channel": {"id": "C_PUBLIC"},
        "actions": [
            {
                "action_id": "markov_approve",
                "action_ts": "1750000501.000100",
                "value": approve_btn["value"],
            }
        ],
    }
    with slack_env["db"].session(write=True) as session:
        with pytest.raises(Problem) as exc:
            handle_slack_interaction(session, slack_env["config"], cross_payload)
        assert exc.value.status == 404
        session.rollback()
    cross_channel = _post_interaction(webhook, cross_payload)
    assert cross_channel.status_code == 200
    with slack_env["db"].session() as session:
        assert session.get(Task, alice_ask.json()["task_id"]).status == "approval_required"


# ---------------------------------------------------------------------------
# 9. Credential isolation, M6 readiness, L2 YAML quoting & L3 OpenAPI media types
# ---------------------------------------------------------------------------


def test_credential_isolation_readiness_yaml_quoting_and_openapi(slack_env, tmp_path, monkeypatch):
    client = slack_env["client"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    cfg = slack_env["config"]

    secrets_list = [SIGNING_SECRET, SYNTHETIC_BOT_TOKEN, SYNTHETIC_APP_TOKEN]
    assert all(secret not in repr(cfg) for secret in secrets_list)

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C01234ABCDE"},
        ).status_code
        == 201
    )

    surfaces = [
        client.get("/v1/config").text,
        client.get("/v1/slack/status", headers=alice["headers"]).text,
        client.get("/v1/slack/manifest?mode=socket", headers=alice["headers"]).text,
        client.get("/v1/slack/manifest?mode=http&format=yaml", headers=alice["headers"]).text,
        client.get(f"/v1/workspaces/{ws_id}", headers=alice["headers"]).text,
        client.get(f"/v1/workspaces/{ws_id}/export", headers=alice["headers"]).text,
    ]
    for body in surfaces:
        for secret in secrets_list:
            assert secret not in body

    # L2: Numeric-like app_name ("2026") is always quoted as a YAML string scalar!
    yaml_2026 = build_slack_manifest_yaml(app_name="2026", mode="socket")
    assert 'name: "2026"' in yaml_2026
    assert 'display_name: "2026"' in yaml_2026
    try:
        import yaml  # type: ignore[import-untyped]

        parsed = yaml.safe_load(yaml_2026)
        assert parsed["display_information"]["name"] == "2026"
        assert isinstance(parsed["display_information"]["name"], str)
        assert parsed["features"]["bot_user"]["display_name"] == "2026"
        assert isinstance(parsed["features"]["bot_user"]["display_name"], str)
        assert parsed["settings"]["socket_mode_enabled"] is True
    except ImportError:
        pass

    # L3: OpenAPI schema declares explicit Slack request/response media types.
    schema = slack_env["app"].openapi()
    assert (
        "application/x-www-form-urlencoded"
        in schema["paths"]["/v1/slack/commands"]["post"]["requestBody"]["content"]
    )
    assert (
        "application/json" in schema["paths"]["/v1/slack/events"]["post"]["requestBody"]["content"]
    )
    assert (
        "application/x-www-form-urlencoded"
        in schema["paths"]["/v1/slack/interactions"]["post"]["requestBody"]["content"]
    )
    manifest_content = schema["paths"]["/v1/slack/manifest"]["get"]["responses"]["200"]["content"]
    assert "application/json" in manifest_content
    assert "application/yaml" in manifest_content

    # M6: Partial config reports exact readiness & missing env vars, and `markov slack socket`
    # fails fast when bot token is missing!
    partial_cfg = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'partial.db'}",
        data_dir=tmp_path,
        model_provider="mock",
        embedded_worker=False,
        slack_app_token=SYNTHETIC_APP_TOKEN,
        slack_bot_token="",
        slack_socket_mode=True,
    )
    partial_db = Database(partial_cfg.database_url)
    try:
        with TestClient(
            create_app(partial_cfg, partial_db), headers={"X-Markov-Client": "web"}
        ) as p_client:
            user = register(p_client, "dave")
            st = p_client.get("/v1/slack/status", headers=user["headers"]).json()
            assert st["configured"] is False
            assert st["socket_ready"] is False
            assert st["http_ready"] is False
            assert st["missing"] == ["MARKOV_SLACK_BOT_TOKEN"]
    finally:
        partial_db.close()

    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("MARKOV_SLACK_APP_TOKEN", SYNTHETIC_APP_TOKEN)
    monkeypatch.delenv("MARKOV_SLACK_BOT_TOKEN", raising=False)
    get_settings.cache_clear()
    runner = CliRunner()
    try:
        sock_err = runner.invoke(cli_app, ["slack", "socket"])
        assert sock_err.exit_code != 0
        assert "MARKOV_SLACK_BOT_TOKEN" in (sock_err.output or str(sock_err.exception))
        assert SYNTHETIC_APP_TOKEN not in (sock_err.output or str(sock_err.exception))

        sock_out = runner.invoke(cli_app, ["slack", "manifest", "--mode", "socket"])
        assert sock_out.exit_code == 0, sock_out.output
        assert "socket_mode_enabled: true" in sock_out.output
        http_out = runner.invoke(
            cli_app,
            ["slack", "manifest", "--mode", "http", "--app-url", "https://hub.example.org"],
        )
        assert http_out.exit_code == 0, http_out.output
        assert "https://hub.example.org/v1/slack/commands" in http_out.output
        for secret in secrets_list:
            assert secret not in sock_out.output
            assert secret not in http_out.output
    finally:
        get_settings.cache_clear()

    redacted = redact_secrets(f"bot={SYNTHETIC_BOT_TOKEN} app={SYNTHETIC_APP_TOKEN}")
    assert SYNTHETIC_BOT_TOKEN not in redacted
    assert SYNTHETIC_APP_TOKEN not in redacted


# ---------------------------------------------------------------------------
# 10. Migration 0022 upgrade & downgrade test (including M5 ProjectScoped & H2 claim columns)
# ---------------------------------------------------------------------------


def test_migration_0022_upgrade_and_downgrade(tmp_path):
    slack_tables = {
        "slack_link_codes",
        "slack_identities",
        "slack_channel_bindings",
        "slack_deliveries",
        "slack_thread_links",
    }
    db = Database(f"sqlite:///{tmp_path / 'mig22.db'}")
    try:
        cfg = migration_config()
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0021")
        tables_21 = set(inspect(db.engine).get_table_names())
        assert slack_tables.isdisjoint(tables_21)

        with db.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (id, created_at, email, handle, name, password_hash, active) "
                    "VALUES ('u1', 1.0, 'u1@example.org', 'u1', 'User One', 'hash', 1)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO teams (id, created_at, name, owner_id) "
                    "VALUES ('t1', 1.0, 'Team', 'u1')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO projects (id, created_at, tenant_id, name, description, repository, owner_id, color) "
                    "VALUES ('p1', 1.0, 't1', 'Proj', '', '', 'u1', 'sage')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO workspaces (id, created_at, tenant_id, project_id, title, goal, owner_id, "
                    "status, visibility, member_ids, tags, version, checkpoint_seq, updated_at) "
                    "VALUES ('w1', 1.0, 't1', 'p1', 'WS', 'Goal', 'u1', 'exploring', 'project', '[]', '[]', 1, 0, 1.0)"
                )
            )

        upgrade_database(db.engine)
        tables_22 = set(inspect(db.engine).get_table_names())
        assert slack_tables.issubset(tables_22)
        thread_cols = {c["name"]: c for c in inspect(db.engine).get_columns("slack_thread_links")}
        assert {"tenant_id", "project_id", "claim_token", "claim_expires_at"}.issubset(thread_cols)
        assert thread_cols["last_notified_status"]["nullable"] is True

        with db.engine.begin() as conn:
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
            conn.execute(
                text(
                    "INSERT INTO slack_link_codes (id, created_at, user_id, code_hash, expires_at) "
                    "VALUES ('lc1', 1.0, 'u1', :h, 9999999999.0)"
                ),
                {"h": "a" * 64},
            )
            conn.execute(
                text(
                    "INSERT INTO slack_identities (id, created_at, user_id, slack_team_id, slack_user_id, slack_username) "
                    "VALUES ('si1', 1.0, 'u1', 'T123', 'U123', 'u1')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO slack_channel_bindings "
                    "(id, created_at, tenant_id, project_id, workspace_id, slack_team_id, slack_channel_id, channel_name, rich_previews, created_by) "
                    "VALUES ('sb1', 1.0, 't1', 'p1', 'w1', 'T123', 'C123', 'general', 0, 'u1')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO slack_deliveries (id, created_at, dedup_key, kind, status, response_summary) "
                    "VALUES ('sd1', 1.0, 'event:T123:Ev1', 'event', 'processed', 'ok')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO slack_thread_links "
                    "(id, created_at, tenant_id, project_id, workspace_id, slack_team_id, slack_channel_id, slack_thread_ts, last_notified_status, claim_token, claim_expires_at) "
                    "VALUES ('st1', 1.0, 't1', 'p1', 'w1', 'T123', 'C123', '', NULL, NULL, NULL)"
                )
            )
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []

        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.downgrade(cfg, "0021")
        assert slack_tables.isdisjoint(set(inspect(db.engine).get_table_names()))
        with db.engine.connect() as conn:
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []

        upgrade_database(db.engine)
        assert slack_tables.issubset(set(inspect(db.engine).get_table_names()))
        with db.engine.connect() as conn:
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
    finally:
        db.close()
