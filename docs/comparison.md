# How Markov compares to Pachat, SharedNet and Octo

This is a working comparison used to decide what to borrow and what to refuse. It
describes public products as of November 2026 from their own documentation and the
two open-source repositories ([Mininglamp-OSS/octo-server](https://github.com/Mininglamp-OSS/octo-server),
[systemind-team/sharednet-client](https://github.com/systemind-team/sharednet-client)).
It is not a benchmark and it is not marketing for either side.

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
