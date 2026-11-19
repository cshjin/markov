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
- CSRF/origin checks unchanged; new routes added to the OpenAPI export.

## Not included (deliberately)

- Public agent discovery or cross-team agent marketplaces.
- Attachments as agent input (publish as a checkpoint instead).
- Preference/learning profiles derived from review history (needs a privacy review
  and a retention policy first).
- Streaming token output to the browser (task results remain all-at-once and hashed).

## Upgrade notes

- Migration `0004` adds `events.seq` (backfilled by insertion order), an
  `event_seq` singleton counter, `agents.tagline`/`agents.capabilities`, and the
  `message_attachments` table. Back up before upgrading; `markov backup` covers it.
- Set `MARKOV_WAIT_POLL_INTERVAL_SECONDS` only if multiple processes share one
  SQLite file; single-process installs wake on commit.
- **Draft a handoff from the discussion**: one click turns the visible thread into a
  suggested title, body, acceptance criteria and target. It creates nothing; the
  human edits and submits through the normal request path.
