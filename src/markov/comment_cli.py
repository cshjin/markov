"""`markov comment`: anchored comments on immutable artifacts and explicit promotion to work."""

import json
import re
import uuid
from typing import Annotated, Any
from urllib.parse import quote, urlencode

import typer
from rich.console import Console

from markov.client import ClientError, MarkovClient

app = typer.Typer(
    no_args_is_help=True,
    help="Add, list, resolve, or explicitly promote anchored artifact comments.",
)
console = Console(highlight=False)


def output(data: Any) -> None:
    console.print_json(json.dumps(data, ensure_ascii=False))


def _parse_lines(value: str | None) -> tuple[int | None, int | None]:
    if value is None:
        return None, None
    cleaned = value.strip()
    match = re.fullmatch(r"([1-9][0-9]*)(?:[-–:]([1-9][0-9]*))?", cleaned)
    if not match:
        raise ClientError("Specify --lines as N or START-END (for example --lines 10-15).")
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else start
    if end < start:
        raise ClientError("In --lines START-END, END must be greater than or equal to START.")
    return start, end


def _resolve_principal(principals: list[dict[str, Any]], value: str) -> dict[str, Any]:
    match = next(
        (p for p in principals if p["id"] == value or p["handle"] == value.lstrip("@")),
        None,
    )
    if not match:
        raise ClientError(f"{value} is not a participant in this exploration.")
    return match


def _resolve_agent(principals: list[dict[str, Any]], value: str) -> str:
    match = next(
        (
            p
            for p in principals
            if p["kind"] == "agent" and (p["id"] == value or p["handle"] == value.lstrip("@"))
        ),
        None,
    )
    if not match:
        raise ClientError(f"{value} is not an agent participant in this exploration.")
    return str(match["id"])


@app.command("list")
def list_comments(
    artifact_id: Annotated[str, typer.Argument(help="Immutable artifact version ID.")],
    status: Annotated[
        str | None, typer.Option("--status", help="Filter by status: open or resolved.")
    ] = None,
    limit: Annotated[
        int, typer.Option("--limit", min=1, max=500, help="Maximum comments per page (1–500).")
    ] = 50,
    offset: Annotated[
        int, typer.Option("--offset", min=0, help="Pagination offset (0-based).")
    ] = 0,
) -> None:
    """List anchored comments on an artifact version."""
    if status is not None and status not in {"open", "resolved"}:
        raise ClientError("Status must be 'open' or 'resolved'.")
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if status is not None:
        params["status"] = status
    query = f"?{urlencode(params)}"
    with MarkovClient() as client:
        output(client.get(f"/artifacts/{quote(artifact_id, safe='')}/comments{query}"))


@app.command("add")
def add_comment(
    artifact_id: Annotated[str, typer.Argument(help="Immutable artifact version ID.")],
    body: Annotated[str, typer.Option("--body", help="Comment text.")],
    lines: Annotated[
        str | None,
        typer.Option("--lines", help="Optional 1-based line or range, e.g. 12 or 10-15."),
    ] = None,
    key: Annotated[
        str | None,
        typer.Option("--key", help="Reuse the same key and exact payload when retrying."),
    ] = None,
) -> None:
    """Post an anchored comment on an artifact. Never starts agent work."""
    line_start, line_end = _parse_lines(lines)
    payload: dict[str, Any] = {"body": body}
    if line_start is not None:
        payload["line_start"] = line_start
        payload["line_end"] = line_end
    with MarkovClient() as client:
        output(
            client.post(
                f"/artifacts/{quote(artifact_id, safe='')}/comments",
                payload,
                key=key or str(uuid.uuid4()),
            )
        )


@app.command("resolve")
def resolve_artifact_comment(
    comment_id: Annotated[str, typer.Argument(help="Artifact comment ID.")],
) -> None:
    """Resolve an artifact comment (author or exploration owner only)."""
    with MarkovClient() as client:
        output(client.post(f"/artifact-comments/{quote(comment_id, safe='')}/resolve", {}))


@app.command("promote")
def promote_artifact_comment(
    comment_id: Annotated[str, typer.Argument(help="Artifact comment ID.")],
    to: Annotated[str, typer.Option("--to", help="Target agent or person ID or @handle.")],
    title: Annotated[str, typer.Option("--title", help="Work request title.")],
    body: Annotated[
        str | None,
        typer.Option("--body", help="Optional work request body (defaults to the comment body)."),
    ] = None,
    kind: Annotated[
        str | None,
        typer.Option(
            "--kind",
            help="Request kind: analysis/experiment for agents; clarification/review/decision for people.",
        ),
    ] = None,
    runner: Annotated[
        str | None, typer.Option("--runner", help="Runner ID (for experiment/ACP).")
    ] = None,
    recipe: Annotated[
        str | None, typer.Option("--recipe", help="Recipe ID (for experiment).")
    ] = None,
    acp_profile: Annotated[
        str | None, typer.Option("--acp-profile", help="Enrolled ACP profile name.")
    ] = None,
    peer: Annotated[
        str | None, typer.Option("--peer", help="Challenger agent ID or @handle.")
    ] = None,
    gap_finder: Annotated[
        str | None, typer.Option("--gap-finder", help="Gap-finder agent ID or @handle.")
    ] = None,
    roundtable: Annotated[
        list[str] | None,
        typer.Option("--roundtable", help="Roundtable agent ID or @handle; repeat up to 3 times."),
    ] = None,
    acceptance: Annotated[
        list[str] | None,
        typer.Option("--acceptance", help="Acceptance criterion; repeat up to 12 times."),
    ] = None,
    key: Annotated[
        str | None,
        typer.Option("--key", help="Reuse the same key and exact payload when retrying."),
    ] = None,
) -> None:
    """Explicitly turn an artifact comment into a bounded work request."""
    with MarkovClient() as client:
        comment = client.get(f"/artifact-comments/{quote(comment_id, safe='')}")
        state = client.get(f"/workspaces/{quote(comment['workspace_id'], safe='')}")
        principals = state["principals"]
        target = _resolve_principal(principals, to)
        resolved_kind = kind or ("analysis" if target["kind"] == "agent" else "clarification")
        payload: dict[str, Any] = {
            "title": title,
            "target_kind": target["kind"],
            "target_id": target["id"],
            "kind": resolved_kind,
        }
        if body is not None:
            payload["body"] = body
        if acceptance:
            payload["acceptance_criteria"] = acceptance
        if runner:
            payload["runner_id"] = runner
        if recipe:
            payload["recipe_id"] = recipe
        if acp_profile:
            payload["acp_profile"] = acp_profile
        if peer:
            payload["peer_agent_id"] = _resolve_agent(principals, peer)
        if gap_finder:
            payload["gap_finder_agent_id"] = _resolve_agent(principals, gap_finder)
        if roundtable:
            payload["roundtable_agent_ids"] = [
                _resolve_agent(principals, item) for item in roundtable
            ]
        output(
            client.post(
                f"/artifact-comments/{quote(comment_id, safe='')}/promote",
                payload,
                key=key or str(uuid.uuid4()),
            )
        )
