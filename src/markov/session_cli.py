"""CLI subcommands for owner-approved live OpenCode session bridges (`markov session ...`).

Privacy & security invariants:
- Private OpenCode conversation transcripts are NEVER read from OpenCode or uploaded to Markov.
- Local OpenCode credentials and filesystem paths NEVER leave the owner's machine.
- Attaching a session bridge NEVER modifies `agent.policy`; teammate requests always wait
  for explicit owner approval choosing `shared_only` or a bounded `owner_approved_excerpt`.
- Only the frozen shared checkpoint + any explicit `owner_approved_session_context` approved
  for that single task is sent to OpenCode's stateless generation endpoint.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import platform
import re
import time
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from markov.client import (
    ClientError,
    MarkovClient,
    config_dir,
    read_private_json,
    write_private_json,
)
from markov.config import Settings
from markov.opencode_runtime import native_prompt
from markov.providers import _parse_content
from markov.runner import OutboundRunner
from markov.schemas import ResultPayload, SessionBridgeCreate
from markov.section_edits import normalize_model_proposed_edit
from markov.security import canonical_hash, sha256
from markov.snapshots import redact_secrets, redact_secrets_preserving_lines

app = typer.Typer(
    no_args_is_help=True,
    help="Discover and connect a live local OpenCode session to a Markov agent identity.",
)
console = Console(highlight=False)

DEFAULT_OPENCODE_URL = "http://127.0.0.1:4096"


class OpenCodeUnavailableError(ClientError):
    """Raised when no local OpenCode server responds at the configured URL."""


def validate_opencode_url(url: str) -> str:
    cleaned = url.strip()
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ClientError("OpenCode URL must be a valid http:// or https:// address.")
    if parsed.username or parsed.password:
        raise ClientError("Do not embed credentials in --opencode-url.")
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def _extract_sessions(payload: Any) -> list[dict[str, Any]]:
    raw_items: Any = payload
    if isinstance(payload, dict):
        raw_items = payload.get("sessions")
        if raw_items is None:
            raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        return []
    sessions: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        raw_id = item.get("id") or item.get("session_id") or item.get("sessionID")
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        session_id = raw_id.strip()
        raw_title = item.get("title") or item.get("name") or session_id
        title = (
            redact_secrets(" ".join(str(raw_title).split()).strip())[:200]
            if isinstance(raw_title, str) and raw_title.strip()
            else session_id
        )
        updated: float | int | None = None
        time_obj = item.get("time")
        if isinstance(time_obj, dict) and isinstance(time_obj.get("updated"), (int, float)):
            updated = time_obj["updated"]
        elif isinstance(item.get("updated_at"), (int, float)):
            updated = item["updated_at"]
        sessions.append({"id": session_id, "title": title, "updated": updated})
    return sessions


def probe_opencode_sessions(
    opencode_url: str,
    *,
    timeout: float = 5.0,
    client: httpx.Client | None = None,
) -> list[dict[str, Any]]:
    """Read-only probe of a local OpenCode server's session list (never fetches transcripts)."""
    base = validate_opencode_url(opencode_url)
    owns_client = client is None
    http = client or httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False)
    try:
        response: httpx.Response | None = None
        for path in ("/session", "/api/session"):
            try:
                candidate = http.get(base + path)
            except httpx.HTTPError as error:
                raise OpenCodeUnavailableError(
                    f"No local OpenCode server responded at {base}. "
                    "Start OpenCode locally (for example `opencode serve --port 4096` or MarkovStudio) "
                    "or pass --opencode-url."
                ) from error
            if candidate.status_code == 404:
                continue
            response = candidate
            break
        if response is None:
            raise OpenCodeUnavailableError(
                f"The server at {base} does not expose an OpenCode /session endpoint."
            )
        if response.status_code >= 400:
            raise OpenCodeUnavailableError(
                f"Local OpenCode server at {base} returned HTTP {response.status_code}."
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise OpenCodeUnavailableError(
                f"Local OpenCode server at {base} returned invalid JSON."
            ) from error
        return _extract_sessions(payload)
    finally:
        if owns_client:
            http.close()


async def generate_via_opencode(
    opencode_url: str,
    prompt: str,
    *,
    timeout: float = 120.0,
    model: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> str:
    """Invoke local OpenCode stateless text generation using ONLY the bounded shared prompt."""
    base = validate_opencode_url(opencode_url)
    body: dict[str, Any] = {"prompt": prompt}
    if model:
        body["model"] = model
    owns_client = client is None
    http = client or httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=10),
        trust_env=False,
        follow_redirects=False,
    )
    try:
        response: httpx.Response | None = None
        for path in ("/api/experimental/generate/text", "/experimental/generate/text"):
            try:
                candidate = await http.post(base + path, json=body)
            except httpx.TimeoutException as error:
                raise ClientError("Local OpenCode generation timed out.") from error
            except httpx.HTTPError as error:
                raise ClientError(f"Could not reach local OpenCode server at {base}.") from error
            if candidate.status_code == 404:
                continue
            response = candidate
            break
        if response is None:
            raise ClientError(
                f"Local OpenCode server at {base} does not expose /api/experimental/generate/text."
            )
        if response.status_code >= 400:
            raise ClientError(
                f"Local OpenCode generation returned HTTP {response.status_code}.",
                response.status_code,
            )
        try:
            parsed = response.json()
        except ValueError as error:
            raise ClientError("Local OpenCode server returned invalid JSON.") from error
        text: Any = None
        if isinstance(parsed, dict):
            data = parsed.get("data")
            if isinstance(data, dict):
                text = data.get("text")
            if text is None:
                text = parsed.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ClientError("Local OpenCode server returned an empty response.")
        return text
    finally:
        if owns_client:
            await http.aclose()


def _resolve_agent_record(
    client: MarkovClient, target: str, project_id: str | None
) -> dict[str, Any]:
    is_hex_id = not target.startswith("@") and bool(re.fullmatch(r"[0-9a-f]{32}", target))
    handle = target.lstrip("@")
    projects = [{"id": project_id}] if project_id else client.get("/projects")
    matches: list[dict[str, Any]] = []
    for proj in projects:
        detail = client.get(f"/projects/{quote(str(proj['id']), safe='')}")
        for agent in detail.get("agents", []):
            if (is_hex_id and agent.get("id") == target) or (
                not is_hex_id and agent.get("handle") == handle
            ):
                matches.append(agent)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ClientError(f"Multiple projects contain @{handle}; specify --project ID.")
    raise ClientError(f"No agent matching '{target}' was found in your accessible projects.")


def _runner_profile_path(agent_id: str) -> Path:
    return config_dir() / f"session-runner-{agent_id}.json"


def _ensure_bridge_runner(
    client: MarkovClient,
    agent: dict[str, Any],
    *,
    session_ref: str,
) -> dict[str, Any]:
    """Reuse a valid bound runner profile for `agent`, or enroll a fresh outbound runner."""
    mode = str(agent.get("execution_mode") or "")
    if mode not in {"opencode", "connector"}:
        raise ClientError(
            f"Agent @{agent.get('handle')} uses execution_mode '{mode}'. "
            "Connect a live OpenCode session to an 'opencode' or 'connector' agent."
        )
    adapter = "opencode" if mode == "opencode" else "openai"
    agent_id = str(agent["id"])
    profile_path = _runner_profile_path(agent_id)
    saved = read_private_json(profile_path)
    active_ids = {
        str(r["id"])
        for r in (agent.get("runners") or [])
        if r.get("status") == "active" and r.get("adapter") == adapter
    }
    if (
        saved
        and saved.get("url", "").rstrip("/") == client.url
        and saved.get("agent_id") == agent_id
        and saved.get("adapter") == adapter
        and saved.get("runner_id") in active_ids
        and saved.get("token")
    ):
        return saved

    enrollment = client.post(f"/agents/{quote(agent_id, safe='')}/enrollments")
    runner_name = f"OpenCode session ({session_ref})"[:100]
    with httpx.Client(
        base_url=client.url,
        timeout=30,
        trust_env=False,
        follow_redirects=False,
        headers={"X-Markov-Client": "cli"},
    ) as enroll_http:
        resp = enroll_http.post(
            "/v1/runners/enroll",
            json={
                "enrollment_token": enrollment["enrollment_token"],
                "name": runner_name,
                "platform": f"{platform.system()} {platform.machine()}",
                "adapter": adapter,
            },
        )
        if resp.is_error:
            detail = resp.json().get("error", {}) if resp.content else {}
            raise ClientError(
                detail.get("message", f"Runner enrollment failed ({resp.status_code})."),
                resp.status_code,
                detail.get("code", "ENROLL_FAILED"),
            )
        enrolled = resp.json()
    profile = {
        "url": client.url,
        "agent_id": agent_id,
        "runner_id": enrolled["runner"]["id"],
        "token": enrolled["token"],
        "adapter": adapter,
        "recipes": [],
        "acp_profiles": [],
    }
    write_private_json(profile_path, profile)
    return profile


class OpenCodeSessionBridgeRunner(OutboundRunner):
    """Outbound runner bridging owner-approved Markov tasks to a local OpenCode endpoint."""

    def __init__(
        self,
        profile: dict[str, Any],
        settings: Settings,
        *,
        opencode_url: str,
        session_ref: str,
        bridge_id: str,
        opencode_model: str | None = None,
        opencode_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(profile, settings)
        self.opencode_url = validate_opencode_url(opencode_url)
        self.session_ref = session_ref
        self.bridge_id = bridge_id
        self.opencode_model = opencode_model
        self._opencode_client = opencode_client

    async def perform(self, work: dict[str, Any]) -> ResultPayload:
        context = work["context"]
        if canonical_hash(context["manifest"]) != context["manifest_sha256"]:
            raise ClientError("Task context failed its manifest integrity check.")
        runtime = work.get("native_runtime")
        if isinstance(runtime, dict) and isinstance(runtime.get("prompt"), str):
            if sha256(runtime["prompt"]) != runtime.get("prompt_sha256"):
                raise ClientError("Native runtime prompt failed its SHA-256 integrity check.")
        else:
            runtime = native_prompt(context)

        started = time.monotonic()
        raw_text = await generate_via_opencode(
            self.opencode_url,
            str(runtime["prompt"]),
            timeout=float(runtime.get("max_duration_seconds") or 120),
            model=self.opencode_model,
            client=self._opencode_client,
        )
        max_chars = int(runtime.get("max_output_chars") or 100000)
        parsed = _parse_content(raw_text)
        allowed_citations = set(runtime.get("citation_paths") or ["checkpoint"])
        raw_citations = parsed.get("citations", [])
        citations = (
            [item for item in raw_citations if isinstance(item, str)]
            if isinstance(raw_citations, list)
            else []
        )
        system_notes: list[str] = []
        if set(citations) - allowed_citations:
            system_notes.append(
                "Some model-proposed references were not in the frozen inputs and were excluded."
            )
        if runtime.get("omitted"):
            system_notes.append(
                "Some source material was omitted or excerpted to stay within the context budget."
            )
        proposed_edit = None
        if "proposed_edit" in parsed:
            proposed_edit, edit_note = normalize_model_proposed_edit(
                parsed.get("proposed_edit"), context
            )
            if edit_note:
                system_notes.append(edit_note)
        raw_unknowns = parsed.get("unknowns", [])
        model_unknowns = (
            [
                redact_secrets(str(item))[:2000]
                for item in raw_unknowns[: max(0, 40 - len(system_notes))]
            ]
            if isinstance(raw_unknowns, list)
            else []
        )
        safe_summary = redact_secrets_preserving_lines(str(parsed["summary"]))[:max_chars]
        return ResultPayload(
            summary=safe_summary,
            citations=list(dict.fromkeys(p for p in citations if p in allowed_citations))[:100],
            unknowns=[*system_notes, *model_unknowns][:40],
            proposed_edit=proposed_edit,
            evidence={
                "provider": "opencode",
                "model": self.opencode_model or "opencode-local",
                "runtime": "opencode_session_bridge",
                "session_ref": self.session_ref,
                "bridge_id": self.bridge_id,
                "duration_seconds": round(time.monotonic() - started, 3),
                "rerun": False,
                "omitted": runtime.get("omitted") or [],
                "skills_included": runtime.get("skills_included") or [],
            },
        )

    async def disconnect_bridge(self) -> None:
        with contextlib.suppress(ClientError, httpx.HTTPError):
            await self.call(f"/session-bridges/{quote(self.bridge_id, safe='')}/disconnect")

    async def run(self, *, once: bool = False, poll_seconds: int = 5) -> None:
        try:
            await super().run(once=once, poll_seconds=poll_seconds)
        finally:
            # Re-open a brief client if super().run already closed self.http.
            async with httpx.AsyncClient(
                base_url=self.profile["url"].rstrip("/") + "/v1",
                headers={
                    "Authorization": f"Bearer {self.profile['token']}",
                    "X-Markov-Client": "runner",
                },
                timeout=10,
                trust_env=False,
            ) as cleanup:
                with contextlib.suppress(httpx.HTTPError):
                    await cleanup.post(
                        f"/session-bridges/{quote(self.bridge_id, safe='')}/disconnect", json={}
                    )


@app.command("list-opencode")
def list_opencode_cmd(
    opencode_url: Annotated[
        str,
        typer.Option(
            "--opencode-url",
            help="Local OpenCode HTTP server URL (read-only /session probe).",
        ),
    ] = DEFAULT_OPENCODE_URL,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Print JSON output."),
    ] = False,
) -> None:
    """List local OpenCode sessions (IDs & titles only; never reads conversation logs)."""
    base = validate_opencode_url(opencode_url)
    try:
        sessions = probe_opencode_sessions(base)
    except OpenCodeUnavailableError as error:
        if as_json:
            console.print_json(
                json.dumps(
                    {"reachable": False, "url": base, "sessions": [], "message": str(error)},
                    ensure_ascii=False,
                )
            )
            return
        console.print(f"[yellow]{error}[/yellow]")
        return

    if as_json:
        console.print_json(
            json.dumps(
                {"reachable": True, "url": base, "sessions": sessions},
                ensure_ascii=False,
            )
        )
        return

    if not sessions:
        console.print(f"OpenCode at {base} is reachable, with no local sessions listed yet.")
        return
    table = Table(title=f"Local OpenCode sessions ({base})")
    table.add_column("Session ID")
    table.add_column("Title")
    for item in sessions:
        table.add_row(Text(str(item["id"])), Text(str(item["title"])))
    console.print(table)


@app.command("connect")
def connect_session_cmd(
    agent: Annotated[
        str,
        typer.Option("--agent", "-a", help="Agent ID or @handle (opencode or connector mode)."),
    ],
    session: Annotated[
        str,
        typer.Option("--session", "-s", help="Opaque local OpenCode session ID (never a path)."),
    ],
    opencode_url: Annotated[
        str,
        typer.Option(
            "--opencode-url",
            help="Local OpenCode HTTP server URL.",
        ),
    ] = DEFAULT_OPENCODE_URL,
    workspace: Annotated[
        str | None,
        typer.Option("--workspace", "-w", help="Optional exploration ID to associate."),
    ] = None,
    project: Annotated[
        str | None,
        typer.Option("--project", help="Project ID when resolving an @handle."),
    ] = None,
    title: Annotated[
        str | None,
        typer.Option("--title", help="Safe human-readable session title label."),
    ] = None,
    context_sharing: Annotated[
        Literal["shared_only", "owner_approved_excerpt"],
        typer.Option(
            "--context-sharing",
            help="Default context-sharing label advertised on this session bridge.",
        ),
    ] = "shared_only",
    model: Annotated[
        str | None,
        typer.Option("--model", help="Optional local OpenCode model ID override."),
    ] = None,
    once: Annotated[
        bool,
        typer.Option(
            "--once", help="Poll once for an approved task, process if available, then disconnect."
        ),
    ] = False,
    poll_seconds: Annotated[
        int,
        typer.Option("--poll-seconds", min=1, max=60, help="Seconds between poll cycles."),
    ] = 5,
    url: Annotated[
        str | None,
        typer.Option("--url", help="Markov server URL (defaults to saved login / MARKOV_URL)."),
    ] = None,
    token: Annotated[
        str | None,
        typer.Option("--token", envvar="MARKOV_TOKEN", help="Markov API token."),
    ] = None,
) -> None:
    """Attach a live local OpenCode session to a Markov agent and run owner-approved tasks."""
    base_opencode = validate_opencode_url(opencode_url)
    # Validate session_ref locally before contacting the hub.
    validated = SessionBridgeCreate(
        runtime_kind="opencode",
        session_ref=session,
        session_title=title or "",
        workspace_id=workspace,
        context_sharing_default=context_sharing,
    )
    resolved_title = validated.session_title
    if not resolved_title:
        try:
            listed = probe_opencode_sessions(base_opencode)
            match = next((s for s in listed if s["id"] == validated.session_ref), None)
            if match and match.get("title"):
                resolved_title = str(match["title"])[:200]
        except OpenCodeUnavailableError:
            pass
    if not resolved_title:
        resolved_title = validated.session_ref

    with MarkovClient(url=url, token=token) as client:
        agent_record = _resolve_agent_record(client, agent, project)
        profile = _ensure_bridge_runner(client, agent_record, session_ref=validated.session_ref)
        bridge_payload: dict[str, Any] = {
            "runtime_kind": "opencode",
            "session_ref": validated.session_ref,
            "session_title": resolved_title,
            "runner_id": profile["runner_id"],
            "context_sharing_default": context_sharing,
        }
        if workspace:
            bridge_payload["workspace_id"] = workspace
        bridge = client.post(
            f"/agents/{quote(str(agent_record['id']), safe='')}/session-bridges",
            bridge_payload,
        )

    bridge_id = str(bridge["id"])
    console.print(
        f"[green]Connected live OpenCode session[/green] "
        f"'{resolved_title}' ({validated.session_ref}) to @{agent_record['handle']} "
        f"[bridge {bridge_id[:8]}]"
    )
    console.print(
        "Private OpenCode chat stays local. Teammate requests require your explicit approval."
    )
    runner = OpenCodeSessionBridgeRunner(
        profile,
        Settings(_env_file=None),
        opencode_url=base_opencode,
        session_ref=validated.session_ref,
        bridge_id=bridge_id,
        opencode_model=model,
    )
    try:
        asyncio.run(runner.run(once=once, poll_seconds=poll_seconds))
    except KeyboardInterrupt:
        console.print("\nDisconnecting session bridge…")
    finally:
        console.print(f"Disconnected session bridge {bridge_id[:8]}.")
