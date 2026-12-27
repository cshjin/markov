import time
from collections.abc import Iterable
from typing import Any

from sqlalchemy import case, func, inspect, select
from sqlalchemy.orm import Session

from markov.boundaries import boundaries_dict
from markov.config import Settings
from markov.drift import drift_summary, input_drift, task_drift
from markov.fleets import effective_policy
from markov.git_refs import format_git_binding_view
from markov.models import (
    Agent,
    Approval,
    ArtifactVersion,
    Attempt,
    Base,
    Checkpoint,
    Event,
    Evidence,
    Fleet,
    FleetMember,
    Message,
    MessageAttachment,
    Runner,
    Task,
    User,
    WorkRequest,
    Workspace,
)
from markov.objections import disputes
from markov.reviews import latest_review


def record(obj: Base, *, exclude: set[str] | None = None) -> dict[str, Any]:
    return {
        column.key: getattr(obj, column.key)
        for column in inspect(type(obj)).columns
        if column.key not in (exclude or set())
    }


def attachment_view(attachment: MessageAttachment) -> dict[str, Any]:
    return {
        "id": attachment.id,
        "filename": attachment.filename,
        "content_type": attachment.content_type,
        "size": attachment.size,
        "sha256": attachment.sha256,
    }


def _fetch_attachment_metadata(db: Session, attachment_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch attachment metadata columns only, never loading MessageAttachment.data blobs."""
    unique_ids = list(dict.fromkeys(attachment_ids))
    if not unique_ids:
        return {}
    result: dict[str, dict[str, Any]] = {}
    for offset in range(0, len(unique_ids), 400):
        chunk = unique_ids[offset : offset + 400]
        rows = db.execute(
            select(
                MessageAttachment.id,
                MessageAttachment.filename,
                MessageAttachment.content_type,
                MessageAttachment.size,
                MessageAttachment.sha256,
            ).where(MessageAttachment.id.in_(chunk))
        ).mappings()
        for row in rows:
            result[str(row["id"])] = {
                "id": row["id"],
                "filename": row["filename"],
                "content_type": row["content_type"],
                "size": row["size"],
                "sha256": row["sha256"],
            }
    return result


def message_view(
    db: Session,
    message: Message,
    *,
    reply_count: int | None = None,
    attachments_map: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    attachments = []
    if message.attachment_ids:
        metadata = (
            attachments_map
            if attachments_map is not None
            else _fetch_attachment_metadata(db, message.attachment_ids)
        )
        attachments = [metadata[aid] for aid in message.attachment_ids if aid in metadata]
    if reply_count is None:
        reply_count = int(
            db.scalar(
                select(func.count(Message.id)).where(
                    Message.parent_message_id == message.id,
                    Message.workspace_id == message.workspace_id,
                    Message.project_id == message.project_id,
                    Message.tenant_id == message.tenant_id,
                )
            )
            or 0
        )
    return {**record(message), "reply_count": reply_count, "attachments": attachments}


def message_views(db: Session, messages: Iterable[Message]) -> list[dict[str, Any]]:
    """Batch message serialization: fetches reply counts and attachment metadata without N+1 or blob loads."""
    items = list(messages)
    if not items:
        return []
    ids = [m.id for m in items]
    ws_ids = {m.workspace_id for m in items}
    project_ids = {m.project_id for m in items}
    tenant_ids = {m.tenant_id for m in items}
    counts: dict[str, int] = {}
    for offset in range(0, len(ids), 400):
        chunk = ids[offset : offset + 400]
        for parent_id, cnt in db.execute(
            select(Message.parent_message_id, func.count(Message.id))
            .where(
                Message.parent_message_id.in_(chunk),
                Message.workspace_id.in_(ws_ids),
                Message.project_id.in_(project_ids),
                Message.tenant_id.in_(tenant_ids),
            )
            .group_by(Message.parent_message_id)
        ):
            if parent_id is not None:
                counts[parent_id] = int(cnt)
    all_attachment_ids = [aid for m in items for aid in (m.attachment_ids or [])]
    attachments_map = _fetch_attachment_metadata(db, all_attachment_ids)
    return [
        message_view(
            db,
            m,
            reply_count=counts.get(m.id, 0),
            attachments_map=attachments_map,
        )
        for m in items
    ]


def user_view(user: User) -> dict[str, Any]:
    return record(user, exclude={"password_hash", "preferences"})


def workspace_view(workspace: Workspace) -> dict[str, Any]:
    data = record(workspace)
    data["git_binding"] = format_git_binding_view(workspace.git_binding)
    return data


def artifact_view(artifact: ArtifactVersion, *, content: bool = False) -> dict[str, Any]:
    return record(artifact, exclude=set() if content else {"content"})


def checkpoint_view(db: Session, checkpoint: Checkpoint) -> dict[str, Any]:
    return {
        **record(checkpoint),
        "artifacts": [
            artifact_view(a)
            for a in db.scalars(
                select(ArtifactVersion)
                .where(ArtifactVersion.checkpoint_id == checkpoint.id)
                .order_by(ArtifactVersion.path)
            )
        ],
    }


def runner_view(runner: Runner, settings: Settings) -> dict[str, Any]:
    online = (
        runner.status == "active"
        and time.time() - runner.last_seen <= settings.runner_offline_seconds
    )
    return {
        **record(runner),
        "online": online,
        "profile": "shared_only"
        if runner.adapter in {"hosted", "openai", "opencode"}
        else "owner_managed",
    }


def agent_view(
    db: Session,
    agent: Agent,
    user_id: str,
    settings: Settings,
    *,
    stats: bool = True,
) -> dict[str, Any]:
    runners = list(
        db.scalars(select(Runner).where(Runner.agent_id == agent.id).order_by(Runner.created_at))
    )
    public = record(agent, exclude=set() if agent.owner_id == user_id else {"instructions"})
    from markov.session_bridge import active_agent_session_bridges
    from markov.skills import agent_skills

    model: str | None = None
    model_provider: str | None = None
    model_profile_label: str | None = None
    model_profile_available = True
    if agent.execution_mode == "hosted":
        if agent.model_profile is None:
            model = settings.model_name
            model_provider = settings.model_provider
        else:
            profile_cfg = settings.model_profiles.get(agent.model_profile)
            if profile_cfg is not None:
                effective = settings.resolve_model_profile(agent.model_profile)
                model = effective.model_name
                model_provider = effective.model_provider
                model_profile_label = profile_cfg.label or effective.model_name
            else:
                model_profile_available = False
    view = {
        **public,
        "boundaries": boundaries_dict(agent),
        "runners": [runner_view(r, settings) for r in runners],
        "session_bridges": active_agent_session_bridges(db, agent.id, user_id),
        "model": model,
        "model_provider": model_provider,
        "model_profile_label": model_profile_label,
        "model_profile_available": model_profile_available,
        "skills": agent_skills(db, agent),
    }
    if stats:
        totals = db.execute(
            select(
                func.count(Task.id),
                func.sum(case((Task.status == "succeeded", 1), else_=0)),
                func.sum(case((Task.review_status == "accepted", 1), else_=0)),
            ).where(Task.agent_id == agent.id)
        ).one()
        view["stats"] = {
            "tasks": int(totals[0] or 0),
            "succeeded": int(totals[1] or 0),
            "accepted": int(totals[2] or 0),
        }
    return view


def fleet_view(db: Session, fleet: Fleet, user_id: str, settings: Settings) -> dict[str, Any]:
    members = list(
        db.scalars(
            select(FleetMember)
            .where(FleetMember.fleet_id == fleet.id)
            .order_by(FleetMember.created_at)
        )
    )
    member_agents = []
    for m in members:
        agent = db.get(Agent, m.agent_id)
        if agent:
            member_agents.append(agent_view(db, agent, user_id, settings))
    return {
        **record(fleet),
        "effective_policy": effective_policy(fleet, settings).model_dump(),
        "members": member_agents,
        "member_count": len(members),
    }


_UNSET: Any = object()


def task_view(
    db: Session,
    task: Task,
    *,
    detail: bool = False,
    drift: dict[str, Any] | None = None,
    workspace: Workspace | None = None,
    approval: Approval | None = _UNSET,
) -> dict[str, Any]:
    """Callers must already be authorized to read the task's exploration."""
    checkpoint = db.get(Checkpoint, task.checkpoint_id)
    workspace = workspace if workspace is not None else db.get(Workspace, task.workspace_id)
    if approval is _UNSET:
        approval = db.scalar(select(Approval).where(Approval.task_id == task.id))
    result = {
        **record(task, exclude=set() if detail else {"manifest"}),
        "checkpoint_sequence": checkpoint.sequence if checkpoint else None,
        # Coarse legacy signal; `input_drift` says what actually changed.
        "stale": bool(workspace and workspace.current_checkpoint_id != task.checkpoint_id),
        "input_drift": drift if drift is not None else task_drift(db, task),
        "approval": record(approval) if approval else None,
        # List views carry no manifest, so the collaboration pattern travels separately.
        "collaboration": collaboration_view(task.manifest or {}),
        "standing_request": (task.manifest or {}).get("standing_request"),
        "source_comment": (task.manifest or {}).get("source_comment"),
        "section_target": (task.manifest or {}).get("section_target"),
    }
    if detail:
        actor = (
            db.execute(
                select(
                    WorkRequest.actor_kind.label("kind"),
                    WorkRequest.actor_id.label("id"),
                    WorkRequest.requester_id.label("on_behalf_of"),
                ).where(
                    WorkRequest.id == task.request_id,
                    WorkRequest.workspace_id == task.workspace_id,
                    WorkRequest.project_id == task.project_id,
                    WorkRequest.tenant_id == task.tenant_id,
                )
            )
            .mappings()
            .one_or_none()
        )
        result.update(
            {
                "requested_by": dict(actor) if actor else None,
                "latest_review": latest_review(db, task),
                "attempts": [
                    record(a)
                    for a in db.scalars(
                        select(Attempt).where(Attempt.task_id == task.id).order_by(Attempt.epoch)
                    )
                ],
                "evidence": [
                    record(e)
                    for e in db.scalars(select(Evidence).where(Evidence.task_id == task.id))
                ],
                "artifacts": [
                    artifact_view(a)
                    for a in db.scalars(
                        select(ArtifactVersion).where(ArtifactVersion.task_id == task.id)
                    )
                ],
                "failure_reason": failure_reason(db, task),
                "objection_disputes": disputes(db, task)
                if (task.result or {}).get("ledger")
                else [],
                "checkpoint_git": _checkpoint_git_summary(checkpoint),
                **(
                    {
                        "source_comment_checkpoint_backed": _source_comment_checkpoint_backed(
                            db, task
                        )
                    }
                    if (task.manifest or {}).get("source_comment")
                    else {}
                ),
            }
        )
    return result


def _source_comment_checkpoint_backed(db: Session, task: Task) -> bool:
    source = (task.manifest or {}).get("source_comment")
    if not isinstance(source, dict) or not isinstance(source.get("artifact_id"), str):
        return False
    artifact = db.get(ArtifactVersion, source["artifact_id"])
    return bool(artifact and artifact.checkpoint_id is not None and artifact.task_id is None)


def _checkpoint_git_summary(checkpoint: Checkpoint | None) -> dict[str, Any] | None:
    if not checkpoint or not isinstance(checkpoint.manifest, dict):
        return None
    manifest = checkpoint.manifest
    repository = str(manifest.get("repository") or "")
    base_commit = str(manifest.get("base_commit") or "")
    git_branch = manifest.get("git_branch")
    git_subdir = manifest.get("git_subdir")
    git_dirty = manifest.get("git_dirty")
    if (
        not repository
        and not base_commit
        and not git_branch
        and not git_subdir
        and git_dirty is None
    ):
        return None
    return {
        "repository": repository,
        "base_commit": base_commit,
        "git_branch": git_branch if isinstance(git_branch, str) and git_branch else None,
        "git_subdir": git_subdir if isinstance(git_subdir, str) and git_subdir else None,
        "git_dirty": git_dirty if isinstance(git_dirty, bool) else None,
    }


def collaboration_view(manifest: dict[str, Any]) -> dict[str, Any]:
    roles = [seat["role"] for seat in manifest.get("seats", [])] or [
        "lead",
        *["independent"] * len(manifest.get("roundtable") or []),
        *(["challenger"] if manifest.get("peer") else []),
    ]
    mode = manifest.get("collaboration_mode") or (
        "roundtable"
        if manifest.get("roundtable")
        else "peer_review"
        if manifest.get("peer") or manifest.get("gap_finder")
        else "solo"
    )
    return {"mode": mode, "roles": roles}


def failure_reason(db: Session, task: Task) -> str | None:
    """The structured reason a runner gave for a failure, such as `inputs_drifted`."""
    if task.status != "failed":
        return None
    reason = db.scalar(
        select(Event.refs["reason"].as_string())
        .where(
            Event.workspace_id == task.workspace_id,
            Event.kind == "task.failed",
            Event.refs["task_id"].as_string() == task.id,
        )
        .order_by(Event.seq.desc())
        .limit(1)
    )
    return reason or None


def task_views(db: Session, tasks: Iterable[Task], *, detail: bool = False) -> list[dict[str, Any]]:
    """List views compute drift once per exploration instead of once per task."""
    tasks = list(tasks)
    drift = input_drift(db, tasks)
    return [task_view(db, task, detail=detail, drift=drift[task.id]) for task in tasks]


def runner_result(result: dict[str, Any] | None) -> dict[str, Any] | None:
    """Runner credentials see what drift was observed, not later titles or paths."""
    if not result or "drift_at_publication" not in result:
        return result
    snapshot = result["drift_at_publication"]
    return {
        **result,
        "drift_at_publication": {
            **drift_summary(snapshot),
            "observed_at": snapshot.get("observed_at"),
        },
    }


def runner_task_view(
    db: Session, task: Task, *, drift: dict[str, Any] | None = None
) -> dict[str, Any]:
    """A task view for runner credentials: drift as a summary, not the full observation."""
    view = task_view(db, task, drift=drift)
    view["input_drift"] = drift_summary(view["input_drift"])
    view["result"] = runner_result(view["result"])
    return view
