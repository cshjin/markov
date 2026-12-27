"""Persistent identities and immutable versions; no private runtime conversations."""

import time
import uuid
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    event,
    false,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def new_id() -> str:
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    pass


class Record:
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    created_at: Mapped[float] = mapped_column(Float, default=time.time, index=True)


class TenantScoped:
    tenant_id: Mapped[str] = mapped_column(ForeignKey("teams.id"), index=True)


class ProjectScoped(TenantScoped):
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)


class User(Record, Base):
    __tablename__ = "users"
    email: Mapped[str] = mapped_column(String(254), unique=True)
    handle: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    preferences: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, server_default=text("'{}'")
    )


class Team(Record, Base):
    __tablename__ = "teams"
    name: Mapped[str] = mapped_column(String(100))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))


class Membership(Record, TenantScoped, Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("tenant_id", "user_id"),)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(20), default="member")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Project(Record, TenantScoped, Base):
    __tablename__ = "projects"
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="")
    repository: Mapped[str] = mapped_column(String(500), default="")
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    color: Mapped[str] = mapped_column(String(20), default="sage")


class ProjectMember(Record, ProjectScoped, Base):
    __tablename__ = "project_members"
    __table_args__ = (UniqueConstraint("project_id", "user_id"),)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(20), default="member")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Invitation(Record, ProjectScoped, Base):
    __tablename__ = "invitations"
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    email: Mapped[str] = mapped_column(String(254), default="")
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    expires_at: Mapped[float] = mapped_column(Float)
    used_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))


class Credential(Record, Base):
    __tablename__ = "credentials"
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(100), default="")
    runner_id: Mapped[str | None] = mapped_column(ForeignKey("runners.id"))
    # Issued to a terminal through the device-login flow, not created in the browser.
    device_login: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    expires_at: Mapped[float] = mapped_column(Float)
    revoked_at: Mapped[float | None] = mapped_column(Float)


class DeviceCode(Record, Base):
    __tablename__ = "device_codes"
    device_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_code: Mapped[str] = mapped_column(String(12), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    expires_at: Mapped[float] = mapped_column(Float)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    consumed: Mapped[bool] = mapped_column(Boolean, default=False)
    last_poll: Mapped[float] = mapped_column(Float, default=0)


class Workspace(Record, ProjectScoped, Base):
    __tablename__ = "workspaces"
    title: Mapped[str] = mapped_column(String(180))
    goal: Mapped[str] = mapped_column(Text)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(20), default="exploring")
    visibility: Mapped[str] = mapped_column(String(20), default="project")
    member_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    version: Mapped[int] = mapped_column(Integer, default=1)
    checkpoint_seq: Mapped[int] = mapped_column(Integer, default=0)
    current_checkpoint_id: Mapped[str | None] = mapped_column(String(32))
    accepted_checkpoint_id: Mapped[str | None] = mapped_column(String(32))
    git_binding: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, default=None)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time, index=True)


class Agent(Record, ProjectScoped, Base):
    __tablename__ = "agents"
    __table_args__ = (UniqueConstraint("project_id", "handle"),)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    handle: Mapped[str] = mapped_column(String(40))
    description: Mapped[str] = mapped_column(Text, default="")
    instructions: Mapped[str] = mapped_column(Text, default="")
    tagline: Mapped[str] = mapped_column(String(140), default="")
    capabilities: Mapped[list[str]] = mapped_column(JSON, default=list)
    execution_mode: Mapped[str] = mapped_column(String(20), default="hosted")
    model_profile: Mapped[str | None] = mapped_column(String(64), default=None)
    policy: Mapped[str] = mapped_column(String(20), default="auto")
    boundaries: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, server_default=text("'{}'")
    )
    paused: Mapped[bool] = mapped_column(Boolean, default=False)


class Fleet(Record, ProjectScoped, Base):
    __tablename__ = "fleets"
    __table_args__ = (UniqueConstraint("project_id", "handle"),)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    handle: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="")
    delegation_policy: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="active")
    version: Mapped[int] = mapped_column(Integer, default=1)


class FleetMember(Record, ProjectScoped, Base):
    __tablename__ = "fleet_members"
    __table_args__ = (
        UniqueConstraint("fleet_id", "agent_id"),
        Index("ix_fleet_members_single_agent", "agent_id", unique=True),
    )
    fleet_id: Mapped[str] = mapped_column(ForeignKey("fleets.id"), index=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), index=True)
    role: Mapped[str] = mapped_column(String(20), default="member")


class Enrollment(Record, ProjectScoped, Base):
    __tablename__ = "enrollments"
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[float] = mapped_column(Float)
    used: Mapped[bool] = mapped_column(Boolean, default=False)


class Runner(Record, ProjectScoped, Base):
    __tablename__ = "runners"
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), index=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(100))
    platform: Mapped[str] = mapped_column(String(100))
    adapter: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="active")
    capabilities: Mapped[list[str]] = mapped_column(JSON, default=list)
    recipes: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    facility_profiles: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    acp_profiles: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    last_seen: Mapped[float] = mapped_column(Float, default=time.time)


class CheckpointDraft(Record, ProjectScoped, Base):
    __tablename__ = "checkpoint_drafts"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    base_sequence: Mapped[int] = mapped_column(Integer)
    published_id: Mapped[str | None] = mapped_column(String(32))


class Checkpoint(Record, ProjectScoped, Base):
    __tablename__ = "checkpoints"
    __table_args__ = (UniqueConstraint("workspace_id", "sequence"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(180))
    summary: Mapped[str] = mapped_column(Text)
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("checkpoints.id"))
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    local_origin: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, default=None)


class ArtifactVersion(Record, ProjectScoped, Base):
    __tablename__ = "artifact_versions"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    checkpoint_id: Mapped[str | None] = mapped_column(ForeignKey("checkpoints.id"), index=True)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"), index=True)
    path: Mapped[str] = mapped_column(String(500))
    kind: Mapped[str] = mapped_column(String(30), default="document")
    content: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(String(8), default="100644")


class ArtifactComment(Record, ProjectScoped, Base):
    """An anchored human comment on one immutable artifact version; never starts work implicitly."""

    __tablename__ = "artifact_comments"
    __table_args__ = (
        UniqueConstraint("author_id", "idempotency_key"),
        Index("ix_artifact_comments_artifact_created", "artifact_id", "created_at"),
    )
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    checkpoint_id: Mapped[str | None] = mapped_column(ForeignKey("checkpoints.id"), index=True)
    artifact_id: Mapped[str] = mapped_column(ForeignKey("artifact_versions.id"), index=True)
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    line_start: Mapped[int | None] = mapped_column(Integer)
    line_end: Mapped[int | None] = mapped_column(Integer)
    quote: Mapped[str | None] = mapped_column(String(500))
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open")
    resolved_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[float | None] = mapped_column(Float)
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    payload_sha256: Mapped[str | None] = mapped_column(String(64))


class WorkRequest(Record, ProjectScoped, Base):
    __tablename__ = "work_requests"
    __table_args__ = (UniqueConstraint("requester_id", "idempotency_key"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    checkpoint_id: Mapped[str] = mapped_column(ForeignKey("checkpoints.id"))
    requester_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    actor_kind: Mapped[str] = mapped_column(String(20), default="human")
    actor_id: Mapped[str] = mapped_column(String(32))
    target_kind: Mapped[str] = mapped_column(String(20))
    target_id: Mapped[str] = mapped_column(String(32), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    title: Mapped[str] = mapped_column(String(180))
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), default="pending")
    response: Mapped[str | None] = mapped_column(Text)
    resolved_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[float | None] = mapped_column(Float)
    task_id: Mapped[str | None] = mapped_column(String(32))
    fleet_id: Mapped[str | None] = mapped_column(ForeignKey("fleets.id"), index=True)
    standing_request_id: Mapped[str | None] = mapped_column(
        ForeignKey("standing_requests.id"), index=True
    )
    standing_request_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("standing_request_versions.id")
    )
    source_comment_id: Mapped[str | None] = mapped_column(
        ForeignKey(
            "artifact_comments.id", use_alter=True, name="fk_work_requests_source_comment_id"
        ),
        index=True,
    )
    idempotency_key: Mapped[str] = mapped_column(String(100))
    payload_sha256: Mapped[str] = mapped_column(String(64))


class Task(Record, ProjectScoped, Base):
    __tablename__ = "tasks"
    __table_args__ = (
        Index("ix_tasks_routing", "agent_id", "status", "created_at"),
        Index("ix_tasks_requester", "project_id", "requester_id"),
    )
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    request_id: Mapped[str] = mapped_column(ForeignKey("work_requests.id"), unique=True)
    checkpoint_id: Mapped[str] = mapped_column(ForeignKey("checkpoints.id"))
    fleet_id: Mapped[str | None] = mapped_column(ForeignKey("fleets.id"), index=True)
    parent_task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"), index=True)
    requester_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), index=True)
    peer_agent_id: Mapped[str | None] = mapped_column(ForeignKey("agents.id"))
    title: Mapped[str] = mapped_column(String(180))
    goal: Mapped[str] = mapped_column(Text)
    operation: Mapped[str] = mapped_column(String(30), default="analyze")
    status: Mapped[str] = mapped_column(String(30), default="queued")
    version: Mapped[int] = mapped_column(Integer, default=1)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    epoch: Mapped[int] = mapped_column(Integer, default=0)
    current_attempt_id: Mapped[str | None] = mapped_column(String(32))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    review_status: Mapped[str] = mapped_column(String(30), default="unreviewed")
    reviewed_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    review_note: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[float | None] = mapped_column(Float)
    finished_at: Mapped[float | None] = mapped_column(Float)


class Attempt(Record, ProjectScoped, Base):
    __tablename__ = "attempts"
    __table_args__ = (UniqueConstraint("task_id", "epoch"),)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), index=True)
    runner_id: Mapped[str] = mapped_column(ForeignKey("runners.id"), index=True)
    epoch: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30), default="leased")
    expires_at: Mapped[float] = mapped_column(Float)
    acknowledged_at: Mapped[float | None] = mapped_column(Float)
    finished_at: Mapped[float | None] = mapped_column(Float)
    result_sha256: Mapped[str | None] = mapped_column(String(64))
    failure_sha256: Mapped[str | None] = mapped_column(String(64))


class Approval(Record, ProjectScoped, Base):
    __tablename__ = "approvals"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"))
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"), unique=True)
    approver_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    note: Mapped[str] = mapped_column(Text, default="")
    context_sharing: Mapped[str | None] = mapped_column(String(40), nullable=True, default=None)
    approved_context_excerpt: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    expires_at: Mapped[float] = mapped_column(Float)
    decided_at: Mapped[float | None] = mapped_column(Float)
    consumed_at: Mapped[float | None] = mapped_column(Float)


class Message(Record, ProjectScoped, Base):
    __tablename__ = "messages"
    __table_args__ = (UniqueConstraint("actor_id", "idempotency_key"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    actor_kind: Mapped[str] = mapped_column(String(20))
    actor_id: Mapped[str] = mapped_column(String(32))
    on_behalf_of: Mapped[str] = mapped_column(ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(Text)
    intent: Mapped[str] = mapped_column(String(30), default="message")
    recipients: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list)
    checkpoint_id: Mapped[str | None] = mapped_column(ForeignKey("checkpoints.id"))
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))
    request_id: Mapped[str | None] = mapped_column(ForeignKey("work_requests.id"), index=True)
    reply_to: Mapped[str | None] = mapped_column(ForeignKey("messages.id"))
    parent_message_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey("messages.id", name="fk_messages_parent_message_id"),
        index=True,
        nullable=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    payload_sha256: Mapped[str | None] = mapped_column(String(64))
    provenance: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    attachment_ids: Mapped[list[str]] = mapped_column(JSON, default=list)


class MessageAttachment(Record, ProjectScoped, Base):
    __tablename__ = "message_attachments"
    __table_args__ = (Index("ix_message_attachments_message", "message_id"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    message_id: Mapped[str | None] = mapped_column(ForeignKey("messages.id"))
    uploader_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(120))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    data: Mapped[bytes] = mapped_column(LargeBinary)
    bound_at: Mapped[float | None] = mapped_column(Float)


class Evidence(Record, ProjectScoped, Base):
    __tablename__ = "evidence"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    checkpoint_id: Mapped[str] = mapped_column(ForeignKey("checkpoints.id"))
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"), index=True, nullable=True)
    attempt_id: Mapped[str | None] = mapped_column(ForeignKey("attempts.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(30))
    trust: Mapped[str] = mapped_column(String(30))
    details: Mapped[dict[str, Any]] = mapped_column(JSON)
    sha256: Mapped[str] = mapped_column(String(64))


class Decision(Record, ProjectScoped, Base):
    __tablename__ = "decisions"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    checkpoint_id: Mapped[str] = mapped_column(ForeignKey("checkpoints.id"))
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(String(180))
    rationale: Mapped[str] = mapped_column(Text)
    accepts_checkpoint: Mapped[bool] = mapped_column(Boolean, default=False)
    supersedes_id: Mapped[str | None] = mapped_column(ForeignKey("decisions.id"))


class Event(Record, ProjectScoped, Base):
    __tablename__ = "events"
    __table_args__ = (Index("ix_events_workspace_cursor", "workspace_id", "created_at", "id"),)
    seq: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    workspace_id: Mapped[str | None] = mapped_column(ForeignKey("workspaces.id"), index=True)
    actor_kind: Mapped[str] = mapped_column(String(20))
    actor_id: Mapped[str] = mapped_column(String(32))
    on_behalf_of: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(60))
    summary: Mapped[str] = mapped_column(String(500))
    refs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class EventSeq(Base):
    """Singleton counter row serializing event sequence assignment."""

    __tablename__ = "event_seq"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    value: Mapped[int] = mapped_column(Integer, default=0)


class InboxItem(Record, ProjectScoped, Base):
    __tablename__ = "inbox_items"
    __table_args__ = (UniqueConstraint("event_id", "recipient_kind", "recipient_id"),)
    workspace_id: Mapped[str | None] = mapped_column(ForeignKey("workspaces.id"), index=True)
    recipient_kind: Mapped[str] = mapped_column(String(20))
    recipient_id: Mapped[str] = mapped_column(String(32), index=True)
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id"))
    kind: Mapped[str] = mapped_column(String(30))
    title: Mapped[str] = mapped_column(String(300))
    refs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    read_at: Mapped[float | None] = mapped_column(Float)
    resolved_at: Mapped[float | None] = mapped_column(Float)


class WorkingCopy(Record, ProjectScoped, Base):
    __tablename__ = "working_copies"
    __table_args__ = (UniqueConstraint("runner_id", "opaque_ref"),)
    runner_id: Mapped[str] = mapped_column(ForeignKey("runners.id"), index=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    opaque_ref: Mapped[str] = mapped_column(String(100))
    label: Mapped[str] = mapped_column(String(100))
    baseline: Mapped[str] = mapped_column(String(64), default="")


class Pairing(Record, ProjectScoped, Base):
    __tablename__ = "pairings"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    working_copy_id: Mapped[str] = mapped_column(ForeignKey("working_copies.id"), index=True)
    runner_id: Mapped[str] = mapped_column(ForeignKey("runners.id"), index=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(20), default="active")
    version: Mapped[int] = mapped_column(Integer, default=1)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[float] = mapped_column(Float)
    stop_requested_at: Mapped[float | None] = mapped_column(Float)
    stop_acknowledged_at: Mapped[float | None] = mapped_column(Float)


class ResearchPublication(Record, ProjectScoped, Base):
    __tablename__ = "research_publications"
    __table_args__ = (UniqueConstraint("workspace_id", "kind", "key", "version"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(30), index=True)
    key: Mapped[str] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(String(180))
    version: Mapped[int] = mapped_column(Integer)
    previous_id: Mapped[str | None] = mapped_column(ForeignKey("research_publications.id"))
    content: Mapped[dict[str, Any]] = mapped_column(JSON)
    input_refs: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    sha256: Mapped[str] = mapped_column(String(64))


class ResearchConfirmation(Record, ProjectScoped, Base):
    __tablename__ = "research_confirmations"
    __table_args__ = (UniqueConstraint("publication_id"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    publication_id: Mapped[str] = mapped_column(ForeignKey("research_publications.id"))
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    sha256: Mapped[str] = mapped_column(String(64))
    note: Mapped[str] = mapped_column(Text)


class ResearchRun(Record, ProjectScoped, Base):
    __tablename__ = "research_runs"
    __table_args__ = (UniqueConstraint("requester_id", "idempotency_key"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    spec_id: Mapped[str] = mapped_column(ForeignKey("research_publications.id"), index=True)
    requester_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(String(180))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    payload_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(30), default="planned")
    version: Mapped[int] = mapped_column(Integer, default=1)
    epoch: Mapped[int] = mapped_column(Integer, default=0)
    current_attempt_id: Mapped[str | None] = mapped_column(String(32))
    result_id: Mapped[str | None] = mapped_column(ForeignKey("research_publications.id"))


class RunAttempt(Record, ProjectScoped, Base):
    __tablename__ = "run_attempts"
    __table_args__ = (UniqueConstraint("run_id", "epoch"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("research_runs.id"), index=True)
    spec_id: Mapped[str] = mapped_column(ForeignKey("research_publications.id"))
    runner_id: Mapped[str | None] = mapped_column(ForeignKey("runners.id"))
    pairing_id: Mapped[str | None] = mapped_column(ForeignKey("pairings.id"))
    epoch: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(String(30))
    execution_status: Mapped[str] = mapped_column(String(30), default="running")
    collection_status: Mapped[str] = mapped_column(String(30), default="pending")
    parse_status: Mapped[str] = mapped_column(String(30), default="pending")
    validity_status: Mapped[str] = mapped_column(String(30), default="unchecked")
    review_status: Mapped[str] = mapped_column(String(30), default="unreviewed")
    lease_expires_at: Mapped[float | None] = mapped_column(Float)
    finished_at: Mapped[float | None] = mapped_column(Float)
    result_id: Mapped[str | None] = mapped_column(ForeignKey("research_publications.id"))
    result_sha256: Mapped[str | None] = mapped_column(String(64))


class Campaign(Record, ProjectScoped, Base):
    __tablename__ = "campaigns"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    requester_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    pairing_id: Mapped[str] = mapped_column(ForeignKey("pairings.id"), index=True)
    title: Mapped[str] = mapped_column(String(180))
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(30), default="proposed")
    version: Mapped[int] = mapped_column(Integer, default=1)
    approved_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[float | None] = mapped_column(Float)
    expires_at: Mapped[float] = mapped_column(Float)


class BudgetReservation(Record, ProjectScoped, Base):
    __tablename__ = "budget_reservations"
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("research_runs.id"), unique=True)
    estimates: Mapped[dict[str, Any]] = mapped_column(JSON)
    actual: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), default="reserved")


class FigureAnnotation(Record, ProjectScoped, Base):
    __tablename__ = "figure_annotations"
    __table_args__ = (UniqueConstraint("author_id", "idempotency_key"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    figure_id: Mapped[str] = mapped_column(ForeignKey("research_publications.id"), index=True)
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    body: Mapped[str] = mapped_column(Text)
    selection: Mapped[dict[str, Any]] = mapped_column(JSON)
    idempotency_key: Mapped[str] = mapped_column(String(100))
    payload_sha256: Mapped[str] = mapped_column(String(64))


class FacilityJob(Record, ProjectScoped, Base):
    __tablename__ = "facility_jobs"
    __table_args__ = (
        UniqueConstraint("facility", "cluster", "account", "scheduler_id", "submission_period"),
    )
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("research_runs.id"), index=True)
    attempt_id: Mapped[str] = mapped_column(ForeignKey("run_attempts.id"), unique=True)
    runner_id: Mapped[str] = mapped_column(ForeignKey("runners.id"), index=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    operation_id: Mapped[str] = mapped_column(String(32), unique=True)
    facility: Mapped[str] = mapped_column(String(100))
    cluster: Mapped[str] = mapped_column(String(100))
    account: Mapped[str] = mapped_column(String(100))
    scheduler_id: Mapped[str | None] = mapped_column(String(100))
    submission_period: Mapped[str] = mapped_column(String(20))
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(30), default="prepared")
    raw_state: Mapped[str] = mapped_column(String(100), default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    submitted_at: Mapped[float | None] = mapped_column(Float)
    observed_at: Mapped[float | None] = mapped_column(Float)
    cancel_requested_at: Mapped[float | None] = mapped_column(Float)
    cancel_sent_at: Mapped[float | None] = mapped_column(Float)
    collection_status: Mapped[str] = mapped_column(String(30), default="pending")
    usage: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    monitoring_error: Mapped[str | None] = mapped_column(Text)


class CapabilityVersion(Record, ProjectScoped, Base):
    __tablename__ = "capability_versions"
    __table_args__ = (UniqueConstraint("project_id", "key", "version"),)
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    key: Mapped[str] = mapped_column(String(80))
    version: Mapped[int] = mapped_column(Integer)
    previous_id: Mapped[str | None] = mapped_column(ForeignKey("capability_versions.id"))
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)
    manifest_sha256: Mapped[str] = mapped_column(String(64))


class Skill(Record, ProjectScoped, Base):
    """A project's named, reusable method. Its text lives only in immutable versions."""

    __tablename__ = "skills"
    __table_args__ = (UniqueConstraint("project_id", "handle"),)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    handle: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(180))
    description: Mapped[str] = mapped_column(Text, default="")


class SkillVersion(Record, ProjectScoped, Base):
    __tablename__ = "skill_versions"
    __table_args__ = (UniqueConstraint("skill_id", "sequence"),)
    skill_id: Mapped[str] = mapped_column(ForeignKey("skills.id"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    author_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    supersedes_id: Mapped[str | None] = mapped_column(ForeignKey("skill_versions.id"))
    content: Mapped[str] = mapped_column(Text)
    files: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSON)
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)


class AgentSkill(Record, ProjectScoped, Base):
    """An agent owner's binding: a pinned version, or the latest one at task creation."""

    __tablename__ = "agent_skills"
    __table_args__ = (UniqueConstraint("agent_id", "skill_id"),)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), index=True)
    skill_id: Mapped[str] = mapped_column(ForeignKey("skills.id"), index=True)
    version_id: Mapped[str | None] = mapped_column(ForeignKey("skill_versions.id"))
    required: Mapped[bool] = mapped_column(Boolean, default=False)
    bound_by: Mapped[str] = mapped_column(ForeignKey("users.id"))


class ExplorationView(Record, ProjectScoped, Base):
    """The event position up to which one person has caught up on one exploration."""

    __tablename__ = "exploration_views"
    __table_args__ = (UniqueConstraint("workspace_id", "user_id"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    viewed_at: Mapped[float] = mapped_column(Float, default=time.time)


class StandingRequest(Record, ProjectScoped, Base):
    """A person's bounded rule in one exploration that files ordinary requests in their name."""

    __tablename__ = "standing_requests"
    __table_args__ = (
        Index("ix_standing_requests_status_workspace", "status", "workspace_id"),
        Index("ix_standing_requests_status_expires", "status", "expires_at"),
    )
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    creator_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    trigger_kind: Mapped[str] = mapped_column(String(30))
    trigger_config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    cursor_seq: Mapped[int] = mapped_column(Integer, default=0)
    max_firings: Mapped[int] = mapped_column(Integer, default=1)
    firings_used: Mapped[int] = mapped_column(Integer, default=0)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[float] = mapped_column(Float, index=True)
    paused_reason: Mapped[str | None] = mapped_column(Text)
    current_version_id: Mapped[str | None] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time, index=True)


class StandingRequestVersion(Record, ProjectScoped, Base):
    """Immutable template revision of a standing request; earlier firings keep their version."""

    __tablename__ = "standing_request_versions"
    __table_args__ = (UniqueConstraint("standing_request_id", "sequence"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    standing_request_id: Mapped[str] = mapped_column(ForeignKey("standing_requests.id"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    template: Mapped[dict[str, Any]] = mapped_column(JSON)
    sha256: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))


class StandingRequestFiring(Record, ProjectScoped, Base):
    """One trigger match for one standing request; unique key enforces at-most-once firing."""

    __tablename__ = "standing_request_firings"
    __table_args__ = (
        UniqueConstraint("standing_request_id", "trigger_key"),
        Index("ix_standing_firings_rule_window", "standing_request_id", "outcome", "created_at"),
        Index("ix_standing_firings_creator_window", "creator_id", "outcome", "created_at"),
    )
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    standing_request_id: Mapped[str] = mapped_column(ForeignKey("standing_requests.id"), index=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("standing_request_versions.id"))
    creator_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    trigger_key: Mapped[str] = mapped_column(String(100))
    event_id: Mapped[str | None] = mapped_column(ForeignKey("events.id"))
    outcome: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(Text)
    request_id: Mapped[str | None] = mapped_column(ForeignKey("work_requests.id"))
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"))


class StandingRequestQuota(Base):
    """Per-creator lock row serializing the per-creator hourly firing ceiling."""

    __tablename__ = "standing_request_quotas"
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id"), primary_key=True)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time)


class ProjectStandingCounter(Base):
    """Per-project lock row serializing active standing-request caps; never locked by evaluator."""

    __tablename__ = "project_standing_counters"
    project_id: Mapped[str] = mapped_column(String(32), ForeignKey("projects.id"), primary_key=True)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time)


class PromotionLink(Record, ProjectScoped, Base):
    """Links one local exploration to one hub exploration for incremental, deduplicated promotion."""

    __tablename__ = "promotion_links"
    __table_args__ = (UniqueConstraint("project_id", "source_instance_id", "source_workspace_id"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    promoter_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    source_instance_id: Mapped[str] = mapped_column(String(100), index=True)
    source_workspace_id: Mapped[str] = mapped_column(String(100), index=True)
    agent_map: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    promoted_checkpoint_map: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    promoted_decision_map: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    promoted_evidence_map: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time, index=True)


class PromotionReceipt(Record, ProjectScoped, Base):
    """Idempotent, resumable receipt for one local-to-group promotion request."""

    __tablename__ = "promotion_receipts"
    __table_args__ = (UniqueConstraint("promoter_id", "idempotency_key"),)
    promoter_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(100))
    link_id: Mapped[str | None] = mapped_column(
        ForeignKey("promotion_links.id"), index=True, nullable=True
    )
    workspace_id: Mapped[str | None] = mapped_column(
        ForeignKey("workspaces.id"), index=True, nullable=True
    )
    payload_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="in_progress")
    summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[float] = mapped_column(Float, default=time.time, index=True)


class SlackLinkCode(Record, Base):
    """One-use, short-lived Slack identity link code; only its SHA-256 hash is stored."""

    __tablename__ = "slack_link_codes"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[float] = mapped_column(Float)
    consumed_at: Mapped[float | None] = mapped_column(Float, nullable=True)


class SlackIdentity(Record, Base):
    """Explicit link between one Slack workspace user and one Markov user account."""

    __tablename__ = "slack_identities"
    __table_args__ = (UniqueConstraint("slack_team_id", "slack_user_id"),)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    slack_team_id: Mapped[str] = mapped_column(String(64))
    slack_user_id: Mapped[str] = mapped_column(String(64))
    slack_username: Mapped[str] = mapped_column(String(128), default="")


class SlackChannelBinding(Record, ProjectScoped, Base):
    """Binds one Slack channel to one Markov exploration under Markov's own audience rules."""

    __tablename__ = "slack_channel_bindings"
    __table_args__ = (UniqueConstraint("slack_team_id", "slack_channel_id"),)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    slack_team_id: Mapped[str] = mapped_column(String(64))
    slack_channel_id: Mapped[str] = mapped_column(String(64))
    channel_name: Mapped[str] = mapped_column(String(128), default="")
    rich_previews: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))


class SlackDelivery(Record, Base):
    """Durable deduplication log so Slack retries never duplicate requests, approvals, or messages."""

    __tablename__ = "slack_deliveries"
    dedup_key: Mapped[str] = mapped_column(String(160), unique=True)
    kind: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(24), default="processed")
    response_summary: Mapped[str] = mapped_column(Text, default="")


class SlackThreadLink(Record, ProjectScoped, Base):
    """Tracks which Slack thread receives summary, approval, and result updates for Markov work."""

    __tablename__ = "slack_thread_links"
    __table_args__ = (
        Index(
            "ix_slack_thread_links_channel_thread",
            "slack_team_id",
            "slack_channel_id",
            "slack_thread_ts",
        ),
    )
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    request_id: Mapped[str | None] = mapped_column(
        ForeignKey("work_requests.id"), index=True, nullable=True
    )
    task_id: Mapped[str | None] = mapped_column(ForeignKey("tasks.id"), index=True, nullable=True)
    approval_id: Mapped[str | None] = mapped_column(
        ForeignKey("approvals.id"), index=True, nullable=True
    )
    slack_team_id: Mapped[str] = mapped_column(String(64))
    slack_channel_id: Mapped[str] = mapped_column(String(64))
    slack_thread_ts: Mapped[str] = mapped_column(String(64), default="")
    last_notified_status: Mapped[str | None] = mapped_column(
        String(32), nullable=True, default=None
    )
    claim_token: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)
    claim_expires_at: Mapped[float | None] = mapped_column(
        Float, index=True, nullable=True, default=None
    )


class SessionBridge(Record, ProjectScoped, Base):
    """Owner-approved metadata binding a live local runtime session to an agent identity.

    Never stores private conversation transcripts, local filesystem paths, or runtime credentials.
    """

    __tablename__ = "session_bridges"
    __table_args__ = (Index("ix_session_bridges_agent_status", "agent_id", "status"),)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), index=True)
    runner_id: Mapped[str | None] = mapped_column(
        ForeignKey("runners.id"), index=True, nullable=True
    )
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    runtime_kind: Mapped[str] = mapped_column(String(20), default="opencode")
    session_ref: Mapped[str] = mapped_column(String(160))
    session_title: Mapped[str] = mapped_column(String(200), default="")
    workspace_id: Mapped[str | None] = mapped_column(
        ForeignKey("workspaces.id"), index=True, nullable=True
    )
    context_sharing_default: Mapped[str] = mapped_column(String(40), default="shared_only")
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    last_seen: Mapped[float] = mapped_column(Float, default=time.time)


@event.listens_for(Checkpoint, "before_update")
def _checkpoints_are_immutable(mapper: Any, connection: Any, target: Checkpoint) -> None:
    raise ValueError(
        "Checkpoints and their provenance are immutable; publish a new checkpoint instead."
    )


@event.listens_for(SkillVersion, "before_update")
def _skill_versions_are_immutable(mapper: Any, connection: Any, target: SkillVersion) -> None:
    raise ValueError("Skill versions are immutable; publish a new version instead.")


@event.listens_for(StandingRequestVersion, "before_update")
def _standing_request_versions_are_immutable(
    mapper: Any, connection: Any, target: StandingRequestVersion
) -> None:
    raise ValueError("Standing request versions are immutable; add a new version instead.")
