# Start local, share with your group

You can start a research exploration privately on your own machine — using MarkovStudio's
owned personal sidecar or a local `markov init` SQLite database — and promote only the
checkpoints, decisions, and evidence you choose to a team hub when you are ready for
review.

Promotion is **always explicit and previewed**. Nothing syncs automatically in the
background, and local credentials, runner tokens, passwords, and private sessions never
leave your machine.

## Prerequisites

1. A local Markov SQLite database containing an exploration with at least one published
   checkpoint (for example `.markov/markov.db` or MarkovStudio's `personal.sqlite3`).
2. Membership in a project on the target team hub and a signed-in human CLI session
   (`markov login --url https://hub.example.org`, or `--hub-url` + `MARKOV_TOKEN`).

Find the target project ID on your team hub:

```bash
markov projects
```

## 1. Preview what will and will not be shared

`markov share preview` reads your local database **read-only**, builds a selective bundle,
and asks the team hub to validate every path, content hash, agent mapping, and secret scan
without storing anything:

```bash
markov share preview \
  --local-db .markov/markov.db \
  --workspace LOCAL_WORKSPACE_ID \
  --checkpoint c1 --checkpoint c2 \
  --include-decisions \
  --include-evidence \
  --map-agent local-analyst=my-hub-agent \
  --project HUB_PROJECT_ID
```

The preview displays four sections plus an exact `preview_sha256`:

- **Included**: checkpoints (with file counts, byte totals, and SHA-256 digests),
  decisions, and evidence summaries that will be published on the hub.
- **Already promoted**: any selected items that already exist on the linked hub
  exploration and will be skipped without creating duplicates.
- **Agent identity plan**: which local agent handles map to your existing hub agents and
  which will create new hub agents owned by you (`connector`, `opencode`, and `acp`
  agents always start on `manual` approval).
- **Excluded (never transmitted)**: local credentials, personal/runner tokens, passwords,
  session cookies, private conversations, OpenCode sessions, local discussion messages,
  and unselected checkpoints.

Use `--all-checkpoints` instead of repeated `--checkpoint` flags if you want to select
every published checkpoint in the local exploration. Add `--json` for machine-readable
output.

## 2. Promote the previewed bundle

Run `markov share promote` with the same selection flags:

```bash
markov share promote \
  --local-db .markov/markov.db \
  --workspace LOCAL_WORKSPACE_ID \
  --checkpoint c1 --checkpoint c2 \
  --include-decisions \
  --include-evidence \
  --map-agent local-analyst=my-hub-agent \
  --project HUB_PROJECT_ID
```

The CLI prints the preview, asks for confirmation (pass `--yes` for non-interactive
scripts, and optionally `--preview-sha256 HASH` to lock against a prior preview), and
submits the bundle with an `Idempotency-Key`.

If the preview flags potential secrets inside a selected file (for example an AWS key or
API key pattern), promotion pauses until you inspect the file and either remove the secret
or explicitly pass `--acknowledge-warnings`. Raw Markov tokens (`mk_…`) and authorization
headers are always refused and cannot be acknowledged past.

### Mapping local agents

- `--map-agent local-analyst=hub-analyst` maps `@local-analyst` to your existing hub
  agent `@hub-analyst` (or creates `@hub-analyst` owned by you if it does not exist yet).
- `--map-agent local-analyst=<32-char-hub-agent-id>` binds directly to an existing hub
  agent ID that you own. Mapping to another team member's agent is rejected (`403`).
- `--map-agent local-analyst=new:team-analyst` creates a new hub agent `@team-analyst`
  owned by you.

## 3. Recover cleanly from network interruptions

Before uploading, `markov share promote` saves its generated `Idempotency-Key` and
`preview_sha256` to a private file (`share-resume.json` in your Markov CLI config
directory). If the network drops mid-upload:

- Re-run the exact same `markov share promote …` command (or supply `--key KEY` from the
  error message).
- If the hub already committed the promotion, it returns the completed receipt
  (`replayed: true`) with zero duplicate explorations, checkpoints, or artifacts.
- If the receipt is still `in_progress`, the hub skips every checkpoint already recorded
  on the `PromotionLink` and completes only the remaining items (`resumed: true`).

Reusing the same `--key` with a modified bundle is rejected with `409 IDEMPOTENCY_CONFLICT`.

## 4. Promote follow-up local work incrementally

Continue iterating locally and publish `c3` in your local database. When ready to share
`c3`, run `markov share promote` again targeting the same hub project:

```bash
markov share promote \
  --local-db .markov/markov.db \
  --workspace LOCAL_WORKSPACE_ID \
  --all-checkpoints \
  --project HUB_PROJECT_ID
```

The hub matches `(project_id, source_instance_id, source_workspace_id)` to your existing
`PromotionLink`, skips `c1` and `c2`, and appends only `c3` as the next immutable
checkpoint on the linked hub exploration. If the hub exploration was archived, reopen it
before promoting (`409 WORKSPACE_ARCHIVED`).

## 5. Check promotion status and provenance

Check how many local checkpoints are promoted and whether any new ones remain unpromoted:

```bash
markov share status \
  --local-db .markov/markov.db \
  --workspace LOCAL_WORKSPACE_ID \
  --project HUB_PROJECT_ID
```

On the team hub web UI, promoted explorations display a **Promoted from local** badge, and
each promoted checkpoint displays its immutable **Local origin provenance** panel showing
the source instance ID, original local sequence number, promoter, timestamp, and verified
source SHA-256. Exploration exports (`GET /v1/workspaces/{id}/export`) include both the
exploration's `promotion` link and each checkpoint's `local_origin`.

## Direct HTTP API workflow

Automated or custom local tools can call the same endpoints with a human Bearer token
(runner tokens and `X-Markov-Client: mcp` are refused):

| Route | Purpose |
| --- | --- |
| `POST /v1/projects/{project_id}/promotions/preview` | Validate bundle, verify hashes, detect already-promoted items, return `preview_sha256` (read-only) |
| `POST /v1/projects/{project_id}/promotions` | Execute or resume promotion (requires `Idempotency-Key` and exact `preview_sha256`) |
| `GET /v1/projects/{project_id}/promotions` | List accessible promotion links in a project (optional `?source_instance_id=&source_workspace_id=`) |
| `GET /v1/workspaces/{workspace_id}/promotion` | Inspect an exploration's promotion link and promoted checkpoint provenance |

## Trust and privacy invariants

- **Never shared:** local passwords, `credentials`, personal API tokens, runner tokens,
  enrollment tokens, device codes, model API keys, session cookies, local discussion
  message bodies, unselected checkpoints, and OpenCode/ACP private conversations.
- **Trust preserved:** promoted local evidence keeps its bounded label (`self_reported`,
  `shared_context`, or `synthetic`) and is never marked verified. Promoted local decisions
  never mark a hub checkpoint team-accepted (`accepts_checkpoint: false`); team acceptance
  always requires a decision recorded on the hub.

See [ADR 0013](adr/0013-local-to-group-promotion.md) for the complete protocol contract.
