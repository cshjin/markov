# Extend OpenCode V2 through a pinned native composition

The maintainer selected a direct OpenCode V2 extension, with its local and remote
execution experience preserved. MarkovStudio therefore ships a small downstream
desktop overlay and native GUI contributions on an exact upstream revision; it
reuses the existing Markov research service for account-scoped team authority.
The personal research service is local and optional team connections have their own
credentials. Native private sessions are not treated as shared project state.

OpenCode V2's documented server password authenticates access to a personal runtime,
not distinct Markov team members. Giving a team that password would collapse the
private-context boundary. Instead, each person keeps an owned local/remote runtime;
explicit publications and bounded tasks cross the collaboration boundary. A
Bohrium-inspired capability directory organizes installed functions and explicitly
configured applications while preserving each provider's execution and access rules.

Pinned source/SDK versions and narrow overlays make upstream changes reviewable and
the previous `studio/37-acceptance` release candidate remains a rollback point.
