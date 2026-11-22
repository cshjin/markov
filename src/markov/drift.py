"""Input drift: how an exploration's published state differs from a task's frozen inputs.

Drift is an observation computed for a caller already authorized to read the task's
exploration, and it reads only that exploration's records. It never changes the frozen
manifest, the result, evidence trust or validation outcome, and it never schedules work.
"""

import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.models import ArtifactVersion, Checkpoint, Decision, Task, WorkRequest, Workspace

SCHEMA_VERSION = "1.0"
MAX_ITEMS = 50
MAX_PATHS = 20


def input_drift(db: Session, tasks: Iterable[Task]) -> dict[str, dict[str, Any]]:
    """Current drift for each task, with one bounded set of queries per exploration.

    The view carries no timestamp, so an idempotent replay returns an identical body
    while the shared state is unchanged. Recorded snapshots add `observed_at`.
    """
    groups: dict[str, list[Task]] = defaultdict(list)
    for task in tasks:
        groups[task.workspace_id].append(task)
    drift: dict[str, dict[str, Any]] = {}
    for workspace_id, group in groups.items():
        exploration = _Exploration(db, workspace_id, group)
        drift.update({task.id: exploration.drift(task) for task in group})
    return drift


def task_drift(db: Session, task: Task) -> dict[str, Any]:
    return input_drift(db, [task])[task.id]


def drift_snapshot(db: Session, task: Task) -> dict[str, Any]:
    """Drift as observed now, for an append-only record."""
    return {**task_drift(db, task), "observed_at": time.time()}


def drift_summary(drift: dict[str, Any]) -> dict[str, Any]:
    """A compact record of what was observed, kept in events and reviews."""
    return {
        "material": drift["material"],
        "counts": drift["counts"],
        "basis_sequence": drift["basis"]["sequence"],
        "current_sequence": drift["current"]["sequence"],
    }


def describe(drift: dict[str, Any] | None) -> str:
    """One plain line for terminals. It reports what changed, not what to do about it."""
    if not drift or not drift.get("counts"):
        return ""
    basis, current = drift["basis"]["sequence"], drift["current"]["sequence"]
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


class _Exploration:
    """The current published state of one exploration, loaded once for many tasks."""

    def __init__(self, db: Session, workspace_id: str, tasks: list[Task]) -> None:
        self.db = db
        self.workspace_id = workspace_id
        self.oldest_basis = min(_basis_sequence(task) for task in tasks)
        workspace = db.get(Workspace, workspace_id)
        self.current_id = workspace.current_checkpoint_id if workspace else None
        # Publication alone moves the current checkpoint, always to the next sequence.
        self.current_sequence = workspace.checkpoint_seq if workspace and self.current_id else None
        self.current_files: dict[str, tuple[str, str]] = {}
        if self.current_id and any(task.checkpoint_id != self.current_id for task in tasks):
            self.current_files = {
                row.path: (row.sha256, row.id)
                for row in db.execute(
                    select(ArtifactVersion.path, ArtifactVersion.sha256, ArtifactVersion.id).where(
                        ArtifactVersion.workspace_id == workspace_id,
                        ArtifactVersion.checkpoint_id == self.current_id,
                    )
                )
            }
        self._deletions: dict[int, set[str]] | None = None
        decisions = list(
            db.execute(
                select(
                    Decision.id,
                    Decision.checkpoint_id,
                    Decision.title,
                    Decision.supersedes_id,
                    Decision.accepts_checkpoint,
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
            select(WorkRequest.id, WorkRequest.checkpoint_id, WorkRequest.title)
            .where(
                WorkRequest.workspace_id == workspace_id,
                WorkRequest.checkpoint_id.in_({task.checkpoint_id for task in tasks}),
                WorkRequest.target_kind == "human",
                WorkRequest.status == "completed",
            )
            .order_by(WorkRequest.created_at, WorkRequest.id)
        ):
            self.responses_on[response.checkpoint_id].append(response)
        source_ids = {
            prior["task_id"]
            for task in tasks
            for prior in task.manifest.get("prior_results", [])
            if prior.get("task_id")
        }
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

    def deleted_in(self, path: str, after: int) -> int | None:
        """The latest explicit deletion of a path, published after `after`."""
        if self._deletions is None:
            self._deletions = {
                row.sequence: set((row.manifest or {}).get("deleted_paths") or [])
                for row in self.db.execute(
                    select(Checkpoint.sequence, Checkpoint.manifest).where(
                        Checkpoint.workspace_id == self.workspace_id,
                        Checkpoint.sequence > self.oldest_basis,
                    )
                )
            }
        last = self.current_sequence or 0
        hits = [
            seq for seq, paths in self._deletions.items() if after < seq <= last and path in paths
        ]
        return max(hits) if hits else None

    def drift(self, task: Task) -> dict[str, Any]:
        items = [
            *self.input_items(task),
            *self.decision_items(task),
            *self.response_items(task),
            *self.source_items(task),
        ]
        return {
            "schema_version": SCHEMA_VERSION,
            "basis": {"checkpoint_id": task.checkpoint_id, "sequence": _basis_sequence(task)},
            "current": {"checkpoint_id": self.current_id, "sequence": self.current_sequence},
            "material": any(item["material"] for item in items),
            "counts": dict(sorted(Counter(item["code"] for item in items).items())),
            "items": items[:MAX_ITEMS],
            "omitted_items": max(0, len(items) - MAX_ITEMS),
        }

    def input_items(self, task: Task) -> list[dict[str, Any]]:
        """Compare frozen checkpoint files with the current published checkpoint.

        A checkpoint holds the files selected for it, so the current checkpoint is what
        the same request made now would receive. Prior and pool results are immutable
        task outputs; for those, drift is a change in their human review instead.
        """
        if not self.current_id or self.current_id == task.checkpoint_id:
            return []
        basis = _basis_sequence(task)
        frozen = {
            ref["path"]: ref
            for ref in task.manifest.get("inputs", [])
            if not ref.get("source_task_id")
        }
        changes: list[dict[str, Any]] = []
        for path in sorted(frozen):
            current = self.current_files.get(path)
            if current is None:
                changes.append(
                    {
                        "code": "input_removed",
                        "material": True,
                        "path": path,
                        "frozen_sha256": frozen[path]["sha256"],
                        "deleted_in_sequence": self.deleted_in(path, basis),
                    }
                )
            elif current[0] != frozen[path]["sha256"]:
                changes.append(
                    {
                        "code": "input_changed",
                        "material": True,
                        "path": path,
                        "frozen_sha256": frozen[path]["sha256"],
                        "current_sha256": current[0],
                        "current_artifact_id": current[1],
                    }
                )
        added = sorted(set(self.current_files) - set(frozen))
        advanced = {
            "code": "checkpoint_advanced",
            "material": False,
            "checkpoints": max(0, (self.current_sequence or 0) - basis),
            "inputs_affected": bool(changes),
            "added_paths": added[:MAX_PATHS],
            "added_paths_omitted": max(0, len(added) - MAX_PATHS),
        }
        return [advanced, *changes]

    def decision_items(self, task: Task) -> list[dict[str, Any]]:
        frozen = {decision["id"]: decision for decision in task.manifest.get("decisions", [])}
        items: list[dict[str, Any]] = []
        chains: set[str] = set()
        for decision_id, decision in frozen.items():
            replacement = self.successor.get(decision_id)
            if not replacement or replacement.id == decision.get("superseded_by"):
                continue
            in_effect = replacement
            chains.add(in_effect.id)
            while in_effect.id in self.successor and self.successor[in_effect.id].id not in chains:
                in_effect = self.successor[in_effect.id]
                chains.add(in_effect.id)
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
        for row in self.decisions_on[task.checkpoint_id]:
            # Replacements of frozen decisions are reported above, and a later decision
            # that was itself superseded is no longer in effect.
            if row.id in frozen or row.id in chains or row.id in self.successor:
                continue
            items.append(
                {
                    "code": "decision_added",
                    # Accepting the frozen checkpoint judges it; it adds no constraint.
                    "material": not row.accepts_checkpoint,
                    "decision_id": row.id,
                    "title": row.title,
                    "accepts_checkpoint": row.accepts_checkpoint,
                }
            )
        return items

    def response_items(self, task: Task) -> list[dict[str, Any]]:
        frozen = {item.get("request_id") for item in task.manifest.get("human_responses", [])}
        return [
            {"code": "response_added", "material": True, "request_id": row.id, "title": row.title}
            for row in self.responses_on[task.checkpoint_id]
            if row.id not in frozen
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
