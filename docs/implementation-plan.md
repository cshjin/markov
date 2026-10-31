# Markov implementation plan

## Product slice

1. A person signs in and creates a project exploration.
2. A selected text snapshot is previewed, hashed, and explicitly published.
3. A colleague reads it and addresses a person or agent directly.
4. An explicit question creates a version-bound task; a mention only notifies.
5. A hosted agent uses the configured real model, or an enrolled connector claims
   a delegated task. Local recipes require exact, owner-issued approval.
6. Results return to the exploration with sources, limits, evidence, and an event trail.
7. A person can review the result, publish a follow-up checkpoint, or record a decision.

## Delivery order

- Foundation: domain vocabulary, migration, authentication, project/workspace ACL.
- Shared work: publication drafts, immutable artifacts, messages, inbox, decisions.
- Delegation: requests, policies, approvals, frozen context, claims, lease fencing,
  cancellation, reconciliation, real model adapter, deterministic mock.
- Product: responsive web workspace, search, filtering, keyboard-friendly forms,
  readable evidence and history, onboarding, seeded demo.
- Connectors: token-based CLI, preview/publish, outbound runner, named recipes,
  stdio MCP tools for compatible clients.
- Verification: API integration/security/concurrency tests, browser E2E, real model
  execution, backup/restore exercise, CI, operations documentation, private GitHub repository.

## Initial defaults

- Self-hosted on loopback; browser access through an SSH tunnel when remote.
- Model: `muse-spark-bf16` through `http://localhost:11445/v1`.
- Team and project membership gate every exploration; restricted explorations
  additionally enumerate participating people. Mentions never change access.
- Shared-only analysis may be automatically accepted by an agent's owner policy.
- Local execution uses a named, enrolled recipe and explicit approval.
- GitHub is a project reference. Repository publishing for Markov itself is
  separately authorized by the project owner in the implementation request.
- Original design inputs remain intact at the repository root.

## First acceptance checks

- Two users can collaborate without copying messages between private sessions.
- A third user cannot enumerate or read their private project, artifacts, or inbox.
- A stale checkpoint publish or approval fails deterministically.
- Concurrent claims produce one current attempt; expired/revoked attempts cannot submit.
- Model errors become visible task failures, never mock successes.
- Real hosted analysis is visibly different from fixture data and local execution evidence.
