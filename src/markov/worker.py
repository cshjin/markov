import asyncio
import contextlib
import logging
import platform
import time
from typing import Any

from sqlalchemy import select

from markov.config import Settings
from markov.db import Database, persist
from markov.errors import Problem
from markov.events import emit
from markov.models import Agent, Message, Runner, WorkRequest
from markov.policy import agent_access, lock_claim_identity, recipient_access, workspace_access
from markov.providers import ModelError, ModelReply, analyze
from markov.security import canonical_hash
from markov.tasks import (
    check_lease,
    claim_task,
    expire_leases,
    fail_attempt,
    renew_lease,
    scope_fields,
    submit_result,
)

logger = logging.getLogger("markov.worker")


class HostedWorker:
    def __init__(self, database: Database, settings: Settings) -> None:
        self.database = database
        self.settings = settings
        self.jobs: set[asyncio.Task[None]] = set()

    def tick(self) -> list[tuple[str, str, str, int, dict[str, Any]]]:
        claimed: list[tuple[str, str, str, int, dict[str, Any]]] = []
        with self.database.session(write=True) as db:
            expire_leases(db)
        from markov.research_execution import expire_run_leases

        with self.database.session(write=True) as db:
            expire_run_leases(db)
        # Recovery locks tasks; commit it before claims. Each claim has its own
        # transaction: fleet -> agent -> runner -> task. Do not retain identity
        # locks while moving to another fleet, or pre-lock agents before a fleet.
        with self.database.session() as db:
            agent_ids = list(
                db.scalars(
                    select(Agent.id)
                    .where(Agent.execution_mode == "hosted", Agent.paused.is_(False))
                    .order_by(Agent.id)
                )
            )
        for agent_id in agent_ids:
            if len(self.jobs) + len(claimed) >= self.settings.worker_concurrency:
                break
            with self.database.session(write=True) as db:
                try:
                    agent = db.get(Agent, agent_id)
                    if not agent or agent.paused:
                        continue
                    agent_access(db, agent.owner_id, agent.id, owner=True)
                    lock_claim_identity(db, agent.owner_id, agent.id)
                except Problem:
                    continue
                runner = db.scalar(
                    select(Runner).where(Runner.agent_id == agent.id, Runner.adapter == "hosted")
                )
                if not runner:
                    runner = persist(
                        db,
                        Runner(
                            tenant_id=agent.tenant_id,
                            project_id=agent.project_id,
                            agent_id=agent.id,
                            owner_id=agent.owner_id,
                            name="Markov shared-context runtime",
                            platform=platform.system(),
                            adapter="hosted",
                            capabilities=["analyze"],
                        ),
                    )
                runner.last_seen = time.time()
                result = claim_task(db, runner, self.settings)
                if result:
                    task, attempt, package = result
                    renew_lease(
                        db,
                        runner,
                        task.id,
                        attempt.id,
                        attempt.epoch,
                        self.settings,
                        acknowledge=True,
                    )
                    claimed.append((runner.id, task.id, attempt.id, attempt.epoch, package))
        return claimed

    def _collaboration_message(
        self,
        runner_id: str,
        task_id: str,
        attempt_id: str,
        epoch: int,
        actor: dict[str, Any],
        recipient: dict[str, Any],
        body: str,
        intent: str,
    ) -> None:
        with self.database.session(write=True) as db:
            runner = db.get(Runner, runner_id)
            assert runner is not None
            task, _, workspace = check_lease(db, runner, task_id, attempt_id, epoch)
            if actor["id"] not in {task.agent_id, task.peer_agent_id} or recipient["id"] not in {
                task.agent_id,
                task.peer_agent_id,
            }:
                raise Problem(
                    403, "FORBIDDEN", "The peer is outside this task's approved delegation."
                )
            owner_id = recipient_access(db, workspace, "agent", actor["id"])
            recipient_access(db, workspace, "agent", recipient["id"])
            agent = db.get(Agent, actor["id"])
            if (
                not agent
                or agent.paused
                or (agent.id == task.peer_agent_id and agent.policy != "auto")
            ):
                raise Problem(
                    409,
                    "AGENT_PAUSED",
                    "The peer's delegation changed before the review could finish.",
                )
            message = persist(
                db,
                Message(
                    **scope_fields(workspace),
                    actor_kind="agent",
                    actor_id=actor["id"],
                    on_behalf_of=owner_id,
                    body=body,
                    intent=intent,
                    recipients=[{"kind": "agent", "id": recipient["id"]}],
                    checkpoint_id=task.checkpoint_id,
                    task_id=task.id,
                    provenance={"rerun": False, "mode": "shared_context", "attempt_id": attempt_id},
                ),
            )
            emit(
                db,
                workspace,
                f"agent.{intent}",
                f"@{actor['handle']} → @{recipient['handle']}: {intent.replace('_', ' ')}",
                actor["id"],
                actor_kind="agent",
                on_behalf_of=owner_id,
                refs={"message_id": message.id, "task_id": task.id, "attempt_id": attempt_id},
            )

    async def _perform(
        self, runner_id: str, task_id: str, attempt_id: str, epoch: int, package: dict[str, Any]
    ) -> ModelReply:
        primary = await analyze(self.settings, package)
        calls = [primary.metadata]
        peer = package["manifest"].get("peer")
        if peer:
            actor = package["manifest"]["agent"]
            await asyncio.to_thread(
                self._collaboration_message,
                runner_id,
                task_id,
                attempt_id,
                epoch,
                actor,
                peer,
                "Please review this draft against the shared checkpoint. Identify unsupported claims and missing evidence.\n\n"
                + primary.result.summary,
                "peer_review_requested",
            )
            review = await analyze(
                self.settings,
                package,
                persona=peer,
                collaboration={
                    "mode": "review",
                    "instruction": "Review the other agent's draft critically. Identify weaknesses, improvements, and unknowns using only the shared sources.",
                    "draft": primary.result.model_dump(exclude={"evidence"}),
                },
            )
            calls.append(review.metadata)
            await asyncio.to_thread(
                self._collaboration_message,
                runner_id,
                task_id,
                attempt_id,
                epoch,
                peer,
                actor,
                review.result.summary,
                "peer_review_submitted",
            )
            final = await analyze(
                self.settings,
                package,
                collaboration={
                    "mode": "synthesize",
                    "instruction": "Revise the draft in light of the peer review. Explicitly retain disagreements and uncertainties; peer agreement is not independent execution verification.",
                    "draft": primary.result.model_dump(exclude={"evidence"}),
                    "peer_review": review.result.model_dump(exclude={"evidence"}),
                },
            )
            calls.append(final.metadata)
            primary = final
        metadata = dict(primary.metadata)
        metadata["calls"] = calls
        metadata["rounds"] = len(calls)
        metadata["input_tokens"] = (
            sum(c["input_tokens"] for c in calls)
            if all(isinstance(c.get("input_tokens"), int) for c in calls)
            else None
        )
        metadata["output_tokens"] = (
            sum(c["output_tokens"] for c in calls)
            if all(isinstance(c.get("output_tokens"), int) for c in calls)
            else None
        )
        metadata["cost_usd"] = (
            sum(c["cost_usd"] for c in calls)
            if all(c.get("cost_usd") is not None for c in calls)
            else None
        )
        metadata["duration_seconds"] = (
            sum(c["duration_seconds"] for c in calls)
            if all(type(c.get("duration_seconds")) in {int, float} for c in calls)
            else None
        )
        primary.result.evidence = metadata
        return primary

    def _renew(self, runner_id: str, task_id: str, attempt_id: str, epoch: int) -> bool:
        with self.database.session(write=True) as db:
            runner = db.get(Runner, runner_id)
            assert runner is not None
            state = renew_lease(db, runner, task_id, attempt_id, epoch, self.settings)
            if state["cancellation_requested"]:
                fail_attempt(
                    db,
                    runner,
                    task_id,
                    attempt_id,
                    epoch,
                    "Hosted model request cancelled.",
                    cancelled=True,
                )
                return False
        return True

    def _finish(
        self,
        runner_id: str,
        task_id: str,
        attempt_id: str,
        epoch: int,
        manifest_hash: str,
        reply: ModelReply,
    ) -> None:
        with self.database.session(write=True) as db:
            runner = db.get(Runner, runner_id)
            assert runner is not None
            task = submit_result(
                db, runner, task_id, attempt_id, epoch, manifest_hash, reply.result
            )
            if reply.human_question:
                workspace = workspace_access(db, runner.owner_id, task.workspace_id)
                question = persist(
                    db,
                    WorkRequest(
                        **scope_fields(workspace),
                        checkpoint_id=task.checkpoint_id,
                        task_id=task.id,
                        requester_id=runner.owner_id,
                        actor_kind="agent",
                        actor_id=task.agent_id,
                        target_kind="human",
                        target_id=runner.owner_id,
                        kind="clarification",
                        title=f"Clarification: {task.title}"[:180],
                        body=reply.human_question,
                        idempotency_key=f"{attempt_id}:human-question",
                        payload_sha256=canonical_hash(reply.human_question),
                    ),
                )
                emit(
                    db,
                    workspace,
                    "agent.clarification_requested",
                    question.title,
                    task.agent_id,
                    actor_kind="agent",
                    on_behalf_of=runner.owner_id,
                    refs={"request_id": question.id, "task_id": task.id},
                    notify=[("human", runner.owner_id)],
                    inbox_kind="human_request",
                )

    def _fail(self, runner_id: str, task_id: str, attempt_id: str, epoch: int, error: str) -> None:
        with self.database.session(write=True) as db:
            runner = db.get(Runner, runner_id)
            if runner:
                with contextlib.suppress(Problem):
                    fail_attempt(db, runner, task_id, attempt_id, epoch, error)

    async def run_claimed(
        self, runner_id: str, task_id: str, attempt_id: str, epoch: int, package: dict[str, Any]
    ) -> None:
        execution = asyncio.create_task(
            self._perform(runner_id, task_id, attempt_id, epoch, package)
        )
        try:
            while not execution.done():
                done, _ = await asyncio.wait(
                    {execution}, timeout=max(2, self.settings.lease_seconds / 3)
                )
                if done:
                    break
                if not await asyncio.to_thread(self._renew, runner_id, task_id, attempt_id, epoch):
                    execution.cancel()
                    return
            reply = execution.result()
            await asyncio.to_thread(
                self._finish,
                runner_id,
                task_id,
                attempt_id,
                epoch,
                package["manifest_sha256"],
                reply,
            )
        except (ModelError, Problem) as error:
            logger.warning(
                "task_id=%s attempt_id=%s outcome=failed error_type=%s",
                task_id,
                attempt_id,
                type(error).__name__,
            )
            await asyncio.to_thread(self._fail, runner_id, task_id, attempt_id, epoch, str(error))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "task_id=%s attempt_id=%s unexpected worker error", task_id, attempt_id
            )
            await asyncio.to_thread(
                self._fail,
                runner_id,
                task_id,
                attempt_id,
                epoch,
                "An internal worker error occurred. See server logs using this task ID.",
            )
        finally:
            if not execution.done():
                execution.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await execution

    async def run(self) -> None:
        try:
            while True:
                try:
                    # Lock waits belong on worker threads. Blocking the ASGI loop
                    # can prevent an HTTP dependency from releasing its DB session.
                    for claimed in await asyncio.to_thread(self.tick):
                        job = asyncio.create_task(self.run_claimed(*claimed))
                        self.jobs.add(job)
                        job.add_done_callback(self.jobs.discard)
                except Exception:
                    logger.exception("Worker tick failed; durable queued work is retained")
                await asyncio.sleep(self.settings.worker_poll_seconds)
        finally:
            for job in self.jobs:
                job.cancel()
            await asyncio.gather(*self.jobs, return_exceptions=True)
