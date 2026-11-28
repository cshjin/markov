"""Facility interfaces preserve unsupported capabilities and uncertain outcomes."""

from typing import Any, Protocol


class FacilityAdapter(Protocol):
    def discover_capabilities(self) -> dict[str, Any]: ...
    def validate_job_spec(self, spec: dict[str, Any]) -> None: ...
    def stage_inputs(
        self, operation_id: str, spec: dict[str, Any], package: dict[str, Any]
    ) -> None: ...
    def submit_job(self, operation_id: str, spec: dict[str, Any]) -> str: ...
    def get_job_status(self, operation_id: str, scheduler_id: str | None) -> dict[str, Any]: ...
    def request_cancel(self, operation_id: str, scheduler_id: str) -> None: ...
    def collect_outputs(self, operation_id: str) -> str | None: ...


def normalized_slurm_state(raw: str) -> str:
    state = (raw.split() or ["UNKNOWN"])[0].rstrip("+").upper()
    if state in {"PENDING", "CONFIGURING", "REQUEUED", "REQUEUE_FED"}:
        return "queued"
    if state in {"RUNNING", "COMPLETING", "STAGE_OUT"}:
        return "running"
    if state in {"SUSPENDED", "STOPPED", "RESV_DEL_HOLD", "REQUEUE_HOLD"}:
        return "held"
    if state == "COMPLETED":
        return "completed"
    if state == "CANCELLED":
        return "cancelled"
    if state in {
        "FAILED",
        "TIMEOUT",
        "OUT_OF_MEMORY",
        "NODE_FAIL",
        "BOOT_FAIL",
        "DEADLINE",
        "PREEMPTED",
    }:
        return "failed"
    if state == "SUBMITTED":
        return "submitted"
    return "unknown"
