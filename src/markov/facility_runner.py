"""A durable owner-managed facility monitor; starting it does not authorize submission."""

import contextlib
import json
import time
from typing import Any

from markov.client import ClientError, MarkovClient
from markov.facilities import normalized_slurm_state
from markov.slurm_adapter import SlurmAdapter
from markov.studio_schemas import EnvironmentRef, RunOutput


class FacilityRunner:
    def __init__(self, profile: dict[str, Any], adapters: dict[str, SlurmAdapter]) -> None:
        self.client = MarkovClient(url=profile["url"], token=profile["token"], source="runner")
        self.adapters = adapters
        self.runner_id = profile.get("runner_id")

    def tick(self, *, allow_submit: bool = False) -> list[dict[str, Any]]:
        if self.runner_id:
            self.client.post(f"/runners/{self.runner_id}/heartbeat")
        if allow_submit:
            self.client.post("/runner/facility/claim")
        output = []
        for job in self.client.get("/runner/facility/jobs"):
            profile_id = job["manifest"]["facility"]["profile"]["id"]
            adapter = self.adapters.get(profile_id)
            if not adapter:
                output.append(
                    {
                        "job_id": job["id"],
                        "blocked": "Matching reviewed local profile is unavailable.",
                    }
                )
                continue
            prefix = f"/runner/facility/jobs/{job['id']}"
            operation = job["operation_id"]
            if job["status"] == "prepared":
                if not allow_submit:
                    continue
                package = self.client.get(prefix + "/inputs")
                adapter.stage_inputs(operation, job["manifest"], package)
                permission = self.client.post(
                    prefix + "/begin-submission", {"manifest_sha256": job["manifest_sha256"]}
                )
                if permission["may_submit"]:
                    try:
                        scheduler_id = adapter.submit_job(operation, job["manifest"])
                        job = self.client.post(
                            prefix + "/observations",
                            {
                                "operation_id": operation,
                                "scheduler_id": scheduler_id,
                                "raw_state": "SUBMITTED",
                                "observed_at": time.time(),
                                "usage": {},
                            },
                        )
                    except ClientError as error:
                        job = self.client.post(
                            prefix + "/observations",
                            {
                                "operation_id": operation,
                                "raw_state": "UNKNOWN",
                                "observed_at": time.time(),
                                "unavailable_reason": str(error)[:2000],
                            },
                        )
            try:
                observation = adapter.get_job_status(operation, job["scheduler_id"])
            except ClientError as error:
                observation = {
                    "operation_id": operation,
                    "scheduler_id": job["scheduler_id"],
                    "raw_state": "UNKNOWN",
                    "observed_at": time.time(),
                    "unavailable_reason": str(error)[:2000],
                }
            job = self.client.post(prefix + "/observations", observation)
            state = normalized_slurm_state(job["raw_state"])
            if (
                job["cancel_requested_at"]
                and not job["cancel_sent_at"]
                and state not in {"completed", "failed", "cancelled", "unknown"}
            ):
                permission = self.client.post(prefix + "/begin-cancel")
                if permission["may_cancel"]:
                    adapter.request_cancel(operation, job["scheduler_id"])
            if state in {"completed", "failed", "cancelled"}:
                raw = adapter.collect_outputs(operation)
                environment = {"description": "Facility environment unreported", "sha256": "0" * 64}
                if raw:
                    with contextlib.suppress(ValueError, AttributeError, RecursionError):
                        environment = EnvironmentRef.model_validate(
                            json.loads(raw).get("environment", environment)
                        ).model_dump()
                result = RunOutput(
                    raw_output=raw,
                    execution_status=state,
                    environment=EnvironmentRef.model_validate(environment),
                    usage=job["usage"],
                    note="Owner-managed Slurm observation; site billing coefficients are unknown.",
                )
                output.append(
                    self.client.post(
                        prefix + "/outputs",
                        {
                            "epoch": job["manifest"]["epoch"],
                            "spec_sha256": job["manifest"]["spec_sha256"],
                            "output": result.model_dump(),
                        },
                    )
                )
            else:
                output.append(job)
        return output

    def close(self) -> None:
        self.client.close()
