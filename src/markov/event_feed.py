"""Snapshot-relative event cursors detect late commits/backfill instead of skipping them."""

import base64
import json
import re
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from markov.errors import Problem
from markov.models import Event
from markov.policy import workspace_access
from markov.views import record


def event_feed(
    db: Session, user_id: str, space_id: str, after: str | None, limit: int = 100
) -> dict[str, Any]:
    space = workspace_access(db, user_id, space_id)
    ordered = (
        select(
            Event.id,
            func.row_number().over(order_by=(Event.created_at, Event.id)).label("sequence"),
        )
        .where(
            Event.workspace_id == space.id,
            Event.tenant_id == space.tenant_id,
            Event.project_id == space.project_id,
        )
        .subquery()
    )
    position = 0
    reset = False
    if after:
        try:
            if len(after) > 1024:
                raise ValueError
            cursor = json.loads(base64.urlsafe_b64decode(after.encode("ascii")))
            if (
                not isinstance(cursor, dict)
                or cursor["workspace_id"] != space.id
                or type(cursor["sequence"]) is not int
                or cursor["sequence"] < 0
                or not isinstance(cursor["id"], str)
                or not re.fullmatch(r"[a-f0-9]{32}", cursor["id"])
            ):
                raise ValueError
            current = db.scalar(select(ordered.c.sequence).where(ordered.c.id == cursor["id"]))
            if current != cursor["sequence"]:
                reset = True
            else:
                position = current
        except (ValueError, KeyError, TypeError, UnicodeError) as error:
            raise Problem(
                422, "INVALID_CURSOR", "Use the cursor returned for this research space."
            ) from error
    rows = db.execute(
        select(Event, ordered.c.sequence)
        .join(ordered, ordered.c.id == Event.id)
        .where(
            ordered.c.sequence > position,
        )
        .order_by(ordered.c.sequence)
        .limit(limit + 1)
    ).all()
    entries = [(cast(Event, row[0]), cast(int, row[1])) for row in rows]
    has_more = len(entries) > limit
    entries = entries[:limit]
    next_cursor = None if reset else after
    if entries:
        last, sequence = entries[-1]
        next_cursor = base64.urlsafe_b64encode(
            json.dumps(
                {"workspace_id": space.id, "id": last.id, "sequence": sequence},
                separators=(",", ":"),
            ).encode()
        ).decode()
    return {
        "events": [{**record(event), "sequence": sequence} for event, sequence in entries],
        "next_cursor": next_cursor,
        "has_more": has_more,
        "reset_required": reset,
        "sequence_scope": "ordered_snapshot; refetch authoritative state after reset",
    }
