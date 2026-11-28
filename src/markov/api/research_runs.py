from fastapi import APIRouter, Query
from sqlalchemy import select

from markov.api.dependencies import DB, Human, IdempotencyKey, Version
from markov.errors import Problem, conflict
from markov.events import emit
from markov.models import BudgetReservation, ResearchRun, RunAttempt
from markov.policy import research_access, run_access, workspace_access
from markov.research import publication_view
from markov.research_runs import create_run, finish_attempt, run_view, start_attempt
from markov.security import canonical_hash
from markov.studio_schemas import RunAssessment, RunCreate, RunImport

router = APIRouter(prefix="/v1", tags=["research runs"])


@router.post("/workspaces/{workspace_id}/research/runs", status_code=201)
def post_run(workspace_id: str, data: RunCreate, user: Human, db: DB, key: IdempotencyKey) -> dict:
    return run_view(db, create_run(db, user.id, workspace_id, data, key))


@router.get("/workspaces/{workspace_id}/research/runs")
def list_runs(
    workspace_id: str,
    user: Human,
    db: DB,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict]:
    space = workspace_access(db, user.id, workspace_id)
    return [
        run_view(db, run)
        for run in db.scalars(
            select(ResearchRun)
            .where(
                ResearchRun.workspace_id == space.id,
                ResearchRun.tenant_id == space.tenant_id,
                ResearchRun.project_id == space.project_id,
            )
            .order_by(ResearchRun.created_at.desc(), ResearchRun.id)
            .offset(offset)
            .limit(limit)
        )
    ]


@router.get("/research/runs/{run_id}")
def get_run(run_id: str, user: Human, db: DB) -> dict:
    return run_view(db, run_access(db, user.id, run_id))


@router.post("/research/runs/{run_id}/imports", status_code=201)
def import_result(run_id: str, data: RunImport, user: Human, db: DB, version: Version) -> dict:
    run = run_access(db, user.id, run_id, lock=True)
    if db.scalar(select(BudgetReservation.id).where(BudgetReservation.run_id == run.id)):
        raise Problem(
            403,
            "PAIRED_EXECUTION_REQUIRED",
            "Campaign results must come from the approved execution endpoint.",
        )
    if run.requester_id != user.id:
        raise Problem(
            403,
            "FORBIDDEN",
            "Import results into your own run, or create a separate independent run.",
        )
    if run.version != version or run.status == "finished":
        # A retry returns the prior publication only when the exact payload matches.
        if run.current_attempt_id:
            attempt = db.get(RunAttempt, run.current_attempt_id)
            if (
                attempt
                and attempt.result_id
                and attempt.origin == data.origin
                and attempt.result_sha256 == canonical_hash(data.model_dump())
            ):
                result = research_access(db, user.id, attempt.result_id)
                return {"run": run_view(db, run), "result": publication_view(db, result)}
        if run.version != version:
            raise conflict("This run changed. Refresh before importing another attempt.")
    attempt = start_attempt(db, run, reason=data.reason, origin=data.origin)
    result = finish_attempt(db, run, attempt, data, user.id)
    return {"run": run_view(db, run), "result": publication_view(db, result)}


@router.post("/research/runs/{run_id}/assess")
def assess_run(run_id: str, data: RunAssessment, user: Human, db: DB, version: Version) -> dict:
    run = run_access(db, user.id, run_id, lock=True)
    space = workspace_access(db, user.id, run.workspace_id, owner=True)
    if run.version != version or run.result_id != data.result_id:
        raise conflict("Review the current exact result version.")
    result = research_access(db, user.id, data.result_id, workspace_id=space.id, kind="result")
    attempt = db.get(RunAttempt, result.content["attempt_id"])
    assert attempt
    if data.status == "accepted" and attempt.validity_status != "valid":
        raise Problem(
            422,
            "VALIDITY_UNCONFIRMED",
            "Use explicit acceptance with known risk when scientific validity is unconfirmed.",
        )
    attempt.review_status = data.status
    run.version += 1
    emit(
        db,
        space,
        "research.result.assessed",
        f"Human assessment: {data.status}",
        user.id,
        refs={"run_id": run.id, "result_id": result.id, "status": data.status, "note": data.note},
    )
    return run_view(db, run)
