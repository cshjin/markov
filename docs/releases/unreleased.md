# Unreleased

**Move work, not messages.**

Adds agent-facing collaboration primitives inspired by Pachat, SharedNet and Octo,
without changing the frozen-input, human-acceptance model.

## Included

- **Long-poll wait endpoints** (`GET /v1/workspaces/{id}/wait`, `GET /v1/activity/wait`):
  monotonic event `seq`, bounded `wait`, wake on commit, short fallback poll. Browser
  refresh now follows events instead of a fixed 3–5 s refetch. Waiting requests hold
  no pooled database connection for their duration.
- **Agent cards**: `tagline` and `capabilities` (owner-editable, project-visible),
  plus per-agent task counters (`tasks`, `succeeded`, `accepted`). The web UI shows
  the card on the People & agents page and in pickers.
- **Roundtable analysis**: request up to three additional hosted agents to answer
  independently and blind to each other; one synthesis call preserves disagreement.
  Frozen into the manifest as `collaboration_mode: "roundtable"` with the peer set.
- **Message attachments**: staged upload (`POST .../attachments`), type allowlist,
  size caps, inline storage, authorization identical to the parent exploration;
  bound to the message, never injected into agent context automatically.
- **Input drift** ([#57](https://github.com/cshjin/markov/issues/57)): task views
  report what changed after a task's inputs were frozen (changed, deleted or
  unselected inputs, superseded or later decisions, later human answers, changed
  reviews of frozen results), split into material and informational items. Outbound
  runners receive a summary on every lease renewal and can stop with
  `markov runner start --stop-on-drift`; nothing is rerun. Results keep the drift
  observed at publication and reviews keep the drift in front of the reviewer. The
  browser shows it in the task drawer and pre-fills a re-run on the current checkpoint
  without submitting it.
- **Project skills** ([#58](https://github.com/cshjin/markov/issues/58)): reusable
  methods with immutable versions (`SKILL.md` text, supporting files, provenance).
  Agent owners bind them, pinned or latest and required or optional; requests can add
  more. Tasks freeze exact versions, context assembly includes them within the budget
  and declares omissions, and a required skill that does not fit stops the task. Skills
  can be imported from a URL (fetched by the client, hash recorded) or saved from a
  review. `markov skill`, MCP `list_skills`/`read_skill`, a Skills page, skills on agent
  cards and a receipt in the task drawer. Skill text is never executed.
- **Exploration brief** ([#62](https://github.com/cshjin/markov/issues/62)): a
  catch-up computed from current records (current and accepted checkpoints and their
  difference, decisions in effect and superseded, open requests by addressee with
  readiness, results awaiting review, material input drift, recent activity), a
  per-person "since you last looked" marker, and an optional model summary whose
  citations are checked against the exploration and which is never stored. A **Brief**
  tab on each exploration, `markov brief`, and MCP `read_exploration_brief`.
  ([ADR 0009](../adr/0009-exploration-brief.md))
- **Objection ledger** ([#59](https://github.com/cshjin/markov/issues/59)): peer reviews
  have a challenger and an optional gap-finder seat (also available on roundtables).
  Critique seats return structured objections against a quoted claim, a frozen input or
  an acceptance condition, and the synthesis must answer each one (addressed, rejected
  or open); a missing answer after the bounded repair call fails the task instead of
  being dropped, preserving a bounded, redacted failure diagnostic without publishing
  a result or raising trust. The ledger is stored with the result and shown beside the
  acceptance conditions with open or rejected blockers called out. People can record
  disagreement as an append-only event (with optional `Idempotency-Key` support for
  safe retries), follow-ups freeze the unresolved objections and display them in the
  task drawer (with omission counts when truncated), disputes recorded after freezing
  surface as `objection_disputed` material input drift, and the exploration brief lists
  open or disputed objections.
- **Standing requests** ([#61](https://github.com/cshjin/markov/issues/61)): a person's
  bounded, versioned rule in one exploration that files ordinary requests in their name
  for their own agents on four Markov events (`checkpoint_published`, `task_ended`,
  `fleet_barrier`, `request_answered`). Evaluated off the ASGI loop with per-rule and
  per-creator hourly limits, savepoint refusals, immutable versions, `standing:`
  idempotency fencing, Brief "Waiting for" integration, exploration banner and management
  dialog, `markov standing` CLI, read-only MCP tools, and complete export coverage.
  ([ADR 0011](../adr/0011-standing-requests.md))
- **Anchored artifact comments** ([#84](https://github.com/cshjin/markov/issues/84),
  refs [#55](https://github.com/cshjin/markov/issues/55)): people can comment on any
  immutable `ArtifactVersion` (optionally anchored to a validated 1-based line range with
  a server-captured, secret-redacted `quote` up to 500 characters) without ever starting
  work implicitly. Mentions in comments only notify within the exploration's current
  audience. Explicit promotion (`POST /v1/artifact-comments/{id}/promote` or
  **"Turn into work request…"** in the artifact viewer) submits through the normal
  `submit_request` path (preserving recipient authorization, idempotency, and exact
  approvals), records `work_requests.source_comment_id`, freezes `source_comment`
  (`{id, artifact_id, path, sha256, line_start, line_end, quote, author_id}`) into
  `task.manifest` and agent context, and shows provenance in `TaskDrawer`. Resolution is
  limited to the comment author or exploration owner; mutations refuse archived
  explorations, runner credentials, and MCP clients. Includes `markov comment` CLI
  (`list`/`add`/`resolve`/`promote`), read-only MCP `list_artifact_comments`, exploration
  export coverage (`artifact_comments`), and `totals.open_comments` in the exploration
  brief.
- **ACP coding-agent runner** ([#60](https://github.com/cshjin/markov/issues/60),
  [ADR 0010](../adr/0010-acp-coding-agents.md)): `execution_mode: "acp"` agents and
  `adapter: "acp"` runners drive local ACP coding agents over JSON-RPC stdio in a fresh
  private working directory per attempt. Named profiles (`acp_read` and `acp_execute`) are
  enrolled with a five-second version probe, optional auth probe, `MARKOV_*` and
  permission-bypass refusal, and server-computed canonical hashes; heartbeats update only
  per-profile status (`ready`, `auth_required`, `changed`). Unsafe executable config inputs
  are refused before launch (`acp_unsafe_inputs`), full inputs are fetched through
  `GET /v1/tasks/{id}/attempts/{attempt}/inputs/{artifact_id}?epoch=` within a frozen
  `input_limit_bytes` cap (`acp_inputs_too_large`), tool calls are tracked by `toolCallId`
  with end-of-session directory verification (`acp_policy_violation`), and changed text
  files from `acp_execute` publish as immutable `results/<task>/files/<path>` artifacts.
  `AttemptFailure` adds bounded server-redacted failure `evidence` and idempotent retries
  via `attempts.failure_sha256`. Approval panels show the full ACP command, env names,
  policy rules, materialized files, skills (marking imported) and plain host-boundary
  warnings. `markov runner enroll --acp-profiles`, `markov runner enroll-acp` and
  `markov runner ready <profile>` manage local ACP profiles.
- The discussion drafter no longer holds a write session while the model answers; on
  SQLite that blocked every other write for the length of the model call. It also
  accepts a compliant draft from a real model: answers without a `summary` key were
  rejected as unusable, so drafting only ever worked with the mock adapter.
- **MarkovStudio migration to OpenCode `v2.6.7` Rust/Rune desktop and zero-ZIP x64 installers**
  ([#116](https://github.com/cshjin/markov/issues/116),
  [ADR 0012](../adr/0012-opencode-rune-migration.md)): promotes `desktop/upstream.json`
  from the Electron line (through `v2.5.1` in [#77](https://github.com/cshjin/markov/pull/77))
  to OpenCode **v2.6.7** (`e78283a2217c8c7501c5b45a4687ab1781f8e8c2`, Rust 1.99.1,
  Bun 1.4.4, CEF 158.1.0, `ENGINE_REVISION = 78`, plugin contract `1.23`), porting
  MarkovStudio to the bundled CommonJS Rune plugin (`desktop/rune-plugin/`) with host-only
  per-origin CEF embed auth (`originAuthRef`), native `markov-import`, and bounded
  `drafts.sqlite` migration (`seed/markov.rs`). Retires Electron-only sources and
  monolithic `.zip` bundles in favor of zero-ZIP native x64 installers
  (`setup.exe` / `.AppImage` / `.deb` / `.dmg` + `.tar.zst`) and one-line install scripts
  (`scripts/install.sh`, `scripts/install.ps1`, `.github/workflows/desktop-rune.yml`).
- **Workbench insights: persistent onboarding visibility, grouped inbox digest, agent audit,
  and project outcomes** ([#81](https://github.com/cshjin/markov/issues/81), refs
  [#51](https://github.com/cshjin/markov/issues/51),
  [#55](https://github.com/cshjin/markov/issues/55),
  [#56](https://github.com/cshjin/markov/issues/56)):
  - **Persistent onboarding dismiss**: `users.preferences` (migration `0019`),
    `onboarding_hidden` in `GET /v1/projects/{id}/onboarding`, and
    `PUT /v1/projects/{id}/onboarding/visibility` (`{"hidden": bool}`) replace volatile
    browser `localStorage` so hiding or restoring the setup card persists across restarts.
  - **Grouped "Today" inbox digest**: `GET /v1/inbox/digest` buckets open authorized items into
    `needs_approval`, `needs_decision`, `awaiting_review`, and `fyi` (while keeping
    `GET /v1/inbox` unchanged), with reviewing a task resolving its open result notice; the
    browser Inbox view renders the grouped digest with counts and filter tabs.
  - **Per-agent audit timeline**: `GET /v1/agents/{id}/audit` (`agent_access` + strict
    visible-exploration SQL filtering and opaque authorized cursor pagination so restricted
    explorations never leak entries, counts, or sequence numbers, and runner credentials are
    never returned), `markov agent audit`, and an **Audit** drawer (`useInfiniteQuery`) on
    every agent card.
  - **Per-project outcomes ledger**: `GET /v1/projects/{id}/outcomes` reports outcomes before
    volume (`tasks`, `attempts_per_task`, `median_time_to_decision_seconds`, 11 canonical
    `failure_classes`, per-agent breakdown, and honest `usage` with `incomplete_usage` / `≥`
    labeling that never invents `$0` cost), `markov project outcomes`, and an **Outcomes** page.
- **Local-to-group promotion** ([#83](https://github.com/cshjin/markov/issues/83),
  [ADR 0013](../adr/0013-local-to-group-promotion.md)): explicitly preview and promote
  selected checkpoints, decisions, and evidence from a local SQLite database (personal
  sidecar or standalone local install) into a team-hub project with immutable
  `local_origin` provenance, owner-scoped agent identity mapping (`connector`, `opencode`,
  and `acp` auto-created agents start on `manual` policy), trust preservation (local
  decisions never confer team acceptance; evidence keeps its bounded trust label),
  strict credential and private-session exclusion, idempotent resumable receipts, and
  incremental checkpoint appends. Adds `POST /v1/projects/{id}/promotions/preview`,
  `POST /v1/projects/{id}/promotions`, `GET /v1/projects/{id}/promotions`,
  `GET /v1/workspaces/{id}/promotion`, `markov share preview|promote|status`,
  `local_origin` provenance badges in the exploration UI, and export coverage. See
  [Start local, share with your group](../local-to-group.md).
- **Per-agent hosted model profiles and per-requester acceptance policy**
  ([#82](https://github.com/cshjin/markov/issues/82)): operators can define allowlisted
  hosted model profiles in `MARKOV_MODEL_PROFILES` (inheriting omitted defaults, exposing
  only `{key, label, model_name, provider, max_tokens}` via `GET /v1/config`, never URLs or API keys).
  Hosted agents bind an optional `model_profile`, frozen per seat (`agent`, `peer`,
  `gap_finder`, `roundtable`) into task manifests so multi-seat peer reviews and roundtables
  can call different hosted models while preserving `shared_context` trust and recording
  per-call `model`/`model_profile` in `evidence.calls`, `evidence.models`, and message
  provenance. Removed profiles fail visibly (`422 MODEL_PROFILE_UNAVAILABLE` at creation;
  `ModelError` on claim/execution) without substituting another model. Acceptance policy
  adds `owner_only` (auto-accept for the agent's owner, exact owner approval for teammates;
  recipes and `acp_execute` still always require exact owner approval; secondary seats
  check requester ownership at creation, claim, and mid-flight; ACP agents still start on
  `manual`). Adds `markov agent update`, `--model-profile` / `--policy` CLI flags,
  `markov doctor` profile output, and Team/Discussion/TaskDrawer UI support.
- **Research references in input drift & tutorial refresh**
  ([#94](https://github.com/cshjin/markov/issues/94), refs
  [#32](https://github.com/cshjin/markov/issues/32),
  [#51](https://github.com/cshjin/markov/issues/51)):
  - Input drift now tracks frozen `ResearchPublication` references and figure annotations
    within the task's exploration without any schema migration:
    `research_publication_superseded` fires when a newer immutable publication with the
    same `(kind, key)` is published after freezing (recording `manifest.research_baselines`
    so deliberately selecting an older publication version only drifts on later versions,
    with timestamp fallback for legacy manifests), and `research_annotation_added` fires
    when a new `FigureAnnotation` is created on a frozen figure after the task froze its
    inputs (using committed `Event.seq` via `manifest.annotation_cursor`, with timestamp
    fallback for legacy manifests). `RELEVANT_EVENTS` adds
    `research.dependency.possibly_stale`, `research.decision.published`, and
    `research.figure.annotated` so runner heartbeats wake immediately while
    `drift_summary()` remains strictly free of titles, keys, paths, and notes. Publications
    and annotations are batch-loaded once per exploration without unbounded `IN (...)`
    parameter lists. `TaskDrawer`'s `DriftPanel` renders both codes with direct links into
    the Research inspector, and **Re-run** preserves research publication references
    (upgrading superseded families to their current version) and `source_annotation_id`.
  - Refreshed and command-verified both `docs/tutorial.md` and `docs/tutorial.zh-CN.md`
    against current `main` (exploration **Brief**, collaboration patterns and objection
    ledger, project skills, standing requests, grouped inbox digest, ACP runners, hosted
    model profiles, OpenCode `v2.5.1`, and `markov --version` `0.2.0a5`).
- **Slack app v1** ([#91](https://github.com/cshjin/markov/issues/91), refs
  [#55](https://github.com/cshjin/markov/issues/55),
  [ADR 0014](../adr/0014-slack-app-integration.md)): single workspace-level `@Markov` Slack App
  keeping Markov as sole system of record. Adds short-lived (15 min) one-use SHA-256-hashed
  identity link codes (`POST /v1/slack/link-codes`, `/markov link <code>`), per-user identity
  unlinking (`DELETE /v1/slack/identities/{id}`), owner/project-owner channel bindings
  (`GET/POST /v1/workspaces/{id}/slack-bindings`, `DELETE /v1/slack-bindings/{id}`),
  constant-time HMAC-SHA256 webhook verification with a 300 s replay window, durable retry
  deduplication (`slack_deliveries`), off-loop inbound DB execution (`anyio.to_thread.run_sync`),
  explicit `/markov` commands (`help`, `link`, `status`, `checkpoint`, `ask`, `run`) routed
  through `submit_request` (while plain `@mentions` record discussion only and never create
  tasks), version-bound Block Kit approval buttons (`approval_id` + `manifest_sha256` checked
  by exact named agent owner), threaded summary/result notifications (`SlackNotifier`),
  outbound Socket Mode (`markov slack socket`, `markov slack manifest`), and Web UI controls
  on Team/Settings and Workspace headers. See [Slack app guide](../slack.md).
- **Section-level proposed edits with diff-first checkpoint draft review**
  ([#93](https://github.com/cshjin/markov/issues/93), refs
  [#55](https://github.com/cshjin/markov/issues/55), no schema migration): analysis
  requests (and `POST /v1/artifact-comments/{id}/promote`) accept an optional
  `section_target` (`{artifact_id, line_start, line_end, heading?}` with `StrictInt`
  bounds), validated against the frozen checkpoint and line count and frozen into
  `task.manifest.section_target` with a secret-redacted, bounded `base_excerpt` (≤ 2,000
  chars). `ResultPayload` adds optional `proposed_edit` (omitted when unset so existing
  result hashes stay unchanged), validated against exact frozen checkpoint inputs, strict
  `section_target` line bounds, and artifact line counts and secret-redacted both during
  model normalization (hosted, OpenAI connector, and `acp_read` ACP sessions, before
  outboxes or peer-review contexts see drafts) and authoritatively at publication;
  malformed real-model edits are dropped visibly at the front of `unknowns` while invalid
  runner submissions return `422 VALIDATION_ERROR` or `422 INVALID_PROPOSED_EDIT`. A
  proposed edit never auto-publishes or raises trust; explicit follow-ups carry a bounded,
  redacted `proposed_edit` summary in `prior_results`.
  `POST /v1/tasks/{id}/proposed-edit/preview-draft` (typed `ProposedEditPreviewResponse`,
  human-only; refuses outsiders `404`, archived explorations `409`, and MCP/runners `403`)
  verifies full current-checkpoint integrity (`409 INPUT_INTEGRITY_ERROR`) and target hash
  (`409 STALE_BASE_ARTIFACT` when changed or deleted), applies exact span-preserving line
  replacement without rewriting untouched line endings, and creates an author-only
  `CheckpointDraft` preserving all current checkpoint files and metadata (`deleted_paths`,
  `coverage`, `repository`, `base_commit`, file modes/kinds) for explicit two-phase
  publication via `/checkpoint-drafts/{draft_id}/publish`. Includes `--section` on
  `markov ask` / `markov request`, diff-first `markov task preview-edit`,
  `markov checkpoint publish --draft`, the Target section picker in `NewRequestModal`,
  cross-exploration audience guards and full metadata preservation across Back-to-editing
  in `NewCheckpointModal`, and the inline Unified/Split `DiffViewer` review panel with
  base/proposed source downloads in `TaskDrawer`.
- **Instant audited agent suspension and project emergency kill switch**
  ([#92](https://github.com/cshjin/markov/issues/92), refs
  [#55](https://github.com/cshjin/markov/issues/55); no schema migration required):
  - `POST /v1/agents/{id}/suspend` (agent owner, project owner, or team owner) atomically
    pauses the agent, revokes all non-revoked external runners (active and paused) and pending
    enrollments, cancels `queued` and `approval_required` tasks naming the agent as lead or
    secondary collaboration seat (resolving pending approvals), marks matching `running` tasks
    `cancellation_requested` without deleting attempts, pauses every active standing request
    naming that agent (target, challenger, gap-finder, or roundtable), sanitizes `reason`
    with `redact_diagnostic_text` (tokens, auth headers, PEM blocks, ANSI escapes), and
    records a project-scoped `agent.suspended` audit event.
  - `POST /v1/projects/{id}/kill-switch` (project owner or team owner only) serializes against
    concurrent creation via `Project FOR NO KEY UPDATE`, atomically halts all project agents,
    revokes non-revoked external runners, stops active tasks while preserving reconciliation
    state, pauses all active standing requests, active working-copy pairings, and active
    campaigns bound to paused pairings, and records `project.kill_switch_activated`.
  - Both routes check read access first (`404` for outsiders/removed members), refuse runner
    credentials and MCP clients (`403`), omit `agent.stats` and filter workspace receipt counts
    strictly through `can_see_workspace` with project-only `refs` on project events so
    restricted explorations never leak, allow narrowly scoped stop acknowledgements for
    non-revoked runners on paused agents, and allow owner reconciliation of active facility
    jobs whose monitoring runner was revoked. Adds `markov agent suspend` and
    `markov project emergency-stop`, confirmation + receipt dialogs (with external HPC/facility
    job warnings) on **People & agents**, and governance event rendering in `AgentAuditDialog`.
- **Comfortable default typography, exploration Team & agents org strip, and `@mention`-to-request assist**
  ([#100](https://github.com/cshjin/markov/issues/100); no schema migration required):
  - Scaled the MarkovStudio default typography across `web/src/styles.css` (~125% readability feel at
    100% browser zoom: `16px` body, `15px`–`16px` messages/markdown/forms, `14px`–`15px` UI controls
    and tables, `12px`–`13px` metadata/badges/eyebrows with zero sub-`12px` copy) while preserving
    WCAG 2.1 AA contrast and zero horizontal overflow on `390×844` mobile viewports.
  - Added a compact **Team & agents** organization strip (`web/src/WorkspaceOrg.tsx`) near the top
    of each exploration (visible across tabs), strictly scoped to the exploration's authorized
    audience (`state.principals`), grouping **You** first and teammates next, each followed by live
    agent status chips (ready / running / manual or auth needed / paused or offline). Hovering,
    focusing, or clicking any agent chip opens an accessible info card showing owner, tagline,
    capabilities, execution mode, model/profile, acceptance policy, bound skills, readiness,
    exploration-scoped task counters, and a quick **Ask `@handle`** action.
  - Added `@agent` mention-to-request assist in **Discussion** (`web/src/Discussion.tsx`) without
    weakening the core invariant (a plain `@mention` in **Message** mode still never starts work):
    typing `@<agent-handle>` in **Message** mode shows an inline reminder with a one-click
    **Switch to Ask `@handle`** button that preserves every typed character, and posted human
    discussion messages mentioning an authorized agent show an inline **Ask `@handle` to take this**
    action opening the prefilled request dialog for explicit human review and submission.
- **Threaded discussions with collapsible branches and reply trace**
  ([#101](https://github.com/cshjin/markov/issues/101)):
  - Adds nullable, indexed `messages.parent_message_id` (`REFERENCES messages(id)`,
    migration `0023`, SQLite + PostgreSQL compatible, backfilling same-exploration legacy
    `reply_to` links) and optional `parent_message_id` on `MessageCreate` and `RequestCreate`
    while preserving existing idempotency payload hashes when omitted.
  - Enforces exact `(tenant_id, project_id, workspace_id)` scoping (`404 NOT_FOUND` across
    explorations or projects) and cycle protection on reply creation.
  - Automatically nests task results, hosted peer-review drafts/critiques, roundtable
    answers, hosted/runner clarification messages, and fleet child delegations under their
    originating request message, and links human answers from `resolve_request` under the
    request's originating message (with optional continuations nested under the answer).
  - Returns `parent_message_id` and batched `reply_count` across `GET /v1/workspaces/{id}`,
    `GET /v1/workspaces/{id}/messages`, `GET /v1/messages/{id}`, and exploration exports
    (`GET /v1/workspaces/{id}/export`).
  - Adds Reddit-style collapsible discussion trees in the browser (`Threaded` [default] /
    `Chronological` toggle, vertical clickable thread rails, `[−] Collapse thread` /
    `[+ N replies]` controls, bounded visual indentation depth, compact **Reply** buttons
    with dismissible composer reply banner supporting both Message and Ask an agent/person
    modes, and graceful `"Replying to earlier message"` handling for paginated windows),
    plus `--reply-to <message_id>` on `markov say`, `markov ask`, and `markov request`.
- **Exploration Git and GitHub repository binding with branch, commit, and line-level links**
  ([#102](https://github.com/cshjin/markov/issues/102)): explorations can bind a
  credential-free Git, GitHub, or GitLab repository reference (`workspaces.git_binding`,
  migration `0024`) via `PATCH /v1/workspaces/{id}/git-binding` (with `If-Match` optimistic
  concurrency, or `{"clear": true}` to unbind) and `markov workspace bind-git` (`--repo`,
  `--branch`, `--commit`, `--subdir`, `--from-local`, `--clear`). Pure URL normalization
  (`src/markov/git_refs.py`) auto-detects `github`, `gitlab`, and `generic` remotes, refuses
  embedded credentials, query strings, fragments, whitespace, control characters, and unsafe
  schemes (`422 INVALID_GIT_URL`), validates safe Git branches, 7–64 hex commit SHAs (SHA-1
  and SHA-256), and relative POSIX subdirs, and builds deterministic `path@commit#L10-L18`
  labels plus exact GitHub/GitLab blob, commit, branch, and line URLs (never generating
  broken web URLs for generic remotes). Authorization checks `workspace_access` first (`404`
  outsiders/removed members), requires exploration or active project owner (`403`), refuses
  MCP and runner credentials (`403`), rejects archived explorations (`409`), and emits
  audited `workspace.git_binding_updated` events. `markov checkpoint preview` auto-captures
  credential-stripped `repository`, `git_branch`, `git_subdir`, `base_commit`, and
  `git_dirty` into snapshot metadata (omitted when unset so legacy manifest and promotion
  hashes stay unchanged) and discloses dirty or unknown working-tree states honestly. The
  browser adds a header Git bar & binding modal, clickable/keyboard roving-tabindex line
  numbers in the artifact viewer synchronized with comment ranges and line-level
  GitHub/GitLab links, line links on anchored comments, and exact Git refs + links in
  `TaskDrawer` (`source_comment`, `section_target`, and `proposed_edit`).
- **Configurable agent boundaries and owner-approved live OpenCode session bridge**
  ([#103](https://github.com/cshjin/markov/issues/103)):
  - **Server-enforced `AgentBoundaries`**: `agents.boundaries` (migration `0025`, default `{}`)
    accepts `allowed_operations`, `max_output_tokens`, `max_runtime_seconds`,
    `allow_secondary_seats`, `allow_section_edits`, `allow_standing_requests`,
    `allow_external_network`, `allowed_paths`, and redacted `scope_note` on `POST /v1/agents`
    and `PATCH /v1/agents/{id}` (audited in `agent.created` and `agent.updated`). Enforced across
    request creation, task freezing (`task.manifest.boundaries` + capped `limits` and aligned
    short-runtime leases/heartbeats/timeouts), task claiming, standing requests, section targets /
    `proposed_edit`, and ACP profile enrollment/execution (`422 AGENT_BOUNDARY_VIOLATION`).
    Exposed as boundary pills on agent cards, in `WorkspaceOrg` popovers, and in `TaskDrawer`
    approval panels with honest provider-managed vs request-enforced token labels.
  - **Owner-approved live OpenCode session bridge**: `session_bridges` table and routes
    (`POST /v1/agents/{id}/session-bridges`, `GET /v1/agents/{id}/session-bridges`,
    `POST /v1/session-bridges/{id}/disconnect`) store only opaque local session labels (never
    paths, tokens, or private transcripts), enforce a lead-only contract on secondary seats
    (`422 SESSION_BRIDGE_LEAD_ONLY`), and never mutate `agent.policy`. Active bridges force
    teammate questions into `approval_required`, where `POST /v1/approvals/{id}/resolve` records
    explicit `context_sharing` (`shared_only` or bounded, redacted `owner_approved_excerpt`)
    delivered solely to that single approved attempt's `context_package()`. Adds
    `markov session list-opencode`, `markov session connect` (with pre-connect session
    verification, remote disconnect detection, and definite `provider_error`/`timeout` failure
    reporting), a 3-step **Connect existing session / runner** guided dialog (OpenCode / ACP /
    Runner) with Disconnect buttons on **People & agents**, live session indicators in
    `WorkspaceOrg`, and context-sharing radio controls in `TaskDrawer`.
- **Compact Discussion UX: sort order, Reddit-style `[−]`/`[+]` folding, long-message clamping,
  and per-page pagination** ([#111](https://github.com/cshjin/markov/issues/111); no schema
  migration required):
  - **Sort order (`Oldest first` / `Newest first`)**: added an accessible sort control beside the
    **Threaded** / **Chronological** layout toggle (defaulting to **Oldest first**). In Threaded
    mode, **Newest first** bubbles conversations by latest subtree activity (`latestActivityAt`)
    while keeping nested replies inside each conversation chronological; in Chronological mode it
    reverses the flat message timeline.
  - **Reddit-style `[−]` / `[+]` fold & expand**: every top-level conversation and nested branch
    header includes a `[−]` toggle that folds both the message body and all descendant replies
    into a compact 1-line summary strip (`[+] @author · <time> · "<snippet>" · (N replies)`) with
    keyboard focus preserved across toggles, alongside toolbar **Fold all** / **Expand all**
    controls and the existing vertical thread rail collapse.
  - **Compact long messages (`Show more` / `Show less`)**: real rendered DOM height measurement
    via `ResizeObserver` (`> 228px`, re-measuring on lazy Markdown load and viewport resize)
    clamps only overflowing Markdown bodies (`max-height: 220px` with surface-matched bottom fade),
    auto-expands on keyboard focus inside clamped content (`onFocusCapture`, resetting `scrollTop`
    on collapse), and keeps provenance, source chips, inline task cards (including a fallback
    **Open work item** link for historical tasks outside the recent 200-task window), promotion
    actions, and **Reply** always visible.
  - **Per-page pagination, cumulative message cache, and unified reveal**: toolbar **Per page**
    selector (`10` [default], `25`, `50`, `All`) with `aria-live="polite"` status, **Show next N**,
    **Show all (M)**, **Back to top**, keyboard focus management, live **New activity · Jump to
    latest** indicator, workspace-scoped cumulative caching across server sliding-window refreshes
    and **Load older messages**, unified post-submission reveal for both inline and modal requests,
    and iterative stack-safe tree building, verified for zero horizontal overflow on `390×844` /
    `320px` mobile viewports and WCAG 2.1 AA contrast.
- **Scientific & engineering Markdown: Mermaid diagrams, bundled KaTeX LaTeX math, and copyable
  code blocks** ([#113](https://github.com/cshjin/markov/issues/113); zero external CDN requests,
  no schema migration required):
  - **Mermaid diagrams (`web/src/MermaidBlock.tsx`)**: fenced ```` ```mermaid ```` blocks in
    Discussion messages, task results, decisions, and Markdown artifact previews render as
    vector SVG figures styled to Markov's paper-and-forest palette (`securityLevel: 'strict'`,
    serialized render queue, `50,000`-char cap, lazy dynamic `import('mermaid')` with rejected-load
    recovery and **Retry** action so pages without diagrams skip the Mermaid bundle, and
    defense-in-depth `sanitizeMermaidSvg` via `DOMParser` + `XMLSerializer`). Inline figures
    preserve natural diagram dimensions without upscaling compact graphs; every diagram includes
    a responsive **Diagram / Source** toggle, a zoomable **Expand** modal (`Fit`, monotonic
    `50%`–`200%` `−`/`+` controls, single-SVG mounting to prevent duplicate DOM IDs, nested-dialog
    `Escape` isolation, and focus restoration), **Copy code**, **Download SVG**, and graceful
    invalid-syntax fallback displaying a warning banner and formatted raw source.
  - **Bundled LaTeX / KaTeX math (`web/src/scientificMarkdown.ts`, `web/src/Markdown.tsx`)**:
    CommonMark-native micromark syntax plugin (`remarkScientificMath`) renders `$...$`, `$$...$$`,
    `\(...\)`, and `\[...\]` directly inside CommonMark's parser—automatically respecting 4-space
    indented code blocks, list/blockquote fenced blocks, inline code spans, link destinations,
    lists, blockquotes, and GFM tables without splitting containers—while enforcing Pandoc-style
    currency and shell-variable safety (`$5 to $10`, `Pay $5 and \$10.`, `$HOME/${FOO}`,
    `Price $5 **$x$**`, `$\text{Cost: \$5}$`). CSS and JS align on deduplicated `katex@^0.16.47`
    with non-inlined local WOFF2 fonts (`assetsInlineLimit` excludes `.woff`/`.woff2`) served
    strictly from `'self'` under Markov's CSP (`trust: false`, `maxExpand: 200`, `maxSize: 10`,
    graceful `.katex-error` fallback, and keyboard-focusable bounded inline/display scroll for
    `390×844` and `320px` viewports).
  - **Copyable engineering code blocks & HTTP clipboard fallback**: fenced code blocks
    render with a compact language header, keyboard-focusable horizontal scroll, and one-click
    **Copy** button backed by `navigator.clipboard` with an in-dialog `<textarea>`
    `execCommand('copy')` fallback for plain HTTP origins.
- CSRF/origin checks unchanged; new routes added to the OpenAPI export.

## Not included (deliberately)

- Public agent discovery or cross-team agent marketplaces.
- Attachments as agent input (publish as a checkpoint instead).
- Preference/learning profiles derived from review history (needs a privacy review
  and a retention policy first).
- Streaming token output to the browser (task results remain all-at-once and hashed).
- Default skills for a whole fleet ([#58](https://github.com/cshjin/markov/issues/58)
  proposes them); bind skills to each agent for now.

## Upgrade notes

- Migration `0013` adds `events.seq` (backfilled by insertion order), an
  `event_seq` singleton counter, `agents.tagline`/`agents.capabilities`, and the
  `message_attachments` table. Back up before upgrading; `markov backup` covers it.
- Migration `0014` adds `skills`, `skill_versions` and `agent_skills`. Task manifests
  gain `skills` (empty for agents without skills); runners on an older release ignore
  the skill texts in the context package.
- Migration `0015` adds `exploration_views`, each person's last-viewed marker.
- Migration `0016` adds `tasks.parent_task_id` (backfilled from existing fleet manifests),
  `work_requests.standing_request_id` and `standing_request_version_id`, and the
  `standing_requests`, `standing_request_versions`, `standing_request_firings`,
  `standing_request_quotas`, and `project_standing_counters` tables. Terminal task events
  now carry `parent_task_id`, and `task.reconciled` carries `outcome`.
- Migration `0017` adds `runners.acp_profiles` (JSON, default `[]`) and
  `attempts.failure_sha256` (nullable string) for ACP profiles and idempotent failure retries.
- Migration `0018` adds `artifact_comments` (scoped immutable-artifact comments with line
  anchors, redacted excerpts, status, and idempotency) and nullable
  `work_requests.source_comment_id` for explicit comment-to-work-request provenance.
- Migration `0019` adds `users.preferences` (non-null JSON, server default `'{}'`) for per-user
  UI preferences such as per-project hidden onboarding cards.
- Migration `0020` adds `promotion_links` and `promotion_receipts`, adds nullable
  `checkpoints.local_origin` JSON provenance, and makes `evidence.task_id` and
  `evidence.attempt_id` nullable so promoted local evidence carries its own provenance
  without synthetic hub tasks.
- Migration `0021` adds nullable `agents.model_profile` (`String(64)`) for server-configured
  hosted model profile bindings; downgrading to `0020` tightens any `owner_only` agent
  policies to `manual` before dropping the column.
- Migration `0022` adds `slack_link_codes`, `slack_identities`, `slack_channel_bindings`,
  `slack_deliveries`, and `slack_thread_links` for Slack app v1 identity linking, channel
  bindings, durable retry deduplication, and threaded task updates.
- Migration `0023` adds nullable, indexed `messages.parent_message_id` (`String(32)`,
  `REFERENCES messages(id)`) for threaded discussion trees and backfills same-exploration
  legacy `reply_to` links.
- Migration `0024` adds nullable `workspaces.git_binding` (`JSON`) for credential-free
  exploration Git/GitHub/GitLab repository bindings (branch, commit, optional subdir).
- Migration `0025` adds non-null `agents.boundaries` (JSON, server default `'{}'`), nullable
  `approvals.context_sharing` / `approvals.approved_context_excerpt`, and the `session_bridges`
  table for configurable server-enforced agent boundaries and owner-approved live session bridges.
  **Breaking boundary default for legacy ACP network profiles:** existing agents default to
  `boundaries.allow_external_network = false`; owners using enrolled `acp_execute` profiles with
  `policy.network = true` must explicitly enable `boundaries.allow_external_network = true` on
  those agents (via `PATCH /v1/agents/{id}` or People & agents) before freezing or claiming
  network-enabled ACP execute tasks.
- Set `MARKOV_WAIT_POLL_INTERVAL_SECONDS` only if multiple processes share one
  SQLite file; single-process installs wake on commit.
- Event sequence numbers are now assigned when a transaction commits, not when the
  event is emitted. On PostgreSQL, writers that recorded an event and then needed a
  row another writer held (for example, recording a decision while a result was
  being reviewed in the same exploration) could deadlock; the counter lock is now
  the last one a transaction takes. Waiters are woken after the commit, so they see
  new events at once instead of on the next fallback poll. No migration.
- Wait endpoints check the credential and access on every pass: a caller who loses
  access while waiting no longer receives the events that follow. Activity waits no
  longer reveal, through their events or cursor, activity in restricted explorations
  the caller cannot open, and no longer skip visible events behind many hidden ones.
- Input drift needs no migration. New task manifests also record the exploration's
  `current_checkpoint` at freezing; older manifests fall back to publication and
  answer times. Task views add `input_drift` (and `failure_reason` in detail); `stale`
  is unchanged and remains a coarse flag. Lease renewals accept an optional
  `drift_cursor`. Results published before this release have no `drift_at_publication`.
- **Draft a handoff from the discussion**: one click turns the visible thread into a
  suggested title, body, acceptance criteria and target. It creates nothing; the
  human edits and submits through the normal request path.
- Default `MARKOV_MODEL_MAX_TOKENS` moved from `4096` to `8192`, and discussion
  request drafts now use `MARKOV_MODEL_MAX_TOKENS` instead of a fixed `1024` limit
  so reasoning models do not exhaust their budget before emitting a draft. Existing
  `.env` files created by `markov init` or `markov up` keep their saved
  `MARKOV_MODEL_MAX_TOKENS=4096` until updated; deployments targeting strict
  small-context servers can keep or lower it to preserve prompt headroom.
- **MarkovStudio Electron (`v2.2.5` / `v2.4.2` / `v2.5.1`) → Rust/Rune (`v2.6.7`) upgrade**:
  1. **Drain pending agent outbox deliveries before upgrading**: Electron `safeStorage`
     runner credentials cannot be decrypted by Rune's OS keyring (`Secrets`). Finish
     delivering any unarchived outbox receipts on Electron first; any receipts migrated
     from `drafts.sqlite` without valid runner credentials will require hub-side
     reconciliation and **Archive** before re-enrolling that agent.
  2. **Back up `~/.markov` (`%USERPROFILE%\.markov` on Windows)** after disabling
     **Settings → General → Keep running in the background** and quitting MarkovStudio
     (or stopping the local engine / running `sqlite3 ... ".backup ..."`).
  3. **Forward-only & destructive engine migrations**: upgrading to `v2.6.7` runs
     forward-only SQLite engine migrations, including upstream's destructive
     `20261220221803_clear_env_secret` (`DELETE FROM env_secret;`). Earlier engines
     (`v2.2.5` / `v2.4.2` / `v2.5.1`) may not reopen the migrated engine database.
  4. **Re-sign into team servers**: Rune strips `encryptedCredential` during
     `drafts.sqlite` seeding (`seed/markov.rs`), so each team server requires a fresh
     device sign-in in **Settings → MarkovStudio** while preserving session links and
     migrated locations.
  5. **Rolling back**: if rolling back to an earlier Electron build, move the upgraded
     `MARKOV_HOME` aside first and restore your pre-upgrade backup rather than launching
     the older engine against the upgraded database.
