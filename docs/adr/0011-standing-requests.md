# Standing requests: a person's rule that files ordinary requests

Status: proposed. Implementation of [#61](https://github.com/cshjin/markov/issues/61)
waits for this record to be accepted, and for the manual-relay counts from the
[#21](https://github.com/cshjin/markov/issues/21) pilot to choose the first triggers.
The domain term is **standing request** (_Avoid_: autopilot, automation, wakeup).

Research work waits on things: a colleague publishes a checkpoint, a long task
finishes, a fleet's child tasks all complete, a person answers a question. Today
someone has to notice and file the next request by hand. Markov refuses background
autonomy: wakes and triggers need an explicit incoming request or an owner decision
([comparison](../comparison.md)). A rule that a person writes, scoped to one
exploration, that only files ordinary requests in that person's name, is such a
decision. Multica's issue wakeups and autopilots show the shape, including the limits
that keep rules from running away.

## Decision

### The rule

A **standing request** belongs to one exploration. It records its creator (a person),
a request template, a trigger, limits, a status and a cursor. Its content lives in
immutable version rows, like skill versions: editing a rule adds a version and never
changes requests it already filed. Each firing records the version that fired.

**Agents.** Every agent the template names (the target and any challenger,
gap-finder or roundtable member) must be the creator's own. This is checked at
creation, at every edit and at every firing. A rule fires without its creator looking
at what triggered it, and an agent's owner, not the rule's creator, pays for and
answers for that agent's work. Another person's agent would need that owner's consent,
which this version does not offer.

**States.** `active`, `paused`, `exhausted` (all firings used), `expired` and
`cancelled`. The last three are final: such a rule can be read but not edited or
resumed.

- **Editing** keeps the firings used and the expiry, so it cannot reset a limit. It may
  change the template and the agents, rechecked as above, but not the trigger (a new
  trigger is a new rule), and a limit may not go past its ceiling or below the firings
  already used (`422`).
- **Resuming** reads the latest position first, then checks the rule again: not
  expired, the exploration not archived, its agents still the creator's, and its named
  task or request still open (for a barrier, the task or any child). Otherwise it stays
  paused (`409`) with the reason. Resuming resets the count of consecutive failures.

**Who can do what.** Every check lives in `policy.py`, and every action on a rule
first requires current read access to its exploration (`404` otherwise):

| Action | Who |
| --- | --- |
| Create a rule | A member who can read the exploration |
| Read the rules | Anyone who can read the exploration, through any client |
| Edit a rule | Its creator |
| Pause or cancel a rule | Its creator, the exploration's owner, the owner of any agent it names |
| Resume a rule | Its creator |

Changing rules needs a person's credential: a browser session or a personal API token,
which covers the CLI and MarkovStudio. Runner credentials are refused. So are MCP
clients (`X-Markov-Client: mcp`): they may read rules, but the MCP server has no tool
that creates or changes one. As the threat model says, a personal token handed to an
agent cannot be told apart from its person; the rule still acts only through that
person's permissions.

### Triggers

Markov events only, at first. The evaluator reads the current records before firing.
A named task or request must belong to the rule's exploration (`404` otherwise) and
must still be open when the rule is created or resumed (`422`); for a barrier, the task
or any of its children must be. Rules cannot be created in an archived exploration
(`409`), as requests cannot.

- **A checkpoint is published in this exploration** (`checkpoint.published`).
- **A named task ends.** The rule chooses `succeeded`, or `ended` for any terminal
  outcome: `task.completed`, `task.failed`, `task.cancelled`, `task.reconciled` and
  `approval.declined`. `task.reconciled` gains the outcome in its event references.
  A `succeeded` rule whose task ends otherwise pauses and says why.
- **A named fleet task and all its children have ended.** The named task must belong
  to a fleet; a task outside one never has children. The rule may be created while the
  task or any child is still open. It fires once, when the task and every task naming
  it as parent are terminal, whatever their outcomes; with no children it fires when
  the task ends. Tasks delegated during the parent's run count, because the parent is
  still running while they are added. Owner-submitted fleet batches have no parent and
  are not covered. A migration adds an indexed parent link to tasks, and terminal task
  events carry it.
- **A named request to a person is answered** (`request.answered` with the request
  completed; the request must be addressed to a person). A declined request does not
  fire: the rule pauses and says why. When the answer already continues the agent's
  task, the rule still files its own request, which the template should account for.

One-shot triggers (a named task, a barrier, a named request) take a firing limit of
exactly 1 and become `exhausted` when they fire. If their only firing is refused or
skipped, no later event can match, so the rule pauses at once with the reason instead
of waiting until it expires. Facility jobs and research runs, times, deadlines and
webhooks come later; webhooks are out of scope.

### A firing files an ordinary request

It goes through the same path as a request made by hand, in the creator's name:

- **Checks.** Membership, audience and the agents are checked again.
- **Fields.** The template maps onto the request fields:
  - `title` and `body`, the body at most 15,000 characters so the line a firing adds
    stays within the request limit;
  - `kind`: `analysis`, or `experiment` with `runner_id` and `recipe_id`;
  - `acceptance_criteria` and `skill_ids`;
  - the seats `peer_agent_id`, `gap_finder_agent_id` and `roundtable_agent_ids`.

  Each is validated again at every firing. Research publications, annotations and
  attachments are not template fields in this version.
- **Checkpoint.**
  - For `checkpoint.published`, the one the event names, so two quick publications
    each get their own firing, within the limits.
  - For an answered request, the request's own checkpoint, so the answer is among the
    frozen human responses, as when an answer continues an agent's task.
  - For a barrier filed in the fleet, the parent's checkpoint, which its children
    share, so their results are in the pool. A newer checkpoint shows up as input drift.
  - For other task triggers, the exploration's current checkpoint.
- **Source task.** When a named task succeeded, it becomes the request's
  `source_task_id`, so the new task sees its result. A task that ended otherwise is
  named in the body.
- **Barrier.** The request is filed in the parent's fleet when the target is one of its
  members, so the fleet's context pool freezes the children's results, within the
  pool's limits. That filing follows the fleet's own rules ([ADR 0003](0003-personal-agent-fleet.md)):
  - the fleet must be active and within its tasks per checkpoint;
  - its approval policy applies.

  A paused or full fleet refuses the firing; it never falls back to filing outside the
  fleet. When the target is not a member, the body lists the children and their
  outcomes, at most 20 with a count of the rest, and their results are not inputs.
- **Unchanged.** Approvals stay bound to the exact manifest (recipes always need one),
  the agent's acceptance policy is unchanged, and the task counts against the agent's
  queue limits like any other.

The request records `standing_request_id` and the version, and the task's manifest
freezes them; its message says it was filed by the rule, and the views label it.

### Evaluation, idempotency and order

Evaluation happens after the triggering transaction, never inside it, so another
person's publication never waits for or fails because of somebody's rule. A loop that
runs in every server process, whether or not the hosted worker runs (including the
MarkovStudio sidecar), reads events in threads off the event loop.

**Cursor.** Each rule has a cursor on the exploration's event sequence (`seq`).
- **Order.** Positions are commit-ordered ([ADR 0007](0007-wait-endpoint-and-message-attachments.md)),
  so an event committed late is never skipped.
- **Creation.** A new rule reads its starting position first and validates its named
  task or request afterwards. An end that commits in between is then after the cursor
  and fires, instead of being missed.
- **Resume.** A resumed rule moves to the latest position, so events while it was
  paused never fire.
- **Restore.** A cursor past the latest position means the database was restored, as
  the brief handles it ([ADR 0009](0009-exploration-brief.md)). The rule pauses and
  says so, and is never reset to zero, which would replay its history.

**One firing per trigger.** A firings table has a unique key on the rule and a trigger
key: the event for most triggers, the named task for the barrier. The request's
idempotency key is derived from the rule and the trigger key, never the version, under
a `standing:` prefix that HTTP clients cannot use.

**Locks.** One order, everywhere:
1. the creator's quota row, which serializes the per-creator hourly limit across
   processes;
2. the rule (`FOR UPDATE SKIP LOCKED` on PostgreSQL; SQLite's writer lock), before
   checking its limits and filing;
3. the locks that filing a request takes: the fleet first when filing in one, then the
   agent and the exploration;
4. the event counter, last, at commit.

Creating or resuming a rule takes the project's rule-count row and then the rule; the
evaluator never takes that row. Membership, audience and archive changes do not touch
rules at all, so they share no locks with the evaluator.

**Failures.** The request is filed in a savepoint.
- **A refusal** (an agent is paused or no longer the creator's, a queue or fleet limit
  is reached, the template no longer validates) rolls back only the request. It then
  commits the cursor, a skip event naming the reason and one more consecutive failure.
  A refusal never uses up a firing.
- **A skip that is not a failure** (the hourly limit, no checkpoint) advances the cursor
  and uses no firing.
- **An archived exploration** pauses the rule with that reason, and the creator's inbox
  says so, since they can still read the exploration.
- **A database error** rolls everything back and is retried, without counting.
- **A successful firing** resets the count of consecutive failures.

Expiry is checked before firing, including when catching up after downtime. The
evaluator also sweeps rules every few minutes. It marks active and paused rules past
their expiry `expired`, with an event and, while the creator can read the exploration,
an inbox entry. It also pauses active rules of archived explorations. Caps and the brief
count only active rules that have not expired.

The firing's request, its event and the creator's inbox entry commit together. Rule
events (firings, skips, pauses) are recorded as `system` actions on behalf of the
creator, so they appear in the creator's own "since you last looked". For a firing,
the creator's inbox gets the firing entry rather than a second "request created"
notice; an approval the firing needs still appears, because it asks for action.

### Limits

Defaults, each with an instance ceiling:

| Limit | Default | Ceiling |
| --- | --- | --- |
| Firings per rule | 1 | 10 |
| Lifetime | 7 days | 30 days |
| Firings per rule per hour, sliding window | 6 | 6 |
| Firings per creator per hour, all rules | 20 | configurable |
| Consecutive failed firings before pausing | 3 | 3 |
| Active rules per exploration and per project | 10 and 50 | configurable |

### Loops

Only people publish checkpoints and answer requests, and a named task or request must
already exist when a person names it. So in this version a rule can follow a task that
another rule filed only after a person named that task, and rules cannot chain on their
own. The tests for #61's loop protection check exactly that:
- a rule cannot name a task that does not exist yet;
- the requests, tasks and results a rule files produce none of the events that fire
  `checkpoint.published` or `request.answered` rules;
- every filed request, its task and its events record the rule that filed it.

That provenance lets later triggers enforce the general rule: an event caused by a
rule's work fires another rule only after a person acted on that work (approved it,
reviewed it or answered it).

### Access and visibility

Losing access needs no special step. Membership and audience changes do not touch
rules. The next time a rule would fire, the evaluator finds that its creator can no
longer read the exploration. It skips the firing with a generic reason and pauses the
rule, and records both on the exploration only. (An archived exploration is different:
its rules pause with a stated reason, as described above.)

Nothing reaches the creator's inbox about an exploration they can no longer open:
Markov's inbox only shows items from explorations their reader can read. If they
regain access, they find the rule paused with its reason.

The exploration lists its rules, and the brief lists active ones under what the
exploration is waiting for ("Waiting for the next checkpoint, then ask @critic …").
Firings, skips and pauses are events that name the rule. Exports include rules, their
versions and their firings.

## Why this is an owner decision, not background autonomy

The rule is written by a person, is limited to one exploration, to their own agents and
to a short life, and files exactly the kind of request that person could file by hand,
through the same authorization, freezing, approvals and queue limits. It never
approves, accepts, reviews or decides anything.

It is not the same as filing by hand, and the record should not pretend otherwise. A
person filing by hand looks at the checkpoint first; a rule freezes one its creator may
not have read. Text in a colleague's checkpoint can try to steer the agent, as it can
in any request, but now without a person in between. Repeated firings also cost money
and queue slots. The limits above bound the cost, keeping every agent the creator's own
keeps it theirs, and agents on manual acceptance still show their owner the exact
manifest first.

## Why only Markov events

Markov events are authenticated, ordered and already authorized per exploration.
Webhooks would bring unauthenticated triggers and their own delivery and replay rules;
schedules need deadline semantics ("if nothing happens by Friday, then …"). Both can
follow once the first triggers prove useful.

## See also

- [ADR 0002](0002-explicit-execution-boundaries.md): approvals bind exact manifests.
- [ADR 0003](0003-personal-agent-fleet.md): an owner's agents, fleets and their limits.
- [ADR 0007](0007-wait-endpoint-and-message-attachments.md): commit-ordered event
  positions.
- [ADR 0009](0009-exploration-brief.md): positions after a restore.
- [ADR 0008](0008-discussion-to-request-draft.md): a person files the request.

## Not decided here

Agents writing rules, rules naming another person's agent, cross-exploration triggers,
facility and research-run triggers, time triggers and webhooks, and rules that do
anything other than file a request.
