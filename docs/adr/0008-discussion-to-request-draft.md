# Turning a discussion into a work request on demand

Status: accepted.

Octo's Matter service and SharedNet's goal mode both move from free text to a
bounded work item with the model's help. Markov already requires a frozen
checkpoint and explicit acceptance criteria before any agent runs, so the
useful part to copy is the *drafting* step, not automatic task creation.

## Decision

`POST /v1/workspaces/{id}/request-draft` reads the visible discussion for one
checkpoint and returns a suggested request: title, body, acceptance criteria,
suggested target kind and a short rationale. It creates no request, no task,
no ledger entry, and it never mutates state. The caller edits the suggestion
and submits it through the existing request endpoint, which is where
idempotency, authorization and manifest freezing already live.

The model receives only messages visible to the requesting user, the checkpoint
summary, and artifact paths — the same envelope an agent analysis uses — and the
response is validated and length-bounded before it is returned. If the model
endpoint is unavailable, the endpoint returns 503 with the same message an
agent task failure would produce; there is no silent heuristic fallback that
could invent tasks. Suggestions cite the message ids they were drawn from.

## Why not automatic extraction

Creating a task from a sentence in passing would let "sounds plausible" outrank
the human's decision about what is work. The draft is a suggestion in a dialog;
every actual handoff still passes through `POST .../requests` with its own
idempotency key, acceptance criteria and approvals. The button in the UI opens
the same compose dialog prefilled, never a silent submit.

## Why not a background extractor

A continuously running extractor would read everything and produce candidates
nobody asked for, and it would either store them (new lifecycle, retention and
authorization questions) or recompute them on every page load. A single
explicit click has neither problem, works identically with a self-hosted or
mock model, and keeps the cost visible to the person who triggered it.

See also [ADR 0007](0007-wait-endpoint-and-message-attachments.md), [the API contracts](../api.md#drafting-a-handoff-from-a-discussion) and [the comparison with Pachat, SharedNet and Octo](../comparison.md).
