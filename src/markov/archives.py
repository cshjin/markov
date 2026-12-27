"""A checkpoint archive contains immutable metadata and selected UTF-8 files."""

import io
import json
import zipfile
from collections.abc import Iterator, Sequence
from pathlib import PurePosixPath
from typing import Any

from markov.errors import Problem
from markov.models import ArtifactVersion, Checkpoint
from markov.security import sha256
from markov.snapshots import safe_path


def _integrity_error() -> Problem:
    return Problem(
        409,
        "INPUT_INTEGRITY_ERROR",
        "The checkpoint's stored files do not match its immutable manifest.",
    )


def _archive_path(value: object) -> str:
    if not isinstance(value, str):
        raise _integrity_error()
    try:
        normalized = safe_path(value)
    except Problem as error:
        raise Problem(
            409,
            "INVALID_ARCHIVE_PATH",
            "This checkpoint contains a path that cannot be safely exported.",
        ) from error
    if normalized != value:
        raise Problem(
            409,
            "INVALID_ARCHIVE_PATH",
            "Archive paths must already use their published canonical form.",
        )
    return normalized


def verify_checkpoint_integrity(
    checkpoint: Checkpoint, artifacts: Sequence[ArtifactVersion]
) -> tuple[bytes, dict[str, dict[str, Any]], list[str]]:
    """Verify a checkpoint's manifest hash, complete file set, deletions, and every artifact."""
    manifest = json.dumps(
        checkpoint.manifest,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    if sha256(manifest) != checkpoint.manifest_sha256:
        raise _integrity_error()
    descriptors = checkpoint.manifest.get("files")
    if not isinstance(descriptors, list):
        raise _integrity_error()
    expected: dict[str, dict[str, Any]] = {}
    for descriptor in descriptors:
        if not isinstance(descriptor, dict):
            raise _integrity_error()
        path = _archive_path(descriptor.get("path"))
        if path in expected:
            raise _integrity_error()
        expected[path] = descriptor
    actual_paths = [_archive_path(artifact.path) for artifact in artifacts]
    if len(set(actual_paths)) != len(actual_paths) or set(actual_paths) != set(expected):
        raise _integrity_error()
    for path in actual_paths:
        if any(parent.as_posix() in expected for parent in PurePosixPath(path).parents):
            raise Problem(
                409,
                "INVALID_ARCHIVE_PATH",
                "A selected file is also used as a directory in this checkpoint.",
            )
    deleted = checkpoint.manifest.get("deleted_paths", [])
    if not isinstance(deleted, list):
        raise _integrity_error()
    deleted_paths = [_archive_path(path) for path in deleted]
    if len(set(deleted_paths)) != len(deleted_paths) or set(deleted_paths).intersection(expected):
        raise _integrity_error()
    for artifact in artifacts:
        descriptor = expected[artifact.path]
        content = artifact.content.encode("utf-8")
        if (
            artifact.checkpoint_id != checkpoint.id
            or artifact.workspace_id != checkpoint.workspace_id
            or artifact.project_id != checkpoint.project_id
            or artifact.tenant_id != checkpoint.tenant_id
            or artifact.mode not in {"100644", "100755"}
            or artifact.kind not in {"document", "code", "log", "data"}
            or any(
                descriptor.get(key) != getattr(artifact, key)
                for key in ("sha256", "size", "mode", "kind")
            )
            or sha256(content) != artifact.sha256
            or len(content) != artifact.size
        ):
            raise _integrity_error()
    return manifest, expected, deleted_paths


def checkpoint_archive(checkpoint: Checkpoint, artifacts: Sequence[ArtifactVersion]) -> io.BytesIO:
    manifest, _, _ = verify_checkpoint_integrity(checkpoint, artifacts)
    entries = [
        (f"files/{artifact.path}", artifact.content.encode("utf-8"), int(artifact.mode, 8))
        for artifact in artifacts
    ]
    metadata = {
        "archive_format": "markov.checkpoint.v1",
        "checkpoint_id": checkpoint.id,
        "workspace_id": checkpoint.workspace_id,
        "sequence": checkpoint.sequence,
        "title": checkpoint.title,
        "author_id": checkpoint.author_id,
        "parent_id": checkpoint.parent_id,
        "published_at": checkpoint.created_at,
        "manifest_sha256": checkpoint.manifest_sha256,
        "files_prefix": "files/",
        "coverage": checkpoint.manifest.get("coverage"),
        "note": "Selected snapshot only. Baseline/dependencies may be absent; explicit deletions are listed in manifest.json and are not executed by this archive.",
    }
    buffer = io.BytesIO()
    try:
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, content, mode in [
                (
                    "checkpoint.json",
                    json.dumps(metadata, indent=2, ensure_ascii=False).encode("utf-8"),
                    0o100644,
                ),
                ("manifest.json", manifest, 0o100644),
                *sorted(entries),
            ]:
                # Fixed member timestamps make repeat downloads deterministic;
                # the actual publication time is retained in checkpoint.json.
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = mode << 16
                archive.writestr(info, content, compress_type=zipfile.ZIP_DEFLATED)
        buffer.seek(0)
        return buffer
    except BaseException:
        buffer.close()
        raise


def archive_chunks(buffer: io.BytesIO) -> Iterator[bytes]:
    try:
        while chunk := buffer.read(65536):
            yield chunk
    finally:
        buffer.close()
