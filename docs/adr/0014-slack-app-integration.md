# Slack app v1 integration

Status: accepted. Implemented in [#91](https://github.com/cshjin/markov/issues/91) (part of [#55](https://github.com/cshjin/markov/issues/55)).

Teams often coordinate day-to-day in Slack while keeping shared checkpoints, bounded agent
delegations, approvals, and evidence inside Markov. Requiring each participant to create a
separate Slack bot would scatter workspace approvals and credentials without adding version
boundaries, while treating Slack threads as the source of truth would collapse Markov's
audience, frozen-input, and human-acceptance invariants.

## Decision

### Single workspace-level Slack App (`@Markov`)

Connect Slack to Markov through one thin, workspace-level Slack App (`@Markov`). Markov
remains the sole system of record for accounts, project and exploration audiences, immutable
checkpoints, frozen task manifests, runner leases, approvals, decisions, and evidence.
Slack posts concise summaries and direct links back to the Markov hub by default; it never
dumps raw artifact contents or mirrors private runtime conversations.

### Explicit identity linking via one-use hashed codes

Slack workspace membership alone grants **zero** access to Markov:

- An authenticated Markov user generates a short-lived (15-minute), one-use link code via
  `POST /v1/slack/link-codes` (browser UI on **People & agents** or **Settings & connections**).
- Markov stores only the SHA-256 hash (`slack_link_codes.code_hash`) — never the raw code in
  plaintext.
- The user runs `/markov link <code>` in Slack. Markov locks the code row, verifies it is
  unexpired and unconsumed, creates the `(slack_team_id, slack_user_id) -> user_id` row in
  `slack_identities`, and marks `consumed_at` atomically.
- Every subsequent command, event, or interactive action re-resolves the linked Markov user
  and re-checks active account, team, project, and exploration audience membership in
  `policy.py`. Unlinked users receive a clean refusal (`"Link your Slack account in Markov
  first with /markov link <code>."`), and removed members immediately lose Slack access.
- Users can unlink their own Slack identities at any time (`DELETE /v1/slack/identities/{id}`).

### Channel bindings and audience boundaries

- Only an exploration owner or active project owner can bind a Slack channel
  (`POST /v1/workspaces/{id}/slack-bindings`) or unbind it
  (`DELETE /v1/slack-bindings/{id}`).
- Outsiders receive `404`, non-owner members receive `403`, archived explorations refuse new
  bindings with `409`, and runner credentials and MCP clients (`X-Markov-Client: mcp`) are
  refused (`403`) on all Slack mutations.
- Binding a channel never widens the exploration's audience. Every command or message checks
  the caller's current `workspace_access`, and every `@<handle>` target is resolved strictly
  within `principals(db, workspace)`.

### Explicit `/markov` commands vs. plain `@mentions`

Markov's core boundary holds in Slack without exception: **a mention is not a work request.**

- Plain channel messages and `@Markov` / `@handle` mentions received through `POST /v1/slack/events`
  only record discussion via `send_message` (attributed `client_source="slack"`) when the
  sender is linked and currently authorized on the bound exploration. Bot messages and
  subtypes are ignored. Plain mentions **never** create a `WorkRequest` or `Task`.
- Explicit `/markov` commands (`POST /v1/slack/commands` or Socket Mode `slash_commands`):
  - `/markov help` — ephemeral usage guide.
  - `/markov link <code>` — atomically consume a one-use link code.
  - `/markov status` — read-only summary of current/accepted checkpoint, open requests,
    pending approvals, and hub link.
  - `/markov checkpoint` — read-only summary of current and accepted checkpoints (Slack never
    auto-publishes unobserved local files).
  - `/markov ask @<handle> <question>` — calls the standard `submit_request` path with
    `client_source="slack"`, deterministic `slack:` idempotency key, the current checkpoint,
    and current `policy.py` authorization.
  - `/markov run <recipe> @<agent> [note]` — files an `experiment` request through
    `submit_request`, always entering `approval_required` with version-bound Approve/Decline
    buttons.

### Version-bound approval buttons

Whenever a task filed from Slack requires approval (`manual` policy, `owner_only` policy
requested by a teammate, or any recipe experiment), Markov includes Block Kit **Approve**
(`markov_approve`) and **Decline** (`markov_decline`) buttons whose payload carries the exact
`approval_id` and 64-character `manifest_sha256`.

Clicking a button routes to `POST /v1/slack/interactions` (or Socket Mode `interactive`),
which resolves the clicking Slack user's linked Markov account and calls `approve_task` in
`src/markov/tasks.py`:

- Only the exact named agent owner can approve or decline (`403` for any other user).
- Any stale or tampered `manifest_sha256` is rejected (`409`).
- Cross-channel mismatches against a bound channel are rejected (`404`).

### Transport security, off-loop execution, and retry deduplication

- **HMAC-SHA256 signing & replay window.** Every signed HTTP webhook verifies
  `X-Slack-Signature` and `X-Slack-Request-Timestamp` with constant-time `hmac.compare_digest`
  over `v0:{timestamp}:{raw_body}` within a 300-second replay window (`503 SLACK_NOT_CONFIGURED`
  if signing secret is unset; `401` on missing, expired, or invalid signatures). Even Slack's
  `url_verification` challenge is accepted only after signature verification.
- **Off-loop database execution and `<3s` acknowledgement.** Inbound webhook routes read the raw
  request body asynchronously and run all synchronous SQLAlchemy/SQLite transactions on worker
  threads via `anyio.to_thread.run_sync`. `POST /v1/slack/events` and `POST /v1/slack/interactions`
  acknowledge immediately (`200 {"ok": true}`) and process off-loop via `BackgroundTasks` (posting
  ephemeral refusals back to the clicking user on authorization or hash mismatch). `POST /v1/slack/commands`
  also acknowledges `ask`/`run` immediately when Slack supplies an official `https://hooks.slack.com/`
  `response_url`, never includes interactive buttons in ephemeral command acks, and never queues
  raw `/markov link` codes.
- **Durable retry and dual-event deduplication.** Every command (`cmd:<trigger_id>`), event
  (`event:<team_id>:<event_id>` plus message-level `msg:<team_id>:<channel_id>:<ts>` so paired
  `app_mention` + `message` events record at most one Markov discussion message), and interactive
  button click (`action:<action_ts>:<user_id>`) claims a unique row in `slack_deliveries` before
  mutating Markov state. Duplicate interactions never emit duplicate outbound Slack posts.
  Rejected attempts roll back cleanly without poisoning future valid requests.
- **Outbound Socket Mode for HPC and firewalled hosts.** `markov slack socket` requires both
  `MARKOV_SLACK_APP_TOKEN` (`xapp-…`) and `MARKOV_SLACK_BOT_TOKEN` (`xoxb-…`), opens a TLS
  WebSocket via `apps.connections.open`, acquires a bounded concurrency permit (`Semaphore(8)`)
  before acknowledging `envelope_id`, and dispatches `slash_commands`, `events_api`, and
  `interactive` concurrently through the exact same handlers as signed HTTP webhooks.
- **Multi-process safe threaded outbound updates.** `SlackThreadLink` (project-scoped with
  `tenant_id` and `project_id`) starts with `last_notified_status = null` until the initial root
  `chat.postMessage` succeeds with a non-empty `ts` and records `slack_thread_ts`. `SlackNotifier`
  runs in `markov serve` (when embedded worker is enabled), `markov worker`, and
  `markov slack socket`; it filters eligible unnotified/changed rows in SQL (joined with `Task`
  and `SlackChannelBinding` before `.limit(1)`), acquires one transactional lease per HTTP call
  (`claim_token` + `claim_expires_at`, using `FOR UPDATE OF slack_thread_links SKIP LOCKED` on
  PostgreSQL), backs off failed links for 30 s so failing links never starve healthy ones, and
  delivers declined (`cancelled`) thread updates through the same retryable claim loop.

### Strict credential isolation

- `MARKOV_SLACK_BOT_TOKEN`, `MARKOV_SLACK_SIGNING_SECRET`, and `MARKOV_SLACK_APP_TOKEN` live
  strictly in server configuration with `repr=False` and `hide_input_in_errors=True`.
- None of these secrets ever appear in `GET /v1/config`, `GET /v1/slack/status`,
  `GET /v1/slack/manifest`, task manifests, events, or logs.
- Snapshot and message secret redaction also flags/redacts Slack `xox*-…` and `xapp-…` token
  patterns.

## Consequences

- Teams behind institutional firewalls or on HPC systems can adopt Slack notifications,
  `/markov` commands, and exact approval buttons via Socket Mode without exposing an inbound
  public webhook endpoint.
- Slack remains a thin transport: full inspection, checkpoint publishing, criterion-by-criterion
  human result acceptance, and exports remain in the Markov hub.
- Migration `0022` adds five tables (`slack_link_codes`, `slack_identities`,
  `slack_channel_bindings`, `slack_deliveries`, `slack_thread_links`) with clean downgrade.

## See also

- [Slack app guide](../slack.md)
- [Architecture](../architecture.md)
- [API and task contracts](../api.md)
