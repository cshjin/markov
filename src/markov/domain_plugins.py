"""Trusted installed plugins. No module name, executable or shell comes from shared text."""

import json
import math
import platform
import time
from pathlib import Path
from typing import Any, Protocol

from pydantic import Field, ValidationError

from markov.errors import Problem
from markov.schemas import Input
from markov.security import canonical_hash, sha256
from markov.studio_schemas import EnvironmentRef, RunOutput

IMPLEMENTATION_SHA256 = sha256(Path(__file__).read_bytes())


def numerical_environment() -> dict[str, str]:
    details = {
        "plugin": "decay-euler-v1",
        "source_sha256": IMPLEMENTATION_SHA256,
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
    }
    return {
        "description": f"Installed decay-euler-v1 / {details['implementation']} {details['python']}",
        "sha256": canonical_hash(details),
    }


class DomainPlugin(Protocol):
    def validate(self, package: dict[str, Any]) -> None: ...
    def execute(self, package: dict[str, Any]) -> RunOutput: ...
    def validate_result(
        self, package: dict[str, Any], output: RunOutput
    ) -> tuple[str, list[str]]: ...


class DecayProblem(Input):
    rate: float = Field(ge=0, le=100, allow_inf_nan=False)
    time: float = Field(gt=0, le=100, allow_inf_nan=False)
    initial: float = Field(ge=-1e6, le=1e6, allow_inf_nan=False)


class EulerCandidate(Input):
    steps: int = Field(ge=1, le=1000000, strict=True)


class DecayEuler:
    """Small actual numerical computation with an analytic reference, not a team-specific scientific model."""

    def validate(self, package: dict[str, Any]) -> None:
        spec, contract = package["spec"]["content"], package["contract"]["content"]
        if package["problem"]["content"]["unit_system"] != "dimensionless":
            raise Problem(
                422,
                "INVALID_SCIENTIFIC_CONFIGURATION",
                "The supplied decay plugin implements a dimensionless example only.",
            )
        try:
            problem = DecayProblem.model_validate(package["problem"]["content"]["definition"])
            candidate = EulerCandidate.model_validate(
                package["candidate"]["content"]["configuration"]
            )
        except ValidationError as error:
            raise Problem(
                422,
                "INVALID_SCIENTIFIC_CONFIGURATION",
                "The decay example requires bounded rate/time/initial and 1–1,000,000 integer steps.",
            ) from error
        if (
            contract["plugin"],
            contract["parser"],
            contract["validator"],
            contract["required_outputs"],
        ) != (
            "decay-euler-v1",
            "json-metrics-v1",
            "decay-euler-v1",
            ["result.json"],
        ):
            raise Problem(
                422,
                "CAPABILITY_UNAVAILABLE",
                "The installed plugin does not implement this contract.",
            )
        if package["candidate"]["content"]["method"] != "explicit-euler" or spec["parameters"]:
            raise Problem(
                422,
                "INVALID_SCIENTIFIC_CONFIGURATION",
                "This example only implements explicit Euler with candidate.steps; unsupported parameters cannot be ignored.",
            )
        if problem.rate * problem.time / candidate.steps > 1:
            raise Problem(
                422,
                "INVALID_SCIENTIFIC_CONFIGURATION",
                "This example requires rate*time/steps <= 1 for monotone stable integration.",
            )
        bindings = spec["metric_bindings"]
        if set(bindings) != {"absolute_error", "steps"} or set(bindings.values()) != set(
            spec["metric_ids"]
        ):
            raise Problem(
                422,
                "INVALID_SCIENTIFIC_CONFIGURATION",
                "Bind exactly the absolute_error and steps metrics for this plugin.",
            )
        metrics = {m["id"]: m["content"] for m in package["metrics"]}
        for role, implementation, unit in [
            ("absolute_error", "absolute-error-decay-v1", "1"),
            ("steps", "euler-step-count-v1", "steps"),
        ]:
            metric = metrics[bindings[role]]
            if metric["implementation"] != implementation or metric["unit"] != unit:
                raise Problem(
                    422,
                    "INVALID_SCIENTIFIC_CONFIGURATION",
                    "The declared metric implementation/unit does not match the numerical plugin.",
                )

    def execute(self, package: dict[str, Any]) -> RunOutput:
        self.validate(package)
        spec = package["spec"]["content"]
        environment = numerical_environment()
        if environment != spec["environment"]:
            raise Problem(
                409,
                "ENVIRONMENT_MISMATCH",
                "Freeze this installed plugin's actual environment fingerprint before execution.",
            )
        problem = DecayProblem.model_validate(package["problem"]["content"]["definition"])
        candidate = EulerCandidate.model_validate(package["candidate"]["content"]["configuration"])
        started = time.process_time()
        value = problem.initial
        factor = 1 - problem.rate * problem.time / candidate.steps
        for _ in range(candidate.steps):
            value *= factor
        reference = problem.initial * math.exp(-problem.rate * problem.time)
        bindings = spec["metric_bindings"]
        raw = {
            "environment": environment,
            "value": value,
            "reference": reference,
            "metrics": {
                bindings["absolute_error"]: abs(value - reference),
                bindings["steps"]: candidate.steps,
            },
            "implementation_sha256": IMPLEMENTATION_SHA256,
        }
        return RunOutput(
            raw_output=json.dumps(raw, allow_nan=False),
            execution_status="completed",
            exit_code=0,
            environment=EnvironmentRef.model_validate(environment),
            usage={"cpu_seconds": time.process_time() - started},
            note="Actual installed-plugin computation on an owner-managed runner; illustrative decay model only.",
        )

    def validate_result(self, package: dict[str, Any], output: RunOutput) -> tuple[str, list[str]]:
        self.validate(package)
        try:
            raw = json.loads(output.raw_output or "null")
            problem = DecayProblem.model_validate(package["problem"]["content"]["definition"])
            steps = package["candidate"]["content"]["configuration"]["steps"]
            expected = problem.initial * (1 - problem.rate * problem.time / steps) ** steps
            reference = problem.initial * math.exp(-problem.rate * problem.time)
            bindings = package["spec"]["content"]["metric_bindings"]
            error = abs(expected - reference)
            checks = [
                math.isclose(raw["value"], expected, rel_tol=1e-10, abs_tol=1e-10),
                math.isclose(raw["reference"], reference, rel_tol=1e-12, abs_tol=1e-12),
                math.isclose(
                    raw["metrics"][bindings["absolute_error"]], error, rel_tol=1e-9, abs_tol=1e-10
                ),
                raw["metrics"][bindings["steps"]] == steps,
            ]
            if not all(checks):
                return "invalid", [
                    "Numerical output does not match the declared example's analytic checks."
                ]
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
            return "invalid", ["The installed numerical validator could not interpret this output."]
        return "valid", [
            "Passed the decay example's analytic checks; self-reported execution is not independent reproduction."
        ]


PLUGINS: dict[str, DomainPlugin] = {"decay-euler-v1": DecayEuler()}


def plugin_for(package: dict[str, Any]) -> DomainPlugin:
    plugin = PLUGINS.get(package["contract"]["content"]["plugin"])
    if not plugin:
        raise Problem(
            422,
            "CAPABILITY_UNAVAILABLE",
            "Install and review a supported domain plugin before executing this contract.",
        )
    return plugin
