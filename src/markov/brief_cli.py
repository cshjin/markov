"""`markov brief`: catch up on an exploration from the terminal."""

import json
import time
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.markup import escape

from markov.brief import describe_counts
from markov.client import MarkovClient

console = Console(highlight=False)
# A model summary can take as long as the server's model timeout allows.
SUMMARY_TIMEOUT = 1900.0


def brief(
    workspace_id: Annotated[str, typer.Argument(help="The exploration to catch up on.")],
    since_last: Annotated[
        bool,
        typer.Option("--since-last", help="Also list what others changed since you last looked."),
    ] = False,
    mark_seen: Annotated[
        bool,
        typer.Option("--mark-seen", help="Afterwards, record that you have seen this brief."),
    ] = False,
    summary: Annotated[
        bool,
        typer.Option("--summary", help="Add a cited model summary. It is not evidence."),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of text.")] = False,
) -> None:
    """What is settled, what is open and who owes what, from current records."""
    with MarkovClient() as client:
        query = "?since=last_viewed" if since_last else ""
        data = client.get(f"/workspaces/{workspace_id}/brief{query}")
        model = None
        if summary:
            window = str(data["since"]["after"]) if data.get("since") else None
            model = client.post(
                f"/workspaces/{workspace_id}/brief/summary",
                {"since": window},
                timeout=SUMMARY_TIMEOUT,
            )
        if as_json:
            console.print_json(json.dumps({**data, "model_summary": model}, ensure_ascii=False))
        else:
            render(data, model)
        if mark_seen:
            client.post(f"/workspaces/{workspace_id}/viewed", {"cursor": data["cursor"]})
            if not as_json:  # JSON output stays one parseable document.
                console.print("[dim]Marked as seen.[/dim]")


def when(timestamp: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp)) if timestamp else "never"


def render(data: dict[str, Any], model: dict[str, Any] | None) -> None:
    people = {person["id"]: person for person in data["principals"]}

    def who(principal_id: str | None) -> str:
        person = people.get(principal_id or "")
        return escape(person["name"]) if person else "someone without access"

    exploration = data["exploration"]
    console.print(
        f"[bold]{escape(exploration['title'])}[/bold] · {exploration['status']} · "
        f"{'selected people' if exploration['visibility'] == 'restricted' else 'project members'}"
    )
    console.print(escape(exploration["goal"]))

    console.print("\n[bold]Settled[/bold]")
    checkpoints = data["checkpoints"]
    current, accepted = checkpoints["current"], checkpoints["accepted"]
    if accepted:
        same = current and current["id"] == accepted["id"]
        console.print(
            f"  Accepted{' and current' if same else ''} checkpoint: "
            f"c{accepted['sequence']} · {escape(accepted['title'])}."
        )
    else:
        console.print("  No checkpoint has been accepted.")
    decisions = data["decisions"]
    console.print(f"  Decisions in effect: {decisions['counts']['in_effect']}")
    for decision in decisions["in_effect"][:10]:
        sequence = decision["checkpoint_sequence"]
        console.print(
            f"    - {escape(decision['title'])} "
            f"[dim](c{sequence}, {who(decision['author_id'])}, {decision['id']})[/dim]"
        )
    if decisions["counts"]["superseded"]:
        console.print(f"  Superseded decisions: {decisions['counts']['superseded']}")

    console.print("\n[bold]Open[/bold]")
    if current and (not accepted or current["id"] != accepted["id"]):
        line = (
            f"  Current checkpoint, not accepted: c{current['sequence']} · "
            f"{escape(current['title'])} ({who(current['author_id'])}, "
            f"{when(current['created_at'])})"
        )
        difference = checkpoints["difference"]
        if difference:
            counts = difference["counts"]
            line += (
                f"; {difference['later_checkpoints']} after the accepted one: "
                f"{counts['added']} added, {counts['changed']} changed, "
                f"{counts['not_in_current']} not in it"
            )
        console.print(line + ".")
    elif not current:
        console.print("  No checkpoint has been published.")
    if not data["open_requests"]:
        console.print("  No open requests.")
    elif data["truncated"]["open_requests"]:
        console.print(
            f"  The oldest open requests are listed; {data['totals']['open_requests']} are open."
        )
    for group in data["open_requests"]:
        addressee = group["addressee"]
        console.print(f"  Waiting on {escape(addressee['name'])} (@{addressee['handle']}):")
        for item in group["requests"]:
            # Work for an agent is followed through its task; a question for a person is
            # answered on the request, even when an agent asked it during a task.
            identifier = (
                item["task_id"]
                if addressee["kind"] == "agent" and item["task_id"]
                else item["request_id"]
            )
            console.print(
                f"    - {escape(item['title'])} [dim]({item['status']}, {identifier})[/dim]\n"
                f"      {escape(item['readiness']['summary'])}"
            )
    if data.get("waiting_for"):
        console.print(f"  Waiting for ({len(data['waiting_for'])} standing request(s)):")
        for item in data["waiting_for"]:
            console.print(
                f"    - {escape(item['summary'])} "
                f"[dim]({item['firings_used']}/{item['max_firings']} firings, {item['id']})[/dim]"
            )
    if data["awaiting_review"]:
        shown = len(data["awaiting_review"])
        total = data["totals"]["awaiting_review"]
        console.print(
            f"  Results awaiting review: {total}"
            + (f" (the latest {shown} are listed)" if total > shown else "")
        )
        for item in data["awaiting_review"]:
            reviewers = ", ".join(who(reviewer) for reviewer in item["reviewer_ids"])
            console.print(
                f"    - {escape(item['title'])} [dim]({item['task_id']})[/dim]; "
                f"can review: {reviewers}"
            )
    for item in data.get("open_objections", []):
        console.print(
            f"  [yellow]Objection {item['objection_id']}[/yellow] on {escape(item['task_title'])}: "
            f"{item['severity']} {item['kind'].replace('_', ' ')}, {item['status'] or 'unanswered'}"
            + (", disputed" if item["disputed"] else "")
        )
    for item in data["input_drift"]:
        console.print(
            f"  [yellow]Input drift[/yellow] on {escape(item['title'])}: {escape(item['summary'])}"
        )

    since = data.get("since")
    if since:
        marker = since["marker"]
        heading = (
            "Everything so far (the activity history restarted)"
            if since["reset"]
            else f"Since you last looked ({when(marker['viewed_at'])})"
            if marker
            else "Everything so far (no earlier view recorded)"
        )
        console.print(f"\n[bold]{heading}[/bold]: {since['total']} change(s)")
        if since["counts"]:
            console.print(f"  {describe_counts(since['counts'])}")
        events = since["events"]
    else:
        console.print("\n[bold]Recent activity[/bold]")
        events = data["recent_activity"]
    for event in events[:10]:
        console.print(f"  - {when(event['created_at'])} {escape(event['summary'])}")

    if model:
        console.print(
            f"\n[bold]{escape(model['label'])}[/bold] [dim]({model['model']['name']})[/dim]"
        )
        console.print(escape(model["text"]))
        for citation in model["citations"]:
            console.print(f"  [dim]{citation['ref']}: {escape(citation['label'])}[/dim]")
        if model["rejected_citations"]:
            refs = ", ".join(escape(item["ref"]) for item in model["rejected_citations"])
            console.print(f"  [yellow]Removed citations outside this exploration: {refs}[/yellow]")
