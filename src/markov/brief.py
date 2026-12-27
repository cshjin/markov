"""Exploration brief: a catch-up on one exploration, computed for one reader.

A brief is built on request from current records and is never stored. Callers must
already be authorized to read the exploration, and every part of the brief comes from
that exploration. Readiness reasons use the reader's own access, as task views do. The
optional model summary is built only from a brief and the visible discussion, and its
citations are checked against this exploration before anyone sees them.

The last-viewed marker is one person's own event position for one exploration. It only
moves forward, except after the event sequence restarts (a restored database).
"""

import json
import re
import time
from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from markov.collaboration import principals
from markov.config import Settings
from markov.db import persist
from markov.drift import describe, event_cursor, input_drift
from markov.errors import Problem
from markov.models import (
    Agent,
    ArtifactComment,
    ArtifactVersion,
    Checkpoint,
    Decision,
    Event,
    ExplorationView,
    Message,
    StandingRequest,
    Task,
    User,
    WorkRequest,
    Workspace,
)
from markov.objections import disputes_for, unresolved
from markov.policy import can_see_workspace, result_reviewers
from markov.readiness import task_readiness
from markov.tasks import ACTIVE
from markov.views import record

SCHEMA_VERSION = "1.0"
LABEL = "Model summary — not evidence"
OPEN_REQUESTS = ("pending", "approval_required", "accepted")
MAX_ACTIVITY = 20
MAX_SINCE_EVENTS = 100
# Events scanned for the records they changed; older changes are reported as counts only.
MAX_SINCE_SCAN = 1000
MAX_PATHS = 20
MAX_REQUESTS = 100
MAX_REVIEWS = 50
MAX_DECISIONS = 50
MAX_SUPERSEDED = 20
MAX_MESSAGES = 30
# Results scanned for objection ledgers; plain results in between do not hide them.
MAX_LEDGER_SCAN = 500
CITABLE: dict[str, Any] = {
    "checkpoint": Checkpoint,
    "decision": Decision,
    "request": WorkRequest,
    "task": Task,
    "message": Message,
    "standing": StandingRequest,
    "comment": ArtifactComment,
}
# Event references that name a record a reader may want to open.
REFERENCES = (
    "checkpoint_id",
    "decision_id",
    "request_id",
    "task_id",
    "message_id",
    "standing_request_id",
    "comment_id",
    "artifact_id",
)


def _clip(text: str | None, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _marker(
    db: Session, user_id: str, workspace_id: str, *, lock: bool = False
) -> ExplorationView | None:
    query = select(ExplorationView).where(
        ExplorationView.workspace_id == workspace_id, ExplorationView.user_id == user_id
    )
    return db.scalar(query.with_for_update() if lock else query)


def marker_view(marker: ExplorationView | None) -> dict[str, Any] | None:
    return {"seq": marker.seq, "viewed_at": marker.viewed_at} if marker else None


def exploration_cursor(db: Session, workspace_id: str) -> int:
    """The latest event position in this exploration; other teams' activity never moves it."""
    latest = event_cursor(db)
    return (
        db.scalar(
            select(func.max(Event.seq)).where(
                Event.workspace_id == workspace_id, Event.seq <= latest
            )
        )
        or 0
    )


def mark_viewed(db: Session, user_id: str, workspace: Workspace, cursor: int) -> dict[str, Any]:
    """Record that the reader has caught up to `cursor`, never past the latest event."""
    now = time.time()
    marker = _marker(db, user_id, workspace.id, lock=True)
    if marker is None:
        try:
            with db.begin_nested():
                marker = persist(
                    db,
                    ExplorationView(
                        tenant_id=workspace.tenant_id,
                        project_id=workspace.project_id,
                        workspace_id=workspace.id,
                        user_id=user_id,
                        seq=0,
                        viewed_at=now,
                    ),
                )
        except IntegrityError:
            # Another request from the same person created it first.
            marker = _marker(db, user_id, workspace.id, lock=True)
            assert marker is not None
    # Read the latest position only while holding the row. Under READ COMMITTED a
    # position read earlier could predate a concurrent mark and look like a restart.
    current = exploration_cursor(db, workspace.id)
    seq = min(cursor, current)
    # Only forward, unless the sequence restarted below the stored position.
    if seq > marker.seq or marker.seq > current:
        marker.seq = seq
        marker.viewed_at = now
    return {**(marker_view(marker) or {}), "cursor": current}


def exploration_brief(
    db: Session,
    user_id: str,
    workspace: Workspace,
    settings: Settings,
    *,
    since: str | None = None,
) -> dict[str, Any]:
    """The brief for a reader already authorized by `workspace_access`.

    `since` is `"last_viewed"` (the reader's marker) or an event position, and adds what
    changed after it. Read sessions use one snapshot, so `cursor` matches the records.
    """
    cursor = exploration_cursor(db, workspace.id)
    marker = _marker(db, user_id, workspace.id)
    sequences = {
        row.id: row.sequence
        for row in db.execute(
            select(Checkpoint.id, Checkpoint.sequence).where(
                Checkpoint.workspace_id == workspace.id
            )
        )
    }
    current = (
        db.get(Checkpoint, workspace.current_checkpoint_id)
        if workspace.current_checkpoint_id
        else None
    )
    accepted = (
        db.get(Checkpoint, workspace.accepted_checkpoint_id)
        if workspace.accepted_checkpoint_id
        else None
    )
    people = principals(db, workspace)
    names = {person["id"]: person for person in people}
    requests = list(
        db.scalars(
            select(WorkRequest)
            .where(WorkRequest.workspace_id == workspace.id, WorkRequest.status.in_(OPEN_REQUESTS))
            .order_by(WorkRequest.created_at, WorkRequest.id)
            .limit(MAX_REQUESTS)
        )
    )
    task_ids = [r.task_id for r in requests if r.target_kind == "agent" and r.task_id]
    open_tasks = (
        list(
            db.scalars(
                select(Task).where(
                    Task.id.in_(task_ids),
                    Task.workspace_id == workspace.id,
                    Task.status.in_(ACTIVE),
                )
            )
        )
        if task_ids
        else []
    )
    reviews = list(
        db.scalars(
            select(Task)
            .where(
                Task.workspace_id == workspace.id,
                Task.status == "succeeded",
                Task.review_status == "unreviewed",
            )
            .order_by(Task.finished_at.desc())
            .limit(MAX_REVIEWS)
        )
    )
    drift = input_drift(db, [*open_tasks, *reviews])
    totals = {
        "open_requests": db.scalar(
            select(func.count())
            .select_from(WorkRequest)
            .where(WorkRequest.workspace_id == workspace.id, WorkRequest.status.in_(OPEN_REQUESTS))
        )
        or 0,
        "awaiting_review": db.scalar(
            select(func.count())
            .select_from(Task)
            .where(
                Task.workspace_id == workspace.id,
                Task.status == "succeeded",
                Task.review_status == "unreviewed",
            )
        )
        or 0,
        "open_comments": db.scalar(
            select(func.count())
            .select_from(ArtifactComment)
            .where(
                ArtifactComment.workspace_id == workspace.id,
                ArtifactComment.project_id == workspace.project_id,
                ArtifactComment.tenant_id == workspace.tenant_id,
                ArtifactComment.status == "open",
            )
        )
        or 0,
    }
    open_requests = _open_requests(
        db, user_id, workspace, settings, requests, {task.id: task for task in open_tasks}, names
    )
    decisions = _decisions(db, workspace.id, sequences)
    since_block = _since(db, user_id, workspace.id, cursor, marker, since) if since else None
    open_objections = _open_objections(db, workspace.id)
    from markov.standing import brief_waiting_for

    waiting_for = brief_waiting_for(db, workspace)
    shown = _shown_ids(current, accepted, decisions, open_requests, reviews)
    shown.update(item["task_id"] for item in open_objections)
    shown.update(item["id"] for item in waiting_for)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": time.time(),
        "cursor": cursor,
        "exploration": {
            "id": workspace.id,
            "title": workspace.title,
            "goal": workspace.goal,
            "status": workspace.status,
            "visibility": workspace.visibility,
            "owner_id": workspace.owner_id,
            "created_at": workspace.created_at,
            "updated_at": workspace.updated_at,
        },
        "checkpoints": {
            "count": len(sequences),
            "current": _checkpoint(current),
            "accepted": _checkpoint(accepted),
            "difference": _difference(db, accepted, current),
        },
        "decisions": decisions,
        "open_requests": open_requests,
        "waiting_for": waiting_for,
        "awaiting_review": [_review(db, workspace, task, drift[task.id]) for task in reviews],
        "totals": totals,
        "truncated": {
            "open_requests": totals["open_requests"]
            > sum(len(group["requests"]) for group in open_requests),
            "awaiting_review": totals["awaiting_review"] > len(reviews),
        },
        "input_drift": [
            {
                "task_id": task.id,
                "title": task.title,
                "status": task.status,
                "review_status": task.review_status,
                "summary": describe(drift[task.id]),
                "counts": drift[task.id]["counts"],
                "basis_sequence": drift[task.id]["basis"]["sequence"],
                "current_sequence": drift[task.id]["current"]["sequence"],
            }
            for task in [*open_tasks, *reviews]
            if drift[task.id]["material"]
        ],
        "open_objections": open_objections,
        "recent_activity": [
            record(event)
            for event in db.scalars(
                select(Event)
                .where(Event.workspace_id == workspace.id, Event.seq <= cursor)
                .order_by(Event.seq.desc())
                .limit(MAX_ACTIVITY)
            )
        ],
        "last_viewed": marker_view(marker),
        "since": _visible_since(since_block, shown),
        "principals": people,
    }


def _checkpoint(checkpoint: Checkpoint | None) -> dict[str, Any] | None:
    if not checkpoint:
        return None
    manifest = checkpoint.manifest or {}
    return {
        "id": checkpoint.id,
        "sequence": checkpoint.sequence,
        "title": checkpoint.title,
        "summary": _clip(checkpoint.summary, 1200),
        "author_id": checkpoint.author_id,
        "created_at": checkpoint.created_at,
        "findings": [_clip(item, 300) for item in manifest.get("findings", [])[:10]],
        "risks": [_clip(item, 300) for item in manifest.get("risks", [])[:10]],
        "files": len(manifest.get("files", [])),
    }


def _difference(
    db: Session, accepted: Checkpoint | None, current: Checkpoint | None
) -> dict[str, Any] | None:
    """How the current checkpoint's files differ from the accepted one's."""
    if not accepted or not current or accepted.id == current.id:
        return None
    files: dict[str, dict[str, str]] = defaultdict(dict)
    for row in db.execute(
        select(ArtifactVersion.checkpoint_id, ArtifactVersion.path, ArtifactVersion.sha256).where(
            ArtifactVersion.workspace_id == current.workspace_id,
            ArtifactVersion.checkpoint_id.in_([accepted.id, current.id]),
        )
    ):
        files[row.checkpoint_id][row.path] = row.sha256
    before, after = files[accepted.id], files[current.id]
    shared = set(before) & set(after)
    added = sorted(set(after) - set(before))
    missing = sorted(set(before) - set(after))
    changed = sorted(path for path in shared if before[path] != after[path])
    return {
        "from": {"checkpoint_id": accepted.id, "sequence": accepted.sequence},
        "to": {"checkpoint_id": current.id, "sequence": current.sequence},
        "later_checkpoints": current.sequence - accepted.sequence,
        "added": added[:MAX_PATHS],
        "changed": changed[:MAX_PATHS],
        "not_in_current": missing[:MAX_PATHS],
        "counts": {
            "added": len(added),
            "changed": len(changed),
            "not_in_current": len(missing),
            "unchanged": len(shared) - len(changed),
        },
    }


def _decisions(db: Session, workspace_id: str, sequences: dict[str, int]) -> dict[str, Any]:
    decisions = list(
        db.scalars(
            select(Decision)
            .where(Decision.workspace_id == workspace_id)
            .order_by(Decision.created_at.desc(), Decision.id.desc())
        )
    )
    successor = {d.supersedes_id: d.id for d in decisions if d.supersedes_id}

    def view(decision: Decision) -> dict[str, Any]:
        item = {
            "id": decision.id,
            "title": decision.title,
            "rationale": _clip(decision.rationale, 600),
            "checkpoint_id": decision.checkpoint_id,
            "checkpoint_sequence": sequences.get(decision.checkpoint_id),
            "author_id": decision.author_id,
            "accepts_checkpoint": decision.accepts_checkpoint,
            "supersedes_id": decision.supersedes_id,
            "created_at": decision.created_at,
        }
        if decision.id in successor:
            item["superseded_by"] = successor[decision.id]
        return item

    in_effect = [view(d) for d in decisions if d.id not in successor]
    superseded = [view(d) for d in decisions if d.id in successor]
    return {
        "in_effect": in_effect[:MAX_DECISIONS],
        "superseded": superseded[:MAX_SUPERSEDED],
        "counts": {"in_effect": len(in_effect), "superseded": len(superseded)},
    }


def _addressee(db: Session, kind: str, principal_id: str, names: dict[str, Any]) -> dict[str, Any]:
    known = names.get(principal_id)
    if known:
        return {"kind": kind, "id": principal_id, "name": known["name"], "handle": known["handle"]}
    row: User | Agent | None = (
        db.get(User, principal_id) if kind == "human" else db.get(Agent, principal_id)
    )
    return {
        "kind": kind,
        "id": principal_id,
        "name": row.name if row else "Unavailable",
        "handle": row.handle if row else "",
    }


def _open_requests(
    db: Session,
    user_id: str,
    workspace: Workspace,
    settings: Settings,
    requests: list[WorkRequest],
    tasks: dict[str, Task],
    names: dict[str, Any],
) -> list[dict[str, Any]]:
    """Open requests grouped by whom they wait on, each with the reason it is waiting."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for request in requests:
        if request.target_kind == "agent":
            task = tasks.get(request.task_id or "")
            if not task:
                continue
            observation = task_readiness(db, task, user_id, settings)
            readiness = {key: observation[key] for key in ("code", "summary", "next_action")}
            status = task.status
        else:
            status = request.status
            if can_see_workspace(db, request.target_id, workspace.id):
                readiness = {
                    "code": "awaiting_answer",
                    "summary": "Waiting for the addressed person to answer.",
                    "next_action": "Only the addressed person can answer this request.",
                }
            else:
                readiness = {
                    "code": "addressee_access_removed",
                    "summary": "The addressed person no longer has access to this exploration.",
                    "next_action": "Ask the exploration owner to restore their access, or address someone else.",
                }
        groups[(request.target_kind, request.target_id)].append(
            {
                "request_id": request.id,
                "task_id": request.task_id,
                "title": request.title,
                "kind": request.kind,
                "status": status,
                "requester_id": request.requester_id,
                "created_at": request.created_at,
                "readiness": readiness,
            }
        )
    output: list[dict[str, Any]] = [
        {"addressee": _addressee(db, kind, principal_id, names), "requests": items}
        for (kind, principal_id), items in groups.items()
    ]
    output.sort(key=lambda group: (-len(group["requests"]), group["addressee"]["name"].lower()))
    return output


def _review(db: Session, workspace: Workspace, task: Task, drift: dict[str, Any]) -> dict[str, Any]:
    reviewers = {
        person
        for person in result_reviewers(db, task, workspace)
        if can_see_workspace(db, person, workspace.id)
    }
    return {
        "task_id": task.id,
        "title": task.title,
        "agent_id": task.agent_id,
        "requester_id": task.requester_id,
        "finished_at": task.finished_at,
        "checkpoint_sequence": task.manifest.get("checkpoint", {}).get("sequence"),
        "reviewer_ids": sorted(reviewers),
        "material_drift": drift["material"],
    }


def _shown_ids(
    current: Checkpoint | None,
    accepted: Checkpoint | None,
    decisions: dict[str, Any],
    open_requests: list[dict[str, Any]],
    reviews: list[Task],
) -> set[str]:
    """Records the brief itself lists, which are the only ones marked as changed."""
    shown = {checkpoint.id for checkpoint in (current, accepted) if checkpoint}
    shown.update(item["id"] for item in [*decisions["in_effect"], *decisions["superseded"]])
    for group in open_requests:
        for item in group["requests"]:
            shown.update(filter(None, (item["request_id"], item["task_id"])))
    shown.update(task.id for task in reviews)
    return shown


def _visible_since(block: dict[str, Any] | None, shown: set[str]) -> dict[str, Any] | None:
    if block is None:
        return None
    changed = set(block.pop("changed_ids"))
    return {**block, "changed_ids": sorted(changed & shown)}


def _open_objections(db: Session, workspace_id: str) -> list[dict[str, Any]]:
    """Objections left open, or disputed by a person, on results not yet accepted."""
    tasks = [
        task
        for task in db.scalars(
            select(Task)
            .where(
                Task.workspace_id == workspace_id,
                Task.status == "succeeded",
                Task.review_status != "accepted",
            )
            .order_by(Task.finished_at.desc())
            .limit(MAX_LEDGER_SCAN)
        )
        if (task.result or {}).get("ledger")
    ][:MAX_REVIEWS]
    found = disputes_for(db, workspace_id, [task.id for task in tasks])
    output = []
    for task in tasks:
        for objection in unresolved(db, task, found.get(task.id, [])):
            if objection["source_task_id"] != task.id:
                continue  # Inherited objections are listed with the result that raised them.
            target = objection["target"]
            output.append(
                {
                    "task_id": task.id,
                    "task_title": task.title,
                    "objection_id": objection["id"],
                    "seat": objection["seat"],
                    "kind": objection["kind"],
                    "severity": objection["severity"],
                    "target": target.get("quote")
                    or target.get("path")
                    or target.get("criterion_id"),
                    "status": objection["disposition"].get("status"),
                    "disputed": bool(objection["disputes"]),
                }
            )
    return output


def _since(
    db: Session,
    user_id: str,
    workspace_id: str,
    cursor: int,
    marker: ExplorationView | None,
    since: str,
) -> dict[str, Any]:
    """What other people and agents changed after a position, newest first."""
    after = (marker.seq if marker else 0) if since == "last_viewed" else int(since)
    # A position past the latest event means the sequence restarted: show everything.
    reset = after > cursor
    if reset:
        after = 0
    others = (
        Event.workspace_id == workspace_id,
        Event.seq > after,
        Event.seq <= cursor,
        ~((Event.actor_kind == "human") & (Event.actor_id == user_id)),
    )
    counts = {
        kind: count
        for kind, count in db.execute(
            select(Event.kind, func.count()).where(*others).group_by(Event.kind)
        )
    }
    events = list(
        db.scalars(select(Event).where(*others).order_by(Event.seq.desc()).limit(MAX_SINCE_EVENTS))
    )
    scanned: list[dict[str, Any]] = list(
        db.scalars(
            select(Event.refs).where(*others).order_by(Event.seq.desc()).limit(MAX_SINCE_SCAN)
        )
    )
    changed = {str(refs[key]) for refs in scanned for key in REFERENCES if (refs or {}).get(key)}
    total = sum(counts.values())
    return {
        "after": after,
        "marker": marker_view(marker) if since == "last_viewed" else None,
        "reset": reset,
        "total": total,
        "counts": counts,
        "events": [record(event) for event in events],
        "truncated": total > len(events),
        "changed_ids": sorted(changed),
    }


def summary_input(
    db: Session, workspace: Workspace, brief: dict[str, Any], budget: int
) -> dict[str, Any]:
    """The model's whole view: the reader's brief and the discussion they can read.

    It is trimmed to `budget` characters, least important first, and says what it left
    out, so the model never reads a silently shortened brief.
    """
    people = {p["id"]: p for p in brief["principals"]}

    def who(principal_id: str | None) -> str:
        person = people.get(principal_id or "")
        return f"{person['name']} (@{person['handle']})" if person else "someone without access"

    since = brief.get("since")
    query = select(Message).where(Message.workspace_id == workspace.id)
    if since:
        window = {
            str(event["refs"]["message_id"])
            for event in since["events"]
            if event["refs"].get("message_id")
        }
        query = query.where(Message.id.in_(window))
    messages = list(db.scalars(query.order_by(Message.created_at.desc()).limit(MAX_MESSAGES)))
    checkpoints = brief["checkpoints"]
    decisions = brief["decisions"]
    material: dict[str, Any] = {
        # Present only for "since you last looked": the window the summary should lead with.
        **({"since": {key: since[key] for key in ("after", "total", "counts")}} if since else {}),
        "exploration": {
            "title": workspace.title,
            "goal": _clip(workspace.goal, 2000),
            "status": workspace.status,
            "owner": who(workspace.owner_id),
        },
        "current_checkpoint": checkpoints["current"],
        "accepted_checkpoint": checkpoints["accepted"],
        "difference_from_accepted": checkpoints["difference"],
        "decisions_in_effect": [
            {key: d[key] for key in ("id", "title", "rationale", "checkpoint_sequence")}
            | {"author": who(d["author_id"])}
            for d in decisions["in_effect"]
        ],
        "superseded_decisions": [
            {"id": d["id"], "title": d["title"], "superseded_by": d["superseded_by"]}
            for d in decisions["superseded"]
        ],
        "open_requests": [
            {
                "waiting_on": f"{group['addressee']['name']} (@{group['addressee']['handle']})",
                "requests": [
                    {
                        "request_id": item["request_id"],
                        "task_id": item["task_id"],
                        "title": item["title"],
                        "kind": item["kind"],
                        "status": item["status"],
                        "requested_by": who(item["requester_id"]),
                        "why_waiting": item["readiness"]["summary"],
                    }
                    for item in group["requests"]
                ],
            }
            for group in brief["open_requests"]
        ],
        "waiting_for": [
            {
                "id": item["id"],
                "summary": item["summary"],
                "creator": who(item["creator_id"]),
                "firings_used": item["firings_used"],
                "max_firings": item["max_firings"],
            }
            for item in brief.get("waiting_for", [])
        ],
        "results_awaiting_review": [
            {
                "task_id": item["task_id"],
                "title": item["title"],
                "reviewers": [who(reviewer) for reviewer in item["reviewer_ids"]],
            }
            for item in brief["awaiting_review"]
        ],
        "open_objections": [
            {key: item[key] for key in ("task_id", "objection_id", "severity", "kind", "status")}
            | {"target": _clip(item["target"], 200), "disputed": item["disputed"]}
            for item in brief["open_objections"]
        ],
        "material_input_drift": [
            {"task_id": item["task_id"], "title": item["title"], "summary": item["summary"]}
            for item in brief["input_drift"]
        ],
        "activity": [
            {
                "kind": event["kind"],
                "summary": event["summary"],
                "refs": {key: event["refs"][key] for key in REFERENCES if event["refs"].get(key)},
            }
            for event in (since["events"] if since else brief["recent_activity"])
        ],
        "messages": [
            {
                "id": message.id,
                "author": who(message.on_behalf_of)
                if message.actor_kind == "human"
                else f"agent {who(message.actor_id)}",
                "body": _clip(message.body, 1500),
            }
            for message in reversed(messages)
        ],
    }
    return _fit(material, budget)


# Dropped first when the summary's input is too long, oldest items first.
TRIM_ORDER = (
    "messages",
    "activity",
    "superseded_decisions",
    "waiting_for",
    "results_awaiting_review",
    "material_input_drift",
    "open_objections",
    "open_requests",
    "decisions_in_effect",
)


def _fit(material: dict[str, Any], budget: int) -> dict[str, Any]:
    omitted: dict[str, int] = {}

    def size() -> int:
        return len(json.dumps({**material, "omitted": omitted}, ensure_ascii=False))

    for key in TRIM_ORDER:
        while material[key] and size() > budget:
            # Messages are oldest first; everything else lists the newest first.
            material[key].pop(0 if key == "messages" else -1)
            omitted[key] = omitted.get(key, 0) + 1
    if size() > budget:
        raise Problem(
            422,
            "BRIEF_TOO_LARGE",
            "Even the shortest brief is larger than the model's context budget.",
        )
    material["omitted"] = omitted
    return material


KINDS = "checkpoint|decision|request|task|message|standing_request|standing|comment"
# A bracket holding at least one `kind:token` is a citation group, whatever else it says.
# Outside brackets, only a `kind:` followed by an ID-shaped token counts, so prose such as
# "task: draft the summary" is left alone.
CITATION_SCAN = re.compile(
    rf"\[(?P<group>[^\[\]]{{1,400}})\]|\b(?P<bare>(?:{KINDS})\s*:\s*[a-f0-9]{{32}})\b",
    re.IGNORECASE,
)
REFERENCE = re.compile(rf"\b({KINDS})\s*:\s*([A-Za-z0-9_-]{{1,64}})", re.IGNORECASE)
RECORD_ID = re.compile(r"[a-f0-9]{32}", re.IGNORECASE)
# Words a model puts between references, as in "[see checkpoint:A and decision:B]".
CONNECTORS = re.compile(r"(?:\s|[,;.]|\band\b|\bsee\b|\balso\b|\bcf\b)*", re.IGNORECASE)


def _canonical_kind(kind: str) -> str:
    lowered = kind.lower()
    return "standing" if lowered == "standing_request" else lowered


def _references(source: str) -> list[tuple[str, str]]:
    """The `kind:ID` references in a bracket group or a bare match.

    A group made only of references counts whatever its tokens look like, so an invalid
    ID is rejected rather than ignored. In a group that also holds prose, only ID-shaped
    tokens count, so "[see task: draft it]" stays text.
    """
    matches = list(REFERENCE.finditer(source))
    if not CONNECTORS.fullmatch(REFERENCE.sub(" ", source)):
        matches = [match for match in matches if RECORD_ID.fullmatch(match.group(2))]
    return [(_canonical_kind(match.group(1)), match.group(2).lower()) for match in matches]


def check_citations(db: Session, workspace: Workspace, text: str) -> dict[str, Any]:
    """Keep citations of records in this exploration; remove and report every other one.

    Every reference the model wrote is found, in any bracket form or bare with an ID, and
    kept ones are rewritten canonically. A rejected citation never says whether the ID
    exists elsewhere.
    """
    found: list[tuple[re.Match[str], list[tuple[str, str]]]] = []
    for match in CITATION_SCAN.finditer(text):
        refs = _references(match.group("group") or match.group("bare"))
        if refs:
            found.append((match, refs))
    wanted: dict[str, set[str]] = defaultdict(set)
    for _, refs in found:
        for kind, identifier in refs:
            wanted[kind].add(identifier)
    labels: dict[tuple[str, str], str] = {}
    comment_artifacts: dict[str, str] = {}
    for kind, identifiers in wanted.items():
        model = CITABLE[kind]
        rows: list[Any] = list(
            db.scalars(
                select(model).where(
                    model.id.in_(identifiers),
                    model.workspace_id == workspace.id,
                    model.project_id == workspace.project_id,
                    model.tenant_id == workspace.tenant_id,
                )
            )
        )
        for row in rows:
            labels[(kind, row.id)] = _citation_label(db, kind, row)
            if kind == "comment":
                comment_artifacts[row.id] = row.artifact_id
    citations: dict[str, dict[str, Any]] = {}
    rejected: dict[str, dict[str, Any]] = {}
    pieces: list[str] = []
    last = 0
    for match, refs in found:
        kept = []
        for kind, identifier in refs:
            ref = f"{kind}:{identifier}"
            if (kind, identifier) in labels:
                entry: dict[str, Any] = {
                    "ref": ref,
                    "kind": kind,
                    "id": identifier,
                    "label": labels[(kind, identifier)],
                }
                if kind == "comment" and identifier in comment_artifacts:
                    entry["artifact_id"] = comment_artifacts[identifier]
                citations.setdefault(ref, entry)
                kept.append(f"[{ref}]")
            else:
                rejected.setdefault(ref, {"ref": ref, "reason": "not_in_exploration"})
        pieces.append(text[last : match.start()])
        pieces.append(" ".join(dict.fromkeys(kept)) if kept else "[citation removed]")
        last = match.end()
    pieces.append(text[last:])
    return {
        "text": "".join(pieces),
        "citations": list(citations.values()),
        "rejected_citations": list(rejected.values()),
    }


def _citation_label(db: Session, kind: str, row: Any) -> str:
    if kind == "checkpoint":
        return f"c{row.sequence} · {row.title}"
    if kind == "message":
        line = next((line.strip() for line in (row.body or "").splitlines() if line.strip()), "")
        return _clip(line, 80) or "Message"
    if kind == "standing":
        from markov.standing import describe_rule

        return _clip(describe_rule(db, row), 80)
    if kind == "comment":
        from markov.comments import format_line_anchor

        artifact = db.get(ArtifactVersion, row.artifact_id)
        path = artifact.path if artifact else "artifact"
        anchor = format_line_anchor(row.line_start, row.line_end)
        prefix = f"{path} ({anchor})" if anchor else path
        line = next((part.strip() for part in (row.body or "").splitlines() if part.strip()), "")
        return _clip(f"{prefix}: {line}" if line else f"Comment on {prefix}", 80)
    return str(row.title)


def describe_counts(counts: dict[str, int]) -> str:
    """One line for terminals, such as `3 decision.recorded, 1 checkpoint.published`."""
    return ", ".join(f"{count} {kind}" for kind, count in Counter(counts).most_common())
