import time

from fastapi import APIRouter
from sqlalchemy import select

from markov.api.dependencies import DB, Config, Endpoint, Human, Version
from markov.domain_plugins import numerical_environment
from markov.errors import Problem, conflict
from markov.events import emit
from markov.models import BudgetReservation, Campaign, FacilityJob, RunAttempt
from markov.policy import campaign_access, run_access, workspace_access
from markov.research_execution import bound_run, claim_research_run, complete_run
from markov.research_runs import run_view
from markov.studio_schemas import PairedRunOutput, RunLease, RunReconcile

router = APIRouter(prefix="/v1", tags=["paired research execution"])


@router.get("/research/capabilities")
def capabilities(user: Human) -> dict:
    return {
        "plugins": [
            {
                "id": "decay-euler-v1",
                "purpose": "Illustrative actual numerical integration, not the team's scientific model",
                "environment": numerical_environment(),
                "max_steps": 1000000,
            }
        ],
        "execution_profile": "owner_managed",
        "facility_live_verified": False,
    }


@router.post("/runner/research/claim")
def claim(runner: Endpoint, db: DB, config: Config) -> dict:
    return claim_research_run(db, runner, config)


@router.post("/runner/research/runs/{run_id}/attempts/{attempt_id}/heartbeat")
def heartbeat(
    run_id: str, attempt_id: str, data: RunLease, runner: Endpoint, db: DB, config: Config
) -> dict:
    run, attempt = bound_run(db, runner, run_id, attempt_id, data.epoch)
    # A heartbeat does not allow an unbounded computation beyond the approved campaign window.
    reservation = db.scalar(select(BudgetReservation).where(BudgetReservation.run_id == run.id))
    assert reservation
    campaign = db.get(Campaign, reservation.campaign_id)
    assert campaign
    attempt.lease_expires_at = min(time.time() + config.lease_seconds, campaign.expires_at)
    runner.last_seen = time.time()
    return {
        "lease_expires_at": attempt.lease_expires_at,
        "cancellation_requested": run.status == "cancellation_requested"
        or campaign.expires_at <= time.time(),
    }


@router.post("/runner/research/runs/{run_id}/attempts/{attempt_id}/result")
def result(run_id: str, attempt_id: str, data: PairedRunOutput, runner: Endpoint, db: DB) -> dict:
    return complete_run(db, runner, run_id, attempt_id, data)


@router.post("/research/runs/{run_id}/cancel")
def cancel_run(run_id: str, user: Human, db: DB, version: Version) -> dict:
    run = run_access(db, user.id, run_id)
    if db.scalar(select(FacilityJob.id).where(FacilityJob.run_id == run.id)):
        raise Problem(
            409, "FACILITY_ACTION_REQUIRED", "Request cancellation of the linked facility job."
        )
    reservation = db.scalar(select(BudgetReservation).where(BudgetReservation.run_id == run.id))
    if reservation:
        campaign_access(db, user.id, reservation.campaign_id, owner=True, lock=True)
    elif run.requester_id != user.id:
        raise Problem(403, "FORBIDDEN", "Only the run owner can cancel it.")
    run = run_access(db, user.id, run_id, lock=True)
    if run.version != version:
        raise conflict("Refresh this run before cancelling.")
    if run.status in {"planned", "ready"}:
        run.status = "cancelled"
        if reservation:
            reservation.status = "released"
    elif run.status == "running":
        run.status = "cancellation_requested"
    else:
        raise conflict("This run is terminal or needs reconciliation.")
    run.version += 1
    space = workspace_access(db, user.id, run.workspace_id)
    emit(
        db,
        space,
        "research.run.cancellation_requested",
        "Requested run cancellation",
        user.id,
        refs={"run_id": run.id, "status": run.status},
    )
    return run_view(db, run)


@router.post("/research/runs/{run_id}/reconcile")
def reconcile(run_id: str, data: RunReconcile, user: Human, db: DB, version: Version) -> dict:
    run = run_access(db, user.id, run_id)
    if db.scalar(select(FacilityJob.id).where(FacilityJob.run_id == run.id)):
        raise Problem(
            409,
            "FACILITY_ACTION_REQUIRED",
            "Reconcile the linked facility operation and its scheduler identity.",
        )
    reservation = db.scalar(select(BudgetReservation).where(BudgetReservation.run_id == run.id))
    if reservation:
        campaign_access(db, user.id, reservation.campaign_id, owner=True, lock=True)
    else:
        workspace_access(db, user.id, run.workspace_id, owner=True)
    run = run_access(db, user.id, run.id, lock=True)
    if run.version != version or run.status not in {
        "running",
        "reconciliation_required",
        "cancellation_requested",
    }:
        raise conflict("Only an uncertain or stopped attempt can be reconciled.")
    attempt = db.get(RunAttempt, run.current_attempt_id or "")
    if not attempt or (attempt.lease_expires_at and attempt.lease_expires_at > time.time()):
        raise conflict("Wait for the current lease to expire before reconciling its outcome.")
    attempt.execution_status = data.outcome
    attempt.finished_at = time.time()
    run.status = data.outcome
    run.version += 1
    if reservation:
        reservation.status = "unknown"
    space = workspace_access(db, user.id, run.workspace_id)
    emit(
        db,
        space,
        "research.run.reconciled",
        "Human recorded the uncertain execution outcome",
        user.id,
        refs={
            "run_id": run.id,
            "attempt_id": attempt.id,
            "outcome": data.outcome,
            "note": data.note,
        },
    )
    return run_view(db, run)
