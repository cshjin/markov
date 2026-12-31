"""Opt-in example data. Technical claims are proposals, never fabricated test runs."""

import secrets

from sqlalchemy import select

from markov.collaboration import send_message, submit_request
from markov.config import Settings
from markov.db import Database, persist
from markov.events import emit
from markov.models import Agent, Decision, Membership, Project, ProjectMember, Team, User, Workspace
from markov.schemas import MessageCreate, RequestCreate, Snapshot, SnapshotFile
from markov.security import password_hash
from markov.snapshots import create_draft, publish_draft
from markov.tasks import scope_fields

PROPOSAL = """# Lease-based scheduler exploration

## Goal
Replace the in-memory worker queue with a durable, versioned work handoff.
This is a **design proposal**. No benchmark or crash test has been run yet.

## Current problem
A worker can disappear after accepting a job. The current queue does not distinguish
between 'not executed' and 'executed, but the result was not delivered'. Retrying
blindly can repeat a side effect.

## Proposed design
1. Keep tasks in a transactional store and claim them with an expiring lease.
2. Every attempt receives a monotonically increasing fencing epoch.
3. Accept writes only from the current epoch and an unexpired lease.
4. Move lost attempts to `reconciling`; do not replay them automatically.
5. Track outside operations with their own idempotency key and outcome record.

## Compatibility boundary
The public enqueue interface should remain compatible. New attempt and evidence
identifiers can be added to status responses without replacing the existing job ID.

## Important limitation
Fencing prevents stale writes through our service. It does not stop arbitrary
code that is already running on a disconnected machine.

## Open questions
- Which operations support reliable outcome reconciliation?
- Should lost read-only analysis be retried automatically in a later version?
- How will we measure queue latency against the in-memory baseline?

## Selected snapshot
These files are an illustrative proposal, not a complete runnable scheduler.
"""

RECOVERY = """# Failure-recovery experiment plan

Status: planned; no experiment has been executed.

| Scenario | Action | Required observation |
| --- | --- | --- |
| Two concurrent workers | Claim the same queued job | Exactly one current lease |
| Worker disconnect | Stop heartbeats after acknowledgment | Outcome becomes uncertain |
| Stale worker | Submit an old epoch | Server rejects the stale write |
| Lost response | Repeat an identical result submission | Existing result is returned |
| Changed response | Repeat with different content | Conflict; no overwrite |

Record the commit, environment, commands, timestamps, exit codes, and raw output
when these experiments are actually performed. Owner-supplied output must be
labeled self-reported. A second independent run is a separate evidence record.
"""

SCHEDULER = """# Illustrative pseudocode, not an implementation or a test result.
from dataclasses import dataclass


@dataclass(frozen=True)
class Lease:
    task_id: str
    attempt_id: str
    epoch: int
    expires_at: float


def can_publish(lease: Lease, current_epoch: int, now: float) -> bool:
    return lease.epoch == current_epoch and now < lease.expires_at


# A lost lease must be reconciled before retrying a side-effecting operation.
"""


def seed_demo(database: Database, settings: Settings) -> dict[str, str]:
    if not settings.demo_enabled:
        raise ValueError("Set MARKOV_DEMO_ENABLED=true before creating example users.")
    with database.session(write=True) as db:
        existing = db.scalar(select(User).where(User.email == "john@demo.markov.local"))
        if existing:
            project = db.scalar(select(Project).where(Project.owner_id == existing.id))
            return {"project_id": project.id if project else "", "status": "already_seeded"}
        john = persist(
            db,
            User(
                email="john@demo.markov.local",
                handle="john",
                name="John Doe",
                password_hash=password_hash(secrets.token_urlsafe(32)),
            ),
        )
        jane = persist(
            db,
            User(
                email="jane@demo.markov.local",
                handle="jane",
                name="Jane Doe",
                password_hash=password_hash(secrets.token_urlsafe(32)),
            ),
        )
        team = persist(db, Team(name="Markov Lab", owner_id=john.id))
        for person in [john, jane]:
            persist(
                db,
                Membership(
                    tenant_id=team.id,
                    user_id=person.id,
                    role="owner" if person == john else "member",
                ),
            )
        project = persist(
            db,
            Project(
                tenant_id=team.id,
                name="Workflow engine",
                description="A more thoughtful way to hand off work. Explore durable execution, shared context, and human–agent collaboration.",
                repository="https://github.com/cshjin/markov",
                owner_id=john.id,
            ),
        )
        for person in [john, jane]:
            persist(
                db,
                ProjectMember(
                    tenant_id=team.id,
                    project_id=project.id,
                    user_id=person.id,
                    role="owner" if person == john else "member",
                ),
            )
        john_agent = persist(
            db,
            Agent(
                tenant_id=team.id,
                project_id=project.id,
                owner_id=john.id,
                name="John's agent",
                handle="john-agent",
                description="Architecture, distributed systems, and careful technical exploration.",
                instructions="Favor explicit state transitions, small interfaces, and evidence-backed claims. Clearly state which ideas are still proposals.",
            ),
        )
        jane_agent = persist(
            db,
            Agent(
                tenant_id=team.id,
                project_id=project.id,
                owner_id=jane.id,
                name="Jane's agent",
                handle="jane-agent",
                description="Interfaces, integration, and the edge cases worth asking about.",
                instructions="Review compatibility, failure modes, and user experience. Challenge unsupported claims and suggest specific validation steps.",
            ),
        )
        workspace = persist(
            db,
            Workspace(
                tenant_id=team.id,
                project_id=project.id,
                owner_id=john.id,
                title="Rethinking the task scheduler",
                goal="Explore a lease-based scheduler that survives worker failures without silently repeating work. Keep the current enqueue API compatible, and make every execution outcome traceable.",
                tags=["Architecture", "Reliability"],
            ),
        )
        emit(
            db,
            workspace,
            "workspace.created",
            "Started exploration: Rethinking the task scheduler",
            john.id,
        )
        files = [
            SnapshotFile(path="design/scheduler-proposal.md", content=PROPOSAL),
            SnapshotFile(path="src/lease.py", content=SCHEDULER, kind="code"),
        ]
        first = Snapshot(
            title="Start with a durable handoff",
            summary="The current in-memory queue loses context when a worker disappears. This first proposal replaces implicit ownership with a durable task, an expiring lease, and a clear outcome.",
            files=files,
            findings=[
                "Separate a work request from each execution attempt.",
                "Keep the existing enqueue interface.",
            ],
            risks=["A lost connection does not tell us whether a side effect happened."],
            repository=project.repository,
        )
        draft, _ = create_draft(db, john.id, workspace.id, first, settings)
        cp1 = publish_draft(db, john.id, draft.id, draft.manifest_sha256, False, settings)
        send_message(
            db,
            jane.id,
            workspace.id,
            MessageCreate(
                body="@john This is a promising direction. What happens if a worker finishes the operation but disappears before reporting the result?",
                checkpoint_id=cp1.id,
            ),
            "demo-message-one",
        )
        second = first.model_copy(
            update={
                "title": "Make uncertainty an explicit state",
                "summary": "The proposal now separates execution from verification. Lost attempts enter reconciliation, stale epochs are rejected, and the next step is a focused failure-recovery experiment. These are design findings; experiments are still planned.",
                "files": files
                + [SnapshotFile(path="experiments/recovery-plan.md", content=RECOVERY)],
                "findings": [
                    "A fencing epoch can reject stale writes through the service.",
                    "Lost attempts need reconciliation before replay.",
                    "Approval and technical verification are separate.",
                ],
                "risks": [
                    "Fencing cannot stop arbitrary code on a disconnected machine.",
                    "No crash-recovery experiment or latency benchmark has been run.",
                ],
            }
        )
        draft, _ = create_draft(db, john.id, workspace.id, second, settings)
        cp2 = publish_draft(db, john.id, draft.id, draft.manifest_sha256, False, settings)
        send_message(
            db,
            john.id,
            workspace.id,
            MessageCreate(
                body="@jane I added an explicit reconciliation state and a failure-recovery plan in c2. You can ask either agent directly; the proposal and selected sources are now shared here.",
                checkpoint_id=cp2.id,
            ),
            "demo-message-two",
        )
        decision = persist(
            db,
            Decision(
                **scope_fields(workspace),
                checkpoint_id=cp2.id,
                author_id=john.id,
                title="Preserve the public enqueue interface",
                rationale="Evaluate the new execution model behind the existing API. A larger client migration would obscure whether the scheduling changes actually help.",
            ),
        )
        emit(
            db,
            workspace,
            "decision.recorded",
            "Decision: Preserve the public enqueue interface",
            john.id,
            refs={"decision_id": decision.id, "checkpoint_id": cp2.id},
        )
        submit_request(
            db,
            jane.id,
            workspace.id,
            RequestCreate(
                title="Review the worker-failure proposal",
                body="Review this scheduler proposal for worker-disconnect and duplicate-execution risks. Ask the peer reviewer to challenge your draft, then provide a concise assessment with source references and the next three experiments we should run. Do not claim any tests have already been executed.",
                checkpoint_id=cp2.id,
                target_kind="agent",
                target_id=john_agent.id,
                peer_agent_id=jane_agent.id,
            ),
            "demo-live-review",
            settings,
        )
        john_agent.policy = "manual"
        submit_request(
            db,
            jane.id,
            workspace.id,
            RequestCreate(
                title="Compare lease-expiry policies",
                body="Compare manual reconciliation with automatic retries for read-only tasks, using only c2. State which trade-offs need a human decision.",
                checkpoint_id=cp2.id,
                target_kind="agent",
                target_id=john_agent.id,
            ),
            "demo-approval-review",
            settings,
        )
        john_agent.policy = "auto"
        submit_request(
            db,
            jane.id,
            workspace.id,
            RequestCreate(
                title="Who owns reconciliation?",
                body="Should a lost execution be reconciled by the task requester or the agent owner? Please choose an accountable owner for the first implementation and explain the boundary.",
                checkpoint_id=cp2.id,
                target_kind="human",
                target_id=john.id,
                kind="decision",
            ),
            "demo-human-decision",
            settings,
        )
        context_ws = persist(
            db,
            Workspace(
                tenant_id=team.id,
                project_id=project.id,
                owner_id=jane.id,
                title="Less context, better handoffs",
                goal="Define the smallest useful context package for a new agent joining an exploration, while keeping private runtime history independent.",
                tags=["Context design"],
            ),
        )
        emit(
            db,
            context_ws,
            "workspace.created",
            "Started exploration: Less context, better handoffs",
            jane.id,
        )
        context_snapshot = Snapshot(
            title="A task-sized view of shared work",
            summary="Every handoff should include a goal, frozen source references, applicable decisions, constraints, and an output contract. Everything else can be fetched only when needed and authorized.",
            coverage="document_only",
            files=[
                SnapshotFile(
                    path="context-contract.md",
                    content="# A task-sized context package\n\nRequired: goal, checkpoint, relevant sources, decisions, constraints, output contract.\n\nPrivate conversations stay with the original runtime. Omitted material must be listed, and every summary must point back to its source.\n\nOpen question: which source-selection heuristics best reduce irrelevant context without hiding constraints?\n",
                )
            ],
            findings=[
                "Shared context can grow without every prompt growing.",
                "Frozen references make handoffs auditable.",
            ],
            risks=["A summary alone can omit constraints."],
        )
        draft, _ = create_draft(db, jane.id, context_ws.id, context_snapshot, settings)
        publish_draft(db, jane.id, draft.id, draft.manifest_sha256, False, settings)
        return {"project_id": project.id, "workspace_id": workspace.id, "status": "seeded"}
