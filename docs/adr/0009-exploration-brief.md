# Exploration brief: deterministic first, a cited summary on request

Status: accepted.

Someone joining an exploration midway, or coming back from another time zone, has to
read checkpoints, decisions, requests, tasks and messages to learn what is settled, what
is open and who owes what. Exports contain everything but are not a briefing. Bloome and
Multica answer this with agent-written catch-ups, and Bloome's own protocol warns that
natural-language summaries drift: reliable state comes from public outputs, explicit
progress, versions and events.

## Decision

`GET /v1/workspaces/{id}/brief` computes a brief from current records each time it is
read: the goal, the current and accepted checkpoints and how their files differ, the
decisions in effect and superseded, open requests grouped by whom they wait on with a
readiness reason, results awaiting review with who can review them, tasks with material
input drift, and recent activity. It is the source of truth for catching up, and it is
never stored. Everything in it comes from one exploration the caller can read now, so a
narrowed audience or a removed member loses the brief immediately, like every other read.

**Since you last looked** uses a marker per person and exploration: the event position up
to which that person has caught up, recorded with `POST /v1/workspaces/{id}/viewed` when
they open the brief (the browser does this; the CLI does it with `--mark-seen`). The
marker only moves forward and never past the latest event. A marker beyond the latest
event means the sequence restarted, as after a database restore, and the brief then
shows everything rather than nothing. The caller's own actions are left out of "since",
since they are not news to them. The marker is personal reading state: it is not an
event, and nobody else can read it.

`POST /v1/workspaces/{id}/brief/summary` is the optional model summary, following
[ADR 0008](0008-discussion-to-request-draft.md): one explicit click, built only from
the caller's brief and the discussion they can read, and nothing is stored or emitted.
The model must cite records as `[checkpoint:ID]`, `[decision:ID]`, `[request:ID]`,
`[task:ID]` or `[message:ID]`. After the model answers, the server checks access again
and checks every citation against this exploration. It keeps the ones that name a record
here and replaces every other one with `[citation removed]`, reporting the same reason
for all of them, so a summary never confirms that an ID exists somewhere else. The
response is labelled "Model summary — not evidence". Without a working model it returns
`503 SUMMARY_UNAVAILABLE`; there is no heuristic fallback that could invent a summary.

## Why the deterministic brief comes first

A summary that drifts from the records would mislead exactly the reader who cannot check
it yet. The brief can be recomputed and compared, and every item links to its record. The
model only rephrases a brief the reader can see beside it, and its citations make each
sentence checkable.

## Why not store briefs or summaries

A stored brief goes stale the moment anything changes and would need its own retention,
audience and supersession rules. A stored summary would turn model prose into a record
that looks like shared knowledge. Recomputing is cheap at the sizes the brief is bounded
to, and a summary costs a model call only when someone asks for one.

## Why the marker is an event position

Event sequence numbers are already commit-ordered, so "after position N" is unambiguous
and the brief's `cursor` can be read in the same snapshot as its records. The cursor is
the exploration's own latest event, so other teams' activity never moves it, and
marking reads it only while holding the reader's marker row, so concurrent marks cannot
move a marker backwards. Timestamps would mix clocks and could skip records committed
out of order.

See also [the API contracts](../api.md#exploration-brief) and
[issue #62](https://github.com/cshjin/markov/issues/62).
