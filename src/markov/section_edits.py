"""Section-level proposed edits with strict publication checks and diff-first draft previews.

A proposed edit is strictly a suggestion carried on an immutable task result: it never
auto-publishes a checkpoint or raises evidence trust. Turning a proposed edit into a
checkpoint always requires an explicit human draft preview (checked against the current
checkpoint's exact artifact SHA-256) followed by two-phase manifest publication.
"""

import re
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.config import Settings
from markov.errors import Problem, conflict, not_found
from markov.models import ArtifactVersion, Checkpoint, Task, Workspace
from markov.policy import section_edit_preview_access
from markov.schemas import (
    PROPOSED_EDIT_MAX_RATIONALE_CHARS,
    PROPOSED_EDIT_MAX_REPLACEMENT_CHARS,
    ProposedEdit,
    ProposedEditPreviewDraft,
    SectionTarget,
    Snapshot,
    SnapshotFile,
)
from markov.security import sha256
from markov.snapshots import (
    create_draft,
    prepare_snapshot,
    redact_secrets,
    redact_secrets_preserving_lines,
    safe_path,
    split_artifact_lines,
)
from markov.views import record

MAX_SECTION_EXCERPT_CHARS = 2000
_TRAILING_LINE_BREAK = re.compile(r"(?:\r\n|\r|\n)\Z")

PROPOSED_EDIT_CONTRACT = (
    'You may optionally include "proposed_edit": '
    '{"path": "<exact frozen artifact path>", "base_sha256": "<exact frozen sha256>", '
    '"line_start": <1-based int>, "line_end": <int >= line_start>, '
    '"replacement": "<proposed UTF-8 replacement text for that exact line range>", '
    '"rationale": "<concise explanation>"}. '
    "Use the exact section_target path and sha256. A proposed_edit is only a suggestion "
    "for human diff review; it is never auto-published."
)


def _artifact_kind(value: str) -> Literal["document", "code", "log", "data"]:
    if value == "code":
        return "code"
    if value == "log":
        return "log"
    if value == "data":
        return "data"
    return "document"


def format_line_range(line_start: int, line_end: int) -> str:
    if line_end == line_start:
        return f"L{line_start}"
    return f"L{line_start}–L{line_end}"


def _base_line_ending(content: str) -> str:
    if "\r\n" in content:
        return "\r\n"
    if "\r" in content and "\n" not in content:
        return "\r"
    return "\n"


def apply_line_replacement(content: str, line_start: int, line_end: int, replacement: str) -> str:
    """Replace 1-based inclusive line_start..line_end while preserving base newline semantics."""
    lines = split_artifact_lines(content)
    total_lines = len(lines)
    if total_lines == 0 or line_start < 1 or line_end < line_start or line_end > total_lines:
        raise Problem(
            422,
            "INVALID_LINE_RANGE",
            f"Line range {format_line_range(line_start, line_end)} is outside this artifact's "
            f"{total_lines} line(s).",
        )
    replacement_lines = split_artifact_lines(replacement)
    merged = [*lines[: line_start - 1], *replacement_lines, *lines[line_end:]]
    if not merged:
        return ""
    eol = _base_line_ending(content)
    trailing_match = _TRAILING_LINE_BREAK.search(content)
    trailing = trailing_match.group(0) if trailing_match else ""
    return eol.join(merged) + trailing


def freeze_section_target(
    db: Session,
    workspace: Workspace,
    checkpoint: Checkpoint,
    target: SectionTarget,
) -> dict[str, Any]:
    """Validate `target` against the frozen checkpoint and return its immutable manifest snapshot."""
    artifact = db.get(ArtifactVersion, target.artifact_id)
    if (
        not artifact
        or artifact.workspace_id != workspace.id
        or artifact.project_id != workspace.project_id
        or artifact.tenant_id != workspace.tenant_id
    ):
        raise not_found()
    if artifact.checkpoint_id != checkpoint.id:
        raise Problem(
            422,
            "INVALID_SECTION_TARGET",
            "The targeted artifact must belong to the request's selected checkpoint.",
        )
    if sha256(artifact.content) != artifact.sha256:
        raise Problem(
            409,
            "INPUT_INTEGRITY_ERROR",
            "The targeted artifact failed its content integrity check.",
        )
    raw_lines = split_artifact_lines(artifact.content)
    total_lines = len(raw_lines)
    if total_lines == 0:
        raise Problem(
            422,
            "INVALID_LINE_RANGE",
            "This artifact has no lines to target.",
        )
    if (
        target.line_start < 1
        or target.line_end < target.line_start
        or target.line_end > total_lines
    ):
        raise Problem(
            422,
            "INVALID_LINE_RANGE",
            f"Line range {format_line_range(target.line_start, target.line_end)} exceeds "
            f"this artifact's {total_lines} line(s).",
        )
    # Redact across the full artifact before slicing or clipping so multiline secrets never leak.
    redacted_lines = split_artifact_lines(redact_secrets_preserving_lines(artifact.content))
    excerpt = "\n".join(redacted_lines[target.line_start - 1 : target.line_end])
    if len(excerpt) > MAX_SECTION_EXCERPT_CHARS:
        excerpt = excerpt[: MAX_SECTION_EXCERPT_CHARS - 1].rstrip() + "…"
    heading = redact_secrets(target.heading)[:200] if target.heading else None
    return {
        "artifact_id": artifact.id,
        "path": artifact.path,
        "sha256": artifact.sha256,
        "line_start": target.line_start,
        "line_end": target.line_end,
        "heading": heading,
        "base_excerpt": excerpt,
    }


def verify_frozen_section_target(db: Session, task: Task) -> None:
    """Verify the frozen `section_target` entry in `task.manifest` before delivering context."""
    frozen = (task.manifest or {}).get("section_target")
    if not isinstance(frozen, dict) or not frozen.get("artifact_id"):
        return
    artifact = db.get(ArtifactVersion, str(frozen["artifact_id"]))
    if (
        not artifact
        or artifact.workspace_id != task.workspace_id
        or artifact.project_id != task.project_id
        or artifact.tenant_id != task.tenant_id
        or artifact.checkpoint_id != task.checkpoint_id
        or artifact.path != frozen.get("path")
        or sha256(artifact.content) != frozen.get("sha256")
    ):
        raise Problem(
            409,
            "INPUT_INTEGRITY_ERROR",
            "The frozen section target reference is missing or changed.",
        )


def mock_proposed_edit(section_target: dict[str, Any], goal: str) -> ProposedEdit:
    """Deterministic, valid ProposedEdit for the mock adapter when `section_target` is frozen."""
    path = str(section_target["path"])
    line_start = int(section_target["line_start"])
    line_end = int(section_target["line_end"])
    heading = section_target.get("heading")
    label = f" ({heading})" if heading else ""
    base_lines = split_artifact_lines(str(section_target.get("base_excerpt") or ""))
    goal_line = redact_secrets(" ".join(goal.split()))[:120]
    if path.endswith((".py", ".sh", ".toml", ".yaml", ".yml")):
        note = f"# Revised section {format_line_range(line_start, line_end)}{label}: {goal_line}"
    elif path.endswith((".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".c", ".cpp")):
        note = f"// Revised section {format_line_range(line_start, line_end)}{label}: {goal_line}"
    else:
        note = f"Revised section ({format_line_range(line_start, line_end)}{label}): {goal_line}"
    replacement_lines = [base_lines[0], note, *base_lines[1:]] if base_lines else [note]
    replacement = "\n".join(replacement_lines)[:PROPOSED_EDIT_MAX_REPLACEMENT_CHARS]
    rationale = (
        f"Deterministic mock proposal for {path} "
        f"({format_line_range(line_start, line_end)}{label}); requires human diff review before publishing."
    )[:PROPOSED_EDIT_MAX_RATIONALE_CHARS]
    return ProposedEdit(
        path=path,
        base_sha256=str(section_target["sha256"]),
        line_start=line_start,
        line_end=line_end,
        replacement=replacement,
        rationale=rationale,
    )


def normalize_model_proposed_edit(
    raw: Any, package: dict[str, Any]
) -> tuple[ProposedEdit | None, str | None]:
    """Validate a real model's optional `proposed_edit`; drop visibly with a note if invalid."""
    if raw is None:
        return None, None
    try:
        edit = ProposedEdit.model_validate(raw)
    except ValidationError:
        return None, "The model returned a malformed proposed_edit, which was dropped."
    manifest = package.get("manifest") or {}
    section_target = manifest.get("section_target")
    if (
        isinstance(section_target, dict)
        and section_target.get("path")
        and (
            edit.path != section_target.get("path")
            or edit.base_sha256 != section_target.get("sha256")
        )
    ):
        return (
            None,
            "The model returned a proposed_edit that did not match the frozen section target, so it was dropped.",
        )
    checkpoint_inputs = [
        item for item in manifest.get("inputs", []) if not item.get("source_task_id")
    ]
    matched_ref = next(
        (
            item
            for item in checkpoint_inputs
            if item.get("path") == edit.path and item.get("sha256") == edit.base_sha256
        ),
        None,
    )
    if matched_ref is None:
        return (
            None,
            "The model returned a proposed_edit whose path or base_sha256 did not match a frozen checkpoint artifact, so it was dropped.",
        )
    line_counts = package.get("input_line_counts")
    total_lines: int | None = None
    if isinstance(line_counts, dict) and matched_ref["artifact_id"] in line_counts:
        count = line_counts[matched_ref["artifact_id"]]
        if type(count) is int:
            total_lines = count
    if total_lines is None:
        source = next(
            (
                item
                for item in package.get("sources", [])
                if item.get("artifact_id") == matched_ref["artifact_id"]
                and not item.get("truncated")
            ),
            None,
        )
        if source is not None and isinstance(source.get("content"), str):
            total_lines = len(split_artifact_lines(source["content"]))
    if total_lines is not None and (total_lines == 0 or edit.line_end > total_lines):
        return (
            None,
            f"The model returned a proposed_edit with out-of-range lines "
            f"({format_line_range(edit.line_start, edit.line_end)} for {total_lines} line(s)), "
            "which was dropped.",
        )
    return edit, None


def validate_and_redact_proposed_edit(
    db: Session, task: Task, edit: ProposedEdit
) -> dict[str, Any]:
    """Strict publication-time validation and secret redaction for `ResultPayload.proposed_edit`."""
    if task.operation not in {"analyze", "acp_read"}:
        raise Problem(
            422,
            "INVALID_PROPOSED_EDIT",
            "Proposed section edits are only accepted for analysis tasks.",
        )
    try:
        canonical_path = safe_path(edit.path)
    except Problem as error:
        raise Problem(422, "INVALID_PROPOSED_EDIT", error.message) from error
    if canonical_path != edit.path:
        raise Problem(
            422,
            "INVALID_PROPOSED_EDIT",
            f"Proposed edit path is not canonical: {edit.path[:120]}",
        )
    manifest = task.manifest or {}
    section_target = manifest.get("section_target")
    if (
        isinstance(section_target, dict)
        and section_target.get("path")
        and (
            edit.path != section_target.get("path")
            or edit.base_sha256 != section_target.get("sha256")
        )
    ):
        raise Problem(
            422,
            "INVALID_PROPOSED_EDIT",
            "Proposed edit path and base_sha256 must match the task's frozen section target.",
        )
    matched_ref = next(
        (
            item
            for item in manifest.get("inputs", [])
            if not item.get("source_task_id")
            and item.get("path") == edit.path
            and item.get("sha256") == edit.base_sha256
        ),
        None,
    )
    if matched_ref is None:
        raise Problem(
            422,
            "INVALID_PROPOSED_EDIT",
            "Proposed edit path and base_sha256 must match an exact frozen checkpoint artifact.",
        )
    artifact = db.get(ArtifactVersion, matched_ref["artifact_id"])
    if (
        not artifact
        or artifact.workspace_id != task.workspace_id
        or artifact.project_id != task.project_id
        or artifact.tenant_id != task.tenant_id
        or artifact.checkpoint_id != task.checkpoint_id
        or artifact.path != edit.path
        or sha256(artifact.content) != edit.base_sha256
    ):
        raise Problem(
            409,
            "INPUT_INTEGRITY_ERROR",
            "The frozen artifact referenced by this proposed edit is missing or changed.",
        )
    total_lines = len(split_artifact_lines(artifact.content))
    if total_lines == 0 or edit.line_start < 1 or edit.line_end > total_lines:
        raise Problem(
            422,
            "INVALID_PROPOSED_EDIT",
            f"Proposed edit line range {format_line_range(edit.line_start, edit.line_end)} "
            f"is outside {edit.path}'s {total_lines} line(s).",
        )
    redacted_replacement = redact_secrets_preserving_lines(edit.replacement)
    if len(redacted_replacement) > PROPOSED_EDIT_MAX_REPLACEMENT_CHARS:
        raise Problem(
            422,
            "INVALID_PROPOSED_EDIT",
            f"Proposed edit replacement exceeds the {PROPOSED_EDIT_MAX_REPLACEMENT_CHARS}-character limit.",
        )
    redacted_rationale = redact_secrets(edit.rationale)[:PROPOSED_EDIT_MAX_RATIONALE_CHARS]
    return {
        "path": canonical_path,
        "base_sha256": edit.base_sha256,
        "line_start": edit.line_start,
        "line_end": edit.line_end,
        "replacement": redacted_replacement,
        "rationale": redacted_rationale,
    }


def preview_proposed_edit_draft(
    db: Session,
    user_id: str,
    task_id: str,
    data: ProposedEditPreviewDraft | None,
    settings: Settings,
    client_header: str | None,
) -> dict[str, Any]:
    """Create an author-only CheckpointDraft applying a task's proposed edit to the current checkpoint."""
    task, workspace = section_edit_preview_access(db, user_id, task_id, client_header)
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before drafting a checkpoint.")
    if task.status != "succeeded" or not isinstance(task.result, dict):
        raise conflict("A succeeded task result is required before previewing a proposed edit.")
    raw_edit = task.result.get("proposed_edit")
    if not raw_edit:
        raise Problem(
            422,
            "NO_PROPOSED_EDIT",
            "This task result does not include a proposed section edit.",
        )
    try:
        edit = ProposedEdit.model_validate(raw_edit)
    except ValidationError as error:
        raise Problem(
            422,
            "INVALID_PROPOSED_EDIT",
            "The stored proposed edit is invalid.",
        ) from error

    current_checkpoint = (
        db.get(Checkpoint, workspace.current_checkpoint_id)
        if workspace.current_checkpoint_id
        else None
    )
    if not current_checkpoint or current_checkpoint.workspace_id != workspace.id:
        raise Problem(
            409,
            "STALE_BASE_ARTIFACT",
            "This exploration has no current checkpoint matching the proposed edit's base artifact.",
        )
    current_artifacts = list(
        db.scalars(
            select(ArtifactVersion)
            .where(ArtifactVersion.checkpoint_id == current_checkpoint.id)
            .order_by(ArtifactVersion.path)
        )
    )
    target_artifact = next((a for a in current_artifacts if a.path == edit.path), None)
    if target_artifact is None:
        raise Problem(
            409,
            "STALE_BASE_ARTIFACT",
            f"{edit.path} is no longer present in the current checkpoint "
            f"(c{current_checkpoint.sequence}). Create a new request against c{current_checkpoint.sequence}.",
        )
    if sha256(target_artifact.content) != target_artifact.sha256:
        raise Problem(
            409,
            "INPUT_INTEGRITY_ERROR",
            f"{edit.path} failed its stored integrity check.",
        )
    if target_artifact.sha256 != edit.base_sha256:
        raise Problem(
            409,
            "STALE_BASE_ARTIFACT",
            f"{edit.path} changed in a newer checkpoint (c{current_checkpoint.sequence}) since "
            "this task was frozen. Create a new request against the current checkpoint so newer "
            "work is not overwritten.",
        )

    before_content = target_artifact.content
    after_content = apply_line_replacement(
        before_content, edit.line_start, edit.line_end, edit.replacement
    )
    if len(after_content.encode("utf-8")) > settings.max_file_bytes:
        raise Problem(
            413,
            "FILE_TOO_LARGE",
            f"{edit.path} exceeds the configured file size limit after applying the proposed edit.",
        )

    range_label = format_line_range(edit.line_start, edit.line_end)
    title = (
        data.title
        if data and data.title
        else f"Apply section edit: {edit.path} ({range_label})"[:180]
    )
    default_summary = (
        f"Proposed section edit for `{edit.path}` ({range_label}) from task `{task.id[:8]}` "
        f"({task.title})." + (f"\n\nRationale: {edit.rationale}" if edit.rationale else "")
    )[:16000]
    summary = data.summary if data and data.summary else default_summary
    base_manifest = current_checkpoint.manifest or {}
    snapshot_files: list[SnapshotFile] = []
    for artifact in current_artifacts:
        mode: Literal["100644", "100755"] = "100755" if artifact.mode == "100755" else "100644"
        snapshot_files.append(
            SnapshotFile(
                path=artifact.path,
                content=after_content if artifact.path == edit.path else artifact.content,
                mode=mode,
                kind=_artifact_kind(artifact.kind),
            )
        )
    snapshot = Snapshot(
        title=title,
        summary=summary,
        files=snapshot_files,
        deleted_paths=[],
        repository=str(base_manifest.get("repository") or "")[:500],
        base_commit=str(base_manifest.get("base_commit") or ""),
        coverage="selected_files",
        findings=[str(item) for item in (base_manifest.get("findings") or [])][:20],
        risks=[str(item) for item in (base_manifest.get("risks") or [])][:20],
        source_task_id=task.id,
        base_checkpoint_id=current_checkpoint.id,
    )
    draft, warnings = create_draft(db, user_id, workspace.id, snapshot, settings)
    _, manifest, _ = prepare_snapshot(snapshot, settings)
    return {
        "draft": record(draft),
        "manifest": manifest,
        "warnings": warnings,
        "diff": {
            "path": edit.path,
            "base_sha256": edit.base_sha256,
            "before": before_content,
            "after": after_content,
            "line_start": edit.line_start,
            "line_end": edit.line_end,
            "rationale": edit.rationale,
        },
    }
