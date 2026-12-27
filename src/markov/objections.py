"""The objection ledger: structured critique from review seats, and what the synthesis did.

Critique seats (a challenger and a gap-finder) see the lead's draft and raise objections
against a quoted claim, a frozen input path or an acceptance criterion. The synthesis
returns one disposition per objection. Checks here are structural, never semantic: a
ledger records who objected to what and what the lead said it did about it. It never
raises trust, and agreement between models is not verification.
"""

import json
import math
import re
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.errors import Problem
from markov.models import Event, Task
from markov.schemas import Disposition, Objection, ObjectionLedger, ResultPayload, SeatOutcome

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
REPAIR_CONTRACT = (
    'Return a JSON object with one key, "dispositions": one per objection listed, each '
    '{"objection_id": "<id>", "status": "addressed" | "rejected" | "open", "passage": '
    '"<the exact words in the final summary that address it>" (required when addressed), '
    '"rationale": "<why>" (required when rejected)}. Do not repeat the summary.'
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
    """Every critique seat agent besides the lead that must be available for this task to run."""
    manifest = task.manifest or {}
    ids = [task.peer_agent_id] if task.peer_agent_id else []
    gap_finder = manifest.get("gap_finder") or {}
    if gap_finder.get("id"):
        ids.append(gap_finder["id"])
    return ids


def secondary_agent_ids(task: Task) -> list[str]:
    """Every non-lead collaboration seat (challenger, gap-finder, roundtable) for this task."""
    manifest = task.manifest or {}
    ids = critique_agent_ids(task)
    for member in manifest.get("roundtable") or []:
        if isinstance(member, dict) and isinstance(member.get("id"), str) and member["id"]:
            ids.append(member["id"])
    return list(dict.fromkeys(ids))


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
    if manifest.get("source_comment") and manifest["source_comment"].get("id"):
        allowed.add(f"comment:{manifest['source_comment']['id']}")
    return allowed


SEAT_LABELS = {"challenger": "challenger", "gap_finder": "gap-finder"}


def seat_label(seat: dict[str, Any]) -> str:
    return f"The {SEAT_LABELS[seat['role']]} (@{seat['agent'].get('handle', 'agent')})"


def normalize_objections(
    raw: Any, seat: dict[str, Any], manifest: dict[str, Any], first: int
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """Valid objections from one seat's model output, numbered from `first`.

    Returns the objections, notes for the result's unknowns, and the seat's outcome.
    Malformed items and citations outside the frozen inputs are dropped and reported,
    never repaired into something the seat did not say. A seat that returned no
    structured objections is recorded as such, never as having raised none.
    """
    label = seat_label(seat)
    outcome = {
        "role": seat["role"],
        "agent_id": seat["agent"]["id"],
        "structured": isinstance(raw, list),
        "raised": 0,
        "dropped": 0,
    }
    if not isinstance(raw, list):
        return (
            [],
            [
                f"{label} returned no structured objections; its review is in the "
                "discussion but not in the ledger."
            ],
            outcome,
        )
    allowed = allowed_sources(manifest)
    paths = {item["path"] for item in manifest["inputs"]}
    criteria = {item["id"] for item in manifest.get("acceptance_criteria", [])}
    accepted: list[dict[str, Any]] = []
    counts = {"malformed": 0, "target": 0, "citations": 0, "over": 0}
    for item in raw:
        if len(accepted) >= MAX_PER_SEAT:
            counts["over"] += 1
            continue
        try:
            given = item.get("citations")
            if isinstance(given, str):
                given = [given]
            listed = given if isinstance(given, list) else []
            named = list(dict.fromkeys(c.strip() for c in listed if isinstance(c, str)))
            objection = Objection(
                id=f"obj-{first + len(accepted)}",
                seat=seat["role"],
                agent_id=seat["agent"]["id"],
                kind=_token(item.get("kind")),
                severity=_token(item.get("severity")),
                target=_target(item.get("target")),
                rationale=str(item.get("rationale") or "").strip()[:2000],
                citations=[c for c in named if c in allowed][:20],
            )
        except (AttributeError, TypeError, ValueError, ValidationError):
            counts["malformed"] += 1
            continue
        target = objection.target
        if (target.kind == "input" and target.path not in paths) or (
            target.kind == "criterion" and target.criterion_id not in criteria
        ):
            counts["target"] += 1
            continue
        # Counted only for kept objections: a dropped one is reported as dropped.
        if (
            (given is not None and not isinstance(given, list))
            or any(not isinstance(c, str) for c in listed)
            or len(objection.citations) < len(named)
        ):
            counts["citations"] += 1
        accepted.append(objection.model_dump())
    notes = []
    if counts["malformed"]:
        notes.append(f"{label}: {counts['malformed']} malformed objection(s) were dropped.")
    if counts["target"]:
        notes.append(
            f"{label}: {counts['target']} objection(s) aimed outside this task's frozen "
            "inputs or acceptance conditions were dropped."
        )
    if counts["citations"]:
        notes.append(
            f"{label}: citations outside the frozen inputs were removed from "
            f"{counts['citations']} objection(s)."
        )
    if counts["over"]:
        notes.append(
            f"{label}: {counts['over']} objection(s) beyond {MAX_PER_SEAT} were not recorded."
        )
    outcome["raised"] = len(accepted)
    outcome["dropped"] = counts["malformed"] + counts["target"] + counts["over"]
    return accepted, notes, outcome


def _token(value: Any) -> Any:
    """ "Unsupported claim", "unsupported-claim" and "Unsupported_Claim" are one kind."""
    if not isinstance(value, str):
        return value
    return re.sub(r"[\s-]+", "_", value.strip().lower())


TARGET_FIELDS = {"claim": "quote", "input": "path", "criterion": "criterion_id"}


def _target(value: Any) -> Any:
    """The target's kind and the one field that kind uses, trimmed; other keys are ignored."""
    if not isinstance(value, dict):
        return value
    kind = _token(value.get("kind"))
    field = TARGET_FIELDS.get(kind) if isinstance(kind, str) else None
    found = value.get(field) if field else None
    if not isinstance(found, str):
        return {"kind": kind}  # Fails validation: the kind's field is missing.
    found = found.strip()
    if field == "quote":
        found = found[:1000]
    elif field == "criterion_id":
        found = found.lower()
    return {"kind": kind, field: found}


def normalize_dispositions(
    raw: Any, objection_ids: list[str]
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Usable dispositions, problems that leave an objection unanswered, and notes.

    Answers to objections nobody raised and exact duplicates are dropped with a note;
    conflicting or malformed answers are problems, and completeness is checked when the
    result is published.
    """
    known = set(objection_ids)
    chosen: dict[str, dict[str, Any]] = {}
    problems: list[str] = []
    notes: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            problems.append("an answer that was not an object")
            continue
        identifier = str(item.get("objection_id") or "").strip().lower()
        raw_status = str(item.get("status") or "").strip()
        status = raw_status.lower()
        if identifier not in known:
            notes.append(
                f"The synthesis answered {identifier or 'an unnamed objection'}, "
                "which no seat raised; that answer was dropped."
            )
            continue
        try:
            disposition = Disposition(
                objection_id=identifier,
                status=status,
                passage=_text(item.get("passage")),
                rationale=_text(item.get("rationale")),
            ).model_dump()
        except ValidationError:
            from markov.snapshots import redact_diagnostic_text

            safe_status = redact_diagnostic_text(raw_status, single_line=True)[:40]
            reason = (
                "addressed without the revised passage"
                if status == "addressed"
                else "rejected without a rationale"
                if status == "rejected"
                else f"an unknown status {safe_status!r}"
            )
            problems.append(f"{identifier}: {reason}")
            continue
        previous = chosen.get(identifier)
        if previous and previous != disposition:
            problems.append(f"{identifier}: two different answers")
            chosen[identifier] = {"conflict": True}
            continue
        if previous:
            notes.append(f"A duplicate answer to {identifier} was merged.")
        chosen[identifier] = disposition
    usable = [d for d in chosen.values() if not d.get("conflict")]
    return usable, list(dict.fromkeys(problems)), list(dict.fromkeys(notes))


def _text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value).strip()[:2000] or None


def _normalized(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def validate_ledger(
    manifest: dict[str, Any],
    ledger: ObjectionLedger | None,
    summary: str,
    published: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Structural checks at publication, for every runner. Returns the ledger's state.

    `published` is the stored (redacted) form of the ledger, which the state describes.
    """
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
    roles = [outcome.role for outcome in ledger.seats]
    if len(set(roles)) != len(roles):
        raise Problem(422, "INVALID_LEDGER", "Each seat outcome appears at most once.")
    for outcome in ledger.seats:
        if agents.get(outcome.role) != outcome.agent_id:
            raise Problem(
                422, "INVALID_LEDGER", "A seat outcome names a seat this task does not have."
            )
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
    return ledger_state(published or ledger.model_dump(), summary)


def redacted(ledger: dict[str, Any]) -> dict[str, Any]:
    """The stored ledger, with the same credential redaction as the result's summary."""
    from markov.snapshots import redact_secrets

    def clean(value: str | None) -> str | None:
        return redact_secrets(value) if value else value

    return {
        **ledger,
        "objections": [
            {
                **item,
                "rationale": clean(item["rationale"]),
                "target": {**item["target"], "quote": clean(item["target"].get("quote"))},
            }
            for item in ledger["objections"]
        ],
        "dispositions": [
            {
                **item,
                "passage": clean(item.get("passage")),
                "rationale": clean(item.get("rationale")),
            }
            for item in ledger["dispositions"]
        ],
    }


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
        # Each seat's outcome, so "raised nothing" and "returned nothing usable" differ.
        "seats": ledger.get("seats", []),
    }


def disputes(db: Session, task: Task) -> list[dict[str, Any]]:
    """People's recorded disagreements with dispositions: append-only review events."""
    return disputes_for(db, task.workspace_id, [task.id]).get(task.id, [])


def dispute_view(event: Event) -> dict[str, Any]:
    return {
        "id": event.id,
        "objection_id": event.refs.get("objection_id"),
        "status": event.refs.get("status"),
        "note": event.refs.get("note"),
        "author_id": event.actor_id,
        "created_at": event.created_at,
    }


MAX_PLAIN_HOPS = 20


def dispute_events_for(
    db: Session,
    workspace_id: str,
    task_ids: list[str],
    *,
    committed_only: bool = False,
) -> list[Event]:
    """Dispute events for the exact watched tasks of one exploration, in commit order."""
    if not task_ids:
        return []
    query = select(Event).where(
        Event.workspace_id == workspace_id,
        Event.kind == "objection.disputed",
        Event.refs["task_id"].as_string().in_(task_ids),
    )
    if committed_only:
        query = query.where(Event.seq > 0)
    return list(db.scalars(query.order_by(Event.seq, Event.created_at, Event.id)))


def disputes_for(
    db: Session, workspace_id: str, task_ids: list[str]
) -> dict[str, list[dict[str, Any]]]:
    """Disagreements for several tasks of one exploration, in one query."""
    found: dict[str, list[dict[str, Any]]] = {}
    for event in dispute_events_for(db, workspace_id, task_ids):
        found.setdefault(str(event.refs.get("task_id")), []).append(dispute_view(event))
    return found


def inherited_source_tasks(db: Session, task: Task) -> list[Task]:
    """Ledger-bearing source task(s) whose unresolved objections `task` carries forward.

    A task with its own critique ledger never passes on earlier inherited objections.
    Otherwise walk back through plain follow-ups to the nearest ledger ancestor and also
    include any ledger-bearing task explicitly named in `task.manifest["open_objections"]`.
    """
    if (task.result or {}).get("ledger"):
        return [task]
    sources: list[Task] = []
    seen: set[str] = {task.id}
    current: Task | None = task
    for _ in range(MAX_PLAIN_HOPS):
        parent_id = (current.manifest or {}).get("source_task_id") if current else None
        if not parent_id or parent_id in seen:
            break
        seen.add(parent_id)
        parent = db.get(Task, parent_id)
        if not parent or parent.workspace_id != task.workspace_id:
            break
        if (parent.result or {}).get("ledger"):
            sources.append(parent)
            break
        current = parent
    for item in (task.manifest or {}).get("open_objections", []):
        source_id = item.get("source_task_id")
        if source_id and source_id not in seen:
            seen.add(source_id)
            ancestor = db.get(Task, source_id)
            if (
                ancestor
                and ancestor.workspace_id == task.workspace_id
                and (ancestor.result or {}).get("ledger")
            ):
                sources.append(ancestor)
    return sources


# What a follow-up carries is bounded: it is mandatory context for the next agent.
MAX_CARRIED = 20
NOTES_PER_OBJECTION = 3
NOTE_CHARS = 1000
MAX_DIAGNOSTIC_PREVIEW = 1500
MAX_DIAGNOSTIC_PROBLEMS = 20
MAX_DIAGNOSTIC_PROBLEM_CHARS = 300
MAX_DIAGNOSTIC_MODEL_CHARS = 200
MAX_DIAGNOSTIC_PROVIDER_CHARS = 100


def _clip_notes(notes: list[str]) -> list[str]:
    return [
        note if len(note) <= NOTE_CHARS else note[: NOTE_CHARS - 1] + "…"
        for note in notes[-NOTES_PER_OBJECTION:]
    ]


def _unresolved_from_ledger(task: Task, found: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ledger = (task.result or {}).get("ledger")
    if not ledger:
        return []
    statuses = {item["objection_id"]: item for item in ledger["dispositions"]}
    notes: dict[str, list[str]] = {}
    for dispute in found:
        notes.setdefault(dispute["objection_id"], []).append(dispute["note"] or "")
    carried: list[dict[str, Any]] = []
    for objection in ledger["objections"]:
        disposition = statuses.get(objection["id"], {})
        if disposition.get("status") != "open" and objection["id"] not in notes:
            continue
        latest = notes.get(objection["id"], [])
        carried.append(
            {
                **objection,
                "source_task_id": task.id,
                "disposition": disposition,
                "disputes": _clip_notes(latest),
                "dispute_count": len(latest),
            }
        )
    return carried


def carry_objections(
    db: Session,
    task: Task,
    found: list[dict[str, Any]] | None = None,
    *,
    found_by_task: dict[str, list[dict[str, Any]]] | None = None,
    ancestors: list[Task] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Objections a follow-up must carry (bounded) and how many were omitted.

    A source without a ledger refreshes what it inherited from the nearest ledger-bearing
    ancestor(s) using the current dispute snapshot, so disputes recorded between plain
    follow-up hops are carried rather than lost. Notes are clipped and counted.
    """
    carried: list[dict[str, Any]] = []
    omitted = 0
    ledger = (task.result or {}).get("ledger")
    if ledger:
        task_disputes = (
            found_by_task.get(task.id, [])
            if found_by_task is not None
            else (disputes(db, task) if found is None else found)
        )
        carried.extend(_unresolved_from_ledger(task, task_disputes))
    else:
        # No critique round looked at what this source inherited, so refresh from its
        # ledger-bearing ancestor(s) using the same dispute snapshot used for drift.
        sources = inherited_source_tasks(db, task) if ancestors is None else ancestors
        seen: set[tuple[Any, Any]] = set()
        if sources:
            by_task = (
                found_by_task
                if found_by_task is not None
                else disputes_for(db, task.workspace_id, [src.id for src in sources])
            )
            for source in sources:
                for item in _unresolved_from_ledger(source, by_task.get(source.id, [])):
                    key = (item["source_task_id"], item["id"])
                    if key not in seen:
                        seen.add(key)
                        carried.append(item)
        else:
            # Fallback for synthetic/legacy manifests whose carried items have no ledger row.
            for inherited in (task.manifest or {}).get("open_objections", []):
                key = (inherited.get("source_task_id"), inherited.get("id"))
                if key in seen:
                    continue
                seen.add(key)
                source_id = inherited.get("source_task_id")
                if found_by_task is not None and source_id in found_by_task:
                    latest = [
                        d["note"] or ""
                        for d in found_by_task[source_id]
                        if d.get("objection_id") == inherited.get("id")
                    ]
                    if len(latest) >= int(
                        inherited.get("dispute_count", len(inherited.get("disputes", [])))
                    ):
                        inherited = {
                            **inherited,
                            "disputes": _clip_notes(latest),
                            "dispute_count": len(latest),
                        }
                carried.append(inherited)
            omitted += int((task.manifest or {}).get("open_objections_omitted") or 0)
    omitted += max(0, len(carried) - MAX_CARRIED)
    return carried[:MAX_CARRIED], omitted


def unresolved(
    db: Session, task: Task, found: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """Objections a follow-up must carry: still open, or disputed by a person."""
    carried, _ = carry_objections(db, task, found=found)
    return carried


def _bounded_str(value: Any, limit: int, *, single_line: bool = True) -> str | None:
    if not isinstance(value, str):
        return None
    from markov.snapshots import redact_diagnostic_text

    cleaned = redact_diagnostic_text(value, single_line=single_line)
    if not cleaned:
        return None
    return cleaned[:limit]


def _finite_nonneg_number(value: Any) -> int | float | None:
    if type(value) in {int, float} and math.isfinite(value) and value >= 0:
        return value
    return None


def _nonneg_int(value: Any) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def _sanitize_receipt_list(
    value: Any, *, max_items: int, allowed_keys: set[str]
) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    output: list[dict[str, Any]] = []
    for item in value[:max_items]:
        if not isinstance(item, dict):
            continue
        cleaned: dict[str, Any] = {}
        for key in allowed_keys:
            if key not in item:
                continue
            raw = item[key]
            if raw is None or isinstance(raw, bool) or type(raw) is int and raw >= 0:
                cleaned[key] = raw
            elif isinstance(raw, str):
                cleaned[key] = _bounded_str(raw, 250) or ""
        if cleaned:
            output.append(cleaned)
    return output


def _sanitize_seats(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    cleaned: list[dict[str, Any]] = []
    for item in value[:2]:
        try:
            cleaned.append(SeatOutcome.model_validate(item).model_dump())
        except ValidationError:
            continue
    return cleaned


def sanitize_failure_diagnostic(diagnostic: dict[str, Any]) -> dict[str, Any]:
    """Strictly validate, redact, and bound failure diagnostic metadata before persistence."""
    from markov.snapshots import redact_diagnostic_text

    details: dict[str, Any] = {
        "reason": _bounded_str(diagnostic.get("reason"), 60) or "incomplete_ledger",
        "error_code": _bounded_str(diagnostic.get("error_code"), 60) or "INCOMPLETE_LEDGER",
        "published": False,
        "raised_objections": _nonneg_int(diagnostic.get("raised_objections")) or 0,
        "usable_dispositions": _nonneg_int(diagnostic.get("usable_dispositions")) or 0,
    }
    if "provider" in diagnostic:
        details["provider"] = _bounded_str(
            diagnostic.get("provider"), MAX_DIAGNOSTIC_PROVIDER_CHARS
        )
    if "providers" in diagnostic:
        raw_providers = diagnostic.get("providers")
        details["providers"] = [
            cleaned
            for item in (raw_providers if isinstance(raw_providers, list) else [])[:10]
            if (cleaned := _bounded_str(item, MAX_DIAGNOSTIC_PROVIDER_CHARS)) is not None
        ]
    if "model" in diagnostic:
        details["model"] = _bounded_str(diagnostic.get("model"), MAX_DIAGNOSTIC_MODEL_CHARS)
    for key in ("rounds", "input_tokens", "output_tokens"):
        if key in diagnostic:
            details[key] = _nonneg_int(diagnostic.get(key))
    for key in ("cost_usd", "duration_seconds"):
        if key in diagnostic:
            details[key] = _finite_nonneg_number(diagnostic.get(key))
    if "skills_included" in diagnostic:
        details["skills_included"] = _sanitize_receipt_list(
            diagnostic.get("skills_included"),
            max_items=20,
            allowed_keys={
                "skill_id",
                "version_id",
                "handle",
                "sequence",
                "sha256",
                "trust",
                "required",
            },
        )
    if "omitted" in diagnostic:
        details["omitted"] = _sanitize_receipt_list(
            diagnostic.get("omitted"),
            max_items=50,
            allowed_keys={"path", "reason", "sha256"},
        )
    raw_missing = diagnostic.get("missing_objection_ids")
    details["missing_objection_ids"] = [
        cleaned
        for item in (raw_missing if isinstance(raw_missing, list) else [])[:30]
        if (cleaned := _bounded_str(str(item), 40)) is not None
    ]
    raw_problems = diagnostic.get("problems")
    details["problems"] = [
        cleaned
        for item in (raw_problems if isinstance(raw_problems, list) else [])[
            :MAX_DIAGNOSTIC_PROBLEMS
        ]
        if (cleaned := _bounded_str(str(item), MAX_DIAGNOSTIC_PROBLEM_CHARS)) is not None
    ]
    details["seats"] = _sanitize_seats(diagnostic.get("seats"))
    raw_preview = diagnostic.get("discarded_summary_preview")
    # Redact before clipping so a secret straddling the boundary cannot leak.
    cleaned_preview = redact_diagnostic_text(raw_preview) if isinstance(raw_preview, str) else ""
    truncated = bool(diagnostic.get("discarded_summary_truncated")) or (
        len(cleaned_preview) > MAX_DIAGNOSTIC_PREVIEW
    )
    preview = (
        cleaned_preview[: MAX_DIAGNOSTIC_PREVIEW - 1].rstrip() + "…"
        if len(cleaned_preview) > MAX_DIAGNOSTIC_PREVIEW
        else cleaned_preview
    )
    raw_chars = _nonneg_int(diagnostic.get("discarded_summary_chars"))
    details["discarded_summary_preview"] = preview
    details["discarded_summary_truncated"] = truncated
    details["discarded_summary_chars"] = max(len(cleaned_preview), raw_chars or 0)
    ResultPayload.finite_json_evidence(details)
    json.dumps(details, allow_nan=False, ensure_ascii=False)
    return details


def incomplete_ledger_diagnostic(
    summary: str | None,
    *,
    objections: list[dict[str, Any]],
    dispositions: list[dict[str, Any]],
    missing: list[str],
    problems: list[str],
    seats: list[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Bounded, redacted diagnostic for a failed INCOMPLETE_LEDGER synthesis.

    Preserved only as failure provenance so a human reviewer can see what was produced
    and which dispositions were missing; never published as a result or evidence of work.
    """
    from markov.snapshots import redact_diagnostic_text

    # Redact before slicing so a credential split across the truncation boundary cannot leak.
    cleaned = redact_diagnostic_text(summary if isinstance(summary, str) else "")
    truncated = len(cleaned) > MAX_DIAGNOSTIC_PREVIEW
    preview = cleaned[: MAX_DIAGNOSTIC_PREVIEW - 1].rstrip() + "…" if truncated else cleaned
    metrics = {
        key: metadata.get(key)
        for key in (
            "provider",
            "providers",
            "model",
            "rounds",
            "input_tokens",
            "output_tokens",
            "cost_usd",
            "duration_seconds",
            "skills_included",
            "omitted",
        )
        if metadata and key in metadata
    }
    if metadata and "providers" not in metrics and isinstance(metadata.get("calls"), list):
        call_providers = list(
            dict.fromkeys(
                c["provider"]
                for c in metadata["calls"]
                if isinstance(c, dict) and isinstance(c.get("provider"), str) and c["provider"]
            )
        )
        if call_providers:
            metrics["providers"] = call_providers
    return sanitize_failure_diagnostic(
        {
            **metrics,
            "reason": "incomplete_ledger",
            "error_code": "INCOMPLETE_LEDGER",
            "published": False,
            "raised_objections": len(objections),
            "usable_dispositions": len(dispositions),
            "missing_objection_ids": list(missing)[:30],
            "problems": list(problems)[:MAX_DIAGNOSTIC_PROBLEMS],
            "seats": seats[:2],
            "discarded_summary_preview": preview,
            "discarded_summary_truncated": truncated,
            "discarded_summary_chars": len(cleaned),
        }
    )
