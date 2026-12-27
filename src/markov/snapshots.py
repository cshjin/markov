"""Explicit, immutable text snapshots. Diff is a view, never the source of truth."""

import re
import time
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.config import Settings
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.git_refs import validate_git_branch, validate_git_subdir
from markov.models import ArtifactVersion, Checkpoint, CheckpointDraft, Task
from markov.policy import workspace_access
from markov.schemas import Snapshot
from markov.security import canonical_hash, sha256

SECRET_PATTERNS = [
    re.compile(r"\bmk_[A-Za-z0-9_-]{40,}\b"),
    re.compile(
        r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
        re.DOTALL | re.IGNORECASE,
    ),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{32,}\b"),
    re.compile(r"\bAKIA[A-Z0-9]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bxapp-[0-9]+-[A-Za-z0-9-]+-[0-9]+-[A-Za-z0-9]+\b"),
]
_DIAGNOSTIC_EXTRA_SECRETS = [
    re.compile(r"\bakia[a-z0-9]{16}\b", re.IGNORECASE),
]
_AUTH_ASSIGNMENT = re.compile(
    r"""(?i)(\b(?:authorization|proxy-authorization|x-api-key|api[-_]?key|access[-_]?token)["']?\s*[:=]\s*)(?:\[REDACTED(?: CREDENTIAL)?\]|"[^"]*"|'[^']*'|(?:[A-Za-z0-9_-]{2,20}[ \t]+)?[^\s,"';<>\]}]+)"""
)
_AUTH_SCHEME = re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SINGLE_LINE_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
LINE_BREAK = re.compile(r"\r\n|\r|\n")
_TRAILING_LINE_BREAK = re.compile(r"(?:\r\n|\r|\n)\Z")


def split_artifact_lines(content: str) -> list[str]:
    """Split text strictly on CR/LF/CRLF, matching browser JS line numbering."""
    if not content:
        return []
    trimmed = _TRAILING_LINE_BREAK.sub("", content)
    return LINE_BREAK.split(trimmed)


def redact_secrets_preserving_lines(content: str) -> str:
    """Redact every secret match in full text while keeping exact line boundaries intact.

    Multiline matches (such as PEM private key blocks) have every interior line segment
    replaced with `[REDACTED CREDENTIAL]` while preserving the original line breaks so
    line numbers never shift and interior lines cannot leak.
    """
    spans: list[tuple[int, int]] = []
    for pattern in SECRET_PATTERNS:
        for match in pattern.finditer(content):
            spans.append((match.start(), match.end()))
    if not spans:
        return content
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    output: list[str] = []
    cursor = 0
    for start, end in merged:
        output.append(content[cursor:start])
        segment = content[start:end]
        pieces: list[str] = []
        seg_cursor = 0
        for br in LINE_BREAK.finditer(segment):
            pieces.append("[REDACTED CREDENTIAL]")
            pieces.append(br.group(0))
            seg_cursor = br.end()
        if seg_cursor < len(segment) or not pieces:
            pieces.append("[REDACTED CREDENTIAL]")
        output.append("".join(pieces))
        cursor = end
    output.append(content[cursor:])
    return "".join(output)


def safe_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    parsed = PurePosixPath(normalized)
    if (
        not normalized
        or parsed.is_absolute()
        or any(part in {"", ".", ".."} for part in normalized.split("/"))
        or any(char in normalized for char in ("\x00", ":", "\n", "\r"))
        or any(
            part in {".git", ".ssh", ".aws", ".azure", ".markov", "node_modules", ".venv"}
            for part in parsed.parts
        )
        or any(
            part == ".env" or (part.startswith(".env.") and part != ".env.example")
            for part in parsed.parts
        )
    ):
        raise Problem(422, "UNSAFE_PATH", f"Select a safe, relative project path: {path[:120]}")
    return parsed.as_posix()


def secret_warnings(content: str, path: str) -> list[str]:
    return (
        [f"Potential credential in {path}. Review the exact content before sharing."]
        if any(pattern.search(content) for pattern in SECRET_PATTERNS)
        else []
    )


def redact_secrets(content: str) -> str:
    for pattern in SECRET_PATTERNS:
        content = pattern.sub("[REDACTED CREDENTIAL]", content)
    return content


def redact_diagnostic_text(content: str, *, single_line: bool = False) -> str:
    """Strip PEM blocks, auth/API-key headers, known tokens, ANSI escapes and control chars."""
    text = redact_secrets(content)
    for pattern in _DIAGNOSTIC_EXTRA_SECRETS:
        text = pattern.sub("[REDACTED CREDENTIAL]", text)
    text = _AUTH_ASSIGNMENT.sub(r"\1[REDACTED]", text)
    text = _AUTH_SCHEME.sub("[REDACTED AUTHORIZATION]", text)
    text = _ANSI_ESCAPE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if single_line:
        text = _SINGLE_LINE_CONTROL.sub(" ", text)
        return " ".join(text.encode("utf-8", errors="replace").decode().split())
    text = _CONTROL_CHARS.sub(" ", text)
    return text.encode("utf-8", errors="replace").decode().strip()


def prepare_snapshot(
    snapshot: Snapshot, settings: Settings
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    body = snapshot.model_dump()
    clean_branch = validate_git_branch(body.get("git_branch"))
    if clean_branch is None:
        body.pop("git_branch", None)
    else:
        body["git_branch"] = clean_branch
    clean_subdir = validate_git_subdir(body.get("git_subdir"))
    if clean_subdir is None:
        body.pop("git_subdir", None)
    else:
        body["git_subdir"] = clean_subdir
    if body.get("git_dirty") is None:
        body.pop("git_dirty", None)
    seen: set[str] = set()
    total = len(snapshot.summary.encode())
    warnings = secret_warnings(snapshot.summary, "summary")
    if body.get("repository"):
        warnings.extend(secret_warnings(str(body["repository"]), "repository"))
    manifest_files = []
    for file in body["files"]:
        file["path"] = safe_path(file["path"])
        if file["path"] in seen:
            raise Problem(422, "DUPLICATE_PATH", "Each path may appear only once in a snapshot.")
        seen.add(file["path"])
        encoded = file["content"].encode("utf-8")
        if b"\x00" in encoded or file["content"].startswith(
            "version https://git-lfs.github.com/spec/"
        ):
            raise Problem(
                422,
                "UNSUPPORTED_FILE",
                "This release accepts UTF-8 text, not binary files or LFS pointers.",
            )
        if len(encoded) > settings.max_file_bytes:
            raise Problem(
                413, "FILE_TOO_LARGE", f"{file['path']} exceeds the configured file size limit."
            )
        total += len(encoded)
        warnings.extend(secret_warnings(file["content"], file["path"]))
        manifest_files.append(
            {k: v for k, v in file.items() if k != "content"}
            | {"sha256": sha256(encoded), "size": len(encoded)}
        )
    deleted = [safe_path(path) for path in body["deleted_paths"]]
    if len(set(deleted)) != len(deleted) or seen.intersection(deleted):
        raise Problem(422, "DUPLICATE_PATH", "A path cannot be both included and deleted.")
    body["deleted_paths"] = deleted
    if total > settings.max_checkpoint_bytes:
        raise Problem(
            413, "CHECKPOINT_TOO_LARGE", "This snapshot exceeds the configured total size limit."
        )
    manifest = {k: v for k, v in body.items() if k != "files"}
    manifest.update({"schema_version": "1.0", "files": manifest_files, "total_bytes": total})
    return body, manifest, warnings


def create_draft(
    db: Session, user_id: str, workspace_id: str, snapshot: Snapshot, settings: Settings
) -> tuple[CheckpointDraft, list[str]]:
    workspace = workspace_access(db, user_id, workspace_id)
    if (
        snapshot.base_checkpoint_id
        and snapshot.base_checkpoint_id != workspace.current_checkpoint_id
    ):
        raise conflict(
            "The checkpoint you started from is no longer current. Review the latest state before publishing a follow-up."
        )
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before publishing new work.")
    if snapshot.source_task_id:
        task = db.get(Task, snapshot.source_task_id)
        if not task or task.workspace_id != workspace.id or task.status != "succeeded":
            raise not_found()
    body, manifest, warnings = prepare_snapshot(snapshot, settings)
    draft = persist(
        db,
        CheckpointDraft(
            tenant_id=workspace.tenant_id,
            project_id=workspace.project_id,
            workspace_id=workspace.id,
            author_id=user_id,
            snapshot=body,
            manifest_sha256=canonical_hash(manifest),
            base_sequence=workspace.checkpoint_seq,
        ),
    )
    return draft, warnings


def publish_draft(
    db: Session,
    user_id: str,
    draft_id: str,
    expected_hash: str,
    acknowledge_warnings: bool,
    settings: Settings,
) -> Checkpoint:
    draft = db.scalar(
        select(CheckpointDraft).where(CheckpointDraft.id == draft_id).with_for_update()
    )
    if not draft or draft.author_id != user_id:
        raise not_found()
    workspace = workspace_access(db, user_id, draft.workspace_id)
    db.refresh(workspace, with_for_update=True)
    if expected_hash != draft.manifest_sha256:
        raise conflict("The preview changed. Review and publish the exact manifest again.")
    if draft.published_id:
        checkpoint = db.get(Checkpoint, draft.published_id)
        assert checkpoint is not None
        return checkpoint
    if workspace.checkpoint_seq != draft.base_sequence:
        raise conflict(
            "A newer checkpoint was published. Create a new preview against the current version."
        )
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before publishing.")
    body, manifest, warnings = prepare_snapshot(Snapshot.model_validate(draft.snapshot), settings)
    if warnings and not acknowledge_warnings:
        raise Problem(
            422, "REVIEW_WARNINGS", "Review potential credentials in the preview before publishing."
        )
    checkpoint = persist(
        db,
        Checkpoint(
            tenant_id=workspace.tenant_id,
            project_id=workspace.project_id,
            workspace_id=workspace.id,
            sequence=workspace.checkpoint_seq + 1,
            title=body["title"],
            summary=body["summary"],
            author_id=user_id,
            parent_id=workspace.current_checkpoint_id,
            manifest=manifest,
            manifest_sha256=draft.manifest_sha256,
        ),
    )
    for file, descriptor in zip(body["files"], manifest["files"], strict=True):
        db.add(
            ArtifactVersion(
                tenant_id=workspace.tenant_id,
                project_id=workspace.project_id,
                workspace_id=workspace.id,
                checkpoint_id=checkpoint.id,
                path=file["path"],
                kind=file["kind"],
                content=file["content"],
                sha256=descriptor["sha256"],
                size=descriptor["size"],
                mode=file["mode"],
            )
        )
    draft.published_id = checkpoint.id
    workspace.current_checkpoint_id = checkpoint.id
    workspace.checkpoint_seq = checkpoint.sequence
    workspace.version += 1
    workspace.updated_at = time.time()
    emit(
        db,
        workspace,
        "checkpoint.published",
        f"Published c{checkpoint.sequence}: {checkpoint.title}",
        user_id,
        refs={"checkpoint_id": checkpoint.id, "manifest_sha256": checkpoint.manifest_sha256},
    )
    return checkpoint
