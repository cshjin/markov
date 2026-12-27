import re
import time
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from markov.attachments import staged_attachments
from markov.boundaries import (
    boundaries_dict,
    boundary_operation_for_request,
    check_operation_allowed,
    check_secondary_seat_eligibility,
    check_section_edit_allowed,
    check_standing_requests_allowed,
)
from markov.comments import resolve_source_comment, source_comment_snapshot
from markov.config import Settings
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import (
    Agent,
    Checkpoint,
    Decision,
    Fleet,
    InboxItem,
    Message,
    MessageAttachment,
    ProjectMember,
    Runner,
    Task,
    User,
    WorkRequest,
    Workspace,
)
from markov.policy import recipient_access, require_comment_mutation_client, workspace_access
from markov.schemas import MessageCreate, RequestCreate, SectionTarget
from markov.security import canonical_hash
from markov.tasks import make_task, request_origin_message_id, scope_fields

MENTION = re.compile(r"(?<![\w@])@([a-z][a-z0-9_-]{1,31})\b")


def principals(db: Session, workspace: Workspace) -> list[dict[str, Any]]:
    people = list(
        db.scalars(
            select(User)
            .join(ProjectMember, ProjectMember.user_id == User.id)
            .where(
                ProjectMember.project_id == workspace.project_id,
                ProjectMember.active.is_(True),
                User.active.is_(True),
            )
        )
    )
    result: list[dict[str, Any]] = []
    for user in people:
        try:
            workspace_access(db, user.id, workspace.id)
        except Problem:
            continue
        result.append({"id": user.id, "kind": "human", "name": user.name, "handle": user.handle})
        for agent in db.scalars(
            select(Agent).where(Agent.project_id == workspace.project_id, Agent.owner_id == user.id)
        ):
            result.append(
                {
                    "id": agent.id,
                    "kind": "agent",
                    "name": agent.name,
                    "handle": agent.handle,
                    "owner_id": user.id,
                    "paused": agent.paused,
                    "tagline": agent.tagline,
                    "capabilities": agent.capabilities,
                    "policy": agent.policy,
                    "model_profile": agent.model_profile,
                    "boundaries": boundaries_dict(agent),
                }
            )
    return result


def check_checkpoint(db: Session, workspace: Workspace, checkpoint_id: str | None) -> None:
    if checkpoint_id:
        cp = db.get(Checkpoint, checkpoint_id)
        if not cp or cp.workspace_id != workspace.id:
            raise not_found()


def resolve_parent_message(
    db: Session, workspace: Workspace, parent_message_id: str | None
) -> str | None:
    """Verify parent_message_id exists in the exact same (tenant, project, workspace)
    and has an acyclic ancestor chain in one SQL recursive CTE (SQLite + PostgreSQL).
    """
    if not parent_message_id:
        return None
    base = (
        select(Message.id, Message.parent_message_id)
        .where(
            Message.id == parent_message_id,
            Message.workspace_id == workspace.id,
            Message.project_id == workspace.project_id,
            Message.tenant_id == workspace.tenant_id,
        )
        .cte(name="message_ancestors", recursive=True)
    )
    parent_msg = Message.__table__.alias("parent_msg")
    recursive = (
        select(parent_msg.c.id, parent_msg.c.parent_message_id)
        .join(base, parent_msg.c.id == base.c.parent_message_id)
        .where(
            parent_msg.c.workspace_id == workspace.id,
            parent_msg.c.project_id == workspace.project_id,
            parent_msg.c.tenant_id == workspace.tenant_id,
        )
    )
    ancestors = base.union(recursive)
    rows = db.execute(select(ancestors.c.id, ancestors.c.parent_message_id)).all()
    if not rows:
        raise not_found()
    parent_by_id: dict[str, str | None] = {
        str(row_id): (str(row_parent) if row_parent is not None else None)
        for row_id, row_parent in rows
    }
    seen: set[str] = set()
    cursor: str | None = parent_message_id
    while cursor is not None and cursor in parent_by_id:
        if cursor in seen:
            raise conflict("This discussion branch contains a cycle and cannot accept replies.")
        seen.add(cursor)
        cursor = parent_by_id[cursor]
    return parent_message_id


def send_message(
    db: Session,
    user_id: str,
    workspace_id: str,
    data: MessageCreate,
    idempotency_key: str,
    client_source: str = "web",
    settings: Settings | None = None,
) -> Message:
    workspace = workspace_access(db, user_id, workspace_id)
    payload = data.model_dump()
    if payload.get("parent_message_id") is None:
        # Preserve retry hashes for messages created before parent_message_id existed.
        payload.pop("parent_message_id", None)
    digest = canonical_hash({"workspace_id": workspace_id, **payload})
    previous = db.scalar(
        select(Message).where(
            Message.actor_id == user_id, Message.idempotency_key == idempotency_key
        )
    )
    if previous:
        if previous.payload_sha256 != digest:
            raise conflict("An idempotency key cannot be reused for a different message.")
        return previous
    check_checkpoint(db, workspace, data.checkpoint_id)
    if data.reply_to and data.parent_message_id and data.reply_to != data.parent_message_id:
        raise Problem(
            422,
            "INVALID_REQUEST",
            "reply_to and parent_message_id must match when both are provided.",
        )
    parent_id = resolve_parent_message(db, workspace, data.parent_message_id or data.reply_to)
    if data.attachment_ids and settings is None:
        raise Problem(500, "CONFIGURATION_ERROR", "Attachment settings are unavailable.")
    attachments: list[MessageAttachment] = []
    if data.attachment_ids:
        assert settings is not None
        attachments = staged_attachments(
            db,
            workspace_id=workspace.id,
            uploader_id=user_id,
            attachment_ids=data.attachment_ids,
            settings=settings,
        )
    recipients = {(recipient.kind, recipient.id) for recipient in data.recipients}
    handles = {p["handle"]: p for p in principals(db, workspace)}
    for handle in MENTION.findall(data.body):
        principal = handles.get(handle)
        if not principal:
            raise Problem(
                422,
                "UNKNOWN_MENTION",
                f"@{handle} is not available in this exploration's audience.",
            )
        recipients.add((principal["kind"], principal["id"]))
    for kind, recipient_id in recipients:
        recipient_access(db, workspace, kind, recipient_id)
    message = persist(
        db,
        Message(
            **scope_fields(workspace),
            actor_kind="human",
            actor_id=user_id,
            on_behalf_of=user_id,
            body=data.body,
            recipients=[
                {"kind": kind, "id": recipient_id} for kind, recipient_id in sorted(recipients)
            ],
            checkpoint_id=data.checkpoint_id,
            reply_to=data.reply_to,
            parent_message_id=parent_id,
            idempotency_key=idempotency_key,
            payload_sha256=digest,
            provenance={"client": client_source},
            attachment_ids=[attachment.id for attachment in attachments],
        ),
    )
    for attachment in attachments:
        attachment.message_id = message.id
        attachment.bound_at = time.time()
    workspace.updated_at = time.time()
    msg_refs: dict[str, Any] = {"message_id": message.id, "checkpoint_id": data.checkpoint_id}
    if message.parent_message_id:
        msg_refs["parent_message_id"] = message.parent_message_id
    emit(
        db,
        workspace,
        "message.created",
        "New message in " + workspace.title,
        user_id,
        refs=msg_refs,
        notify=list(recipients),
        inbox_kind="mention",
    )
    return message


def submit_request(
    db: Session,
    user_id: str,
    workspace_id: str,
    data: RequestCreate,
    idempotency_key: str,
    settings: Settings,
    client_source: str = "web",
    *,
    standing_request_id: str | None = None,
    standing_request_version_id: str | None = None,
    standing_request_sequence: int | None = None,
    fleet: Fleet | None = None,
    notify_request: bool = True,
    payload_digest_override: str | None = None,
    inherited_continuation: bool = False,
) -> WorkRequest:
    workspace = workspace_access(db, user_id, workspace_id)
    if data.source_comment_id:
        require_comment_mutation_client(client_source)
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before requesting new work.")
    if payload_digest_override is not None:
        digest = payload_digest_override
    else:
        payload = data.model_dump()
        if not data.acceptance_criteria:
            # Preserve retry hashes for requests created before criteria were introduced.
            payload.pop("acceptance_criteria")
        if not payload.get("roundtable_agent_ids"):
            # Preserve retry hashes for requests created before roundtables existed.
            payload.pop("roundtable_agent_ids", None)
        if not data.gap_finder_agent_id:
            payload.pop("gap_finder_agent_id")
        # Optional v0.2 references must not change retry identity for existing work.
        if not data.research_publication_ids:
            payload.pop("research_publication_ids")
        if not data.source_annotation_id:
            payload.pop("source_annotation_id")
        if not data.source_comment_id:
            payload.pop("source_comment_id", None)
        if not data.section_target:
            payload.pop("section_target", None)
        if not data.parent_message_id:
            payload.pop("parent_message_id", None)
        if not data.skill_ids:
            payload.pop("skill_ids")
        if not data.acp_profile:
            payload.pop("acp_profile", None)
        digest = canonical_hash({"workspace_id": workspace_id, **payload})
    previous = db.scalar(
        select(WorkRequest)
        .where(WorkRequest.requester_id == user_id, WorkRequest.idempotency_key == idempotency_key)
        .execution_options(populate_existing=True)
    )
    if previous:
        if previous.payload_sha256 != digest:
            raise conflict("An idempotency key cannot be reused for different work.")
        return previous
    check_checkpoint(db, workspace, data.checkpoint_id)
    recipient_access(db, workspace, data.target_kind, data.target_id)
    source_comment = None
    source_artifact = None
    resolved_source_task_id = data.source_task_id
    if data.source_comment_id:
        source_comment, source_artifact, _, resolved_source_task_id = resolve_source_comment(
            db,
            user_id,
            workspace,
            data.source_comment_id,
            requested_checkpoint_id=data.checkpoint_id,
            requested_source_task_id=data.source_task_id,
            target_kind=data.target_kind,
            inherited_continuation=inherited_continuation,
        )
    roundtable = data.roundtable_agent_ids
    if len({item.lower() for item in roundtable}) != len(roundtable):
        raise Problem(422, "INVALID_REQUEST", "Roundtable peers must be distinct agents.")
    if roundtable and (
        data.target_kind != "agent"
        or data.kind != "analysis"
        or data.peer_agent_id
        or data.runner_id
        or data.recipe_id
        or data.acp_profile
    ):
        raise Problem(
            422,
            "INVALID_REQUEST",
            "A roundtable is up to three hosted peer agents answering one analysis request, alongside the lead agent.",
        )
    if data.gap_finder_agent_id and (data.target_kind != "agent" or data.kind != "analysis"):
        raise Problem(
            422, "INVALID_REQUEST", "A gap-finder reviews an agent's analysis, not other work."
        )
    if data.section_target and (data.target_kind != "agent" or data.kind != "analysis"):
        raise Problem(
            422,
            "INVALID_REQUEST",
            "A section target is only supported for agent analysis requests.",
        )
    if data.target_kind == "human" and (
        data.kind in {"analysis", "experiment"}
        or data.peer_agent_id
        or data.skill_ids
        or roundtable
        or data.recipe_id
        or data.runner_id
        or data.acp_profile
        or data.source_task_id
        or data.acceptance_criteria
        or data.research_publication_ids
        or data.source_annotation_id
        or data.section_target
    ):
        raise Problem(
            422,
            "INVALID_REQUEST",
            "Address clarification, review, or decision requests to a person.",
        )
    if data.target_kind == "agent" and data.kind not in {"analysis", "experiment"}:
        raise Problem(
            422,
            "INVALID_REQUEST",
            "Address human judgments to a person; agent requests are analysis or experiments.",
        )
    # Lock every involved agent in deterministic ID order BEFORE locking the workspace
    # or inserting WorkRequest (whose FK takes KEY SHARE on workspaces). This matches
    # standing-request, fleet, and recipe-claim lock order: Fleet -> Agents -> Workspace.
    agent_ids = sorted(
        {
            agent_id
            for agent_id in (
                data.target_id if data.target_kind == "agent" else None,
                data.peer_agent_id,
                data.gap_finder_agent_id,
                *data.roundtable_agent_ids,
            )
            if agent_id
        }
    )
    if agent_ids:
        list(
            db.scalars(
                select(Agent)
                .where(
                    Agent.id.in_(agent_ids),
                    Agent.project_id == workspace.project_id,
                    Agent.tenant_id == workspace.tenant_id,
                )
                .order_by(Agent.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    # Lock and refresh the workspace AFTER agents, then re-verify current audience,
    # archive status, checkpoint, and recipients so concurrent changes cannot slip through.
    locked_workspace = db.scalar(
        select(Workspace)
        .where(Workspace.id == workspace_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not locked_workspace:
        raise not_found()
    workspace = workspace_access(db, user_id, locked_workspace.id)
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before requesting new work.")
    check_checkpoint(db, workspace, data.checkpoint_id)
    parent_message_id = resolve_parent_message(db, workspace, data.parent_message_id)
    recipient_access(db, workspace, data.target_kind, data.target_id)
    for seat_id in agent_ids:
        if seat_id != data.target_id:
            recipient_access(db, workspace, "agent", seat_id)
    if data.target_kind == "agent":
        target_agent = db.get(Agent, data.target_id)
        if target_agent is not None:
            check_operation_allowed(
                target_agent, boundary_operation_for_request(target_agent.execution_mode, data.kind)
            )
            if data.section_target:
                check_section_edit_allowed(target_agent)
            if standing_request_id:
                check_standing_requests_allowed(target_agent)
        for role, sec_id in (
            ("challenger", data.peer_agent_id),
            ("gap_finder", data.gap_finder_agent_id),
            *(("roundtable", member_id) for member_id in data.roundtable_agent_ids),
        ):
            if sec_id:
                seat_agent = db.get(Agent, sec_id)
                if seat_agent is not None:
                    check_secondary_seat_eligibility(db, seat_agent, role)
                    if standing_request_id:
                        check_standing_requests_allowed(seat_agent)
    if data.source_comment_id:
        source_comment, source_artifact, _, resolved_source_task_id = resolve_source_comment(
            db,
            user_id,
            workspace,
            data.source_comment_id,
            requested_checkpoint_id=data.checkpoint_id,
            requested_source_task_id=data.source_task_id,
            target_kind=data.target_kind,
            inherited_continuation=inherited_continuation,
        )
    try:
        with db.begin_nested():
            request = persist(
                db,
                WorkRequest(
                    **scope_fields(workspace),
                    checkpoint_id=data.checkpoint_id,
                    requester_id=user_id,
                    actor_id=user_id,
                    target_kind=data.target_kind,
                    target_id=data.target_id,
                    kind=data.kind,
                    title=data.title,
                    body=data.body,
                    fleet_id=fleet.id if fleet else None,
                    standing_request_id=standing_request_id,
                    standing_request_version_id=standing_request_version_id,
                    source_comment_id=source_comment.id if source_comment else None,
                    idempotency_key=idempotency_key,
                    payload_sha256=digest,
                ),
            )
    except IntegrityError:
        existing = db.scalar(
            select(WorkRequest)
            .where(
                WorkRequest.requester_id == user_id,
                WorkRequest.idempotency_key == idempotency_key,
            )
            .execution_options(populate_existing=True)
        )
        if existing is None:
            raise
        if existing.payload_sha256 != digest:
            raise conflict("An idempotency key cannot be reused for different work.") from None
        return existing
    if data.target_kind == "agent":
        task_data = (
            data.model_copy(update={"source_task_id": resolved_source_task_id})
            if resolved_source_task_id != data.source_task_id
            else data
        )
        make_task(
            db,
            workspace,
            request,
            task_data,
            settings,
            fleet=fleet,
            inherited_continuation=inherited_continuation,
        )
    provenance: dict[str, Any] = {"client": client_source}
    if fleet:
        provenance["fleet_id"] = fleet.id
    if standing_request_id:
        provenance["standing_request"] = {
            "id": standing_request_id,
            "version_id": standing_request_version_id,
            "sequence": standing_request_sequence,
        }
    if source_comment and source_artifact:
        provenance["source_comment"] = source_comment_snapshot(source_comment, source_artifact)
    message = persist(
        db,
        Message(
            **scope_fields(workspace),
            actor_kind="human",
            actor_id=user_id,
            on_behalf_of=user_id,
            body=data.body,
            intent="delegation"
            if fleet
            else ("question" if data.kind == "analysis" else data.kind),
            recipients=[{"kind": data.target_kind, "id": data.target_id}],
            checkpoint_id=data.checkpoint_id,
            request_id=request.id,
            task_id=request.task_id,
            parent_message_id=parent_message_id,
            provenance=provenance,
        ),
    )
    workspace.updated_at = time.time()
    refs: dict[str, Any] = {
        "request_id": request.id,
        "task_id": request.task_id,
        "message_id": message.id,
        "checkpoint_id": data.checkpoint_id,
    }
    if message.parent_message_id:
        refs["parent_message_id"] = message.parent_message_id
    if fleet:
        refs["fleet_id"] = fleet.id
    if standing_request_id:
        refs["standing_request_id"] = standing_request_id
        refs["standing_request_version_id"] = standing_request_version_id
    if source_comment:
        refs["source_comment_id"] = source_comment.id
        refs["artifact_id"] = source_comment.artifact_id
    emit(
        db,
        workspace,
        "fleet.delegation.created" if fleet else "request.created",
        data.title,
        user_id,
        refs=refs,
        notify=[(data.target_kind, data.target_id)] if notify_request else [],
        inbox_kind="agent_task" if data.target_kind == "agent" else "human_request",
    )
    return request


def _resolve_acp_continuation(
    db: Session, agent: Agent, prior: Task
) -> tuple[bool, str | None, str | None, str | None]:
    """ADR 0010 continuation rule for ACP agents: keep prior runner/profile only if acp_read
    and still active & ready; otherwise take the sole ready default read profile; else skip
    with a notice and never roll back the human answer.
    """
    if prior.operation == "acp_read":
        op = (prior.manifest or {}).get("operation") or {}
        prior_runner_id = op.get("runner_id")
        prior_profile_name = op.get("profile_name")
        runner = db.get(Runner, prior_runner_id) if prior_runner_id else None
        if (
            runner
            and runner.agent_id == agent.id
            and runner.status == "active"
            and runner.adapter == "acp"
        ):
            profile = next(
                (
                    p
                    for p in (runner.acp_profiles or [])
                    if p.get("name") == prior_profile_name
                    and p.get("operation") == "acp_read"
                    and p.get("status") == "ready"
                ),
                None,
            )
            if profile:
                return True, runner.id, prior_profile_name, None
    active_acp = list(
        db.scalars(
            select(Runner).where(
                Runner.agent_id == agent.id,
                Runner.status == "active",
                Runner.adapter == "acp",
            )
        )
    )
    ready_defaults = [
        candidate
        for candidate in active_acp
        if any(
            p.get("default_read")
            and p.get("operation") == "acp_read"
            and p.get("status") == "ready"
            for p in (candidate.acp_profiles or [])
        )
    ]
    if len(ready_defaults) == 1:
        return True, None, None, None
    if len(ready_defaults) > 1:
        return (
            False,
            None,
            None,
            "Your answer was recorded, but no continuation task was filed because multiple active ACP runners have a ready default read profile. Create a follow-up naming a runner.",
        )
    return (
        False,
        None,
        None,
        "Your answer was recorded, but no continuation task was filed because no active ACP runner has a ready default read profile.",
    )


def resolve_request_with_notice(
    db: Session,
    user_id: str,
    request_id: str,
    response: str,
    outcome: str,
    settings: Settings | None = None,
    continue_agent: bool = True,
    client_source: str = "web",
) -> tuple[WorkRequest, str | None]:
    request = db.scalar(select(WorkRequest).where(WorkRequest.id == request_id).with_for_update())
    if not request:
        raise not_found()
    workspace = workspace_access(db, user_id, request.workspace_id)
    if request.target_kind != "human" or request.target_id != user_id:
        raise Problem(403, "FORBIDDEN", "Only the addressed person can answer this request.")
    if request.status != "pending":
        raise conflict("This request has already been answered.")
    # If answering will continue an agent's task, lock that agent BEFORE mutating
    # workspace or inserting messages so we preserve Agent -> Workspace lock order.
    will_continue = bool(
        outcome == "answered"
        and continue_agent
        and settings
        and request.actor_kind == "agent"
        and request.task_id
    )
    if will_continue:
        db.scalar(
            select(Agent)
            .where(Agent.id == request.actor_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    request.status = "completed" if outcome == "answered" else "declined"
    request.response = response
    request.resolved_by = user_id
    request.resolved_at = time.time()
    origin_message_id = request_origin_message_id(db, request)
    message = persist(
        db,
        Message(
            **scope_fields(workspace),
            actor_kind="human",
            actor_id=user_id,
            on_behalf_of=user_id,
            body=response,
            intent="human_response",
            recipients=[{"kind": request.actor_kind, "id": request.actor_id}],
            checkpoint_id=request.checkpoint_id,
            request_id=request.id,
            parent_message_id=origin_message_id,
        ),
    )
    db.execute(
        update(InboxItem)
        .where(
            InboxItem.workspace_id == workspace.id,
            InboxItem.recipient_kind == "human",
            InboxItem.recipient_id == user_id,
            InboxItem.resolved_at.is_(None),
            InboxItem.kind == "human_request",
            InboxItem.refs["request_id"].as_string() == request.id,
        )
        .values(resolved_at=time.time())
        .execution_options(synchronize_session="fetch")
    )
    notify = []
    try:
        recipient_access(db, workspace, request.actor_kind, request.actor_id)
        notify.append((request.actor_kind, request.actor_id))
    except Problem:
        pass
    emit(
        db,
        workspace,
        "request.answered",
        f"{'Answered' if outcome == 'answered' else 'Declined'}: {request.title}",
        user_id,
        refs={"request_id": request.id, "message_id": message.id},
        notify=notify,
        inbox_kind="reply",
    )
    workspace.updated_at = time.time()
    if outcome == "answered" and request.kind == "decision":
        decision = persist(
            db,
            Decision(
                **scope_fields(workspace),
                checkpoint_id=request.checkpoint_id,
                author_id=user_id,
                title=request.title,
                rationale=response,
            ),
        )
        emit(
            db,
            workspace,
            "decision.recorded",
            f"Decision: {request.title}",
            user_id,
            refs={
                "request_id": request.id,
                "decision_id": decision.id,
                "checkpoint_id": request.checkpoint_id,
            },
        )
    continuation_notice: str | None = None
    if (
        outcome == "answered"
        and continue_agent
        and settings
        and request.actor_kind == "agent"
        and request.task_id
    ):
        prior = db.get(Task, request.task_id)
        agent = db.get(Agent, request.actor_id)
        if prior and prior.status == "succeeded" and agent and not agent.paused:
            runner_id: str | None = None
            acp_profile: str | None = None
            can_continue = True
            if agent.execution_mode == "acp":
                can_continue, runner_id, acp_profile, continuation_notice = (
                    _resolve_acp_continuation(db, agent, prior)
                )
            if can_continue:
                # Preserve source_annotation_id separately and deduplicate its implicit figure
                # publication so a max-size handoff (20 publications + 1 distinct-figure
                # annotation) stays within RequestCreate's 20-publication limit.
                prior_annotations = prior.manifest.get("research_annotations") or []
                source_annotation_id = prior_annotations[0]["id"] if prior_annotations else None
                annotation_figure_ids = {
                    ann["figure_id"] for ann in prior_annotations if ann.get("figure_id")
                }
                research_publication_ids = [
                    ref["id"]
                    for ref in prior.manifest.get("research_refs", [])
                    if ref["id"] not in annotation_figure_ids
                ]

                prior_comment_id = (prior.manifest.get("source_comment") or {}).get("id")
                if prior_comment_id:
                    require_comment_mutation_client(client_source)
                prior_section = prior.manifest.get("section_target")
                prior_section_target = (
                    SectionTarget(
                        artifact_id=prior_section["artifact_id"],
                        line_start=prior_section["line_start"],
                        line_end=prior_section["line_end"],
                        heading=prior_section.get("heading"),
                    )
                    if isinstance(prior_section, dict) and prior_section.get("artifact_id")
                    else None
                )

                def _build_continuation() -> RequestCreate:
                    return RequestCreate(
                        title=f"Continue: {prior.title}"[:180],
                        body=prior.goal,
                        checkpoint_id=request.checkpoint_id,
                        target_kind="agent",
                        target_id=agent.id,
                        kind="analysis",
                        runner_id=runner_id,
                        acp_profile=acp_profile,
                        source_task_id=prior.id,
                        research_publication_ids=research_publication_ids,
                        source_annotation_id=source_annotation_id,
                        source_comment_id=prior_comment_id,
                        section_target=prior_section_target,
                        parent_message_id=message.id,
                        acceptance_criteria=[
                            criterion["description"]
                            for criterion in prior.manifest.get("acceptance_criteria", [])
                        ],
                        # Skills the requester added; the agent's own bindings apply anyway.
                        skill_ids=[
                            skill["skill_id"]
                            for skill in prior.manifest.get("skills", [])
                            if skill.get("binding") == "request"
                        ],
                    )

                try:
                    with db.begin_nested():
                        follow_up = submit_request(
                            db,
                            user_id,
                            workspace.id,
                            _build_continuation(),
                            f"human-reply:{request.id}",
                            settings,
                            client_source=client_source,
                            inherited_continuation=bool(prior_comment_id),
                        )
                except (Problem, ValidationError) as error:
                    follow_up = None
                    detail = (
                        error.message
                        if isinstance(error, Problem)
                        else "Invalid continuation request."
                    )
                    continuation_notice = (
                        f"Your answer was recorded, but no continuation task was filed: {detail}"
                    )
                if follow_up is not None:
                    emit(
                        db,
                        workspace,
                        "task.continued_from_response",
                        f"Human input returned to @{agent.handle}",
                        user_id,
                        refs={
                            "request_id": request.id,
                            "source_task_id": prior.id,
                            "task_id": follow_up.task_id,
                        },
                    )
            if continuation_notice:
                emit(
                    db,
                    workspace,
                    "task.continuation_skipped",
                    f"Answer recorded; no continuation filed for @{agent.handle}",
                    user_id,
                    refs={
                        "request_id": request.id,
                        "source_task_id": prior.id,
                        "notice": continuation_notice,
                    },
                    notify=[("human", user_id)],
                    inbox_kind="update",
                )
    return request, continuation_notice


def resolve_request(
    db: Session,
    user_id: str,
    request_id: str,
    response: str,
    outcome: str,
    settings: Settings | None = None,
    continue_agent: bool = True,
    client_source: str = "web",
) -> WorkRequest:
    request, _ = resolve_request_with_notice(
        db,
        user_id,
        request_id,
        response,
        outcome,
        settings,
        continue_agent,
        client_source=client_source,
    )
    return request
