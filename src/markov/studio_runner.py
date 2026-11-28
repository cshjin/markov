"""Outbound numerical runner; credentials and local path bindings remain local."""

import asyncio
from pathlib import Path
from typing import Any

from markov.client import ClientError, config_dir, read_private_json, write_private_json
from markov.config import Settings
from markov.domain_plugins import numerical_environment, plugin_for
from markov.errors import Problem
from markov.runner import OutboundRunner
from markov.security import canonical_hash
from markov.studio_schemas import EnvironmentRef, RunOutput


class StudioRunner(OutboundRunner):
    async def compute(self, work: dict[str, Any]) -> dict[str, Any]:
        if canonical_hash(work["package"]) != work["package_sha256"]:
            raise ClientError("The experiment package failed its integrity check.")
        binding = self.profile.get("working_copies", {}).get(work["working_copy_ref"])
        if not binding:
            raise ClientError(
                "Bind this opaque working-copy reference locally before running its experiments."
            )
        root = Path(binding).resolve(strict=True)
        if not root.is_dir() or root in {Path.home().resolve(), Path(root.anchor)}:
            raise ClientError("The paired working copy must be a specific project directory.")
        package = work["package"]
        try:
            output = await asyncio.to_thread(plugin_for(package).execute, package)
        except Problem as error:
            output = RunOutput(
                execution_status="failed",
                exit_code=1,
                environment=EnvironmentRef.model_validate(numerical_environment()),
                note=error.message,
            )
        return {
            "epoch": work["attempt"]["epoch"],
            "spec_sha256": package["spec"]["sha256"],
            "output": output.model_dump(),
        }

    async def run(self, *, once: bool = False, poll_seconds: int = 5) -> None:
        try:
            while True:
                # Retry durable outputs, never repeat a computation to rebuild an upload.
                for path in sorted((config_dir() / "research-outbox").glob("*.json")):
                    pending = read_private_json(path)
                    if pending.get("runner_id") == self.runner_id:
                        await self.call(pending["route"], pending["payload"])
                        path.unlink()
                work = await self.call("/runner/research/claim")
                if work.get("run"):
                    payload = await self.compute(work)
                    base = f"/runner/research/runs/{work['run']['id']}/attempts/{work['attempt']['id']}"
                    route = base + "/result"
                    path = config_dir() / "research-outbox" / f"{work['attempt']['id']}.json"
                    write_private_json(
                        path, {"route": route, "payload": payload, "runner_id": self.runner_id}
                    )
                    lease = await self.call(
                        base + "/heartbeat", {"epoch": work["attempt"]["epoch"]}
                    )
                    if lease["cancellation_requested"]:
                        write_private_json(
                            config_dir() / "research-stopped" / f"{work['attempt']['id']}.json",
                            payload,
                        )
                        payload["output"] = RunOutput(
                            execution_status="cancelled",
                            environment=EnvironmentRef.model_validate(
                                payload["output"]["environment"]
                            ),
                            usage=payload["output"]["usage"],
                            note="Computation returned before a stop was observed; publication was cancelled. The computed output remains in the runner's private stopped-output record.",
                        ).model_dump()
                    write_private_json(
                        path, {"route": route, "payload": payload, "runner_id": self.runner_id}
                    )
                    await self.call(route, payload)
                    path.unlink()
                    print(f"Published numerical result for run {work['run']['id']}", flush=True)
                else:
                    print(work.get("blocked", {"message": "No eligible research run."}), flush=True)
                if once:
                    return
                await asyncio.sleep(poll_seconds)
        finally:
            await self.http.aclose()


def run_studio_profile(path: Path | None = None, *, once: bool = False) -> None:
    profile = read_private_json(path or config_dir() / "runner.json")
    if not profile:
        raise ClientError("Enroll a science runner and bind a working copy first.")
    asyncio.run(StudioRunner(profile, Settings()).run(once=once))
