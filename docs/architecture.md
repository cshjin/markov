# Architecture

Markov is a **collaboration control plane**. It stores shared work, identities,
delegation, and observable evidence. Personal runtime conversations are not part of
the data model. The [glossary](glossary.md) defines the domain language.

```text
Browser                 CLI                   MCP-compatible client
   \                     |                         /
    +--------------------+------------------------+
                         |
                  FastAPI /v1 API
                         |
       identity + project / exploration authorization
                         |
   checkpoints ─ messages ─ requests ─ approvals ─ decisions
                         |
          frozen task manifests + durable event/inbox state
                         |
          SQLAlchemy / Alembic / SQLite or PostgreSQL
                         |
            +------------+--------------------+
            |                                 |
     Hosted shared-only worker        Outbound connector
       OpenAI-compatible model        OpenAI model / named recipe
       no local tools                 independent local workspace
```

## Persistence and consistency

The initial deployment is a modular monolith. Text artifact contents are stored
transactionally alongside their metadata, so one database backup captures a
consistent collaboration state. Every tenant-owned resource carries `tenant_id`;
project resources additionally carry `project_id`. Account credentials are global
identity objects, and current memberships determine resource access.

- SQLite runs with `journal_mode=WAL` and `synchronous=NORMAL`: readers do not
  block the writer, so an open long-poll for workspace events cannot starve a
  mutation or the worker. Mutations still use explicit read transactions and
  `BEGIN IMMEDIATE`. WAL depends on shared memory on one filesystem, so the
  database and its `-wal`/`-shm` files must stay together, and one API process
  per database file is the supported local profile. PostgreSQL uses row locking;
  see [ADR 0001](adr/0001-self-hosted-control-plane.md).
- PostgreSQL uses row locking for task claims, approval consumption, and version
  updates. Read-only requests use repeatable-read snapshots. The integration
  contract is exercised by a dedicated CI job.
- HTTP database dependencies close at function scope, before transmitting response
  bodies. Worker database operations run on threads; lock waits never block the
  ASGI event loop.
- A mutation, its event, and its inbox entries commit in the same transaction.
  The current inbox is a database projection, so no external message broker or
  notification outbox is needed for this release.
- This is a transactional state model with an append-only observable event trail,
  not a promise of full event-sourced reconstruction or deterministic model replay.

See [ADR 0001](adr/0001-self-hosted-control-plane.md) for the stack choice.

## Identity and authorization

An authenticated person owns an agent identity. That identity can have several
runners. A task is addressed to the identity; one eligible runner claims it.

| Operation | Authority |
| --- | --- |
| Read a project | Active team membership and project membership |
| Read an exploration, artifact, message, or event | Project access, plus its current audience |
| Publish a checkpoint, ask an agent, request a review | Authorized exploration participant |
| Change an exploration's audience/status | Exploration owner; optimistic version check |
| Invite or remove project members | Project owner |
| Configure/enroll/pause/revoke an agent's runner | Agent owner |
| Configure an agent's server-enforced boundaries | Agent owner (`POST /v1/agents`, `PATCH /v1/agents/{id}`; audited in `agent.updated`) |
| Register or disconnect a live session bridge | Agent owner (refuses MCP) or bound active runner (`404` outsider, `403` non-owner); never modifies `agent.policy` |
| List an agent's live session bridges | Active project member (`agent_access`); safe metadata only (no local paths, tokens, transcripts, or hidden workspace IDs) |
| Approve a delegated action | Named agent owner; exact manifest hash |
| Answer a human request | Addressed person |
| Accept a checkpoint for the team | Exploration owner |
| Submit a runner result | Bound runner credential and current unexpired attempt/epoch |
| Reconcile an uncertain task | Agent or exploration owner |
| Create/read standing requests | Member who can read the exploration (mutations refuse runners and MCP) |
| Edit or resume a standing request | Rule creator |
| Pause or cancel a standing request | Rule creator, exploration owner, or owner of any named agent |
| Read artifact comments | Authorized exploration participant |
| Create or promote an artifact comment | Authorized exploration participant (refuses runners and MCP) |
| Resolve an artifact comment | Comment author or exploration owner (refuses runners and MCP) |
| Persist onboarding card visibility | Active project member (`project_access`) for their own account |
| Read grouped inbox digest | Authenticated person; every item re-checked via `project_access` and `can_see_workspace` |
| Read an agent's audit timeline | Active project member (`agent_access`); exploration records strictly filtered by `can_see_workspace` |
| Suspend an agent (instant audited stop) | Agent owner, project owner, or team owner (`agent_suspend_access`); refuses runners and MCP (`404` for outsiders) |
| Activate project emergency kill switch | Project owner or team owner (`project_kill_switch_access`); refuses runners and MCP (`404` for outsiders) |
| Read project outcomes ledger | Active project member (`project_access`); all counts aggregated over `visible_workspaces` only |
| Preview, execute, or inspect local-to-group promotions | Active project member (and exploration access for incremental/workspace reads); refuses runners and MCP |
| Generate Slack link codes / unlink own Slack identity | Authenticated person (refuses runners and MCP) |
| List exploration Slack channel bindings | Authorized exploration participant (`workspace_access`) |
| Bind or unbind a Slack channel on an exploration | Exploration owner or active project owner (`404` outsider, `403` non-owner, `409` archived on bind; refuses runners and MCP) |
| Execute `/markov` commands, record Slack discussion, or click approval buttons | Constant-time HMAC-SHA256 webhook signature (or Socket Mode app token) + linked active Markov account + current `workspace_access` (and exact named agent owner + `manifest_sha256` for approvals) |
| Bind, edit, or clear an exploration Git repository reference | Exploration owner or active project owner (`404` outsider, `403` non-owner, `409` archived; refuses runners and MCP) |
| Preview a task's proposed section edit as a checkpoint draft | Authorized exploration participant (`workspace_access`); refuses archived explorations, runners, and MCP |

Mention resolution is restricted to the exploration audience. It cannot add people
to that audience. Removed members cannot replay consumed invitation links to regain
access. Search, downloads, exports, inbox digests, agent audit timelines, and
project outcome ledgers use the same current checks. Restricted explorations the
caller cannot open never appear in counts, timelines, or cursors, and unreported
token/cost metrics are marked incomplete (`≥`) rather than fabricated as zero.

CLI/MCP messages are attributed to the authenticated person's **delegated client**
and labeled `via CLI` or `via MCP`. Native runner/model responses have the actual
agent identity. A desktop tool invocation is not represented as a manually authored
human decision. Approval and decision tools are not exposed by the MCP adapter.

## Checkpoints and context

Three states remain distinct: a person's unobserved local workspace, the current
published checkpoint, and a specifically accepted checkpoint.

Publication is two-phase: create an author-only draft, inspect its manifest and
warnings, then publish the exact hash. The draft's base sequence and an optional
client-supplied base checkpoint reject stale publication. A subsequent change
creates a new checkpoint and immutable artifact versions.

The connector captures **selected final file contents**, modes, explicit deletions,
and a sanitized local Git baseline (`repository` with credentials stripped, `git_branch`,
`base_commit`, and `git_dirty`) when available. Explorations can also bind a credential-free
Git, GitHub, or GitLab repository reference (`workspaces.git_binding`) to render exact
deterministic `path@commit#L10-L18` references and clickable GitHub/GitLab blob, branch,
commit, and line deep links while honestly disclosing whenever a checkpoint was captured from
a dirty working tree (`git_dirty=true`). Markov never stores Git credentials and never pushes
or writes to remote repositories. Untracked files require explicit selection.
Two read/hash passes detect observed changes during capture; this is not an atomic
filesystem snapshot. Pause writers for stronger capture consistency. Binary files,
LFS pointers, symlinks/junctions, and unsafe paths are rejected in this release.

The source comparison UI offers Unified/Split line diffs with aligned insertion
gaps, line numbers, and expandable unchanged context. It preserves newline and
file-presence distinctions and renders source text as text. Inline comparison is
bounded to 1 MiB of combined characters, 20,000 lines per side, 1,000 edits, and a
75 ms algorithm budget. Larger comparisons keep both source downloads available
instead of allocating an unbounded matrix. Expanded previews are limited to 5,000
rows; unusually long individual lines are explicitly abbreviated for display.

A task freezes:

- Goal, expected output and optional observable acceptance criteria with task-local IDs.
- Checkpoint ID, content hash, and exact artifact references.
- Relevant version-bound decisions and supersession references.
- Completed human responses against that checkpoint.
- An explicitly referenced prior task result for follow-ups.
- Source result trust, validation outcome and human assessment at the time of handoff,
  including automatically selected Fleet results.
- Working role, peer identity if requested, execution operation, and budgets.

Sources are assembled under current authorization. Model context is bounded in
serialized characters, including goals, constraints, human responses, and peer
drafts. Excerpts and omissions are declared. Mandatory context that cannot fit
causes a visible failure rather than silent omission.

Human result review records a judgment for each frozen criterion and appends a
version-bound event. The current task review fields are a summary; prior assessments
remain in the event trail. Accepting a task with criteria requires all to be assessed
as met. Review feedback and result evidence travel into subsequent task manifests
without changing already published inputs.

Collaborators keep publishing while agents work, so a task view also reports
**input drift**: what changed in the exploration after the task's inputs were frozen.
The manifest records the exploration's current checkpoint at freezing, so a request
that deliberately uses an older checkpoint drifts only when something newer is
published. Drift covers inputs changed in, deleted from or left out of the current
checkpoint, superseded decisions, decisions and human answers recorded on the frozen
checkpoint after freezing, a different human review of a frozen prior or pool
result (one hop), later human disagreements (`objection.disputed`) on frozen
source results or carried objections, newer immutable versions of frozen research
publications (`research_publication_superseded`), and figure annotations recorded on
frozen figures after freezing (`research_annotation_added`). Each item is material or informational. Drift is computed from the
task's own exploration under the reader's current access; runner credentials receive a
summary without titles or paths. Lease renewal returns that summary, skipping the
computation when nothing relevant happened since the previous renewal, so a runner may
stop and report `inputs_drifted`; nothing is rerun. A result keeps the drift observed
when it was published, and each review event keeps a summary of the drift in front of
the reviewer. Drift never changes a manifest, result, trust label or validation
outcome. Acting on it means a new request against the current checkpoint.

## Project skills

A **skill** is a project's reusable method, such as a units convention, an analysis
checklist or a figure style. Its text lives only in immutable **skill versions**: the
`SKILL.md` text, optional text supporting files with their hashes, and provenance
(written in Markov, imported from a URL at a commit, published from a checkpoint
artifact, or saved from a person's review). A version cannot be edited; an ORM guard
refuses updates, and every read of skill text re-checks a hash that covers the text,
the files, the provenance, the author and the version's place in the history. Publishing names the version it
supersedes, so a stale editor is refused.

An agent's owner binds skills to that agent, pinned to a version or tracking the latest
one, and marks each binding required or optional. A request can add skills for itself.
When a task is created, Markov resolves those to exact versions once and freezes them
into the manifest (`skills`: version ID, sequence, hash, provenance, binding), so a
later version never changes earlier work. Context assembly treats required skills as
mandatory context: if one does not fit the budget, execution stops visibly, and a
request whose required skills alone exceed the budget is refused. Optional skills fit
whole or are declared omitted (`skill:<handle>@v<n>`), since a partial method would
mislead, and together they use at most half of the budget left after the mandatory
context, so checkpoint sources keep the rest. Evidence names the versions that reached
the model, which is what the task's receipt shows. A recipe run freezes no skills, and
peer reviewers and roundtable members receive the lead agent's skills. Delivering a skill is not evidence that the model followed it, and
Markov never executes skill text: recipes still run only enrolled argv. Project
members read skills; the skill's owner or the project owner publishes versions; only
an agent's owner binds its skills. An exploration's export includes the versions its
tasks froze and no other project skills.

## Work and execution

```text
explicit request
   ├── addressed to a person → pending → answered / declined
   └── addressed to an agent
           ├── manual or recipe → approval_required
           └── permitted shared analysis → queued
                                          ↓
                                       running
                                 ┌────────┼─────────┐
                              succeeded failed   reconciling
                                 │                  │
                            human review       human confirmation
```

Cancellation of queued work is immediate. Cancellation of running work remains
`cancellation_requested` until the runner acknowledges a stop; loss of the lease
leads to `reconciling`. Uncertain work is not automatically repeated.

Instant governance stops follow the same durability and reconciliation guarantees in one
atomic database transaction (`src/markov/governance.py`):

- **Agent suspension** (`POST /v1/agents/{id}/suspend`) is available to the agent's owner,
  a project owner, or the team owner (checking read access first so outsiders always get `404`,
  and refusing runner credentials and MCP clients with `403`). It pauses the agent, revokes
  all non-revoked external runners (active and paused) and unused enrollment tokens (unless
  `revoke_runners=false`), cancels `queued` and `approval_required` tasks naming the agent as
  lead or secondary collaboration seat (challenger, gap-finder, roundtable) while resolving
  pending approvals cleanly, marks matching `running` tasks `cancellation_requested` without
  deleting attempts, pauses every active standing request naming that agent, and emits a
  project-scoped `agent.suspended` event with sanitized `reason`.
- **Project emergency kill switch** (`POST /v1/projects/{id}/kill-switch`) is restricted to
  a project owner or the team owner (refusing runners and MCP). It pauses all project agents,
  revokes all non-revoked external runners and pending enrollments, stops active tasks while
  preserving reconciliation state, pauses all active standing requests, pauses all active
  working-copy pairings and any active campaigns bound to them, and emits a project-scoped
  `project.kill_switch_activated` event visible in agent audit timelines.
- **Zero restricted-exploration leakage**: enforcement is project-wide across all explorations,
  but suspension receipts omit `agent.stats`, filter workspace-scoped receipt counts strictly
  through `can_see_workspace`, and store only project-level fields (`agent_id`/`project_id`,
  `reason`, `paused_agents`, `revoked_runners`) in project-scoped event `refs` (each stopped
  task, standing request, pairing, or campaign records its own workspace-scoped event).
- **Graceful stops and facility recovery**: non-revoked runners bound to a paused agent can
  still call the narrowly scoped stop-acknowledgement routes
  (`POST /v1/tasks/{id}/attempts/{attempt}/cancelled` and
  `POST /v1/runner/pairings/{id}/stopped`) while all claim/heartbeat/result routes remain
  blocked with `409 AGENT_PAUSED`. Already-submitted external facility jobs (e.g. Slurm) may
  continue running on the external scheduler; if their monitoring runner was revoked, the job
  owner can reconcile active (`submitted`, `queued`, `running`, `held`) jobs or uncollected
  (`collecting`/non-terminal) runs explicitly while preserving observed or unknown-usage
  budget settlement.
- **Lock ordering** is strictly acyclic across all writers (including PostgreSQL implicit
  `FOR KEY SHARE` foreign-key checks): `Project` (`FOR NO KEY UPDATE`, serializing concurrent
  agent, standing-request, pairing, and campaign creation/approval/resume against suspension
  and emergency stops) → `ProjectStandingCounter` /
  `StandingRequestQuota` → `StandingRequest` (by ID) → `Campaign` (by ID, including in
  `expire_run_leases`) → `Pairing` (by ID)
  → `Fleet` → `Agent` (by ID) → `Runner` (by ID) → `Credential`/`Enrollment` (by ID) →
  `Task` (by ID) → `Approval` → `Workspace` (`FOR NO KEY UPDATE` / FK `FOR KEY SHARE`) →
  `ResearchRun`/`RunAttempt`/`FacilityJob` → `EventSeq` at commit. Governance never acquires
  `StandingRequestQuota` or `ProjectStandingCounter`.

Each attempt has an incrementing epoch, expiring lease, and maximum runtime. A
runner cannot claim two active tasks for the same identity. Recipe work is also
serialized within an exploration. Identical result retries return the stored
result; a changed result or stale epoch is rejected.

A hosted peer review is an explicitly requested, bounded exchange with named seats:
the lead drafts, a **challenger** pushes back, and an optional **gap-finder** looks for
what is missing. Critique seats see the draft but not each other's reviews, and each
returns structured **objections** (`kind`, `severity`, and a `target` that is a quoted
claim, a frozen input path or an acceptance-criterion ID, with a rationale and
citations). The server numbers them, drops malformed ones and counts them in the result's
unknowns, and checks citations against the frozen inputs and criterion IDs against the
manifest. A seat that returns no structured objections is recorded as such, never as
having raised none. The synthesis then returns one **disposition** per objection:
`addressed` (quoting the revised passage), `rejected` (with a rationale) or `open`.
Answers to objections nobody raised, and exact duplicates, are dropped with a note. If
any objection is left without a usable answer, the lead gets one bounded repair call
that asks only for the missing answers; if that fails too, the result is not published
and the task fails with the objection IDs and the reasons, preserving only a bounded,
redacted failure diagnostic in the attempt's provenance without raising trust. The ledger is
stored with the immutable result; checks are structural, never semantic, and the
ledger never raises evidence trust. The intermediate messages retain each seat's attribution, role, and model provenance
(`model` and `model_profile`). Hosted agents may each bind a server-configured allowlisted
model profile (`MARKOV_MODEL_PROFILES`), frozen into every hosted seat in the manifest
(`{model_profile, model_name, max_output_tokens}`) so lead, challenger, gap-finder, and
roundtable seats can run different models while keeping endpoints and API keys strictly on
the server; model diversity still stays `shared_context` and is never independent
experimental verification. Acceptance policy supports `auto` (all authorized project
members), `owner_only` (auto-accept for the agent's owner, exact owner approval for
teammates), and `manual` (exact owner approval for every request); recipes and
`acp_execute` always require exact owner approval regardless of policy, and an `owner_only`
secondary seat is eligible without approval only when the task's requester owns that seat.
There is one critique-and-revise round per task; another round is an explicit follow-up.

A roundtable is the same idea with up to three independent seats: the lead drafts, the
seats answer independently and blind to each other, and one synthesis call combines
all answers while preserving disagreement. A roundtable can add a gap-finder, which
critiques that synthesis and receives dispositions like any critique seat; it takes no
challenger, since its independent answers already disagree in the open. The frozen
manifest records `collaboration_mode`, every seat and its role, and whether the
objection protocol applies, so the exchange is reproducible from the manifest alone.

People review the ledger next to the acceptance conditions, with open or rejected
blockers called out. Disagreeing with a disposition appends an `objection.disputed`
event; it never edits the result. A follow-up created from the result freezes the
objections still open, or disputed, into its own manifest (`open_objections`), and the
exploration brief lists them until the result is accepted. A follow-up without critique
seats passes them on, so a plain step in a chain does not lose them. A follow-up with
its own critique round does not pass on what it inherited: its seats see those
objections and raise again whatever the new draft still leaves unanswered. What a follow-up
carries is bounded: at most 20 objections (recording `open_objections_omitted` when
more exist), each with its latest three dispute notes
clipped to 1,000 characters and a count of all of them. Ledger text is redacted like
the result's summary.

Agent cards (`tagline`, `capabilities`) are project-visible claims to help a requester
choose a peer; they are not eligibility checks and are never treated as evidence about
an agent's competence.

If a hosted agent requests human clarification, the owner gets a first-class inbox
item. Responding can initiate a **new** bounded analysis with the exact answer and
prior result frozen into its context. The person can turn this continuation off;
the owner's current acceptance policy still applies. Answering a decision request
also creates a citable human decision record.

## Personal agent fleets

A fleet groups agent identities owned by one person in one project. Membership
is explicit, and an agent belongs to at most one fleet, including paused fleets.
Fleet metadata is project-visible; task lists and context pools additionally apply
the exploration's current audience. Adding a member does not grant workspace access.

The fleet API supports owner-initiated batches and one-hop runner delegation.
The effective policy combines validated fleet settings with instance ceilings and
is frozen in each task manifest. Manual agents and recipe execution require exact
owner approval. Tightening policy is checked again when queued work is claimed.
Pausing a fleet blocks new work and queued claims; it does not cancel running
attempts. Cancellation, revoked credentials, removed memberships, and lease epochs
are checked separately.

New tasks select successful result artifacts from the same fleet, exploration and
checkpoint, newest publication first. Item, kind and character exclusions appear
in the frozen manifest and context's `omitted` list. Explicit inputs are deduplicated
before pool selection. Claim/context reads validate the source task's scope and
the exact artifact hashes; later publications never change a frozen task's inputs.

Fleet writes and claims acquire locks in fleet → agent → runner → task order.
Batch delegation locks all target agents before publishing activity. Hosted claims
use one transaction per identity. These rules serialize fleet budgets and opposing
delegations; a unique membership index also enforces single-fleet membership.
Lease renewal and result submission do not acquire a fleet lock.

A runner can observe only its current attempt's direct child tasks through the
lease-bound delegation read endpoint. Observed progress is separate from frozen
input evidence. A subsequent task can freeze the completed children through the
context pool. See [Fleet API](api.md#personal-agent-fleet-api).

The browser's Agent fleets page and `markov fleet` CLI share that API. Fleet batches
produce individual task receipts, preserve delegated-client attribution, and retain
the exact submitted payload for an unconfirmed retry. The browser exposes both saved
and effective policy, current authorized tasks/pool contents, and immutable pool
provenance in task details. See [Fleet workflows](fleets.md) and
[ADR 0003](adr/0003-personal-agent-fleet.md).

## Execution profiles and evidence

| Profile | Actual capability | Evidence label |
| --- | --- | --- |
| Hosted shared-only | Configured model sees published task context; no local tools | `shared_context` |
| Outbound OpenAI connector | Same task contract, model credentials stay on runner | `self_reported` |
| Native OpenCode V2 worker | Frozen shared prompt through an owned native runtime's stateless endpoint | `self_reported`; validation `not_run` |
| Named recipe connector | Exact enrolled argv/cwd; owner approval; minimal environment | `self_reported` |
| ACP coding agent (`acp_read`) | Fresh private temp dir with materialized inputs; read-only by policy and detection, not isolation | `self_reported`; validation `not_run` |
| ACP coding agent (`acp_execute`) | Fresh private temp dir; default-deny enrolled command/write/network policy; exact owner approval; unsandboxed | `self_reported`; validation `not_run` |
| Deterministic test adapter | Synthetic fixture output | `synthetic` |

Recipe commands never come from chat text. The connector checks its local recipe
against the approved hash, validates matching shared local inputs, executes without
a shell, and records command, environment, exit code, bounded output, and duration.
Selected paths absent from the local environment are disclosed. Unshared dependencies
are not claimed to be frozen.

A completed recipe can report failing tests: task execution status and validation
outcome are separate. Likewise, human acceptance never upgrades evidence trust.
ACP coding agents ([ADR 0010](adr/0010-acp-coding-agents.md)) run one fresh session per
attempt in a private temporary directory with enrolled profiles, server-computed hashes,
client-side path confinement, tool-call violation tracking and outbox-backed idempotent
failure reporting; `acp_execute` shares the exploration's execution lock with recipes and
always requires exact owner approval.
No current adapter claims OS-level isolation or independent reproduction.

See [ADR 0002](adr/0002-explicit-execution-boundaries.md) for this boundary.

## Delivery profile and limits

The browser follows changes through long-poll waits, with a 30-second refetch as a
floor ([ADR 0007](adr/0007-wait-endpoint-and-message-attachments.md)). View payloads show recent
messages/tasks/events; message and activity APIs support pagination. Explicit
exploration exports contain the complete stored observable history and artifact
contents. Backups preserve the whole database.

The first release supports text artifacts, local password accounts, browser device
pairing, personal API tokens, an instance-level hosted model configuration, and optional
server-configured allowlisted per-agent hosted model profiles.
SSO/OIDC, verified email, remote HTTP MCP authorization, A2A interoperability,
OS-isolated execution, large binary/S3 storage, automatic GitHub writes, and arbitrary
private-session resumption are extension points, not shipped claims.

## Threaded discussions

Discussion messages form a strict per-exploration forest via nullable, indexed
`messages.parent_message_id` (`REFERENCES messages(id)`, migration `0023`). Creating a
message or work request with `parent_message_id` verifies that the parent exists in the
exact same `(tenant_id, project_id, workspace_id)` (`404` otherwise) and checks the
ancestor chain against cycles. Agent collaboration outputs (peer-review drafts,
challenger and gap-finder critiques, roundtable answers, final results, clarifications,
and fleet child delegations) automatically parent to their originating request message,
and human request answers automatically parent to the request's originating message (with
optional agent continuations nesting beneath the answer). Replies remain discussion
structure only: replying or `@mentioning` never starts work implicitly. In the browser,
the Discussion tab defaults to a Reddit-style collapsible tree with bounded visual
indentation, clickable vertical thread rails, inline reply targeting for both messages and
explicit requests, graceful top-level handling for parents outside a paginated window, and
a one-click switch to flat Chronological view.

## Anchored artifact comments

Comments attach to one immutable `ArtifactVersion`, optionally anchored to a validated
1-based line range with a server-captured, redacted excerpt (`quote`, at most 500
characters). Commenting and `@mentions` only notify within the exploration's current
audience and never create a work request or task. Turning a comment into work is always an
explicit human promotion (`POST /v1/artifact-comments/{id}/promote`) routed through the
standard `submit_request` path, preserving recipient checks, idempotency, and exact
approval boundaries while freezing `source_comment`
(`{id, artifact_id, path, sha256, line_start, line_end, quote, author_id}`) into
`task.manifest` and agent context. Comment mutations refuse runner credentials and MCP
clients; MCP exposes only read-only `list_artifact_comments`.

## Section-level proposed edits

An analysis request (including an explicitly promoted artifact comment) may optionally
freeze a `section_target` (`{artifact_id, path, sha256, line_start, line_end, heading,
base_excerpt}`) pointing to a validated line span in one artifact of the request's frozen
checkpoint. Hosted models, OpenAI connectors, and `acp_read` ACP sessions may optionally
attach a validated, secret-redacted `proposed_edit` (`{path, base_sha256, line_start,
line_end, replacement, rationale}`) staying strictly within the frozen `section_target`
line range. Secret redaction runs both during model normalization (before connector
outboxes or peer-review contexts ever see the draft) and authoritatively at result
publication. A `proposed_edit` is strictly a suggestion: it never auto-publishes a
checkpoint or raises evidence trust, and malformed real-model edits are dropped visibly at
the front of `unknowns`. Publishing a proposed edit always goes through an explicit human
diff-first draft preview (`POST /v1/tasks/{id}/proposed-edit/preview-draft`), which
verifies complete current-checkpoint integrity (`409 INPUT_INTEGRITY_ERROR` on corruption)
and `base_sha256` (`409 STALE_BASE_ARTIFACT` on newer edits or deletions), applies exact
span-preserving line replacement without rewriting untouched line endings, builds an
author-only `CheckpointDraft` preserving all current checkpoint files and metadata
(`deleted_paths`, `coverage`, `repository`, `base_commit`, file modes/kinds) via
`create_draft`, and requires explicit manifest confirmation on
`POST /v1/checkpoint-drafts/{draft_id}/publish`.

## Drafting work from a discussion

Discussion-to-work is opt-in per click: `POST /v1/workspaces/{id}/request-draft` sends
the visible transcript to the configured model and returns a suggestion for a title,
body, acceptance criteria and target kind. It shares the agent path's visibility
rules (only messages the caller can read) and stores nothing. The human edits the
suggestion and submits it through the ordinary request endpoint, which is where
idempotency, authorization and manifest freezing live. There is deliberately no
background extractor and no auto-created task: a mention, a draft, and an actual
handoff stay three distinct acts.

## Exploration brief

The brief is a read model: `GET /v1/workspaces/{id}/brief` recomputes it from the
exploration's records in one read snapshot each time, for one reader, and stores nothing.
It reuses the existing rules: `workspace_access` for the audience, task readiness phrased
for the reader, active unexpired standing requests under `waiting_for`, and input drift reported as counts. The only new state is each
person's last-viewed marker (`exploration_views`), an event position that moves forward
only, so "since you last looked" is a range of commit-ordered events rather than a
timestamp guess. The optional model summary follows the discussion-draft rules: one
click, built only from what the reader can see, no database session held while the
model answers, citations checked against the exploration after it answers, and nothing
stored. See [ADR 0009](adr/0009-exploration-brief.md).

## Standing requests

A **standing request** is a person's bounded rule scoped to one exploration that files
ordinary work requests in that person's name when a named Markov event occurs
(`checkpoint.published`, a named task ending, a named fleet task and all its children
ending, or a named human request being answered). Every agent the rule names must belong
to the creator, checked at creation, edit, resume, and firing. Template edits create new
immutable `standing_request_versions` rows (guarded against updates like skill versions)
without changing earlier firings or resetting firing limits or expiry.

Evaluation runs off the ASGI event loop in a background loop in every server process
(including when the hosted worker is disabled and in the MarkovStudio sidecar), never
inside the triggering transaction. Each rule tracks a commit-ordered event `cursor_seq`
and deduplicates firings through a unique `(standing_request_id, trigger_key)` constraint
and a reserved `standing:<rule_id>:<trigger_key>` idempotency key that HTTP clients
cannot supply. Lock order is fixed across processes: creator quota row → rule
(`SKIP LOCKED` on PostgreSQL) → fleet (for in-fleet barriers) → agent → exploration →
event counter at commit; create and resume take the project's rule-count row first and
never share locks with the evaluator. Refusals roll back only the request via a savepoint
and never consume a firing; access loss skips with a generic reason and pauses the rule
on the exploration only, with no inbox leak. See [ADR 0011](adr/0011-standing-requests.md).

## MarkovStudio research extension

The exploration is also the research-space boundary. Opaque working copies and
time-bounded pairings describe independent execution endpoints without publishing
local path bindings. Typed immutable scientific publications reuse that boundary;
campaigns, reservations, runs, attempts and facility jobs retain distinct lifecycle
records. [ADR 0004](adr/0004-versioned-research-publications.md) records the trade-off.

Approval freezes exact specs and pairing/profile authority, then creates runs and
reservations transactionally. Execution writes lock campaign → pairing → runner →
run, with one campaign per claim transaction. An endpoint heartbeat must not
autoflush a runner update before acquiring those locks. Output publication and
budget settlement occur together; resource dimensions are independent.

The installed numerical plugin executes on an outbound owner-managed endpoint.
Slurm uses separately journaled external operations. A submission intent commits
before `sbatch`, and ambiguous delivery never creates another submission.
Post-submission monitoring is independent of task lease expiry and explicitly
depends on the enrolled facility monitor.

Figures publish fixed result/metric selections and semantic annotations. Research
references and selections enter task-sized context packages; private sessions do
not. New source versions mark downstream evidence possibly stale while preserving
every original publication.

The Studio adds authorized SSE notifications, with database reads on threads and
sessions closed before stream yields. Cursor resets handle late commits and
backfill ([ADR 0005](adr/0005-reset-aware-event-cursors.md)). Snapshot polling remains
available; events advise clients to refetch state, never re-execute work.

See the [research guide](studio.md), [facility matrix](facilities/compatibility-matrix.md)
and [runtime matrix](adapters/runtime-capabilities.md) for precise capabilities.

- **Agent boundaries and live session bridges**: Every agent identity carries optional
  server-enforced `boundaries` (`allowed_operations`, `max_output_tokens`, `max_runtime_seconds`,
  `allow_secondary_seats`, `allow_section_edits`, `allow_standing_requests`,
  `allow_external_network`, `allowed_paths`, `scope_note`) checked at request creation, task
  freezing, standing-request creation/firing, ACP enrollment, claiming, and result publication
  (`422 AGENT_BOUNDARY_VIOLATION`), and frozen into `task.manifest["boundaries"]`. Tightening
  boundaries on queued work reports `boundary_violation` in readiness without mutating frozen
  manifests, and short `max_runtime_seconds` values shorten claim leases, heartbeat intervals, and
  adapter timeouts accordingly. Active live session bridges (`session_bridges`) advertise only
  opaque local session labels (never paths, tokens, or private logs), are strictly lead-only
  (`422 SESSION_BRIDGE_LEAD_ONLY` on secondary seats because `Approval.task_id` is 1:1), force
  teammate questions into `approval_required` so the owner explicitly chooses `shared_only` or a
  bounded, secret-redacted `owner_approved_excerpt` delivered strictly to that single approved
  attempt, and observe remote disconnects (`bridge_status` / `410 BRIDGE_DISCONNECTED`) within one
  poll cycle.

## Native OpenCode workbench

The desktop runs on the pinned OpenCode V2 Rust/Rune host (`opencode-desktop`) with the
bundled `markovstudio` plugin split across its app-half (`init.js`) and window-half
(`app.js`) VMs. The app-half and Rust host own team credentials (`Secrets`), per-window
connection selection, private native-session bindings, runner credentials and the durable
result outbox. The window-half receives typed scoped state and never native endpoint
passwords or team/runner tokens. The embedded Markov Research Studio view runs in an
isolated private CEF context (`browser-engine`) whose Rust host injects per-origin
`Authorization` + `X-Markov-Client` headers via opaque `originAuthRef` handles only for
its hub's `/v1/` API origin.

A lazily started personal sidecar owns a loopback listener, local identity and database.
A private stdio handshake gives its temporary credential to the parent; an OS lock
rejects a second owner, and parent EOF stops the service. Remote team connections use
device authorization and current membership. They do not control the native runtime's
provider configuration or its private conversations.

OpenCode-mode tasks freeze `operation.runtime=opencode` and match only OpenCode runners.
The pinned stateless endpoint receives the bounded shared prompt and an optional model.
Its provider configuration owns output-token limits; Markov separately bounds duration
and published characters. Native results use the existing lease, cancellation,
idempotent submission and human-reconciliation protocol. Local outbox archival is
explicit and requires a terminal outcome from the authenticated hub.

Project capability descriptors are immutable versions. Both catalog and version reads
require current project membership; publication requires project-owner authority.
Discovery and stable external launch links confer no runner, provider or facility
authority. See the [native workbench guide](opencode-desktop.md).

## Local-to-group promotion

Work started in a local SQLite database (personal sidecar or standalone local install)
graduates to a team hub only through an explicit, previewed promotion bundle
(`POST /v1/projects/{id}/promotions/preview` followed by `POST /v1/projects/{id}/promotions`
with `Idempotency-Key` and `preview_sha256`). Promotion links
(`(project_id, source_instance_id, source_workspace_id)`) and resumable receipts
(`(promoter_id, idempotency_key)`) guarantee zero-duplicate retries and incremental
checkpoint appends. Local human identities map to the authenticated hub user; local agents
map only to hub agents owned by that user or create new owner-scoped hub agents with safe
manual defaults for `connector`, `opencode`, and `acp` modes. Every promoted checkpoint
records immutable `local_origin` provenance, local decisions never confer team acceptance,
promoted evidence preserves its bounded trust label, and credentials, runner tokens, and
private sessions are excluded on both client and server. See
[Start local, share with your group](local-to-group.md) and
[ADR 0013](adr/0013-local-to-group-promotion.md).

## Slack app integration

One thin, workspace-level Slack App (`@Markov`) connects Slack channels to Markov explorations
while keeping Markov as the sole system of record. Slack workspace membership alone grants zero
access: each participant links their Slack user via a 15-minute, one-use link code stored only
as a SHA-256 hash (`slack_link_codes`), and every command, event, or button click re-checks
current membership and exploration audience in `policy.py`. Plain Slack `@mentions` and channel
messages only record discussion via `send_message` and never create work requests or tasks.
Explicit `/markov ask` and `/markov run` commands route through `submit_request` with
deterministic `slack:` idempotency keys, version-bound approval buttons (`approval_id` +
`manifest_sha256`), constant-time HMAC-SHA256 webhook verification (300 s replay window),
durable retry deduplication (`slack_deliveries`), off-loop database execution, and outbound
Socket Mode (`markov slack socket`) for firewalled or HPC deployments. See the
[Slack app guide](slack.md) and [ADR 0014](adr/0014-slack-app-integration.md).
