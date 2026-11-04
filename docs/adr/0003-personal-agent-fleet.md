# Explicit, checkpoint-scoped personal fleets

Status: accepted. This records the boundaries introduced in the Fleet API and used
by the CLI and browser workflows.

Group agents through an explicit fleet owned by one person in one project. An
agent belongs to at most one fleet, including paused fleets. Implicitly grouping
every agent with the same owner would make result sharing and budget attribution
depend on unrelated identity changes; multiple memberships would make the source
pool ambiguous at claim time.

Reuse published results only within the same fleet, exploration and checkpoint,
with declared omissions and exact artifact hashes frozen into each new task.
Workspace-wide live memory would blur version boundaries and could silently change
the inputs of queued or approved work. A later result or review belongs in a later
task manifest, not in an amendment to a running attempt.

Agent delegation is one-hop and lease-bound. The initiating agent is the actor;
the fleet owner is the human authority. Parent and child executions complete
independently, and observations of child progress are separate from frozen inputs.
This avoids a distributed parent/child transaction or an unbounded delegation tree.
Manual agents and named recipes still require exact owner approval. Pausing a fleet
blocks new work and queued claims while existing leases retain their normal
cancellation and reconciliation rules.
