"""The objection ledger: structured critique from review seats, and what the synthesis did.

Critique seats (a challenger and a gap-finder) see the lead's draft and raise objections
against a quoted claim, a frozen input path or an acceptance criterion. The synthesis
returns one disposition per objection. Checks here are structural, never semantic: a
ledger records who objected to what and what the lead said it did about it. It never
raises trust, and agreement between models is not verification.
"""

import re
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.errors import Problem
from markov.models import Event, Task
from markov.schemas import Disposition, Objection, ObjectionLedger

PROTOCOL = "1.0"
CRITIQUE_ROLES = ("challenger", "gap_finder")
MAX_PER_SEAT = 8

ROLE_INSTRUCTIONS = {
    "challenger": (
        "You are the challenger. Push back on the draft: claims its sources do not support, "
        "conclusions stronger than the evidence, contradictions, weak methods and wrong "
        "citations."
    ),
    "gap_finder": (
        "You are the gap-finder. Look for what the draft misses: frozen inputs it ignores, "
        "acceptance criteria it does not address, and questions a careful reader would ask."
    ),
}
OBJECTION_CONTRACT = (
    'Besides "summary", "citations" and "unknowns", return "objections": at most '
    f"{MAX_PER_SEAT} items, each "
    '{"kind": "unsupported_claim" | "missing_coverage" | "overreach" | "contradiction" | '
    '"method" | "citation", "severity": "blocker" | "major" | "minor", "target": '
    '{"kind": "claim", "quote": "<exact words from the draft>"} or {"kind": "input", '
    '"path": "<a frozen input path>"} or {"kind": "criterion", "criterion_id": "<an '
    'acceptance criterion id>"}, "rationale": "<why>", "citations": [<frozen input '
    "paths, 'checkpoint' or decision:ID>]}. Raise only objections that matter; an empty "
    "list is a valid answer."
)
DISPOSITION_CONTRACT = (
    'Besides "summary", "citations" and "unknowns", return "dispositions": exactly one per '
    'objection, each {"objection_id": "<id>", "status": "addressed" | "rejected" | '
    '"open", "passage": "<the exact revised words in your summary>" (required when '
    'addressed), "rationale": "<why>" (required when rejected)}. Leaving an objection '
    "without a disposition fails the task."
)


def seats(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Critique seats in a frozen manifest that requires a ledger, in review order."""
    if manifest.get("objection_protocol") != PROTOCOL:
        return []
    found = []
    for role, key in (("challenger", "peer"), ("gap_finder", "gap_finder")):
        agent = manifest.get(key)
        if agent:
            found.append({"role": role, "agent": agent})
    return found


def critique_agent_ids(task: Task) -> list[str]:
    """Every agent besides the lead that must be available for this task to run."""
    manifest = task.manifest or {}
    ids = [task.peer_agent_id] if task.peer_agent_id else []
    gap_finder = manifest.get("gap_finder") or {}
    if gap_finder.get("id"):
        ids.append(gap_finder["id"])
    return ids


def allowed_sources(manifest: dict[str, Any]) -> set[str]:
    """What a result or an objection may cite: only this task's frozen inputs."""
    allowed = (
        {item["path"] for item in manifest["inputs"]}
        | {"checkpoint"}
        | {f"decision:{d['id']}" for d in manifest["decisions"]}
    )
    allowed |= {f"response:{r['request_id']}" for r in manifest.get("human_responses", [])}
    allowed |= {f"research:{r['id']}" for r in manifest.get("research_refs", [])}
    allowed |= {f"annotation:{r['id']}" for r in manifest.get("research_annotations", [])}
    return allowed


def normalize_objections(
    raw: Any, seat: dict[str, Any], manifest: dict[str, Any], first: int
) -> tuple[list[dict[str, Any]], list[str]]:
    """Valid objections from one seat's model output, numbered from `first`.

    Malformed items and citations outside the frozen inputs are dropped and reported,
    never repaired into something the seat did not say.
    """
    notes: list[str] = []
    if not isinstance(raw, list):
        return [], ([] if raw is None else ["The seat's objections were not a list."])
    allowed = allowed_sources(manifest)
    paths = {item["path"] for item in manifest["inputs"]}
    criteria = {item["id"] for item in manifest.get("acceptance_criteria", [])}
    accepted: list[dict[str, Any]] = []
    for item in raw[: MAX_PER_SEAT * 2]:
        if len(accepted) >= MAX_PER_SEAT:
            notes.append(f"Objections beyond {MAX_PER_SEAT} per seat were not recorded.")
            break
        if not isinstance(item, dict):
            notes.append("An objection that was not an object was dropped.")
            continue
        citations = [c for c in item.get("citations") or [] if isinstance(c, str)]
        if set(citations) - allowed:
            notes.append("Citations outside the frozen inputs were removed from an objection.")
        try:
            objection = Objection(
                id=f"obj-{first + len(accepted)}",
                seat=seat["role"],
                agent_id=seat["agent"]["id"],
                kind=item.get("kind"),
                severity=item.get("severity"),
                target=item.get("target"),
                rationale=str(item.get("rationale") or "").strip()[:2000],
                citations=list(dict.fromkeys(c for c in citations if c in allowed))[:20],
            )
        except ValidationError:
            notes.append("A malformed objection was dropped.")
            continue
        target = objection.target
        if (target.kind == "input" and target.path not in paths) or (
            target.kind == "criterion" and target.criterion_id not in criteria
        ):
            notes.append(
                "An objection whose target is not in this task's frozen inputs was dropped."
            )
            continue
        accepted.append(objection.model_dump())
    return accepted, list(dict.fromkeys(notes))


def normalize_dispositions(raw: Any) -> list[dict[str, Any]]:
    """Dispositions as returned; completeness is checked when the result is published."""
    if not isinstance(raw, list):
        return []
    output: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            output.append(
                Disposition(
                    objection_id=str(item.get("objection_id") or ""),
                    status=item.get("status"),
                    passage=_text(item.get("passage")),
                    rationale=_text(item.get("rationale")),
                ).model_dump()
            )
        except ValidationError:
            continue
    return output


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value).strip()[:2000] or None


def _normalized(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def validate_ledger(
    manifest: dict[str, Any], ledger: ObjectionLedger | None, summary: str
) -> dict[str, Any] | None:
    """Structural checks at publication, for every runner. Returns the ledger's state."""
    expected = seats(manifest)
    if not expected:
        if ledger is not None:
            raise Problem(422, "INVALID_LEDGER", "This task has no critique seats to object.")
        return None
    if ledger is None:
        raise Problem(
            422,
            "LEDGER_REQUIRED",
            "This task's critique seats require an objection ledger with the result.",
        )
    agents = {seat["role"]: seat["agent"]["id"] for seat in expected}
    allowed = allowed_sources(manifest)
    paths = {item["path"] for item in manifest["inputs"]}
    criteria = {item["id"] for item in manifest.get("acceptance_criteria", [])}
    identifiers = [objection.id for objection in ledger.objections]
    if len(set(identifiers)) != len(identifiers):
        raise Problem(422, "INVALID_LEDGER", "Objection IDs must be unique.")
    for objection in ledger.objections:
        if agents.get(objection.seat) != objection.agent_id:
            raise Problem(
                422, "INVALID_LEDGER", f"{objection.id} is not from one of this task's seats."
            )
        if set(objection.citations) - allowed:
            raise Problem(
                422, "INVALID_CITATION", "Objections may cite only this task's frozen inputs."
            )
        target = objection.target
        if target.kind == "input" and target.path not in paths:
            raise Problem(
                422, "INVALID_TARGET", f"{objection.id} targets a path that is not a frozen input."
            )
        if target.kind == "criterion" and target.criterion_id not in criteria:
            raise Problem(
                422,
                "UNKNOWN_CRITERION",
                f"{objection.id} targets an acceptance criterion this task does not have.",
            )
    given = [disposition.objection_id for disposition in ledger.dispositions]
    unknown = sorted(set(given) - set(identifiers))
    if unknown or len(set(given)) != len(given):
        raise Problem(
            422,
            "INVALID_LEDGER",
            "Each disposition must answer one raised objection, once: "
            + (", ".join(unknown) if unknown else "duplicate dispositions"),
        )
    missing = [identifier for identifier in identifiers if identifier not in set(given)]
    if missing:
        raise Problem(
            422,
            "INCOMPLETE_LEDGER",
            "The synthesis gave no disposition for "
            + ", ".join(missing)
            + "; an objection is never dropped silently. The result was not published.",
        )
    return ledger_state(ledger.model_dump(), summary)


def ledger_state(ledger: dict[str, Any], summary: str) -> dict[str, Any]:
    """Counts and the blockers a reviewer should see first."""
    severity = {item["id"]: item["severity"] for item in ledger["objections"]}
    statuses = {item["objection_id"]: item for item in ledger["dispositions"]}
    text = _normalized(summary)
    counts = {"addressed": 0, "rejected": 0, "open": 0}
    for disposition in statuses.values():
        counts[disposition["status"]] += 1
    return {
        "objections": len(severity),
        "dispositions": counts,
        "open_blockers": [
            i for i, d in statuses.items() if d["status"] == "open" and severity[i] == "blocker"
        ],
        "rejected_blockers": [
            i for i, d in statuses.items() if d["status"] == "rejected" and severity[i] == "blocker"
        ],
        # Addressed objections whose quoted passage is not in the published summary.
        "unlocated_passages": [
            i
            for i, d in statuses.items()
            if d["status"] == "addressed" and _normalized(d.get("passage") or "") not in text
        ],
    }


def disputes(db: Session, task: Task) -> list[dict[str, Any]]:
    """People's recorded disagreements with dispositions: append-only review events."""
    return [
        {
            "id": event.id,
            "objection_id": event.refs.get("objection_id"),
            "status": event.refs.get("status"),
            "note": event.refs.get("note"),
            "author_id": event.actor_id,
            "created_at": event.created_at,
        }
        for event in db.scalars(
            select(Event)
            .where(
                Event.workspace_id == task.workspace_id,
                Event.kind == "objection.disputed",
                Event.refs["task_id"].as_string() == task.id,
            )
            .order_by(Event.seq)
        )
    ]


def unresolved(db: Session, task: Task) -> list[dict[str, Any]]:
    """Objections a follow-up must carry: still open, or disputed by a person."""
    ledger = (task.result or {}).get("ledger")
    if not ledger:
        return []
    statuses = {item["objection_id"]: item for item in ledger["dispositions"]}
    disputed: dict[str, list[str]] = {}
    for dispute in disputes(db, task):
        disputed.setdefault(dispute["objection_id"], []).append(dispute["note"])
    carried = []
    for objection in ledger["objections"]:
        disposition = statuses.get(objection["id"], {})
        if disposition.get("status") != "open" and objection["id"] not in disputed:
            continue
        carried.append(
            {
                **objection,
                "source_task_id": task.id,
                "disposition": disposition,
                "disputes": disputed.get(objection["id"], []),
            }
        )
    return carried
