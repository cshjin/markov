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

**Task**:
A commitment to produce a result from fixed inputs within a defined delegation.
_Avoid_: Message, attempt

**Attempt**:
One execution of a task by a particular runner.

**Input drift**:
An observed difference between an exploration's current published state and a task's frozen inputs; it never changes those inputs or the result.
_Avoid_: Stale, conflict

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
