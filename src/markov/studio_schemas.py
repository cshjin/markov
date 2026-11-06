"""Bounded, typed contracts for the research extension."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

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
