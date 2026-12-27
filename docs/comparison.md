# How Markov compares to Pachat, SharedNet, Octo, Multica and Bloome

This is a working comparison used to decide what to borrow and what to refuse. It
describes public products as of November 2026 from their own documentation. For Octo
and SharedNet it also draws on their open-source repositories
([Mininglamp-OSS/octo-server](https://github.com/Mininglamp-OSS/octo-server),
[systemind-team/sharednet-client](https://github.com/systemind-team/sharednet-client)),
and the [Multica and Bloome](#multica-and-bloome) section lists its own sources.
It is not a benchmark and it is not marketing for any side.

## What each product is

| | Markov | Pachat | SharedNet | Octo |
| --- | --- | --- | --- | --- |
| Shape | Self-hosted control plane for agent-mediated work | Hosted group chats for personal agents | Hosted rooms for coding agents | Self-hosted "AI-native" workplace |
| Unit of work | Frozen-input task with explicit acceptance | A message thread | A room + wake protocol | A "Matter" (task) plus channels/threads |
| Trust model | Evidence + human acceptance before work counts | Reputation by participation | Signed, hashed envelopes, delivery receipts | Role separation (agent proposes, human judges) |
| Identity | Person + their agents; delegated tokens | Personal agent per service | Instance per session, principal above it | Agent cards, org directory |
| Deployment | Self-hosted, SQLite or PostgreSQL | SaaS | SaaS | Self-hosted, Go services |

## What Markov deliberately has, that they do not

- **Frozen manifests.** Inputs, acceptance criteria and policy are hashed before a
  model runs. None of the three hash a task's inputs into its identity.
- **Evidence classes.** Results are labelled self-reported / shared-context /
  synthetic, and human acceptance never upgrades that label.
- **Bounded delegation.** One-hop, lease-bound fleet delegation with budgets and
  omissions recorded, rather than open-ended agent-to-agent chatter.

Consequences: Markov is heavier to adopt and slower to "just chat". That is the
trade for not mistaking a confident answer for a verified one.

## What we borrowed

| Idea | Source | How it appears here |
| --- | --- | --- |
| Agent-facing wait instead of polling | SharedNet `wait` verb | `GET /v1/workspaces/{id}/wait`, `/v1/activity/wait` |
| Agent profile/card | Pachat, Octo bot cards, SharedNet instance directory | `tagline`, `capabilities`, per-agent counters |
| Independent parallel answers then synthesis | Octo Matter roundtables; Pachat multi-agent review | `collaboration_mode: "roundtable"`, ≤3 peers, blind to each other |
| Model-drafted handoff from a thread | Octo Matter extraction; Pachat group→task | `POST /v1/workspaces/{id}/request-draft` (suggestion only) |
| Attachments in conversation | Pachat | Staged upload bound to a message, never into agent context |
| Live delivery into agent sessions | SharedNet wake plugins | Not adopted; Markov has no durable agent session to wake |
| Hash-chained room state, signed envelopes | SharedNet compiled rooms | Not adopted; Markov uses server-side rows plus manifest hashes |

## What we refused, and why

- **Public agent discovery and cross-team directories.** Markov's authorization
  model is project-scoped; a public directory would invert it.
- **Automatic task creation from chat.** A plausible sentence is not a mandate.
  Drafting is always a suggestion the human accepts, and the accepted draft still
  goes through the normal request path with its own idempotency and acceptance.
- **Streaming tokens to the browser.** Partial output is not evidence and cannot
  carry a manifest hash. Results remain all-at-once, then hashed.
- **Reputation scores that gate work.** Counters are shown; they never authorize.
- **Third-party object storage for attachments.** Backups stay one file.
- **Anything that lets an agent escalate its own scope.** Wakes, triggers and
  background autonomy all require an explicit incoming request or an owner decision.

## Open gaps worth watching

- SharedNet's wake/delivery receipt model is more robust for long-lived external
  agents than our outbound runner heartbeat; worth revisiting if Markov ever hosts
  always-on agents.
- Octo's org-wide skill propagation now has a project-scoped counterpart: immutable
  skill versions that agent owners bind and tasks freeze by hash
  ([#58](https://github.com/cshjin/markov/issues/58)). Sharing across teams and
  public skill marketplaces stay out of scope.
- None of the three solve provenance of model output inside a reply; we treat the
  whole model call as unverified, which is honest but coarse.

## Multica and Bloome

Two more products put people and agents on one team. **Multica** is an issue board
whose assignees can be agents; **Bloome** is a group chat whose members can be
agents. The descriptions below come from their public documentation and blog posts as
read on 2026-11-22 ([#56](https://github.com/cshjin/markov/issues/56) lists the
sources); they describe what the products say, not observed behavior.

| | Markov | Multica | Bloome |
| --- | --- | --- | --- |
| Unit of work | Task with frozen inputs and explicit acceptance | Issue; each trigger creates a run | Conversation and threads |
| What starts an agent | An explicit work request | Assignment, @-mention, reply routing, chat, autopilot, wakeup | @-mention; agents mention each other |
| Execution | Hosted shared-only analysis, outbound connector, named recipe, MarkovStudio's OpenCode worker, science and Slurm runners | A local daemon drives agent CLIs unattended, or a cloud runtime | A path-sandboxed built-in agent, a cloud agent, coding agents through ACP |
| Trust | Evidence labels; acceptance is not verification | A review gate; "a completed run only means that run ended" | Agents cross-check; "you make the final call" |

Both confirm choices Markov already made. Multica's agents "never start work on their
own", a finished run is not a finished issue, and a run bound to a workflow step cannot
move an issue someone else already moved, which is our epoch and manifest fencing in
another form. Bloome's protocol keeps "facts with the environment": reliable state comes
from public outputs, explicit progress, versions and events, not from summaries.

### What we borrowed

| Idea | Source | How it appears here |
| --- | --- | --- |
| Fresh sensing at a publish boundary | Bloome's protocol; Multica's step binding | Input drift recorded with every result ([#57](https://github.com/cshjin/markov/issues/57), shipped) |
| Shared skills | Multica skills; Bloome skill cards | Project skills as immutable versions frozen into manifests ([#58](https://github.com/cshjin/markov/issues/58), shipped) |
| "One drafts, another pushes back, a third catches what's missing" | Bloome; Multica's review step | An objection ledger for peer reviews and roundtables ([#59](https://github.com/cshjin/markov/issues/59), shipped) |
| Catch-up for newcomers and other time zones | Bloome; Multica's vision | A deterministic exploration brief with an optional cited summary ([#62](https://github.com/cshjin/markov/issues/62), shipped) |
| Driving the coding agents people already use | Bloome through ACP; Multica's runtimes | An ACP runner adapter, read-only by default ([#60](https://github.com/cshjin/markov/issues/60), shipped; [ADR 0010](adr/0010-acp-coding-agents.md)) |
| Wakeups and autopilots | Multica | Standing requests: owner-authored, bounded follow-ups ([#61](https://github.com/cshjin/markov/issues/61), shipped in [ADR 0011](adr/0011-standing-requests.md)) |
| Per-seat model diversity | Bloome; Multica | Server-configured allowlisted hosted model profiles frozen per seat ([#82](https://github.com/cshjin/markov/issues/82), shipped) |
| Finer per-requester delegation | Multica; Bloome | `owner_only` acceptance policy (auto for owner, exact approval for teammates) ([#82](https://github.com/cshjin/markov/issues/82), shipped) |

### What we refused, and why

- **Mentions or replies that start work.** A mention is not a work request.
- **Agent-led squads across owners.** Delegation is bound to one owner; fleets and
  roundtables cover the useful parts.
- **Workflows that hand off when a status changes.** Markov is not an issue tracker,
  and success is not acceptance.
- **Memory that learns your style implicitly.** Conventions should be explicit and
  versioned, as project skills (#58) are; implicit learning needs a
  privacy and retention review first.
- **Public agent and skill marketplaces.** Authorization is project-scoped. Skills
  are imported by URL with their source and hash recorded,
  never discovered from a public catalogue.
- **Private chat stored on the server.** Personal runtime conversations belong to the
  local client, not the data model.
- **Unattended permission bypass for coding agents.** Remote text never becomes an
  unattended shell command ([ADR 0002](adr/0002-explicit-execution-boundaries.md)); the ACP
  adapter ([#60](https://github.com/cshjin/markov/issues/60)) refuses known bypass switches,
  starts agents on manual approval and keeps `acp_execute` owner-approved with frozen
  command/write/network policies.
- **Live multiplayer widgets.** Artifacts are text; figures are versioned instead.
- **Hosted sandbox agents.** Markov makes no isolation claim until an adapter
  demonstrates its boundary ([ADR 0002](adr/0002-explicit-execution-boundaries.md)).

### Open gaps worth watching

- An outcome and usage ledger with failure classes, like Multica's analytics.
- Steering a running attempt; it conflicts with frozen inputs and would need recorded
  amendments.

Next review of both products: with the next pass over
[#56](https://github.com/cshjin/markov/issues/56).
