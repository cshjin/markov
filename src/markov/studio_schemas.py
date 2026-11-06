"""Bounded, typed contracts for the research extension."""

import json
from typing import Annotated, Any, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from markov.schemas import Input

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Label = Annotated[str, StringConstraints(min_length=1, max_length=180)]
PairingAction = Literal["analyze", "local_compute", "submit_job", "cancel_job", "publish_result"]


class WorkingCopyCreate(Input):
    runner_id: Identifier
    opaque_ref: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,100}$")
    label: str = Field(min_length=1, max_length=100)
    baseline: str = Field(default="", pattern=r"^([a-f0-9]{40,64})?$")


class PairingPreview(Input):
    workspace_id: Identifier
    working_copy_id: Identifier
    actions: list[PairingAction] = Field(min_length=1, max_length=5)
    expires_at: float = Field(allow_inf_nan=False)


class PairingCreate(PairingPreview):
    manifest_sha256: Digest


class ScientificContent(Input):
    @model_validator(mode="after")
    def bounded_finite_content(self) -> Self:
        encoded = json.dumps(self.model_dump(), allow_nan=False, ensure_ascii=False)
        if len(encoded.encode("utf-8")) > 128000:
            raise ValueError(
                "A scientific definition is limited to 128 KB; reference larger artifacts."
            )
        return self


class ContractContent(ScientificContent):
    type: Literal["contract"] = "contract"
    plugin: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    input_schema: dict[str, Any] = Field(default_factory=dict)
    required_outputs: list[str] = Field(
        default_factory=lambda: ["result.json"], min_length=1, max_length=20
    )
    parser: Literal["json-metrics-v1"] = "json-metrics-v1"
    validator: Literal["finite-metrics-v1", "decay-euler-v1"] = "finite-metrics-v1"
    description: str = Field(min_length=1, max_length=8000)


class ProblemContent(ScientificContent):
    type: Literal["problem"] = "problem"
    definition: dict[str, Any]
    unit_system: str = Field(min_length=1, max_length=200)
    comparison_key: str = Field(min_length=1, max_length=200)


class CandidateContent(ScientificContent):
    type: Literal["candidate"] = "candidate"
    problem_id: Identifier
    method: str = Field(min_length=1, max_length=200)
    configuration: dict[str, Any]


class MetricContent(ScientificContent):
    type: Literal["metric"] = "metric"
    unit: str = Field(min_length=1, max_length=100)
    direction: Literal["minimize", "maximize", "descriptive"] = "descriptive"
    definition: str = Field(min_length=1, max_length=8000)
    reference: str = Field(min_length=1, max_length=2000)
    implementation: Literal["manual", "absolute-error-decay-v1", "euler-step-count-v1"] = "manual"


class EnvironmentRef(Input):
    description: str = Field(min_length=1, max_length=2000)
    sha256: Digest


class SpecContent(ScientificContent):
    type: Literal["spec"] = "spec"
    contract_id: Identifier
    problem_id: Identifier
    candidate_id: Identifier
    metric_ids: list[Identifier] = Field(min_length=1, max_length=20)
    metric_bindings: dict[str, Identifier] = Field(default_factory=dict, max_length=20)
    checkpoint_id: Identifier
    environment: EnvironmentRef
    parameters: dict[str, Any] = Field(default_factory=dict)
    seed: int | None = None
    comparison_notes: str = Field(default="", max_length=4000)


CatalogContent = Annotated[
    ContractContent | ProblemContent | CandidateContent | MetricContent | SpecContent,
    Field(discriminator="type"),
]


class PublicationCreate(Input):
    key: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}$")
    title: Label
    previous_id: Identifier | None = None
    content: CatalogContent


class PublicationConfirm(Input):
    sha256: Digest
    note: str = Field(min_length=1, max_length=4000)


class RunCreate(Input):
    spec_id: Identifier
    title: Label


class RunOutput(ScientificContent):
    raw_output: str | None = Field(default=None, max_length=128000)
    execution_status: Literal["completed", "failed", "cancelled", "unknown", "not_observed"]
    exit_code: int | None = None
    environment: EnvironmentRef
    usage: dict[str, Annotated[float, Field(ge=0, allow_inf_nan=False)] | None] = Field(
        default_factory=dict, max_length=10
    )
    note: str = Field(default="", max_length=4000)


class RunImport(RunOutput):
    origin: Literal["human_upload", "synthetic"] = "human_upload"
    reason: str = Field(min_length=1, max_length=4000)


class RunAssessment(Input):
    status: Literal["accepted", "accepted_with_risk", "rejected"]
    result_id: Identifier
    note: str = Field(min_length=1, max_length=4000)


BudgetUnit = Literal["cpu_seconds", "node_hours", "gpu_hours", "usd"]
Quantity = Annotated[float, Field(ge=0, le=1e12, allow_inf_nan=False)]


class PlannedRun(Input):
    spec_id: Identifier
    estimates: dict[BudgetUnit, Quantity] = Field(min_length=1, max_length=4)


class FacilityResources(Input):
    profile_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,60}$")
    nodes: int = Field(ge=1, le=1024)
    tasks_per_node: int = Field(default=1, ge=1, le=256)
    gpus_per_node: int = Field(default=0, ge=0, le=8)
    walltime_seconds: int = Field(ge=60, le=172800)


class CampaignCreate(Input):
    title: Label
    pairing_id: Identifier
    runs: list[PlannedRun] = Field(min_length=1, max_length=100)
    budget_limits: dict[BudgetUnit, Quantity] = Field(min_length=1, max_length=4)
    max_concurrent: int = Field(default=1, ge=1, le=8)
    max_failure_fraction: float = Field(default=1, ge=0, le=1, allow_inf_nan=False)
    expires_at: float = Field(allow_inf_nan=False)
    allow_superseded_inputs: bool = False
    facility: FacilityResources | None = None


class CampaignApprove(Input):
    manifest_sha256: Digest


class FigureFilter(Input):
    field: Literal["origin", "validity_status", "candidate_id", "series"]
    value: str = Field(min_length=1, max_length=100)


class FigureCreate(Input):
    key: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}$")
    title: Label
    previous_id: Identifier | None = None
    result_ids: list[Identifier] = Field(min_length=1, max_length=500)
    chart: Literal["scatter", "line"] = "scatter"
    x_metric_id: Identifier
    y_metric_id: Identifier
    x_scale: Literal["linear", "log"] = "linear"
    y_scale: Literal["linear", "log"] = "linear"
    include_unreviewed: bool = False
    filters: list[FigureFilter] = Field(default_factory=list, max_length=10)


class FigurePublish(FigureCreate):
    manifest_sha256: Digest


class PointSelection(Input):
    kind: Literal["points"] = "points"
    result_ids: list[Identifier] = Field(min_length=1, max_length=100)


class RegionSelection(Input):
    kind: Literal["region"] = "region"
    x_min: float = Field(allow_inf_nan=False)
    x_max: float = Field(allow_inf_nan=False)
    y_min: float = Field(allow_inf_nan=False)
    y_max: float = Field(allow_inf_nan=False)
    filters: list[FigureFilter] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def ordered_bounds(self) -> Self:
        if self.x_min > self.x_max or self.y_min > self.y_max:
            raise ValueError("Region bounds must be ordered in data coordinates.")
        return self


class AnnotationCreate(Input):
    body: str = Field(min_length=1, max_length=8000)
    selection: Annotated[PointSelection | RegionSelection, Field(discriminator="kind")]


class ResearchDecisionCreate(Input):
    key: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}$")
    title: Label
    previous_id: Identifier | None = None
    checkpoint_id: Identifier
    publication_ids: list[Identifier] = Field(min_length=1, max_length=30)
    choice: Literal["keep", "discard", "recompute", "other"]
    rationale: str = Field(min_length=1, max_length=8000)


class ResearchCheckpointCreate(Input):
    key: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}$")
    title: Label
    previous_id: Identifier | None = None
    publication_ids: list[Identifier] = Field(min_length=1, max_length=100)
    campaign_ids: list[Identifier] = Field(default_factory=list, max_length=30)
    open_questions: list[Annotated[str, StringConstraints(min_length=1, max_length=2000)]] = Field(
        default_factory=list, max_length=30
    )
    evaluation_rules: str = Field(min_length=1, max_length=8000)


class ResearchCheckpointPublish(ResearchCheckpointCreate):
    manifest_sha256: Digest


class RunLease(Input):
    epoch: int = Field(ge=1)


class PairedRunOutput(RunLease):
    spec_sha256: Digest
    output: RunOutput


class RunReconcile(Input):
    outcome: Literal["failed", "cancelled"]
    note: str = Field(min_length=1, max_length=4000)


class FacilityObservation(Input):
    scheduler_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    operation_id: Identifier
    raw_state: str = Field(min_length=1, max_length=100)
    observed_at: float = Field(allow_inf_nan=False)
    usage: dict[BudgetUnit, Quantity | None] = Field(default_factory=dict)
    unavailable_reason: str | None = Field(default=None, max_length=2000)


class FacilityAction(Input):
    manifest_sha256: Digest
