"""`markov standing`: create and manage bounded standing requests for an exploration."""

import json
import re
from typing import Annotated, Any
from urllib.parse import quote

import typer
from rich.console import Console

from markov.client import ClientError, MarkovClient

app = typer.Typer(
    no_args_is_help=True,
    help="Create and manage standing requests: bounded rules that file ordinary requests.",
)
console = Console(highlight=False)


def output(data: Any) -> None:
    console.print_json(json.dumps(data, ensure_ascii=False))


def _rule_path(rule_id: str) -> str:
    return "/standing-requests/" + quote(rule_id, safe="")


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


def _resolve_skills(client: MarkovClient, project_id: str, skills: list[str]) -> list[str]:
    handles: dict[str, str] = {}
    if any(not re.fullmatch(r"[a-f0-9]{32}", item) for item in skills):
        handles = {s["handle"]: s["id"] for s in client.get(f"/projects/{project_id}/skills")}
    resolved = []
    for item in skills:
        if re.fullmatch(r"[a-f0-9]{32}", item):
            resolved.append(item)
        elif item.lstrip("@") in handles:
            resolved.append(handles[item.lstrip("@")])
        else:
            raise ClientError(f"{item} is not a skill in this project.")
    return resolved


@app.command("list")
def list_rules(
    workspace: Annotated[str, typer.Option("--workspace", "-w", help="Exploration ID.")],
) -> None:
    """List standing requests for an exploration."""
    with MarkovClient() as client:
        output(client.get(f"/workspaces/{quote(workspace, safe='')}/standing-requests"))


@app.command("show")
def show_rule(rule_id: Annotated[str, typer.Argument(help="Standing request ID.")]) -> None:
    """Show a standing request, its immutable version history, and recent firings."""
    with MarkovClient() as client:
        output(client.get(_rule_path(rule_id)))


@app.command("create")
def create_rule(
    workspace: Annotated[str, typer.Option("--workspace", "-w", help="Exploration ID.")],
    trigger: Annotated[
        str,
        typer.Option(
            "--trigger",
            help="Trigger kind: checkpoint_published, task_ended, fleet_barrier, or request_answered.",
        ),
    ],
    agent: Annotated[str, typer.Option("--agent", help="Your target agent ID or @handle.")],
    title: Annotated[str, typer.Option("--title", help="Request title.")],
    body: Annotated[str, typer.Option("--body", help="Request body (at most 15,000 characters).")],
    task: Annotated[
        str | None, typer.Option("--task", help="Named task ID (for task_ended or fleet_barrier).")
    ] = None,
    mode: Annotated[
        str, typer.Option("--mode", help="For task_ended: succeeded or ended.")
    ] = "succeeded",
    request: Annotated[
        str | None, typer.Option("--request", help="Named human request ID (for request_answered).")
    ] = None,
    kind: Annotated[
        str, typer.Option("--kind", help="Request kind: analysis or experiment.")
    ] = "analysis",
    runner: Annotated[
        str | None, typer.Option("--runner", help="Runner ID (required for experiment).")
    ] = None,
    recipe: Annotated[
        str | None, typer.Option("--recipe", help="Recipe ID (required for experiment).")
    ] = None,
    peer: Annotated[
        str | None, typer.Option("--peer", help="Challenger agent ID or @handle (must be yours).")
    ] = None,
    gap_finder: Annotated[
        str | None,
        typer.Option("--gap-finder", help="Gap-finder agent ID or @handle (must be yours)."),
    ] = None,
    roundtable: Annotated[
        list[str] | None,
        typer.Option(
            "--roundtable",
            help="Roundtable peer agent ID or @handle (must be yours); repeat up to 3 times.",
        ),
    ] = None,
    acceptance: Annotated[
        list[str] | None,
        typer.Option("--acceptance", help="Acceptance criterion; repeat up to 12 times."),
    ] = None,
    skill: Annotated[
        list[str] | None,
        typer.Option("--skill", help="Project skill ID or handle; repeat up to 10 times."),
    ] = None,
    max_firings: Annotated[
        int, typer.Option("--max-firings", min=1, max=10, help="Maximum firings (1 for one-shot).")
    ] = 1,
    lifetime_days: Annotated[
        int, typer.Option("--lifetime-days", min=1, max=30, help="Rule lifetime in days (1–30).")
    ] = 7,
) -> None:
    """Create a bounded standing request in an exploration."""
    trigger_payload: dict[str, Any] = {"kind": trigger}
    if trigger == "task_ended":
        if not task:
            raise ClientError("task_ended requires --task TASK_ID.")
        trigger_payload.update({"task_id": task, "mode": mode})
    elif trigger == "fleet_barrier":
        if not task:
            raise ClientError("fleet_barrier requires --task TASK_ID.")
        trigger_payload["task_id"] = task
    elif trigger == "request_answered":
        if not request:
            raise ClientError("request_answered requires --request REQUEST_ID.")
        trigger_payload["request_id"] = request
    elif trigger != "checkpoint_published":
        raise ClientError(
            "Trigger must be checkpoint_published, task_ended, fleet_barrier, or request_answered."
        )

    with MarkovClient() as client:
        state = client.get(f"/workspaces/{quote(workspace, safe='')}")
        principals = state["principals"]
        template: dict[str, Any] = {
            "title": title,
            "body": body,
            "target_id": _resolve_agent(principals, agent),
            "kind": kind,
            "acceptance_criteria": acceptance or [],
        }
        if runner:
            template["runner_id"] = runner
        if recipe:
            template["recipe_id"] = recipe
        if peer:
            template["peer_agent_id"] = _resolve_agent(principals, peer)
        if gap_finder:
            template["gap_finder_agent_id"] = _resolve_agent(principals, gap_finder)
        if roundtable:
            template["roundtable_agent_ids"] = [
                _resolve_agent(principals, item) for item in roundtable
            ]
        if skill:
            template["skill_ids"] = _resolve_skills(client, state["workspace"]["project_id"], skill)
        payload = {
            "trigger": trigger_payload,
            "template": template,
            "max_firings": max_firings,
            "lifetime_days": lifetime_days,
        }
        output(client.post(f"/workspaces/{quote(workspace, safe='')}/standing-requests", payload))


@app.command("edit")
def edit_rule(
    rule_id: Annotated[str, typer.Argument(help="Standing request ID.")],
    agent: Annotated[
        str | None, typer.Option("--agent", help="New target agent ID or @handle (must be yours).")
    ] = None,
    title: Annotated[str | None, typer.Option("--title", help="New request title.")] = None,
    body: Annotated[str | None, typer.Option("--body", help="New request body.")] = None,
    kind: Annotated[
        str | None, typer.Option("--kind", help="Request kind: analysis or experiment.")
    ] = None,
    runner: Annotated[
        str | None, typer.Option("--runner", help="Runner ID for experiment.")
    ] = None,
    recipe: Annotated[
        str | None, typer.Option("--recipe", help="Recipe ID for experiment.")
    ] = None,
    peer: Annotated[
        str | None, typer.Option("--peer", help="Challenger agent ID or @handle.")
    ] = None,
    clear_peer: Annotated[
        bool, typer.Option("--clear-peer", help="Remove the challenger seat.")
    ] = False,
    gap_finder: Annotated[
        str | None, typer.Option("--gap-finder", help="Gap-finder agent ID or @handle.")
    ] = None,
    clear_gap_finder: Annotated[
        bool, typer.Option("--clear-gap-finder", help="Remove the gap-finder seat.")
    ] = False,
    roundtable: Annotated[
        list[str] | None,
        typer.Option("--roundtable", help="Replace roundtable peers; repeat up to 3 times."),
    ] = None,
    clear_roundtable: Annotated[
        bool, typer.Option("--clear-roundtable", help="Remove all roundtable peers.")
    ] = False,
    acceptance: Annotated[
        list[str] | None,
        typer.Option("--acceptance", help="Replace acceptance criteria; repeat up to 12 times."),
    ] = None,
    clear_acceptance: Annotated[
        bool, typer.Option("--clear-acceptance", help="Remove all acceptance criteria.")
    ] = False,
    skill: Annotated[
        list[str] | None,
        typer.Option(
            "--skill", help="Replace project skills (ID or handle); repeat up to 10 times."
        ),
    ] = None,
    clear_skills: Annotated[
        bool, typer.Option("--clear-skills", help="Remove all request skills.")
    ] = False,
    max_firings: Annotated[
        int | None,
        typer.Option("--max-firings", min=1, max=10, help="Updated firing limit."),
    ] = None,
) -> None:
    """Add a new immutable template version or adjust max_firings (trigger and expiry stay fixed)."""
    template_changed = any(
        [
            agent is not None,
            title is not None,
            body is not None,
            kind is not None,
            runner is not None,
            recipe is not None,
            peer is not None,
            clear_peer,
            gap_finder is not None,
            clear_gap_finder,
            roundtable is not None,
            clear_roundtable,
            acceptance is not None,
            clear_acceptance,
            skill is not None,
            clear_skills,
        ]
    )
    if not template_changed and max_firings is None:
        raise ClientError("Provide at least one template field or --max-firings to update.")

    with MarkovClient() as client:
        current = client.get(_rule_path(rule_id))
        payload: dict[str, Any] = {}
        if template_changed:
            cur_ver = current.get("current_version") or {}
            template = dict(cur_ver.get("template") or {})
            state = client.get(f"/workspaces/{quote(current['workspace_id'], safe='')}")
            principals = state["principals"]
            if agent is not None:
                template["target_id"] = _resolve_agent(principals, agent)
            if title is not None:
                template["title"] = title
            if body is not None:
                template["body"] = body
            if kind is not None:
                template["kind"] = kind
                if kind == "experiment":
                    template["skill_ids"] = []
                    template["peer_agent_id"] = None
                    template["gap_finder_agent_id"] = None
                    template["roundtable_agent_ids"] = []
                else:
                    template["runner_id"] = None
                    template["recipe_id"] = None
            if runner is not None:
                template["runner_id"] = runner
            if recipe is not None:
                template["recipe_id"] = recipe
            if clear_peer:
                template["peer_agent_id"] = None
            elif peer is not None:
                template["peer_agent_id"] = _resolve_agent(principals, peer)
                template["roundtable_agent_ids"] = []
            if clear_gap_finder:
                template["gap_finder_agent_id"] = None
            elif gap_finder is not None:
                template["gap_finder_agent_id"] = _resolve_agent(principals, gap_finder)
            if clear_roundtable:
                template["roundtable_agent_ids"] = []
            elif roundtable is not None:
                template["roundtable_agent_ids"] = [
                    _resolve_agent(principals, item) for item in roundtable
                ]
                template["peer_agent_id"] = None
            if clear_acceptance:
                template["acceptance_criteria"] = []
            elif acceptance is not None:
                template["acceptance_criteria"] = acceptance
            if clear_skills:
                template["skill_ids"] = []
            elif skill is not None:
                template["skill_ids"] = _resolve_skills(
                    client, state["workspace"]["project_id"], skill
                )
            payload["template"] = template
        if max_firings is not None:
            payload["max_firings"] = max_firings
        output(
            client.call(
                "PATCH",
                _rule_path(rule_id),
                payload,
                headers={"If-Match": str(current["version"])},
            )
        )


@app.command("pause")
def pause_rule(
    rule_id: Annotated[str, typer.Argument(help="Standing request ID.")],
    reason: Annotated[str, typer.Option("--reason", help="Optional reason for pausing.")] = "",
) -> None:
    """Pause an active standing request."""
    with MarkovClient() as client:
        output(client.post(_rule_path(rule_id) + "/pause", {"reason": reason}))


@app.command("resume")
def resume_rule(rule_id: Annotated[str, typer.Argument(help="Standing request ID.")]) -> None:
    """Resume a paused standing request (skips events during the paused period)."""
    with MarkovClient() as client:
        output(client.post(_rule_path(rule_id) + "/resume", {}))


@app.command("cancel")
def cancel_rule(rule_id: Annotated[str, typer.Argument(help="Standing request ID.")]) -> None:
    """Cancel a standing request permanently."""
    with MarkovClient() as client:
        output(client.post(_rule_path(rule_id) + "/cancel", {}))
