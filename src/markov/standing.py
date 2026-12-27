"""Standing requests: a person's bounded rule that files ordinary requests in their name.

Evaluation runs off the ASGI event loop in every server process, never inside the
triggering transaction. Lock order is fixed everywhere:
  evaluator: creator quota -> rule (SKIP LOCKED) -> fleet -> agent -> workspace -> event_seq
  create/resume: project (NO KEY UPDATE) -> project rule counter -> rule -> event_seq
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, ValidationError, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from markov.boundaries import (
    boundary_operation_for_request,
    check_operation_allowed,
    check_secondary_seat_eligibility,
    check_standing_requests_allowed,
)
from markov.brief import exploration_cursor
from markov.collaboration import submit_request
from markov.config import Settings
from markov.db import Database, persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.fleets import _budget as fleet_budget
from markov.fleets import _new_work as fleet_new_work
from markov.models import (
    Agent,
    Checkpoint,
    Event,
    Fleet,
    FleetMember,
    ProjectStandingCounter,
    Runner,
    StandingRequest,
    StandingRequestFiring,
    StandingRequestQuota,
    StandingRequestVersion,
    Task,
    WorkRequest,
    Workspace,
)
from markov.policy import (
    active_workspace_member,
    agent_auto_accepts,
    fleet_access,
    lock_project_no_key_update,
    skill_access,
    standing_agents_access,
    standing_named_agent_ids,
    standing_request_access,
    standing_request_permissions,
    workspace_access,
)
from markov.realtime import broker
from markov.schemas import AcceptanceCriteriaInput, Input, RequestCreate, Title
from markov.security import canonical_hash
from markov.tasks import TERMINAL, scope_fields
from markov.views import record

logger = logging.getLogger("markov.standing")

HexId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
TemplateBody = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=15000)
]

ONE_SHOT_TRIGGERS = frozenset({"task_ended", "fleet_barrier", "request_answered"})
FINAL_STATES = frozenset({"exhausted", "expired", "cancelled"})
TERMINAL_TASK_EVENTS = frozenset(
    {"task.completed", "task.failed", "task.cancelled", "task.reconciled", "approval.declined"}
)
MAX_BARRIER_CHILDREN_IN_BODY = 20
MAX_FIRED_BODY = 16000
MAX_EVENTS_PER_SCAN = 100
MAX_TICKS_PER_RULE = 25


def _no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Text cannot contain NUL characters.")
    return value


class StandingTemplate(AcceptanceCriteriaInput):
    """Ordinary agent-request fields frozen into an immutable standing-request version."""

    title: Title
    body: TemplateBody
    target_id: HexId
    kind: Literal["analysis", "experiment"] = "analysis"
    runner_id: HexId | None = None
    recipe_id: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,40}$")] | None = None
    skill_ids: list[HexId] = Field(default_factory=list, max_length=10)
    peer_agent_id: HexId | None = None
    gap_finder_agent_id: HexId | None = None
    roundtable_agent_ids: list[HexId] = Field(default_factory=list, max_length=3)

    @field_validator("title", "body")
    @classmethod
    def plain_text(cls, value: str) -> str:
        return _no_nul(value)

    @model_validator(mode="after")
    def consistent(self) -> StandingTemplate:
        if len({item.lower() for item in self.roundtable_agent_ids}) != len(
            self.roundtable_agent_ids
        ):
            raise ValueError("Roundtable peers must be distinct agents.")
        if self.kind == "experiment":
            if not self.runner_id or not self.recipe_id:
                raise ValueError("An experiment template requires both runner_id and recipe_id.")
            if (
                self.skill_ids
                or self.peer_agent_id
                or self.gap_finder_agent_id
                or self.roundtable_agent_ids
            ):
                raise ValueError(
                    "Experiments run an enrolled recipe; skills and collaboration seats apply only to analysis."
                )
        else:
            if self.runner_id or self.recipe_id:
                raise ValueError("Runner recipes are only valid for experiment templates.")
            if self.roundtable_agent_ids and self.peer_agent_id:
                raise ValueError("A roundtable cannot also name a challenger (peer_agent_id).")
        return self


class CheckpointPublishedTrigger(Input):
    kind: Literal["checkpoint_published"] = "checkpoint_published"


class TaskEndedTrigger(Input):
    kind: Literal["task_ended"]
    task_id: HexId
    mode: Literal["succeeded", "ended"] = "succeeded"


class FleetBarrierTrigger(Input):
    kind: Literal["fleet_barrier"]
    task_id: HexId


class RequestAnsweredTrigger(Input):
    kind: Literal["request_answered"]
    request_id: HexId


Trigger = Annotated[
    CheckpointPublishedTrigger | TaskEndedTrigger | FleetBarrierTrigger | RequestAnsweredTrigger,
    Field(discriminator="kind"),
]


class StandingRequestCreate(Input):
    trigger: Trigger
    template: StandingTemplate
    max_firings: int = Field(default=1, ge=1, le=10)
    lifetime_days: int | None = Field(default=None, ge=1, le=30)
    expires_at: float | None = Field(default=None)

    @model_validator(mode="after")
    def bounded(self) -> StandingRequestCreate:
        if self.lifetime_days is not None and self.expires_at is not None:
            raise ValueError("Specify either lifetime_days or expires_at, not both.")
        if self.trigger.kind in ONE_SHOT_TRIGGERS and self.max_firings != 1:
            raise ValueError("One-shot triggers must have max_firings equal to 1.")
        return self


class StandingRequestUpdate(Input):
    """Editing adds an immutable version; it cannot change the trigger or reset expiry/firings."""

    template: StandingTemplate | None = None
    max_firings: int | None = Field(default=None, ge=1, le=10)

    @model_validator(mode="after")
    def has_changes(self) -> StandingRequestUpdate:
        if self.template is None and self.max_firings is None:
            raise ValueError("Provide a new template or max_firings to update.")
        return self


class StandingRequestPause(Input):
    reason: str = Field(default="", max_length=500)


def version_digest(
    standing_request_id: str, sequence: int, created_by: str, template: dict[str, Any]
) -> str:
    return canonical_hash(
        {
            "standing_request_id": standing_request_id,
            "sequence": sequence,
            "created_by": created_by,
            "template": template,
        }
    )


def verified_version(version: StandingRequestVersion) -> StandingRequestVersion:
    try:
        digest = version_digest(
            version.standing_request_id, version.sequence, version.created_by, version.template
        )
    except (AttributeError, TypeError, ValueError, RecursionError):
        digest = None
    if digest != version.sha256:
        raise Problem(
            409,
            "INPUT_INTEGRITY_ERROR",
            "The standing request version failed its integrity check.",
        )
    return version


def _trigger_config(trigger: Trigger) -> dict[str, Any]:
    raw = trigger.model_dump()
    raw.pop("kind", None)
    return raw


def _lock_project_counter(db: Session, project_id: str) -> ProjectStandingCounter:
    row = db.scalar(
        select(ProjectStandingCounter)
        .where(ProjectStandingCounter.project_id == project_id)
        .with_for_update()
    )
    if row is None:
        insert = postgresql_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        db.execute(
            insert(ProjectStandingCounter)
            .values(project_id=project_id, updated_at=time.time())
            .on_conflict_do_nothing()
        )
        row = db.scalar(
            select(ProjectStandingCounter)
            .where(ProjectStandingCounter.project_id == project_id)
            .with_for_update()
        )
    assert row is not None
    row.updated_at = time.time()
    return row


def _lock_creator_quota(db: Session, user_id: str) -> StandingRequestQuota:
    row = db.scalar(
        select(StandingRequestQuota)
        .where(StandingRequestQuota.user_id == user_id)
        .with_for_update()
    )
    if row is None:
        insert = postgresql_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        db.execute(
            insert(StandingRequestQuota)
            .values(user_id=user_id, updated_at=time.time())
            .on_conflict_do_nothing()
        )
        row = db.scalar(
            select(StandingRequestQuota)
            .where(StandingRequestQuota.user_id == user_id)
            .with_for_update()
        )
    assert row is not None
    row.updated_at = time.time()
    return row


def _active_rule_counts(
    db: Session, workspace_id: str, project_id: str, now: float
) -> tuple[int, int]:
    ws_count = (
        db.scalar(
            select(func.count())
            .select_from(StandingRequest)
            .where(
                StandingRequest.workspace_id == workspace_id,
                StandingRequest.status == "active",
                StandingRequest.expires_at > now,
            )
        )
        or 0
    )
    proj_count = (
        db.scalar(
            select(func.count())
            .select_from(StandingRequest)
            .where(
                StandingRequest.project_id == project_id,
                StandingRequest.status == "active",
                StandingRequest.expires_at > now,
            )
        )
        or 0
    )
    return int(ws_count), int(proj_count)


def _check_active_caps(
    db: Session, workspace: Workspace, settings: Settings, *, now: float
) -> None:
    ws_count, proj_count = _active_rule_counts(db, workspace.id, workspace.project_id, now)
    if ws_count >= settings.standing_max_active_per_workspace:
        raise Problem(
            429,
            "BUDGET_EXCEEDED",
            f"Active standing request limit ({settings.standing_max_active_per_workspace}) reached for this exploration.",
        )
    if proj_count >= settings.standing_max_active_per_project:
        raise Problem(
            429,
            "BUDGET_EXCEEDED",
            f"Active standing request limit ({settings.standing_max_active_per_project}) reached for this project.",
        )


def _validate_template(
    db: Session,
    creator_id: str,
    workspace: Workspace,
    template: StandingTemplate,
    *,
    settings: Settings | None = None,
    require_unpaused_target: bool = False,
) -> dict[str, Any]:
    raw = template.model_dump()
    agent_ids = standing_named_agent_ids(raw)
    agents = {
        agent.id: agent for agent in standing_agents_access(db, creator_id, workspace, agent_ids)
    }
    target = agents[template.target_id]
    if require_unpaused_target and target.paused:
        raise Problem(409, "AGENT_PAUSED", "This agent is paused. Its owner can resume it.")
    for named_agent in agents.values():
        check_standing_requests_allowed(named_agent)
    check_operation_allowed(
        target, boundary_operation_for_request(target.execution_mode, template.kind)
    )
    if template.kind == "experiment":
        runner = db.get(Runner, template.runner_id or "")
        if not runner or runner.agent_id != target.id or runner.status != "active":
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "Select an active runner and one of its enrolled recipes.",
            )
        if not any(r.get("id") == template.recipe_id for r in runner.recipes):
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "This recipe is not registered on the selected runner.",
            )
    if template.peer_agent_id:
        peer = agents[template.peer_agent_id]
        if peer.id == target.id:
            raise Problem(422, "INVALID_PEER", "Choose a different agent in this project.")
        check_secondary_seat_eligibility(db, peer, "challenger")
        if (
            target.execution_mode != "hosted"
            or peer.execution_mode != "hosted"
            or not agent_auto_accepts(peer, creator_id)
            or peer.paused
        ):
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "Peer review needs an available hosted agent with shared-analysis delegation enabled.",
            )
    if template.gap_finder_agent_id:
        gap = agents[template.gap_finder_agent_id]
        if gap.id in {target.id, template.peer_agent_id} or gap.id in template.roundtable_agent_ids:
            raise Problem(
                422, "INVALID_PEER", "The gap-finder must be a different agent in this project."
            )
        check_secondary_seat_eligibility(db, gap, "gap_finder")
        if (
            target.execution_mode != "hosted"
            or gap.execution_mode != "hosted"
            or not agent_auto_accepts(gap, creator_id)
            or gap.paused
        ):
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "A gap-finder needs an available hosted agent with shared-analysis delegation enabled.",
            )
    for peer_id in template.roundtable_agent_ids:
        member = agents[peer_id]
        if member.id == target.id:
            raise Problem(422, "INVALID_PEER", "Choose different agents in this project.")
        check_secondary_seat_eligibility(db, member, "roundtable")
        if (
            target.execution_mode != "hosted"
            or member.execution_mode != "hosted"
            or not agent_auto_accepts(member, creator_id)
            or member.paused
        ):
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "Roundtable peers need available hosted agents with shared-analysis delegation enabled.",
            )
    if settings is not None and template.kind == "analysis":
        for seat_agent in agents.values():
            if (
                seat_agent.execution_mode == "hosted"
                and seat_agent.model_profile is not None
                and seat_agent.model_profile not in settings.model_profiles
            ):
                raise Problem(
                    422,
                    "MODEL_PROFILE_UNAVAILABLE",
                    f"Model profile '{seat_agent.model_profile}' configured for @{seat_agent.handle} "
                    "is not available on this server.",
                )
    for skill_id in dict.fromkeys(template.skill_ids):
        skill = skill_access(db, creator_id, skill_id)
        if skill.project_id != workspace.project_id:
            raise not_found()
    return raw


def _validate_trigger_open(
    db: Session,
    workspace: Workspace,
    trigger_kind: str,
    trigger_config: dict[str, Any],
    *,
    closed_status: int = 422,
) -> None:
    if trigger_kind == "checkpoint_published":
        return
    if trigger_kind == "task_ended":
        task = db.get(Task, trigger_config.get("task_id", ""))
        if not task or (task.workspace_id, task.project_id, task.tenant_id) != (
            workspace.id,
            workspace.project_id,
            workspace.tenant_id,
        ):
            raise (
                not_found()
                if closed_status == 422
                else Problem(
                    closed_status, "TRIGGER_UNAVAILABLE", "The named task is no longer available."
                )
            )
        if task.status in TERMINAL:
            raise Problem(closed_status, "TRIGGER_ALREADY_MET", "The named task has already ended.")
        return
    if trigger_kind == "fleet_barrier":
        task = db.get(Task, trigger_config.get("task_id", ""))
        if not task or (task.workspace_id, task.project_id, task.tenant_id) != (
            workspace.id,
            workspace.project_id,
            workspace.tenant_id,
        ):
            raise (
                not_found()
                if closed_status == 422
                else Problem(
                    closed_status,
                    "TRIGGER_UNAVAILABLE",
                    "The named fleet task is no longer available.",
                )
            )
        if not task.fleet_id:
            raise Problem(
                closed_status,
                "NOT_FLEET_TASK",
                "A fleet barrier must name a task that belongs to a fleet.",
            )
        has_open_child = (
            db.scalar(
                select(Task.id)
                .where(
                    Task.parent_task_id == task.id,
                    Task.workspace_id == workspace.id,
                    Task.status.not_in(TERMINAL),
                )
                .limit(1)
            )
            is not None
        )
        if task.status in TERMINAL and not has_open_child:
            raise Problem(
                closed_status,
                "TRIGGER_ALREADY_MET",
                "The named fleet task and all of its children have already ended.",
            )
        return
    if trigger_kind == "request_answered":
        req = db.get(WorkRequest, trigger_config.get("request_id", ""))
        if not req or (req.workspace_id, req.project_id, req.tenant_id) != (
            workspace.id,
            workspace.project_id,
            workspace.tenant_id,
        ):
            raise (
                not_found()
                if closed_status == 422
                else Problem(
                    closed_status,
                    "TRIGGER_UNAVAILABLE",
                    "The named request is no longer available.",
                )
            )
        if req.target_kind != "human":
            raise Problem(
                closed_status,
                "INVALID_TRIGGER",
                "A request_answered trigger must name a request addressed to a person.",
            )
        if req.status != "pending":
            raise Problem(
                closed_status, "TRIGGER_ALREADY_MET", "The named request has already been resolved."
            )
        return
    raise Problem(422, "INVALID_TRIGGER", f"Unsupported trigger kind: {trigger_kind}")


def describe_rule(
    db: Session, rule: StandingRequest, template: dict[str, Any] | None = None
) -> str:
    """Human-readable summary for the exploration banner, brief, and CLI."""
    if template is None and rule.current_version_id:
        version = db.get(StandingRequestVersion, rule.current_version_id)
        template = version.template if version else {}
    template = template or {}
    target = db.get(Agent, template.get("target_id", "")) if template.get("target_id") else None
    handle = f"@{target.handle}" if target else "agent"
    title = template.get("title", "")
    action = f"ask {handle}: {title}" if title else f"ask {handle}"
    if rule.trigger_kind == "checkpoint_published":
        return f"Waiting for the next checkpoint → {action}"
    if rule.trigger_kind == "task_ended":
        task = db.get(Task, rule.trigger_config.get("task_id", ""))
        label = f"“{task.title[:48]}”" if task else rule.trigger_config.get("task_id", "")[:8]
        verb = (
            "to succeed"
            if rule.trigger_config.get("mode", "succeeded") == "succeeded"
            else "to end"
        )
        return f"Waiting for task {label} {verb} → {action}"
    if rule.trigger_kind == "fleet_barrier":
        task = db.get(Task, rule.trigger_config.get("task_id", ""))
        label = f"“{task.title[:48]}”" if task else rule.trigger_config.get("task_id", "")[:8]
        return f"Waiting for fleet task {label} and its children to end → {action}"
    if rule.trigger_kind == "request_answered":
        req = db.get(WorkRequest, rule.trigger_config.get("request_id", ""))
        label = f"“{req.title[:48]}”" if req else rule.trigger_config.get("request_id", "")[:8]
        return f"Waiting for request {label} to be answered → {action}"
    return f"Waiting → {action}"


def standing_version_view(version: StandingRequestVersion) -> dict[str, Any]:
    verified_version(version)
    return record(version)


def standing_request_view(
    db: Session,
    rule: StandingRequest,
    user_id: str,
    workspace: Workspace,
    *,
    detail: bool = False,
) -> dict[str, Any]:
    current = (
        db.get(StandingRequestVersion, rule.current_version_id) if rule.current_version_id else None
    )
    current_view = standing_version_view(current) if current else None
    now = time.time()
    view: dict[str, Any] = {
        **record(rule),
        "expired": rule.status == "expired" or rule.expires_at <= now,
        "current_version": current_view,
        "summary": describe_rule(db, rule, current.template if current else None),
        **standing_request_permissions(db, user_id, rule, workspace),
    }
    if detail:
        view["versions"] = [
            standing_version_view(v)
            for v in db.scalars(
                select(StandingRequestVersion)
                .where(StandingRequestVersion.standing_request_id == rule.id)
                .order_by(StandingRequestVersion.sequence.desc())
            )
        ]
        view["firings"] = [
            record(f)
            for f in db.scalars(
                select(StandingRequestFiring)
                .where(StandingRequestFiring.standing_request_id == rule.id)
                .order_by(StandingRequestFiring.created_at.desc(), StandingRequestFiring.id.desc())
                .limit(50)
            )
        ]
    return view


def workspace_standing_requests(
    db: Session, user_id: str, workspace_id: str, *, limit: int = 100
) -> list[dict[str, Any]]:
    """Always include every active rule first, then bounded historical rules."""
    workspace = workspace_access(db, user_id, workspace_id)
    scope = (
        StandingRequest.workspace_id == workspace.id,
        StandingRequest.project_id == workspace.project_id,
        StandingRequest.tenant_id == workspace.tenant_id,
    )
    active_rules = list(
        db.scalars(
            select(StandingRequest)
            .where(*scope, StandingRequest.status == "active")
            .order_by(StandingRequest.created_at.desc(), StandingRequest.id)
        )
    )
    remaining = max(0, limit - len(active_rules))
    historical_rules = (
        list(
            db.scalars(
                select(StandingRequest)
                .where(*scope, StandingRequest.status != "active")
                .order_by(StandingRequest.created_at.desc(), StandingRequest.id)
                .limit(remaining)
            )
        )
        if remaining > 0
        else []
    )
    return [
        standing_request_view(db, rule, user_id, workspace)
        for rule in [*active_rules, *historical_rules]
    ]


def brief_waiting_for(db: Session, workspace: Workspace) -> list[dict[str, Any]]:
    """Active unexpired standing requests for the exploration brief."""
    now = time.time()
    rules = list(
        db.scalars(
            select(StandingRequest)
            .where(
                StandingRequest.workspace_id == workspace.id,
                StandingRequest.project_id == workspace.project_id,
                StandingRequest.tenant_id == workspace.tenant_id,
                StandingRequest.status == "active",
                StandingRequest.expires_at > now,
            )
            .order_by(StandingRequest.created_at, StandingRequest.id)
        )
    )
    items: list[dict[str, Any]] = []
    for rule in rules:
        version = (
            db.get(StandingRequestVersion, rule.current_version_id)
            if rule.current_version_id
            else None
        )
        template = version.template if version else {}
        target_id = template.get("target_id")
        target = db.get(Agent, target_id) if target_id else None
        items.append(
            {
                "id": rule.id,
                "trigger_kind": rule.trigger_kind,
                "trigger_config": rule.trigger_config,
                "summary": describe_rule(db, rule, template),
                "target_agent_id": target_id,
                "target_handle": target.handle if target else "",
                "title": template.get("title", ""),
                "creator_id": rule.creator_id,
                "firings_used": rule.firings_used,
                "max_firings": rule.max_firings,
                "expires_at": rule.expires_at,
                "created_at": rule.created_at,
            }
        )
    return items


def create_standing_request(
    db: Session,
    user_id: str,
    workspace_id: str,
    data: StandingRequestCreate,
    settings: Settings,
) -> tuple[StandingRequest, Workspace]:
    workspace = workspace_access(db, user_id, workspace_id)
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before creating a standing request.")
    now = time.time()
    if data.max_firings > settings.standing_max_firings_per_rule:
        raise Problem(
            422,
            "LIMIT_EXCEEDED",
            f"A standing request can fire at most {settings.standing_max_firings_per_rule} times.",
        )
    max_expiry = now + settings.standing_max_lifetime_days * 86400
    if data.expires_at is not None:
        if data.expires_at <= now:
            raise Problem(422, "INVALID_EXPIRY", "Expiry must be in the future.")
        if data.expires_at > max_expiry + 60:
            raise Problem(
                422,
                "LIMIT_EXCEEDED",
                f"Standing request lifetime cannot exceed {settings.standing_max_lifetime_days} days.",
            )
        expires_at = data.expires_at
    else:
        days = (
            data.lifetime_days
            if data.lifetime_days is not None
            else settings.standing_default_lifetime_days
        )
        if days > settings.standing_max_lifetime_days:
            raise Problem(
                422,
                "LIMIT_EXCEEDED",
                f"Standing request lifetime cannot exceed {settings.standing_max_lifetime_days} days.",
            )
        expires_at = now + days * 86400

    # Lock order for create: project (NO KEY UPDATE) -> project rule-count row;
    # serializes against project kill-switch without blocking evaluator FK checks.
    lock_project_no_key_update(db, workspace.project_id)
    _lock_project_counter(db, workspace.project_id)
    _check_active_caps(db, workspace, settings, now=now)

    # Read starting cursor BEFORE validating the named target, so an end committing
    # in between is after the cursor and fires instead of being missed.
    cursor_seq = exploration_cursor(db, workspace.id)
    trigger_config = _trigger_config(data.trigger)
    _validate_trigger_open(db, workspace, data.trigger.kind, trigger_config, closed_status=422)
    template_dict = _validate_template(db, user_id, workspace, data.template, settings=settings)

    rule = persist(
        db,
        StandingRequest(
            **scope_fields(workspace),
            creator_id=user_id,
            status="active",
            trigger_kind=data.trigger.kind,
            trigger_config=trigger_config,
            cursor_seq=cursor_seq,
            max_firings=data.max_firings,
            firings_used=0,
            consecutive_failures=0,
            expires_at=expires_at,
            paused_reason=None,
            updated_at=now,
        ),
    )
    version = persist(
        db,
        StandingRequestVersion(
            **scope_fields(workspace),
            standing_request_id=rule.id,
            sequence=1,
            template=template_dict,
            sha256=version_digest(rule.id, 1, user_id, template_dict),
            created_by=user_id,
        ),
    )
    rule.current_version_id = version.id
    db.flush()
    emit(
        db,
        workspace,
        "standing_request.created",
        describe_rule(db, rule, template_dict),
        user_id,
        refs={
            "standing_request_id": rule.id,
            "version_id": version.id,
            "trigger_kind": rule.trigger_kind,
        },
    )
    return rule, workspace


def update_standing_request(
    db: Session,
    user_id: str,
    rule_id: str,
    data: StandingRequestUpdate,
    settings: Settings,
    *,
    expected_version: int | None = None,
) -> tuple[StandingRequest, Workspace]:
    rule, workspace = standing_request_access(db, user_id, rule_id, action="edit", lock=True)
    if expected_version is not None and rule.version != expected_version:
        raise conflict("This standing request changed. Refresh and try again.")
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before editing a standing request.")
    now = time.time()
    if rule.status in FINAL_STATES or rule.expires_at <= now:
        raise conflict("Exhausted, expired, or cancelled standing requests cannot be edited.")
    if data.max_firings is not None:
        if rule.trigger_kind in ONE_SHOT_TRIGGERS and data.max_firings != 1:
            raise Problem(
                422, "INVALID_LIMIT", "One-shot triggers must have max_firings equal to 1."
            )
        if data.max_firings > settings.standing_max_firings_per_rule:
            raise Problem(
                422,
                "LIMIT_EXCEEDED",
                f"A standing request can fire at most {settings.standing_max_firings_per_rule} times.",
            )
        if data.max_firings < rule.firings_used:
            raise Problem(
                422,
                "INVALID_LIMIT",
                "Cannot lower max_firings below the number of firings already used.",
            )
    current = (
        db.get(StandingRequestVersion, rule.current_version_id) if rule.current_version_id else None
    )
    if not current:
        raise Problem(409, "INPUT_INTEGRITY_ERROR", "The standing request has no template version.")
    verified_version(current)
    # Re-validate the effective template and every named agent on EVERY edit,
    # including limit-only edits.
    effective_template = (
        data.template
        if data.template is not None
        else StandingTemplate.model_validate(current.template)
    )
    template_dict = _validate_template(
        db, user_id, workspace, effective_template, settings=settings
    )
    new_version: StandingRequestVersion | None = None
    if data.template is not None:
        latest = db.scalar(
            select(StandingRequestVersion)
            .where(StandingRequestVersion.standing_request_id == rule.id)
            .order_by(StandingRequestVersion.sequence.desc())
            .limit(1)
        )
        next_seq = (latest.sequence + 1) if latest else 1
        new_version = persist(
            db,
            StandingRequestVersion(
                **scope_fields(workspace),
                standing_request_id=rule.id,
                sequence=next_seq,
                template=template_dict,
                sha256=version_digest(rule.id, next_seq, user_id, template_dict),
                created_by=user_id,
            ),
        )
        rule.current_version_id = new_version.id
    if data.max_firings is not None:
        rule.max_firings = data.max_firings
        if rule.firings_used >= rule.max_firings:
            rule.status = "exhausted"
            rule.paused_reason = None
    rule.version += 1
    rule.updated_at = now
    db.flush()
    emit(
        db,
        workspace,
        "standing_request.updated",
        f"Updated standing request: {describe_rule(db, rule)}",
        user_id,
        refs={
            "standing_request_id": rule.id,
            "version_id": new_version.id if new_version else rule.current_version_id,
            "max_firings": rule.max_firings,
        },
    )
    return rule, workspace


def pause_standing_request(
    db: Session, user_id: str, rule_id: str, reason: str = ""
) -> tuple[StandingRequest, Workspace]:
    rule, workspace = standing_request_access(db, user_id, rule_id, action="pause", lock=True)
    if rule.status in FINAL_STATES:
        raise conflict("Exhausted, expired, or cancelled standing requests cannot be paused.")
    if rule.status == "paused":
        return rule, workspace
    now = time.time()
    note = reason.strip() or "Paused by user."
    rule.status = "paused"
    rule.paused_reason = note
    rule.version += 1
    rule.updated_at = now
    notify = (
        [("human", rule.creator_id)]
        if rule.creator_id != user_id and active_workspace_member(db, rule.creator_id, workspace.id)
        else []
    )
    emit(
        db,
        workspace,
        "standing_request.paused",
        f"Paused standing request ({note})",
        user_id,
        refs={"standing_request_id": rule.id, "reason": note},
        notify=notify,
        inbox_kind="update",
    )
    return rule, workspace


def resume_standing_request(
    db: Session, user_id: str, rule_id: str, settings: Settings
) -> tuple[StandingRequest, Workspace]:
    # Pre-check authorization without locking the rule so we acquire Project -> project counter FIRST.
    preview, workspace = standing_request_access(db, user_id, rule_id, action="resume", lock=False)
    lock_project_no_key_update(db, workspace.project_id)
    _lock_project_counter(db, workspace.project_id)
    rule, workspace = standing_request_access(db, user_id, preview.id, action="resume", lock=True)
    db.refresh(workspace)
    now = time.time()
    # Read latest position FIRST, before checking preconditions, so events while paused never fire.
    latest = exploration_cursor(db, workspace.id)
    if rule.status != "paused":
        raise conflict("Only a paused standing request can be resumed.")
    if rule.expires_at <= now:
        raise Problem(409, "STANDING_EXPIRED", "This standing request has expired.")
    if rule.firings_used >= rule.max_firings:
        raise Problem(409, "STANDING_EXHAUSTED", "This standing request has no remaining firings.")
    if workspace.status == "archived":
        raise conflict("Reopen this exploration before resuming a standing request.")
    _check_active_caps(db, workspace, settings, now=now)
    current = (
        db.get(StandingRequestVersion, rule.current_version_id) if rule.current_version_id else None
    )
    if not current:
        raise Problem(409, "INPUT_INTEGRITY_ERROR", "The standing request has no template version.")
    verified_version(current)
    try:
        template = StandingTemplate.model_validate(current.template)
        _validate_template(db, user_id, workspace, template, settings=settings)
    except ValidationError as error:
        raise Problem(409, "INVALID_TEMPLATE", str(error)) from error
    except Problem as error:
        if error.code in {"AGENT_BOUNDARY_VIOLATION", "SESSION_BRIDGE_LEAD_ONLY"}:
            raise
        raise Problem(409, error.code, error.message) from error
    _validate_trigger_open(db, workspace, rule.trigger_kind, rule.trigger_config, closed_status=409)
    rule.status = "active"
    rule.paused_reason = None
    rule.cursor_seq = latest
    rule.consecutive_failures = 0
    rule.version += 1
    rule.updated_at = now
    emit(
        db,
        workspace,
        "standing_request.resumed",
        f"Resumed standing request: {describe_rule(db, rule, current.template)}",
        user_id,
        refs={"standing_request_id": rule.id, "cursor_seq": latest},
    )
    return rule, workspace


def cancel_standing_request(
    db: Session, user_id: str, rule_id: str
) -> tuple[StandingRequest, Workspace]:
    rule, workspace = standing_request_access(db, user_id, rule_id, action="cancel", lock=True)
    if rule.status == "cancelled":
        return rule, workspace
    if rule.status in FINAL_STATES:
        raise conflict("This standing request has already ended.")
    now = time.time()
    rule.status = "cancelled"
    rule.paused_reason = None
    rule.version += 1
    rule.updated_at = now
    notify = (
        [("human", rule.creator_id)]
        if rule.creator_id != user_id and active_workspace_member(db, rule.creator_id, workspace.id)
        else []
    )
    emit(
        db,
        workspace,
        "standing_request.cancelled",
        f"Cancelled standing request: {describe_rule(db, rule)}",
        user_id,
        refs={"standing_request_id": rule.id},
        notify=notify,
        inbox_kind="update",
    )
    return rule, workspace


def _emit_system_rule_event(
    db: Session,
    workspace: Workspace,
    rule: StandingRequest,
    kind: str,
    summary: str,
    refs: dict[str, Any],
    *,
    notify_creator: bool,
) -> Event:
    return emit(
        db,
        workspace,
        kind,
        summary,
        rule.id,
        actor_kind="system",
        on_behalf_of=rule.creator_id,
        refs={"standing_request_id": rule.id, **refs},
        notify=[("human", rule.creator_id)] if notify_creator else [],
        inbox_kind="update",
    )


def _record_firing(
    db: Session,
    workspace: Workspace,
    rule: StandingRequest,
    version_id: str,
    trigger_key: str,
    event_id: str | None,
    outcome: Literal["fired", "skipped", "refused"],
    *,
    reason: str | None = None,
    request_id: str | None = None,
    task_id: str | None = None,
) -> StandingRequestFiring:
    return persist(
        db,
        StandingRequestFiring(
            **scope_fields(workspace),
            standing_request_id=rule.id,
            version_id=version_id,
            creator_id=rule.creator_id,
            trigger_key=trigger_key,
            event_id=event_id,
            outcome=outcome,
            reason=reason,
            request_id=request_id,
            task_id=task_id,
        ),
    )


class _AccessLost(Exception):
    """Raised inside a savepoint when creator access/activity disappeared under fresh locks."""


class _WorkspaceArchived(Exception):
    """Raised inside a savepoint when the exploration was archived concurrently."""


class _RuleExpired(Exception):
    """Raised inside a savepoint when the rule expired while waiting for locks."""


class _NonFailureSkip(Exception):
    """Raised inside a savepoint for a non-failure skip (such as missing checkpoint)."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _append_body_note(body: str, note: str) -> str:
    clipped = note[: max(0, MAX_FIRED_BODY - len(body) - 6)]
    return f"{body}\n\n---\n{clipped}"


def _format_barrier_outside_note(
    rule: StandingRequest,
    version: StandingRequestVersion,
    parent: Task,
    children: list[Task],
    body_len: int,
) -> str:
    """Format outside-fleet barrier note reserving space for the remaining-count footer first."""
    budget = max(0, MAX_FIRED_BODY - body_len - 6)
    header = (
        f"Filed by standing request {rule.id[:8]} (v{version.sequence}) "
        f"after fleet task {parent.id[:8]} ({parent.status}) ended."
    )
    if not children:
        return f"{header}\nNo child tasks were delegated."
    shown = children[:MAX_BARRIER_CHILDREN_IN_BODY]
    extra = len(children) - len(shown)
    intro = "Child tasks (results not frozen as inputs):"
    footer = f"...and {extra} more child task(s)." if extra > 0 else ""
    fixed = len(header) + 1 + len(intro) + (1 + len(footer) if footer else 0)
    avail = max(0, budget - fixed)
    # Allocate per-line budget evenly across shown children so neither the 20 entries
    # nor the trailing "...and N more child task(s)." line is ever sliced off.
    per_line = (avail // len(shown)) - 1 if shown else 0
    lines: list[str] = []
    for child in shown:
        base = f"- {child.id[:8]} ({child.status})"
        if per_line >= len(base) + 4:
            title_budget = per_line - len(base) - 2
            title_part = child.title[:title_budget]
            lines.append(f"{base}: {title_part}")
        else:
            lines.append(base[: max(len(base), per_line)] if per_line > 0 else base)
    parts = [header, intro, *lines]
    if footer:
        parts.append(footer)
    return "\n".join(parts)


def _match_event(
    db: Session, rule: StandingRequest, workspace: Workspace, ev: Event
) -> tuple[bool, str | None, dict[str, Any]]:
    """Return (matched, trigger_key, context) for an event in the rule's exploration."""
    kind = rule.trigger_kind
    cfg = rule.trigger_config
    if kind == "checkpoint_published":
        if ev.kind == "checkpoint.published":
            return True, ev.id, {"checkpoint_id": ev.refs.get("checkpoint_id")}
        return False, None, {}
    if kind == "task_ended":
        task_id = cfg.get("task_id")
        if ev.kind in TERMINAL_TASK_EVENTS and ev.refs.get("task_id") == task_id:
            return True, ev.id, {"task_id": task_id, "event_kind": ev.kind}
        return False, None, {}
    if kind == "fleet_barrier":
        parent_id = cfg.get("task_id")
        if ev.kind not in TERMINAL_TASK_EVENTS:
            return False, None, {}
        if ev.refs.get("task_id") != parent_id and ev.refs.get("parent_task_id") != parent_id:
            return False, None, {}
        parent = db.get(Task, parent_id)
        if not parent or parent.workspace_id != workspace.id or parent.status not in TERMINAL:
            return False, None, {}
        children = list(
            db.scalars(
                select(Task)
                .where(Task.parent_task_id == parent.id, Task.workspace_id == workspace.id)
                .order_by(Task.created_at, Task.id)
            )
        )
        if any(child.status not in TERMINAL for child in children):
            return False, None, {}
        return True, parent.id, {"parent": parent, "children": children}
    if kind == "request_answered":
        req_id = cfg.get("request_id")
        if ev.kind == "request.answered" and ev.refs.get("request_id") == req_id:
            return True, ev.id, {"request_id": req_id}
        return False, None, {}
    return False, None, {}


def _hourly_counts(db: Session, rule_id: str, creator_id: str, now: float) -> tuple[int, int]:
    cutoff = now - 3600.0
    rule_count = (
        db.scalar(
            select(func.count())
            .select_from(StandingRequestFiring)
            .where(
                StandingRequestFiring.standing_request_id == rule_id,
                StandingRequestFiring.outcome == "fired",
                StandingRequestFiring.created_at > cutoff,
            )
        )
        or 0
    )
    creator_count = (
        db.scalar(
            select(func.count())
            .select_from(StandingRequestFiring)
            .where(
                StandingRequestFiring.creator_id == creator_id,
                StandingRequestFiring.outcome == "fired",
                StandingRequestFiring.created_at > cutoff,
            )
        )
        or 0
    )
    return int(rule_count), int(creator_count)


def _mark_expired(db: Session, workspace: Workspace, rule: StandingRequest, ts: float) -> None:
    can_see = active_workspace_member(db, rule.creator_id, workspace.id)
    rule.status = "expired"
    rule.paused_reason = None
    rule.version += 1
    rule.updated_at = ts
    _emit_system_rule_event(
        db,
        workspace,
        rule,
        "standing_request.expired",
        f"Standing request expired: {describe_rule(db, rule)}",
        {"version_id": rule.current_version_id},
        notify_creator=can_see,
    )


def _pause_for_archived(
    db: Session, workspace: Workspace, rule: StandingRequest, ts: float
) -> None:
    can_see = active_workspace_member(db, rule.creator_id, workspace.id)
    reason = "Exploration is archived."
    rule.status = "paused"
    rule.paused_reason = reason
    rule.version += 1
    rule.updated_at = ts
    _emit_system_rule_event(
        db,
        workspace,
        rule,
        "standing_request.paused",
        f"Standing request paused ({reason})",
        {"version_id": rule.current_version_id, "reason": reason},
        notify_creator=can_see,
    )


def _skip_and_pause_access_lost(
    db: Session,
    workspace: Workspace,
    rule: StandingRequest,
    version: StandingRequestVersion,
    trigger_key: str,
    ev: Event,
    ts: float,
) -> None:
    generic = "Access unavailable."
    firing = _record_firing(
        db, workspace, rule, version.id, trigger_key, ev.id, "skipped", reason=generic
    )
    rule.cursor_seq = ev.seq
    rule.status = "paused"
    rule.paused_reason = generic
    rule.version += 1
    rule.updated_at = ts
    _emit_system_rule_event(
        db,
        workspace,
        rule,
        "standing_request.skipped",
        "Standing request skipped (access unavailable)",
        {
            "version_id": version.id,
            "firing_id": firing.id,
            "outcome": "skipped",
            "reason": generic,
            "trigger_event_id": ev.id,
        },
        notify_creator=False,
    )
    _emit_system_rule_event(
        db,
        workspace,
        rule,
        "standing_request.paused",
        "Standing request paused (access unavailable)",
        {"version_id": version.id, "reason": generic},
        notify_creator=False,
    )


def _record_non_failure_skip(
    db: Session,
    workspace: Workspace,
    rule: StandingRequest,
    version: StandingRequestVersion,
    trigger_key: str,
    ev: Event,
    skip_reason: str,
    ts: float,
) -> bool:
    """Record a non-failure skip; returns True if the rule stays active."""
    can_see = active_workspace_member(db, rule.creator_id, workspace.id)
    firing = _record_firing(
        db, workspace, rule, version.id, trigger_key, ev.id, "skipped", reason=skip_reason
    )
    rule.cursor_seq = ev.seq
    rule.version += 1
    rule.updated_at = ts
    _emit_system_rule_event(
        db,
        workspace,
        rule,
        "standing_request.skipped",
        f"Standing request skipped: {skip_reason}",
        {
            "version_id": version.id,
            "firing_id": firing.id,
            "outcome": "skipped",
            "reason": skip_reason,
            "trigger_event_id": ev.id,
        },
        notify_creator=can_see,
    )
    if rule.trigger_kind in ONE_SHOT_TRIGGERS:
        rule.status = "paused"
        rule.paused_reason = skip_reason
        _emit_system_rule_event(
            db,
            workspace,
            rule,
            "standing_request.paused",
            f"Standing request paused: {skip_reason}",
            {"version_id": version.id, "reason": skip_reason},
            notify_creator=can_see,
        )
        return False
    return True


def sweep_standing_requests(
    database: Database,
    *,
    now: float | None = None,
    stop: threading.Event | None = None,
) -> int:
    """Expire overdue active/paused rules and pause active rules of archived explorations."""
    scan_ts = now if now is not None else time.time()
    with database.session() as db:
        expiring = list(
            db.scalars(
                select(StandingRequest.id).where(
                    StandingRequest.status.in_(["active", "paused"]),
                    StandingRequest.expires_at <= scan_ts,
                )
            )
        )
        archived = list(
            db.scalars(
                select(StandingRequest.id)
                .join(Workspace, Workspace.id == StandingRequest.workspace_id)
                .where(
                    StandingRequest.status == "active",
                    StandingRequest.expires_at > scan_ts,
                    Workspace.status == "archived",
                )
            )
        )
    changed = 0
    for rule_id in dict.fromkeys([*expiring, *archived]):
        if stop is not None and stop.is_set():
            break
        try:
            with database.session(write=True) as db:
                rule = db.scalar(
                    select(StandingRequest)
                    .where(StandingRequest.id == rule_id)
                    .with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                )
                if not rule:
                    continue
                # Refresh timestamp AFTER acquiring the rule lock.
                ts = now if now is not None else time.time()
                workspace = db.get(Workspace, rule.workspace_id, populate_existing=True)
                if not workspace:
                    continue
                if rule.status in {"active", "paused"} and rule.expires_at <= ts:
                    _mark_expired(db, workspace, rule, ts)
                    changed += 1
                elif rule.status == "active" and workspace.status == "archived":
                    _pause_for_archived(db, workspace, rule, ts)
                    changed += 1
        except Exception:
            logger.exception("Standing request sweep failed for rule_id=%s", rule_id)
    return changed


def _evaluate_rule_step(
    database: Database,
    settings: Settings,
    rule_id: str,
    creator_id: str,
    *,
    now: float | None = None,
    restore_ceiling: int | None = None,
    observed_version: int | None = None,
) -> bool:
    """Process events for one rule in strict lock order. Returns True if more events may remain."""
    with database.session(write=True) as db:
        # Lock order: 1. creator quota -> 2. rule (SKIP LOCKED) -> 3. fleet -> 4. agents -> 5. workspace -> 6. event_seq
        _lock_creator_quota(db, creator_id)
        rule = db.scalar(
            select(StandingRequest)
            .where(StandingRequest.id == rule_id)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        if not rule or rule.status != "active":
            return False
        # Compute fresh timestamp AFTER acquiring locks.
        ts = now if now is not None else time.time()
        workspace = db.get(Workspace, rule.workspace_id, populate_existing=True)
        if not workspace:
            return False

        # Check expiry BEFORE firing, including when catching up after downtime.
        if rule.expires_at <= ts:
            _mark_expired(db, workspace, rule, ts)
            return False

        # Check database restore: cursor past latest event pauses without replaying.
        # Also honor the pre-pass snapshot ceiling so pausing an earlier restored rule
        # (which advances EventSeq) cannot mask a second restored rule in the same pass.
        latest = exploration_cursor(db, workspace.id)
        restored = rule.cursor_seq > latest or (
            restore_ceiling is not None
            and observed_version is not None
            and rule.version == observed_version
            and rule.cursor_seq > restore_ceiling
        )
        if restored:
            can_see = active_workspace_member(db, rule.creator_id, workspace.id)
            reason = (
                "The activity history restarted (database restore detected); "
                "rule paused without replaying earlier events."
            )
            rule.status = "paused"
            rule.paused_reason = reason
            rule.version += 1
            rule.updated_at = ts
            _emit_system_rule_event(
                db,
                workspace,
                rule,
                "standing_request.paused",
                f"Standing request paused ({reason})",
                {"version_id": rule.current_version_id, "reason": reason},
                notify_creator=can_see,
            )
            return False

        # Archived exploration pauses with stated reason and creator inbox entry (if accessible).
        if workspace.status == "archived":
            _pause_for_archived(db, workspace, rule, ts)
            return False

        events = list(
            db.scalars(
                select(Event)
                .where(
                    Event.workspace_id == workspace.id,
                    Event.seq > rule.cursor_seq,
                    Event.seq <= latest,
                )
                .order_by(Event.seq.asc())
                .limit(MAX_EVENTS_PER_SCAN)
            )
        )
        if not events:
            return False

        version = (
            db.get(StandingRequestVersion, rule.current_version_id)
            if rule.current_version_id
            else None
        )
        if not version:
            return False

        for ev in events:
            matched, trigger_key, ctx = _match_event(db, rule, workspace, ev)
            if not matched or not trigger_key:
                rule.cursor_seq = ev.seq
                continue

            # Deduplicate by (standing_request_id, trigger_key).
            already = db.scalar(
                select(StandingRequestFiring.id).where(
                    StandingRequestFiring.standing_request_id == rule.id,
                    StandingRequestFiring.trigger_key == trigger_key,
                )
            )
            if already:
                rule.cursor_seq = ev.seq
                continue

            # Refresh timestamp before access/expiry/rate checks.
            ts = now if now is not None else time.time()
            if rule.expires_at <= ts:
                _mark_expired(db, workspace, rule, ts)
                return False

            # Access loss or deactivated account: skip with generic reason, pause, NO inbox leak.
            if not active_workspace_member(db, rule.creator_id, workspace.id):
                _skip_and_pause_access_lost(db, workspace, rule, version, trigger_key, ev, ts)
                return False

            # Trigger-specific non-firing outcomes (pause with stated reason).
            non_fire_reason: str | None = None
            named_task: Task | None = None
            named_req: WorkRequest | None = None
            barrier_parent: Task | None = None
            barrier_children: list[Task] = []
            task_succeeded = False

            if rule.trigger_kind == "task_ended":
                named_task = db.get(Task, ctx["task_id"], populate_existing=True)
                task_succeeded = bool(
                    ev.kind == "task.completed" and named_task and named_task.status == "succeeded"
                )
                if (
                    rule.trigger_config.get("mode", "succeeded") == "succeeded"
                    and not task_succeeded
                ):
                    outcome_label = named_task.status if named_task else ev.kind
                    non_fire_reason = (
                        f"Named task ended with status {outcome_label} instead of succeeded."
                    )
            elif rule.trigger_kind == "request_answered":
                named_req = db.get(WorkRequest, ctx["request_id"], populate_existing=True)
                if not named_req or named_req.status != "completed":
                    non_fire_reason = "The named request was declined."
            elif rule.trigger_kind == "fleet_barrier":
                barrier_parent = ctx["parent"]
                barrier_children = ctx["children"]
                assert barrier_parent is not None

            if non_fire_reason is not None:
                firing = _record_firing(
                    db,
                    workspace,
                    rule,
                    version.id,
                    trigger_key,
                    ev.id,
                    "skipped",
                    reason=non_fire_reason,
                )
                rule.cursor_seq = ev.seq
                rule.status = "paused"
                rule.paused_reason = non_fire_reason
                rule.version += 1
                rule.updated_at = ts
                _emit_system_rule_event(
                    db,
                    workspace,
                    rule,
                    "standing_request.skipped",
                    f"Standing request skipped: {non_fire_reason}",
                    {
                        "version_id": version.id,
                        "firing_id": firing.id,
                        "outcome": "skipped",
                        "reason": non_fire_reason,
                        "trigger_event_id": ev.id,
                    },
                    notify_creator=True,
                )
                _emit_system_rule_event(
                    db,
                    workspace,
                    rule,
                    "standing_request.paused",
                    f"Standing request paused: {non_fire_reason}",
                    {"version_id": version.id, "reason": non_fire_reason},
                    notify_creator=True,
                )
                return False

            # Check non-failure skips: hourly limits (per-rule and per-creator).
            rule_hr, creator_hr = _hourly_counts(db, rule.id, rule.creator_id, ts)
            skip_reason: str | None = None
            if rule_hr >= settings.standing_max_firings_per_rule_per_hour:
                skip_reason = "Hourly firing limit for this standing request reached."
            elif creator_hr >= settings.standing_max_firings_per_creator_per_hour:
                skip_reason = "Hourly firing limit for your standing requests reached."
            if skip_reason is not None:
                stays_active = _record_non_failure_skip(
                    db, workspace, rule, version, trigger_key, ev, skip_reason, ts
                )
                return stays_active and rule.cursor_seq < latest

            # File the ordinary request inside a SAVEPOINT with strict lock order:
            # (quota -> rule already held) -> fleet -> named agents (by id) -> workspace -> event_seq.
            idempotency_key = f"standing:{rule.id}:{trigger_key}"
            try:
                with db.begin_nested():
                    verified_version(version)
                    template = StandingTemplate.model_validate(version.template)

                    # Lock Fleet FIRST when barrier parent belongs to a fleet owned by the creator,
                    # then check FleetMember under that lock to avoid membership TOCTOU.
                    fleet: Fleet | None = None
                    in_fleet = False
                    if (
                        rule.trigger_kind == "fleet_barrier"
                        and barrier_parent
                        and barrier_parent.fleet_id
                    ):
                        fleet_candidate = db.get(
                            Fleet, barrier_parent.fleet_id, populate_existing=True
                        )
                        if fleet_candidate and fleet_candidate.owner_id == rule.creator_id:
                            locked_fleet = db.scalar(
                                select(Fleet)
                                .where(Fleet.id == barrier_parent.fleet_id)
                                .with_for_update()
                                .execution_options(populate_existing=True)
                            )
                            if locked_fleet and locked_fleet.owner_id == rule.creator_id:
                                is_member = (
                                    db.scalar(
                                        select(FleetMember.id).where(
                                            FleetMember.fleet_id == locked_fleet.id,
                                            FleetMember.agent_id == template.target_id,
                                        )
                                    )
                                    is not None
                                )
                                if is_member:
                                    in_fleet = True
                                    fleet = locked_fleet

                    # Lock all named Agent rows NEXT (sorted by id for deadlock freedom).
                    named_ids = sorted(standing_named_agent_ids(version.template))
                    if named_ids:
                        list(
                            db.scalars(
                                select(Agent)
                                .where(
                                    Agent.id.in_(named_ids),
                                    Agent.project_id == workspace.project_id,
                                    Agent.tenant_id == workspace.tenant_id,
                                )
                                .order_by(Agent.id)
                                .with_for_update()
                                .execution_options(populate_existing=True)
                            )
                        )

                    # Lock and refresh Workspace NEXT so READ COMMITTED sees the current
                    # visibility, member_ids, archived status, and current_checkpoint_id.
                    locked_ws = db.scalar(
                        select(Workspace)
                        .where(Workspace.id == rule.workspace_id)
                        .with_for_update()
                        .execution_options(populate_existing=True)
                    )
                    if not locked_ws:
                        raise _AccessLost()
                    workspace = locked_ws

                    # Re-check expiry, creator access, and archive status AFTER all locks!
                    ts = now if now is not None else time.time()
                    if rule.expires_at <= ts:
                        raise _RuleExpired()
                    if not active_workspace_member(db, rule.creator_id, workspace.id):
                        raise _AccessLost()
                    if workspace.status == "archived":
                        raise _WorkspaceArchived()

                    # Resolve checkpoint, source_task_id, and provenance note on locked state.
                    checkpoint_id: str | None = None
                    source_task_id: str | None = None
                    body_note = ""
                    if rule.trigger_kind == "checkpoint_published":
                        cp_id = ctx.get("checkpoint_id")
                        cp = db.get(Checkpoint, cp_id) if cp_id else None
                        if cp and cp.workspace_id == workspace.id:
                            checkpoint_id = cp.id
                            body_note = (
                                f"Filed by standing request {rule.id[:8]} (v{version.sequence}) "
                                f"after checkpoint c{cp.sequence} was published."
                            )
                    elif rule.trigger_kind == "task_ended":
                        checkpoint_id = workspace.current_checkpoint_id
                        if task_succeeded and named_task:
                            source_task_id = named_task.id
                            body_note = (
                                f"Filed by standing request {rule.id[:8]} (v{version.sequence}) "
                                f"after task {named_task.id[:8]} succeeded."
                            )
                        else:
                            status_label = named_task.status if named_task else ev.kind
                            task_title = named_task.title[:80] if named_task else ctx["task_id"][:8]
                            body_note = (
                                f"Filed by standing request {rule.id[:8]} (v{version.sequence}) "
                                f"after task {ctx['task_id'][:8]} ({task_title}) ended with status {status_label}."
                            )
                    elif rule.trigger_kind == "request_answered":
                        assert named_req is not None
                        checkpoint_id = named_req.checkpoint_id
                        body_note = (
                            f"Filed by standing request {rule.id[:8]} (v{version.sequence}) "
                            f"after request {named_req.id[:8]} was answered."
                        )
                    elif rule.trigger_kind == "fleet_barrier":
                        assert barrier_parent is not None
                        if barrier_parent.status == "succeeded":
                            source_task_id = barrier_parent.id
                        if in_fleet and fleet is not None:
                            checkpoint_id = barrier_parent.checkpoint_id
                            body_note = (
                                f"Filed by standing request {rule.id[:8]} (v{version.sequence}) "
                                f"after fleet task {barrier_parent.id[:8]} and its "
                                f"{len(barrier_children)} child task(s) ended."
                            )
                        else:
                            checkpoint_id = workspace.current_checkpoint_id
                            body_note = _format_barrier_outside_note(
                                rule,
                                version,
                                barrier_parent,
                                barrier_children,
                                len(template.body),
                            )

                    if not checkpoint_id:
                        raise _NonFailureSkip(
                            "No published checkpoint is available in this exploration."
                        )

                    _validate_template(
                        db,
                        rule.creator_id,
                        workspace,
                        template,
                        settings=settings,
                        require_unpaused_target=True,
                    )
                    if in_fleet and barrier_parent and barrier_parent.fleet_id:
                        # Fleet row is already locked above; enforce policy/budget without fallback.
                        fleet = fleet_access(
                            db, rule.creator_id, barrier_parent.fleet_id, owner=True, lock=False
                        )
                        fleet_new_work(fleet, workspace)
                        fleet_budget(db, fleet, checkpoint_id, 1, settings)

                    req_data = RequestCreate(
                        title=template.title,
                        body=_append_body_note(template.body, body_note),
                        checkpoint_id=checkpoint_id,
                        target_kind="agent",
                        target_id=template.target_id,
                        kind=template.kind,
                        runner_id=template.runner_id,
                        recipe_id=template.recipe_id,
                        peer_agent_id=template.peer_agent_id,
                        gap_finder_agent_id=template.gap_finder_agent_id,
                        roundtable_agent_ids=template.roundtable_agent_ids,
                        source_task_id=source_task_id,
                        acceptance_criteria=template.acceptance_criteria,
                        skill_ids=template.skill_ids,
                    )
                    filed = submit_request(
                        db,
                        rule.creator_id,
                        workspace.id,
                        req_data,
                        idempotency_key,
                        settings,
                        client_source="standing",
                        standing_request_id=rule.id,
                        standing_request_version_id=version.id,
                        standing_request_sequence=version.sequence,
                        fleet=fleet,
                        notify_request=False,
                    )
            except _RuleExpired:
                _mark_expired(db, workspace, rule, now if now is not None else time.time())
                return False
            except _AccessLost:
                _skip_and_pause_access_lost(
                    db,
                    workspace,
                    rule,
                    version,
                    trigger_key,
                    ev,
                    now if now is not None else time.time(),
                )
                return False
            except _WorkspaceArchived:
                _pause_for_archived(db, workspace, rule, now if now is not None else time.time())
                return False
            except _NonFailureSkip as skip:
                stays_active = _record_non_failure_skip(
                    db,
                    workspace,
                    rule,
                    version,
                    trigger_key,
                    ev,
                    skip.reason,
                    now if now is not None else time.time(),
                )
                return stays_active and rule.cursor_seq < latest
            except (Problem, ValidationError) as error:
                ts = now if now is not None else time.time()
                reason = error.message if isinstance(error, Problem) else str(error)
                can_see = active_workspace_member(db, rule.creator_id, workspace.id)
                firing = _record_firing(
                    db,
                    workspace,
                    rule,
                    version.id,
                    trigger_key,
                    ev.id,
                    "refused",
                    reason=reason[:1000],
                )
                rule.cursor_seq = ev.seq
                rule.consecutive_failures += 1
                rule.version += 1
                rule.updated_at = ts
                _emit_system_rule_event(
                    db,
                    workspace,
                    rule,
                    "standing_request.skipped",
                    f"Standing request refused: {reason[:300]}",
                    {
                        "version_id": version.id,
                        "firing_id": firing.id,
                        "outcome": "refused",
                        "reason": reason[:1000],
                        "consecutive_failures": rule.consecutive_failures,
                        "trigger_event_id": ev.id,
                    },
                    notify_creator=can_see,
                )
                if (
                    rule.trigger_kind in ONE_SHOT_TRIGGERS
                    or rule.consecutive_failures >= settings.standing_max_consecutive_failures
                ):
                    pause_msg = (
                        reason[:500]
                        if rule.trigger_kind in ONE_SHOT_TRIGGERS
                        else f"Paused after {rule.consecutive_failures} consecutive refusals: {reason[:400]}"
                    )
                    rule.status = "paused"
                    rule.paused_reason = pause_msg
                    _emit_system_rule_event(
                        db,
                        workspace,
                        rule,
                        "standing_request.paused",
                        f"Standing request paused: {pause_msg[:300]}",
                        {"version_id": version.id, "reason": pause_msg},
                        notify_creator=can_see,
                    )
                    return False
                return rule.cursor_seq < latest

            # Successful firing commits together with the request, its event, and creator inbox.
            ts = now if now is not None else time.time()
            firing = _record_firing(
                db,
                workspace,
                rule,
                version.id,
                trigger_key,
                ev.id,
                "fired",
                request_id=filed.id,
                task_id=filed.task_id,
            )
            rule.cursor_seq = ev.seq
            rule.firings_used += 1
            rule.consecutive_failures = 0
            if rule.firings_used >= rule.max_firings:
                rule.status = "exhausted"
                rule.paused_reason = None
            rule.version += 1
            rule.updated_at = ts
            _emit_system_rule_event(
                db,
                workspace,
                rule,
                "standing_request.fired",
                f"Standing request filed: {filed.title}",
                {
                    "version_id": version.id,
                    "firing_id": firing.id,
                    "request_id": filed.id,
                    "task_id": filed.task_id,
                    "trigger_event_id": ev.id,
                },
                notify_creator=True,
            )
            return rule.status == "active" and rule.cursor_seq < latest

        # Only non-matching events were scanned; cursor moved forward.
        return rule.cursor_seq < latest


def _snapshot_restore_candidates(database: Database) -> dict[str, tuple[int, int]]:
    """Capture active rules already past their exploration's latest event BEFORE any sweep.

    Mapping: rule_id -> (workspace_latest_seq, observed_rule_version). An expiry or archive
    event emitted by a sweep can advance EventSeq; keeping this pre-sweep ceiling ensures
    another restored rule in the same exploration is still detected and paused.
    """
    with database.session() as db:
        rows = list(
            db.execute(
                select(
                    StandingRequest.id,
                    StandingRequest.workspace_id,
                    StandingRequest.cursor_seq,
                    StandingRequest.version,
                ).where(StandingRequest.status == "active")
            )
        )
        if not rows:
            return {}
        latest_by_ws = {
            ws_id: exploration_cursor(db, ws_id) for ws_id in {row.workspace_id for row in rows}
        }
        return {
            row.id: (latest_by_ws[row.workspace_id], row.version)
            for row in rows
            if row.cursor_seq > latest_by_ws[row.workspace_id]
        }


def evaluate_standing_requests(
    database: Database,
    settings: Settings,
    *,
    now: float | None = None,
    stop: threading.Event | None = None,
    restore_snapshot: dict[str, tuple[int, int]] | None = None,
) -> int:
    """One bounded evaluation pass across all active standing requests, isolated per rule."""
    scan_ts = now if now is not None else time.time()
    pre_restore = restore_snapshot or {}
    with database.session() as db:
        candidates = list(
            db.execute(
                select(
                    StandingRequest.id,
                    StandingRequest.creator_id,
                    StandingRequest.workspace_id,
                    StandingRequest.cursor_seq,
                    StandingRequest.version,
                    StandingRequest.expires_at,
                    Workspace.status.label("workspace_status"),
                )
                .join(Workspace, Workspace.id == StandingRequest.workspace_id)
                .where(StandingRequest.status == "active")
                .order_by(StandingRequest.created_at, StandingRequest.id)
            )
        )
        if not candidates:
            return 0
        # Snapshot latest event per exploration BEFORE pausing any restored rule, so
        # one rule's pause event never hides a DB restore from a second rule.
        latest_by_ws = {
            ws_id: exploration_cursor(db, ws_id)
            for ws_id in {row.workspace_id for row in candidates}
        }
    processed = 0
    for row in candidates:
        if stop is not None and stop.is_set():
            break
        latest = latest_by_ws[row.workspace_id]
        prior = pre_restore.get(row.id)
        if prior is not None and row.version == prior[1] and row.cursor_seq > prior[0]:
            restore_ceiling: int | None = min(prior[0], latest)
            observed_version: int | None = prior[1]
        elif row.cursor_seq > latest:
            restore_ceiling = latest
            observed_version = row.version
        else:
            restore_ceiling = None
            observed_version = None
        needs_work = (
            restore_ceiling is not None
            or row.expires_at <= scan_ts
            or row.workspace_status == "archived"
            or row.cursor_seq != latest
        )
        if not needs_work:
            continue
        try:
            for _ in range(MAX_TICKS_PER_RULE):
                if stop is not None and stop.is_set():
                    break
                processed += 1
                more = _evaluate_rule_step(
                    database,
                    settings,
                    row.id,
                    row.creator_id,
                    now=now,
                    restore_ceiling=restore_ceiling,
                    observed_version=observed_version,
                )
                if not more:
                    break
        except Exception:
            logger.exception("Standing request evaluation failed for rule_id=%s", row.id)
    return processed


class StandingEvaluator:
    """Off-loop background loop that evaluates standing requests in worker threads."""

    def __init__(self, database: Database, settings: Settings) -> None:
        self.database = database
        self.settings = settings
        self._stop = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._last_sweep = 0.0

    def stop(self) -> None:
        self._stop.set()
        broker.wake()

    def wait_idle(self, timeout: float = 35.0) -> bool:
        """Wait until no worker thread is inside tick() or _wait()."""
        return self._idle.wait(timeout)

    def tick(self, *, now: float | None = None) -> int:
        if self._stop.is_set():
            return 0
        self._idle.clear()
        try:
            mono = time.monotonic()
            total = 0
            # Snapshot restore ceilings BEFORE sweeping so an expiry event emitted
            # during the sweep cannot advance EventSeq past a restored rule's cursor.
            pre_restore = _snapshot_restore_candidates(self.database)
            if mono - self._last_sweep >= self.settings.standing_sweep_seconds:
                self._last_sweep = mono
                total += sweep_standing_requests(self.database, now=now, stop=self._stop)
            if not self._stop.is_set():
                total += evaluate_standing_requests(
                    self.database,
                    self.settings,
                    now=now,
                    stop=self._stop,
                    restore_snapshot=pre_restore,
                )
            return total
        finally:
            self._idle.set()

    def _wait(self, generation: int) -> None:
        self._idle.clear()
        try:
            deadline = time.monotonic() + self.settings.standing_poll_seconds
            while not self._stop.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0 or broker.generation() != generation:
                    return
                broker.wait(min(remaining, 0.1), since=generation)
        finally:
            self._idle.set()

    async def run(self) -> None:
        while not self._stop.is_set():
            generation = broker.generation()
            try:
                await asyncio.to_thread(self.tick)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Standing request evaluator tick failed; durable state retained")
            if self._stop.is_set():
                return
            await asyncio.to_thread(self._wait, generation)
