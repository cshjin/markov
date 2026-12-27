"""Comprehensive tests for Issue #91: Slack app v1 integration."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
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
from typer.testing import CliRunner

from markov.cli import app as cli_app
from markov.config import Settings
from markov.db import Database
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
)
from markov.security import sha256
from markov.slack import (
    WS_GUID,
    SlackApiClient,
    SlackNotifier,
    SlackSocketClient,
    _AsyncWebSocket,
    _encode_ws_frame,
    normalize_link_code,
    verify_slack_signature,
)
from markov.snapshots import redact_secrets

SIGNING_SECRET = "test-slack-signing-secret-v1"
SYNTHETIC_BOT_TOKEN = "xoxb-synthetic-test-000000000001"
SYNTHETIC_APP_TOKEN = "xapp-1-A0000000000-0000000000000-0123456789abcdef0123456789abcdef"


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
def slack_env(tmp_path):
    """Isolated app + DB with Slack signing secret configured and separate unauth webhook client."""
    cfg = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'slack.db'}",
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
    db = Database(cfg.database_url)
    app = create_app(cfg, db)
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
            "config": cfg,
            "db": db,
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
    db.close()


def _post_command(
    webhook: TestClient,
    *,
    text_cmd: str,
    team_id: str = "T01234ABCDE",
    channel_id: str = "C01234ABCDE",
    user_id: str = "U_ALICE",
    user_name: str = "alice",
    trigger_id: str | None = None,
    secret: str = SIGNING_SECRET,
    timestamp: int | None = None,
):
    body = urlencode(
        {
            "team_id": team_id,
            "channel_id": channel_id,
            "user_id": user_id,
            "user_name": user_name,
            "command": "/markov",
            "text": text_cmd,
            "trigger_id": trigger_id or f"trig_{secrets.token_hex(8)}",
        }
    ).encode("utf-8")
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

    # Missing secret -> 503 SLACK_NOT_CONFIGURED.
    with pytest.raises(Problem) as exc:
        verify_slack_signature(
            "", headers["X-Slack-Request-Timestamp"], headers["X-Slack-Signature"], body, now=now
        )
    assert exc.value.status == 503
    assert exc.value.code == "SLACK_NOT_CONFIGURED"

    # Missing headers -> 401.
    with pytest.raises(Problem) as exc:
        verify_slack_signature(SIGNING_SECRET, None, None, body, now=now)
    assert exc.value.status == 401

    # Expired (> 300s past) and future (> 300s ahead) -> 401.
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

    # Tampered body and wrong secret via HTTP webhooks -> 401.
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

    # Valid signed url_verification succeeds; unsigned fails before echoing challenge.
    challenge = _post_event(webhook, {"type": "url_verification", "challenge": "abc123"})
    assert challenge.status_code == 200
    assert challenge.json() == {"challenge": "abc123"}

    unsigned_challenge = webhook.post(
        "/v1/slack/events", json={"type": "url_verification", "challenge": "abc123"}
    )
    assert unsigned_challenge.status_code == 401

    # Server without signing secret refuses all webhooks with 503 SLACK_NOT_CONFIGURED.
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

    # Unlinked user is refused on commands before linking.
    unlinked = _post_command(webhook, text_cmd="status", user_id="U_UNLINKED")
    assert unlinked.status_code == 200
    assert unlinked.json()["ok"] is False
    assert unlinked.json()["error"] == "SLACK_USER_UNLINKED"
    assert (
        "Link your Slack account in Markov first with /markov link <code>."
        in unlinked.json()["text"]
    )

    # Generate link code: hashed at rest, raw code never persisted.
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

    # MCP and runner credentials refused on link-code creation.
    mcp_res = client.post(
        "/v1/slack/link-codes", headers={**alice["headers"], "X-Markov-Client": "mcp"}
    )
    assert mcp_res.status_code == 403
    runner_res = client.post("/v1/slack/link-codes", headers=slack_env["runner_headers"])
    assert runner_res.status_code == 403

    # Consume once via /markov link <code>.
    linked = _post_command(
        webhook, text_cmd=f"link {code}", user_id="U_ALICE", user_name="alice_slk"
    )
    assert linked.status_code == 200
    assert linked.json()["ok"] is True
    assert "@alice" in linked.json()["text"]

    # Reusing the same code MUST fail.
    reused = _post_command(webhook, text_cmd=f"link {code}", user_id="U_BOB2")
    assert reused.status_code == 200
    assert reused.json()["ok"] is False
    assert reused.json()["error"] == "INVALID_LINK_CODE"

    # Expired link code MUST fail.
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

    # Linking Alice's already-linked Slack user to Bob MUST fail with conflict.
    bob_code = client.post("/v1/slack/link-codes", headers=bob["headers"]).json()["code"]
    conflict_try = _post_command(webhook, text_cmd=f"link {bob_code}", user_id="U_ALICE")
    assert conflict_try.status_code == 200
    assert conflict_try.json()["ok"] is False
    assert conflict_try.json()["error"] == "STALE_VERSION"

    # Status shows Alice's linked identity; Bob cannot delete Alice's identity (404).
    status = client.get("/v1/slack/status", headers=alice["headers"]).json()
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

    # Outsider gets 404 on read and write.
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

    # Non-owner member (Bob) can read (200) but cannot bind (403).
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

    # MCP client & runner credential refused (403).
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

    # Exploration owner (Alice) binds cleanly (201), duplicate fails (409).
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

    # Outsider gets 404 on delete; Bob gets 403; MCP gets 403.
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

    # Project owner (Alice) CAN also bind/unbind an exploration owned by Bob!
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

    # Archived exploration refuses new bindings with 409 WORKSPACE_ARCHIVED.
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

    # Alice unbinds her channel cleanly.
    assert (
        client.delete(f"/v1/slack-bindings/{binding_id}", headers=alice["headers"]).status_code
        == 200
    )
    with slack_env["db"].session() as session:
        assert len(list(session.scalars(select(SlackChannelBinding)))) == 0


# ---------------------------------------------------------------------------
# 4. /markov commands, approvals, membership revocation & plain @mentions
# ---------------------------------------------------------------------------


def test_commands_plain_mentions_approvals_and_membership_revocation(slack_env):
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    bob = slack_env["bob"]
    ws_id = slack_env["workspace"]["id"]
    db = slack_env["db"]

    # Bind channel and link Alice & Bob.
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

    # /markov help, status, checkpoint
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

    # Plain @mention in events callback records discussion ONLY -> ZERO requests or tasks!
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
    assert ev_res.json()["ok"] is True
    assert ev_res.json().get("message_id")
    with db.session() as session:
        assert len(list(session.scalars(select(WorkRequest)))) == 0
        assert len(list(session.scalars(select(Task)))) == 0
        msgs = list(session.scalars(select(Message)))
        assert len(msgs) == 1
        assert msgs[0].provenance.get("client") == "slack"
        assert "@alice-auto" in msgs[0].body

    # Bot messages and subtypes are ignored.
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
    assert bot_ev.json()["ignored"] == "bot_or_subtype"

    # /markov ask @alice-auto executes through submit_request (queued immediately).
    ask_auto = _post_command(
        webhook,
        text_cmd="ask @alice-auto Audit lease renewal edge cases.",
        user_id="U_BOB",
        trigger_id="trig_ask_auto_1",
    )
    assert ask_auto.status_code == 200
    ask_auto_json = ask_auto.json()
    assert ask_auto_json["ok"] is True
    assert ask_auto_json["task_id"]
    with db.session() as session:
        t = session.get(Task, ask_auto_json["task_id"])
        assert t is not None
        assert t.status == "queued"
        wr = session.get(WorkRequest, t.request_id)
        assert wr is not None
        assert wr.idempotency_key.startswith("slack:")

    # Reserved slack: idempotency key rejected on HTTP API routes.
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

    # /markov ask @alice-guarded (owner_only):
    # - Alice (owner) -> auto queued!
    owner_ask = _post_command(
        webhook,
        text_cmd="ask @alice-guarded Check fencing epochs.",
        user_id="U_ALICE",
        trigger_id="trig_owner_only_alice",
    )
    assert owner_ask.status_code == 200
    assert owner_ask.json()["ok"] is True
    assert owner_ask.json().get("approval_id") is None

    # - Bob (teammate) -> approval_required with exact approval_id + manifest_sha256 buttons!
    teammate_ask = _post_command(
        webhook,
        text_cmd="ask @alice-guarded Review retry idempotency.",
        user_id="U_BOB",
        trigger_id="trig_owner_only_bob",
    )
    assert teammate_ask.status_code == 200
    tm_json = teammate_ask.json()
    assert tm_json["ok"] is True
    approval_id = tm_json["approval_id"]
    task_id = tm_json["task_id"]
    assert approval_id and task_id
    action_block = next(b for b in tm_json["blocks"] if b["type"] == "actions")
    approve_btn = next(e for e in action_block["elements"] if e["action_id"] == "markov_approve")
    btn_payload = json.loads(approve_btn["value"])
    assert btn_payload["approval_id"] == approval_id
    manifest_sha = btn_payload["manifest_sha256"]
    assert len(manifest_sha) == 64

    # Wrong user (Bob) clicking Approve -> refused (403)!
    wrong_user_click = _post_interaction(
        webhook,
        {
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
        },
    )
    assert wrong_user_click.status_code == 403
    assert wrong_user_click.json()["error"]["code"] == "FORBIDDEN"

    # Tampered / mismatched manifest_sha256 -> refused (409)!
    tampered_click = _post_interaction(
        webhook,
        {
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
        },
    )
    assert tampered_click.status_code == 409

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
    assert valid_click.json()["status"] == "queued"
    with db.session() as session:
        assert session.get(Task, task_id).status == "queued"
        assert session.get(Approval, approval_id).status == "approved"

    # /markov run <recipe> @<agent> ALWAYS enters approval_required; Alice declines via button.
    run_res = _post_command(
        webhook,
        text_cmd="run unit_tests @alice-runner Run lease suite after refactor.",
        user_id="U_ALICE",
        trigger_id="trig_run_recipe_1",
    )
    assert run_res.status_code == 200
    run_json = run_res.json()
    assert run_json["ok"] is True
    recipe_approval_id = run_json["approval_id"]
    recipe_task_id = run_json["task_id"]
    assert recipe_approval_id and recipe_task_id
    run_actions = next(b for b in run_json["blocks"] if b["type"] == "actions")
    decline_btn = next(e for e in run_actions["elements"] if e["action_id"] == "markov_decline")
    decline_click = _post_interaction(
        webhook,
        {
            "type": "block_actions",
            "team": {"id": "T01234ABCDE"},
            "user": {"id": "U_ALICE"},
            "channel": {"id": "C01234ABCDE"},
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
    assert decline_click.json()["status"] == "cancelled"
    with db.session() as session:
        assert session.get(Task, recipe_task_id).status == "cancelled"
        assert session.get(Approval, recipe_approval_id).status == "declined"

    # Removing Bob from the project immediately revokes his Slack command & event access!
    removed = client.delete(
        f"/v1/projects/{slack_env['project']['id']}/members/{bob['user']['id']}",
        headers=alice["headers"],
    )
    assert removed.status_code == 200
    bob_after = _post_command(
        webhook,
        text_cmd="ask @alice-auto Should fail now.",
        user_id="U_BOB",
        trigger_id="trig_bob_removed",
    )
    assert bob_after.status_code == 200
    assert bob_after.json()["ok"] is False
    assert bob_after.json()["error"] == "NOT_FOUND"

    bob_ev_after = _post_event(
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
    assert bob_ev_after.status_code == 200
    assert bob_ev_after.json()["ignored"] == "unauthorized"


# ---------------------------------------------------------------------------
# 5. Durable retry deduplication (event_id, trigger_id, action_ts)
# ---------------------------------------------------------------------------


def test_retry_deduplication_prevents_duplicate_work_and_messages(slack_env):
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    db = slack_env["db"]

    assert (
        client.post(
            f"/v1/workspaces/{ws_id}/slack-bindings",
            headers=alice["headers"],
            json={"slack_team_id": "T01234ABCDE", "slack_channel_id": "C01234ABCDE"},
        ).status_code
        == 201
    )

    # First verify rejected command does NOT poison later valid attempt after linking!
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

    # Event retry with same event_id creates exactly ONE Message.
    ev_payload = {
        "type": "event_callback",
        "team_id": "T01234ABCDE",
        "event_id": "Ev_DEDUP_999",
        "event": {
            "type": "message",
            "user": "U_ALICE",
            "channel": "C01234ABCDE",
            "text": "Retry-safe note.",
            "ts": "1750000100.000100",
        },
    }
    ev1 = _post_event(webhook, ev_payload)
    ev2 = _post_event(webhook, ev_payload)
    assert ev1.status_code == 200 and ev2.status_code == 200
    assert ev1.json().get("message_id")
    assert ev2.json()["duplicate"] is True
    with db.session() as session:
        discussion_msgs = [
            m for m in session.scalars(select(Message)) if m.body == "Retry-safe note."
        ]
        assert len(discussion_msgs) == 1

    # Interaction retry with same action_ts + user_id returns clean duplicate ack.
    action_block = next(b for b in first_cmd.json()["blocks"] if b["type"] == "actions")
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
    i1 = _post_interaction(webhook, inter_payload)
    i2 = _post_interaction(webhook, inter_payload)
    assert i1.status_code == 200 and i2.status_code == 200
    assert i1.json()["status"] == "queued"
    assert i2.json()["duplicate"] is True
    with db.session() as session:
        deliveries = list(session.scalars(select(SlackDelivery)))
        assert any(d.dedup_key == "cmd:trig_dedup_001" for d in deliveries)
        assert any(d.dedup_key == "event:Ev_DEDUP_999" for d in deliveries)
        assert any(d.dedup_key == "action:1750000200.000100:U_ALICE" for d in deliveries)


# ---------------------------------------------------------------------------
# 6. Socket Mode envelope dispatch, RFC 6455 WebSocket, Notifier & CLI
# ---------------------------------------------------------------------------


class _FakeSlackApi(SlackApiClient):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.posted: list[dict[str, Any]] = []
        self.ephemerals: list[dict[str, Any]] = []

    async def post_message(
        self,
        channel: str,
        text: str,
        *,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
    ) -> dict[str, Any]:
        ts = f"1750000999.{len(self.posted) + 1:06d}"
        self.posted.append(
            {"channel": channel, "text": text, "blocks": blocks, "thread_ts": thread_ts, "ts": ts}
        )
        return {"ok": True, "ts": ts}

    async def post_ephemeral(
        self,
        channel: str,
        user: str,
        text: str,
        *,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
    ) -> dict[str, Any]:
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


@pytest.mark.asyncio
async def test_socket_mode_envelope_dispatch_and_notifier(slack_env):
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

    # hello & disconnect envelopes
    assert (await socket_client.handle_envelope({"type": "hello"}, send_ack=send_ack))[
        "type"
    ] == "hello"
    assert (await socket_client.handle_envelope({"type": "disconnect"}, send_ack=send_ack))[
        "type"
    ] == "disconnect"

    # slash_commands envelope -> acks envelope_id immediately, creates approval_required task, stores thread_ts!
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
    assert cmd_res["approval_id"]

    with db.session() as session:
        link = session.scalar(select(SlackThreadLink).where(SlackThreadLink.task_id == task_id))
        assert link is not None
        assert link.slack_thread_ts == root_ts

    # events_api envelope (plain @mention) -> acks envelope_id, records discussion ONLY, zero new tasks!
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
    assert ev_res["ok"] is True
    assert ev_res.get("message_id")
    with db.session() as session:
        assert len(list(session.scalars(select(Task)))) == 1

    # interactive envelope -> acks envelope_id, resolves exact approval!
    action_block = next(b for b in cmd_res["blocks"] if b["type"] == "actions")
    approve_btn = next(e for e in action_block["elements"] if e["action_id"] == "markov_approve")
    inter_res = await socket_client.handle_envelope(
        {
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
        },
        send_ack=send_ack,
    )
    assert {"envelope_id": "env_inter_1"} in acks
    assert inter_res["ok"] is True
    assert inter_res["status"] == "queued"

    # Simulate task completion and verify SlackNotifier posts threaded summary + hub URL ONCE.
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
    sent_first = await notifier.tick_once(client=fake_api)
    sent_second = await notifier.tick_once(client=fake_api)
    assert sent_first == 1
    assert sent_second == 0
    completion_post = fake_api.posted[-1]
    assert completion_post["thread_ts"] == root_ts
    assert (
        f"https://markov.example.org/explorations/{ws_id}?task={task_id}" in completion_post["text"]
    )
    assert "SECRET_ARTIFACT_CONTENT_NEVER_DUMP_TO_SLACK" not in json.dumps(completion_post)

    # Verify SlackNotifier stops posting updates if the channel is unbound!
    with db.session(write=True) as session:
        task = session.get(Task, task_id)
        assert task is not None
        task.status = "failed"
        task.error = "Should not post after unbind"
        for b in session.scalars(select(SlackChannelBinding)):
            session.delete(b)
    sent_after_unbind = await notifier.tick_once(client=fake_api)
    assert sent_after_unbind == 0


def test_restricted_audience_and_cross_channel_approval_isolation(slack_env):
    client = slack_env["client"]
    webhook = slack_env["webhook"]
    alice = slack_env["alice"]
    bob = slack_env["bob"]
    project_id = slack_env["project"]["id"]
    ws_id = slack_env["workspace"]["id"]

    # Create a restricted exploration visible ONLY to Alice (Bob is NOT in member_ids).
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

    # Bind C_PUBLIC -> ws_id and C_RESTRICTED -> restricted_ws.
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

    # Bob (project member, NOT in restricted audience) is refused on C_RESTRICTED!
    bob_status = _post_command(
        webhook,
        text_cmd="status",
        channel_id="C_RESTRICTED",
        user_id="U_BOB",
        trigger_id="trig_bob_restr_status",
    )
    assert bob_status.status_code == 200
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

    # Alice creates a manual approval on C_RESTRICTED; clicking it from C_PUBLIC -> 404!
    alice_ask = _post_command(
        webhook,
        text_cmd="ask @alice-manual Check restricted data.",
        channel_id="C_RESTRICTED",
        user_id="U_ALICE",
        trigger_id="trig_alice_restr_ask",
    )
    assert alice_ask.json()["ok"] is True
    action_block = next(b for b in alice_ask.json()["blocks"] if b["type"] == "actions")
    approve_btn = next(e for e in action_block["elements"] if e["action_id"] == "markov_approve")

    # Unlinked user clicking Approve -> 403 SLACK_USER_UNLINKED.
    unlinked_click = _post_interaction(
        webhook,
        {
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
        },
    )
    assert unlinked_click.status_code == 403
    assert unlinked_click.json()["error"]["code"] == "SLACK_USER_UNLINKED"

    # Cross-channel click from C_PUBLIC for C_RESTRICTED's approval -> 404.
    cross_channel = _post_interaction(
        webhook,
        {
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
        },
    )
    assert cross_channel.status_code == 404


@pytest.mark.asyncio
async def test_stdlib_rfc6455_websocket_handshake_ping_and_messages():
    """Verify the zero-dependency RFC 6455 WebSocket client over loopback TCP."""
    received_on_server: list[str] = []

    async def server_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_req = await reader.readuntil(b"\r\n\r\n")
            key = ""
            for line in raw_req.decode("latin-1").split("\r\n"):
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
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
            # Send ping followed by an unmasked server text frame.
            writer.write(_encode_ws_frame(0x9, b"hb", masked=False))
            writer.write(_encode_ws_frame(0x1, b'{"type":"hello"}', masked=False))
            await writer.drain()
            # Read client's masked pong and client's masked JSON ack frame.
            for _ in range(2):
                head = await reader.readexactly(2)
                opcode = head[0] & 0x0F
                masked = bool(head[1] & 0x80)
                length = head[1] & 0x7F
                if length == 126:
                    length = struct.unpack("!H", await reader.readexactly(2))[0]
                assert masked is True
                mask = await reader.readexactly(4)
                payload = await reader.readexactly(length)
                unmasked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
                if opcode == 0x1:
                    received_on_server.append(unmasked.decode("utf-8"))
            writer.write(_encode_ws_frame(0x8, b"", masked=False))
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(server_handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        ws = await _AsyncWebSocket.connect(f"ws://127.0.0.1:{port}/link?ticket=1")
        try:
            msg = await ws.recv_text()
            assert msg == '{"type":"hello"}'
            await ws.send_json({"envelope_id": "env_test_1"})
            assert await ws.recv_text() is None
        finally:
            await ws.close()

    assert received_on_server == ['{"envelope_id":"env_test_1"}']


# ---------------------------------------------------------------------------
# 7. Strict credential isolation & CLI manifest output
# ---------------------------------------------------------------------------


def test_zero_slack_tokens_leaked_in_api_config_manifests_or_events(slack_env):
    client = slack_env["client"]
    alice = slack_env["alice"]
    ws_id = slack_env["workspace"]["id"]
    cfg = slack_env["config"]

    secrets_list = [SIGNING_SECRET, SYNTHETIC_BOT_TOKEN, SYNTHETIC_APP_TOKEN]

    # Settings repr hides all Slack secrets.
    settings_repr = repr(cfg)
    for secret in secrets_list:
        assert secret not in settings_repr

    # Bind channel so slack.* events exist too.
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

    # Verify CLI manifest emits clean YAML for both socket and http modes with zero secrets.
    runner = CliRunner()
    sock_out = runner.invoke(cli_app, ["slack", "manifest", "--mode", "socket"])
    assert sock_out.exit_code == 0, sock_out.output
    assert "socket_mode_enabled: true" in sock_out.output
    http_out = runner.invoke(
        cli_app,
        ["slack", "manifest", "--mode", "http", "--app-url", "https://hub.example.org"],
    )
    assert http_out.exit_code == 0, http_out.output
    assert "https://hub.example.org/v1/slack/commands" in http_out.output
    assert "https://hub.example.org/v1/slack/events" in http_out.output
    assert "https://hub.example.org/v1/slack/interactions" in http_out.output
    for secret in secrets_list:
        assert secret not in sock_out.output
        assert secret not in http_out.output

    # Secret redaction catches Slack bot and app tokens.
    redacted = redact_secrets(f"bot={SYNTHETIC_BOT_TOKEN} app={SYNTHETIC_APP_TOKEN}")
    assert SYNTHETIC_BOT_TOKEN not in redacted
    assert SYNTHETIC_APP_TOKEN not in redacted


# ---------------------------------------------------------------------------
# 8. Migration 0022 upgrade & downgrade test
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

        # Seed minimal core rows at 0021.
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

        # Upgrade 0021 -> head (0022).
        upgrade_database(db.engine)
        tables_22 = set(inspect(db.engine).get_table_names())
        assert slack_tables.issubset(tables_22)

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
                    "VALUES ('sd1', 1.0, 'event:Ev1', 'event', 'processed', 'ok')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO slack_thread_links "
                    "(id, created_at, workspace_id, slack_team_id, slack_channel_id, slack_thread_ts, last_notified_status) "
                    "VALUES ('st1', 1.0, 'w1', 'T123', 'C123', '1750000000.000100', 'queued')"
                )
            )
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []

        # Downgrade 0022 -> 0021 cleanly.
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.downgrade(cfg, "0021")
        tables_down = set(inspect(db.engine).get_table_names())
        assert slack_tables.isdisjoint(tables_down)
        with db.engine.connect() as conn:
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []

        # Re-upgrade cleanly to 0022.
        upgrade_database(db.engine)
        assert slack_tables.issubset(set(inspect(db.engine).get_table_names()))
        with db.engine.connect() as conn:
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
    finally:
        db.close()
