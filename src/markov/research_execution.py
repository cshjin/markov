"""Paired scientific execution: campaign -> pairing -> runner -> run lock order."""

import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.campaigns import check_plan, stop_reason
from markov.config import Settings
from markov.domain_plugins import plugin_for
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import (
    BudgetReservation,
    Campaign,
    Pairing,
    ResearchRun,
    RunAttempt,
    Runner,
    WorkingCopy,
    Workspace,
)
from markov.policy import (
    active_runner,
    campaign_access,
    pairing_access,
    research_access,
    run_access,
    workspace_access,
)
from markov.research_runs import UNCERTAIN, finish_attempt, run_view, start_attempt
from markov.security import canonical_hash
from markov.studio_schemas import PairedRunOutput
from markov.views import record


def experiment_package(db: Session, user_id: str, run: ResearchRun) -> dict[str, Any]:
    spec = research_access(db, user_id, run.spec_id, workspace_id=run.workspace_id, kind="spec")
    package: dict[str, Any] = {"spec": record(spec)}
    for kind in ("contract", "problem", "candidate"):
        package[kind] = record(
            research_access(
                db, user_id, spec.content[f"{kind}_id"], workspace_id=run.workspace_id, kind=kind
            )
        )
    package["metrics"] = [
        record(research_access(db, user_id, mid, workspace_id=run.workspace_id, kind="metric"))
        for mid in spec.content["metric_ids"]
    ]
    return package


def expire_run_leases(db: Session) -> None:
    now = time.time()
    rows = list(
        db.execute(
            select(
                RunAttempt.id,
                RunAttempt.run_id,
                BudgetReservation.campaign_id,
            )
            .outerjoin(BudgetReservation, BudgetReservation.run_id == RunAttempt.run_id)
            .where(
                RunAttempt.lease_expires_at < now,
                RunAttempt.execution_status == "running",
                RunAttempt.result_id.is_(None),
            )
            .order_by(RunAttempt.id)
        )
    )
    if not rows:
        return

    # Lock all affected campaigns in deterministic Campaign.id ASC order BEFORE any
    # ResearchRun or RunAttempt lock, matching governance's Campaign.id ASC order.
    campaign_ids = sorted({row.campaign_id for row in rows if row.campaign_id is not None})
    if campaign_ids:
        list(
            db.scalars(
                select(Campaign)
                .where(Campaign.id.in_(campaign_ids))
                .order_by(Campaign.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )

    run_ids = sorted({row.run_id for row in rows})
    locked_runs = {
        run.id: run
        for run in db.scalars(
            select(ResearchRun)
            .where(ResearchRun.id.in_(run_ids))
            .order_by(ResearchRun.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }

    attempt_ids = sorted({row.id for row in rows})
    for attempt in db.scalars(
        select(RunAttempt)
        .where(RunAttempt.id.in_(attempt_ids))
        .order_by(RunAttempt.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ):
        run = locked_runs.get(attempt.run_id)
        if (
            not run
            or run.current_attempt_id != attempt.id
            or attempt.execution_status != "running"
            or (attempt.lease_expires_at or 0) >= time.time()
        ):
            continue
        attempt.execution_status = "unknown"
        run.status = "reconciliation_required"
        run.version += 1
        space = db.get(Workspace, run.workspace_id)
        assert space
        emit(
            db,
            space,
            "research.run.outcome_uncertain",
            "Execution lease expired; reconcile before retrying",
            attempt.runner_id or run.requester_id,
            actor_kind="runner" if attempt.runner_id else "human",
            on_behalf_of=run.requester_id,
            refs={"run_id": run.id, "attempt_id": attempt.id},
        )


def _select_research_campaign_id(db: Session, runner: Runner) -> str | None:
    """Pick one active campaign for this runner, skipping stale pairings when a valid one exists."""
    has_ready_run = (
        select(BudgetReservation.id)
        .join(ResearchRun, ResearchRun.id == BudgetReservation.run_id)
        .where(
            BudgetReservation.campaign_id == Campaign.id,
            ResearchRun.status == "ready",
        )
        .exists()
    )
    rows = list(
        db.execute(
            select(
                Campaign.id,
                Campaign.pairing_id,
                Campaign.manifest,
            )
            .where(
                Campaign.owner_id == runner.owner_id,
                Campaign.status == "active",
                Campaign.manifest["runner_id"].as_string() == runner.id,
                has_ready_run,
            )
            .order_by(Campaign.created_at, Campaign.id)
        )
    )
    if not rows:
        return None
    first_id: str | None = None
    now = time.time()
    for row in rows:
        if first_id is None:
            first_id = str(row.id)
        pairing = db.get(Pairing, row.pairing_id)
        manifest = row.manifest if isinstance(row.manifest, dict) else {}
        if (
            pairing is not None
            and pairing.status == "active"
            and pairing.expires_at > now
            and pairing.version == manifest.get("pairing_version")
            and pairing.manifest_sha256 == manifest.get("pairing_sha256")
        ):
            return str(row.id)
    return first_id


def claim_research_run(db: Session, runner: Runner, config: Settings) -> dict[str, Any]:
    if runner.adapter != "science":
        raise Problem(
            422, "CAPABILITY_UNAVAILABLE", "This endpoint requires an enrolled science runner."
        )
    # One campaign per claim transaction avoids holding a runner lock while moving
    # to another campaign (and deadlocking an opposing claim).
    selected = _select_research_campaign_id(db, runner)
    campaign_ids = [selected] if selected else []
    for campaign_id in campaign_ids:
        campaign = campaign_access(db, runner.owner_id, campaign_id, lock=True)
        if campaign.manifest["runner_id"] != runner.id:
            continue
        if stop_reason(db, campaign):
            return {
                "run": None,
                "blocked": {
                    "campaign_id": campaign.id,
                    "code": "CAMPAIGN_STOPPED",
                    "message": stop_reason(db, campaign),
                },
            }
        try:
            check_plan(db, campaign)
        except Problem as error:
            return {
                "run": None,
                "blocked": {
                    "campaign_id": campaign.id,
                    "code": error.code,
                    "message": error.message,
                },
            }
        db.refresh(runner, with_for_update=True)
        active_runner(db, runner.owner_id, runner.id)
        if db.scalar(
            select(RunAttempt.id)
            .join(ResearchRun, ResearchRun.id == RunAttempt.run_id)
            .where(
                RunAttempt.runner_id == runner.id,
                ResearchRun.current_attempt_id == RunAttempt.id,
                ResearchRun.status.in_(UNCERTAIN),
            )
            .limit(1)
        ):
            return {
                "run": None,
                "blocked": {
                    "code": "RUNNER_BUSY_OR_UNCERTAIN",
                    "message": "Finish or reconcile the current execution first.",
                },
            }
        run = db.scalar(
            select(ResearchRun)
            .join(BudgetReservation, BudgetReservation.run_id == ResearchRun.id)
            .where(
                BudgetReservation.campaign_id == campaign.id,
                ResearchRun.status == "ready",
            )
            .order_by(ResearchRun.created_at, ResearchRun.id)
            .with_for_update()
            .limit(1)
        )
        if not run:
            continue
        package = experiment_package(db, runner.owner_id, run)
        plugin_for(package).validate(package)
        attempt = start_attempt(
            db,
            run,
            reason="Approved finite campaign",
            origin="owner_managed",
            runner_id=runner.id,
            pairing_id=campaign.pairing_id,
            lease_seconds=config.lease_seconds,
        )
        pairing = pairing_access(db, runner.owner_id, campaign.pairing_id)
        copy = db.get(WorkingCopy, pairing.working_copy_id)
        assert copy
        runner.last_seen = time.time()
        space = workspace_access(db, runner.owner_id, run.workspace_id)
        emit(
            db,
            space,
            "research.run.claimed",
            f"Claimed scientific run: {run.title}",
            runner.id,
            actor_kind="runner",
            on_behalf_of=runner.owner_id,
            refs={"run_id": run.id, "attempt_id": attempt.id, "epoch": attempt.epoch},
        )
        return {
            "run": run_view(db, run),
            "attempt": record(attempt),
            "package": package,
            "package_sha256": canonical_hash(package),
            "pairing": record(pairing),
            "working_copy_ref": copy.opaque_ref,
            "lease_seconds": config.lease_seconds,
        }
    runner.last_seen = time.time()
    return {"run": None}


def bound_run(
    db: Session,
    runner: Runner,
    run_id: str,
    attempt_id: str,
    epoch: int,
    *,
    publication: bool = False,
) -> tuple[ResearchRun, RunAttempt]:
    run = run_access(db, runner.owner_id, run_id)
    reservation = db.scalar(select(BudgetReservation).where(BudgetReservation.run_id == run.id))
    if not reservation:
        raise not_found()
    campaign = campaign_access(db, runner.owner_id, reservation.campaign_id, lock=True)
    pairing = pairing_access(
        db,
        runner.owner_id,
        campaign.pairing_id,
        action="publish_result" if publication else campaign.manifest["operation"],
        lock=True,
    )
    if pairing.runner_id != runner.id:
        raise not_found()
    db.refresh(runner, with_for_update=True)
    active_runner(db, runner.owner_id, runner.id)
    run = run_access(db, runner.owner_id, run.id, lock=True)
    attempt = db.get(RunAttempt, attempt_id, with_for_update=True)
    if not attempt or attempt.run_id != run.id or attempt.runner_id != runner.id:
        raise not_found()
    if run.current_attempt_id != attempt.id or run.epoch != epoch or attempt.epoch != epoch:
        raise conflict("This run attempt was superseded.")
    if attempt.result_id and publication:
        return run, attempt
    if not attempt.lease_expires_at or attempt.lease_expires_at <= time.time():
        raise Problem(
            409,
            "LEASE_EXPIRED",
            "The run lease expired. Reconcile the outcome; do not rerun automatically.",
        )
    if run.status not in {"running", "cancellation_requested"}:
        raise conflict("This run is no longer executing.")
    return run, attempt


def complete_run(
    db: Session, runner: Runner, run_id: str, attempt_id: str, data: PairedRunOutput
) -> dict[str, Any]:
    run, attempt = bound_run(db, runner, run_id, attempt_id, data.epoch, publication=True)
    package = experiment_package(db, runner.owner_id, run)
    if package["spec"]["sha256"] != data.spec_sha256:
        raise conflict("The result must match the exact frozen experiment specification.")
    if run.status == "cancellation_requested" and data.output.execution_status != "cancelled":
        raise Problem(
            409,
            "CANCELLATION_REQUESTED",
            "Acknowledge the stop rather than publishing late successful output.",
        )
    validation = (
        plugin_for(package).validate_result(package, data.output)
        if data.output.execution_status == "completed"
        else None
    )
    result = finish_attempt(
        db, run, attempt, data.output, runner.owner_id, validator_result=validation
    )
    return {"run": run_view(db, run), "result": record(result)}
