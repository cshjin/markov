"""Immutable scientific publications; lifecycle state lives in separate records."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import Checkpoint, ResearchConfirmation, ResearchPublication, Workspace
from markov.policy import research_access, research_integrity, workspace_access
from markov.security import canonical_hash
from markov.studio_schemas import CandidateContent, PublicationCreate, SpecContent
from markov.tasks import scope_fields
from markov.views import record


def publication_ref(publication: ResearchPublication) -> dict[str, Any]:
    return {
        "id": publication.id,
        "kind": publication.kind,
        "sha256": publication.sha256,
        "key": publication.key,
        "version": publication.version,
    }


def publish(
    db: Session,
    space: Workspace,
    user_id: str,
    *,
    kind: str,
    key: str,
    title: str,
    content: dict[str, Any],
    refs: list[dict[str, Any]],
    previous_id: str | None = None,
) -> ResearchPublication:
    # Serialize version assignment, including concurrent first publications.
    db.refresh(space, with_for_update=True)
    latest = db.scalar(
        select(ResearchPublication)
        .where(
            ResearchPublication.workspace_id == space.id,
            ResearchPublication.kind == kind,
            ResearchPublication.key == key,
        )
        .order_by(ResearchPublication.version.desc())
        .limit(1)
    )
    digest = canonical_hash(
        {"kind": kind, "key": key, "title": title, "content": content, "input_refs": refs}
    )
    if latest and latest.sha256 == digest and latest.previous_id == previous_id:
        return latest
    if previous_id != (latest.id if latest else None):
        raise conflict(
            "Publish from the current exact version; an earlier publication already exists."
        )
    publication = persist(
        db,
        ResearchPublication(
            **scope_fields(space),
            author_id=user_id,
            kind=kind,
            key=key,
            title=title,
            version=(latest.version + 1) if latest else 1,
            previous_id=previous_id,
            content=content,
            input_refs=refs,
            sha256=digest,
        ),
    )
    emit(
        db,
        space,
        f"research.{kind}.published",
        f"Published {kind.replace('_', ' ')}: {title}",
        user_id,
        refs={"publication_id": publication.id, "sha256": digest, "version": publication.version},
    )
    if latest:
        emit(
            db,
            space,
            "research.dependency.possibly_stale",
            "A referenced research publication has a newer version",
            user_id,
            refs={"superseded_id": latest.id, "successor_id": publication.id},
        )
    return publication


def create_publication(
    db: Session, user_id: str, space_id: str, data: PublicationCreate
) -> ResearchPublication:
    space = workspace_access(db, user_id, space_id)
    content = data.content
    refs: list[dict[str, Any]] = []

    def ref(identifier: str, kind: str) -> ResearchPublication:
        publication = research_access(db, user_id, identifier, workspace_id=space.id, kind=kind)
        refs.append(publication_ref(publication))
        return publication

    if isinstance(content, CandidateContent):
        ref(content.problem_id, "problem")
    if isinstance(content, SpecContent):
        ref(content.contract_id, "contract")
        ref(content.problem_id, "problem")
        candidate = ref(content.candidate_id, "candidate")
        if candidate.content["problem_id"] != content.problem_id:
            raise Problem(
                422,
                "INVALID_SCIENTIFIC_CONFIGURATION",
                "The candidate belongs to a different problem version.",
            )
        if len(set(content.metric_ids)) != len(content.metric_ids):
            raise Problem(
                422, "INVALID_SCIENTIFIC_CONFIGURATION", "Metric references must be distinct."
            )
        if not set(content.metric_bindings.values()) <= set(content.metric_ids):
            raise Problem(
                422,
                "INVALID_SCIENTIFIC_CONFIGURATION",
                "Metric roles must refer to the spec's exact metric versions.",
            )
        for metric_id in content.metric_ids:
            ref(metric_id, "metric")
        checkpoint = db.get(Checkpoint, content.checkpoint_id)
        if not checkpoint or (
            checkpoint.workspace_id,
            checkpoint.tenant_id,
            checkpoint.project_id,
        ) != (space.id, space.tenant_id, space.project_id):
            raise not_found()
        refs.append(
            {"id": checkpoint.id, "kind": "code_checkpoint", "sha256": checkpoint.manifest_sha256}
        )
    return publish(
        db,
        space,
        user_id,
        kind=content.type,
        key=data.key,
        title=data.title,
        content=content.model_dump(),
        refs=refs,
        previous_id=data.previous_id,
    )


def publication_view(db: Session, publication: ResearchPublication) -> dict[str, Any]:
    from markov.campaigns import stale_inputs

    research_integrity(publication)

    confirmation = db.scalar(
        select(ResearchConfirmation).where(ResearchConfirmation.publication_id == publication.id)
    )
    stale = stale_inputs(db, publication)
    return {
        **record(publication),
        "confirmation": record(confirmation) if confirmation else None,
        "possibly_stale": bool(stale),
        "superseded_input_ids": stale,
    }


def confirmed(db: Session, publication: ResearchPublication) -> bool:
    return (
        db.scalar(
            select(ResearchConfirmation.id).where(
                ResearchConfirmation.publication_id == publication.id,
                ResearchConfirmation.sha256 == publication.sha256,
            )
        )
        is not None
    )
