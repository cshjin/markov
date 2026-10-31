from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]
Handle = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{1,31}$")]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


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


class AgentCreate(Input):
    project_id: str
    name: Name
    handle: Handle
    description: str = Field(default="", max_length=2000)
    instructions: str = Field(default="", max_length=6000)
    execution_mode: Literal["hosted", "connector"] = "hosted"
    policy: Literal["auto", "manual"] = "auto"


class AgentUpdate(Input):
    name: Name | None = None
    description: str | None = Field(default=None, max_length=2000)
    instructions: str | None = Field(default=None, max_length=6000)
    policy: Literal["auto", "manual"] | None = None
    paused: bool | None = None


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


class MessageCreate(Input):
    body: Body
    recipients: list[Recipient] = Field(default_factory=list, max_length=20)
    checkpoint_id: str | None = None
    reply_to: str | None = None


class RequestCreate(Input):
    title: Title
    body: Body
    checkpoint_id: str
    target_kind: Literal["human", "agent"]
    target_id: str
    kind: Literal["analysis", "experiment", "clarification", "review", "decision"] = "analysis"
    runner_id: str | None = None
    recipe_id: str | None = None
    peer_agent_id: str | None = None
    source_task_id: str | None = None


class RequestResolve(Input):
    response: Body
    outcome: Literal["answered", "declined"] = "answered"
    continue_agent: bool = True


class ApprovalResolve(Input):
    manifest_sha256: str = Field(min_length=64, max_length=64)
    approved: bool
    note: str = Field(default="", max_length=4000)


class TaskReview(Input):
    status: Literal["accepted", "changes_requested"]
    note: str = Field(default="", max_length=4000)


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


class RunnerEnroll(Input):
    enrollment_token: str = Field(min_length=20, max_length=100)
    name: Name
    platform: str = Field(min_length=1, max_length=100)
    adapter: Literal["openai", "recipes"] = "openai"
    recipes: list[Recipe] = Field(default_factory=list, max_length=20)


class LeaseInput(Input):
    epoch: int = Field(ge=1)


class ResultPayload(Input):
    summary: str = Field(min_length=1, max_length=100000)
    citations: list[str] = Field(default_factory=list, max_length=100)
    unknowns: list[str] = Field(default_factory=list, max_length=40)
    evidence: dict[str, Any] = Field(default_factory=dict)


class AttemptResult(LeaseInput):
    input_manifest_sha256: str = Field(min_length=64, max_length=64)
    result: ResultPayload


class AttemptFailure(LeaseInput):
    error: str = Field(min_length=1, max_length=2000)


class AttemptMessage(LeaseInput):
    body: Body
    to: Recipient
    kind: Literal["message", "clarification", "review", "decision"] = "message"
