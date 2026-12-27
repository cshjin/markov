"""Input drift: what changed in an exploration after a task's inputs were frozen.

Drift is computed for a caller already authorized to read the task's exploration, and
it reads only that exploration's records. It never changes the frozen manifest, the
result, evidence trust or validation outcome, and it never schedules work. People see
the full observation. Runner credentials and recorded events get `drift_summary`, which
carries no titles or paths.
"""

import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.models import (
    ArtifactVersion,
    Checkpoint,
    Decision,
    Event,
    EventSeq,
    FigureAnnotation,
    ResearchPublication,
    Task,
    WorkRequest,
    Workspace,
)
from markov.objections import MAX_CARRIED

SCHEMA_VERSION = "1.0"
MAX_ITEMS = 50
MAX_PATHS = 20
# Only these events can change any task's drift.
RELEVANT_EVENTS = (
    "checkpoint.published",
    "decision.recorded",
    "request.answered",
    "result.reviewed",
    "objection.disputed",
    "research.dependency.possibly_stale",
    "research.decision.published",
    "research.figure.annotated",
)
# Material items first, and file items last within each group, so the item limit
# never hides decisions, answers or reviews.
ORDER = {
    code: index
    for index, code in enumerate(
        [
            "decision_superseded",
            "decision_added",
            "response_added",
            "source_review_changed",
            "objection_disputed",
            "research_publication_superseded",
            "research_annotation_added",
            "input_removed",
            "input_changed",
            "input_not_selected",
            "checkpoint_advanced",
        ]
    )
}


def input_drift(
    db: Session, tasks: Iterable[Task], *, fresh: bool = False
) -> dict[str, dict[str, Any]]:
    """Current drift for each task, with one bounded set of queries per exploration.

    The view carries no timestamp, so an idempotent replay returns an identical body
    while the shared state is unchanged. Recorded snapshots add `observed_at`. Pass
    `fresh` when pairing drift with an `event_cursor` read earlier in the transaction.
    """
    groups: dict[str, list[Task]] = defaultdict(list)
    for task in tasks:
        groups[task.workspace_id].append(task)
    drift: dict[str, dict[str, Any]] = {}
    for workspace_id, group in groups.items():
        exploration = _Exploration(db, workspace_id, group, fresh=fresh)
        drift.update({task.id: exploration.drift(task) for task in group})
    return drift


def task_drift(db: Session, task: Task, *, fresh: bool = False) -> dict[str, Any]:
    return input_drift(db, [task], fresh=fresh)[task.id]


def drift_snapshot(db: Session, task: Task) -> dict[str, Any]:
    """Drift as observed now, for an append-only record."""
    return {**task_drift(db, task), "observed_at": time.time()}


def drift_summary(drift: dict[str, Any]) -> dict[str, Any]:
    """What was observed, without titles or paths: for runners, events and reviews."""
    return {
        "material": drift["material"],
        "counts": drift["counts"],
        "basis_sequence": drift["basis"]["sequence"],
        "current_sequence": drift["current"]["sequence"],
    }


def event_cursor(db: Session) -> int:
    """The latest event sequence. Read it before computing drift, never after."""
    return db.scalar(select(EventSeq.value).where(EventSeq.id == 1)) or 0


def changed_since(db: Session, workspace_id: str, cursor: int) -> bool:
    """Whether any event that can change drift was recorded after `cursor`."""
    return (
        db.scalar(
            select(Event.id)
            .where(
                Event.seq > cursor,
                Event.workspace_id == workspace_id,
                Event.kind.in_(RELEVANT_EVENTS),
            )
            .limit(1)
        )
        is not None
    )


def describe(drift: dict[str, Any] | None) -> str:
    """One plain line for terminals. It reports what changed, not what to do about it."""
    if not drift or not drift.get("counts"):
        return ""
    basis = drift["basis"]["sequence"] if "basis" in drift else drift.get("basis_sequence")
    current = drift["current"]["sequence"] if "current" in drift else drift.get("current_sequence")
    span = f"since c{basis}" if basis == current else f"c{basis} -> c{current}"
    changes = ", ".join(
        f"{code.replace('_', ' ')} x{count}"
        for code, count in drift["counts"].items()
        if code != "checkpoint_advanced"
    )
    if drift["material"]:
        return f"Inputs drifted after freezing ({span}): {changes}."
    return f"No material input drift ({span}): {changes or 'newer checkpoints only'}."


def _basis_sequence(task: Task) -> int:
    return int(task.manifest.get("checkpoint", {}).get("sequence") or 0)


def _objection_sort_key(identifier: str) -> tuple[int, str]:
    suffix = identifier.removeprefix("obj-")
    return (int(suffix), identifier) if suffix.isdigit() else (10**9, identifier)


def _watched_source_ids(task: Task) -> set[str]:
    manifest = task.manifest or {}
    ids = {
        str(prior["task_id"]) for prior in manifest.get("prior_results", []) if prior.get("task_id")
    }
    if manifest.get("source_task_id"):
        ids.add(str(manifest["source_task_id"]))
    for item in manifest.get("open_objections", []):
        if item.get("source_task_id"):
            ids.add(str(item["source_task_id"]))
    return ids


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _watched_figure_ids(task: Task) -> set[str]:
    manifest = task.manifest if isinstance(task.manifest, dict) else {}
    ids: set[str] = set()
    raw_refs = manifest.get("research_refs")
    if isinstance(raw_refs, list):
        for ref in raw_refs:
            if (
                isinstance(ref, dict)
                and ref.get("kind") == "figure"
                and isinstance(ref.get("id"), str)
                and ref["id"]
            ):
                ids.add(ref["id"])
    raw_annotations = manifest.get("research_annotations")
    if isinstance(raw_annotations, list):
        for item in raw_annotations:
            if (
                isinstance(item, dict)
                and isinstance(item.get("figure_id"), str)
                and item["figure_id"]
            ):
                ids.add(item["figure_id"])
    return ids


class _Exploration:
    """The current published state of one exploration, loaded once for many tasks."""

    def __init__(
        self, db: Session, workspace_id: str, tasks: list[Task], *, fresh: bool = False
    ) -> None:
        self.db = db
        self.workspace_id = workspace_id
        # Under READ COMMITTED, a workspace loaded before the cursor can predate a
        # publication the cursor already covers. Every other read below is a query.
        workspace = db.get(Workspace, workspace_id, populate_existing=fresh)
        self.current_id = workspace.current_checkpoint_id if workspace else None
        # Publication alone moves the current checkpoint, always to the next sequence.
        self.current_sequence = workspace.checkpoint_seq if workspace and self.current_id else 0
        self.heads = self.frozen_heads(tasks)
        self.oldest_head = min(sequence for _, sequence in self.heads.values())
        moved = [task for task in tasks if self.heads[task.id][1] < self.current_sequence]
        self.current_files: dict[str, tuple[str, str]] = {}
        self.head_files: dict[str, dict[str, str]] = defaultdict(dict)
        if moved:
            self.current_files = {
                row.path: (row.sha256, row.id)
                for row in db.execute(
                    select(ArtifactVersion.path, ArtifactVersion.sha256, ArtifactVersion.id).where(
                        ArtifactVersion.workspace_id == workspace_id,
                        ArtifactVersion.checkpoint_id == self.current_id,
                    )
                )
            }
            # Tasks deliberately frozen on an older checkpoint are compared with what was
            # current when they were frozen, not with their own basis.
            older = {
                self.heads[task.id][0]
                for task in moved
                if self.heads[task.id][0] != task.checkpoint_id
            }
            if older:
                for row in db.execute(
                    select(
                        ArtifactVersion.checkpoint_id, ArtifactVersion.path, ArtifactVersion.sha256
                    ).where(
                        ArtifactVersion.workspace_id == workspace_id,
                        ArtifactVersion.checkpoint_id.in_(older),
                    )
                ):
                    self.head_files[row.checkpoint_id][row.path] = row.sha256
        self._deleted: dict[int, set[str]] | None = None
        self._included: dict[str, set[int]] = {}
        decisions = list(
            db.execute(
                select(
                    Decision.id,
                    Decision.checkpoint_id,
                    Decision.title,
                    Decision.supersedes_id,
                    Decision.accepts_checkpoint,
                    Decision.created_at,
                )
                .where(Decision.workspace_id == workspace_id)
                .order_by(Decision.created_at, Decision.id)
            )
        )
        self.successor = {
            decision.supersedes_id: decision for decision in decisions if decision.supersedes_id
        }
        self.decisions_on: dict[str, list[Any]] = defaultdict(list)
        for decision in decisions:
            self.decisions_on[decision.checkpoint_id].append(decision)
        self.responses_on: dict[str, list[Any]] = defaultdict(list)
        for response in db.execute(
            select(
                WorkRequest.id,
                WorkRequest.checkpoint_id,
                WorkRequest.title,
                WorkRequest.kind,
                WorkRequest.task_id,
                WorkRequest.resolved_at,
            )
            .where(
                WorkRequest.workspace_id == workspace_id,
                WorkRequest.checkpoint_id.in_({task.checkpoint_id for task in tasks}),
                WorkRequest.target_kind == "human",
                WorkRequest.status == "completed",
            )
            .order_by(WorkRequest.created_at, WorkRequest.id)
        ):
            self.responses_on[response.checkpoint_id].append(response)
        source_ids: set[str] = set()
        cursors: list[int | None] = []
        for task in tasks:
            watched = _watched_source_ids(task)
            if watched:
                source_ids.update(watched)
                cursors.append(task.manifest.get("dispute_cursor"))
        self.sources = (
            {
                row.id: row
                for row in db.execute(
                    select(Task.id, Task.title, Task.review_status).where(
                        Task.workspace_id == workspace_id, Task.id.in_(source_ids)
                    )
                )
            }
            if source_ids
            else {}
        )
        self.disputes_on: dict[str, list[Any]] = defaultdict(list)
        if source_ids:
            # Push the lowest frozen dispute_cursor into SQL when every watching task has
            # one; legacy tasks without a cursor still scan only committed (seq > 0) rows.
            min_cursor = (
                min(int(cursor) for cursor in cursors if cursor is not None)
                if cursors and all(cursor is not None for cursor in cursors)
                else 0
            )
            for row in db.execute(
                select(
                    Event.id,
                    Event.seq,
                    Event.created_at,
                    Event.refs["task_id"].as_string().label("task_id"),
                    Event.refs["objection_id"].as_string().label("objection_id"),
                    Event.refs["status"].as_string().label("status"),
                    Event.refs["severity"].as_string().label("severity"),
                )
                .where(
                    Event.workspace_id == workspace_id,
                    Event.kind == "objection.disputed",
                    Event.seq > min_cursor,
                    Event.refs["task_id"].as_string().in_(source_ids),
                )
                .order_by(Event.seq, Event.created_at, Event.id)
            ):
                if row.task_id:
                    self.disputes_on[str(row.task_id)].append(row)
        watched_pub_keys: set[tuple[str, str]] = set()
        watched_figure_ids: set[str] = set()
        annotation_cursors: list[int | None] = []
        for task in tasks:
            manifest = task.manifest if isinstance(task.manifest, dict) else {}
            raw_refs = manifest.get("research_refs")
            if isinstance(raw_refs, list):
                for ref in raw_refs:
                    if (
                        isinstance(ref, dict)
                        and isinstance(ref.get("kind"), str)
                        and ref["kind"]
                        and isinstance(ref.get("key"), str)
                        and ref["key"]
                        and _positive_int(ref.get("version")) is not None
                    ):
                        watched_pub_keys.add((ref["kind"], ref["key"]))
            figures = _watched_figure_ids(task)
            if figures:
                watched_figure_ids.update(figures)
                annotation_cursors.append(_non_negative_int(manifest.get("annotation_cursor")))
        self.latest_publications: dict[tuple[str, str], Any] = {}
        self.publications_by_id: dict[str, Any] = {}
        if watched_pub_keys or watched_figure_ids:
            # Workspace-scoped batch load avoids N+1 queries and unbounded IN (...) lists
            # under SQLite's 999-parameter limit.
            for pub in db.execute(
                select(
                    ResearchPublication.id,
                    ResearchPublication.kind,
                    ResearchPublication.key,
                    ResearchPublication.version,
                    ResearchPublication.title,
                    ResearchPublication.created_at,
                )
                .where(ResearchPublication.workspace_id == workspace_id)
                .order_by(ResearchPublication.version, ResearchPublication.id)
            ):
                self.publications_by_id[pub.id] = pub
                pair = (pub.kind, pub.key)
                current = self.latest_publications.get(pair)
                if current is None or pub.version > current.version:
                    self.latest_publications[pair] = pub
        self.annotations_on: dict[str, list[Any]] = defaultdict(list)
        self.annotation_event_seq: dict[str, tuple[int, str]] = {}
        if watched_figure_ids:
            # Push the lowest frozen annotation_cursor into SQL when every watching task has
            # one; legacy or malformed cursors still scan only committed (seq > 0) rows.
            min_annotation_cursor = (
                min(cursor for cursor in annotation_cursors if cursor is not None)
                if annotation_cursors and all(cursor is not None for cursor in annotation_cursors)
                else 0
            )
            for ann_event in db.execute(
                select(
                    Event.id,
                    Event.seq,
                    Event.refs["annotation_id"].as_string().label("annotation_id"),
                )
                .where(
                    Event.workspace_id == workspace_id,
                    Event.kind == "research.figure.annotated",
                    Event.seq > 0,
                    Event.seq > min_annotation_cursor,
                )
                .order_by(Event.seq, Event.created_at, Event.id)
            ):
                if ann_event.annotation_id:
                    self.annotation_event_seq[str(ann_event.annotation_id)] = (
                        int(ann_event.seq),
                        ann_event.id,
                    )
            for ann in db.execute(
                select(
                    FigureAnnotation.id,
                    FigureAnnotation.figure_id,
                    FigureAnnotation.author_id,
                    FigureAnnotation.created_at,
                )
                .where(FigureAnnotation.workspace_id == workspace_id)
                .order_by(FigureAnnotation.created_at, FigureAnnotation.id)
            ):
                if ann.figure_id in watched_figure_ids:
                    self.annotations_on[ann.figure_id].append(ann)

    def frozen_heads(self, tasks: list[Task]) -> dict[str, tuple[str, int]]:
        """The exploration's current checkpoint when each task was frozen."""
        heads: dict[str, tuple[str, int]] = {}
        legacy = []
        for task in tasks:
            recorded = task.manifest.get("current_checkpoint")
            if (
                recorded
                and recorded.get("id")
                and int(recorded["sequence"]) >= _basis_sequence(task)
            ):
                heads[task.id] = (recorded["id"], int(recorded["sequence"]))
            elif recorded and recorded.get("id"):
                # A concurrent publication can make the basis newer than the head read.
                heads[task.id] = (task.checkpoint_id, _basis_sequence(task))
            else:
                legacy.append(task)
        if legacy:
            # Manifests frozen before this field existed: use publication times.
            published = list(
                self.db.execute(
                    select(Checkpoint.id, Checkpoint.sequence, Checkpoint.created_at)
                    .where(Checkpoint.workspace_id == self.workspace_id)
                    .order_by(Checkpoint.sequence)
                )
            )
            for task in legacy:
                head = (task.checkpoint_id, _basis_sequence(task))
                for row in published:
                    if row.sequence > head[1] and row.created_at <= task.created_at:
                        head = (row.id, row.sequence)
                heads[task.id] = head
        return heads

    def deleted_after(self, paths: list[str], after: int) -> dict[str, int]:
        """Paths whose latest mention after `after` is an explicit deletion."""
        if self._deleted is None:
            self._deleted = {
                row.sequence: set(row.deleted or [])
                for row in self.db.execute(
                    select(
                        Checkpoint.sequence, Checkpoint.manifest["deleted_paths"].label("deleted")
                    ).where(
                        Checkpoint.workspace_id == self.workspace_id,
                        Checkpoint.sequence > self.oldest_head,
                    )
                )
            }
        unknown = [path for path in paths if path not in self._included]
        if unknown:
            for path in unknown:
                self._included[path] = set()
            for row in self.db.execute(
                select(ArtifactVersion.path, Checkpoint.sequence)
                .join(Checkpoint, Checkpoint.id == ArtifactVersion.checkpoint_id)
                .where(
                    Checkpoint.workspace_id == self.workspace_id,
                    Checkpoint.sequence > self.oldest_head,
                    ArtifactVersion.path.in_(unknown),
                )
            ):
                self._included[row.path].add(row.sequence)
        deleted: dict[str, int] = {}
        last = self.current_sequence
        for path in paths:
            deletions = [
                s for s, removed in self._deleted.items() if after < s <= last and path in removed
            ]
            if deletions and not any(max(deletions) < s <= last for s in self._included[path]):
                deleted[path] = max(deletions)
        return deleted

    def drift(self, task: Task) -> dict[str, Any]:
        items = [
            *self.input_items(task),
            *self.decision_items(task),
            *self.response_items(task),
            *self.source_items(task),
            *self.objection_items(task),
            *self.research_publication_items(task),
            *self.research_annotation_items(task),
        ]
        items.sort(key=lambda item: (not item["material"], ORDER[item["code"]]))
        head_id, head_sequence = self.heads[task.id]
        return {
            "schema_version": SCHEMA_VERSION,
            "basis": {"checkpoint_id": task.checkpoint_id, "sequence": _basis_sequence(task)},
            "frozen_current": {"checkpoint_id": head_id, "sequence": head_sequence},
            "current": {"checkpoint_id": self.current_id, "sequence": self.current_sequence},
            "material": any(item["material"] for item in items),
            "counts": dict(sorted(Counter(item["code"] for item in items).items())),
            "items": items[:MAX_ITEMS],
            "omitted_items": max(0, len(items) - MAX_ITEMS),
        }

    def input_items(self, task: Task) -> list[dict[str, Any]]:
        """Compare frozen checkpoint files with the current published checkpoint.

        A checkpoint holds the files selected for it, so the current checkpoint is what
        the same request made now would receive. Only checkpoints published after the
        task was frozen count. Prior and pool results are immutable task outputs; for
        those, drift is a change in their human review instead.
        """
        head_id, head_sequence = self.heads[task.id]
        if not self.current_id or self.current_sequence <= head_sequence:
            return []
        frozen = {
            ref["path"]: ref["sha256"]
            for ref in task.manifest.get("inputs", [])
            if not ref.get("source_task_id")
        }
        before = frozen if head_id == task.checkpoint_id else self.head_files[head_id]
        missing = [path for path in sorted(frozen) if path not in self.current_files]
        deleted = self.deleted_after(missing, head_sequence) if missing else {}
        items: list[dict[str, Any]] = []
        for path in sorted(frozen):
            now = self.current_files.get(path)
            if now is None:
                if path in deleted:
                    items.append(
                        {
                            "code": "input_removed",
                            "material": True,
                            "path": path,
                            "frozen_sha256": frozen[path],
                            "deleted_in_sequence": deleted[path],
                        }
                    )
                elif path in before:
                    items.append(
                        {
                            # Left out of a newer, possibly focused, checkpoint; not deleted.
                            "code": "input_not_selected",
                            "material": False,
                            "path": path,
                            "frozen_sha256": frozen[path],
                        }
                    )
            # A change is new content: neither what the task used nor what was current
            # when it was frozen. Reverting to the task's own input is not drift.
            elif now[0] != frozen[path] and now[0] != before.get(path, frozen[path]):
                items.append(
                    {
                        "code": "input_changed",
                        "material": True,
                        "path": path,
                        "frozen_sha256": frozen[path],
                        "current_sha256": now[0],
                        "current_artifact_id": now[1],
                    }
                )
        added = sorted(set(self.current_files) - set(before) - set(frozen))
        items.append(
            {
                "code": "checkpoint_advanced",
                "material": False,
                "checkpoints": self.current_sequence - head_sequence,
                "file_inputs": len(frozen),
                "inputs_affected": bool(items),
                "added_paths": added[:MAX_PATHS],
                "added_paths_omitted": max(0, len(added) - MAX_PATHS),
            }
        )
        return items

    def walk(self, start: Any, chain: set[str]) -> Any:
        """Follow supersession to the decision now in effect."""
        in_effect = start
        chain.add(in_effect.id)
        while in_effect.id in self.successor and self.successor[in_effect.id].id not in chain:
            in_effect = self.successor[in_effect.id]
            chain.add(in_effect.id)
        return in_effect

    def decision_items(self, task: Task) -> list[dict[str, Any]]:
        frozen = {decision["id"]: decision for decision in task.manifest.get("decisions", [])}
        items: list[dict[str, Any]] = []
        chain: set[str] = set(frozen)
        for decision_id, decision in frozen.items():
            replacement = self.successor.get(decision_id)
            if not replacement:
                continue
            if "superseded_by" in decision:
                if replacement.id == decision["superseded_by"]:
                    continue
            elif replacement.created_at <= task.created_at:
                continue  # Older manifests: superseded before freezing.
            in_effect = self.walk(replacement, chain)
            items.append(
                {
                    "code": "decision_superseded",
                    "material": True,
                    "decision_id": decision_id,
                    "title": decision.get("title", ""),
                    "superseded_by": replacement.id,
                    "superseded_by_title": replacement.title,
                    "in_effect_id": in_effect.id,
                    "in_effect_title": in_effect.title,
                }
            )
        later = {row.id for row in self.decisions_on[task.checkpoint_id]} - set(frozen)
        for row in self.decisions_on[task.checkpoint_id]:
            # Recorded on the frozen checkpoint after freezing. Walk each chain once, from
            # its first such decision, and report the decision now in effect, even if it
            # was superseded on a newer checkpoint.
            if row.id in chain or row.supersedes_id in later:
                continue
            in_effect = self.walk(row, chain)
            # Only an acceptance of this checkpoint that is still in effect adds no
            # constraint; accepting another checkpoint does not neutralize the original.
            acceptance = bool(
                row.accepts_checkpoint
                and in_effect.accepts_checkpoint
                and in_effect.checkpoint_id == task.checkpoint_id
            )
            items.append(
                {
                    "code": "decision_added",
                    "material": not acceptance,
                    "decision_id": row.id,
                    "title": row.title,
                    "in_effect_id": in_effect.id,
                    "in_effect_title": in_effect.title,
                    "accepts_checkpoint": acceptance,
                }
            )
        return items

    def response_items(self, task: Task) -> list[dict[str, Any]]:
        recorded = task.manifest.get("human_responses")
        frozen = {item.get("request_id") for item in recorded or []}
        return [
            {"code": "response_added", "material": True, "request_id": row.id, "title": row.title}
            for row in self.responses_on[task.checkpoint_id]
            if row.id not in frozen
            # A decision answer appears as its decision. A task's own question is
            # answered for a continuation, not for the task that asked it.
            and row.kind != "decision"
            and row.task_id != task.id
            # Older manifests did not freeze answers: count only later ones.
            and (recorded is not None or (row.resolved_at or 0) > task.created_at)
        ]

    def source_items(self, task: Task) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for prior in task.manifest.get("prior_results", []):
            source = self.sources.get(prior.get("task_id"))
            if not source or source.review_status == prior.get("review_status"):
                continue
            items.append(
                {
                    "code": "source_review_changed",
                    # Only a request for changes calls the frozen source into question.
                    "material": source.review_status == "changes_requested",
                    "task_id": source.id,
                    "title": source.title,
                    "frozen_review_status": prior.get("review_status"),
                    "current_review_status": source.review_status,
                }
            )
        return items

    def objection_items(self, task: Task) -> list[dict[str, Any]]:
        """Objections on frozen source results (or carried objections) disputed after freezing."""
        manifest = task.manifest or {}
        direct: set[str] = {
            str(prior["task_id"])
            for prior in manifest.get("prior_results", [])
            if prior.get("task_id")
        }
        if manifest.get("source_task_id"):
            direct.add(str(manifest["source_task_id"]))
        inherited: dict[str, set[str]] = defaultdict(set)
        frozen_counts: dict[tuple[str, str], int] = {}
        carried = manifest.get("open_objections")
        for item in carried or []:
            source_id = item.get("source_task_id")
            objection_id = item.get("id")
            if not source_id or not objection_id:
                continue
            frozen_counts[(str(source_id), str(objection_id))] = int(
                item.get("dispute_count", len(item.get("disputes", [])))
            )
            if str(source_id) not in direct:
                inherited[str(source_id)].add(str(objection_id))
        watched_sources = direct | set(inherited)
        if not watched_sources:
            return []
        cursor = manifest.get("dispute_cursor")
        items: list[dict[str, Any]] = []
        for source_id in sorted(watched_sources):
            events = self.disputes_on.get(source_id)
            if not events:
                continue
            by_objection: dict[str, list[Any]] = defaultdict(list)
            for row in events:
                oid = str(row.objection_id or "")
                if not oid:
                    continue
                if source_id not in direct and oid not in inherited[source_id]:
                    continue
                by_objection[oid].append(row)
            source = self.sources.get(source_id)
            title = source.title if source else ""
            for oid in sorted(by_objection, key=_objection_sort_key):
                group = by_objection[oid]
                if cursor is not None:
                    added = [row for row in group if row.seq > int(cursor)]
                elif source_id in direct and (source_id, oid) in frozen_counts:
                    # Legacy direct follow-up without dispute_cursor: skip already-frozen disputes.
                    added = group[frozen_counts[(source_id, oid)] :]
                elif source_id not in direct and (source_id, oid) in frozen_counts:
                    # Legacy inherited item without dispute_cursor: respect this task's own
                    # freeze boundary so disputes recorded before it was created are not drift.
                    added = [
                        row
                        for row in group[frozen_counts[(source_id, oid)] :]
                        if row.created_at > task.created_at
                    ]
                elif (
                    carried is not None
                    and source_id == manifest.get("source_task_id")
                    and len(carried) < MAX_CARRIED
                    and not manifest.get("open_objections_omitted")
                ):
                    # Legacy manifest with complete open_objections: an objection absent from
                    # open_objections had zero disputes when this follow-up was frozen.
                    added = list(group)
                else:
                    # Older manifest without open_objections, or truncated/pool source.
                    added = [row for row in group if row.created_at > task.created_at]
                if not added:
                    continue
                latest = added[-1]
                count = len(added)
                label = title or source_id[:8]
                items.append(
                    {
                        "code": "objection_disputed",
                        "material": True,
                        "task_id": source_id,
                        "title": title,
                        "objection_id": oid,
                        "status": latest.status,
                        "severity": latest.severity,
                        "disputes": count,
                        "event_id": latest.id,
                        "summary": (
                            f"Objection {oid} on {label} received {count} new "
                            f"{'disagreement' if count == 1 else 'disagreements'} "
                            "after this task was frozen."
                        ),
                    }
                )
        return items

    def research_publication_items(self, task: Task) -> list[dict[str, Any]]:
        """Frozen research publication refs superseded after this task froze its inputs."""
        manifest = task.manifest if isinstance(task.manifest, dict) else {}
        raw_refs = manifest.get("research_refs")
        if not isinstance(raw_refs, list):
            return []
        raw_baselines = manifest.get("research_baselines")
        baselines = raw_baselines if isinstance(raw_baselines, dict) else None
        frozen_by_family: dict[tuple[str, str], int] = {}
        for ref in raw_refs:
            if not isinstance(ref, dict):
                continue
            kind = ref.get("kind")
            key = ref.get("key")
            frozen_version = _positive_int(ref.get("version"))
            if not isinstance(kind, str) or not kind or not isinstance(key, str) or not key:
                continue
            if frozen_version is None:
                continue
            pair = (kind, key)
            if pair not in frozen_by_family or frozen_version > frozen_by_family[pair]:
                frozen_by_family[pair] = frozen_version
        items: list[dict[str, Any]] = []
        for (kind, key), frozen_version in sorted(frozen_by_family.items()):
            latest = self.latest_publications.get((kind, key))
            if not latest or latest.version <= frozen_version:
                continue
            recorded_baseline = (
                _positive_int(baselines.get(f"{kind}:{key}")) if baselines is not None else None
            )
            if recorded_baseline is not None:
                if latest.version <= max(frozen_version, recorded_baseline):
                    continue
            elif latest.created_at <= task.created_at:
                # Legacy manifests without research_baselines: only later publications drift.
                continue
            kind_label = kind.replace("_", " ")
            label = latest.title or key
            items.append(
                {
                    "code": "research_publication_superseded",
                    "material": True,
                    "kind": kind,
                    "key": key,
                    "frozen_version": frozen_version,
                    "current_version": latest.version,
                    "current_id": latest.id,
                    "title": latest.title,
                    "summary": (
                        f"Research {kind_label} {label} ({key}) advanced from "
                        f"v{frozen_version} to v{latest.version}."
                    ),
                }
            )
        return items

    def research_annotation_items(self, task: Task) -> list[dict[str, Any]]:
        """Figure annotations created on frozen figure refs after this task froze its inputs."""
        manifest = task.manifest if isinstance(task.manifest, dict) else {}
        watched_figures = _watched_figure_ids(task)
        if not watched_figures:
            return []
        raw_annotations = manifest.get("research_annotations")
        frozen_ids = (
            {
                item["id"]
                for item in raw_annotations
                if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
            }
            if isinstance(raw_annotations, list)
            else set()
        )
        cursor = _non_negative_int(manifest.get("annotation_cursor"))
        items: list[dict[str, Any]] = []
        for figure_id in sorted(watched_figures):
            annotations = self.annotations_on.get(figure_id)
            if not annotations:
                continue
            added: list[Any] = []
            for row in annotations:
                if row.id in frozen_ids:
                    continue
                event_info = self.annotation_event_seq.get(row.id)
                if event_info is None:
                    continue  # Pre-cursor or uncommitted (negative seq) event.
                seq, _ = event_info
                if cursor is not None:
                    if seq > cursor:
                        added.append(row)
                elif row.created_at > task.created_at:
                    added.append(row)
            if not added:
                continue
            latest = max(
                added,
                key=lambda row: (self.annotation_event_seq[row.id][0], row.created_at, row.id),
            )
            _, latest_event_id = self.annotation_event_seq[latest.id]
            pub = self.publications_by_id.get(figure_id)
            title = pub.title if pub else ""
            key = pub.key if pub else ""
            version = pub.version if pub else None
            label = title or key or figure_id[:8]
            count = len(added)
            version_suffix = f" (v{version})" if version is not None else ""
            items.append(
                {
                    "code": "research_annotation_added",
                    "material": True,
                    "figure_id": figure_id,
                    "key": key,
                    "version": version,
                    "title": title,
                    "annotations": count,
                    "latest_annotation_id": latest.id,
                    "event_id": latest_event_id,
                    "summary": (
                        f"Figure {label}{version_suffix} received {count} new "
                        f"{'annotation' if count == 1 else 'annotations'} "
                        "after this task was frozen."
                    ),
                }
            )
        return items
