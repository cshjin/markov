"""Logical runs and immutable results, separate from tasks and scheduler jobs."""

import json
import math
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.db import persist
from markov.errors import Problem, conflict
from markov.events import emit
from markov.models import ArtifactVersion, ResearchPublication, ResearchRun, RunAttempt
from markov.policy import research_access, workspace_access
from markov.research import publication_ref, publish
from markov.security import canonical_hash, sha256
from markov.studio_schemas import RunCreate, RunOutput
from markov.tasks import scope_fields
from markov.views import record

UNCERTAIN = {"running", "cancellation_requested", "reconciliation_required"}


def create_run(db: Session, user_id: str, space_id: str, data: RunCreate, key: str) -> ResearchRun:
    space = workspace_access(db, user_id, space_id)
    spec = research_access(db, user_id, data.spec_id, workspace_id=space.id, kind="spec")
    digest = canonical_hash({"workspace_id": space.id, **data.model_dump()})
    existing = db.scalar(
        select(ResearchRun).where(
            ResearchRun.requester_id == user_id, ResearchRun.idempotency_key == key
        )
    )
    if existing:
        if existing.payload_sha256 != digest:
            raise conflict("This run idempotency key already names different inputs.")
        return existing
    run = persist(
        db,
        ResearchRun(
            **scope_fields(space),
            spec_id=spec.id,
            requester_id=user_id,
            title=data.title,
            idempotency_key=key,
            payload_sha256=digest,
        ),
    )
    emit(
        db,
        space,
        "research.run.planned",
        f"Planned run: {data.title}",
        user_id,
        refs={"run_id": run.id, "spec_id": spec.id},
    )
    return run


def start_attempt(
    db: Session,
    run: ResearchRun,
    *,
    reason: str,
    origin: str,
    runner_id: str | None = None,
    pairing_id: str | None = None,
    lease_seconds: int | None = None,
) -> RunAttempt:
    if run.status in UNCERTAIN:
        raise Problem(
            409, "OUTCOME_UNCERTAIN", "Reconcile the current attempt before starting another."
        )
    run.epoch += 1
    attempt = persist(
        db,
        RunAttempt(
            tenant_id=run.tenant_id,
            project_id=run.project_id,
            workspace_id=run.workspace_id,
            run_id=run.id,
            spec_id=run.spec_id,
            epoch=run.epoch,
            reason=reason,
            origin=origin,
            runner_id=runner_id,
            pairing_id=pairing_id,
            lease_expires_at=time.time() + lease_seconds if lease_seconds else None,
        ),
    )
    run.status = "running"
    run.current_attempt_id = attempt.id
    run.version += 1
    return attempt


def parse_metrics(
    raw_output: str | None, metric_ids: list[str]
) -> tuple[dict[str, float | None], str, str, list[str]]:
    metrics: dict[str, float | None] = dict.fromkeys(metric_ids)
    if raw_output is None:
        return metrics, "not_attempted", "unchecked", ["Required result.json was not collected."]
    try:
        document = json.loads(raw_output)
        supplied = document["metrics"]
        if not isinstance(supplied, dict) or set(supplied) - set(metric_ids):
            raise ValueError("Output metric identifiers differ from the frozen definitions.")
        for key in metric_ids:
            value = supplied.get(key)
            if value is not None and (type(value) not in {int, float} or not math.isfinite(value)):
                raise ValueError("Metrics must be finite numeric values or explicit nulls.")
            metrics[key] = value
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        return (
            dict.fromkeys(metric_ids),
            "failed",
            "unchecked",
            ["Unable to parse the frozen JSON metric contract."],
        )
    missing = [key for key, value in metrics.items() if value is None]
    if missing:
        return metrics, "parsed", "invalid", ["Missing required metrics: " + ", ".join(missing)]
    return (
        metrics,
        "parsed",
        "needs_review",
        ["Finite metrics alone do not establish scientific validity."],
    )


def finish_attempt(
    db: Session,
    run: ResearchRun,
    attempt: RunAttempt,
    data: RunOutput,
    user_id: str,
    *,
    validator_result: tuple[str, list[str]] | None = None,
) -> ResearchPublication:
    digest = canonical_hash(data.model_dump())
    if attempt.result_id:
        if attempt.result_sha256 != digest:
            raise conflict(
                "This attempt already published different output; create a new attempt or specification."
            )
        return research_access(
            db, user_id, attempt.result_id, workspace_id=run.workspace_id, kind="result"
        )
    if run.current_attempt_id != attempt.id or run.epoch != attempt.epoch:
        raise conflict("A superseded attempt cannot publish a result.")
    space = workspace_access(db, user_id, run.workspace_id)
    spec = research_access(db, user_id, run.spec_id, workspace_id=space.id, kind="spec")
    contract = research_access(
        db, user_id, spec.content["contract_id"], workspace_id=space.id, kind="contract"
    )
    metrics, parse_status, validity, notes = parse_metrics(
        data.raw_output, spec.content["metric_ids"]
    )
    if validator_result and parse_status == "parsed" and validity != "invalid":
        validity, notes = validator_result
    if data.execution_status != "completed" or data.exit_code not in {None, 0}:
        validity = "invalid" if parse_status == "parsed" else "unchecked"
        notes.append("Execution was not reported as successfully completed.")
    environment_matches = data.environment.model_dump() == spec.content["environment"]
    if not environment_matches:
        validity = "invalid"
        notes.append(
            "The observed environment differs from the frozen specification; create a new spec for comparison."
        )
    artifact = None
    if data.raw_output is not None:
        artifact = persist(
            db,
            ArtifactVersion(
                **scope_fields(space),
                path=f"research/{run.id}/{attempt.id}/result.json",
                kind="data",
                content=data.raw_output,
                sha256=sha256(data.raw_output),
                size=len(data.raw_output.encode("utf-8")),
            ),
        )
    attempt.execution_status = data.execution_status
    attempt.collection_status = "collected" if artifact else "missing"
    attempt.parse_status = parse_status
    attempt.validity_status = validity
    attempt.finished_at = time.time()
    content = {
        "type": "result",
        "run_id": run.id,
        "attempt_id": attempt.id,
        "spec_id": spec.id,
        "origin": attempt.origin,
        "runner_id": attempt.runner_id,
        "execution_status": attempt.execution_status,
        "collection_status": attempt.collection_status,
        "parse_status": parse_status,
        "validity_status": validity,
        "review_status_at_publication": "unreviewed",
        "reproduction": "not_independently_reproduced",
        "metrics": metrics,
        "parser": contract.content["parser"],
        "validator": contract.content["validator"],
        "validation_method": contract.content["validator"]
        if validator_result
        else "basic_finite_metrics_only",
        "raw_artifact_id": artifact.id if artifact else None,
        "raw_sha256": artifact.sha256 if artifact else None,
        "exit_code": data.exit_code,
        "environment": data.environment.model_dump(),
        "environment_matches": environment_matches,
        "usage": data.usage,
        "notes": notes,
        "uploader_note": data.note,
    }
    publication = publish(
        db,
        space,
        user_id,
        kind="result",
        key=f"run-{run.id}-attempt-{attempt.epoch}",
        title=run.title,
        content=content,
        refs=[publication_ref(spec)],
    )
    attempt.result_id = publication.id
    attempt.result_sha256 = digest
    run.result_id = publication.id
    run.status = "reconciliation_required" if data.execution_status == "unknown" else "finished"
    run.version += 1
    from markov.campaigns import settle_reservation

    settle_reservation(db, run, data.usage)
    emit(
        db,
        space,
        "research.result.collected",
        f"Result recorded: {run.title}",
        attempt.runner_id or user_id,
        actor_kind="runner" if attempt.runner_id else "human",
        on_behalf_of=user_id,
        refs={
            "run_id": run.id,
            "attempt_id": attempt.id,
            "result_id": publication.id,
            "execution_status": attempt.execution_status,
            "validity_status": validity,
        },
    )
    return publication


def run_view(db: Session, run: ResearchRun) -> dict[str, Any]:
    attempts = list(
        db.scalars(select(RunAttempt).where(RunAttempt.run_id == run.id).order_by(RunAttempt.epoch))
    )
    current = next((a for a in attempts if a.id == run.current_attempt_id), None)
    expired = bool(
        current
        and current.execution_status == "running"
        and not current.result_id
        and current.lease_expires_at is not None
        and current.lease_expires_at < time.time()
    )
    return {
        **record(run),
        "lease_expired": expired,
        "status": "reconciliation_required" if expired else run.status,
        "attempts": [record(a) for a in attempts],
    }
