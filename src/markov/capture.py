"""Explicit path selection, final contents, and a second consistency pass."""

import os
import stat
import subprocess
from pathlib import Path

from markov.config import Settings
from markov.git_refs import inspect_local_git, strip_git_url_credentials
from markov.schemas import Snapshot, SnapshotFile
from markov.security import sha256
from markov.snapshots import prepare_snapshot, safe_path


class CaptureError(Exception):
    pass


def checked_file(root: Path, relative: str) -> Path:
    safe = safe_path(relative)
    candidate = root / safe
    current = root
    for part in Path(safe).parts:
        current = current / part
        if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
            raise CaptureError(f"Links and junctions are not captured: {relative}")
    if not candidate.resolve().is_relative_to(root):
        raise CaptureError(f"Path escapes the selected root: {relative}")
    return candidate


def read_consistent(path: Path, limit: int) -> tuple[bytes, str]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise CaptureError(f"Only regular text files can be captured: {path.name}")
        if before.st_size > limit:
            raise CaptureError(f"File exceeds the configured limit: {path.name}")
        content = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    if len(content) > limit or (before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise CaptureError(
            f"File changed during capture: {path.name}. Pause writers and try again."
        )
    return content, "100755" if before.st_mode & stat.S_IXUSR else "100644"


def git_value(root: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=10, check=False
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def safe_repository_url(url: str) -> str:
    return strip_git_url_credentials(url)


def capture_snapshot(
    root: Path,
    paths: list[str],
    *,
    title: str,
    summary: str,
    deleted_paths: list[str] | None = None,
    settings: Settings | None = None,
) -> Snapshot:
    config = settings or Settings()
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise CaptureError("The capture root must be a project directory.")
    git_before = inspect_local_git(root)
    base_before = git_before["commit"] or ""
    files = []
    hashes = {}
    for relative in paths:
        file = checked_file(root, relative)
        if not file.is_file():
            raise CaptureError(
                f"File not found: {relative}. Deletions must be selected with --delete."
            )
        content, mode = read_consistent(file, config.max_file_bytes)
        try:
            decoded = content.decode("utf-8")
        except UnicodeDecodeError as error:
            raise CaptureError(f"Binary/non-UTF-8 file is unsupported: {relative}") from error
        if "\x00" in decoded or decoded.startswith("version https://git-lfs.github.com/spec/"):
            raise CaptureError(f"Binary content or an LFS pointer is unsupported: {relative}")
        hashes[relative] = sha256(content)
        files.append(
            SnapshotFile(
                path=safe_path(relative),
                content=decoded,
                mode=mode,
                kind="code"
                if file.suffix in {".py", ".js", ".ts", ".tsx", ".rs", ".go", ".c", ".cpp", ".sh"}
                else "document",
            )
        )
    deletions = [safe_path(path) for path in (deleted_paths or [])]
    for path in deletions:
        if checked_file(root, path).exists():
            raise CaptureError(f"The path selected as deleted still exists: {path}")
    # Detect a writer changing an earlier file while a later file was read.
    for relative, expected in hashes.items():
        data, _ = read_consistent(checked_file(root, relative), config.max_file_bytes)
        if sha256(data) != expected:
            raise CaptureError(
                f"File changed across the capture window: {relative}. Pause writers and retry."
            )
    for path in deletions:
        if checked_file(root, path).exists():
            raise CaptureError(f"A deleted path reappeared during capture: {path}")
    git_after = inspect_local_git(root)
    if (git_after["commit"] or "") != base_before:
        raise CaptureError("The Git baseline changed during capture. Pause writers and retry.")
    snapshot = Snapshot(
        title=title,
        summary=summary,
        files=files,
        deleted_paths=deletions,
        repository=git_after["repo_url"] or "",
        base_commit=base_before,
        git_branch=git_after["branch"],
        git_dirty=bool(git_after["dirty"]) if git_after["is_git_repo"] else None,
        coverage="selected_files" if files or deletions else "document_only",
    )
    prepare_snapshot(snapshot, config)
    return snapshot
