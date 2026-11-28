"""Human CLI workflows over the same research API as the browser."""

import json
import time
import uuid
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

import typer
from rich.console import Console

from markov.client import (
    ClientError,
    MarkovClient,
    config_dir,
    read_private_json,
    write_private_json,
)
from markov.domain_plugins import numerical_environment
from markov.facility_runner import FacilityRunner
from markov.research_example import create_example, execute_local_example
from markov.security import canonical_hash
from markov.slurm_adapter import SlurmAdapter
from markov.studio_schemas import (
    AnnotationCreate,
    CampaignCreate,
    FigureCreate,
    PublicationCreate,
    ResearchCheckpointCreate,
    ResearchDecisionCreate,
    RunImport,
)

app = typer.Typer(
    no_args_is_help=True,
    help="MarkovStudio: versioned research, local pairing and bounded compute.",
)
console = Console(highlight=False)


def output(value: Any) -> None:
    console.print_json(json.dumps(value, ensure_ascii=False))


def read_payload(path: Path) -> dict[str, Any]:
    if path.stat().st_size > 512000:
        raise ClientError("A research command payload is limited to 512 KB.")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ClientError("Expected a JSON object.")
    return data


def consent(yes: bool, prompt: str) -> None:
    if not yes and not typer.confirm(prompt):
        raise typer.Exit()


@app.command("list")
def list_state(workspace: str) -> None:
    """List the same scientific objects, runs, budgets and pairings shown in the browser."""
    with MarkovClient() as client:
        output(
            {
                key: client.get(f"/workspaces/{workspace}/research/{key}")
                for key in ("publications", "runs", "campaigns", "facility-jobs")
            }
        )


@app.command("inspect")
def inspect(publication_id: str) -> None:
    with MarkovClient() as client:
        output(client.get(f"/research/publications/{publication_id}"))


@app.command("publish")
def publish(workspace: str, file: Path) -> None:
    """Publish typed contract/problem/candidate/metric/spec JSON; changes create new versions."""
    data = PublicationCreate.model_validate(read_payload(file))
    with MarkovClient() as client:
        output(client.post(f"/workspaces/{workspace}/research/publications", data.model_dump()))


@app.command("confirm")
def confirm(publication_id: str, note: Annotated[str, typer.Option()], yes: bool = False) -> None:
    """Human confirmation of an exact scientific definition, separate from result acceptance."""
    with MarkovClient() as client:
        publication = client.get(f"/research/publications/{publication_id}")
        output(publication)
        consent(yes, "Confirm the applicability of this exact scientific definition?")
        output(
            client.post(
                f"/research/publications/{publication_id}/confirm",
                {"sha256": publication["sha256"], "note": note},
            )
        )


@app.command("environment")
def environment() -> None:
    """Print this installed numerical plugin's actual code/runtime fingerprint."""
    output(numerical_environment())


@app.command("register-copy")
def register_copy(
    root: Annotated[Path, typer.Option()],
    label: Annotated[str, typer.Option()],
    profile: Path | None = None,
    opaque_ref: str | None = None,
) -> None:
    """Bind a local path privately; only its opaque reference and label are published."""
    target = profile or config_dir() / "runner.json"
    saved = read_private_json(target)
    if not saved:
        raise ClientError("Enroll this endpoint first.")
    root = root.resolve(strict=True)
    if not root.is_dir() or root in {Path.home().resolve(), Path(root.anchor)}:
        raise ClientError("Choose a specific project directory, not home or a filesystem root.")
    opaque_ref = opaque_ref or uuid.uuid4().hex
    copies = dict(saved.get("working_copies", {}))
    if opaque_ref in copies and copies[opaque_ref] != str(root):
        raise ClientError("Use a new opaque reference when changing the local directory.")
    with MarkovClient(url=saved["url"]) as client:
        registered = client.post(
            "/working-copies",
            {"runner_id": saved["runner_id"], "opaque_ref": opaque_ref, "label": label},
        )
    copies[opaque_ref] = str(root)
    write_private_json(target, {**saved, "working_copies": copies})
    output(registered)


@app.command("pair")
def pair(
    workspace: str,
    working_copy: str,
    action: Annotated[list[str], typer.Option("--action")],
    hours: float = 1,
    yes: bool = False,
) -> None:
    with MarkovClient() as client:
        data = {
            "workspace_id": workspace,
            "working_copy_id": working_copy,
            "actions": action,
            "expires_at": time.time() + hours * 3600,
        }
        preview = client.post("/pairings/preview", data)
        output(preview)
        consent(yes, "Authorize this exact pairing scope and expiry?")
        output(client.post("/pairings", {**data, "manifest_sha256": preview["manifest_sha256"]}))


@app.command("pairing")
def pairing_control(workspace: str, pairing_id: str, action: str) -> None:
    if action not in {"pause", "resume", "revoke"}:
        raise ClientError("Choose pause, resume or revoke.")
    with MarkovClient() as client:
        pairing = next(
            (p for p in client.get(f"/workspaces/{workspace}/pairings") if p["id"] == pairing_id),
            None,
        )
        if not pairing:
            raise ClientError("Pairing is unavailable in this research space.")
        output(
            client.call(
                "POST",
                f"/pairings/{pairing_id}/{action}",
                {},
                headers={"If-Match": str(pairing["version"])},
            )
        )


@app.command("plan")
def plan(workspace: str, file: Path) -> None:
    data = CampaignCreate.model_validate(read_payload(file))
    with MarkovClient() as client:
        output(client.post(f"/workspaces/{workspace}/research/campaigns", data.model_dump()))


@app.command("approve")
def approve(campaign_id: str, yes: bool = False) -> None:
    with MarkovClient() as client:
        campaign = client.get(f"/research/campaigns/{campaign_id}")
        output(campaign)
        consent(yes, "Approve this exact finite compute plan, identity and resource budget?")
        output(
            client.post(
                f"/research/campaigns/{campaign_id}/approve",
                {"manifest_sha256": campaign["manifest_sha256"]},
            )
        )


@app.command("campaign")
def campaign_control(campaign_id: str, action: str = "status") -> None:
    with MarkovClient() as client:
        campaign = client.get(f"/research/campaigns/{campaign_id}")
        if action == "status":
            output(campaign)
        elif action in {"pause", "resume", "stop"}:
            output(
                client.call(
                    "POST",
                    f"/research/campaigns/{campaign_id}/{action}",
                    {},
                    headers={"If-Match": str(campaign["version"])},
                )
            )
        else:
            raise ClientError("Choose status, pause, resume or stop.")


@app.command("import-result")
def import_result(
    workspace: str, spec: str, file: Path, title: str = "Imported result", key: str | None = None
) -> None:
    data = RunImport.model_validate(read_payload(file))
    with MarkovClient() as client:
        run = client.post(
            f"/workspaces/{workspace}/research/runs",
            {"spec_id": spec, "title": title},
            key=key or uuid.uuid4().hex,
        )
        output(
            client.call(
                "POST",
                f"/research/runs/{run['id']}/imports",
                data.model_dump(),
                headers={"If-Match": str(run["version"])},
            )
        )


@app.command("figure")
def figure(workspace: str, file: Path, yes: bool = False) -> None:
    data = FigureCreate.model_validate(read_payload(file)).model_dump()
    with MarkovClient() as client:
        route = f"/workspaces/{workspace}/research/figures"
        preview = client.post(route + "/preview", data)
        output(preview)
        consent(yes, "Publish this immutable comparison and its exclusion summary?")
        output(client.post(route, {**data, "manifest_sha256": preview["manifest_sha256"]}))


@app.command("annotate")
def annotate(figure_id: str, file: Path, key: str | None = None) -> None:
    data = AnnotationCreate.model_validate(read_payload(file))
    with MarkovClient() as client:
        output(
            client.post(
                f"/research/figures/{figure_id}/annotations",
                data.model_dump(),
                key=key or uuid.uuid4().hex,
            )
        )


@app.command("ask")
def ask(
    workspace: str,
    agent: str,
    question: str,
    publication: Annotated[
        list[str] | None,
        typer.Option(
            "--publication", help="Freeze this figure, result or definition into the request."
        ),
    ] = None,
    annotation: str | None = None,
    key: str | None = None,
    wait: bool = False,
) -> None:
    """Ask an agent about exact research evidence; --wait prints the answer."""
    from markov.cli import wait_task

    with MarkovClient() as client:
        result = client.ask(
            workspace,
            agent,
            question,
            key=key or uuid.uuid4().hex,
            research_publication_ids=publication,
            source_annotation_id=annotation,
        )
        task = result["task"]
        console.print(
            f"[green]Handed off[/green] → task {task['id']} · c{task['checkpoint_sequence']} · {task['status']}"
        )
        if wait:
            wait_task(client, task["id"])
        else:
            output(result)


@app.command("decision")
def decision(workspace: str, file: Path, yes: bool = False) -> None:
    data = ResearchDecisionCreate.model_validate(read_payload(file))
    output(data.model_dump())
    consent(yes, "Record this choice as your version-bound research decision?")
    with MarkovClient() as client:
        output(client.post(f"/workspaces/{workspace}/research/decisions", data.model_dump()))


@app.command("checkpoint")
def checkpoint(workspace: str, file: Path, yes: bool = False) -> None:
    data = ResearchCheckpointCreate.model_validate(read_payload(file)).model_dump()
    with MarkovClient() as client:
        route = f"/workspaces/{workspace}/research/checkpoints"
        preview = client.post(route + "/preview", data)
        output(preview)
        consent(yes, "Publish this resumable research state to the current audience?")
        output(client.post(route, {**data, "manifest_sha256": preview["manifest_sha256"]}))


@app.command("events")
def events(workspace: str, after: str | None = None) -> None:
    with MarkovClient() as client:
        output(
            client.get(
                f"/workspaces/{workspace}/events"
                + (f"?after={quote(after, safe='')}" if after else "")
            )
        )


@app.command("facility-profile")
def facility_profile(definition: Path, out: Path) -> None:
    """Fingerprint a locally reviewed argv/staging profile. Does not contact Slurm."""
    data = read_payload(definition)
    data["stage_root"] = str(Path(data["stage_root"]).resolve(strict=True))
    data["profile"]["execution_profile_sha256"] = canonical_hash(
        {"argv": data["argv"], "stage_root": data["stage_root"]}
    )
    adapter = SlurmAdapter(data)
    if out.exists():
        raise ClientError("Choose a new output file to preserve the existing reviewed profile.")
    write_private_json(out, data)
    output({"public_profile": adapter.profile, "private_definition": str(out)})


@app.command("facility-monitor")
def facility_monitor(
    profile: Path | None = None,
    allow_submit: bool = False,
    once: bool = False,
    poll_seconds: Annotated[int, typer.Option(min=10, max=3600)] = 30,
) -> None:
    """Monitor as the enrolled owner. --allow-submit additionally processes approved submissions."""
    saved = read_private_json(profile or config_dir() / "runner.json")
    definitions = saved.get("facility_definitions", [])
    if not saved or not definitions:
        raise ClientError("Enroll a Slurm runner with a reviewed facility definition first.")
    monitor = FacilityRunner(saved, {d["profile"]["id"]: SlurmAdapter(d) for d in definitions})
    try:
        while True:
            output(monitor.tick(allow_submit=allow_submit))
            if once:
                return
            time.sleep(poll_seconds)
    finally:
        monitor.close()


@app.command("facility-cancel")
def facility_cancel(job_id: str, yes: bool = False) -> None:
    with MarkovClient() as client:
        job = client.get(f"/research/facility-jobs/{job_id}")
        output(job)
        consent(yes, "Request cancellation of this exact facility job?")
        output(
            client.call(
                "POST",
                f"/research/facility-jobs/{job_id}/cancel-requests",
                {},
                headers={"If-Match": str(job["version"])},
            )
        )


@app.command("reconcile")
def reconcile(
    identifier: str,
    note: Annotated[str, typer.Option()],
    outcome: str = "failed",
    facility: bool = False,
) -> None:
    if outcome not in {"failed", "cancelled"}:
        raise ClientError("Outcome must be failed or cancelled, based on observed evidence.")
    with MarkovClient() as client:
        route = f"/research/{'facility-jobs' if facility else 'runs'}/{identifier}"
        item = client.get(route)
        output(
            client.call(
                "POST",
                route + "/reconcile",
                {"outcome": outcome, "note": note},
                headers={"If-Match": str(item["version"])},
            )
        )


@app.command("example")
def example(
    project: Annotated[str, typer.Option()],
    execute_local: bool = False,
    root: Path = Path("."),
    profile: Path | None = None,
    yes: bool = False,
) -> None:
    """Publish an illustrative analytic study; optionally approve and run three tiny local integrations."""
    consent(
        yes,
        "Publish installed example source/definitions"
        + (
            ", confirm the analytic example, approve ten CPU-seconds and execute three local integrations?"
            if execute_local
            else "?"
        ),
    )
    with MarkovClient() as client:
        prepared = create_example(client, project)
        if execute_local:
            output(execute_local_example(client, prepared, root, profile))
        else:
            output(
                {
                    "workspace_id": prepared["workspace"]["id"],
                    "url": prepared["url"],
                    "definitions_to_confirm": [p["id"] for p in prepared["definitions_to_confirm"]],
                    "spec_ids": [p["id"] for p in prepared["specs"]],
                    "execution": "not_requested",
                }
            )
