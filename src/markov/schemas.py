import json
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]
Handle = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{1,31}$")]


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
    persona: Literal["jin", "maya"] = "jin"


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


Capability = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=2,
        max_length=40,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9 _./+&-]*$",
    ),
]


class AgentCreate(Input):
    project_id: str
    name: Name
    handle: Handle
    description: str = Field(default="", max_length=2000)
    instructions: str = Field(default="", max_length=6000)
    execution_mode: Literal["hosted", "connector", "opencode"] = "hosted"
    policy: Literal["auto", "manual"] = "auto"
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
    policy: Literal["auto", "manual"] | None = None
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
    attachment_ids: list[str] = Field(default_factory=list, max_length=8)


class RequestCreate(AcceptanceCriteriaInput):
    title: Title
    body: Body
    checkpoint_id: str
    target_kind: Literal["human", "agent"]
    target_id: str
    kind: Literal["analysis", "experiment", "clarification", "review", "decision"] = "analysis"
    runner_id: str | None = None
    recipe_id: str | None = None
    peer_agent_id: str | None = None
    # A second critique seat that looks for what the draft misses.
    gap_finder_agent_id: str | None = None
    roundtable_agent_ids: list[str] = Field(default_factory=list, max_length=3)
    source_task_id: str | None = None
    research_publication_ids: list[str] = Field(default_factory=list, max_length=20)
    source_annotation_id: str | None = None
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


class RunnerEnroll(Input):
    enrollment_token: str = Field(min_length=20, max_length=100)
    name: Name
    platform: str = Field(min_length=1, max_length=100)
    adapter: Literal["openai", "recipes", "science", "slurm", "opencode"] = "openai"
    recipes: list[Recipe] = Field(default_factory=list, max_length=20)
    facility_profiles: list[FacilityProfile] = Field(default_factory=list, max_length=10)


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


class ResultPayload(Input):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    summary: str = Field(min_length=1, max_length=100000)
    citations: list[str] = Field(default_factory=list, max_length=100)
    unknowns: list[str] = Field(default_factory=list, max_length=40)
    evidence: dict[str, Any] = Field(default_factory=dict)
    # Required when the task has critique seats; absent otherwise.
    ledger: ObjectionLedger | None = None

    def published(self) -> dict[str, Any]:
        """The submitted result as hashed and stored; results without a ledger keep their shape."""
        payload = self.model_dump()
        if payload["ledger"] is None:
            payload.pop("ledger")
        return payload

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
        for key in ("model", "provider", "response_id", "stdout", "stderr"):
            if value.get(key) is not None and not isinstance(value[key], str):
                raise ValueError(f"{key} must be text or null")
        if "argv" in value and (
            not isinstance(value["argv"], list)
            or not all(isinstance(arg, str) for arg in value["argv"])
        ):
            raise ValueError("argv must be an array of strings")
        for key in ("omitted", "skills_included"):
            # What reached the model is shown to reviewers; it must keep its shape.
            if key in value and (
                not isinstance(value[key], list)
                or not all(isinstance(item, dict) for item in value[key])
            ):
                raise ValueError(f"{key} must be an array of objects")
        return value


class AttemptResult(LeaseInput):
    input_manifest_sha256: str = Field(min_length=64, max_length=64)
    result: ResultPayload


class AttemptFailure(LeaseInput):
    error: str = Field(min_length=1, max_length=2000)
    # Set when a runner stops because the task's inputs drifted after freezing.
    reason: Literal["inputs_drifted"] | None = None


class AttemptMessage(LeaseInput):
    body: Body
    to: Recipient
    kind: Literal["message", "clarification", "review", "decision"] = "message"
