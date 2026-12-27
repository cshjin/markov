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
from markov.runner import OutboundRunner, ProviderFailure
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
MAX_SESSION_PAGES = 10
MAX_DISCOVERED_SESSIONS = 500


class OpenCodeUnavailableError(ClientError):
    """Raised when no local OpenCode server responds at the configured URL."""


class OpenCodeExecutionError(ProviderFailure):
    """Definite failure executing against the local OpenCode stateless endpoint.

    Subclasses `ProviderFailure` (NOT `ClientError`), so `OutboundRunner.process()`
    reports a definite `/failure` via the outbox instead of treating a local OpenCode
    outage as a Markov transport error that strands tasks in `reconciling`.
    """


def validate_opencode_url(url: str) -> str:
    cleaned = url.strip()
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port
    except ValueError as error:
        raise ClientError("OpenCode URL is invalid. Use an http:// or https:// URL.") from error
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ClientError("OpenCode URL must be a valid http:// or https:// address.")
    if parsed.username or parsed.password:
        raise ClientError("Do not embed credentials in --opencode-url.")
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def parse_opencode_model_ref(model: str) -> dict[str, str]:
    """Parse `providerID/modelID` into OpenCode V2's `Model.Ref` object."""
    cleaned = model.strip()
    provider_id, sep, model_id = cleaned.partition("/")
    provider_id = provider_id.strip()
    model_id = model_id.strip()
    if not sep or not provider_id or not model_id:
        raise ClientError(
            "Specify --model as providerID/modelID (for example: anthropic/claude-sonnet-4)."
        )
    return {"providerID": provider_id, "id": model_id}


def _extract_sessions(payload: Any) -> tuple[list[dict[str, Any]], str | None]:
    raw_items: Any = payload
    next_cursor: str | None = None
    if isinstance(payload, dict):
        raw_items = payload.get("sessions")
        if raw_items is None:
            raw_items = payload.get("data")
        for key in ("cursor", "next_cursor", "nextCursor"):
            candidate = payload.get(key)
            if isinstance(candidate, str) and candidate.strip():
                next_cursor = candidate.strip()
                break
    if not isinstance(raw_items, list):
        return [], None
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
    return sessions, next_cursor


def _looks_like_json_response(response: httpx.Response) -> bool:
    ctype = (response.headers.get("content-type") or "").casefold()
    if "html" in ctype:
        return False
    if "json" in ctype:
        return True
    stripped = response.text.lstrip()
    return stripped.startswith(("{", "["))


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
        discovered_path: str | None = None
        first_payload: Any = None
        last_status: int | None = None

        # Prioritize OpenCode V2's `/api/session` before legacy `/session`, falling through on
        # 404 or SPA HTML responses so web-served proxies do not break discovery.
        for path in ("/api/session", "/session"):
            try:
                candidate = http.get(base + path)
            except (httpx.HTTPError, httpx.InvalidURL) as error:
                raise OpenCodeUnavailableError(
                    f"No local OpenCode server responded at {base}. "
                    "Start OpenCode locally (for example `opencode serve --port 4096` or MarkovStudio) "
                    "or pass --opencode-url."
                ) from error
            if candidate.status_code == 404:
                continue
            if candidate.status_code >= 400:
                last_status = candidate.status_code
                continue
            if not _looks_like_json_response(candidate):
                continue
            try:
                parsed = candidate.json()
            except ValueError:
                continue
            if not isinstance(parsed, (list, dict)):
                continue
            discovered_path = path
            first_payload = parsed
            break

        if discovered_path is None:
            if last_status is not None:
                raise OpenCodeUnavailableError(
                    f"Local OpenCode server at {base} returned HTTP {last_status}."
                )
            raise OpenCodeUnavailableError(
                f"The server at {base} does not expose a JSON OpenCode /api/session or /session endpoint."
            )

        collected: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        seen_cursors: set[str] = set()
        page_sessions, cursor = _extract_sessions(first_payload)
        for item in page_sessions:
            if item["id"] not in seen_ids:
                seen_ids.add(item["id"])
                collected.append(item)

        pages = 1
        while (
            cursor
            and cursor not in seen_cursors
            and pages < MAX_SESSION_PAGES
            and len(collected) < MAX_DISCOVERED_SESSIONS
        ):
            seen_cursors.add(cursor)
            pages += 1
            try:
                page_resp = http.get(base + discovered_path, params={"cursor": cursor})
            except (httpx.HTTPError, httpx.InvalidURL):
                break
            if page_resp.status_code >= 400 or not _looks_like_json_response(page_resp):
                break
            try:
                page_payload = page_resp.json()
            except ValueError:
                break
            more, cursor = _extract_sessions(page_payload)
            if not more:
                break
            for item in more:
                if item["id"] not in seen_ids and len(collected) < MAX_DISCOVERED_SESSIONS:
                    seen_ids.add(item["id"])
                    collected.append(item)

        return collected
    finally:
        if owns_client:
            http.close()


async def generate_via_opencode(
    opencode_url: str,
    prompt: str,
    *,
    timeout: float = 120.0,
    model: str | dict[str, str] | None = None,
    client: httpx.AsyncClient | None = None,
) -> str:
    """Invoke local OpenCode stateless text generation using ONLY the bounded shared prompt."""
    base = validate_opencode_url(opencode_url)
    body: dict[str, Any] = {"prompt": prompt}
    if model is not None:
        body["model"] = parse_opencode_model_ref(model) if isinstance(model, str) else model
    effective_timeout = max(1.0, float(timeout))
    owns_client = client is None
    http = client or httpx.AsyncClient(
        timeout=httpx.Timeout(effective_timeout, connect=min(10.0, effective_timeout)),
        trust_env=False,
        follow_redirects=False,
    )
    try:
        response: httpx.Response | None = None
        for path in ("/api/experimental/generate/text", "/experimental/generate/text"):
            try:
                candidate = await http.post(base + path, json=body)
            except httpx.TimeoutException as error:
                raise OpenCodeExecutionError(
                    f"Local OpenCode generation timed out after {effective_timeout:g}s.",
                    reason="timeout",
                ) from error
            except (httpx.HTTPError, httpx.InvalidURL) as error:
                raise OpenCodeExecutionError(
                    f"Could not reach local OpenCode server at {base}.",
                    reason="provider_error",
                ) from error
            if candidate.status_code == 404:
                continue
            response = candidate
            break
        if response is None:
            raise OpenCodeExecutionError(
                f"Local OpenCode server at {base} does not expose /api/experimental/generate/text.",
                reason="provider_error",
            )
        if response.status_code >= 400:
            raise OpenCodeExecutionError(
                f"Local OpenCode generation returned HTTP {response.status_code}.",
                reason="provider_error",
            )
        try:
            parsed = response.json()
        except ValueError as error:
            raise OpenCodeExecutionError(
                "Local OpenCode server returned invalid JSON.",
                reason="provider_error",
            ) from error
        text: Any = None
        if isinstance(parsed, dict):
            data = parsed.get("data")
            if isinstance(data, dict):
                text = data.get("text")
            if text is None:
                text = parsed.get("text")
        if not isinstance(text, str) or not text.strip():
            raise OpenCodeExecutionError(
                "Local OpenCode server returned an empty response.",
                reason="provider_error",
            )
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


def confirm_remote_disconnect(
    url: str,
    token: str,
    bridge_id: str,
    *,
    client: httpx.Client | None = None,
) -> tuple[bool, str]:
    """Disconnect a session bridge and verify HTTP 2xx confirmation honestly."""
    owns_client = client is None
    http = client or httpx.Client(
        base_url=url.rstrip("/") + "/v1",
        headers={"Authorization": f"Bearer {token}", "X-Markov-Client": "runner"},
        timeout=10,
        trust_env=False,
        follow_redirects=False,
    )
    try:
        try:
            response = http.post(
                f"/session-bridges/{quote(bridge_id, safe='')}/disconnect", json={}
            )
        except httpx.HTTPError as error:
            return False, f"transport error ({type(error).__name__})"
        if 200 <= response.status_code < 300:
            return True, "ok"
        return False, f"HTTP {response.status_code}"
    finally:
        if owns_client:
            http.close()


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
        opencode_model: str | dict[str, str] | None = None,
        opencode_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(profile, settings)
        self.opencode_url = validate_opencode_url(opencode_url)
        self.session_ref = session_ref
        self.bridge_id = bridge_id
        self.opencode_model: dict[str, str] | None = (
            parse_opencode_model_ref(opencode_model)
            if isinstance(opencode_model, str)
            else opencode_model
        )
        self._opencode_client = opencode_client
        self.remotely_disconnected = False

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

        base_timeout = float(runtime.get("max_duration_seconds") or 120)
        deadline = self._current_deadline
        if deadline is not None:
            remaining = max(1.0, deadline - time.monotonic() - 2.0)
            call_timeout = min(base_timeout, remaining)
        else:
            call_timeout = base_timeout

        started = time.monotonic()
        raw_text = await generate_via_opencode(
            self.opencode_url,
            str(runtime["prompt"]),
            timeout=call_timeout,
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
        model_label = (
            f"{self.opencode_model['providerID']}/{self.opencode_model['id']}"
            if self.opencode_model
            else "opencode-local"
        )
        return ResultPayload(
            summary=safe_summary,
            citations=list(dict.fromkeys(p for p in citations if p in allowed_citations))[:100],
            unknowns=[*system_notes, *model_unknowns][:40],
            proposed_edit=proposed_edit,
            evidence={
                "provider": "opencode",
                "model": model_label,
                "runtime": "opencode_session_bridge",
                "session_ref": self.session_ref,
                "bridge_id": self.bridge_id,
                "duration_seconds": round(time.monotonic() - started, 3),
                "rerun": False,
                "omitted": runtime.get("omitted") or [],
                "skills_included": runtime.get("skills_included") or [],
            },
        )

    async def run(self, *, once: bool = False, poll_seconds: float = 5) -> None:
        try:
            while True:
                await self.drain_outbox()
                hb = await self.call(
                    f"/runners/{self.runner_id}/heartbeat",
                    {"bridge_id": self.bridge_id},
                )
                if hb.get("bridge_status") != "active":
                    self.remotely_disconnected = True
                    print("Session bridge disconnected remotely. Stopping.", flush=True)
                    return
                try:
                    work: dict[str, Any] = await self.call(
                        f"/runners/{self.runner_id}/claim",
                        {"bridge_id": self.bridge_id},
                    )
                except ClientError as error:
                    if error.status == 410 and error.code == "BRIDGE_DISCONNECTED":
                        self.remotely_disconnected = True
                        print("Session bridge disconnected remotely. Stopping.", flush=True)
                        return
                    raise
                task = work.get("task")
                if isinstance(task, dict):
                    print(f"Claimed {task['id']}: {task['title']}", flush=True)
                    result = await self.process(work)
                    print(f"Task {result['id']}: {result['status']}", flush=True)
                elif once:
                    print("No eligible work is queued.", flush=True)
                if once:
                    return
                await asyncio.sleep(poll_seconds)
        finally:
            await self.http.aclose()


@app.command("list-opencode")
def list_opencode_cmd(
    opencode_url: Annotated[
        str,
        typer.Option(
            "--opencode-url",
            help="Local OpenCode HTTP server URL (read-only /api/session probe).",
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
        typer.Option(
            "--model",
            help="Optional local OpenCode model reference as providerID/modelID (e.g. anthropic/claude-sonnet-4).",
        ),
    ] = None,
    allow_unlisted_session: Annotated[
        bool,
        typer.Option(
            "--allow-unlisted-session",
            help="Allow connecting even if --session is not currently returned by OpenCode /api/session.",
        ),
    ] = False,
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
    model_ref = parse_opencode_model_ref(model) if model is not None else None

    # Validate session_ref locally before contacting either server.
    validated = SessionBridgeCreate(
        runtime_kind="opencode",
        session_ref=session,
        session_title=title or "",
        workspace_id=workspace,
        context_sharing_default=context_sharing,
    )

    # Pre-connect verification: confirm local OpenCode is reachable and the session exists
    # before registering any bridge on Markov.
    discovered = probe_opencode_sessions(base_opencode)
    matched_session = next((s for s in discovered if s["id"] == validated.session_ref), None)
    if matched_session is None and not allow_unlisted_session:
        raise ClientError(
            f"Session '{validated.session_ref}' was not found on local OpenCode server at "
            f"{base_opencode}. Run `markov session list-opencode --opencode-url {base_opencode}` "
            "to inspect active session IDs, or pass --allow-unlisted-session to override."
        )
    resolved_title = (
        validated.session_title
        or (
            str(matched_session["title"])[:200]
            if matched_session and matched_session.get("title")
            else ""
        )
        or validated.session_ref
    )

    bridge_id: str | None = None
    profile: dict[str, Any] | None = None
    runner: OpenCodeSessionBridgeRunner | None = None
    try:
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
            opencode_model=model_ref,
        )
        try:
            asyncio.run(runner.run(once=once, poll_seconds=poll_seconds))
        except KeyboardInterrupt:
            console.print("\nDisconnecting session bridge…")
    finally:
        if bridge_id is not None and profile is not None:
            if runner is not None and runner.remotely_disconnected:
                console.print(
                    f"Disconnected session bridge {bridge_id[:8]} (disconnected remotely)."
                )
            else:
                ok, detail = confirm_remote_disconnect(
                    str(profile["url"]), str(profile["token"]), bridge_id
                )
                if ok:
                    console.print(f"Disconnected session bridge {bridge_id[:8]}.")
                else:
                    console.print(
                        f"[yellow]Warning: could not confirm remote disconnect for session bridge "
                        f"{bridge_id[:8]} ({detail}). Disconnect it from People & agents if it "
                        "still appears active.[/yellow]",
                        soft_wrap=True,
                    )
