"""An opt-in, reproducible software example; no model call or facility allocation."""

import asyncio
import time
import uuid
from pathlib import Path
from typing import Any

from markov import domain_plugins
from markov.client import ClientError, MarkovClient, config_dir, write_private_json
from markov.config import Settings
from markov.domain_plugins import numerical_environment
from markov.studio_runner import StudioRunner


def create_example(client: MarkovClient, project_id: str) -> dict[str, Any]:
    space = client.post(
        f"/projects/{project_id}/workspaces",
        {
            "title": "Numerical convergence · MarkovStudio example",
            "goal": "Compare explicit-Euler step counts for y'=-y at t=1 against exp(-1). Illustrative software validation, not a team-specific scientific result.",
        },
    )
    prefix = f"/workspaces/{space['id']}/research"
    assert domain_plugins.__file__
    draft = client.post(
        f"/workspaces/{space['id']}/checkpoint-drafts",
        {
            "title": "Installed numerical example source",
            "summary": "Selected installed plugin code, fixed analytic reference, no private conversation or local project files.",
            "files": [
                {
                    "path": "installed/decay-euler.py",
                    "kind": "code",
                    "content": Path(domain_plugins.__file__).read_text(encoding="utf-8"),
                }
            ],
        },
    )
    checkpoint = client.post(
        f"/checkpoint-drafts/{draft['draft']['id']}/publish",
        {"manifest_sha256": draft["draft"]["manifest_sha256"]},
    )

    def publish(key: str, title: str, content: dict[str, Any]) -> dict[str, Any]:
        return client.post(
            prefix + "/publications", {"key": key, "title": title, "content": content}
        )

    contract = publish(
        "decay-contract",
        "Installed explicit-Euler contract",
        {
            "type": "contract",
            "plugin": "decay-euler-v1",
            "validator": "decay-euler-v1",
            "description": "Integrate dimensionless exponential decay with 1–1,000,000 explicit Euler steps, rate*time/steps <= 1; compare the final value to the exact exponential. This is a software acceptance example only.",
        },
    )
    problem = publish(
        "decay-at-one",
        "Dimensionless decay at t=1",
        {
            "type": "problem",
            "definition": {"rate": 1, "time": 1, "initial": 1},
            "unit_system": "dimensionless",
            "comparison_key": "decay:y(1):y0=1:rate=1",
        },
    )
    error = publish(
        "absolute-error",
        "Absolute error",
        {
            "type": "metric",
            "unit": "1",
            "direction": "minimize",
            "definition": "abs(y_numeric - initial*exp(-rate*time))",
            "reference": "Analytic solution initial*exp(-rate*time), not a learned reference.",
            "implementation": "absolute-error-decay-v1",
        },
    )
    cost = publish(
        "euler-steps",
        "Integration steps",
        {
            "type": "metric",
            "unit": "steps",
            "direction": "minimize",
            "definition": "The exact number of explicit Euler integration updates.",
            "reference": "Frozen candidate.steps",
            "implementation": "euler-step-count-v1",
        },
    )
    specs = []
    for steps in (10, 100, 1000):
        candidate = publish(
            f"euler-{steps}",
            f"Euler · {steps} steps",
            {
                "type": "candidate",
                "problem_id": problem["id"],
                "method": "explicit-euler",
                "configuration": {"steps": steps},
            },
        )
        specs.append(
            publish(
                f"decay-spec-{steps}",
                f"Decay with {steps} steps",
                {
                    "type": "spec",
                    "contract_id": contract["id"],
                    "problem_id": problem["id"],
                    "candidate_id": candidate["id"],
                    "metric_ids": [error["id"], cost["id"]],
                    "metric_bindings": {"absolute_error": error["id"], "steps": cost["id"]},
                    "checkpoint_id": checkpoint["id"],
                    "environment": numerical_environment(),
                },
            )
        )
    return {
        "workspace": space,
        "checkpoint": checkpoint,
        "definitions_to_confirm": [contract, problem, error, cost],
        "specs": specs,
        "error_metric_id": error["id"],
        "cost_metric_id": cost["id"],
        "url": f"{client.url}/explorations/{space['id']}?tab=research",
    }


def execute_local_example(
    client: MarkovClient, example: dict[str, Any], root: Path, profile_path: Path | None = None
) -> dict[str, Any]:
    root = root.resolve(strict=True)
    if not root.is_dir() or root in {Path.home().resolve(), Path(root.anchor)}:
        raise ClientError(
            "Choose a specific project directory for the illustrative local working copy."
        )
    space = example["workspace"]
    profile_path = profile_path or config_dir() / f"studio-example-{space['id']}.json"
    if profile_path.exists():
        raise ClientError("Choose a new profile path; existing runner credentials are preserved.")
    for definition in example["definitions_to_confirm"]:
        client.post(
            f"/research/publications/{definition['id']}/confirm",
            {
                "sha256": definition["sha256"],
                "note": "Operator explicitly opted into the supplied analytic software example. This confirms only the illustrative decay model.",
            },
        )
    agent = client.post(
        "/agents",
        {
            "project_id": space["project_id"],
            "name": "Numerical example runner",
            "handle": f"numerical-{space['id'][:10]}",
            "execution_mode": "connector",
        },
    )
    enrollment = client.post(f"/agents/{agent['id']}/enrollments")
    enrolled = client.post(
        "/runners/enroll",
        {
            "enrollment_token": enrollment["enrollment_token"],
            "name": "Installed numerical example",
            "platform": "Local Python",
            "adapter": "science",
        },
    )
    opaque = uuid.uuid4().hex
    copy = client.post(
        "/working-copies",
        {
            "runner_id": enrolled["runner"]["id"],
            "opaque_ref": opaque,
            "label": "Illustrative numerical working copy",
        },
    )
    profile = {
        "url": client.url,
        "runner_id": enrolled["runner"]["id"],
        "token": enrolled["token"],
        "adapter": "science",
        "working_copies": {opaque: str(root)},
    }
    write_private_json(profile_path, profile)
    scope = {
        "workspace_id": space["id"],
        "working_copy_id": copy["id"],
        "actions": ["local_compute", "publish_result"],
        "expires_at": time.time() + 3600,
    }
    preview = client.post("/pairings/preview", scope)
    pairing = client.post("/pairings", {**scope, "manifest_sha256": preview["manifest_sha256"]})
    prefix = f"/workspaces/{space['id']}/research"
    plan = client.post(
        prefix + "/campaigns",
        {
            "title": "Three bounded numerical integrations",
            "pairing_id": pairing["id"],
            "runs": [
                {"spec_id": spec["id"], "estimates": {"cpu_seconds": 1}}
                for spec in example["specs"]
            ],
            "budget_limits": {"cpu_seconds": 10},
            "expires_at": time.time() + 1800,
        },
    )
    plan = client.post(
        f"/research/campaigns/{plan['id']}/approve", {"manifest_sha256": plan["manifest_sha256"]}
    )
    for _ in example["specs"]:
        asyncio.run(
            StudioRunner(profile, Settings(_env_file=None, embedded_worker=False)).run(once=True)
        )
    plan = client.get(f"/research/campaigns/{plan['id']}")
    results = [run["result_id"] for run in plan["runs"]]
    if not all(results):
        raise ClientError(
            "The numerical campaign is incomplete. Inspect its actual state in the browser; it was not rerun."
        )
    figures = []
    for chart in ("scatter", "line"):
        data = {
            "key": f"decay-{chart}",
            "title": f"Error vs integration cost · {chart}",
            "chart": chart,
            "result_ids": results,
            "x_metric_id": example["cost_metric_id"],
            "y_metric_id": example["error_metric_id"],
            "y_scale": "log",
        }
        preview = client.post(prefix + "/figures/preview", data)
        figures.append(
            client.post(
                prefix + "/figures", {**data, "manifest_sha256": preview["manifest_sha256"]}
            )
        )
    data = {
        "key": "numerical-handoff",
        "title": "Numerical example ready for collaborator review",
        "publication_ids": [*results, *[f["id"] for f in figures]],
        "campaign_ids": [plan["id"]],
        "evaluation_rules": "Analytic decay checks only. Owner-managed numerical execution; no independent reproduction or human acceptance.",
        "open_questions": [
            "Which real scientific code and metrics should replace this illustrative example?",
            "Inspect the points, leave an annotation and request agent analysis.",
        ],
    }
    preview = client.post(prefix + "/checkpoints/preview", data)
    checkpoint = client.post(
        prefix + "/checkpoints", {**data, "manifest_sha256": preview["manifest_sha256"]}
    )
    return {
        "workspace_id": space["id"],
        "url": example["url"],
        "campaign_id": plan["id"],
        "result_ids": results,
        "figure_ids": [f["id"] for f in figures],
        "research_checkpoint_id": checkpoint["id"],
        "runner_profile": str(profile_path),
        "budgets": plan["budgets"],
        "human_acceptance": "pending",
        "facility_used": False,
    }
