"""Outbound-only runner. Remote text never supplies executable commands."""

import asyncio
import contextlib
import os
import platform
import signal
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

import httpx

from markov.capture import checked_file, read_consistent
from markov.client import ClientError, config_dir, read_private_json, write_private_json
from markov.config import Settings
from markov.drift import describe
from markov.providers import analyze
from markov.schemas import Recipe, ResultPayload
from markov.security import canonical_hash, sha256
from markov.snapshots import redact_secrets


def load_recipes(path: Path) -> list[dict[str, Any]]:
    path = path.resolve(strict=True)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    recipes = []
    for recipe_id, definition in data.get("recipes", {}).items():
        workspace = (path.parent / definition.get("workspace", ".")).resolve(strict=True)
        if (
            not workspace.is_dir()
            or workspace == Path.home().resolve()
            or workspace == Path(workspace.anchor)
        ):
            raise ClientError(
                "Recipe workspaces must be specific project directories, not home or filesystem roots."
            )
        recipe = Recipe.model_validate({"id": recipe_id, **definition, "workspace": str(workspace)})
        recipes.append(recipe.model_dump())
    if not recipes:
        raise ClientError("recipes.toml must contain at least one [recipes.<name>] section.")
    return recipes


async def stop_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None and sys.platform == "win32":
        return
    with contextlib.suppress(ProcessLookupError):
        if sys.platform != "win32":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=3)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            if sys.platform != "win32":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        await process.wait()


async def bounded_output(stream: asyncio.StreamReader | None) -> tuple[str, bool]:
    assert stream is not None
    parts = bytearray()
    truncated = False
    while chunk := await stream.read(16384):
        room = 100000 - len(parts)
        parts.extend(chunk[: max(0, room)])
        if len(chunk) > room:
            truncated = True
    return redact_secrets(parts.decode("utf-8", errors="replace")), truncated


async def execute_recipe(package: dict[str, Any], recipes: list[dict[str, Any]]) -> ResultPayload:
    approved = package["manifest"]["operation"]["recipe"]
    local = next((recipe for recipe in recipes if recipe["id"] == approved["id"]), None)
    if not local or canonical_hash(local) != approved["sha256"]:
        raise ClientError(
            "The local recipe differs from the approved recipe. Re-enroll it and request a fresh approval."
        )
    root = Path(local["workspace"]).resolve(strict=True)
    matched, missing = [], []
    for source in package["manifest"]["inputs"]:
        path = checked_file(root, source["path"])
        if not path.exists():
            missing.append(source["path"])
            continue
        content, _ = read_consistent(path, max(source["size"], 524288))
        if sha256(content) != source["sha256"]:
            raise ClientError(
                f"Local input changed: {source['path']}. Publish a fresh checkpoint before running this recipe."
            )
        matched.append(source["path"])
    environment = {
        key: value
        for key, value in os.environ.items()
        if key
        in {"PATH", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "PATHEXT"}
    }
    environment["PYTHONUNBUFFERED"] = "1"
    started = time.monotonic()
    process = await asyncio.create_subprocess_exec(
        *local["argv"],
        cwd=root,
        env=environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=os.name == "posix",
    )
    stdout_task = asyncio.create_task(bounded_output(process.stdout))
    stderr_task = asyncio.create_task(bounded_output(process.stderr))
    try:
        await asyncio.wait_for(
            asyncio.gather(process.wait(), stdout_task, stderr_task),
            timeout=local["timeout_seconds"],
        )
        stdout, stdout_truncated = stdout_task.result()
        stderr, stderr_truncated = stderr_task.result()
    except BaseException:
        await stop_process(process)
        stdout_task.cancel()
        stderr_task.cancel()
        await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
        raise
    code = process.returncode
    outcome = "passed" if code == 0 else "reported a failure"
    unknowns = [
        "This execution is self-reported by an owner-managed runner, not independently reproduced.",
        "Only explicitly selected source files are version-checked; unshared dependencies may differ.",
    ]
    if missing:
        unknowns.append(
            "These shared paths were absent from the local workspace: " + ", ".join(missing)
        )
    if stdout_truncated or stderr_truncated:
        unknowns.append("Command output exceeded the 100 KB per-stream limit and was truncated.")
    evidence = {
        "argv": local["argv"],
        "recipe_sha256": approved["sha256"],
        "exit_code": code,
        "stdout": stdout,
        "stderr": stderr,
        "stdout_truncated": stdout_truncated,
        "stderr_truncated": stderr_truncated,
        "duration_seconds": round(time.monotonic() - started, 3),
        "environment": {
            "os": platform.system(),
            "architecture": platform.machine(),
            "python": platform.python_version(),
            "workspace": str(root),
        },
        "matched_inputs": matched,
        "missing_inputs": missing,
    }
    return ResultPayload(
        summary=f"## {local['name']}\n\nThe owner-managed recipe **{outcome}** with exit code **{code}**.\n\n### Standard output (excerpt)\n```text\n{stdout[:30000] or '(empty)'}\n```\n\n### Standard error (excerpt)\n```text\n{stderr[:20000] or '(empty)'}\n```\n\nThe bounded raw streams are attached to the evidence record.",
        citations=matched,
        unknowns=unknowns,
        evidence=evidence,
    )


class OutboundRunner:
    def __init__(
        self, profile: dict[str, Any], settings: Settings, *, stop_on_drift: bool = False
    ) -> None:
        self.profile = profile
        self.settings = settings
        self.runner_id = profile["runner_id"]
        # Opt-in: stop instead of finishing on inputs that changed after freezing.
        self.stop_on_drift = stop_on_drift
        self.drift_notice = ""
        self.drift_cursor: int | None = None
        self.http = httpx.AsyncClient(
            base_url=profile["url"].rstrip("/") + "/v1",
            headers={"Authorization": f"Bearer {profile['token']}", "X-Markov-Client": "runner"},
            timeout=20,
            trust_env=False,
        )

    async def call(self, path: str, data: Any = None) -> Any:
        try:
            response = await self.http.post(path, json=data or {})
        except httpx.HTTPError as error:
            raise ClientError(
                "Runner could not contact Markov. The outcome may need reconciliation."
            ) from error
        try:
            payload = response.json()
        except ValueError as error:
            raise ClientError(
                "Runner received an invalid server response.", response.status_code
            ) from error
        if response.is_error:
            detail = payload.get("error", {})
            raise ClientError(
                detail.get("message", "Runner request failed."),
                response.status_code,
                detail.get("code", "REQUEST_FAILED"),
            )
        return payload

    async def perform(self, work: dict[str, Any]) -> ResultPayload:
        if canonical_hash(work["context"]["manifest"]) != work["context"]["manifest_sha256"]:
            raise ClientError("Task context failed its manifest integrity check.")
        if work["task"]["operation"] == "recipe":
            return await execute_recipe(work["context"], self.profile.get("recipes", []))
        reply = await analyze(self.settings, work["context"])
        reply.result.evidence = reply.metadata
        return reply.result

    def observe_drift(self, lease: dict[str, Any]) -> dict[str, Any] | None:
        """Print drift once per change; return it when this runner should stop."""
        self.drift_cursor = lease.get("drift_cursor", self.drift_cursor)
        drift = lease.get("input_drift")
        if drift is None:
            return None  # Nothing that can change drift happened since the last renewal.
        notice = describe(drift)
        if notice and notice != self.drift_notice:
            print(notice, flush=True)
        self.drift_notice = notice
        return drift if self.stop_on_drift and drift.get("material") else None

    async def stop_for_drift(self, route: str, epoch: int, drift: dict[str, Any]) -> Any:
        # Ends this task as failed with an explicit reason. Nothing is rerun.
        return await self.call(
            route + "/failure",
            {"epoch": epoch, "reason": "inputs_drifted", "error": describe(drift)[:2000]},
        )

    async def process(self, work: dict[str, Any]) -> dict[str, Any]:
        task_id = work["task"]["id"]
        attempt_id = work["attempt"]["id"]
        epoch = work["attempt"]["epoch"]
        route = f"/tasks/{task_id}/attempts/{attempt_id}"
        self.drift_notice, self.drift_cursor = "", None
        lease = await self.call(route + "/ack", {"epoch": epoch})
        if lease["cancellation_requested"]:
            return await self.call(route + "/cancelled", {"epoch": epoch})
        if drift := self.observe_drift(lease):
            return await self.stop_for_drift(route, epoch, drift)
        job = asyncio.create_task(self.perform(work))
        try:
            while not job.done():
                done, _ = await asyncio.wait({job}, timeout=max(2, work["lease_seconds"] / 3))
                if done:
                    break
                lease = await self.call(
                    route + "/heartbeat", {"epoch": epoch, "drift_cursor": self.drift_cursor}
                )
                if lease["cancellation_requested"]:
                    job.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await job
                    return await self.call(route + "/cancelled", {"epoch": epoch})
                if (drift := self.observe_drift(lease)) and not job.done():
                    job.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await job
                    return await self.stop_for_drift(route, epoch, drift)
            result = job.result()
            payload = {
                "epoch": epoch,
                "input_manifest_sha256": work["context"]["manifest_sha256"],
                "result": result.model_dump(),
            }
            # Persist the result before transmission. A failed upload must never
            # lead to re-running the local command to reconstruct its output.
            outbox = config_dir() / "runner-outbox" / f"{attempt_id}.json"
            write_private_json(
                outbox,
                {"route": route + "/result", "payload": payload, "runner_id": self.runner_id},
            )
            submitted = await self.call(route + "/result", payload)
            outbox.unlink(missing_ok=True)
            return submitted
        except ClientError as error:
            if error.status == 0 or error.code in {
                "LEASE_EXPIRED",
                "RUNNER_REVOKED",
                "UNAUTHORIZED",
                "OUTCOME_UNCERTAIN",
            }:
                raise
            with contextlib.suppress(ClientError):
                await self.call(route + "/failure", {"epoch": epoch, "error": str(error)[:2000]})
            raise
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await self.call(
                route + "/failure",
                {
                    "epoch": epoch,
                    "error": redact_secrets(str(error))[:2000] or type(error).__name__,
                },
            )
            raise
        finally:
            if not job.done():
                job.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await job

    async def run(self, *, once: bool = False, poll_seconds: int = 5) -> None:
        try:
            while True:
                await self.call(f"/runners/{self.runner_id}/heartbeat")
                work = await self.call(f"/runners/{self.runner_id}/claim")
                if work.get("task"):
                    print(f"Claimed {work['task']['id']}: {work['task']['title']}", flush=True)
                    result = await self.process(work)
                    print(f"Task {result['id']}: {result['status']}", flush=True)
                elif once:
                    print("No eligible work is queued.", flush=True)
                if once:
                    return
                await asyncio.sleep(poll_seconds)
        finally:
            await self.http.aclose()


def run_profile(
    path: Path | None = None, *, once: bool = False, stop_on_drift: bool = False
) -> None:
    profile = read_private_json(path or config_dir() / "runner.json")
    if not profile:
        raise ClientError("Enroll this runner first with `markov runner enroll`.")
    asyncio.run(OutboundRunner(profile, Settings(), stop_on_drift=stop_on_drift).run(once=once))
