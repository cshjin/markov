# Security boundaries

Markov authorizes every resource read and mutation at the server. Project membership
and the exploration audience are checked independently. Mentions, source references,
and a runner's capability declaration never grant access by themselves.

- Browser credentials are HttpOnly, same-site, revocable opaque sessions.
- CLI/MCP tokens are independently revocable; runner tokens are scoped to one runner.
- Passwords use Argon2. Token values are stored only as SHA-256 digests on the server.
- Approvals bind an immutable action manifest. Old lease epochs cannot publish results.
- Hosted agents receive shared context and have no local tool-execution interface.
- Recipe runners invoke only enrolled argument arrays, with `shell=False`, a minimal
  environment, finite runtime/output limits, and explicit owner approval.
- Owner-managed execution is **not an OS sandbox**; its evidence is labeled self-reported.
- Shared Markdown cannot execute raw HTML or load arbitrary remote images.
- Upload limits apply to chunked requests as well as Content-Length requests.
- Scientific publications/action manifests have content-integrity checks; scientific
  validity and human acceptance remain separate from those hashes.
- Research pairings enforce current scope/expiry. Facility submissions use durable
  intent and reconciliation; scheduler completion is distinct from output validation.
- Figures use closed declarative definitions and escaped server-generated SVG.
  Event streams recheck authority and close database sessions before yielding.

The self-hosting operator is trusted with the database and configured model endpoint.
Authentication does not isolate an operator from their own data files. See
[architecture](docs/architecture.md) and [operations](docs/operations.md) for the
deployment profile and explicit limits.

The [research threat model](docs/security/threat-model.md) and
[runtime matrix](docs/adapters/runtime-capabilities.md) document owner-managed
execution and production acceptance gates.

Report a suspected vulnerability privately to the repository owner. Include a
minimal reproduction, affected commit, and relevant request IDs; avoid publishing
credentials or private project contents.
- Message attachments are inline bytes in the database, not public URLs: access requires
  the exploration's authorization, is scoped to the bound message, and is served with
  `X-Content-Type-Options: nosniff` and `Content-Disposition: attachment`.
- Attachments are accepted only for an explicit allowlist of image/document media
  types, are capped per file and per message, and SVG/HTML/scripts are refused.
- Attachments are stored for the humans in the conversation. They are not injected into
  a model's frozen task context unless separately published as a checkpoint artifact.
