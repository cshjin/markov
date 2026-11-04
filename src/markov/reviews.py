"""Version-bound human assessments retained in the append-only event trail."""

from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from markov.models import Event, Task


def latest_review(db: Session, task: Task) -> dict[str, Any] | None:
    if task.review_status == "unreviewed":
        return None
    review_version = Event.refs["task_version"].as_integer()
    event = db.scalar(
        select(Event)
        .where(
            Event.workspace_id == task.workspace_id,
            Event.kind == "result.reviewed",
            Event.refs["task_id"].as_string() == task.id,
            # A source task and its event query can straddle a concurrent review
            # in a read-committed write transaction. Freeze the observed version.
            or_(review_version.is_(None), review_version <= task.version),
        )
        .order_by(review_version.desc().nulls_last(), Event.created_at.desc(), Event.id.desc())
        .limit(1)
    )
    if not event:
        return None
    return {
        # Legacy events did not include notes or criterion assessments.
        "note": task.review_note,
        "criteria": [],
        **event.refs,
        "id": event.id,
        "reviewed_by": event.actor_id,
        "created_at": event.created_at,
    }
