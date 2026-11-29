"""Bounded in-database message attachments.

Attachments belong to the conversation, not to the immutable artifact record.
They are stored inline with the message so a backup remains self-contained;
size limits keep the rows cheap.
"""

import hashlib
import re
import secrets
from pathlib import PurePosixPath

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from markov.config import Settings
from markov.errors import Problem
from markov.models import MessageAttachment, Workspace

# Types a browser may render inline. Everything else downloads as an opaque file.
ALLOWED_TYPES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/avif",
    "application/pdf",
    "text/plain",
    "text/csv",
    "text/markdown",
    "application/json",
    "text/x-python",
    "text/x-typescript",
    "application/zip",
}
INLINE_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/avif"}
SAFE_NAME = re.compile(r"[^A-Za-z0-9._() -]+")


def safe_filename(name: str | None) -> str:
    candidate = PurePosixPath((name or "file").replace("\\", "/")).name.strip().strip(".")
    candidate = SAFE_NAME.sub("_", candidate).strip(". ")
    return (candidate or "file")[:120]


def validate_content_type(content_type: str | None) -> str:
    normalized = (content_type or "application/octet-stream").split(";")[0].strip().lower()
    if normalized not in ALLOWED_TYPES:
        raise Problem(
            415,
            "UNSUPPORTED_ATTACHMENT_TYPE",
            "Attach a png, jpeg, gif, webp, avif, pdf, text, csv, markdown, json, or zip file.",
        )
    return normalized


async def stage_upload(
    db: Session,
    settings: Settings,
    *,
    workspace: Workspace,
    uploader_id: str,
    upload: UploadFile,
) -> MessageAttachment:
    content_type = validate_content_type(upload.content_type)
    data = await upload.read(settings.max_attachment_bytes + 1)
    if len(data) > settings.max_attachment_bytes:
        raise Problem(
            413,
            "ATTACHMENT_TOO_LARGE",
            f"Each attachment may be at most {settings.max_attachment_bytes} bytes.",
        )
    if not data:
        raise Problem(422, "EMPTY_ATTACHMENT", "The attachment is empty.")
    attachment = MessageAttachment(
        id=secrets.token_hex(16),
        tenant_id=workspace.tenant_id,
        project_id=workspace.project_id,
        workspace_id=workspace.id,
        uploader_id=uploader_id,
        filename=safe_filename(upload.filename),
        content_type=content_type,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
    )
    db.add(attachment)
    db.flush()
    return attachment


def staged_attachments(
    db: Session,
    *,
    workspace_id: str,
    uploader_id: str,
    attachment_ids: list[str],
    settings: Settings,
) -> list[MessageAttachment]:
    if len(attachment_ids) > settings.max_attachments_per_message:
        raise Problem(
            422,
            "TOO_MANY_ATTACHMENTS",
            f"Attach at most {settings.max_attachments_per_message} files to one message.",
        )
    if not attachment_ids:
        return []
    rows = list(
        db.scalars(
            select(MessageAttachment)
            .where(MessageAttachment.id.in_(attachment_ids))
            .with_for_update()
        )
    )
    found = {row.id: row for row in rows}
    if len(found) != len(set(attachment_ids)):
        from markov.errors import not_found

        raise not_found()
    ordered = [found[item] for item in attachment_ids]
    total = 0
    for row in ordered:
        if (
            row.workspace_id != workspace_id
            or row.uploader_id != uploader_id
            or row.message_id is not None
            or row.bound_at is not None
        ):
            raise Problem(
                409,
                "ATTACHMENT_UNAVAILABLE",
                "That attachment was uploaded elsewhere or already sent.",
            )
        total += row.size
    if total > settings.max_attachment_total_bytes:
        raise Problem(
            413,
            "ATTACHMENTS_TOO_LARGE",
            f"Attachments may total at most {settings.max_attachment_total_bytes} bytes.",
        )
    return ordered
