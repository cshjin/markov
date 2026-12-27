# Local-to-group promotion with provenance and resumable sync

Status: accepted. Implemented in [#83](https://github.com/cshjin/markov/issues/83) (part of [#55](https://github.com/cshjin/markov/issues/55)).
The domain terms are **local-to-group promotion**, **promotion preview**, **promotion link**,
**promotion receipt**, and **local origin** (_Avoid_: auto-sync, mirror, replication, push-all).

Researchers often start privately on their own computer — in MarkovStudio's owned personal
sidecar or a local `markov init` SQLite database — before deciding that a line of inquiry
is worth sharing with a team hub. Naive database replication or automatic cloud syncing
would violate Markov's core boundaries: it would sweep up unselected experiments, private
conversations, and local credentials, blur personal notes with team acceptance, and collide
local agent identities across people.

Promotion must therefore be an explicit, previewed, selective, idempotent publication from
one local instance into one authorized project on a team hub.

## Decision

### Explicit two-phase promotion contract

Promotion follows the same preview-then-publish invariant as checkpoints:

1. **Preview (`POST /v1/projects/{project_id}/promotions/preview`).** Runs inside a
   read-only transaction and writes nothing. The caller supplies a structured bundle
   naming `source_instance_id`, `source_workspace_id`, target exploration metadata,
   explicitly selected checkpoints (with exact file contents and `source_sha256`),
   optional selected decisions and evidence summaries, `agent_mappings`, and an
   `excluded_summary` confirming private sessions and credentials were left out. The
   server validates every boundary, checks any existing `PromotionLink` for already
   promoted items, and returns an exact `preview_sha256` alongside `included`,
   `already_promoted`, `excluded`, `agent_plan`, and `warnings`.
2. **Execute / Resume (`POST /v1/projects/{project_id}/promotions`).** Requires an
   `Idempotency-Key` (8–100 characters) and the exact `preview_sha256` from preview
   (`409 PREVIEW_MISMATCH` if any bundle field changed after preview). If secret scan
   warnings are present, execution requires `acknowledge_warnings: true`
   (`422 REVIEW_WARNINGS` otherwise).

### Authorization boundaries

All authorization lives in `policy.py` and runs on the server:

- Every promotion route (preview, execute, project listing, and exploration provenance
  read) requires an authenticated **human** credential and active `project_access`
  (`404` for outsiders and removed members).
- Runner credentials are rejected (`403`) by human authentication.
- MCP clients (`X-Markov-Client: mcp`) are explicitly refused (`403`) on promotion routes.
- Incremental promotion into an existing linked hub exploration requires current
  `workspace_access` (`404` if the promoter lost access to a restricted exploration) and
  refuses archived explorations (`409 WORKSPACE_ARCHIVED`).
- `GET /v1/projects/{project_id}/promotions` filters results by `can_see_workspace` so
  restricted explorations never leak to project members outside their audience.

### Identity mapping

- **Human identity.** Local people (such as `local-owner` in the personal sidecar) never
  transfer as hub accounts. The hub derives the promoter exclusively from the authenticated
  human credential (`user.id`), attributing the hub exploration (when created), promoted
  checkpoints, promoted decisions, and promotion events to that authenticated member.
- **Agent identities.** Local agent handles listed in `agent_mappings` either:
  - map to an existing hub agent in the target project **owned by `user.id`** (verified via
    `agent_access(..., owner=True)`, returning `403` when owned by another member or `404`
    outside the project), or
  - create a new hub agent owned by `user.id` after reserving the handle with
    `project_handle_available`. Newly created `connector`, `opencode`, and `acp` agents
    always start with `policy="manual"` so promoted identities never acquire silent
    execution authority. Local private `instructions`, runner profiles, and runner
    credentials are never promoted.

### Immutable `local_origin` provenance schema

Every promoted hub `Checkpoint` stores an immutable `local_origin` JSON object alongside
its manifest:

```json
{
  "schema_version": "1.0",
  "source_instance_id": "personal:<tenant_id>",
  "source_workspace_id": "<local_workspace_id>",
  "source_checkpoint_id": "<local_checkpoint_id>",
  "source_sequence": 1,
  "source_sha256": "<64-hex-sha256>",
  "promoted_by": "<hub_user_id>",
  "promoted_at": 1735000000.0
}
```

- An ORM `before_update` guard on `Checkpoint` prevents mutating any published checkpoint
  or its `local_origin`.
- Every promoted file and checkpoint is re-validated through `prepare_snapshot` (safe
  relative paths, UTF-8 text only, no NUL bytes or Git LFS pointers, per-file and total
  size limits) and checked against its declared `source_sha256` (`422 HASH_MISMATCH` on
  tamper).
- Promoted `Decision` rows carry a provenance footer in their rationale naming the source
  instance, exploration, checkpoint, and decision ID.
- Promoted `Evidence` rows store `task_id=null` and `attempt_id=null` (no fabricated hub
  tasks or attempts) and carry `local_origin` inside their hashed `details` JSON.
- Exploration views (`GET /v1/workspaces/{id}`) and full exports
  (`GET /v1/workspaces/{id}/export`) include the exploration's `promotion` link and every
  checkpoint's `local_origin`.

### Trust preservation

Promotion moves selected records across a visibility boundary; it never upgrades trust:

- Promoted `Evidence` accepts only Markov's bounded trust labels (`self_reported`,
  `shared_context`, or `synthetic`) and verifies `canonical_hash(details) == source_sha256`.
  Failure diagnostics (`failure_diagnostic`) cannot be promoted as shared evidence.
- Promoted `Decision` rows always set `accepts_checkpoint=false` on the hub, even when the
  author had accepted that checkpoint locally. Team acceptance requires an explicit
  decision on the hub exploration, which starts in `status="exploring"` with
  `accepted_checkpoint_id=null`.

### Credential and private-session exclusion guarantee

- `markov share` opens the local SQLite database strictly read-only (`mode=ro`) and reads
  only an explicit allowlist of shared exploration tables (`workspaces`, `checkpoints`,
  `artifact_versions`, selected `decisions`, selected `evidence` + task title/summary, and
  public agent card fields). It never queries `credentials`, `users`, `runners`,
  `enrollments`, `device_codes`, `invitations`, `checkpoint_drafts`, `message_attachments`,
  or `messages.body`, nor any OpenCode or ACP private conversation store.
- On the hub, strict Pydantic schemas (`extra="forbid"`), recursive forbidden-key checks
  (rejecting credential, token, password, cookie, runner, and private-session keys),
  hard rejection of raw Markov tokens (`mk_...`) and authorization headers anywhere in the
  payload, and `prepare_snapshot` / `redact_secrets` scans enforce the boundary even for
  direct API clients.
- `excluded_summary.private_sessions_excluded` and `excluded_summary.credentials_excluded`
  must both be `true`.

### Idempotent, resumable receipts and incremental promotion

Two tables track promotion state:

- **`promotion_links`** (unique on `(project_id, source_instance_id, source_workspace_id)`):
  links one local exploration to one hub exploration in a project and maintains
  `agent_map`, `promoted_checkpoint_map`, `promoted_decision_map`, and
  `promoted_evidence_map`.
- **`promotion_receipts`** (unique on `(promoter_id, idempotency_key)`): records
  `project_id`, `link_id`, `workspace_id`, `payload_sha256`, `status`
  (`in_progress` | `completed`), and the resulting `summary`.

Lock order is fixed: `project` → `promotion_receipt` → `promotion_link` → `workspace` →
`event_seq` at commit.

- **Exact retry after network drop.** Replaying `(promoter_id, idempotency_key)` with the
  same `payload_sha256` against a `completed` receipt returns the stored receipt and
  current authorized exploration with `replayed: true` and zero new rows.
- **Resuming an `in_progress` receipt.** Replaying the same key and payload against an
  `in_progress` receipt skips every source ID already recorded in `PromotionLink`'s maps,
  promotes only the remaining items, and marks the receipt `completed` (`resumed: true`).
- **Key conflict.** Reusing an `Idempotency-Key` with a different payload or target
  project returns `409 IDEMPOTENCY_CONFLICT`.
- **Incremental promotion.** Publishing further checkpoints locally and promoting again to
  the same project (with a fresh key) automatically reuses the existing `PromotionLink`,
  skips already-promoted checkpoints, and appends only the newly selected checkpoints onto
  the linked hub exploration.
- **Client resume state.** `markov share promote` saves its generated `Idempotency-Key` and
  `preview_sha256` to a private `0600` file (`share-resume.json` in `config_dir()`) before
  uploading and clears it on confirmed success, so re-running after a disconnect resumes
  with zero duplicates.

## Consequences

- Teams can encourage solo local exploration without sacrificing auditability, secret
  hygiene, or human-acceptance semantics when work graduates to a shared project.
- `evidence.task_id` and `evidence.attempt_id` become nullable in migration `0018` so
  promoted evidence stands on its own provenance without synthetic hub tasks.
- Cross-hub bidirectional sync and automatic background mirroring remain deliberately out
  of scope; every transfer stays an explicit human publication.

## See also

- [Start local, share with your group](../local-to-group.md)
- [ADR 0002](0002-explicit-execution-boundaries.md): execution boundaries and trust labels
- [ADR 0006](0006-opencode-native-workbench.md): owned personal sidecar isolation
