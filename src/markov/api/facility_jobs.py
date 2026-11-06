import time

from fastapi import APIRouter, Query
from sqlalchemy import select

from markov.api.dependencies import DB, Config, Endpoint, Human, Version
from markov.domain_plugins import PLUGINS
from markov.errors import Problem, conflict
from markov.events import emit
from markov.facility_jobs import (
    TERMINAL_JOBS,
    begin_submission,
    claim_facility_job,
    job_view,
    lock_job,
    observe,
)
from markov.models import BudgetReservation, FacilityJob, ResearchRun, RunAttempt
from markov.policy import can_see_workspace, facility_job_access, workspace_access
from markov.research_execution import experiment_package
from markov.research_runs import finish_attempt, run_view
from markov.studio_schemas import FacilityAction, FacilityObservation, PairedRunOutput, RunReconcile
from markov.views import record

router = APIRouter(prefix="/v1", tags=["facility jobs"])


@router.get("/workspaces/{workspace_id}/research/facility-jobs")
def list_jobs(
    workspace_id: str,
    user: Human,
    db: DB,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict]:
    space = workspace_access(db, user.id, workspace_id)
    return [
        job_view(job)
        for job in db.scalars(
            select(FacilityJob)
            .where(
                FacilityJob.workspace_id == space.id,
                FacilityJob.tenant_id == space.tenant_id,
                FacilityJob.project_id == space.project_id,
            )
            .order_by(FacilityJob.created_at.desc(), FacilityJob.id)
            .offset(offset)
            .limit(limit)
        )
    ]


@router.get("/research/facility-jobs/{job_id}")
def get_job(job_id: str, user: Human, db: DB) -> dict:
    return job_view(facility_job_access(db, user.id, job_id))


@router.get("/runner/facility/jobs")
def runner_jobs(runner: Endpoint, db: DB) -> list[dict]:
    return [
        job_view(job)
        for job in db.scalars(
            select(FacilityJob)
            .where(
                FacilityJob.runner_id == runner.id,
                FacilityJob.tenant_id == runner.tenant_id,
                FacilityJob.collection_status == "pending",
            )
            .order_by(FacilityJob.created_at, FacilityJob.id)
            .limit(200)
        )
        if can_see_workspace(db, runner.owner_id, job.workspace_id)
    ]


@router.get("/runner/facility/jobs/{job_id}/inputs")
def job_inputs(job_id: str, runner: Endpoint, db: DB) -> dict:
    job = facility_job_access(db, runner.owner_id, job_id, owner=True)
    if job.runner_id != runner.id:
        raise Problem(404, "NOT_FOUND", "This operation belongs to another runner.")
    from markov.policy import pairing_access

    pairing_access(db, runner.owner_id, job.manifest["pairing_id"], action="submit_job")
    run = db.get(ResearchRun, job.run_id)
    assert run
    return experiment_package(db, runner.owner_id, run)


@router.post("/runner/facility/claim")
def claim(runner: Endpoint, db: DB, config: Config) -> dict:
    return claim_facility_job(db, runner, config)


@router.post("/runner/facility/jobs/{job_id}/begin-submission")
def begin(job_id: str, data: FacilityAction, runner: Endpoint, db: DB) -> dict:
    return begin_submission(db, runner, job_id, data.manifest_sha256)


@router.post("/runner/facility/jobs/{job_id}/observations")
def observation(job_id: str, data: FacilityObservation, runner: Endpoint, db: DB) -> dict:
    return job_view(observe(db, runner, job_id, data))


@router.post("/research/facility-jobs/{job_id}/cancel-requests")
def cancel_request(job_id: str, user: Human, db: DB, version: Version) -> dict:
    job = lock_job(db, user.id, job_id, action="cancel_job")
    if job.version != version:
        raise conflict("Refresh this exact facility job before requesting cancellation.")
    if job.status in TERMINAL_JOBS:
        raise conflict("The scheduler job already has a terminal observation.")
    if not job.cancel_requested_at:
        job.cancel_requested_at = time.time()
        job.version += 1
        if job.status == "prepared":
            job.status = "cancelled"
            job.raw_state = "CANCELLED_BEFORE_SUBMISSION"
            job.collection_status = "not_started"
            run = db.get(ResearchRun, job.run_id)
            attempt = db.get(RunAttempt, job.attempt_id)
            assert run and attempt
            run.status = "cancelled"
            run.version += 1
            attempt.execution_status = "cancelled"
            attempt.finished_at = time.time()
            attempt.lease_expires_at = None
            reservation = db.scalar(
                select(BudgetReservation).where(BudgetReservation.run_id == run.id)
            )
            if reservation:
                reservation.status = "released"
        emit(
            db,
            workspace_access(db, user.id, job.workspace_id),
            "facility.cancel.requested",
            "Requested facility cancellation; confirmation pending",
            user.id,
            refs={"job_id": job.id, "operation_id": job.operation_id},
        )
    return job_view(job)


@router.post("/runner/facility/jobs/{job_id}/begin-cancel")
def begin_cancel(job_id: str, runner: Endpoint, db: DB) -> dict:
    job = lock_job(db, runner.owner_id, job_id, runner=runner, action="cancel_job")
    if not job.cancel_requested_at or job.status in TERMINAL_JOBS or job.cancel_sent_at:
        return {"job": job_view(job), "may_cancel": False}
    if not job.scheduler_id:
        raise Problem(
            409,
            "OUTCOME_UNCERTAIN",
            "Reconcile the submission identifier before attempting cancellation.",
        )
    job.cancel_sent_at = time.time()
    job.version += 1
    return {"job": job_view(job), "may_cancel": True}


@router.post("/runner/facility/jobs/{job_id}/outputs")
def collect(job_id: str, data: PairedRunOutput, runner: Endpoint, db: DB) -> dict:
    job = lock_job(db, runner.owner_id, job_id, runner=runner, action="publish_result")
    if job.status not in TERMINAL_JOBS:
        raise Problem(
            409,
            "OUTCOME_UNCERTAIN",
            "Collect final outputs after observing a terminal scheduler state.",
        )
    run = db.get(ResearchRun, job.run_id)
    attempt = db.get(RunAttempt, job.attempt_id)
    assert run and attempt
    if (
        data.epoch != attempt.epoch
        or run.current_attempt_id != attempt.id
        or data.spec_sha256 != job.manifest["spec_sha256"]
    ):
        raise conflict("The output does not match this job's frozen run attempt.")
    if data.output.execution_status != job.status:
        raise conflict("The execution outcome must agree with the recorded scheduler observation.")
    for unit, value in job.usage.items():
        if value is not None and data.output.usage.get(unit) != value:
            raise conflict(
                "Collected output must preserve the usage already observed for this facility job."
            )
    package = experiment_package(db, runner.owner_id, run)
    plugin = PLUGINS.get(package["contract"]["content"]["plugin"])
    validation = (
        plugin.validate_result(package, data.output)
        if plugin and job.status == "completed" and data.output.raw_output
        else None
    )
    result = finish_attempt(
        db, run, attempt, data.output, runner.owner_id, validator_result=validation
    )
    job.collection_status = attempt.collection_status
    return {"job": job_view(job), "run": run_view(db, run), "result": record(result)}


@router.post("/research/facility-jobs/{job_id}/reconcile")
def reconcile(job_id: str, data: RunReconcile, user: Human, db: DB, version: Version) -> dict:
    job = lock_job(db, user.id, job_id)
    if job.version != version or job.status not in {"prepared", "submitting", "unknown"}:
        raise conflict(
            "Only an uncertain submission can be closed by explicit human reconciliation."
        )
    job.status = data.outcome
    job.raw_state = "OWNER_RECONCILED_" + data.outcome.upper()
    job.monitoring_error = data.note
    job.version += 1
    job.collection_status = "not_collected"
    run = db.get(ResearchRun, job.run_id)
    attempt = db.get(RunAttempt, job.attempt_id)
    assert run and attempt
    run.status = data.outcome
    run.version += 1
    attempt.execution_status = data.outcome
    attempt.finished_at = time.time()
    attempt.lease_expires_at = None
    reservation = db.scalar(select(BudgetReservation).where(BudgetReservation.run_id == run.id))
    if reservation:
        reservation.status = "unknown"
    emit(
        db,
        workspace_access(db, user.id, job.workspace_id),
        "facility.job.reconciled",
        "Owner recorded a facility outcome; usage remains unknown",
        user.id,
        refs={"job_id": job.id, "outcome": data.outcome, "note": data.note},
    )
    return job_view(job)
