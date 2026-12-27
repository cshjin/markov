"""Durable operation intent before any external submission. No blind resubmission."""

import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.campaigns import check_plan, settle_reservation, stop_reason
from markov.config import Settings
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.facilities import normalized_slurm_state
from markov.models import (
    BudgetReservation,
    Campaign,
    FacilityJob,
    Pairing,
    ResearchRun,
    RunAttempt,
    Runner,
    new_id,
)
from markov.policy import (
    active_runner,
    campaign_access,
    facility_job_access,
    pairing_access,
    run_access,
    workspace_access,
)
from markov.research_execution import experiment_package
from markov.research_runs import start_attempt
from markov.security import canonical_hash
from markov.studio_schemas import FacilityObservation, RunReconcile
from markov.views import record

TERMINAL_JOBS = {"completed", "failed", "cancelled"}
UNCERTAIN_JOB_STATES = {"prepared", "submitting", "unknown"}
REVOKED_MONITOR_RECONCILABLE_STATES = {"submitted", "queued", "running", "held"}


def _select_facility_campaign_id(db: Session, runner: Runner) -> str | None:
    """Pick the oldest valid active facility campaign, skipping stale pairings when newer ones exist."""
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
                Campaign.status == "active",
                Campaign.owner_id == runner.owner_id,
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


def claim_facility_job(db: Session, runner: Runner, config: Settings) -> dict[str, Any]:
    if runner.adapter != "slurm":
        raise Problem(422, "CAPABILITY_UNAVAILABLE", "An enrolled Slurm runner is required.")
    campaign_id = _select_facility_campaign_id(db, runner)
    if not campaign_id:
        runner.last_seen = time.time()
        return {"job": None}
    campaign = campaign_access(db, runner.owner_id, campaign_id, lock=True)
    reason = stop_reason(db, campaign)
    if reason:
        return {"job": None, "blocked": reason}
    check_plan(db, campaign)
    if campaign.manifest["operation"] != "submit_job":
        raise Problem(
            422, "CAPABILITY_UNAVAILABLE", "The campaign does not approve facility submission."
        )
    inflight = len(
        list(
            db.scalars(
                select(FacilityJob.id).where(
                    FacilityJob.campaign_id == campaign.id, FacilityJob.status.not_in(TERMINAL_JOBS)
                )
            )
        )
    )
    if inflight >= campaign.manifest["max_concurrent"]:
        return {
            "job": None,
            "blocked": "Facility concurrency limit reached; unknown submissions count as active.",
        }
    db.refresh(runner, with_for_update=True)
    active_runner(db, runner.owner_id, runner.id)
    runner.last_seen = time.time()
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
        return {"job": None}
    attempt = start_attempt(
        db,
        run,
        reason="Approved facility plan",
        origin="owner_managed",
        runner_id=runner.id,
        pairing_id=campaign.pairing_id,
        lease_seconds=config.lease_seconds,
    )
    package = experiment_package(db, runner.owner_id, run)
    profile = campaign.manifest["facility"]["profile"]
    operation_id = new_id()
    manifest = {
        "operation_id": operation_id,
        "campaign_sha256": campaign.manifest_sha256,
        "spec_sha256": package["spec"]["sha256"],
        "package_sha256": canonical_hash(package),
        "attempt_id": attempt.id,
        "epoch": attempt.epoch,
        "pairing_id": campaign.pairing_id,
        "facility": campaign.manifest["facility"],
        "execution_owner_id": runner.owner_id,
        "output_file": "result.json",
    }
    job = persist(
        db,
        FacilityJob(
            tenant_id=run.tenant_id,
            project_id=run.project_id,
            workspace_id=run.workspace_id,
            campaign_id=campaign.id,
            run_id=run.id,
            attempt_id=attempt.id,
            runner_id=runner.id,
            owner_id=runner.owner_id,
            operation_id=operation_id,
            facility=profile["facility"],
            cluster=profile["cluster"],
            account=profile["account"],
            submission_period=datetime.now(UTC).strftime("%Y-%m-%d"),
            manifest=manifest,
            manifest_sha256=canonical_hash(manifest),
        ),
    )
    emit(
        db,
        workspace_access(db, runner.owner_id, run.workspace_id),
        "facility.job.prepared",
        "Prepared a frozen facility operation",
        runner.id,
        actor_kind="runner",
        on_behalf_of=runner.owner_id,
        refs={"job_id": job.id, "run_id": run.id, "operation_id": operation_id},
    )
    return {"job": job_view(job), "package": package}


def lock_job(
    db: Session,
    user_id: str,
    job_id: str,
    *,
    runner: Runner | None = None,
    action: str | None = None,
) -> FacilityJob:
    job = facility_job_access(db, user_id, job_id, owner=True)
    campaign_access(db, user_id, job.campaign_id, owner=True, lock=True)
    if action:
        pairing = pairing_access(db, user_id, job.manifest["pairing_id"], action=action, lock=True)
        if pairing.runner_id != job.runner_id:
            raise not_found()
    if runner:
        if runner.id != job.runner_id:
            raise not_found()
        db.refresh(runner, with_for_update=True)
        active_runner(db, user_id, runner.id)
    run_access(db, user_id, job.run_id, lock=True)
    db.refresh(job, with_for_update=True)
    return job


def begin_submission(db: Session, runner: Runner, job_id: str, digest: str) -> dict[str, Any]:
    job = lock_job(db, runner.owner_id, job_id, runner=runner, action="submit_job")
    if canonical_hash(job.manifest) != job.manifest_sha256:
        raise Problem(
            409,
            "INPUT_INTEGRITY_ERROR",
            "The facility action manifest failed its content integrity check.",
        )
    if job.manifest_sha256 != digest:
        raise conflict("The facility action manifest changed.")
    if job.status != "prepared" or job.cancel_requested_at:
        return {"job": job_view(job), "may_submit": False, "next_action": "reconcile_operation"}
    campaign = campaign_access(db, runner.owner_id, job.campaign_id)
    if stop_reason(db, campaign):
        raise Problem(409, "CAMPAIGN_STOPPED", "The campaign no longer allows new submissions.")
    check_plan(db, campaign)
    attempt = db.get(RunAttempt, job.attempt_id)
    run = db.get(ResearchRun, job.run_id)
    assert attempt and run
    if (
        run.current_attempt_id != attempt.id
        or run.status != "running"
        or (attempt.lease_expires_at or 0) <= time.time()
    ):
        raise Problem(
            409,
            "LEASE_EXPIRED",
            "The submission preparation lease expired; reconcile it before creating another operation.",
        )
    job.status = "submitting"
    job.submitted_at = time.time()
    job.version += 1
    attempt.lease_expires_at = (
        None  # Scheduler monitoring is durable and independent of a task lease.
    )
    run.status = "submitted"
    run.version += 1
    return {"job": job_view(job), "may_submit": True}


def observe(db: Session, runner: Runner, job_id: str, data: FacilityObservation) -> FacilityJob:
    job = lock_job(db, runner.owner_id, job_id, runner=runner, action="submit_job")
    if data.operation_id != job.operation_id:
        raise conflict("The scheduler observation belongs to another operation.")
    if job.status == "prepared":
        raise conflict("Record submission intent before reporting a scheduler observation.")
    if data.observed_at > time.time() + 60 or (
        job.observed_at and data.observed_at < job.observed_at
    ):
        raise conflict("The scheduler observation is stale or in the future.")
    if data.scheduler_id and job.scheduler_id and data.scheduler_id != job.scheduler_id:
        raise conflict("A known operation cannot change its scheduler job identifier.")
    state = normalized_slurm_state(data.raw_state)
    if state != "unknown" and not (data.scheduler_id or job.scheduler_id):
        raise Problem(
            422, "OUTCOME_UNCERTAIN", "A known scheduler state requires a matching job identifier."
        )
    if job.status in TERMINAL_JOBS and state != job.status:
        raise conflict("A terminal scheduler observation cannot be silently rewritten.")
    job.scheduler_id = data.scheduler_id or job.scheduler_id
    job.raw_state = data.raw_state
    job.observed_at = data.observed_at
    usage = dict(job.usage)
    for unit, value in data.usage.items():
        previous = usage.get(unit)
        if previous is not None and value is not None and value < previous:
            raise conflict(
                "A newer observation cannot silently reduce previously reported resource usage."
            )
        if value is not None or unit not in usage:
            usage[unit] = value
    job.usage = usage
    job.monitoring_error = data.unavailable_reason
    job.status = state
    job.version += 1
    run = db.get(ResearchRun, job.run_id)
    assert run
    if state in TERMINAL_JOBS:
        settle_reservation(db, run, job.usage)
    if job.collection_status == "pending":
        run.status = (
            "collecting"
            if state in TERMINAL_JOBS
            else "reconciliation_required"
            if state == "unknown"
            else "active"
        )
        run.version += 1
    emit(
        db,
        workspace_access(db, runner.owner_id, job.workspace_id),
        "facility.job.observed",
        f"Scheduler state: {state}",
        runner.id,
        actor_kind="runner",
        on_behalf_of=runner.owner_id,
        refs={
            "job_id": job.id,
            "operation_id": job.operation_id,
            "raw_state": data.raw_state,
            "observed_at": data.observed_at,
        },
    )
    return job


def reconcile_facility_job(
    db: Session,
    user_id: str,
    job_id: str,
    data: RunReconcile,
    version: int,
) -> FacilityJob:
    """Owner-authorized recovery for uncertain submissions or non-terminal jobs/runs whose monitor was revoked."""
    job = lock_job(db, user_id, job_id)
    if job.version != version:
        raise conflict("Refresh this exact facility job before reconciling it.")
    run = db.get(ResearchRun, job.run_id)
    attempt = db.get(RunAttempt, job.attempt_id)
    assert run and attempt
    monitor_runner = db.get(Runner, job.runner_id, populate_existing=True)
    monitor_revoked = monitor_runner is None or monitor_runner.status == "revoked"
    run_open = run.status not in TERMINAL_JOBS
    allowed = job.status in UNCERTAIN_JOB_STATES or (
        monitor_revoked
        and (
            job.status in REVOKED_MONITOR_RECONCILABLE_STATES
            or (job.status in TERMINAL_JOBS and run_open)
        )
    )
    if not allowed:
        raise conflict(
            "Only an uncertain submission, or an uncollected/active job whose monitoring runner "
            "was revoked, can be closed by explicit human reconciliation."
        )
    job.status = data.outcome
    job.raw_state = "OWNER_RECONCILED_" + data.outcome.upper()
    job.monitoring_error = data.note
    job.version += 1
    job.collection_status = "not_collected"
    run.status = data.outcome
    run.version += 1
    attempt.execution_status = data.outcome
    attempt.finished_at = time.time()
    attempt.lease_expires_at = None
    reservation = db.scalar(select(BudgetReservation).where(BudgetReservation.run_id == run.id))
    if reservation and reservation.status != "settled":
        reservation.status = "unknown"
    emit(
        db,
        workspace_access(db, user_id, job.workspace_id),
        "facility.job.reconciled",
        "Owner recorded a facility outcome; usage remains unknown"
        if not reservation or reservation.status != "settled"
        else "Owner recorded a facility outcome after monitor revocation",
        user_id,
        refs={
            "job_id": job.id,
            "outcome": data.outcome,
            "note": data.note,
            **({"monitor_revoked": True} if monitor_revoked else {}),
        },
    )
    return job


def job_view(job: FacilityJob) -> dict[str, Any]:
    return {
        **record(job),
        "monitoring_depends_on_runner": job.runner_id,
        "observation_stale": job.observed_at is None or time.time() - job.observed_at > 300,
        "cancellation_confirmed": job.status == "cancelled",
    }
