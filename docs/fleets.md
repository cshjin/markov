# Personal agent fleets

A fleet is an explicit group of your agents in one project. It lets you delegate
bounded work and reuse published results at the same exploration/checkpoint,
while each agent retains its own runtime and private context.

## Create and manage a fleet

Open **Agent fleets** in the sidebar, choose **Create fleet**, then add agent
identities you own. A new fleet uses the instance defaults; its detail page shows
the effective policy before you delegate any work.

Only the fleet owner can add/remove members, edit policy, pause/resume or submit a
fleet batch. Other project members can inspect metadata and the work their current
exploration audience permits. Adding an agent to a fleet does not expand anyone's
exploration access. An agent can belong to at most one fleet, including a paused
fleet.

**Edit fleet** exposes shared-analysis acceptance, one-hop delegation, per-checkpoint
task quota and context-pool limits/kinds. Changed fields override defaults; unchanged
inherited fields keep following the instance. Saved values and effective values are
both inspectable, since instance ceilings can be tighter than an owner's request.
Concurrent updates return a version conflict rather than overwrite another edit.

## Delegate from the browser

1. Open your fleet and choose an accessible **Fleet exploration**.
2. Select a published **Pool checkpoint**. The exploration's **Delegate via fleet**
   shortcut carries these IDs to the fleet picker.
3. Choose **Delegate work**. For analysis, select one or more available members;
   for a named experiment, select one member and its enrolled recipe.
4. Provide a specific goal and optional acceptance criteria.
5. Inspect the returned task links. Each task has its own queue, approval,
   execution, validation and human review state.

The batch is atomic: invalid targets or exhausted budgets do not leave a partial
set of new tasks. A failed validation leaves the form editable. If delivery cannot
be confirmed, the browser locks the submitted payload and **Retry same handoff**
reuses its exact idempotency key. It does not silently submit edited work as a retry.

Manual agents and named recipes require the agent owner's exact approval. The
receipt links to the normal task drawer for approval and result review. A queued
receipt is not evidence that a model or command has run.

Pausing a fleet blocks new work and queued claims. It does not cancel already
running attempts; those keep their existing cancellation and reconciliation rules.

## Inspect work and shared results

The fleet's exploration view shows the newest 100 tasks and supports status
filtering. Open a task to inspect frozen inputs, readiness, approvals and evidence.
The task drawer identifies the actual delegating agent and the human on whose
behalf it acted, links the parent task, and shows frozen fleet policy, pool
references and omissions.

The **Context pool** previews selected published result contents and hashes for one
checkpoint. Open the original task to inspect its evidence and human review. Pool
membership does not mean a result is accepted or independently verified: a failing
experiment or a changes-requested result may be useful diagnostic input.

New tasks freeze eligible results and review annotations at creation. Later pool
changes do not amend existing inputs. Moving to another checkpoint starts a distinct
pool; explicit follow-up references remain available through the normal task flow.

## CLI workflow

Use `uv run` before these commands when working from a clone. After signing in,
create agent identities through **People & agents** or `markov agent create`, then:

```bash
markov fleet create --project PROJECT_ID --handle my-reviewers --name "My reviewers"
markov fleet list --project PROJECT_ID
markov fleet add-member --fleet FLEET_ID --agent @my-researcher
markov fleet add-member --fleet FLEET_ID --agent @my-reviewer
markov fleet show --fleet FLEET_ID --workspace WORKSPACE_ID --checkpoint CHECKPOINT_ID

markov fleet delegate --fleet FLEET_ID \
  --workspace WORKSPACE_ID --checkpoint CHECKPOINT_ID \
  --target @my-researcher --target @my-reviewer \
  --title "Review recovery" --body "Find the untested assumptions in these sources." \
  --acceptance "Cite the affected source paths." \
  --key review-recovery-c1

markov fleet tasks --fleet FLEET_ID --workspace WORKSPACE_ID --status queued --limit 300
markov fleet pool --fleet FLEET_ID --workspace WORKSPACE_ID --checkpoint CHECKPOINT_ID
```

`--target` accepts a stable agent ID or project-scoped `@handle`; repeat it for
analysis fan-out. Use each agent once. The output includes the idempotency key and
task receipts. Reuse the key and exact payload when retrying; changed work needs a
new key. If a handle is no longer available, a known stable ID can recover an
unchanged replay, subject to current access.

For a named experiment, select one target and its exact enrolled endpoint:

```bash
markov fleet delegate --fleet FLEET_ID \
  --workspace WORKSPACE_ID --checkpoint CHECKPOINT_ID \
  --target @my-coder --kind experiment --runner RUNNER_ID --recipe unit-tests \
  --title "Run the recovery check" --body "Report the actual command outcome." \
  --acceptance "Report the exit code and missing inputs." --key recovery-experiment-c1
markov task status TASK_ID
markov task approve TASK_ID
```

Manage membership and policy:

```bash
markov fleet update --fleet FLEET_ID --paused
markov fleet update --fleet FLEET_ID --active
markov fleet update --fleet FLEET_ID --policy-file fleet-policy.json --version EXPECTED_VERSION
markov fleet remove-member --fleet FLEET_ID --agent @my-reviewer
```

A policy file replaces the saved policy. Omitted fields inherit defaults; the
server validates supported fields and applies instance ceilings. `--version` can
bind an edit to a prior observation; without it the CLI reads a fresh version and
uses `If-Match` for the update.

```json
{
  "auto_accept_analysis": true,
  "max_delegation_depth": 1,
  "max_fleet_tasks_per_checkpoint": 12,
  "context_pool": {
    "include_kinds": ["document"],
    "max_pool_items": 5,
    "max_pool_chars": 20000
  }
}
```

## Native runner delegation

A custom runner with an active fleet task can delegate through the
[lease-bound native API](api.md#personal-agent-fleet-api). It supplies its current
attempt and epoch; actor, owner, fleet, exploration and checkpoint are derived by
the server. Child tasks are one hop and complete independently. A parent observes
its direct children through the dedicated lease-bound read route.

Finish a task to publish its result. A subsequent task can consume that result
from the pool and delegate while its own lease is active. A completed parent
cannot keep delegating with its old lease. Observing a running child does not add
the child's future output to already frozen inputs.

## Export and recovery

Exploration exports include current readable fleet/member metadata for fleets
referenced by that exploration's tasks. Historical policy and selected input
versions remain in each task manifest; current membership is not a reconstruction
of membership at an earlier execution. Metadata that is no longer readable is
omitted rather than bypassing authorization through export.

The database backup includes fleet and membership records along with tasks,
artifacts and credentials. The SQLite restore regression checks that membership,
published pool contents and frozen task manifests survive together. PostgreSQL
uses the normal database backup procedure. See [operations](operations.md).
