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
  or open); a missing answer fails the task instead of being dropped. The ledger is
  stored with the result and shown beside the acceptance conditions with open or
  rejected blockers called out. People can record disagreement as an append-only event,
  follow-ups freeze the unresolved objections, and the exploration brief lists them.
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
- Migration `0016` adds `runners.acp_profiles` (JSON, default `[]`) and
  `attempts.failure_sha256` (nullable string) for ACP profiles and idempotent failure retries.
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
