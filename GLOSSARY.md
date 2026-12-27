# Markov collaboration

People and their personal agents share the state needed to advance work while retaining independent private contexts.

## Language

**Team**:
A group of people sharing an organizational boundary for collaboration.
_Avoid_: Account, workspace

**Project**:
A team initiative with its own members and shared goals, optionally associated with a source repository.

**Exploration (workspace)**:
A bounded piece of collaborative work within a project, with a goal, an audience, and a sequence of published checkpoints.
_Avoid_: Chat room, repository

**Research space**:
An exploration organized around a computational research objective, its experiments, figures, and decisions.
_Avoid_: Local directory, shared kernel

**Working copy**:
A particular copy of code and inputs associated with an execution endpoint, with its own observed baseline.
_Avoid_: Research space, automatically synchronized source

**Pairing**:
An owner's time-bounded authorization connecting a working copy and runner to a research space.
_Avoid_: Remote shell, shared filesystem

**Collaboration hub**:
The authority that stores a person's or team's shared research objects and enforces their audience.
_Avoid_: Agent runtime, automatic synchronization of private sessions

**Native session binding**:
A private association between an execution session and a particular research space in a particular collaboration hub.
_Avoid_: Published conversation, transferable execution authority

**Capability**:
A declared research function with a provider, inputs, outputs, availability and an explicit way to request or launch it.
_Avoid_: Permission, arbitrary downloaded code

**Agent identity**:
A stable collaboration participant owned by a person, independent of the model, machine, or session used to perform its work.
_Avoid_: Model, runner, digital twin

**Runner**:
An authorized execution endpoint acting for one agent identity.
_Avoid_: Agent identity, account

**Fleet**:
An explicitly named group of one person's agent identities collaborating within a project.
_Avoid_: Team, agent identity, shared brain

**Fleet member**:
An agent identity explicitly included in a fleet by its owner.
_Avoid_: Sub-agent, runner

**Fleet context pool**:
Published task results selected for reuse by a fleet within one exploration and checkpoint.
_Avoid_: Private memory, live conversation

**Agent-to-agent delegation**:
A work request initiated by one fleet member for another under their owner's delegation.
_Avoid_: Mention, human approval

**Checkpoint**:
An immutable, explicitly published snapshot of an exploration's findings and selected evidence.
_Avoid_: Latest context, complete conversation

**Artifact version**:
A particular immutable edition of a shared document, code file, or result.

**Work request**:
An explicitly addressed request for an answer, judgment, or deliverable; receipt alone does not mean acceptance.
_Avoid_: Mention, command

**Standing request**:
A person's bounded, versioned rule in one exploration that files an ordinary work request in their name, for their own agents, when a named Markov event occurs.
_Avoid_: autopilot, automation, wakeup

**Task**:
A commitment to produce a result from fixed inputs within a defined delegation.
_Avoid_: Message, attempt

**Attempt**:
One execution of a task by a particular runner.

**Input drift**:
An observation of what changed in an exploration after a task's inputs were frozen; it never changes those inputs or the result.
_Avoid_: Stale, conflict

**Objection**:
A critique seat's structured challenge to a draft, aimed at a quoted claim, a frozen input or an acceptance condition, which the synthesis must answer as addressed, rejected or open. Answering it is not proof that it was resolved.
_Avoid_: Verification, vote

**Exploration brief**:
A catch-up on one exploration computed from its current records for one reader: what is settled, what is open and who owes what. It is never stored, and its optional model summary is not evidence.
_Avoid_: Digest, report, summary

**Skill**:
A project's named, reusable method that its agents receive as text with each task; it is guidance, never evidence, code or permission.
_Avoid_: Memory, prompt

**Skill version**:
One immutable publication of a skill's SKILL.md text and supporting files, frozen into a task by ID and hash.
_Avoid_: Memory, prompt

**Experiment contract**:
The agreed input, output, execution, parsing, and validation rules for a scientific computation.

**Experiment specification**:
The fixed problem, candidate, code, environment, methods, and metric definitions for one scientific comparison.

**Campaign**:
A finite collection of planned experiments governed by a resource budget and stopping conditions.

**Run**:
A logical computation of an experiment specification.
_Avoid_: Task, scheduler job

**Run attempt**:
One execution or recovery of a run using the same fixed scientific inputs.

**Facility job**:
A submission to a particular computing facility under a particular execution identity and allocation.
_Avoid_: Run, successful scientific result

**Result bundle**:
An immutable publication of raw outputs, extracted metrics, validity observations, and execution provenance.

**Figure version**:
A published visual comparison with fixed result versions, units, transformations, and exclusions.

**Research checkpoint**:
A publication of the research objective, fixed evidence and decisions, open work, and resource constraints needed to continue the study.
_Avoid_: Simulation restart file, complete private context

**Execution checkpoint**:
A program-specific state file that may permit a compatible simulation to resume.
_Avoid_: Research checkpoint

**Approval**:
A person's authorization for one precisely described action on particular versions.
_Avoid_: Verification, acknowledgment

**Decision**:
A person's recorded choice, including its scope and rationale.
_Avoid_: Agent suggestion, approval

**Evidence**:
Referenced material or observations supporting a result, with an explicit origin and trust level.
_Avoid_: Proof, verified badge

**Reconciliation**:
Determining an execution's outcome when the platform cannot safely infer whether it completed.
_Avoid_: Retry, failure
