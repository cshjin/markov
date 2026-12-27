"""Section-level proposed edits with strict publication checks and diff-first draft previews.

A proposed edit is strictly a suggestion carried on an immutable task result: it never
auto-publishes a checkpoint or raises evidence trust. Turning a proposed edit into a
checkpoint always requires an explicit human draft preview (checked against the current
checkpoint's exact artifact SHA-256 and complete manifest integrity) followed by two-phase
manifest publication.
"""

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.archives import verify_checkpoint_integrity
from markov.boundaries import check_section_edit_allowed, parse_boundaries
from markov.config import Settings
from markov.errors import Problem, conflict, not_found
from markov.models import Agent, ArtifactVersion, Checkpoint, Task, Workspace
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
    LINE_BREAK,
    create_draft,
    prepare_snapshot,
    redact_secrets,
    redact_secrets_preserving_lines,
    safe_path,
    split_artifact_lines,
)
from markov.views import record

MAX_SECTION_EXCERPT_CHARS = 2000
MAX_PRIOR_REPLACEMENT_EXCERPT_CHARS = 500
MAX_PRIOR_RATIONALE_CHARS = 300

PROPOSED_EDIT_CONTRACT = (
    'You may optionally include "proposed_edit": '
    '{"path": "<exact frozen artifact path>", "base_sha256": "<exact frozen sha256>", '
    '"line_start": <1-based int>, "line_end": <int >= line_start>, '
    '"replacement": "<proposed UTF-8 replacement text for that exact line range>", '
    '"rationale": "<concise explanation>"}. '
    "Use the exact section_target path and sha256, and keep line_start..line_end within "
    "section_target.line_start..section_target.line_end. A proposed_edit is only a "
    "suggestion for human diff review; it is never auto-published."
)


@dataclass(frozen=True)
class _LineSpan:
    text_start: int
    text_end: int
    eol: str
    full_end: int


def _artifact_kind(value: str) -> Literal["document", "code", "log", "data"]:
    if value == "code":
        return "code"
    if value == "log":
        return "log"
    if value == "data":
        return "data"
    return "document"


def _artifact_mode(value: str) -> Literal["100644", "100755"]:
    return "100755" if value == "100755" else "100644"


def _checkpoint_coverage(value: Any) -> Literal["selected_files", "document_only"]:
    if value == "selected_files":
        return "selected_files"
    if value == "document_only":
        return "document_only"
    raise Problem(
        409,
        "INPUT_INTEGRITY_ERROR",
        "The checkpoint manifest has an invalid coverage value.",
    )


def format_line_range(line_start: int, line_end: int) -> str:
    if line_end == line_start:
        return f"L{line_start}"
    return f"L{line_start}–L{line_end}"


def _scan_line_spans(content: str) -> list[_LineSpan]:
    """Scan exact character spans and original CR/LF/CRLF terminators matching split_artifact_lines."""
    if not content:
        return []
    spans: list[_LineSpan] = []
    cursor = 0
    total_len = len(content)
    for match in LINE_BREAK.finditer(content):
        spans.append(
            _LineSpan(
                text_start=cursor,
                text_end=match.start(),
                eol=match.group(0),
                full_end=match.end(),
            )
        )
        cursor = match.end()
    if cursor < total_len:
        spans.append(
            _LineSpan(
                text_start=cursor,
                text_end=total_len,
                eol="",
                full_end=total_len,
            )
        )
    return spans


def apply_line_replacement(content: str, line_start: int, line_end: int, replacement: str) -> str:
    """Replace 1-based inclusive line_start..line_end without modifying untouched prefix/suffix bytes."""
    spans = _scan_line_spans(content)
    total_lines = len(spans)
    if total_lines == 0 or line_start < 1 or line_end < line_start or line_end > total_lines:
        raise Problem(
            422,
            "INVALID_LINE_RANGE",
            f"Line range {format_line_range(line_start, line_end)} is outside this artifact's "
            f"{total_lines} line(s).",
        )
    first = spans[line_start - 1]
    last = spans[line_end - 1]
    prefix = content[: first.text_start]
    suffix = content[last.full_end :]
    replacement_lines = split_artifact_lines(replacement)
    if not replacement_lines:
        return prefix + suffix
    local_eol = next(
        (span.eol for span in spans[line_start - 1 : line_end] if span.eol),
        spans[line_start - 2].eol if line_start > 1 and spans[line_start - 2].eol else "\n",
    )
    middle = local_eol.join(replacement_lines) + last.eol
    return prefix + middle + suffix


def sanitize_proposed_edit(edit: ProposedEdit) -> tuple[ProposedEdit | None, str | None]:
    """Redact secrets from `replacement` and `rationale` and re-check size bounds."""
    redacted_replacement = redact_secrets_preserving_lines(edit.replacement)
    if len(redacted_replacement) > PROPOSED_EDIT_MAX_REPLACEMENT_CHARS:
        return (
            None,
            f"Proposed edit replacement exceeds the {PROPOSED_EDIT_MAX_REPLACEMENT_CHARS}-character limit after redaction.",
        )
    redacted_rationale = redact_secrets(edit.rationale)[:PROPOSED_EDIT_MAX_RATIONALE_CHARS]
    return (
        edit.model_copy(
            update={"replacement": redacted_replacement, "rationale": redacted_rationale}
        ),
        None,
    )


def prior_proposed_edit_summary(result: dict[str, Any] | None) -> dict[str, Any] | None:
    """Bounded, redacted metadata of a prior task's proposed_edit for follow-up manifests."""
    edit = (result or {}).get("proposed_edit")
    if not isinstance(edit, dict) or not edit.get("path"):
        return None
    replacement = redact_secrets_preserving_lines(str(edit.get("replacement") or ""))
    truncated = len(replacement) > MAX_PRIOR_REPLACEMENT_EXCERPT_CHARS
    excerpt = (
        replacement[: MAX_PRIOR_REPLACEMENT_EXCERPT_CHARS - 1].rstrip() + "…"
        if truncated
        else replacement
    )
    return {
        "path": str(edit["path"]),
        "base_sha256": str(edit.get("base_sha256") or ""),
        "line_start": edit.get("line_start"),
        "line_end": edit.get("line_end"),
        "rationale": redact_secrets(str(edit.get("rationale") or ""))[:MAX_PRIOR_RATIONALE_CHARS],
        "replacement_excerpt": excerpt,
        "replacement_truncated": truncated,
    }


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


def mock_proposed_edit(
    section_target: dict[str, Any],
    goal: str,
    *,
    full_content: str | None = None,
    source_truncated: bool = False,
) -> ProposedEdit | None:
    """Deterministic, valid ProposedEdit for the mock adapter when `section_target` is frozen.

    Returns `None` (omits `proposed_edit`) if the target source was truncated in the context
    package or the complete replacement would exceed `PROPOSED_EDIT_MAX_REPLACEMENT_CHARS`,
    so the mock adapter never emits a silently truncated replacement.
    """
    if source_truncated:
        return None
    path = str(section_target["path"])
    line_start = int(section_target["line_start"])
    line_end = int(section_target["line_end"])
    heading = section_target.get("heading")
    label = f" ({heading})" if heading else ""
    if full_content is not None:
        all_redacted = split_artifact_lines(redact_secrets_preserving_lines(full_content))
        if not (1 <= line_start <= line_end <= len(all_redacted)):
            return None
        base_lines = all_redacted[line_start - 1 : line_end]
    else:
        raw_excerpt = str(section_target.get("base_excerpt") or "")
        if len(raw_excerpt) >= MAX_SECTION_EXCERPT_CHARS and raw_excerpt.endswith("…"):
            return None
        base_lines = split_artifact_lines(raw_excerpt)
    goal_line = redact_secrets(" ".join(goal.split()))[:120]
    if path.endswith((".py", ".sh", ".toml", ".yaml", ".yml")):
        note = f"# Revised section {format_line_range(line_start, line_end)}{label}: {goal_line}"
    elif path.endswith((".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".c", ".cpp")):
        note = f"// Revised section {format_line_range(line_start, line_end)}{label}: {goal_line}"
    else:
        note = f"Revised section ({format_line_range(line_start, line_end)}{label}): {goal_line}"
    replacement_lines = [base_lines[0], note, *base_lines[1:]] if base_lines else [note]
    replacement = "\n".join(replacement_lines)
    if len(replacement) > PROPOSED_EDIT_MAX_REPLACEMENT_CHARS:
        return None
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
    """Validate and redact a model's optional `proposed_edit`; drop visibly with a note if invalid."""
    if raw is None:
        return None, None
    try:
        edit = ProposedEdit.model_validate(raw)
    except ValidationError:
        return None, "The model returned a malformed proposed_edit, which was dropped."
    manifest = package.get("manifest") or {}
    frozen_boundaries = parse_boundaries(manifest.get("boundaries"))
    if not frozen_boundaries.allow_section_edits:
        return (
            None,
            "Agent boundaries disallow section edits, so the model's proposed_edit was dropped.",
        )
    if frozen_boundaries.allowed_paths is not None:
        from markov.acp_contract import matches_write_pattern

        if not matches_write_pattern(edit.path, frozen_boundaries.allowed_paths):
            return (
                None,
                f"The model returned a proposed_edit for '{edit.path}', which is outside the agent's allowed_paths boundary, so it was dropped.",
            )
    section_target = manifest.get("section_target")
    if isinstance(section_target, dict) and section_target.get("path"):
        if edit.path != section_target.get("path") or edit.base_sha256 != section_target.get(
            "sha256"
        ):
            return (
                None,
                "The model returned a proposed_edit that did not match the frozen section target, so it was dropped.",
            )
        target_start = section_target.get("line_start")
        target_end = section_target.get("line_end")
        if (
            type(target_start) is int
            and type(target_end) is int
            and (edit.line_start < target_start or edit.line_end > target_end)
        ):
            return (
                None,
                f"The model returned a proposed_edit outside the frozen section target line range "
                f"({format_line_range(edit.line_start, edit.line_end)} vs "
                f"{format_line_range(target_start, target_end)}), so it was dropped.",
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
    sanitized, sanitize_error = sanitize_proposed_edit(edit)
    if sanitized is None:
        return None, f"{sanitize_error} The proposed_edit was dropped."
    return sanitized, None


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
    handle = (manifest.get("agent") or {}).get("handle")
    check_section_edit_allowed(manifest.get("boundaries"), canonical_path, handle=handle)
    live_agent = db.get(Agent, task.agent_id)
    if live_agent is not None:
        check_section_edit_allowed(live_agent, canonical_path)
    section_target = manifest.get("section_target")
    if isinstance(section_target, dict) and section_target.get("path"):
        if edit.path != section_target.get("path") or edit.base_sha256 != section_target.get(
            "sha256"
        ):
            raise Problem(
                422,
                "INVALID_PROPOSED_EDIT",
                "Proposed edit path and base_sha256 must match the task's frozen section target.",
            )
        target_start = section_target.get("line_start")
        target_end = section_target.get("line_end")
        if (
            type(target_start) is int
            and type(target_end) is int
            and (edit.line_start < target_start or edit.line_end > target_end)
        ):
            raise Problem(
                422,
                "INVALID_PROPOSED_EDIT",
                f"Proposed edit line range {format_line_range(edit.line_start, edit.line_end)} "
                f"must stay within the frozen section target "
                f"{format_line_range(target_start, target_end)}.",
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
    sanitized, sanitize_error = sanitize_proposed_edit(edit)
    if sanitized is None:
        raise Problem(
            422,
            "INVALID_PROPOSED_EDIT",
            sanitize_error or "Proposed edit exceeds size bounds after redaction.",
        )
    return {
        "path": canonical_path,
        "base_sha256": sanitized.base_sha256,
        "line_start": sanitized.line_start,
        "line_end": sanitized.line_end,
        "replacement": sanitized.replacement,
        "rationale": sanitized.rationale,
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
    _, _, verified_deleted_paths = verify_checkpoint_integrity(
        current_checkpoint, current_artifacts
    )
    target_artifact = next((a for a in current_artifacts if a.path == edit.path), None)
    if target_artifact is None:
        raise Problem(
            409,
            "STALE_BASE_ARTIFACT",
            f"{edit.path} is no longer present in the current checkpoint "
            f"(c{current_checkpoint.sequence}). Create a new request against c{current_checkpoint.sequence}.",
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
    coverage = _checkpoint_coverage(base_manifest.get("coverage", "selected_files"))
    snapshot_files: list[SnapshotFile] = [
        SnapshotFile(
            path=artifact.path,
            content=after_content if artifact.path == edit.path else artifact.content,
            mode=_artifact_mode(artifact.mode),
            kind=_artifact_kind(artifact.kind),
        )
        for artifact in current_artifacts
    ]
    raw_git_branch = base_manifest.get("git_branch")
    raw_git_subdir = base_manifest.get("git_subdir")
    raw_git_dirty = base_manifest.get("git_dirty")
    base_commit = str(base_manifest.get("base_commit") or "")
    # Applying a proposed section edit changes file contents relative to base_commit;
    # mark git_dirty=True whenever a base_commit is recorded so UI/CLI disclose divergence.
    git_dirty: bool | None = (
        True if base_commit else (raw_git_dirty if isinstance(raw_git_dirty, bool) else None)
    )
    snapshot = Snapshot(
        title=title,
        summary=summary,
        files=snapshot_files,
        deleted_paths=list(verified_deleted_paths),
        repository=str(base_manifest.get("repository") or "")[:500],
        base_commit=base_commit,
        git_branch=raw_git_branch if isinstance(raw_git_branch, str) and raw_git_branch else None,
        git_subdir=raw_git_subdir if isinstance(raw_git_subdir, str) and raw_git_subdir else None,
        git_dirty=git_dirty,
        coverage=coverage,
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
