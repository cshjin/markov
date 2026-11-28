"""Owner-managed Slurm CLI adapter. Shared content never supplies argv or shell."""

import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from markov.capture import checked_file, read_consistent
from markov.client import ClientError, read_private_json, write_private_json
from markov.facilities import normalized_slurm_state
from markov.schemas import FacilityProfile
from markov.security import canonical_hash


def command(argv: list[str]) -> str:
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "LANG", "LC_ALL", "USER", "LOGNAME", "TMPDIR", "SLURM_CONF"}
    }
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=30, check=False, env=environment
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ClientError(
            "Facility command unavailable or timed out; reconcile its outcome before retrying.",
            code="OUTCOME_UNCERTAIN",
        ) from error
    if result.returncode or len(result.stdout) > 256000:
        raise ClientError(
            "Facility command failed or exceeded its bounded response limit.",
            code="FACILITY_UNAVAILABLE",
        )
    return result.stdout


class SlurmAdapter:
    def __init__(
        self, definition: dict[str, Any], *, execute: Callable[[list[str]], str] = command
    ) -> None:
        self.definition = definition
        self.root = Path(definition["stage_root"]).resolve(strict=True)
        if not self.root.is_dir() or self.root in {Path.home().resolve(), Path(self.root.anchor)}:
            raise ClientError("Facility staging must use a specific existing project directory.")
        self.argv = definition["argv"]
        if (
            not isinstance(self.argv, list)
            or not 1 <= len(self.argv) <= 40
            or not all(
                isinstance(a, str) and 0 < len(a) <= 1000 and "\0" not in a for a in self.argv
            )
        ):
            raise ClientError("The local execution profile requires a bounded argv list.")
        if "{input}" not in self.argv or "{output}" not in self.argv:
            raise ClientError(
                "The reviewed local argv must have separate {input} and {output} arguments."
            )
        self.execute = execute
        profile = FacilityProfile.model_validate(definition["profile"])
        digest = canonical_hash({"argv": self.argv, "stage_root": str(self.root)})
        if profile.execution_profile_sha256 != digest:
            raise ClientError(
                "The execution profile hash does not match its local argv and staging directory."
            )
        self.profile = profile.model_dump()

    def discover_capabilities(self) -> dict[str, Any]:
        return {
            "adapter": "slurm-cli-v1",
            "version": self.execute(["sbatch", "--version"]).strip(),
            "submit": True,
            "monitor": True,
            "cancel": True,
            "local_staging": True,
            "allocation_discovery": "unsupported; confirm allocation with the site",
            "charged_usage": "unknown",
            "profile": self.profile,
            "execution_profile": "owner_managed",
        }

    def validate_job_spec(self, spec: dict[str, Any]) -> None:
        if spec["facility"]["profile"] != self.profile:
            raise ClientError(
                "Re-enroll and reapprove changes to the exact facility execution profile."
            )
        resources = spec["facility"]["resources"]
        if not (
            1 <= resources["nodes"] <= self.profile["max_nodes"]
            and 60 <= resources["walltime_seconds"] <= self.profile["max_walltime_seconds"]
            and 0 <= resources["gpus_per_node"] <= self.profile["max_gpus_per_node"]
        ):
            raise ClientError("Facility resources are outside the reviewed local profile.")

    def path(self, operation_id: str, filename: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", operation_id):
            raise ClientError("Invalid facility operation identifier.")
        return checked_file(self.root, f"{operation_id}/{filename}")

    def stage_inputs(
        self, operation_id: str, spec: dict[str, Any], package: dict[str, Any]
    ) -> None:
        self.validate_job_spec(spec)
        if canonical_hash(package) != spec["package_sha256"]:
            raise ClientError("The frozen input package failed its checksum.")
        directory = self.root / operation_id
        # Validate before creating directories; never follow an operation symlink.
        path = self.path(operation_id, "input.json")
        directory.mkdir(mode=0o700, exist_ok=True)
        if path.exists():
            if canonical_hash(read_private_json(path)) != spec["package_sha256"]:
                raise ClientError("Staged inputs changed; use a new reviewed experiment.")
        else:
            write_private_json(path, package)
        manifest_path = self.path(operation_id, "manifest.json")
        if manifest_path.exists() and read_private_json(manifest_path) != spec:
            raise ClientError("The staged facility action manifest changed.")
        write_private_json(manifest_path, spec)
        argv = [
            str(path)
            if arg == "{input}"
            else str(self.path(operation_id, "result.json"))
            if arg == "{output}"
            else arg
            for arg in self.argv
        ]
        script = "#!/bin/bash\nset -euo pipefail\nexec " + shlex.join(argv) + "\n"
        script_path = self.path(operation_id, "job.sh")
        if script_path.exists() and script_path.read_text(encoding="utf-8") != script:
            raise ClientError("The staged job script differs from the reviewed local profile.")
        script_path.write_text(script, encoding="utf-8")

    def submit_job(self, operation_id: str, spec: dict[str, Any]) -> str:
        self.validate_job_spec(spec)
        self.stage_inputs(
            operation_id, spec, read_private_json(self.path(operation_id, "input.json"))
        )
        path = self.path(operation_id, "submission-intent.json")
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            known = read_private_json(self.path(operation_id, "submission-result.json"))
            if known.get("scheduler_id"):
                return str(known["scheduler_id"])
            raise ClientError(
                "This operation may already have submitted. Query its operation ID; do not resubmit.",
                code="OUTCOME_UNCERTAIN",
            ) from None
        with os.fdopen(descriptor, "w") as stream:
            json.dump(
                {
                    "operation_id": operation_id,
                    "manifest_sha256": canonical_hash(spec),
                    "created_at": time.time(),
                },
                stream,
            )
            stream.flush()
            os.fsync(stream.fileno())
        if sys.platform != "win32":
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        resources = spec["facility"]["resources"]
        seconds = resources["walltime_seconds"]
        walltime = f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}"
        argv = [
            "sbatch",
            "--parsable",
            f"--clusters={self.profile['cluster']}",
            "--export=PATH,LANG,LC_ALL",
            f"--account={self.profile['account']}",
            f"--constraint={self.profile['constraint']}",
            f"--qos={self.profile['qos']}",
            f"--nodes={resources['nodes']}",
            f"--ntasks-per-node={resources['tasks_per_node']}",
            f"--time={walltime}",
            f"--job-name=markov-{operation_id}",
            f"--comment=markov:{operation_id}",
            f"--chdir={path.parent}",
            f"--output={self.path(operation_id, 'stdout.log')}",
            f"--error={self.path(operation_id, 'stderr.log')}",
        ]
        if resources["gpus_per_node"]:
            argv.append(f"--gpus-per-node={resources['gpus_per_node']}")
        argv.append(str(self.path(operation_id, "job.sh")))
        result = self.execute(argv).strip()
        scheduler_id = result.split(";", 1)[0]
        if not re.fullmatch(r"[0-9]{1,20}", scheduler_id):
            raise ClientError(
                "Submission response is ambiguous. Reconcile by operation ID.",
                code="OUTCOME_UNCERTAIN",
            )
        write_private_json(
            self.path(operation_id, "submission-result.json"),
            {"scheduler_id": scheduler_id, "operation_id": operation_id},
        )
        return scheduler_id

    def get_job_status(self, operation_id: str, scheduler_id: str | None) -> dict[str, Any]:
        self.path(operation_id, "manifest.json")
        if scheduler_id and not re.fullmatch(r"[0-9]{1,20}", scheduler_id):
            raise ClientError("Invalid scheduler identifier.")
        intent = read_private_json(self.path(operation_id, "submission-intent.json"))
        start = datetime.fromtimestamp(intent.get("created_at", time.time()), UTC).strftime(
            "%Y-%m-%d"
        )
        selectors = (
            [f"--jobs={scheduler_id}"] if scheduler_id else [f"--name=markov-{operation_id}"]
        )
        rows = self.execute(
            [
                "sacct",
                f"--clusters={self.profile['cluster']}",
                "--noheader",
                "--parsable2",
                "--format=JobIDRaw%30,State%100,Comment%100,ElapsedRaw%20,AllocNodes%10",
                f"--starttime={start}",
                *selectors,
            ]
        )
        matches = []
        for line in rows.splitlines():
            columns = [column.strip() for column in line.split("|")]
            if (
                len(columns) >= 5
                and columns[0].isdigit()
                and columns[2] == f"markov:{operation_id}"
            ):
                matches.append(columns)
        if not matches:
            rows = self.execute(
                [
                    "squeue",
                    f"--clusters={self.profile['cluster']}",
                    "--noheader",
                    "--format=%i|%T|%k",
                    *selectors,
                ]
            )
            for line in rows.splitlines():
                columns = [column.strip() for column in line.split("|")]
                if (
                    len(columns) == 3
                    and columns[0].isdigit()
                    and columns[2] == f"markov:{operation_id}"
                ):
                    matches.append(columns)
        if len({row[0] for row in matches}) != 1:
            return {
                "operation_id": operation_id,
                "scheduler_id": scheduler_id,
                "raw_state": "UNKNOWN",
                "observed_at": time.time(),
                "usage": {},
                "unavailable_reason": "No unique scheduler record matches this operation; accounting may be delayed. Reconcile without resubmitting.",
            }
        row = matches[0]
        if scheduler_id and row[0] != scheduler_id:
            raise ClientError(
                "Scheduler identifier and operation comment do not match.", code="OUTCOME_UNCERTAIN"
            )
        usage: dict[str, float | None] = {"usd": None}
        if len(row) >= 5 and row[3].isdigit() and row[4].isdigit():
            usage["node_hours"] = int(row[3]) * int(row[4]) / 3600
        return {
            "operation_id": operation_id,
            "scheduler_id": row[0],
            "raw_state": row[1],
            "observed_at": time.time(),
            "usage": usage,
        }

    def request_cancel(self, operation_id: str, scheduler_id: str) -> None:
        observation = self.get_job_status(operation_id, scheduler_id)
        if normalized_slurm_state(observation["raw_state"]) == "unknown":
            raise ClientError(
                "Verify the operation identity before cancelling a scheduler job.",
                code="OUTCOME_UNCERTAIN",
            )
        self.execute(["scancel", f"--clusters={self.profile['cluster']}", scheduler_id])
        # An accepted scancel command is not a terminal scheduler observation.

    def collect_outputs(self, operation_id: str) -> str | None:
        path = self.path(operation_id, "result.json")
        if not path.exists():
            return None
        content, _ = read_consistent(path, 128000)
        return content.decode("utf-8")
