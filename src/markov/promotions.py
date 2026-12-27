"""Explicit, previewed, idempotent promotion from a local Markov instance to a team hub.

A single `POST /v1/projects/{project_id}/promotions` HTTP request executes inside one atomic
database transaction: a mid-request failure rolls back completely with zero partial rows,
while a lost HTTP response after commit replays the saved completed receipt idempotently.
The `in_progress` receipt state additionally supports multi-step or incremental resumption
from `PromotionLink`'s promoted maps without creating duplicates.
"""

import json
import re
import time
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from markov.acp_contract import validate_json_depth
from markov.config import Settings
from markov.db import persist
from markov.errors import Problem, conflict, not_found
from markov.events import emit
from markov.models import (
    Agent,
    ArtifactVersion,
    Checkpoint,
    Decision,
    Evidence,
    Fleet,
    Project,
    ProjectMember,
    PromotionLink,
    PromotionReceipt,
    User,
    Workspace,
)
from markov.policy import (
    can_see_workspace,
    lock_project_no_key_update,
    project_access,
    project_handle_available,
    promotion_agent_access,
    promotion_project_access,
    promotion_workspace_access,
)
from markov.schemas import Body, Capability, Handle, Input, Name, Snapshot, SnapshotFile, Title
from markov.security import canonical_hash, sha256
from markov.snapshots import prepare_snapshot, redact_secrets
from markov.tasks import scope_fields
from markov.views import checkpoint_view, record, workspace_view

SourceId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]

MAX_EVIDENCE_DETAILS_BYTES = 65536
_MARKOV_TOKEN = re.compile(r"\bmk_[A-Za-z0-9_-]{40,}\b")
_AUTH_SCHEME = re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{12,}")

FORBIDDEN_PROMOTION_KEYS = frozenset(
    {
        "token",
        "tokens",
        "token_hash",
        "runner_token",
        "api_token",
        "api_key",
        "access_token",
        "refresh_token",
        "password",
        "password_hash",
        "secret",
        "secrets",
        "cookie",
        "cookies",
        "session_cookie",
        "authorization",
        "credential",
        "credentials",
        "enrollment_token",
        "enrollments",
        "runners",
        "private_session",
        "private_sessions",
        "private_messages",
        "conversation",
        "conversations",
        "messages",
        "device_codes",
        "opencode_session",
        "opencode_sessions",
    }
)
_FORBIDDEN_KEY_SUFFIXES = (
    "_token",
    "_token_hash",
    "_secret",
    "_password",
    "_password_hash",
    "_api_key",
    "_cookie",
)

TRUST_NOTICE = (
    "Promoted local results keep their original bounded trust label and are never marked "
    "team-accepted or independently verified."
)


def _is_forbidden_key(key: str) -> bool:
    normalized = key.strip().casefold()
    return normalized in FORBIDDEN_PROMOTION_KEYS or normalized.endswith(_FORBIDDEN_KEY_SUFFIXES)


def _scan_forbidden_content(
    value: Any,
    location: str,
    *,
    reject_all_secrets: bool,
    depth: int = 0,
) -> None:
    if depth > 16:
        raise Problem(422, "VALIDATION_ERROR", f"Nested structure too deep at {location}.")
    if isinstance(value, dict):
        for raw_key, item in value.items():
            key = str(raw_key)
            if _is_forbidden_key(key):
                raise Problem(
                    422,
                    "FORBIDDEN_SECRET",
                    f"Forbidden credential or private-session field '{key}' in {location}.",
                )
            _scan_forbidden_content(
                item,
                f"{location}.{key}",
                reject_all_secrets=reject_all_secrets,
                depth=depth + 1,
            )
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _scan_forbidden_content(
                item,
                f"{location}[{index}]",
                reject_all_secrets=reject_all_secrets,
                depth=depth + 1,
            )
    elif isinstance(value, str):
        if _MARKOV_TOKEN.search(value):
            raise Problem(
                422,
                "FORBIDDEN_SECRET",
                f"Raw Markov credential token is refused in {location}.",
            )
        if _AUTH_SCHEME.search(value):
            raise Problem(
                422,
                "FORBIDDEN_SECRET",
                f"Raw authorization header credential is refused in {location}.",
            )
        if reject_all_secrets and redact_secrets(value) != value:
            raise Problem(
                422,
                "FORBIDDEN_SECRET",
                f"Potential raw credential or private key is refused in {location}.",
            )


class PromotionFile(Input):
    path: str = Field(min_length=1, max_length=500)
    content: str = Field(max_length=4194304)
    mode: Literal["100644", "100755"] = "100644"
    kind: Literal["document", "code", "log", "data"] = "document"
    sha256: Sha256Hex | None = None


class PromotionCheckpointItem(Input):
    source_checkpoint_id: SourceId
    source_sequence: int = Field(ge=1)
    title: Title
    summary: Body
    files: list[PromotionFile] = Field(default_factory=list, max_length=50)
    deleted_paths: list[str] = Field(default_factory=list, max_length=100)
    repository: str = Field(default="", max_length=500)
    base_commit: str = Field(default="", pattern=r"^([0-9a-fA-F]{7,64})?$")
    git_branch: str | None = Field(default=None, max_length=200)
    git_subdir: str | None = Field(default=None, max_length=300)
    git_dirty: bool | None = None
    coverage: Literal["selected_files", "document_only"] = "selected_files"
    findings: list[str] = Field(default_factory=list, max_length=20)
    risks: list[str] = Field(default_factory=list, max_length=20)
    source_base_checkpoint_id: SourceId | None = None
    source_task_id: SourceId | None = None
    source_sha256: Sha256Hex


class PromotionDecisionItem(Input):
    source_decision_id: SourceId
    source_checkpoint_id: SourceId
    title: Title
    rationale: Body
    source_accepted_checkpoint: bool = False
    source_supersedes_id: SourceId | None = None
    source_created_at: float | None = None


class PromotionEvidenceItem(Input):
    source_evidence_id: SourceId
    source_checkpoint_id: SourceId
    kind: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]
    trust: Literal["self_reported", "shared_context", "synthetic"] = "self_reported"
    title: Title | None = None
    summary: str = Field(default="", max_length=4000)
    source_agent_handle: Handle | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    source_sha256: Sha256Hex
    source_details_sha256: Sha256Hex | None = None

    @field_validator("kind")
    @classmethod
    def no_failure_diagnostics(cls, value: str) -> str:
        if value == "failure_diagnostic":
            raise ValueError("Failure diagnostics cannot be promoted as shared evidence.")
        return value

    @field_validator("details")
    @classmethod
    def bounded_details(cls, value: dict[str, Any]) -> dict[str, Any]:
        validate_json_depth(value)
        encoded = json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_EVIDENCE_DETAILS_BYTES:
            raise ValueError(
                f"Evidence details exceed the {MAX_EVIDENCE_DETAILS_BYTES}-byte limit."
            )
        return value


class PromotionAgentMapping(Input):
    source_agent_id: SourceId | None = None
    source_handle: Handle
    source_name: Name
    source_execution_mode: Literal["hosted", "connector", "opencode", "acp"] = "hosted"
    source_description: str = Field(default="", max_length=2000)
    source_tagline: str = Field(default="", max_length=140)
    source_capabilities: list[Capability] = Field(default_factory=list, max_length=8)
    target_agent_id: str | None = None
    target_handle: Handle | None = None
    create_if_missing: bool = True

    @field_validator("source_capabilities")
    @classmethod
    def distinct_capabilities(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for item in value:
            cleaned = " ".join(item.split()).strip()
            key = cleaned.casefold()
            if key in seen:
                raise ValueError("Capabilities must be distinct")
            seen.add(key)
            normalized.append(cleaned)
        return normalized


class PromotionExcludedSummary(Input):
    unselected_checkpoints: int = Field(default=0, ge=0, le=100000)
    private_sessions_excluded: Literal[True] = True
    credentials_excluded: Literal[True] = True
    excluded_items: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    ] = Field(default_factory=list, max_length=200)


class PromotionBundle(Input):
    source_instance_id: SourceId
    source_workspace_id: SourceId
    title: Title
    goal: Body
    visibility: Literal["project", "restricted"] = "project"
    member_ids: list[str] = Field(default_factory=list, max_length=100)
    tags: list[Annotated[str, StringConstraints(max_length=30)]] = Field(
        default_factory=list, max_length=6
    )
    checkpoints: list[PromotionCheckpointItem] = Field(min_length=1, max_length=50)
    decisions: list[PromotionDecisionItem] = Field(default_factory=list, max_length=100)
    evidence: list[PromotionEvidenceItem] = Field(default_factory=list, max_length=100)
    agent_mappings: list[PromotionAgentMapping] = Field(default_factory=list, max_length=20)
    excluded_summary: PromotionExcludedSummary = Field(default_factory=PromotionExcludedSummary)

    @model_validator(mode="after")
    def distinct_source_items(self) -> "PromotionBundle":
        cp_ids = [cp.source_checkpoint_id for cp in self.checkpoints]
        if len(set(cp_ids)) != len(cp_ids):
            raise ValueError("Each source checkpoint may appear only once in a promotion bundle.")
        sequences = [cp.source_sequence for cp in self.checkpoints]
        if len(set(sequences)) != len(sequences) or sequences != sorted(sequences):
            raise ValueError(
                "Selected checkpoints must have distinct, ascending source_sequence numbers."
            )
        dec_ids = [d.source_decision_id for d in self.decisions]
        if len(set(dec_ids)) != len(dec_ids):
            raise ValueError("Each source decision may appear only once in a promotion bundle.")
        ev_ids = [e.source_evidence_id for e in self.evidence]
        if len(set(ev_ids)) != len(ev_ids):
            raise ValueError(
                "Each source evidence record may appear only once in a promotion bundle."
            )
        agent_handles = [a.source_handle for a in self.agent_mappings]
        if len(set(agent_handles)) != len(agent_handles):
            raise ValueError("Each local agent handle may appear only once in agent_mappings.")
        return self


class PromotionExecute(PromotionBundle):
    preview_sha256: Sha256Hex
    acknowledge_warnings: bool = False


def bundle_payload_sha256(project_id: str, bundle: PromotionBundle) -> str:
    """Canonical SHA-256 of the submitted bundle payload bound to one target project."""
    payload = (
        bundle.model_dump(exclude={"preview_sha256", "acknowledge_warnings"})
        if isinstance(bundle, PromotionExecute)
        else bundle.model_dump()
    )
    # Preserve pre-0023 promotion receipt hashes: omit only the new optional Git fields when None,
    # keeping explicit git_dirty=False and every pre-existing nullable field untouched.
    for checkpoint in payload.get("checkpoints") or ():
        for key in ("git_branch", "git_subdir", "git_dirty"):
            if checkpoint.get(key) is None:
                checkpoint.pop(key, None)
    return canonical_hash({"schema_version": "1.0", "project_id": project_id, "bundle": payload})


def _safe_policy_for_mode(execution_mode: str) -> str:
    return "manual" if execution_mode in {"connector", "opencode", "acp"} else "auto"


def _promoted_decision_rationale(
    source_instance_id: str,
    source_workspace_id: str,
    dec: PromotionDecisionItem,
) -> str:
    local_status = (
        "accepted locally (not team-accepted on hub)"
        if dec.source_accepted_checkpoint
        else "recorded locally"
    )
    supersedes_clause = (
        f"; supersedes local decision `{dec.source_supersedes_id}`"
        if dec.source_supersedes_id
        else ""
    )
    provenance_note = (
        f"\n\n---\n*Promoted from local instance `{source_instance_id}`, "
        f"exploration `{source_workspace_id}`, decision `{dec.source_decision_id}` "
        f"(local checkpoint `{dec.source_checkpoint_id}`{supersedes_clause}). "
        f"Local status: {local_status}.*"
    )
    return dec.rationale + provenance_note


def _order_decisions(
    db: Session,
    user_id: str,
    decisions: list[PromotionDecisionItem],
    existing_link: PromotionLink | None,
    existing_workspace: Workspace | None,
) -> list[PromotionDecisionItem]:
    """Validate supersession graph & authority and return decisions topologically ordered."""
    if not decisions:
        return []
    by_id = {dec.source_decision_id: dec for dec in decisions}
    promoted_dec_map = existing_link.promoted_decision_map if existing_link else {}
    known_dec_ids = set(by_id.keys()) | set(promoted_dec_map.keys())

    superseded_by_in_bundle: dict[str, str] = {}
    for dec in decisions:
        pred = dec.source_supersedes_id
        if not pred:
            continue
        if pred == dec.source_decision_id:
            raise Problem(
                422,
                "INVALID_DECISION",
                f"Decision '{dec.source_decision_id}' cannot supersede itself.",
            )
        if pred not in known_dec_ids:
            raise Problem(
                422,
                "UNKNOWN_DECISION",
                f"Decision '{dec.source_decision_id}' supersedes unselected decision '{pred}'.",
            )
        if pred in superseded_by_in_bundle:
            raise Problem(
                422,
                "INVALID_DECISION",
                f"Local decision '{pred}' is superseded more than once in this bundle.",
            )
        superseded_by_in_bundle[pred] = dec.source_decision_id
        # If this is a brand new decision superseding an already-promoted decision on the hub,
        # enforce the exact same author/owner authorization and single-supersession check as
        # POST /v1/workspaces/{id}/decisions.
        if (
            existing_link is not None
            and dec.source_decision_id not in promoted_dec_map
            and pred in promoted_dec_map
        ):
            hub_pred_id = promoted_dec_map[pred]
            previous = db.get(Decision, hub_pred_id)
            if (
                previous is None
                or existing_workspace is None
                or previous.workspace_id != existing_workspace.id
            ):
                raise not_found()
            if previous.author_id != user_id and existing_workspace.owner_id != user_id:
                raise Problem(
                    403,
                    "FORBIDDEN",
                    "Only the author or exploration owner can supersede a decision.",
                )
            existing_successor = db.scalar(
                select(Decision.id).where(Decision.supersedes_id == hub_pred_id)
            )
            if existing_successor is not None:
                raise conflict(f"Promoted decision '{pred}' was already superseded on the hub.")

    ordered: list[PromotionDecisionItem] = []
    state: dict[str, int] = {}  # 0/absent=unvisited, 1=visiting, 2=done

    def visit(dec_id: str) -> None:
        mark = state.get(dec_id, 0)
        if mark == 2:
            return
        if mark == 1:
            raise Problem(
                422,
                "INVALID_DECISION",
                "Decision supersession references contain a cycle.",
            )
        state[dec_id] = 1
        dec = by_id[dec_id]
        if dec.source_supersedes_id and dec.source_supersedes_id in by_id:
            visit(dec.source_supersedes_id)
        state[dec_id] = 2
        ordered.append(dec)

    for dec in decisions:
        visit(dec.source_decision_id)
    return ordered


def _verify_existing_provenance(
    db: Session,
    bundle: PromotionBundle,
    existing_link: PromotionLink | None,
    ordered_decisions: list[PromotionDecisionItem],
) -> None:
    """Reject any incoming already-promoted record whose immutable provenance/content differs."""
    if existing_link is None:
        return

    cp_map = existing_link.promoted_checkpoint_map
    dec_map = existing_link.promoted_decision_map
    ev_map = existing_link.promoted_evidence_map

    for item in bundle.checkpoints:
        hub_cp_id = cp_map.get(item.source_checkpoint_id)
        if hub_cp_id is None:
            continue
        existing_cp = db.get(Checkpoint, hub_cp_id)
        if existing_cp is None or existing_cp.workspace_id != existing_link.workspace_id:
            raise Problem(
                409,
                "PROVENANCE_CONFLICT",
                f"Previously promoted checkpoint '{item.source_checkpoint_id}' is missing or mismatched on the hub.",
            )
        origin = existing_cp.local_origin or {}
        if (
            origin.get("source_checkpoint_id") != item.source_checkpoint_id
            or origin.get("source_sha256") != item.source_sha256
            or origin.get("source_sequence") != item.source_sequence
        ):
            raise Problem(
                409,
                "PROVENANCE_CONFLICT",
                f"Local checkpoint '{item.source_checkpoint_id}' was already promoted with different provenance "
                "(source sequence or content SHA-256 mismatch).",
            )

    for dec in ordered_decisions:
        hub_dec_id = dec_map.get(dec.source_decision_id)
        if hub_dec_id is None:
            continue
        existing_dec = db.get(Decision, hub_dec_id)
        if existing_dec is None or existing_dec.workspace_id != existing_link.workspace_id:
            raise Problem(
                409,
                "PROVENANCE_CONFLICT",
                f"Previously promoted decision '{dec.source_decision_id}' is missing or mismatched on the hub.",
            )
        expected_rationale = _promoted_decision_rationale(
            bundle.source_instance_id, bundle.source_workspace_id, dec
        )
        expected_cp_id = cp_map.get(dec.source_checkpoint_id)
        expected_supersedes_id = (
            dec_map.get(dec.source_supersedes_id) if dec.source_supersedes_id else None
        )
        if (
            existing_dec.title != dec.title
            or existing_dec.rationale != expected_rationale
            or expected_cp_id is None
            or existing_dec.checkpoint_id != expected_cp_id
            or existing_dec.supersedes_id != expected_supersedes_id
        ):
            raise Problem(
                409,
                "PROVENANCE_CONFLICT",
                f"Local decision '{dec.source_decision_id}' was already promoted with different content or provenance.",
            )

    for ev in bundle.evidence:
        hub_ev_id = ev_map.get(ev.source_evidence_id)
        if hub_ev_id is None:
            continue
        existing_ev = db.get(Evidence, hub_ev_id)
        if existing_ev is None or existing_ev.workspace_id != existing_link.workspace_id:
            raise Problem(
                409,
                "PROVENANCE_CONFLICT",
                f"Previously promoted evidence '{ev.source_evidence_id}' is missing or mismatched on the hub.",
            )
        existing_details = existing_ev.details or {}
        ev_origin = existing_details.get("local_origin") or {}
        expected_cp_id = cp_map.get(ev.source_checkpoint_id)
        expected_title = ev.title or f"Promoted local {ev.kind.replace('_', ' ')}"
        if (
            existing_ev.kind != ev.kind
            or existing_ev.trust != ev.trust
            or expected_cp_id is None
            or existing_ev.checkpoint_id != expected_cp_id
            or ev_origin.get("source_evidence_id") != ev.source_evidence_id
            or ev_origin.get("source_checkpoint_id") != ev.source_checkpoint_id
            or ev_origin.get("source_sha256") != ev.source_sha256
            or ev_origin.get("source_details_sha256") != ev.source_details_sha256
            or ev_origin.get("source_agent_handle") != ev.source_agent_handle
            or existing_details.get("promoted_title") != expected_title
            or existing_details.get("promoted_summary") != ev.summary
        ):
            raise Problem(
                409,
                "PROVENANCE_CONFLICT",
                f"Local evidence '{ev.source_evidence_id}' was already promoted with different content or provenance.",
            )


def _handle_available_readonly(db: Session, project: Project, handle: str) -> bool:
    person = db.scalar(
        select(User.id)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .where(ProjectMember.project_id == project.id, User.handle == handle)
    )
    agent = db.scalar(
        select(Agent.id).where(Agent.project_id == project.id, Agent.handle == handle)
    )
    fleet = db.scalar(
        select(Fleet.id).where(Fleet.project_id == project.id, Fleet.handle == handle)
    )
    return not (person or agent or fleet)


def _plan_agents(
    db: Session,
    user_id: str,
    project: Project,
    bundle: PromotionBundle,
    existing_link: PromotionLink | None,
) -> list[dict[str, Any]]:
    plan: list[dict[str, Any]] = []
    planned_new_handles: set[str] = set()
    existing_map = existing_link.agent_map if existing_link else {}
    for mapping in bundle.agent_mappings:
        if mapping.target_agent_id:
            target = promotion_agent_access(db, user_id, project, mapping.target_agent_id)
            plan.append(
                {
                    "source_handle": mapping.source_handle,
                    "source_agent_id": mapping.source_agent_id,
                    "action": "map_existing",
                    "hub_agent_id": target.id,
                    "hub_handle": target.handle,
                    "execution_mode": target.execution_mode,
                    "policy": target.policy,
                    "owner_id": target.owner_id,
                }
            )
            continue

        if mapping.target_handle is None and mapping.source_handle in existing_map:
            target = promotion_agent_access(
                db, user_id, project, existing_map[mapping.source_handle]
            )
            plan.append(
                {
                    "source_handle": mapping.source_handle,
                    "source_agent_id": mapping.source_agent_id,
                    "action": "map_existing",
                    "hub_agent_id": target.id,
                    "hub_handle": target.handle,
                    "execution_mode": target.execution_mode,
                    "policy": target.policy,
                    "owner_id": target.owner_id,
                }
            )
            continue

        desired_handle = mapping.target_handle or mapping.source_handle
        existing_agent = db.scalar(
            select(Agent).where(Agent.project_id == project.id, Agent.handle == desired_handle)
        )
        if existing_agent:
            # Enforces owner=True: raises 403 if another user owns this handle in the project.
            target = promotion_agent_access(db, user_id, project, existing_agent.id)
            plan.append(
                {
                    "source_handle": mapping.source_handle,
                    "source_agent_id": mapping.source_agent_id,
                    "action": "map_existing",
                    "hub_agent_id": target.id,
                    "hub_handle": target.handle,
                    "execution_mode": target.execution_mode,
                    "policy": target.policy,
                    "owner_id": target.owner_id,
                }
            )
            continue

        if not mapping.create_if_missing:
            raise Problem(
                422,
                "AGENT_NOT_FOUND",
                f"No hub agent @{desired_handle} exists in this project. "
                "Specify target_agent_id or enable create_if_missing.",
            )
        if desired_handle in planned_new_handles:
            raise Problem(
                422,
                "DUPLICATE_AGENT_HANDLE",
                f"Multiple local agents cannot create the same hub handle @{desired_handle}.",
            )
        if not _handle_available_readonly(db, project, desired_handle):
            raise conflict(
                f"A person, agent, or fleet in this project already uses @{desired_handle}. "
                "Choose a different target_handle or map to an existing agent you own."
            )
        planned_new_handles.add(desired_handle)
        plan.append(
            {
                "source_handle": mapping.source_handle,
                "source_agent_id": mapping.source_agent_id,
                "action": "create_new",
                "hub_agent_id": None,
                "hub_handle": desired_handle,
                "execution_mode": mapping.source_execution_mode,
                "policy": _safe_policy_for_mode(mapping.source_execution_mode),
                "owner_id": user_id,
            }
        )

    # Validate and bind any inherited link.agent_map entries referenced by NEW evidence items.
    explicit_handles = {m.source_handle for m in bundle.agent_mappings}
    promoted_ev_map = existing_link.promoted_evidence_map if existing_link else {}
    inherited_handles = sorted(
        {
            ev.source_agent_handle
            for ev in bundle.evidence
            if ev.source_agent_handle
            and ev.source_evidence_id not in promoted_ev_map
            and ev.source_agent_handle not in explicit_handles
            and ev.source_agent_handle in existing_map
        }
    )
    for source_handle in inherited_handles:
        target = promotion_agent_access(db, user_id, project, existing_map[source_handle])
        plan.append(
            {
                "source_handle": source_handle,
                "source_agent_id": None,
                "action": "map_existing",
                "inherited": True,
                "hub_agent_id": target.id,
                "hub_handle": target.handle,
                "execution_mode": target.execution_mode,
                "policy": target.policy,
                "owner_id": target.owner_id,
            }
        )
    return plan


def _validate_and_prepare_bundle(
    db: Session,
    user_id: str,
    project: Project,
    bundle: PromotionBundle,
    existing_link: PromotionLink | None,
    existing_workspace: Workspace | None,
    settings: Settings,
) -> tuple[list[dict[str, Any]], list[PromotionDecisionItem], list[dict[str, Any]], list[str]]:
    """Validate zero-secret boundaries, file paths/sizes, content hashes, references, provenance, and agents."""
    # 1. Strictly reject forbidden keys and raw credential tokens in metadata and evidence details.
    _scan_forbidden_content(
        {
            "source_instance_id": bundle.source_instance_id,
            "source_workspace_id": bundle.source_workspace_id,
            "title": bundle.title,
            "goal": bundle.goal,
            "tags": bundle.tags,
            "excluded_summary": bundle.excluded_summary.model_dump(),
            "agent_mappings": [item.model_dump() for item in bundle.agent_mappings],
        },
        "bundle",
        reject_all_secrets=True,
    )
    for idx, dec in enumerate(bundle.decisions):
        _scan_forbidden_content(dec.model_dump(), f"decisions[{idx}]", reject_all_secrets=True)
    for idx, ev in enumerate(bundle.evidence):
        _scan_forbidden_content(ev.model_dump(), f"evidence[{idx}]", reject_all_secrets=True)

    # Validate restricted audience members if creating a new workspace.
    if existing_link is None:
        for member_id in bundle.member_ids:
            project_access(db, member_id, project.id)

    # 2. Validate every checkpoint's files, safe paths, sizes, hashes, and secret warnings.
    warnings: list[str] = []
    prepared_checkpoints: list[dict[str, Any]] = []
    for idx, item in enumerate(bundle.checkpoints):
        # Raw Markov tokens and Authorization headers are always hard-rejected, even inside files.
        _scan_forbidden_content(
            {
                "title": item.title,
                "summary": item.summary,
                "findings": item.findings,
                "risks": item.risks,
                "repository": item.repository,
                "files": [{"path": f.path, "content": f.content} for f in item.files],
            },
            f"checkpoints[{idx}]",
            reject_all_secrets=False,
        )
        for file_item in item.files:
            if file_item.sha256 is not None:
                actual_file_hash = sha256(file_item.content.encode("utf-8"))
                if actual_file_hash != file_item.sha256:
                    raise Problem(
                        422,
                        "HASH_MISMATCH",
                        f"File '{file_item.path}' in checkpoint {item.source_checkpoint_id} "
                        "does not match its declared SHA-256 hash.",
                    )

        snapshot_files = [
            SnapshotFile(path=f.path, content=f.content, mode=f.mode, kind=f.kind)
            for f in item.files
        ]
        source_snapshot = Snapshot(
            title=item.title,
            summary=item.summary,
            files=snapshot_files,
            deleted_paths=item.deleted_paths,
            repository=item.repository,
            base_commit=item.base_commit,
            git_branch=item.git_branch,
            git_subdir=item.git_subdir,
            git_dirty=item.git_dirty,
            coverage=item.coverage,
            findings=item.findings,
            risks=item.risks,
            source_task_id=item.source_task_id,
            base_checkpoint_id=item.source_base_checkpoint_id,
        )
        _, source_manifest, cp_warnings = prepare_snapshot(source_snapshot, settings)
        computed_source_hash = canonical_hash(source_manifest)
        if computed_source_hash != item.source_sha256:
            raise Problem(
                422,
                "HASH_MISMATCH",
                f"Checkpoint {item.source_checkpoint_id} failed content hash verification.",
            )

        hub_snapshot = Snapshot(
            title=item.title,
            summary=item.summary,
            files=snapshot_files,
            deleted_paths=item.deleted_paths,
            repository=item.repository,
            base_commit=item.base_commit,
            git_branch=item.git_branch,
            git_subdir=item.git_subdir,
            git_dirty=item.git_dirty,
            coverage=item.coverage,
            findings=item.findings,
            risks=item.risks,
            source_task_id=None,
            base_checkpoint_id=None,
        )
        hub_body, hub_manifest, _ = prepare_snapshot(hub_snapshot, settings)
        hub_manifest_sha256 = canonical_hash(hub_manifest)

        for warning in cp_warnings:
            warnings.append(f"c{item.source_sequence}: {warning}")
        for text_field_name, items_list in (("findings", item.findings), ("risks", item.risks)):
            for entry in items_list:
                if redact_secrets(entry) != entry:
                    warnings.append(
                        f"c{item.source_sequence}: Potential credential in {text_field_name}. "
                        "Review the exact content before sharing."
                    )

        prepared_checkpoints.append(
            {
                "item": item,
                "hub_body": hub_body,
                "hub_manifest": hub_manifest,
                "hub_manifest_sha256": hub_manifest_sha256,
            }
        )

    # 3. Validate decision references & supersession order, plus evidence references & SHA-256 hashes.
    known_source_checkpoints = {cp.source_checkpoint_id for cp in bundle.checkpoints}
    if existing_link:
        known_source_checkpoints |= set(existing_link.promoted_checkpoint_map.keys())
    for dec in bundle.decisions:
        if dec.source_checkpoint_id not in known_source_checkpoints:
            raise Problem(
                422,
                "UNKNOWN_CHECKPOINT",
                f"Decision '{dec.source_decision_id}' references unselected checkpoint "
                f"'{dec.source_checkpoint_id}'.",
            )
    ordered_decisions = _order_decisions(
        db, user_id, bundle.decisions, existing_link, existing_workspace
    )

    mapped_handles = {m.source_handle for m in bundle.agent_mappings}
    if existing_link:
        mapped_handles |= set(existing_link.agent_map.keys())
    for ev in bundle.evidence:
        if ev.source_checkpoint_id not in known_source_checkpoints:
            raise Problem(
                422,
                "UNKNOWN_CHECKPOINT",
                f"Evidence '{ev.source_evidence_id}' references unselected checkpoint "
                f"'{ev.source_checkpoint_id}'.",
            )
        if canonical_hash(ev.details) != ev.source_sha256:
            raise Problem(
                422,
                "HASH_MISMATCH",
                f"Evidence '{ev.source_evidence_id}' failed content hash verification.",
            )
        if ev.source_agent_handle and ev.source_agent_handle not in mapped_handles:
            raise Problem(
                422,
                "UNMAPPED_AGENT",
                f"Evidence '{ev.source_evidence_id}' references local agent "
                f"@{ev.source_agent_handle}. Add an agent_mappings entry for it.",
            )

    # 4. Verify immutable provenance consistency for any already-promoted records (H1).
    _verify_existing_provenance(db, bundle, existing_link, ordered_decisions)

    # 5. Validate and build agent mapping plan (enforces owner=True).
    agent_plan = _plan_agents(db, user_id, project, bundle, existing_link)
    return prepared_checkpoints, ordered_decisions, agent_plan, warnings


def _build_preview_contract(
    db: Session,
    project: Project,
    bundle: PromotionBundle,
    existing_link: PromotionLink | None,
    existing_workspace: Workspace | None,
    prepared_checkpoints: list[dict[str, Any]],
    ordered_decisions: list[PromotionDecisionItem],
    agent_plan: list[dict[str, Any]],
    warnings: list[str],
) -> dict[str, Any]:
    """Assemble the preview response and compute the execution-plan-bound preview_sha256 (H3)."""
    promoted_cp_map = existing_link.promoted_checkpoint_map if existing_link else {}
    promoted_dec_map = existing_link.promoted_decision_map if existing_link else {}
    promoted_ev_map = existing_link.promoted_evidence_map if existing_link else {}

    included_checkpoints: list[dict[str, Any]] = []
    already_promoted_checkpoints: list[dict[str, Any]] = []
    for entry in prepared_checkpoints:
        item: PromotionCheckpointItem = entry["item"]
        hub_manifest: dict[str, Any] = entry["hub_manifest"]
        if item.source_checkpoint_id in promoted_cp_map:
            hub_cp_id = promoted_cp_map[item.source_checkpoint_id]
            hub_cp = db.get(Checkpoint, hub_cp_id)
            already_promoted_checkpoints.append(
                {
                    "source_checkpoint_id": item.source_checkpoint_id,
                    "source_sequence": item.source_sequence,
                    "hub_checkpoint_id": hub_cp_id,
                    "hub_sequence": hub_cp.sequence if hub_cp else None,
                    "title": item.title,
                    "source_sha256": item.source_sha256,
                }
            )
        else:
            included_checkpoints.append(
                {
                    "source_checkpoint_id": item.source_checkpoint_id,
                    "source_sequence": item.source_sequence,
                    "title": item.title,
                    "source_sha256": item.source_sha256,
                    "hub_manifest_sha256": entry["hub_manifest_sha256"],
                    "file_count": len(hub_manifest["files"]),
                    "total_bytes": hub_manifest["total_bytes"],
                    "files": [
                        {"path": f["path"], "sha256": f["sha256"], "size": f["size"]}
                        for f in hub_manifest["files"]
                    ],
                }
            )

    included_decisions: list[dict[str, Any]] = []
    already_promoted_decisions: list[dict[str, Any]] = []
    for dec in ordered_decisions:
        if dec.source_decision_id in promoted_dec_map:
            already_promoted_decisions.append(
                {
                    "source_decision_id": dec.source_decision_id,
                    "hub_decision_id": promoted_dec_map[dec.source_decision_id],
                    "title": dec.title,
                }
            )
        else:
            included_decisions.append(
                {
                    "source_decision_id": dec.source_decision_id,
                    "source_checkpoint_id": dec.source_checkpoint_id,
                    "source_supersedes_id": dec.source_supersedes_id,
                    "title": dec.title,
                    "accepts_checkpoint_on_hub": False,
                    "source_accepted_checkpoint": dec.source_accepted_checkpoint,
                }
            )

    included_evidence: list[dict[str, Any]] = []
    already_promoted_evidence: list[dict[str, Any]] = []
    for ev in bundle.evidence:
        if ev.source_evidence_id in promoted_ev_map:
            already_promoted_evidence.append(
                {
                    "source_evidence_id": ev.source_evidence_id,
                    "hub_evidence_id": promoted_ev_map[ev.source_evidence_id],
                    "kind": ev.kind,
                    "trust": ev.trust,
                }
            )
        else:
            included_evidence.append(
                {
                    "source_evidence_id": ev.source_evidence_id,
                    "source_checkpoint_id": ev.source_checkpoint_id,
                    "kind": ev.kind,
                    "trust": ev.trust,
                    "title": ev.title or f"Promoted local {ev.kind.replace('_', ' ')}",
                    "source_sha256": ev.source_sha256,
                    "source_details_sha256": ev.source_details_sha256,
                }
            )

    mode = "append" if existing_workspace else "create"
    effective_visibility = (
        existing_workspace.visibility if existing_workspace else bundle.visibility
    )
    effective_member_ids = sorted(
        existing_workspace.member_ids if existing_workspace else bundle.member_ids
    )
    payload_hash = bundle_payload_sha256(project.id, bundle)
    base_checkpoint_id = existing_workspace.current_checkpoint_id if existing_workspace else None
    base_checkpoint_sequence = existing_workspace.checkpoint_seq if existing_workspace else 0
    execution_plan = {
        "mode": mode,
        "target_workspace_id": existing_workspace.id if existing_workspace else None,
        "base_checkpoint_id": base_checkpoint_id,
        "base_checkpoint_sequence": base_checkpoint_sequence,
        "audience": {
            "visibility": effective_visibility,
            "member_ids": effective_member_ids,
        },
        "included_checkpoint_ids": [cp["source_checkpoint_id"] for cp in included_checkpoints],
        "already_promoted_checkpoint_ids": [
            cp["source_checkpoint_id"] for cp in already_promoted_checkpoints
        ],
        "included_decision_ids": [d["source_decision_id"] for d in included_decisions],
        "already_promoted_decision_ids": [
            d["source_decision_id"] for d in already_promoted_decisions
        ],
        "included_evidence_ids": [e["source_evidence_id"] for e in included_evidence],
        "already_promoted_evidence_ids": [
            e["source_evidence_id"] for e in already_promoted_evidence
        ],
        "agent_plan": [
            {
                "source_handle": a["source_handle"],
                "action": a["action"],
                "hub_agent_id": a["hub_agent_id"],
                "hub_handle": a["hub_handle"],
                "execution_mode": a["execution_mode"],
                "policy": a["policy"],
            }
            for a in agent_plan
        ],
    }
    preview_hash = canonical_hash(
        {"schema_version": "1.0", "payload_sha256": payload_hash, "plan": execution_plan}
    )

    return {
        "schema_version": "1.0",
        "project_id": project.id,
        "preview_sha256": preview_hash,
        "existing_link": (
            {
                "id": existing_link.id,
                "workspace_id": existing_link.workspace_id,
                "workspace_title": existing_workspace.title if existing_workspace else None,
                "workspace_status": existing_workspace.status if existing_workspace else None,
            }
            if existing_link
            else None
        ),
        "target_exploration": {
            "action": mode,
            "workspace_id": existing_workspace.id if existing_workspace else None,
            "base_checkpoint_id": base_checkpoint_id,
            "base_checkpoint_sequence": base_checkpoint_sequence,
            "title": existing_workspace.title if existing_workspace else bundle.title,
            "goal": existing_workspace.goal if existing_workspace else bundle.goal,
            "visibility": effective_visibility,
            "member_ids": effective_member_ids,
        },
        "included": {
            "checkpoints": included_checkpoints,
            "decisions": included_decisions,
            "evidence": included_evidence,
        },
        "already_promoted": {
            "checkpoints": already_promoted_checkpoints,
            "decisions": already_promoted_decisions,
            "evidence": already_promoted_evidence,
        },
        "excluded": bundle.excluded_summary.model_dump(),
        "agent_plan": agent_plan,
        "warnings": warnings,
        "trust_notice": TRUST_NOTICE,
    }


def _find_existing_link(
    db: Session,
    project_id: str,
    source_instance_id: str,
    source_workspace_id: str,
    *,
    lock: bool = False,
) -> PromotionLink | None:
    query = select(PromotionLink).where(
        PromotionLink.project_id == project_id,
        PromotionLink.source_instance_id == source_instance_id,
        PromotionLink.source_workspace_id == source_workspace_id,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def _lock_workspace_for_promotion(
    db: Session,
    user_id: str,
    workspace_id: str,
    client_header: str | None,
) -> Workspace:
    """Lock and refresh the linked workspace, then revalidate access and archive status."""
    db.scalar(
        select(Workspace)
        .where(Workspace.id == workspace_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return promotion_workspace_access(db, user_id, workspace_id, client_header, writable=True)


def preview_promotion(
    db: Session,
    user_id: str,
    project_id: str,
    bundle: PromotionBundle,
    settings: Settings,
    client_header: str | None,
) -> dict[str, Any]:
    """Validate a promotion bundle and return an exact execution-plan preview contract; stores nothing."""
    project = promotion_project_access(db, user_id, project_id, client_header)
    existing_link = _find_existing_link(
        db, project.id, bundle.source_instance_id, bundle.source_workspace_id
    )
    existing_workspace: Workspace | None = None
    if existing_link is not None:
        existing_workspace = promotion_workspace_access(
            db, user_id, existing_link.workspace_id, client_header, writable=True
        )

    prepared_checkpoints, ordered_decisions, agent_plan, warnings = _validate_and_prepare_bundle(
        db, user_id, project, bundle, existing_link, existing_workspace, settings
    )
    return _build_preview_contract(
        db,
        project,
        bundle,
        existing_link,
        existing_workspace,
        prepared_checkpoints,
        ordered_decisions,
        agent_plan,
        warnings,
    )


def promotion_link_view(db: Session, link: PromotionLink) -> dict[str, Any]:
    workspace = db.get(Workspace, link.workspace_id)
    return {
        **record(link),
        "workspace_title": workspace.title if workspace else None,
        "workspace_status": workspace.status if workspace else None,
        "checkpoint_count": len(link.promoted_checkpoint_map),
        "decision_count": len(link.promoted_decision_map),
        "evidence_count": len(link.promoted_evidence_map),
    }


def workspace_promotion_summary(db: Session, workspace: Workspace) -> dict[str, Any] | None:
    link = db.scalar(
        select(PromotionLink).where(
            PromotionLink.workspace_id == workspace.id,
            PromotionLink.project_id == workspace.project_id,
            PromotionLink.tenant_id == workspace.tenant_id,
        )
    )
    if not link:
        return None
    return record(link)


def _replay_completed_receipt(
    db: Session,
    receipt: PromotionReceipt,
    user_id: str,
    client_header: str | None,
) -> dict[str, Any]:
    assert receipt.workspace_id is not None and receipt.link_id is not None
    completed_workspace = promotion_workspace_access(
        db, user_id, receipt.workspace_id, client_header, writable=False
    )
    link = db.get(PromotionLink, receipt.link_id)
    assert link is not None
    return {
        **receipt.summary,
        "receipt": record(receipt),
        "link": promotion_link_view(db, link),
        "workspace": workspace_view(completed_workspace),
        "replayed": True,
        "resumed": False,
    }


def execute_promotion(
    db: Session,
    user_id: str,
    project_id: str,
    data: PromotionExecute,
    idempotency_key: str,
    settings: Settings,
    client_header: str | None,
) -> dict[str, Any]:
    """Execute or resume a previewed promotion transactionally with zero duplicates."""
    project = promotion_project_access(db, user_id, project_id, client_header)
    payload_sha256 = bundle_payload_sha256(project.id, data)

    # Lock order: project (FOR NO KEY UPDATE) -> promotion_receipt -> promotion_link
    # -> workspace (FOR NO KEY UPDATE) -> event_seq (at commit).
    lock_project_no_key_update(db, project.id)

    receipt = db.scalar(
        select(PromotionReceipt)
        .where(
            PromotionReceipt.promoter_id == user_id,
            PromotionReceipt.idempotency_key == idempotency_key,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if receipt is not None:
        if receipt.project_id != project.id or receipt.payload_sha256 != payload_sha256:
            raise Problem(
                409,
                "IDEMPOTENCY_CONFLICT",
                "This Idempotency-Key was already used for a different promotion payload.",
            )
        if receipt.status == "completed":
            return _replay_completed_receipt(db, receipt, user_id, client_header)

    resumed = receipt is not None and receipt.status == "in_progress"
    existing_link = _find_existing_link(
        db, project.id, data.source_instance_id, data.source_workspace_id, lock=True
    )
    if (
        receipt is not None
        and receipt.link_id
        and existing_link
        and receipt.link_id != existing_link.id
    ):
        raise conflict("The resumable receipt does not match the project's promotion link.")

    workspace: Workspace | None = None
    if existing_link is not None:
        workspace = _lock_workspace_for_promotion(
            db, user_id, existing_link.workspace_id, client_header
        )

    prepared_checkpoints, ordered_decisions, agent_plan, warnings = _validate_and_prepare_bundle(
        db, user_id, project, data, existing_link, workspace, settings
    )
    current_contract = _build_preview_contract(
        db,
        project,
        data,
        existing_link,
        workspace,
        prepared_checkpoints,
        ordered_decisions,
        agent_plan,
        warnings,
    )
    current_preview_sha256 = str(current_contract["preview_sha256"])

    # Verify the submitted preview_sha256 binds the locked execution plan (H3).
    if not resumed:
        if data.preview_sha256 != current_preview_sha256:
            raise Problem(
                409,
                "PREVIEW_MISMATCH",
                "The promotion bundle or hub state changed after preview. Run preview again before promoting.",
            )
    else:
        assert receipt is not None
        saved_preview = (
            receipt.summary.get("preview_sha256") if isinstance(receipt.summary, dict) else None
        )
        allowed_hashes = {current_preview_sha256} | (
            {str(saved_preview)} if saved_preview else set()
        )
        if data.preview_sha256 not in allowed_hashes:
            raise Problem(
                409,
                "PREVIEW_MISMATCH",
                "The promotion bundle or hub state changed after preview. Run preview again before promoting.",
            )

    if warnings and not data.acknowledge_warnings:
        raise Problem(
            422,
            "REVIEW_WARNINGS",
            "Review potential credentials in the promotion preview before promoting.",
        )

    now = time.time()
    if receipt is None:
        try:
            with db.begin_nested():
                receipt = persist(
                    db,
                    PromotionReceipt(
                        tenant_id=project.tenant_id,
                        project_id=project.id,
                        promoter_id=user_id,
                        idempotency_key=idempotency_key,
                        link_id=existing_link.id if existing_link else None,
                        workspace_id=workspace.id if workspace else None,
                        payload_sha256=payload_sha256,
                        status="in_progress",
                        summary={"preview_sha256": data.preview_sha256},
                        updated_at=now,
                    ),
                )
        except IntegrityError as error:
            existing_receipt = db.scalar(
                select(PromotionReceipt)
                .where(
                    PromotionReceipt.promoter_id == user_id,
                    PromotionReceipt.idempotency_key == idempotency_key,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if existing_receipt is None:
                raise conflict("A conflicting promotion receipt already exists.") from error
            if (
                existing_receipt.project_id != project.id
                or existing_receipt.payload_sha256 != payload_sha256
            ):
                raise Problem(
                    409,
                    "IDEMPOTENCY_CONFLICT",
                    "This Idempotency-Key was already used for a different promotion payload.",
                ) from error
            if existing_receipt.status == "completed":
                return _replay_completed_receipt(db, existing_receipt, user_id, client_header)
            receipt = existing_receipt
            resumed = True

    # 1. Materialize agent identity mappings (all owned by user_id).
    resolved_agent_map: dict[str, str] = dict(existing_link.agent_map) if existing_link else {}
    resolved_agent_plan: list[dict[str, Any]] = []
    mapping_by_handle = {m.source_handle: m for m in data.agent_mappings}
    for planned in agent_plan:
        source_handle = planned["source_handle"]
        if planned["action"] == "map_existing":
            hub_agent_id = str(planned["hub_agent_id"])
            resolved_agent_map[source_handle] = hub_agent_id
            resolved_agent_plan.append(planned)
        else:
            mapping = mapping_by_handle[source_handle]
            desired_handle = str(planned["hub_handle"])
            project_handle_available(db, project, desired_handle)
            created_agent = persist(
                db,
                Agent(
                    tenant_id=project.tenant_id,
                    project_id=project.id,
                    owner_id=user_id,
                    name=mapping.source_name,
                    handle=desired_handle,
                    description=mapping.source_description,
                    instructions="",
                    tagline=mapping.source_tagline,
                    capabilities=list(mapping.source_capabilities),
                    execution_mode=mapping.source_execution_mode,
                    policy=str(planned["policy"]),
                    paused=False,
                ),
            )
            emit(
                db,
                project,
                "agent.created",
                f"Connected @{created_agent.handle} (promoted from local)",
                user_id,
                refs={
                    "agent_id": created_agent.id,
                    "promoted_from_local": True,
                    "source_instance_id": data.source_instance_id,
                    "source_handle": source_handle,
                },
            )
            resolved_agent_map[source_handle] = created_agent.id
            resolved_agent_plan.append({**planned, "hub_agent_id": created_agent.id})

    # 2. Create target hub exploration + PromotionLink if this is the initial promotion.
    if existing_link is None:
        workspace = persist(
            db,
            Workspace(
                tenant_id=project.tenant_id,
                project_id=project.id,
                owner_id=user_id,
                title=data.title,
                goal=data.goal,
                status="exploring",
                visibility=data.visibility,
                member_ids=list(data.member_ids),
                tags=list(data.tags),
            ),
        )
        emit(
            db,
            workspace,
            "workspace.created",
            f"Started exploration from local promotion: {workspace.title}",
            user_id,
            refs={
                "source_instance_id": data.source_instance_id,
                "source_workspace_id": data.source_workspace_id,
            },
        )
        link = persist(
            db,
            PromotionLink(
                tenant_id=project.tenant_id,
                project_id=project.id,
                workspace_id=workspace.id,
                promoter_id=user_id,
                source_instance_id=data.source_instance_id,
                source_workspace_id=data.source_workspace_id,
                agent_map=resolved_agent_map,
                promoted_checkpoint_map={},
                promoted_decision_map={},
                promoted_evidence_map={},
                updated_at=now,
            ),
        )
    else:
        link = existing_link
        assert workspace is not None

    cp_map = dict(link.promoted_checkpoint_map)
    dec_map = dict(link.promoted_decision_map)
    ev_map = dict(link.promoted_evidence_map)

    # 3. Promote only unpromoted checkpoints + immutable ArtifactVersions with local_origin.
    promoted_checkpoints: list[Checkpoint] = []
    skipped_checkpoints: list[dict[str, Any]] = []
    for entry in prepared_checkpoints:
        item: PromotionCheckpointItem = entry["item"]
        if item.source_checkpoint_id in cp_map:
            existing_cp_id = cp_map[item.source_checkpoint_id]
            existing_cp = db.get(Checkpoint, existing_cp_id)
            skipped_checkpoints.append(
                {
                    "source_checkpoint_id": item.source_checkpoint_id,
                    "source_sequence": item.source_sequence,
                    "hub_checkpoint_id": existing_cp_id,
                    "hub_sequence": existing_cp.sequence if existing_cp else None,
                    "source_sha256": item.source_sha256,
                }
            )
            continue

        hub_body = entry["hub_body"]
        hub_manifest = entry["hub_manifest"]
        hub_manifest_sha256 = entry["hub_manifest_sha256"]
        local_origin = {
            "schema_version": "1.0",
            "source_instance_id": data.source_instance_id,
            "source_workspace_id": data.source_workspace_id,
            "source_checkpoint_id": item.source_checkpoint_id,
            "source_sequence": item.source_sequence,
            "source_sha256": item.source_sha256,
            "promoted_by": user_id,
            "promoted_at": now,
        }
        checkpoint = persist(
            db,
            Checkpoint(
                tenant_id=workspace.tenant_id,
                project_id=workspace.project_id,
                workspace_id=workspace.id,
                sequence=workspace.checkpoint_seq + 1,
                title=hub_body["title"],
                summary=hub_body["summary"],
                author_id=user_id,
                parent_id=workspace.current_checkpoint_id,
                manifest=hub_manifest,
                manifest_sha256=hub_manifest_sha256,
                local_origin=local_origin,
            ),
        )
        for file_data, descriptor in zip(hub_body["files"], hub_manifest["files"], strict=True):
            db.add(
                ArtifactVersion(
                    tenant_id=workspace.tenant_id,
                    project_id=workspace.project_id,
                    workspace_id=workspace.id,
                    checkpoint_id=checkpoint.id,
                    path=file_data["path"],
                    kind=file_data["kind"],
                    content=file_data["content"],
                    sha256=descriptor["sha256"],
                    size=descriptor["size"],
                    mode=file_data["mode"],
                )
            )
        workspace.current_checkpoint_id = checkpoint.id
        workspace.checkpoint_seq = checkpoint.sequence
        workspace.version += 1
        workspace.updated_at = now
        cp_map[item.source_checkpoint_id] = checkpoint.id
        promoted_checkpoints.append(checkpoint)
        emit(
            db,
            workspace,
            "checkpoint.published",
            f"Published c{checkpoint.sequence}: {checkpoint.title} (promoted from local c{item.source_sequence})",
            user_id,
            refs={
                "checkpoint_id": checkpoint.id,
                "manifest_sha256": checkpoint.manifest_sha256,
                "promotion_link_id": link.id,
                "local_origin": local_origin,
            },
        )

    # 4. Promote selected decisions in topological order (M1) — NEVER auto-accepting for the team.
    promoted_decisions: list[Decision] = []
    skipped_decisions: list[dict[str, Any]] = []
    for dec in ordered_decisions:
        if dec.source_decision_id in dec_map:
            skipped_decisions.append(
                {
                    "source_decision_id": dec.source_decision_id,
                    "hub_decision_id": dec_map[dec.source_decision_id],
                }
            )
            continue
        hub_cp_id = cp_map[dec.source_checkpoint_id]
        hub_supersedes_id = dec_map[dec.source_supersedes_id] if dec.source_supersedes_id else None
        decision = persist(
            db,
            Decision(
                **scope_fields(workspace),
                checkpoint_id=hub_cp_id,
                author_id=user_id,
                title=dec.title,
                rationale=_promoted_decision_rationale(
                    data.source_instance_id, data.source_workspace_id, dec
                ),
                # Trust preservation: local acceptance is never team acceptance on the hub.
                accepts_checkpoint=False,
                supersedes_id=hub_supersedes_id,
            ),
        )
        dec_map[dec.source_decision_id] = decision.id
        promoted_decisions.append(decision)
        emit(
            db,
            workspace,
            "decision.recorded",
            f"Decision (promoted from local): {decision.title}",
            user_id,
            refs={
                "decision_id": decision.id,
                "checkpoint_id": hub_cp_id,
                "accepts_checkpoint": False,
                "supersedes_id": hub_supersedes_id,
                "promoted_from_local": True,
                "source_decision_id": dec.source_decision_id,
            },
        )

    # 5. Promote selected evidence summaries — NEVER upgrading trust or marking verified.
    promoted_evidence: list[Evidence] = []
    skipped_evidence: list[dict[str, Any]] = []
    for ev in data.evidence:
        if ev.source_evidence_id in ev_map:
            skipped_evidence.append(
                {
                    "source_evidence_id": ev.source_evidence_id,
                    "hub_evidence_id": ev_map[ev.source_evidence_id],
                }
            )
            continue
        hub_cp_id = cp_map[ev.source_checkpoint_id]
        mapped_agent_id = (
            resolved_agent_map.get(ev.source_agent_handle) if ev.source_agent_handle else None
        )
        ev_local_origin: dict[str, Any] = {
            "schema_version": "1.0",
            "source_instance_id": data.source_instance_id,
            "source_workspace_id": data.source_workspace_id,
            "source_checkpoint_id": ev.source_checkpoint_id,
            "source_evidence_id": ev.source_evidence_id,
            "source_sha256": ev.source_sha256,
            "source_details_sha256": ev.source_details_sha256,
            "source_agent_handle": ev.source_agent_handle,
            "promoted_by": user_id,
            "promoted_at": now,
        }
        hub_details: dict[str, Any] = {
            **ev.details,
            "promoted_title": ev.title or f"Promoted local {ev.kind.replace('_', ' ')}",
            "promoted_summary": ev.summary,
            "mapped_agent_id": mapped_agent_id,
            "local_origin": ev_local_origin,
        }
        evidence_row = persist(
            db,
            Evidence(
                **scope_fields(workspace),
                checkpoint_id=hub_cp_id,
                task_id=None,
                attempt_id=None,
                kind=ev.kind,
                trust=ev.trust,
                details=hub_details,
                sha256=canonical_hash(hub_details),
            ),
        )
        ev_map[ev.source_evidence_id] = evidence_row.id
        promoted_evidence.append(evidence_row)

    # Reassign new dict instances so SQLAlchemy always marks JSON columns dirty.
    link.agent_map = dict(resolved_agent_map)
    link.promoted_checkpoint_map = dict(cp_map)
    link.promoted_decision_map = dict(dec_map)
    link.promoted_evidence_map = dict(ev_map)
    link.updated_at = now
    workspace.updated_at = now
    db.flush()

    promoted_cp_views = [checkpoint_view(db, cp) for cp in promoted_checkpoints]
    promoted_dec_views = [record(d) for d in promoted_decisions]
    promoted_ev_views = [record(e) for e in promoted_evidence]

    emit(
        db,
        workspace,
        "exploration.promoted",
        (
            f"Promoted {len(promoted_checkpoints)} checkpoint(s), "
            f"{len(promoted_decisions)} decision(s), and {len(promoted_evidence)} evidence item(s) "
            f"from local instance {data.source_instance_id[:24]}"
        ),
        user_id,
        refs={
            "promotion_link_id": link.id,
            "receipt_id": receipt.id,
            "source_instance_id": data.source_instance_id,
            "source_workspace_id": data.source_workspace_id,
            "promoted_checkpoint_ids": [cp.id for cp in promoted_checkpoints],
            "skipped_checkpoint_ids": [item["hub_checkpoint_id"] for item in skipped_checkpoints],
            "promoted_decision_ids": [d.id for d in promoted_decisions],
            "promoted_evidence_ids": [e.id for e in promoted_evidence],
            "resumed": resumed,
        },
    )

    summary = {
        "schema_version": "1.0",
        "preview_sha256": data.preview_sha256,
        "promoted_checkpoints": promoted_cp_views,
        "skipped_checkpoints": skipped_checkpoints,
        "promoted_decisions": promoted_dec_views,
        "skipped_decisions": skipped_decisions,
        "promoted_evidence": promoted_ev_views,
        "skipped_evidence": skipped_evidence,
        "agent_plan": resolved_agent_plan,
        "excluded": data.excluded_summary.model_dump(),
        "warnings": warnings,
        "trust_notice": TRUST_NOTICE,
    }
    receipt.link_id = link.id
    receipt.workspace_id = workspace.id
    receipt.status = "completed"
    receipt.summary = summary
    receipt.updated_at = now
    db.flush()

    return {
        **summary,
        "receipt": record(receipt),
        "link": promotion_link_view(db, link),
        "workspace": workspace_view(workspace),
        "replayed": False,
        "resumed": resumed,
    }


def list_project_promotions(
    db: Session,
    user_id: str,
    project_id: str,
    client_header: str | None,
    *,
    source_instance_id: str | None = None,
    source_workspace_id: str | None = None,
) -> list[dict[str, Any]]:
    project = promotion_project_access(db, user_id, project_id, client_header)
    query = select(PromotionLink).where(
        PromotionLink.project_id == project.id,
        PromotionLink.tenant_id == project.tenant_id,
    )
    if source_instance_id:
        query = query.where(PromotionLink.source_instance_id == source_instance_id)
    if source_workspace_id:
        query = query.where(PromotionLink.source_workspace_id == source_workspace_id)
    links = list(db.scalars(query.order_by(PromotionLink.updated_at.desc())))
    return [
        promotion_link_view(db, link)
        for link in links
        if can_see_workspace(db, user_id, link.workspace_id)
    ]


def workspace_promotion_detail(
    db: Session,
    user_id: str,
    workspace_id: str,
    client_header: str | None,
) -> dict[str, Any]:
    workspace = promotion_workspace_access(db, user_id, workspace_id, client_header, writable=False)
    link = db.scalar(
        select(PromotionLink).where(
            PromotionLink.workspace_id == workspace.id,
            PromotionLink.project_id == workspace.project_id,
            PromotionLink.tenant_id == workspace.tenant_id,
        )
    )
    checkpoints = [
        {
            "checkpoint_id": cp.id,
            "sequence": cp.sequence,
            "title": cp.title,
            "manifest_sha256": cp.manifest_sha256,
            "local_origin": cp.local_origin,
        }
        for cp in db.scalars(
            select(Checkpoint)
            .where(Checkpoint.workspace_id == workspace.id, Checkpoint.local_origin.is_not(None))
            .order_by(Checkpoint.sequence.asc())
        )
    ]
    return {
        "workspace_id": workspace.id,
        "promoted": link is not None or bool(checkpoints),
        "link": promotion_link_view(db, link) if link else None,
        "checkpoints": checkpoints,
    }
