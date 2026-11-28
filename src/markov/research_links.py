"""Explicit versioned research dependencies and task-sized context, never private sessions."""

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.models import Checkpoint, Decision, ResearchPublication, Task
from markov.policy import annotation_access, campaign_access, research_access, workspace_access
from markov.research import publication_ref, publish
from markov.security import canonical_hash
from markov.studio_schemas import ResearchCheckpointCreate, ResearchDecisionCreate
from markov.tasks import scope_fields


def freeze_research_context(
    db: Session, user_id: str, space_id: str, publication_ids: list[str], annotation_id: str | None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    annotations = []
    ids = list(publication_ids)
    if annotation_id:
        annotation = annotation_access(db, user_id, annotation_id)
        if annotation.workspace_id != space_id:
            raise not_found()
        ids.append(annotation.figure_id)
        annotations.append(
            {
                "id": annotation.id,
                "figure_id": annotation.figure_id,
                "author_id": annotation.author_id,
                "body": annotation.body,
                "selection": annotation.selection,
                "sha256": annotation.payload_sha256,
            }
        )
    refs = [
        publication_ref(research_access(db, user_id, identifier, workspace_id=space_id))
        for identifier in dict.fromkeys(ids)
    ]
    return refs, annotations


def research_sources(db: Session, task: Task, user_id: str) -> list[dict[str, Any]]:
    sources = []
    for ref in task.manifest.get("research_refs", []):
        publication = research_access(db, user_id, ref["id"], workspace_id=task.workspace_id)
        if publication.sha256 != ref["sha256"]:
            raise Problem(409, "INPUT_INTEGRITY_ERROR", "A frozen research reference changed.")
        sources.append(
            {
                "path": f"research:{publication.id}",
                "sha256": publication.sha256,
                "publication_id": publication.id,
                "content": json.dumps(
                    {
                        "title": publication.title,
                        "kind": publication.kind,
                        "content": publication.content,
                        "input_refs": publication.input_refs,
                    },
                    ensure_ascii=False,
                    allow_nan=False,
                ),
            }
        )
    for ref in task.manifest.get("research_annotations", []):
        annotation = annotation_access(db, user_id, ref["id"])
        if (
            annotation.workspace_id != task.workspace_id
            or annotation.payload_sha256 != ref["sha256"]
        ):
            raise Problem(409, "INPUT_INTEGRITY_ERROR", "A frozen figure annotation changed.")
    return sources


def record_research_decision(
    db: Session, user_id: str, space_id: str, data: ResearchDecisionCreate
) -> ResearchPublication:
    space = workspace_access(db, user_id, space_id)
    db.refresh(space, with_for_update=True)
    checkpoint = db.get(Checkpoint, data.checkpoint_id)
    if not checkpoint or checkpoint.workspace_id != space.id:
        raise not_found()
    refs, _ = freeze_research_context(db, user_id, space.id, data.publication_ids, None)
    previous = None
    if data.previous_id:
        previous = research_access(
            db, user_id, data.previous_id, workspace_id=space.id, kind="decision"
        )
        if previous.author_id != user_id and space.owner_id != user_id:
            raise Problem(
                403, "FORBIDDEN", "Only the decision author or space owner can supersede it."
            )
    # Stable payload retry avoids creating duplicate conventional decision records.
    payload = data.model_dump(exclude={"key", "title", "previous_id"})
    existing = db.scalar(
        select(ResearchPublication)
        .where(
            ResearchPublication.workspace_id == space.id,
            ResearchPublication.kind == "decision",
            ResearchPublication.key == data.key,
        )
        .order_by(ResearchPublication.version.desc())
        .limit(1)
    )
    if (
        existing
        and existing.previous_id == data.previous_id
        and existing.title == data.title
        and existing.content["decision"] == payload
    ):
        return existing
    decision = persist(
        db,
        Decision(
            **scope_fields(space),
            checkpoint_id=checkpoint.id,
            author_id=user_id,
            title=data.title,
            rationale=data.rationale,
            supersedes_id=previous.content["decision_id"] if previous else None,
        ),
    )
    return publish(
        db,
        space,
        user_id,
        kind="decision",
        key=data.key,
        title=data.title,
        content={"type": "decision", "decision_id": decision.id, "decision": payload},
        refs=refs,
        previous_id=data.previous_id,
    )


def prepare_research_checkpoint(
    db: Session, user_id: str, space_id: str, data: ResearchCheckpointCreate
) -> dict[str, Any]:
    from markov.campaigns import budget_view

    space = workspace_access(db, user_id, space_id)
    if len(set(data.publication_ids)) != len(data.publication_ids) or len(
        set(data.campaign_ids)
    ) != len(data.campaign_ids):
        raise Problem(422, "INVALID_MANIFEST", "Checkpoint references must be distinct.")
    refs, _ = freeze_research_context(db, user_id, space.id, data.publication_ids, None)
    campaigns = []
    for identifier in data.campaign_ids:
        campaign = campaign_access(db, user_id, identifier)
        if campaign.workspace_id != space.id:
            raise not_found()
        campaigns.append(
            {
                "id": campaign.id,
                "manifest_sha256": campaign.manifest_sha256,
                "status": campaign.status,
                "version": campaign.version,
                "budgets": budget_view(db, campaign),
            }
        )
    content = {
        "type": "research_checkpoint",
        "goal": space.goal,
        "evaluation_rules": data.evaluation_rules,
        "code_checkpoint_id": space.current_checkpoint_id,
        "publications": refs,
        "campaigns": campaigns,
        "open_questions": data.open_questions,
        "audience_at_publication": {"visibility": space.visibility, "member_ids": space.member_ids},
        "active_tasks": [
            {"id": task.id, "manifest_sha256": task.manifest_sha256, "status": task.status}
            for task in db.scalars(
                select(Task)
                .where(
                    Task.workspace_id == space.id,
                    Task.status.in_(
                        [
                            "queued",
                            "approval_required",
                            "running",
                            "cancellation_requested",
                            "reconciling",
                        ]
                    ),
                )
                .order_by(Task.created_at, Task.id)
                .limit(100)
            )
        ],
        "state_scope": "selected publications/campaigns and up to 100 active tasks; private sessions excluded",
    }
    manifest = {
        "key": data.key,
        "title": data.title,
        "previous_id": data.previous_id,
        "content": content,
        "input_refs": refs,
    }
    return {"manifest": manifest, "manifest_sha256": canonical_hash(manifest)}


def publish_research_checkpoint(
    db: Session, user_id: str, space_id: str, data: ResearchCheckpointCreate, digest: str
) -> ResearchPublication:
    prepared = prepare_research_checkpoint(db, user_id, space_id, data)
    if prepared["manifest_sha256"] != digest:
        raise conflict(
            "Research state changed after preview; inspect the new manifest before publication."
        )
    manifest = prepared["manifest"]
    return publish(
        db,
        workspace_access(db, user_id, space_id),
        user_id,
        kind="research_checkpoint",
        key=data.key,
        title=data.title,
        content=manifest["content"],
        refs=manifest["input_refs"],
        previous_id=data.previous_id,
    )
