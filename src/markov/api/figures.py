import json

from fastapi import APIRouter, Query, Response
from sqlalchemy import select

from markov.api.dependencies import DB, Human, IdempotencyKey
from markov.figures import annotate, prepare_figure, publish_figure, svg_export
from markov.models import FigureAnnotation
from markov.policy import research_access
from markov.research import publication_view
from markov.studio_schemas import AnnotationCreate, FigureCreate, FigurePublish
from markov.views import record

router = APIRouter(prefix="/v1", tags=["research figures"])


@router.post("/workspaces/{workspace_id}/research/figures/preview")
def preview(workspace_id: str, data: FigureCreate, user: Human, db: DB) -> dict:
    return prepare_figure(db, user.id, workspace_id, data)


@router.post("/workspaces/{workspace_id}/research/figures", status_code=201)
def publish(workspace_id: str, data: FigurePublish, user: Human, db: DB) -> dict:
    return publication_view(db, publish_figure(db, user.id, workspace_id, data))


@router.post("/research/figures/{figure_id}/annotations", status_code=201)
def post_annotation(
    figure_id: str, data: AnnotationCreate, user: Human, db: DB, key: IdempotencyKey
) -> dict:
    return record(annotate(db, user.id, figure_id, data, key))


@router.get("/research/figures/{figure_id}/annotations")
def list_annotations(
    figure_id: str,
    user: Human,
    db: DB,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[dict]:
    figure = research_access(db, user.id, figure_id, kind="figure")
    return [
        record(a)
        for a in db.scalars(
            select(FigureAnnotation)
            .where(
                FigureAnnotation.figure_id == figure.id,
                FigureAnnotation.workspace_id == figure.workspace_id,
                FigureAnnotation.tenant_id == figure.tenant_id,
                FigureAnnotation.project_id == figure.project_id,
            )
            .order_by(FigureAnnotation.created_at, FigureAnnotation.id)
            .offset(offset)
            .limit(limit)
        )
    ]


@router.get("/research/figures/{figure_id}/export.json")
def export_data(figure_id: str, user: Human, db: DB) -> Response:
    figure = research_access(db, user.id, figure_id, kind="figure")
    return Response(
        json.dumps(record(figure), ensure_ascii=False, allow_nan=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="figure-{figure.id}.json"'},
    )


@router.get("/research/figures/{figure_id}/export.svg")
def export_svg(figure_id: str, user: Human, db: DB) -> Response:
    figure = research_access(db, user.id, figure_id, kind="figure")
    return Response(
        svg_export(figure),
        media_type="image/svg+xml",
        headers={
            "Content-Disposition": f'attachment; filename="figure-{figure.id}.svg"',
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )
