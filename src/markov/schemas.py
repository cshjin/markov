import json
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)

from markov.acp_contract import (
    ACP_MAX_EVIDENCE_BYTES,
    ACP_MAX_FILE_BYTES,
    ACP_MAX_FILE_PATH_CHARS,
    ACP_MAX_FILES,
    ACP_MAX_TOTAL_FILE_BYTES,
    has_forbidden_acp_switch,
    is_markov_env_name,
    validate_json_depth,
    validate_write_pattern,
)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Handle = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{1,31}$")]
ParentMessageId = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
AcpProfileName = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,39}$")]
EnvVarName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AcceptanceCriteriaInput(Input):
    acceptance_criteria: list[
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    ] = Field(default_factory=list, max_length=12)

    @field_validator("acceptance_criteria")
    @classmethod
    def distinct_criteria(cls, value: list[str]) -> list[str]:
        normalized = {" ".join(item.split()).casefold() for item in value}
        if len(normalized) != len(value):
            raise ValueError("Acceptance criteria must be distinct")
        return value


class Register(Input):
    email: EmailStr
    password: str = Field(min_length=10, max_length=256)
    name: Name
    handle: Handle
    team_name: Name = "My team"


class Login(Input):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class DemoLogin(Input):
    persona: Literal["john", "jane"] = "john"


class TokenCreate(Input):
    name: Name = "CLI / desktop"
    days: int = Field(default=30, ge=1, le=90)


class DeviceStart(Input):
    name: Name = "Markov CLI"


class DeviceApprove(Input):
    user_code: str = Field(min_length=8, max_length=12)


class DevicePoll(Input):
    device_code: str = Field(min_length=20, max_length=100)


class ProjectCreate(Input):
    tenant_id: str
    name: Name
    description: str = Field(default="", max_length=4000)
    repository: str = Field(default="", max_length=500)
    color: Literal["sage", "blue", "amber", "lavender"] = "sage"


class OnboardingVisibility(Input):
    hidden: bool


class InviteCreate(Input):
    email: EmailStr | None = None


class InviteAccept(Input):
    token: str = Field(min_length=20, max_length=100)


class WorkspaceCreate(Input):
    title: Title
    goal: Body
    visibility: Literal["project", "restricted"] = "project"
    member_ids: list[str] = Field(default_factory=list, max_length=100)
    tags: list[Annotated[str, StringConstraints(max_length=30)]] = Field(
        default_factory=list, max_length=6
    )


class WorkspaceUpdate(Input):
    title: Title | None = None
    goal: Body | None = None
    status: Literal["exploring", "review", "accepted", "archived"] | None = None
    visibility: Literal["project", "restricted"] | None = None
    member_ids: list[str] | None = Field(default=None, max_length=100)


class GitBindingUpdate(Input):
    clear: bool = False
    repo_url: str | None = Field(default=None, max_length=500)
    branch: str | None = Field(default=None, max_length=200)
    commit: str | None = Field(default=None, max_length=64)
    subdir: str | None = Field(default=None, max_length=300)


Capability = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=2,
        max_length=40,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9 _./+&-]*$",
    ),
]


AgentPolicy = Literal["auto", "owner_only", "manual"]
AgentOperation = Literal["analyze", "experiment", "acp_read", "acp_execute"]
ContextSharingMode = Literal["shared_only", "owner_approved_excerpt"]
SessionRuntimeKind = Literal["opencode", "acp", "cli"]


class AgentBoundaries(Input):
    """First-class server-enforced execution and collaboration boundaries for an agent."""

    allowed_operations: list[AgentOperation] | None = Field(default=None, max_length=4)
    max_output_tokens: StrictInt | None = Field(default=None, ge=256, le=32768)
    max_runtime_seconds: StrictInt | None = Field(default=None, ge=15, le=1800)
    allow_secondary_seats: bool = True
    allow_section_edits: bool = True
    allow_standing_requests: bool = True
    allow_external_network: bool = False
    allowed_paths: list[str] | None = Field(default=None, max_length=30)
    scope_note: str | None = Field(default=None, max_length=500)

    @field_validator("allowed_operations")
    @classmethod
    def valid_allowed_operations(
        cls, value: list[AgentOperation] | None
    ) -> list[AgentOperation] | None:
        if value is None:
            return None
        deduped = list(dict.fromkeys(value))
        if not deduped:
            raise ValueError(
                "Specify at least one allowed operation, or omit allowed_operations for defaults."
            )
        return deduped

    @field_validator("allowed_paths")
    @classmethod
    def valid_allowed_paths(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in value:
            pattern = validate_write_pattern(raw.strip())
            if pattern not in seen:
                seen.add(pattern)
                cleaned.append(pattern)
        if not cleaned:
            raise ValueError(
                "Specify at least one path glob pattern, or omit allowed_paths to allow all paths."
            )
        return cleaned

    @field_validator("scope_note")
    @classmethod
    def clean_scope_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("scope_note cannot contain NUL characters.")
        trimmed = value.strip()
        if not trimmed:
            return None
        from markov.snapshots import redact_secrets

        return redact_secrets(trimmed)[:500]


class SessionBridgeCreate(Input):
    """Owner or bound runner registration of a live local runtime session label.

    Never accepts filesystem paths, URLs, credentials, or private conversation logs.
    """

    runtime_kind: SessionRuntimeKind = "opencode"
    session_ref: str = Field(min_length=1, max_length=160)
    session_title: str = Field(default="", max_length=200)
    runner_id: str | None = Field(default=None, min_length=1, max_length=64)
    workspace_id: str | None = Field(default=None, min_length=1, max_length=64)
    context_sharing_default: ContextSharingMode = "shared_only"

    @field_validator("session_ref")
    @classmethod
    def opaque_session_ref(cls, value: str) -> str:
        import re

        cleaned = value.strip()
        if not cleaned:
            raise ValueError("session_ref must be a non-empty opaque session identifier.")
        if any(char in cleaned for char in ("\x00", "\n", "\r", "/", "\\")):
            raise ValueError(
                "session_ref must be an opaque local session identifier, never a filesystem path or URL."
            )
        if (
            cleaned.startswith("~")
            or ".." in cleaned
            or "://" in cleaned
            or re.match(r"^[A-Za-z]:", cleaned)
        ):
            raise ValueError(
                "session_ref must be an opaque local session identifier, never a filesystem path or URL."
            )
        from markov.snapshots import redact_secrets

        if redact_secrets(cleaned) != cleaned or re.search(
            r"(?i)\b(?:bearer|basic)\s+\S+", cleaned
        ):
            raise ValueError("session_ref cannot contain credentials or tokens.")
        return cleaned

    @field_validator("session_title")
    @classmethod
    def clean_session_title(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("session_title cannot contain NUL characters.")
        collapsed = " ".join(value.split()).strip()
        if not collapsed:
            return ""
        from markov.snapshots import redact_secrets

        return redact_secrets(collapsed)[:200]


class AgentCreate(Input):
    project_id: str
    name: Name
    handle: Handle
    description: str = Field(default="", max_length=2000)
    instructions: str = Field(default="", max_length=6000)
    execution_mode: Literal["hosted", "connector", "opencode", "acp"] = "hosted"
    model_profile: str | None = Field(default=None, max_length=64)
    policy: AgentPolicy = "auto"
    boundaries: AgentBoundaries | None = None
    tagline: str = Field(default="", max_length=140)
    capabilities: list[Capability] = Field(default_factory=list, max_length=8)

    @field_validator("capabilities")
    @classmethod
    def normalize_capabilities(cls, value: list[str]) -> list[str]:
        normalized = []
        seen = set()
        for item in value:
            cleaned = " ".join(item.split()).strip()
            key = cleaned.casefold()
            if key in seen:
                raise ValueError("Capabilities must be distinct")
            seen.add(key)
            normalized.append(cleaned)
        return normalized


class AgentUpdate(Input):
    name: Name | None = None
    description: str | None = Field(default=None, max_length=2000)
    instructions: str | None = Field(default=None, max_length=6000)
    model_profile: str | None = Field(default=None, max_length=64)
    policy: AgentPolicy | None = None
    boundaries: AgentBoundaries | None = None
    paused: bool | None = None
    tagline: str | None = Field(default=None, max_length=140)
    capabilities: list[Capability] | None = Field(default=None, max_length=8)

    @field_validator("capabilities")
    @classmethod
    def normalize_capabilities(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return value
        normalized = []
        seen = set()
        for item in value:
            cleaned = " ".join(item.split()).strip()
            key = cleaned.casefold()
            if key in seen:
                raise ValueError("Capabilities must be distinct")
            seen.add(key)
            normalized.append(cleaned)
        return normalized


class AgentSuspendRequest(Input):
    reason: Reason
    revoke_runners: bool = True
    cancel_active_tasks: bool = True
    pause_standing_requests: bool = True

    @field_validator("reason")
    @classmethod
    def no_nul_reason(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Reason cannot contain NUL characters.")
        return value


class AgentSuspendReceipt(BaseModel):
    agent: dict[str, Any]
    reason: str
    revoked_runners: int
    cancelled_tasks: int
    cancellation_requested_tasks: int
    paused_standing_requests: int
    event_id: str


class ProjectKillSwitchRequest(Input):
    reason: Reason
    revoke_runners: bool = True
    cancel_active_tasks: bool = True
    pause_standing_requests: bool = True
    pause_pairings: bool = True

    @field_validator("reason")
    @classmethod
    def no_nul_reason(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Reason cannot contain NUL characters.")
        return value


class ProjectKillSwitchReceipt(BaseModel):
    project_id: str
    reason: str
    paused_agents: int
    revoked_runners: int
    cancelled_tasks: int
    cancellation_requested_tasks: int
    paused_standing_requests: int
    paused_pairings: int
    event_id: str


class FleetPoolPolicy(Input):
    mode: Literal["checkpoint_scoped"] = "checkpoint_scoped"
    include_kinds: list[Literal["document", "code", "log", "data"]] = Field(
        default=["document"], max_length=4
    )
    max_pool_items: int = Field(default=20, ge=1, le=100)
    max_pool_chars: int = Field(default=40000, ge=1, le=200000)


class FleetPolicy(Input):
    auto_accept_analysis: bool = True
    # Recipe execution always requires exact owner approval in this release.
    auto_accept_experiment: Literal[False] = False
    require_approval_for: list[Literal["analysis", "experiment"]] = Field(
        default=["experiment"], max_length=2
    )
    max_delegation_depth: int = Field(default=1, ge=0, le=1)
    max_fleet_tasks_per_checkpoint: int = Field(default=20, ge=1, le=200)
    context_pool: FleetPoolPolicy = Field(default_factory=FleetPoolPolicy)


class FleetCreate(Input):
    project_id: str
    handle: Handle
    name: Name
    description: str = Field(default="", max_length=2000)
    delegation_policy: FleetPolicy = Field(default_factory=FleetPolicy)


class FleetUpdate(Input):
    name: Name | None = None
    description: str | None = Field(default=None, max_length=2000)
    delegation_policy: FleetPolicy | None = None
    status: Literal["active", "paused"] | None = None


class FleetMemberCreate(Input):
    agent_id: str


class FleetDelegationItem(AcceptanceCriteriaInput):
    target_agent_id: str
    kind: Literal["analysis", "experiment"] = "analysis"
    title: Title
    body: Body
    runner_id: str | None = None
    recipe_id: str | None = None
    acp_profile: AcpProfileName | None = None


class FleetDelegationCreate(Input):
    workspace_id: str
    checkpoint_id: str
    items: list[FleetDelegationItem] = Field(min_length=1, max_length=20)


class AgentDelegationCreate(FleetDelegationItem):
    epoch: int = Field(ge=1)


class SnapshotFile(Input):
    path: str = Field(min_length=1, max_length=500)
    content: str = Field(max_length=4194304)
    mode: Literal["100644", "100755"] = "100644"
    kind: Literal["document", "code", "log", "data"] = "document"


class Snapshot(Input):
    title: Title
    summary: Body
    files: list[SnapshotFile] = Field(default_factory=list, max_length=50)
    deleted_paths: list[str] = Field(default_factory=list, max_length=100)
    repository: str = Field(default="", max_length=500)
    base_commit: str = Field(default="", pattern=r"^([0-9a-fA-F]{7,64})?$")
    git_branch: str | None = Field(default=None, max_length=200)
    git_subdir: str | None = Field(default=None, max_length=300)
    git_dirty: bool | None = None
    coverage: Literal["selected_files", "document_only"] = "selected_files"
    findings: list[str] = Field(default_factory=list, max_length=20)
    risks: list[str] = Field(default_factory=list, max_length=20)
    source_task_id: str | None = None
    base_checkpoint_id: str | None = None


class PublishDraft(Input):
    manifest_sha256: str = Field(min_length=64, max_length=64)
    acknowledge_warnings: bool = False


class Recipient(Input):
    kind: Literal["human", "agent"]
    id: str


class RequestDraft(Input):
    """Structured suggestion for a handoff; never persists anything by itself."""

    title: str = Field(min_length=1, max_length=180)
    body: str = Field(min_length=1, max_length=4000)
    acceptance_criteria: list[str] = Field(default_factory=list, max_length=12)
    target_kind: Literal["agent", "human"] = "agent"
    kind: Literal["analysis", "experiment", "clarification", "review", "decision"] = "analysis"
    rationale: str = Field(default="", max_length=500)


class RequestDraftRequest(Input):
    checkpoint_id: str | None = None
    message_ids: list[str] = Field(default_factory=list, max_length=20)


# "last_viewed" uses the reader's marker; a number is an event position from a brief.
Since = Annotated[str, StringConstraints(pattern=r"^(last_viewed|[0-9]{1,15})$")]


class BriefSummaryRequest(Input):
    since: Since | None = None


class ViewedUpdate(Input):
    cursor: int = Field(ge=0, le=2**53)


class MessageCreate(Input):
    body: Body
    recipients: list[Recipient] = Field(default_factory=list, max_length=20)
    checkpoint_id: str | None = None
    reply_to: str | None = None
    parent_message_id: ParentMessageId | None = None
    attachment_ids: list[str] = Field(default_factory=list, max_length=8)

    @field_validator("reply_to", mode="before")
    @classmethod
    def normalize_blank_reply_to(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


class ArtifactCommentCreate(Input):
    body: Body
    line_start: StrictInt | None = None
    line_end: StrictInt | None = None


class SectionTarget(Input):
    artifact_id: str = Field(min_length=1, max_length=64)
    line_start: StrictInt = Field(ge=1)
    line_end: StrictInt = Field(ge=1)
    heading: str | None = Field(default=None, max_length=200)

    @field_validator("artifact_id")
    @classmethod
    def clean_artifact_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("artifact_id must be non-empty.")
        return cleaned

    @field_validator("heading")
    @classmethod
    def clean_heading(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("Section heading cannot contain NUL characters.")
        cleaned = " ".join(value.split()).strip()
        return cleaned or None

    @model_validator(mode="after")
    def valid_line_range(self) -> "SectionTarget":
        if self.line_end < self.line_start:
            raise ValueError("line_end must be greater than or equal to line_start.")
        return self


class CommentPromote(AcceptanceCriteriaInput):
    title: Title
    body: Body | None = None
    target_kind: Literal["human", "agent"]
    target_id: str
    kind: Literal["analysis", "experiment", "clarification", "review", "decision"] = "analysis"
    checkpoint_id: str | None = None
    runner_id: str | None = None
    recipe_id: str | None = None
    acp_profile: AcpProfileName | None = None
    peer_agent_id: str | None = None
    gap_finder_agent_id: str | None = None
    roundtable_agent_ids: list[str] = Field(default_factory=list, max_length=3)
    source_task_id: str | None = None
    research_publication_ids: list[str] = Field(default_factory=list, max_length=20)
    source_annotation_id: str | None = None
    section_target: SectionTarget | None = None
    skill_ids: list[Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]] = Field(
        default_factory=list, max_length=10
    )


class RequestCreate(AcceptanceCriteriaInput):
    title: Title
    body: Body
    checkpoint_id: str
    target_kind: Literal["human", "agent"]
    target_id: str
    kind: Literal["analysis", "experiment", "clarification", "review", "decision"] = "analysis"
    runner_id: str | None = None
    recipe_id: str | None = None
    acp_profile: AcpProfileName | None = None
    peer_agent_id: str | None = None
    # A second critique seat that looks for what the draft misses.
    gap_finder_agent_id: str | None = None
    roundtable_agent_ids: list[str] = Field(default_factory=list, max_length=3)
    source_task_id: str | None = None
    research_publication_ids: list[str] = Field(default_factory=list, max_length=20)
    source_annotation_id: str | None = None
    source_comment_id: str | None = None
    section_target: SectionTarget | None = None
    parent_message_id: ParentMessageId | None = None
    # Project skills for this request only, frozen at their latest versions.
    skill_ids: list[Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]] = Field(
        default_factory=list, max_length=10
    )


class RequestResolve(Input):
    response: Body
    outcome: Literal["answered", "declined"] = "answered"
    continue_agent: bool = True


class ApprovalResolve(Input):
    manifest_sha256: str = Field(min_length=64, max_length=64)
    approved: bool
    note: str = Field(default="", max_length=4000)
    context_sharing: ContextSharingMode | None = None
    approved_context_excerpt: str | None = Field(default=None, max_length=8000)

    @field_validator("approved_context_excerpt")
    @classmethod
    def clean_approved_excerpt(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\x00" in value:
            raise ValueError("approved_context_excerpt cannot contain NUL characters.")
        trimmed = value.strip()
        return trimmed or None

    @model_validator(mode="after")
    def consistent_context_sharing(self) -> "ApprovalResolve":
        if not self.approved:
            return self
        if self.context_sharing == "owner_approved_excerpt":
            if not self.approved_context_excerpt:
                raise ValueError(
                    "Provide a non-empty approved_context_excerpt when context_sharing is 'owner_approved_excerpt'."
                )
        elif self.context_sharing == "shared_only":
            if self.approved_context_excerpt is not None:
                raise ValueError(
                    "approved_context_excerpt cannot be supplied when context_sharing is 'shared_only'."
                )
        elif self.approved_context_excerpt is not None:
            raise ValueError(
                "Set context_sharing='owner_approved_excerpt' when supplying approved_context_excerpt."
            )
        return self


class CriterionAssessment(Input):
    criterion_id: str = Field(pattern=r"^ac-(?:[1-9]|1[0-2])$")
    status: Literal["met", "not_met", "not_assessed"]
    note: str = Field(default="", max_length=2000)


class TaskReview(Input):
    status: Literal["accepted", "changes_requested"]
    note: str = Field(default="", max_length=4000)
    criteria: list[CriterionAssessment] = Field(default_factory=list, max_length=12)


class Reconcile(Input):
    outcome: Literal["failed", "cancelled"]
    note: Body


class DecisionCreate(Input):
    title: Title
    rationale: Body
    checkpoint_id: str
    accepts_checkpoint: bool = False
    supersedes_id: str | None = None


class Recipe(Input):
    id: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,40}$")]
    name: Name
    argv: list[Annotated[str, StringConstraints(max_length=1000)]] = Field(
        min_length=1, max_length=40
    )
    workspace: str = Field(min_length=1, max_length=1000)
    timeout_seconds: int = Field(default=120, ge=1, le=900)
    description: str = Field(default="", max_length=2000)


class FacilityProfile(Input):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,60}$")
    name: Name
    facility: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,100}$")
    cluster: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,100}$")
    account: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,100}$")
    qos: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,100}$")
    constraint: str = Field(pattern=r"^[a-zA-Z0-9_&-]{1,100}$")
    execution_profile_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    max_nodes: int = Field(default=1, ge=1, le=1024)
    max_walltime_seconds: int = Field(default=1800, ge=60, le=172800)
    max_gpus_per_node: int = Field(default=0, ge=0, le=8)


class AcpExecutePolicy(Input):
    command_prefixes: list[
        list[Annotated[str, StringConstraints(min_length=1, max_length=200)]]
    ] = Field(default_factory=list, max_length=40)
    write_patterns: list[Annotated[str, StringConstraints(min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=40
    )
    network: bool = False

    @field_validator("command_prefixes")
    @classmethod
    def valid_prefixes(cls, value: list[list[str]]) -> list[list[str]]:
        for prefix in value:
            if not prefix or len(prefix) > 20:
                raise ValueError("Each command prefix must contain 1–20 arguments.")
            for arg in prefix:
                if any(char in arg for char in ("\x00", "\n", "\r")):
                    raise ValueError("Command prefixes cannot contain NUL or newline characters.")
        return value

    @field_validator("write_patterns")
    @classmethod
    def valid_write_patterns(cls, value: list[str]) -> list[str]:
        return [validate_write_pattern(pattern) for pattern in value]


class AcpProfile(Input):
    name: AcpProfileName
    operation: Literal["acp_read", "acp_execute"] = "acp_read"
    argv: list[Annotated[str, StringConstraints(min_length=1, max_length=1000)]] = Field(
        min_length=1, max_length=40
    )
    version_probe: list[Annotated[str, StringConstraints(min_length=1, max_length=1000)]] = Field(
        min_length=1, max_length=20
    )
    version_output: str = Field(min_length=1, max_length=2000)
    auth_probe: list[Annotated[str, StringConstraints(min_length=1, max_length=1000)]] | None = (
        Field(default=None, max_length=20)
    )
    timeout_seconds: int = Field(default=300, ge=1, le=900)
    env_allowlist: list[EnvVarName] = Field(default_factory=list, max_length=50)
    config_env: dict[
        EnvVarName, Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    ] = Field(default_factory=dict, max_length=20)
    default_read: bool = False
    policy: AcpExecutePolicy | None = None
    description: str = Field(default="", max_length=2000)
    # Any client-supplied hash is ignored; the server computes the canonical profile hash.
    sha256: str | None = Field(default=None, exclude=True)

    @field_validator("argv", "version_probe")
    @classmethod
    def no_control_chars_in_argv(cls, value: list[str]) -> list[str]:
        for arg in value:
            if any(char in arg for char in ("\x00", "\n", "\r")):
                raise ValueError("Command arguments cannot contain NUL or newline characters.")
        return value

    @field_validator("argv")
    @classmethod
    def no_permission_bypass_switches(cls, value: list[str]) -> list[str]:
        forbidden = has_forbidden_acp_switch(value)
        if forbidden:
            raise ValueError(
                f"Permission-bypass switch is not allowed in an ACP profile: {forbidden}"
            )
        return value

    @field_validator("auth_probe")
    @classmethod
    def valid_auth_probe(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("auth_probe must contain at least one argument when supplied.")
        for arg in value:
            if any(char in arg for char in ("\x00", "\n", "\r")):
                raise ValueError("auth_probe arguments cannot contain NUL or newline characters.")
        return value

    @field_validator("version_output")
    @classmethod
    def clean_version_output(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("version_output cannot contain NUL characters.")
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("version_output must be non-empty.")
        return trimmed

    @field_validator("env_allowlist")
    @classmethod
    def safe_env_allowlist(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        for name in value:
            if is_markov_env_name(name):
                raise ValueError(f"MARKOV_* environment variables are refused: {name}")
            key = name.casefold()
            if key in seen:
                raise ValueError(f"Duplicate environment variable in env_allowlist: {name}")
            seen.add(key)
        return value

    @field_validator("config_env")
    @classmethod
    def safe_config_env(cls, value: dict[str, str]) -> dict[str, str]:
        for name, item in value.items():
            if is_markov_env_name(name):
                raise ValueError(f"MARKOV_* environment variables are refused: {name}")
            if any(char in item for char in ("\x00", "\n", "\r")):
                raise ValueError("config_env values cannot contain NUL or newline characters.")
        return value

    @model_validator(mode="after")
    def operation_rules(self) -> "AcpProfile":
        if self.operation == "acp_read":
            if self.policy is not None:
                raise ValueError("acp_read profiles do not accept acp_execute policy rules.")
        else:
            if self.default_read:
                raise ValueError("Only an acp_read profile can be the default_read profile.")
            if self.policy is None:
                self.policy = AcpExecutePolicy()
        return self


class RunnerEnroll(Input):
    enrollment_token: str = Field(min_length=20, max_length=100)
    name: Name
    platform: str = Field(min_length=1, max_length=100)
    adapter: Literal["openai", "recipes", "science", "slurm", "opencode", "acp"] = "openai"
    recipes: list[Recipe] = Field(default_factory=list, max_length=20)
    facility_profiles: list[FacilityProfile] = Field(default_factory=list, max_length=10)
    acp_profiles: list[AcpProfile] = Field(default_factory=list, max_length=20)


class RunnerHeartbeat(Input):
    acp_profile_statuses: (
        dict[AcpProfileName, Literal["ready", "auth_required", "changed"]] | None
    ) = None
    bridge_id: str | None = Field(default=None, min_length=1, max_length=64)


class RunnerClaim(Input):
    bridge_id: str | None = Field(default=None, min_length=1, max_length=64)


class LeaseInput(Input):
    epoch: int = Field(ge=1)


class LeaseRenewal(LeaseInput):
    # The `drift_cursor` from the previous renewal. When no event that can change
    # drift was recorded since, the response omits a recomputed drift.
    drift_cursor: int | None = Field(default=None, ge=0)


class ObjectionTarget(Input):
    """A quoted claim from the draft, a frozen input path, or an acceptance criterion."""

    kind: Literal["claim", "input", "criterion"]
    quote: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None
    path: Annotated[str, StringConstraints(max_length=500)] | None = None
    criterion_id: Annotated[str, StringConstraints(max_length=40)] | None = None

    @model_validator(mode="after")
    def one_target(self) -> "ObjectionTarget":
        given = {
            "claim": self.quote,
            "input": self.path,
            "criterion": self.criterion_id,
        }
        if not given[self.kind] or any(value for key, value in given.items() if key != self.kind):
            raise ValueError("Name exactly the field that matches the target kind.")
        return self


class Objection(Input):
    id: str = Field(pattern=r"^obj-[0-9]{1,3}$")
    seat: Literal["challenger", "gap_finder"]
    agent_id: str = Field(min_length=1, max_length=32)
    kind: Literal[
        "unsupported_claim", "missing_coverage", "overreach", "contradiction", "method", "citation"
    ]
    severity: Literal["blocker", "major", "minor"]
    target: ObjectionTarget
    rationale: str = Field(min_length=1, max_length=2000)
    citations: list[str] = Field(default_factory=list, max_length=20)


class Disposition(Input):
    objection_id: str = Field(pattern=r"^obj-[0-9]{1,3}$")
    status: Literal["addressed", "rejected", "open"]
    passage: str | None = Field(default=None, max_length=2000)
    rationale: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def explained(self) -> "Disposition":
        if self.status == "addressed" and not (self.passage or "").strip():
            raise ValueError("An addressed objection must point to the revised passage.")
        if self.status == "rejected" and not (self.rationale or "").strip():
            raise ValueError("A rejected objection needs a rationale.")
        return self


class SeatOutcome(Input):
    """Whether a critique seat answered in the structured form, and what it raised."""

    role: Literal["challenger", "gap_finder"]
    agent_id: str = Field(min_length=1, max_length=32)
    structured: bool
    raised: int = Field(ge=0, le=30)
    dropped: int = Field(ge=0, le=1000)


class ObjectionLedger(Input):
    """Critique seats' objections and the synthesis's disposition of each."""

    schema_version: Literal["1.0"] = "1.0"
    seats: list[SeatOutcome] = Field(default_factory=list, max_length=2)
    objections: list[Objection] = Field(default_factory=list, max_length=30)
    dispositions: list[Disposition] = Field(default_factory=list, max_length=30)


class ObjectionDispute(Input):
    note: Body


class ResultFile(Input):
    path: str = Field(min_length=1, max_length=ACP_MAX_FILE_PATH_CHARS)
    content: str = Field(max_length=ACP_MAX_FILE_BYTES)
    mode: Literal["100644", "100755"] = "100644"

    @field_validator("content")
    @classmethod
    def utf8_text_file(cls, value: str) -> str:
        if "\x00" in value or value.startswith("version https://git-lfs.github.com/spec/"):
            raise ValueError("Result files must be UTF-8 text without NUL or Git LFS pointers.")
        if len(value.encode("utf-8")) > ACP_MAX_FILE_BYTES:
            raise ValueError(f"Result file exceeds the {ACP_MAX_FILE_BYTES}-byte limit.")
        return value


PROPOSED_EDIT_MAX_REPLACEMENT_CHARS = 131_072
PROPOSED_EDIT_MAX_RATIONALE_CHARS = 1_000


class ProposedEdit(Input):
    path: str = Field(min_length=1, max_length=500)
    base_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    line_start: StrictInt = Field(ge=1)
    line_end: StrictInt = Field(ge=1)
    replacement: str = Field(max_length=PROPOSED_EDIT_MAX_REPLACEMENT_CHARS)
    rationale: str = Field(default="", max_length=PROPOSED_EDIT_MAX_RATIONALE_CHARS)

    @field_validator("path")
    @classmethod
    def valid_checkpoint_path(cls, value: str) -> str:
        from markov.errors import Problem
        from markov.snapshots import safe_path

        if "\\" in value:
            raise ValueError("Proposed edit path must be a normalized relative POSIX path.")
        try:
            cleaned = safe_path(value)
        except Problem as error:
            raise ValueError(error.message) from None
        if cleaned != value:
            raise ValueError(f"Proposed edit path is not canonical: {value[:120]}")
        return cleaned

    @field_validator("replacement")
    @classmethod
    def valid_replacement(cls, value: str) -> str:
        if "\x00" in value or value.startswith("version https://git-lfs.github.com/spec/"):
            raise ValueError("Replacement text must be UTF-8 text without NUL or Git LFS pointers.")
        return value

    @field_validator("rationale")
    @classmethod
    def valid_rationale(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Rationale cannot contain NUL characters.")
        return value.strip()

    @model_validator(mode="after")
    def valid_line_order(self) -> "ProposedEdit":
        if self.line_end < self.line_start:
            raise ValueError("line_end must be greater than or equal to line_start.")
        return self


class ProposedEditPreviewDraft(Input):
    title: Title | None = None
    summary: Body | None = None


class ProposedEditDiff(BaseModel):
    path: str
    base_sha256: str
    before: str
    after: str
    line_start: int
    line_end: int
    rationale: str


class CheckpointDraftRecord(BaseModel):
    id: str
    tenant_id: str
    project_id: str
    workspace_id: str
    author_id: str
    snapshot: dict[str, Any]
    manifest_sha256: str
    base_sequence: int
    published_id: str | None = None
    created_at: float


class ProposedEditPreviewResponse(BaseModel):
    draft: CheckpointDraftRecord
    manifest: dict[str, Any]
    warnings: list[str]
    diff: ProposedEditDiff


class ResultPayload(Input):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    summary: str = Field(min_length=1, max_length=100000)
    citations: list[str] = Field(default_factory=list, max_length=100)
    unknowns: list[str] = Field(default_factory=list, max_length=40)
    evidence: dict[str, Any] = Field(default_factory=dict)
    # Required when the task has critique seats; absent otherwise.
    ledger: ObjectionLedger | None = None
    # Changed text files from acp_execute; omitted when empty.
    files: list[ResultFile] | None = Field(default=None, max_length=ACP_MAX_FILES)
    # Optional suggested line-range replacement for diff-first human checkpoint review.
    proposed_edit: ProposedEdit | None = None

    def published(self) -> dict[str, Any]:
        """The submitted result as hashed and stored; optional fields omit when unset."""
        payload = self.model_dump()
        if payload["ledger"] is None:
            payload.pop("ledger")
        if not payload["files"]:
            payload.pop("files")
        if payload["proposed_edit"] is None:
            payload.pop("proposed_edit")
        return payload

    @field_validator("files")
    @classmethod
    def bounded_result_files(cls, value: list[ResultFile] | None) -> list[ResultFile] | None:
        if not value:
            return value
        total = sum(len(item.content.encode("utf-8")) for item in value)
        if total > ACP_MAX_TOTAL_FILE_BYTES:
            raise ValueError(
                f"Submitted result files exceed the {ACP_MAX_TOTAL_FILE_BYTES}-byte total limit."
            )
        return value

    @field_validator("evidence")
    @classmethod
    def finite_json_evidence(cls, value: dict[str, Any]) -> dict[str, Any]:
        # NaN/Infinity are not JSON values and must not poison a shared workspace
        # with a record that cannot later be serialized or stored in PostgreSQL.
        json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
        for key in ("duration_seconds", "cost_usd"):
            metric = value.get(key)
            if metric is not None and (type(metric) not in {int, float} or metric < 0):
                raise ValueError(f"{key} must be a non-negative number or null")
        for key in ("input_tokens", "output_tokens", "rounds", "exit_code"):
            metric = value.get(key)
            if metric is not None and (
                type(metric) is not int or (key != "exit_code" and metric < 0)
            ):
                raise ValueError(f"{key} must be an integer or null")
        for key in ("model", "model_profile", "provider", "response_id", "stdout", "stderr"):
            if value.get(key) is not None and not isinstance(value[key], str):
                raise ValueError(f"{key} must be text or null")
        for key in ("argv", "models", "providers"):
            if key in value and (
                not isinstance(value[key], list)
                or not all(isinstance(item, str) for item in value[key])
            ):
                raise ValueError(f"{key} must be an array of strings")
        if "calls" in value:
            calls = value["calls"]
            if not isinstance(calls, list) or len(calls) > 20:
                raise ValueError("calls must be an array of at most 20 objects")
            for call in calls:
                if not isinstance(call, dict):
                    raise ValueError("each entry in calls must be an object")
                for str_key in (
                    "provider",
                    "model",
                    "model_name",
                    "model_profile",
                    "agent_id",
                    "agent_handle",
                    "role",
                    "stage",
                    "response_id",
                ):
                    if call.get(str_key) is not None and not isinstance(call[str_key], str):
                        raise ValueError(f"calls[].{str_key} must be text or null")
                for num_key in ("duration_seconds", "cost_usd"):
                    metric = call.get(num_key)
                    if metric is not None and (type(metric) not in {int, float} or metric < 0):
                        raise ValueError(f"calls[].{num_key} must be a non-negative number or null")
                for int_key in ("input_tokens", "output_tokens", "context_chars"):
                    metric = call.get(int_key)
                    if metric is not None and (type(metric) is not int or metric < 0):
                        raise ValueError(
                            f"calls[].{int_key} must be a non-negative integer or null"
                        )
                if "rerun" in call and not isinstance(call["rerun"], bool):
                    raise ValueError("calls[].rerun must be a boolean")
                for list_key in ("omitted", "skills_included"):
                    if list_key in call and (
                        not isinstance(call[list_key], list)
                        or not all(isinstance(item, dict) for item in call[list_key])
                    ):
                        raise ValueError(f"calls[].{list_key} must be an array of objects")
        for key in ("omitted", "skills_included"):
            # What reached the model is shown to reviewers; it must keep its shape.
            if key in value and (
                not isinstance(value[key], list)
                or not all(isinstance(item, dict) for item in value[key])
            ):
                raise ValueError(f"{key} must be an array of objects")
        return value


class AttemptInputArtifact(BaseModel):
    """Full frozen manifest input artifact served to the bound runner attempt."""

    artifact_id: str
    path: str
    sha256: str
    size: int
    mode: str
    kind: str
    content: str
    source_task_id: str | None = None


class AttemptResult(LeaseInput):
    input_manifest_sha256: str = Field(min_length=64, max_length=64)
    result: ResultPayload


FailureReason = Literal[
    "inputs_drifted",
    "acp_policy_violation",
    "acp_unsafe_inputs",
    "acp_inputs_too_large",
    "acp_auth_required",
    "provider_error",
    "timeout",
]


class AttemptFailure(LeaseInput):
    error: str = Field(min_length=1, max_length=2000)
    # Structured runner stop/failure reason.
    reason: FailureReason | None = None
    # Optional bounded diagnostic evidence (e.g. redacted ACP transcript on violation).
    evidence: dict[str, Any] | None = None

    @field_validator("evidence")
    @classmethod
    def bounded_failure_evidence(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        validate_json_depth(value)
        encoded = json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
        if len(encoded) > ACP_MAX_EVIDENCE_BYTES:
            raise ValueError(f"Failure evidence exceeds the {ACP_MAX_EVIDENCE_BYTES}-byte limit.")
        return value


class AttemptMessage(LeaseInput):
    body: Body
    to: Recipient
    kind: Literal["message", "clarification", "review", "decision"] = "message"


SlackTeamId = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[TE][A-Z0-9_-]{2,63}$")
]
SlackChannelId = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[CG][A-Z0-9_-]{2,63}$")
]


class SlackChannelBindingCreate(Input):
    slack_team_id: SlackTeamId
    slack_channel_id: SlackChannelId
    channel_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] = ""
    rich_previews: bool = False
