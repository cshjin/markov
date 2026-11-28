# Long-poll waits, agent cards, roundtables, and message attachments

Status: accepted.

Pachat, SharedNet and Octo demonstrate that cost for a collaboration surface is
dominated by how agents are woken and what identity they present, not by message
format. We adopt four narrowly scoped pieces and reject the rest of that product
shape.

## Wait endpoints over push or busy polling

`GET /v1/workspaces/{id}/wait` and `GET /v1/activity/wait` hold a request open up to
`MARKOV_WAIT_MAX_SECONDS` and return as soon as an event with a higher `seq` exists.
Events get a monotonically increasing `seq` (a single-row counter, not a rowid, so
the cursor is stable across backends). The browser keeps a 30 s refetch as a floor
and uses the wait call only for responsiveness.

A wait is not allowed to pin a pooled database connection for its lifetime: it
authenticates through a short-lived read-only session and re-polls on a short
interval, or wakes on an in-process signal after a commit. SQLite runs in WAL mode
so concurrent readers do not block the writer. A server restart or lost wake costs
at most one poll interval of latency, never a missed event, because clients always
compare `seq` cursors.

Rejected: WebSockets/SSE (extra lifecycle surface for no capability we need), and
client-side 2–5 s polling as the only mechanism (wasted load and stale UI).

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
