from fastapi import APIRouter, Request

from markov.api.dependencies import DB, Config, Human, IdempotencyKey, client_source
from markov.collaboration import submit_request
from markov.errors import Problem
from markov.models import Task
from markov.policy import annotation_access, require_comment_mutation_client
from markov.research import publication_view
from markov.research_links import (
    prepare_research_checkpoint,
    publish_research_checkpoint,
    record_research_decision,
)
from markov.schemas import RequestCreate
from markov.studio_schemas import (
    ResearchCheckpointCreate,
    ResearchCheckpointPublish,
    ResearchDecisionCreate,
)
from markov.views import record, task_view

router = APIRouter(prefix="/v1", tags=["research collaboration"])


@router.post("/research/annotations/{annotation_id}/requests", status_code=201)
def annotation_request(
    annotation_id: str,
    data: RequestCreate,
    user: Human,
    db: DB,
    config: Config,
    key: IdempotencyKey,
    request: Request,
) -> dict:
    annotation = annotation_access(db, user.id, annotation_id)
    source = client_source(request)
    if data.source_comment_id:
        require_comment_mutation_client(request.headers.get("x-markov-client"))
    if data.kind != "analysis" or data.target_kind != "agent":
        raise Problem(
            422,
            "PROPOSAL_ONLY",
            "A figure annotation can request analysis; computation requires a separate approved campaign.",
        )
    data = data.model_copy(update={"source_annotation_id": annotation.id})
    work = submit_request(
        db,
        user.id,
        annotation.workspace_id,
        data,
        key,
        config,
        source,
    )
    task = db.get(Task, work.task_id)
    assert task
    return {"request": record(work), "task": task_view(db, task, detail=True)}


@router.post("/workspaces/{workspace_id}/research/decisions", status_code=201)
def post_decision(
    workspace_id: str, data: ResearchDecisionCreate, user: Human, db: DB, request: Request
) -> dict:
    if request.headers.get("x-markov-client") == "mcp":
        raise Problem(
            403,
            "HUMAN_DECISION_REQUIRED",
            "Record the responsible person's decision from the web or human CLI.",
        )
    return publication_view(db, record_research_decision(db, user.id, workspace_id, data))


@router.post("/workspaces/{workspace_id}/research/checkpoints/preview")
def preview(workspace_id: str, data: ResearchCheckpointCreate, user: Human, db: DB) -> dict:
    return prepare_research_checkpoint(db, user.id, workspace_id, data)


@router.post("/workspaces/{workspace_id}/research/checkpoints", status_code=201)
def publish(workspace_id: str, data: ResearchCheckpointPublish, user: Human, db: DB) -> dict:
    return publication_view(
        db, publish_research_checkpoint(db, user.id, workspace_id, data, data.manifest_sha256)
    )
