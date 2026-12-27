import asyncio
import contextlib
import logging
import math
import platform
import time
from typing import Any

from sqlalchemy import select

from markov.boundaries import check_secondary_seat_eligibility
from markov.config import Settings
from markov.db import Database, persist
from markov.errors import Problem
from markov.events import emit
from markov.models import Agent, Message, Runner, Task, WorkRequest
from markov.objections import (
    DISPOSITION_CONTRACT,
    OBJECTION_CONTRACT,
    REPAIR_CONTRACT,
    ROLE_INSTRUCTIONS,
    SEAT_LABELS,
    incomplete_ledger_diagnostic,
    normalize_dispositions,
    normalize_objections,
    seats,
)
from markov.policy import (
    agent_access,
    agent_auto_accepts,
    lock_claim_identity,
    recipient_access,
    workspace_access,
)
from markov.providers import (
    ModelError,
    ModelReply,
    analyze,
    call_timeout_budget,
    resolve_seat_settings,
)
from markov.schemas import ObjectionLedger
from markov.security import canonical_hash
from markov.snapshots import redact_secrets
from markov.tasks import (
    check_lease,
    claim_task,
    expire_leases,
    fail_attempt,
    leases_due,
    renew_lease,
    scope_fields,
    standing_event_refs,
    submit_result,
    task_origin_message_id,
)

logger = logging.getLogger("markov.worker")


def heartbeat_interval_seconds(lease_seconds: float) -> float:
    """Schedule lease renewals cleanly inside short runtime budgets (e.g. 5s for a 15s runtime)."""
    return max(1.0, lease_seconds / 3.0)


def remaining_timeout_seconds(deadline: float | None, *, margin: float = 2.0) -> float | None:
    if deadline is None:
        return None
    return max(1.0, deadline - time.monotonic() - margin)


class _DiagnosticFailure(Problem):
    """A task failure carrying bounded diagnostic metadata for human inspection."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        reason: str,
        diagnostic: dict[str, Any],
    ) -> None:
        super().__init__(status, code, message)
        self.reason = reason
        self.diagnostic = diagnostic


def _safe_provenance_str(value: Any, limit: int = 200) -> str | None:
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned:
            return cleaned[:limit]
    return None


def _aggregate_metadata(primary: ModelReply, calls: list[dict[str, Any]]) -> dict[str, Any]:
    metadata = dict(primary.metadata)
    metadata["calls"] = calls
    metadata["models"] = list(
        dict.fromkeys(c["model"] for c in calls if isinstance(c.get("model"), str) and c["model"])
    )
    providers = list(
        dict.fromkeys(
            c["provider"] for c in calls if isinstance(c.get("provider"), str) and c["provider"]
        )
    )
    if providers:
        metadata["providers"] = providers
    metadata["rounds"] = len(calls)
    metadata["input_tokens"] = (
        sum(c["input_tokens"] for c in calls)
        if all(type(c.get("input_tokens")) is int and c["input_tokens"] >= 0 for c in calls)
        else None
    )
    metadata["output_tokens"] = (
        sum(c["output_tokens"] for c in calls)
        if all(type(c.get("output_tokens")) is int and c["output_tokens"] >= 0 for c in calls)
        else None
    )
    metadata["cost_usd"] = (
        sum(c["cost_usd"] for c in calls)
        if all(
            type(c.get("cost_usd")) in {int, float}
            and math.isfinite(c["cost_usd"])
            and c["cost_usd"] >= 0
            for c in calls
        )
        else None
    )
    metadata["duration_seconds"] = (
        sum(c["duration_seconds"] for c in calls)
        if all(
            type(c.get("duration_seconds")) in {int, float}
            and math.isfinite(c["duration_seconds"])
            and c["duration_seconds"] >= 0
            for c in calls
        )
        else None
    )
    return metadata


def _relevant_problems(
    initial: list[str], repaired_problems: list[str], missing: list[str]
) -> list[str]:
    """Keep and deduplicate problems relevant to objections that are still missing."""
    missing_set = set(missing)
    kept: list[str] = []
    for item in [*initial, *repaired_problems]:
        prefix, sep, _ = item.partition(":")
        if sep and prefix.startswith("obj-") and prefix not in missing_set:
            continue
        kept.append(item)
    return list(dict.fromkeys(kept))


def package_peer_ids(task: Task) -> list[str]:
    manifest = task.manifest or {}
    peers = [m.get("id") for m in manifest.get("roundtable") or [] if isinstance(m, dict)]
    peers.append((manifest.get("gap_finder") or {}).get("id"))
    return [p for p in peers if isinstance(p, str)]


def objection_lines(objections: list[dict[str, Any]]) -> str:
    """The objections as plain text under a seat's review message."""
    if not objections:
        return "\n\nNo objections raised."
    lines = []
    for item in objections:
        target = item["target"]
        about = (
            f'"{target["quote"][:120]}"'
            if target["kind"] == "claim"
            else target.get("path") or target.get("criterion_id")
        )
        lines.append(
            f"- {item['id']} ({item['severity']}, {item['kind'].replace('_', ' ')}) on {about}: "
            f"{item['rationale']}"
        )
    return "\n\nObjections:\n" + "\n".join(lines)


class HostedWorker:
    def __init__(self, database: Database, settings: Settings) -> None:
        self.database = database
        self.settings = settings
        self.jobs: set[asyncio.Task[None]] = set()

    def tick(self) -> list[tuple[str, str, str, int, dict[str, Any]]]:
        claimed: list[tuple[str, str, str, int, dict[str, Any]]] = []
        with self.database.session() as db:
            due = leases_due(db)
        if due:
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
            queued = (
                bool(
                    db.scalar(
                        select(Task.id)
                        .where(Task.status == "queued", Task.operation == "analyze")
                        .limit(1)
                    )
                )
                if agent_ids
                else False
            )
        if not queued:
            return claimed
        for agent_id in agent_ids:
            if len(self.jobs) + len(claimed) >= self.settings.worker_concurrency:
                break
            with self.database.session() as db:
                agent = db.get(Agent, agent_id)
                if not agent or agent.paused:
                    continue
                runner = db.scalar(
                    select(Runner).where(Runner.agent_id == agent.id, Runner.adapter == "hosted")
                )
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
        provenance: dict[str, Any] | None = None,
    ) -> None:
        with self.database.session(write=True) as db:
            runner = db.get(Runner, runner_id)
            assert runner is not None
            task, _, workspace = check_lease(db, runner, task_id, attempt_id, epoch)
            allowed = {task.agent_id, task.peer_agent_id, *(package_peer_ids(task))}
            if actor["id"] not in allowed or recipient["id"] not in allowed:
                raise Problem(
                    403, "FORBIDDEN", "The peer is outside this task's approved delegation."
                )
            owner_id = recipient_access(db, workspace, "agent", actor["id"])
            recipient_access(db, workspace, "agent", recipient["id"])
            for principal in (actor, recipient):
                seat_agent = db.get(Agent, principal["id"], populate_existing=True)
                is_secondary = seat_agent is not None and seat_agent.id != task.agent_id
                if not seat_agent or seat_agent.paused:
                    raise Problem(
                        409,
                        "AGENT_PAUSED",
                        "A peer's delegation changed before the collaboration could finish.",
                    )
                if is_secondary:
                    if not agent_auto_accepts(seat_agent, task.requester_id):
                        raise Problem(
                            409,
                            "AGENT_PAUSED",
                            "A peer's delegation changed before the collaboration could finish.",
                        )
                    try:
                        check_secondary_seat_eligibility(db, seat_agent, "secondary")
                    except Problem as error:
                        raise Problem(409, "AGENT_PAUSED", error.message) from error
            safe_provenance = dict(provenance or {})
            if "model" in safe_provenance:
                safe_provenance["model"] = _safe_provenance_str(safe_provenance["model"], 200)
            if "model_profile" in safe_provenance:
                safe_provenance["model_profile"] = _safe_provenance_str(
                    safe_provenance["model_profile"], 64
                )
            parent_message_id = task_origin_message_id(db, task)
            message = persist(
                db,
                Message(
                    **scope_fields(workspace),
                    actor_kind="agent",
                    actor_id=actor["id"],
                    on_behalf_of=owner_id,
                    body=redact_secrets(body),
                    intent=intent,
                    recipients=[{"kind": "agent", "id": recipient["id"]}],
                    checkpoint_id=task.checkpoint_id,
                    task_id=task.id,
                    parent_message_id=parent_message_id,
                    provenance={
                        "rerun": False,
                        "mode": "shared_context",
                        "attempt_id": attempt_id,
                        "collaboration_mode": (task.manifest or {}).get("collaboration_mode"),
                        **safe_provenance,
                    },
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
                refs={
                    "message_id": message.id,
                    "task_id": task.id,
                    "attempt_id": attempt_id,
                    **standing_event_refs(task),
                },
            )

    def _check_secondary_seats(
        self,
        runner_id: str,
        task_id: str,
        attempt_id: str,
        epoch: int,
        seat_agents: list[dict[str, Any]],
    ) -> None:
        if not seat_agents:
            return
        with self.database.session() as db:
            runner = db.get(Runner, runner_id)
            assert runner is not None
            task, _, workspace = check_lease(db, runner, task_id, attempt_id, epoch, lock=False)
            for seat in seat_agents:
                recipient_access(db, workspace, "agent", seat["id"])
                agent = db.get(Agent, seat["id"], populate_existing=True)
                if not agent or agent.paused or not agent_auto_accepts(agent, task.requester_id):
                    raise Problem(
                        409,
                        "AGENT_PAUSED",
                        "A peer's delegation changed before the collaboration could finish.",
                    )
                try:
                    check_secondary_seat_eligibility(db, agent, "secondary")
                except Problem as error:
                    raise Problem(409, "AGENT_PAUSED", error.message) from error

    async def _perform(
        self,
        runner_id: str,
        task_id: str,
        attempt_id: str,
        epoch: int,
        package: dict[str, Any],
        *,
        deadline: float | None = None,
    ) -> ModelReply:
        manifest = package["manifest"]
        # Validate every frozen hosted seat's model profile before spending any model call.
        for seat in (
            manifest.get("agent"),
            manifest.get("peer"),
            manifest.get("gap_finder"),
            *(manifest.get("roundtable") or []),
        ):
            if isinstance(seat, dict):
                resolve_seat_settings(self.settings, seat)
        with call_timeout_budget(remaining_timeout_seconds(deadline)):
            primary = await analyze(self.settings, package)
        calls = [primary.metadata]
        roundtable = manifest.get("roundtable") or []
        if roundtable:
            await asyncio.to_thread(
                self._check_secondary_seats,
                runner_id,
                task_id,
                attempt_id,
                epoch,
                roundtable,
            )
            actor = manifest["agent"]
            with call_timeout_budget(remaining_timeout_seconds(deadline)):
                answers = await asyncio.gather(
                    *(
                        analyze(
                            self.settings,
                            package,
                            persona=member,
                            collaboration={
                                "mode": "independent",
                                "instruction": (
                                    "Answer the request independently from the shared checkpoint. "
                                    "You cannot see other participants' answers. State your own "
                                    "reasoning, citations, and unknowns."
                                ),
                            },
                        )
                        for member in roundtable
                    )
                )
            for member, answer in zip(roundtable, answers, strict=True):
                calls.append(answer.metadata)
                await asyncio.to_thread(
                    self._collaboration_message,
                    runner_id,
                    task_id,
                    attempt_id,
                    epoch,
                    member,
                    actor,
                    answer.result.summary,
                    "roundtable_answer",
                    {
                        "role": "independent",
                        "model": answer.metadata.get("model"),
                        "model_profile": answer.metadata.get("model_profile"),
                    },
                )
            section_note = (
                " Because this task targets a specific section, explicitly retain, revise, or omit "
                "any proposed_edit in your final JSON response."
                if manifest.get("section_target")
                else ""
            )
            with call_timeout_budget(remaining_timeout_seconds(deadline)):
                final = await analyze(
                    self.settings,
                    package,
                    collaboration={
                        "mode": "synthesize",
                        "instruction": (
                            "Synthesize the lead draft and the independent roundtable answers. "
                            "Preserve disagreements explicitly; do not average them away. Note "
                            "where answers converge, where they diverge, and what remains unknown. "
                            "Peer agreement is not independent verification." + section_note
                        ),
                        "draft": primary.result.model_dump(exclude={"evidence"}),
                        "roundtable": [
                            {
                                "agent": member["handle"],
                                "answer": answer.result.model_dump(exclude={"evidence"}),
                            }
                            for member, answer in zip(roundtable, answers, strict=True)
                        ],
                    },
                )
            calls.append(final.metadata)
            primary = final
        critics = seats(manifest)
        peer = manifest.get("peer")
        if critics:
            primary = await self._critique(
                runner_id,
                task_id,
                attempt_id,
                epoch,
                package,
                primary,
                critics,
                calls,
                deadline=deadline,
            )
        elif peer:
            # Manifests frozen before the objection ledger keep the prose review.
            await asyncio.to_thread(
                self._check_secondary_seats,
                runner_id,
                task_id,
                attempt_id,
                epoch,
                [peer],
            )
            actor = manifest["agent"]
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
                {
                    "model": primary.metadata.get("model"),
                    "model_profile": primary.metadata.get("model_profile"),
                },
            )
            await asyncio.to_thread(
                self._check_secondary_seats,
                runner_id,
                task_id,
                attempt_id,
                epoch,
                [peer],
            )
            with call_timeout_budget(remaining_timeout_seconds(deadline)):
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
                {
                    "model": review.metadata.get("model"),
                    "model_profile": review.metadata.get("model_profile"),
                },
            )
            section_note = (
                " Because this task targets a specific section, explicitly retain, revise, or omit "
                "any proposed_edit in your final JSON response."
                if manifest.get("section_target")
                else ""
            )
            with call_timeout_budget(remaining_timeout_seconds(deadline)):
                final = await analyze(
                    self.settings,
                    package,
                    collaboration={
                        "mode": "synthesize",
                        "instruction": (
                            "Revise the draft in light of the peer review. Explicitly retain "
                            "disagreements and uncertainties; peer agreement is not independent "
                            "execution verification." + section_note
                        ),
                        "draft": primary.result.model_dump(exclude={"evidence"}),
                        "peer_review": review.result.model_dump(exclude={"evidence"}),
                    },
                )
            calls.append(final.metadata)
            primary = final
        primary.result.evidence = _aggregate_metadata(primary, calls)
        return primary

    async def _critique(
        self,
        runner_id: str,
        task_id: str,
        attempt_id: str,
        epoch: int,
        package: dict[str, Any],
        draft: ModelReply,
        critics: list[dict[str, Any]],
        calls: list[dict[str, Any]],
        *,
        deadline: float | None = None,
    ) -> ModelReply:
        """One critique-and-revise round: seats object, then the synthesis disposes of each."""
        manifest = package["manifest"]
        lead = manifest["agent"]
        shown = draft.result.model_dump(exclude={"evidence", "ledger"})
        await asyncio.to_thread(
            self._check_secondary_seats,
            runner_id,
            task_id,
            attempt_id,
            epoch,
            [seat["agent"] for seat in critics],
        )
        for seat in critics:
            await asyncio.to_thread(
                self._collaboration_message,
                runner_id,
                task_id,
                attempt_id,
                epoch,
                lead,
                seat["agent"],
                f"Please review this draft as the {SEAT_LABELS[seat['role']]}, against the "
                "shared checkpoint only.\n\n" + draft.result.summary,
                "peer_review_requested",
                {
                    "role": seat["role"],
                    "model": draft.metadata.get("model"),
                    "model_profile": draft.metadata.get("model_profile"),
                },
            )
        await asyncio.to_thread(
            self._check_secondary_seats,
            runner_id,
            task_id,
            attempt_id,
            epoch,
            [seat["agent"] for seat in critics],
        )
        with call_timeout_budget(remaining_timeout_seconds(deadline)):
            reviews = await asyncio.gather(
                *(
                    analyze(
                        self.settings,
                        package,
                        persona=seat["agent"],
                        collaboration={
                            "mode": "review",
                            "role": seat["role"],
                            "instruction": ROLE_INSTRUCTIONS[seat["role"]]
                            + " Use only the shared sources. You cannot see the other seat's review."
                            + " If the context carries open objections from earlier results, raise"
                            + " again each one this draft still does not answer; they are not"
                            + " carried further otherwise.",
                            "draft": shown,
                            "objection_contract": OBJECTION_CONTRACT,
                        },
                    )
                    for seat in critics
                )
            )
        objections: list[dict[str, Any]] = []
        notes: list[str] = []
        outcomes: list[dict[str, Any]] = []
        critiques = []
        for seat, review in zip(critics, reviews, strict=True):
            calls.append(review.metadata)
            raised, dropped, outcome = normalize_objections(
                review.extra.get("objections"), seat, manifest, len(objections) + 1
            )
            objections.extend(raised)
            notes.extend(dropped)
            outcomes.append(outcome)
            await asyncio.to_thread(
                self._collaboration_message,
                runner_id,
                task_id,
                attempt_id,
                epoch,
                seat["agent"],
                lead,
                review.result.summary
                + (
                    objection_lines(raised)
                    if outcome["structured"]
                    else "\n\nNo structured objections were returned."
                ),
                "peer_review_submitted",
                {
                    "role": seat["role"],
                    "objection_ids": [item["id"] for item in raised],
                    "structured": outcome["structured"],
                    "model": review.metadata.get("model"),
                    "model_profile": review.metadata.get("model_profile"),
                },
            )
            critiques.append(
                {
                    "role": seat["role"],
                    "agent": seat["agent"]["handle"],
                    "review": review.result.model_dump(exclude={"evidence", "ledger"}),
                }
            )
        section_note = (
            " Because this task targets a specific section, explicitly retain, revise, or omit "
            "any proposed_edit in your final JSON response."
            if manifest.get("section_target")
            else ""
        )
        with call_timeout_budget(remaining_timeout_seconds(deadline)):
            final = await analyze(
                self.settings,
                package,
                collaboration={
                    "mode": "synthesize",
                    "instruction": (
                        "Revise the draft in light of the critiques. Answer every objection by "
                        "its id: address it in the revised text, reject it with a reason, or "
                        "leave it open. Keep disagreements and uncertainties explicit; peer "
                        "agreement is not independent verification." + section_note
                    ),
                    "draft": shown,
                    "critiques": critiques,
                    "objections": objections,
                    "disposition_contract": DISPOSITION_CONTRACT,
                },
            )
        calls.append(final.metadata)
        identifiers = [item["id"] for item in objections]
        dispositions, initial_problems, answered = normalize_dispositions(
            final.extra.get("dispositions"), identifiers
        )
        notes.extend(answered)
        missing = [i for i in identifiers if i not in {d["objection_id"] for d in dispositions}]
        problems = list(initial_problems)
        if missing:
            # One bounded repair within the same round: answers only, the text stays final.
            try:
                with call_timeout_budget(remaining_timeout_seconds(deadline)):
                    repair = await analyze(
                        self.settings,
                        package,
                        collaboration={
                            "mode": "dispositions",
                            "instruction": (
                                "Your revised summary is final. Answer only these objections, by id, "
                                "against it. Do not rewrite the summary."
                            ),
                            "summary": final.result.summary,
                            "objections": [item for item in objections if item["id"] in missing],
                            "problems": problems,
                            "disposition_contract": REPAIR_CONTRACT,
                        },
                    )
            except ModelError as repair_error:
                problems = list(dict.fromkeys([*problems, f"repair call failed: {repair_error}"]))
            else:
                calls.append(repair.metadata)
                already_answered = set(identifiers) - set(missing)
                raw_repair = repair.extra.get("dispositions")
                # A repair often repeats every answer; ignore already-satisfied objections so
                # repeating them adds neither false notes nor false problems.
                filtered_repair = (
                    [
                        item
                        for item in raw_repair
                        if not (
                            isinstance(item, dict)
                            and str(item.get("objection_id") or "").strip().lower()
                            in already_answered
                        )
                    ]
                    if isinstance(raw_repair, list)
                    else raw_repair
                )
                repaired, repair_problems, answered = normalize_dispositions(
                    filtered_repair, missing
                )
                notes.extend(answered)
                dispositions.extend(repaired)
                missing = [i for i in missing if i not in {d["objection_id"] for d in repaired}]
                problems = _relevant_problems(initial_problems, repair_problems, missing)
        if missing:
            metadata = _aggregate_metadata(final, calls)
            diagnostic = incomplete_ledger_diagnostic(
                final.result.summary,
                objections=objections,
                dispositions=dispositions,
                missing=missing,
                problems=problems,
                seats=outcomes,
                metadata=metadata,
            )
            raise _DiagnosticFailure(
                422,
                "INCOMPLETE_LEDGER",
                "The synthesis gave no usable disposition for "
                + ", ".join(missing)
                + (f" ({'; '.join(problems)})" if problems else "")
                + "; an objection is never dropped silently. The result was not published.",
                reason="incomplete_ledger",
                diagnostic=diagnostic,
            )
        # Structural validation warnings (e.g. dropped proposed_edit) always stay first so
        # even many unrecognized-disposition ledger notes cannot evict them past 40 items.
        structural = list(dict.fromkeys(final.extra.get("system_notes") or []))
        ledger_notes = [item for item in dict.fromkeys(notes) if item not in structural]
        model_unknowns = [
            item
            for item in final.result.unknowns
            if item not in structural and item not in ledger_notes
        ]
        room_for_ledger = max(0, 40 - len(structural))
        if len(ledger_notes) > room_for_ledger and room_for_ledger > 0:
            omitted_ledger = len(ledger_notes) - (room_for_ledger - 1)
            kept_ledger = [
                *ledger_notes[: room_for_ledger - 1],
                f"... and {omitted_ledger} more objection-ledger note(s).",
            ]
        else:
            kept_ledger = ledger_notes[:room_for_ledger]
        final.result.unknowns = [*structural, *kept_ledger, *model_unknowns][:40]
        final.result.ledger = ObjectionLedger.model_validate(
            {"seats": outcomes, "objections": objections, "dispositions": dispositions}
        )
        return final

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
                origin_message_id = task_origin_message_id(db, task)
                clarification_msg = persist(
                    db,
                    Message(
                        **scope_fields(workspace),
                        actor_kind="agent",
                        actor_id=task.agent_id,
                        on_behalf_of=runner.owner_id,
                        body=redact_secrets(reply.human_question),
                        intent="clarification",
                        recipients=[{"kind": "human", "id": runner.owner_id}],
                        checkpoint_id=task.checkpoint_id,
                        task_id=task.id,
                        request_id=question.id,
                        parent_message_id=origin_message_id,
                        provenance={"mode": "shared_context", "attempt_id": attempt_id},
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
                    refs={
                        "request_id": question.id,
                        "task_id": task.id,
                        "message_id": clarification_msg.id,
                        **standing_event_refs(task),
                    },
                    notify=[("human", runner.owner_id)],
                    inbox_kind="human_request",
                )

    def _fail(
        self,
        runner_id: str,
        task_id: str,
        attempt_id: str,
        epoch: int,
        error: str,
        *,
        reason: str | None = None,
        diagnostic: dict[str, Any] | None = None,
    ) -> None:
        with self.database.session(write=True) as db:
            runner = db.get(Runner, runner_id)
            if runner:
                with contextlib.suppress(Problem):
                    fail_attempt(
                        db,
                        runner,
                        task_id,
                        attempt_id,
                        epoch,
                        error,
                        reason=reason,
                        diagnostic=diagnostic,
                    )

    async def run_claimed(
        self, runner_id: str, task_id: str, attempt_id: str, epoch: int, package: dict[str, Any]
    ) -> None:
        max_runtime = float(
            (package["manifest"].get("limits") or {}).get("max_runtime_seconds")
            or self.settings.lease_seconds
        )
        effective_lease = max(1.0, min(float(self.settings.lease_seconds), max_runtime))
        hb_interval = heartbeat_interval_seconds(effective_lease)
        deadline = time.monotonic() + max_runtime
        execution = asyncio.create_task(
            self._perform(runner_id, task_id, attempt_id, epoch, package, deadline=deadline)
        )
        try:
            while not execution.done():
                done, _ = await asyncio.wait({execution}, timeout=hb_interval)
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
            reason = error.reason if isinstance(error, _DiagnosticFailure) else None
            diagnostic = error.diagnostic if isinstance(error, _DiagnosticFailure) else None
            await asyncio.to_thread(
                self._fail,
                runner_id,
                task_id,
                attempt_id,
                epoch,
                str(error),
                reason=reason,
                diagnostic=diagnostic,
            )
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
