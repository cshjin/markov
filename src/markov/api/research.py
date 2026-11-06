import json

from fastapi import APIRouter, Query, Request, Response
from sqlalchemy import select

from markov.api.dependencies import DB, Human
from markov.db import persist
from markov.errors import Problem, conflict
from markov.events import emit
from markov.models import ResearchConfirmation, ResearchPublication
from markov.policy import research_access, workspace_access
from markov.research import create_publication, publication_view
from markov.studio_schemas import PublicationConfirm, PublicationCreate
from markov.tasks import scope_fields
from markov.views import record

router = APIRouter(prefix="/v1", tags=["research publications"])


@router.post("/workspaces/{workspace_id}/research/publications", status_code=201)
def post_publication(workspace_id: str, data: PublicationCreate, user: Human, db: DB) -> dict:
    return publication_view(db, create_publication(db, user.id, workspace_id, data))


@router.get("/workspaces/{workspace_id}/research/publications")
def list_publications(
    workspace_id: str,
    user: Human,
    db: DB,
    kind: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict]:
    space = workspace_access(db, user.id, workspace_id)
    query = select(ResearchPublication).where(
        ResearchPublication.workspace_id == space.id,
        ResearchPublication.tenant_id == space.tenant_id,
        ResearchPublication.project_id == space.project_id,
    )
    if kind:
        query = query.where(ResearchPublication.kind == kind)
    return [
        publication_view(db, p)
        for p in db.scalars(
            query.order_by(
                ResearchPublication.created_at.desc(),
                ResearchPublication.id,
            )
            .offset(offset)
            .limit(limit)
        )
    ]


@router.get("/research/publications/{publication_id}")
def get_publication(publication_id: str, user: Human, db: DB) -> dict:
    return publication_view(db, research_access(db, user.id, publication_id))


@router.get("/research/publications/{publication_id}/download")
def download_publication(publication_id: str, user: Human, db: DB) -> Response:
    publication = research_access(db, user.id, publication_id)
    return Response(
        json.dumps(record(publication), allow_nan=False, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="research-{publication.id}.json"'},
    )


@router.post("/research/publications/{publication_id}/confirm")
def confirm_publication(
    publication_id: str, data: PublicationConfirm, user: Human, db: DB, request: Request
) -> dict:
    publication = research_access(db, user.id, publication_id)
    space = workspace_access(db, user.id, publication.workspace_id, owner=True)
    db.refresh(space, with_for_update=True)
    if request.headers.get("x-markov-client") == "mcp":
        raise Problem(
            403,
            "HUMAN_CONFIRMATION_REQUIRED",
            "Confirm scientific definitions from the web or human CLI.",
        )
    if publication.kind not in {"contract", "problem", "candidate", "metric", "spec"}:
        raise Problem(
            422,
            "INVALID_CONFIRMATION",
            "This action confirms scientific definitions, not execution evidence.",
        )
    if data.sha256 != publication.sha256:
        raise conflict("The confirmation must name the exact published content hash.")
    existing = db.scalar(
        select(ResearchConfirmation).where(ResearchConfirmation.publication_id == publication.id)
    )
    if existing:
        return record(existing)
    confirmation = persist(
        db,
        ResearchConfirmation(
            **scope_fields(space),
            publication_id=publication.id,
            author_id=user.id,
            sha256=publication.sha256,
            note=data.note,
        ),
    )
    emit(
        db,
        space,
        "research.definition.confirmed",
        f"Confirmed definition: {publication.title}",
        user.id,
        refs={
            "publication_id": publication.id,
            "sha256": publication.sha256,
            "confirmation_id": confirmation.id,
        },
    )
    return record(confirmation)
