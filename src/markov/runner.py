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

from markov.acp import (
    DEFAULT_AUTH_PROBE_INTERVAL_SECONDS,
    DEFAULT_CANCEL_GRACE_SECONDS,
    AcpFailure,
    AcpProfileTracker,
    execute_acp_task,
)
from markov.acp_contract import ACP_OPERATIONS
from markov.capture import checked_file, read_consistent
from markov.client import ClientError, config_dir, read_private_json, write_private_json
from markov.config import Settings
from markov.drift import describe
from markov.providers import analyze
from markov.schemas import Recipe, ResultPayload
from markov.security import canonical_hash, sha256
from markov.snapshots import redact_secrets


class ProviderFailure(Exception):
    """Definite local provider/execution error reported via /failure (never reconciling)."""

    def __init__(self, message: str, *, reason: str | None = None) -> None:
        self.reason = reason
        super().__init__(message)


def effective_task_lease_seconds(work: dict[str, Any]) -> float:
    """Compute effective lease duration bounded by the frozen task runtime ceiling."""
    manifest_limits = ((work.get("context") or {}).get("manifest") or {}).get("limits") or {}
    max_runtime = manifest_limits.get("max_runtime_seconds")
    raw_lease = float(work.get("lease_seconds") or 60)
    if isinstance(max_runtime, (int, float)) and max_runtime > 0:
        return max(1.0, min(raw_lease, float(max_runtime)))
    return max(1.0, raw_lease)


def task_heartbeat_interval(work: dict[str, Any]) -> float:
    """Schedule runner heartbeats inside the actual task lease (e.g. 5s for a 15s runtime)."""
    return max(0.5, effective_task_lease_seconds(work) / 3.0)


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


async def execute_recipe(
    package: dict[str, Any],
    recipes: list[dict[str, Any]],
    *,
    timeout_seconds: float | None = None,
) -> ResultPayload:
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
    effective_timeout = (
        max(1.0, min(float(local["timeout_seconds"]), float(timeout_seconds)))
        if timeout_seconds is not None
        else float(local["timeout_seconds"])
    )
    try:
        await asyncio.wait_for(
            asyncio.gather(process.wait(), stdout_task, stderr_task),
            timeout=effective_timeout,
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
        self,
        profile: dict[str, Any],
        settings: Settings,
        *,
        stop_on_drift: bool = False,
        cancel_grace_seconds: float = DEFAULT_CANCEL_GRACE_SECONDS,
        auth_probe_interval: float = DEFAULT_AUTH_PROBE_INTERVAL_SECONDS,
    ) -> None:
        self.profile = profile
        self.settings = settings
        self.runner_id = profile["runner_id"]
        # Opt-in: stop instead of finishing on inputs that changed after freezing.
        self.stop_on_drift = stop_on_drift
        self.cancel_grace_seconds = cancel_grace_seconds
        self.acp_tracker = (
            AcpProfileTracker(
                self.runner_id,
                profile.get("acp_profiles", []),
                auth_probe_interval=auth_probe_interval,
            )
            if profile.get("adapter") == "acp"
            else None
        )
        self.drift_notice = ""
        self.drift_cursor: int | None = None
        self._current_deadline: float | None = None
        self.http = httpx.AsyncClient(
            base_url=profile["url"].rstrip("/") + "/v1",
            headers={"Authorization": f"Bearer {profile['token']}", "X-Markov-Client": "runner"},
            timeout=20,
            trust_env=False,
        )

    def _parse_response(self, response: httpx.Response) -> Any:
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

    async def call(self, path: str, data: Any = None) -> Any:
        try:
            response = await self.http.post(path, json=data or {})
        except httpx.HTTPError as error:
            raise ClientError(
                "Runner could not contact Markov. The outcome may need reconciliation."
            ) from error
        return self._parse_response(response)

    async def call_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        try:
            response = await self.http.get(path, params=params)
        except httpx.HTTPError as error:
            raise ClientError(
                "Runner could not contact Markov. The outcome may need reconciliation."
            ) from error
        return self._parse_response(response)

    @staticmethod
    def _cancelled_fallback(
        route: str, payload: dict[str, Any]
    ) -> tuple[str, dict[str, Any]] | None:
        if route.endswith("/result"):
            base = route[: -len("/result")]
        elif route.endswith("/failure"):
            base = route[: -len("/failure")]
        else:
            return None
        epoch = payload.get("epoch")
        if epoch is None:
            return None
        return base + "/cancelled", {"epoch": epoch}

    async def submit_with_outbox(self, attempt_id: str, route: str, payload: dict[str, Any]) -> Any:
        # Persist the outcome before transmission. A failed upload must never
        # lead to re-running the local command or agent to reconstruct its output.
        outbox = config_dir() / "runner-outbox" / f"{attempt_id}.json"
        write_private_json(
            outbox,
            {"route": route, "payload": payload, "runner_id": self.runner_id},
        )
        try:
            submitted = await self.call(route, payload)
        except ClientError as error:
            if error.status == 409 and error.code == "CANCELLATION_REQUESTED":
                cancel_sub = self._cancelled_fallback(route, payload)
                if cancel_sub is not None:
                    cancel_route, cancel_payload = cancel_sub
                    write_private_json(
                        outbox,
                        {
                            "route": cancel_route,
                            "payload": cancel_payload,
                            "runner_id": self.runner_id,
                        },
                    )
                    submitted = await self.call(cancel_route, cancel_payload)
                    outbox.unlink(missing_ok=True)
                    return submitted
            if error.status == 409 and error.code == "AGENT_PAUSED" and route.endswith("/result"):
                cancel_sub = self._cancelled_fallback(route, payload)
                if cancel_sub is not None:
                    cancel_route, cancel_payload = cancel_sub
                    try:
                        submitted = await self.call(cancel_route, cancel_payload)
                    except ClientError as cancel_error:
                        if cancel_error.status == 409:
                            # Agent was paused without cancelling this task: keep the saved /result
                            # outbox entry intact (never fabricate /failure) and exit cleanly.
                            return {"id": route.split("/")[2], "status": "paused"}
                        if cancel_error.status == 0 or cancel_error.status >= 500:
                            write_private_json(
                                outbox,
                                {
                                    "route": cancel_route,
                                    "payload": cancel_payload,
                                    "runner_id": self.runner_id,
                                },
                            )
                        raise
                    outbox.unlink(missing_ok=True)
                    return submitted
            raise
        outbox.unlink(missing_ok=True)
        return submitted

    async def drain_outbox(self) -> None:
        outbox_dir = config_dir() / "runner-outbox"
        if not outbox_dir.is_dir():
            return
        for entry_path in sorted(outbox_dir.glob("*.json")):
            data = read_private_json(entry_path)
            if not data or data.get("runner_id") != self.runner_id:
                continue
            try:
                await self.call(data["route"], data["payload"])
            except ClientError as error:
                if error.status == 409 and error.code == "AGENT_PAUSED":
                    cancel_sub = self._cancelled_fallback(data["route"], data["payload"])
                    if cancel_sub is not None:
                        cancel_route, cancel_payload = cancel_sub
                        try:
                            await self.call(cancel_route, cancel_payload)
                        except ClientError:
                            continue
                        entry_path.unlink(missing_ok=True)
                    continue
                if error.status == 409 and error.code == "CANCELLATION_REQUESTED":
                    cancel_sub = self._cancelled_fallback(data["route"], data["payload"])
                    if cancel_sub is not None:
                        cancel_route, cancel_payload = cancel_sub
                        write_private_json(
                            entry_path,
                            {
                                "route": cancel_route,
                                "payload": cancel_payload,
                                "runner_id": self.runner_id,
                            },
                        )
                        try:
                            await self.call(cancel_route, cancel_payload)
                        except ClientError as cancel_error:
                            if cancel_error.status == 0 or cancel_error.status >= 500:
                                continue
                            print(
                                f"Outbox cancel entry {entry_path.name} rejected ({cancel_error.code}): {cancel_error}",
                                flush=True,
                            )
                            continue
                        entry_path.unlink(missing_ok=True)
                        continue
                if error.status == 0 or error.status >= 500:
                    continue
                print(
                    f"Outbox entry {entry_path.name} rejected ({error.code}): {error}",
                    flush=True,
                )
                continue
            entry_path.unlink(missing_ok=True)

    async def perform(self, work: dict[str, Any]) -> ResultPayload:
        if canonical_hash(work["context"]["manifest"]) != work["context"]["manifest_sha256"]:
            raise ClientError("Task context failed its manifest integrity check.")
        deadline = self._current_deadline
        remaining = max(1.0, deadline - time.monotonic() - 2.0) if deadline is not None else None
        operation = work["task"]["operation"]
        if operation == "recipe":
            return await execute_recipe(
                work["context"],
                self.profile.get("recipes", []),
                timeout_seconds=remaining,
            )
        if operation in ACP_OPERATIONS:
            task_id = work["task"]["id"]
            attempt_id = work["attempt"]["id"]
            epoch = work["attempt"]["epoch"]

            async def fetch_input(artifact_id: str) -> dict[str, Any]:
                return await self.call_get(
                    f"/tasks/{task_id}/attempts/{attempt_id}/inputs/{artifact_id}",
                    {"epoch": epoch},
                )

            return await execute_acp_task(
                work,
                self.profile.get("acp_profiles", []),
                fetch_input,
                cancel_grace_seconds=self.cancel_grace_seconds,
                timeout_seconds=remaining,
            )
        reply = await analyze(self.settings, work["context"], timeout_seconds=remaining)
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

    async def stop_for_drift(
        self, attempt_id: str, route: str, epoch: int, drift: dict[str, Any]
    ) -> Any:
        # Ends this task as failed with an explicit reason. Nothing is rerun.
        return await self.submit_with_outbox(
            attempt_id,
            route + "/failure",
            {"epoch": epoch, "reason": "inputs_drifted", "error": describe(drift)[:2000]},
        )

    async def _await_teardown(
        self,
        job: asyncio.Task[ResultPayload],
        route: str,
        epoch: int,
        interval: float,
        *,
        renew_lease: bool = True,
    ) -> None:
        """Keep renewing the lease while awaiting bounded cancellation/drift teardown."""
        if not job.done():
            job.cancel()
        while not job.done():
            done, _ = await asyncio.wait({job}, timeout=interval)
            if done:
                break
            if renew_lease:
                with contextlib.suppress(ClientError):
                    await self.call(
                        route + "/heartbeat", {"epoch": epoch, "drift_cursor": self.drift_cursor}
                    )
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await job

    async def _ack_cancel_if_paused(
        self, attempt_id: str, route: str, epoch: int
    ) -> dict[str, Any]:
        """Try narrowly scoped /cancelled after AGENT_PAUSED; never fabricate a /failure."""
        try:
            return await self.submit_with_outbox(attempt_id, route + "/cancelled", {"epoch": epoch})
        except ClientError as cancel_error:
            if cancel_error.status == 409:
                # Task was paused without cancellation_requested (or lease fenced); drop the
                # unaccepted /cancelled outbox entry and exit cleanly so reconciliation stays intact.
                (config_dir() / "runner-outbox" / f"{attempt_id}.json").unlink(missing_ok=True)
                return {"id": route.split("/")[2], "status": "paused"}
            raise

    async def process(self, work: dict[str, Any]) -> dict[str, Any]:
        task_id = work["task"]["id"]
        attempt_id = work["attempt"]["id"]
        epoch = work["attempt"]["epoch"]
        route = f"/tasks/{task_id}/attempts/{attempt_id}"
        manifest_limits = ((work.get("context") or {}).get("manifest") or {}).get("limits") or {}
        max_runtime = float(
            manifest_limits.get("max_runtime_seconds") or work.get("lease_seconds") or 60
        )
        heartbeat_interval = task_heartbeat_interval(work)
        deadline = time.monotonic() + max_runtime
        self.drift_notice, self.drift_cursor = "", None
        try:
            lease = await self.call(route + "/ack", {"epoch": epoch})
        except ClientError as ack_error:
            if ack_error.status == 409 and ack_error.code == "AGENT_PAUSED":
                return await self._ack_cancel_if_paused(attempt_id, route, epoch)
            raise
        if lease["cancellation_requested"]:
            return await self.submit_with_outbox(attempt_id, route + "/cancelled", {"epoch": epoch})
        if drift := self.observe_drift(lease):
            return await self.stop_for_drift(attempt_id, route, epoch, drift)

        # Phase A: execute the task and renew the lease (including during bounded teardown).
        submission: tuple[str, dict[str, Any]] | None = None
        cancelled_ack = False
        paused_stop = False
        reraise: BaseException | None = None
        self._current_deadline = deadline
        job = asyncio.create_task(self.perform(work))
        try:
            while not job.done():
                done, _ = await asyncio.wait({job}, timeout=heartbeat_interval)
                if done:
                    break
                try:
                    lease = await self.call(
                        route + "/heartbeat", {"epoch": epoch, "drift_cursor": self.drift_cursor}
                    )
                except ClientError as hb_error:
                    if hb_error.status == 409 and hb_error.code == "AGENT_PAUSED":
                        await self._await_teardown(
                            job, route, epoch, heartbeat_interval, renew_lease=False
                        )
                        paused_stop = True
                        break
                    if job.done() and (hb_error.status == 0 or hb_error.status >= 500):
                        # The job finished while a transient heartbeat failed: preserve its
                        # completed outcome in the outbox instead of discarding it!
                        break
                    raise
                if lease["cancellation_requested"]:
                    await self._await_teardown(job, route, epoch, heartbeat_interval)
                    cancelled_ack = True
                    break
                if (drift := self.observe_drift(lease)) and not job.done():
                    await self._await_teardown(job, route, epoch, heartbeat_interval)
                    submission = (
                        route + "/failure",
                        {
                            "epoch": epoch,
                            "reason": "inputs_drifted",
                            "error": describe(drift)[:2000],
                        },
                    )
                    break
            if not cancelled_ack and not paused_stop and submission is None:
                result = job.result()
                submission = (
                    route + "/result",
                    {
                        "epoch": epoch,
                        "input_manifest_sha256": work["context"]["manifest_sha256"],
                        "result": result.published(),
                    },
                )
        except ProviderFailure as error:
            provider_payload: dict[str, Any] = {
                "epoch": epoch,
                "error": redact_secrets(str(error))[:2000] or "Local provider execution failed.",
            }
            if error.reason is not None:
                provider_payload["reason"] = error.reason
            submission = (route + "/failure", provider_payload)
        except AcpFailure as error:
            if error.reason == "acp_auth_required" and self.acp_tracker is not None:
                profile_name = work["context"]["manifest"]["operation"]["profile_name"]
                statuses = self.acp_tracker.record_auth_required(profile_name)
                with contextlib.suppress(ClientError):
                    await self.call(
                        f"/runners/{self.runner_id}/heartbeat",
                        {"acp_profile_statuses": statuses},
                    )
            failure_payload: dict[str, Any] = {
                "epoch": epoch,
                "error": redact_secrets(str(error))[:2000] or "ACP execution failed.",
            }
            if error.reason is not None:
                failure_payload["reason"] = error.reason
            if error.evidence is not None:
                failure_payload["evidence"] = error.evidence
            submission = (route + "/failure", failure_payload)
        except ClientError as error:
            if error.status == 409 and error.code == "AGENT_PAUSED":
                paused_stop = True
            elif (
                error.status == 0
                or error.status >= 500
                or error.code
                in {
                    "LEASE_EXPIRED",
                    "RUNNER_REVOKED",
                    "UNAUTHORIZED",
                    "OUTCOME_UNCERTAIN",
                }
            ):
                raise
            else:
                submission = (route + "/failure", {"epoch": epoch, "error": str(error)[:2000]})
                reraise = error
        except asyncio.CancelledError:
            raise
        except Exception as error:
            submission = (
                route + "/failure",
                {
                    "epoch": epoch,
                    "error": redact_secrets(str(error))[:2000] or type(error).__name__,
                },
            )
            reraise = error
        finally:
            self._current_deadline = None
            if not job.done():
                job.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await job

        # Phase B: persist and transmit the outcome. Upload errors must NEVER overwrite a
        # saved /result (or /failure) outbox entry with a synthetic /failure payload.
        if cancelled_ack:
            return await self.submit_with_outbox(attempt_id, route + "/cancelled", {"epoch": epoch})
        if paused_stop:
            return await self._ack_cancel_if_paused(attempt_id, route, epoch)
        assert submission is not None
        sub_route, sub_payload = submission
        if reraise is not None:
            with contextlib.suppress(ClientError):
                await self.submit_with_outbox(attempt_id, sub_route, sub_payload)
            raise reraise
        return await self.submit_with_outbox(attempt_id, sub_route, sub_payload)

    async def run(self, *, once: bool = False, poll_seconds: int = 5) -> None:
        try:
            first = True
            while True:
                await self.drain_outbox()
                if self.acp_tracker is not None:
                    statuses = self.acp_tracker.refresh(initial=first)
                    if first:
                        summary = ", ".join(
                            f"{name}={state}" for name, state in sorted(statuses.items())
                        )
                        print(f"ACP profile status: {summary}", flush=True)
                    await self.call(
                        f"/runners/{self.runner_id}/heartbeat",
                        {"acp_profile_statuses": statuses},
                    )
                    can_claim = any(state == "ready" for state in statuses.values())
                else:
                    await self.call(f"/runners/{self.runner_id}/heartbeat")
                    can_claim = True
                first = False
                work: dict[str, Any] = (
                    await self.call(f"/runners/{self.runner_id}/claim")
                    if can_claim
                    else {"task": None}
                )
                task = work.get("task")
                if isinstance(task, dict):
                    print(f"Claimed {task['id']}: {task['title']}", flush=True)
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
