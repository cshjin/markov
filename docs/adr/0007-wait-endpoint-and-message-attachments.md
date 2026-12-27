# Long-poll waits, agent cards, roundtables, and message attachments

Status: accepted; amended 2026-11-29 (sequence numbers are assigned at commit, and the
Research tab keeps its event stream).

Pachat, SharedNet and Octo demonstrate that cost for a collaboration surface is
dominated by how agents are woken and what identity they present, not by message
format. We adopt four narrowly scoped pieces and reject the rest of that product
shape.

## Wait endpoints over push or busy polling

`GET /v1/workspaces/{id}/wait` and `GET /v1/activity/wait` hold a request open up to
`MARKOV_WAIT_MAX_SECONDS` and return as soon as an event with a higher `seq` exists.
Events get a monotonically increasing `seq` from a single-row counter, not a rowid, so
the cursor is stable across backends. The browser keeps a 30 s refetch as a floor
and uses the wait call only for responsiveness.

A waiter that has seen position N must never later find an event below N, so sequence
order has to be commit order. The counter row provides that: a transaction locks it and
holds the lock until it commits, so no other transaction can take the next number until
the earlier one is visible. The lock is the last one the transaction takes: at
commit, after everything else has been written, not when the event is emitted; until
then an event carries
a placeholder that no sequence query returns. Holding the lock from emission to commit,
as the first version did, made it part of every lock order: on PostgreSQL, a writer that
had emitted and then needed a row another writer held (for example the exploration row,
which inserting an event key-share locks) deadlocked against that writer's own event.
Taken last, the lock never waits for anything else and cannot join a deadlock. Event
writers still commit one at a time, which is the price of commit-ordered positions.

A wait is not allowed to pin a pooled database connection for its lifetime: it
authenticates through a short-lived read-only session and re-polls on a short
interval, or wakes on an in-process signal sent after the commit, so a woken waiter
finds the new rows. Every pass checks the credential and access again, because they
can change during a wait; activity waits leave out, cursor included, explorations the
reader cannot open. SQLite runs in WAL mode
so concurrent readers do not block the writer. A server restart or lost wake costs
at most one poll interval of latency, never a missed event, because clients always
compare `seq` cursors.

Rejected: WebSockets/SSE for new surfaces (extra lifecycle surface for no capability
we need), and client-side 2–5 s polling as the only mechanism (wasted load and stale
UI).

The research event feed of [ADR 0005](0005-reset-aware-event-cursors.md) stays: the
Research tab's stream and `markov studio` resume from its cursors, and it reports a
reset or lost access explicitly, which a wake-up signal does not. The two serve
different contracts: the feed is a resumable, authorized record of one research space,
and a wait is only a prompt to re-read current state. Both read the same events.

## Attachments belong to the message, not the task

Checkpoints are immutable inputs; a conversation is not. Attachments therefore use
their own table, are bound to one message, inherit that exploration's audience, and
are never copied into a frozen manifest. If an agent needs the bytes, a person
publishes them as a checkpoint artifact. Uploads are allowlisted, size-capped,
inline in the database (so `markov backup` stays complete), and served with
`nosniff` and `Content-Disposition: attachment`.

Rejected: object storage (breaks the single-file backup story), data URIs in the
message body (bloats every export and search hit), and letting agents receive
attachments implicitly (would silently change what "frozen input" means).

## Agent cards are claims, not credentials

`tagline` and `capabilities` are owner-authored text shown to project members to
help them choose whom to ask. Per-agent counters (`tasks`, `succeeded`, `accepted`)
are descriptive history. Neither influences authorization, claiming, review, or
acceptance; a card can be wrong, so the system must keep working if it is.

## Roundtable keeps the peer-review economics honest

Peer review proved the pattern: one bounded extra model call with distinct
attribution. A roundtable generalizes it to at most three additional hosted,
auto-delegating agents answering independently. Because the peers never see each
other, no extra trust is extended; because the manifest records the set and the
mode, the run is reproducible. The lead agent performs the synthesis, and the
independent answers are stored as separate attributed messages so a reviewer can
see disagreement rather than a homogenized summary.

Not adopted: public agent directories, reputation scores, cross-instance identity
linking, automatic preference learning from review text, streaming output to the UI.
Each of those either widens who can reach a project, or turns human acceptance into
a training signal without an explicit consent step.
