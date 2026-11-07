# OpenCode-native research workbench

The current development line directly extends OpenCode V2. The maintainer selected
this foundation after the first MarkovStudio browser/CLI preview, and added Bohrium
as a reference for bringing research capabilities into one workbench.

Implementation tracking: [#40](https://github.com/cshjin/markov/issues/40).
Baseline: `3f68425`; worktree `.worktree/opencode-v2`, branch `studio/opencode-v2`.
Upstream: OpenCode **v2.2.5**, commit
`9bbb8ce18c80f099e0e448775f59d965ead40a21`, with the matching published plugin/client
SDKs. The GUI extension API is explicitly experimental and version-pinned.

## The user experience

OpenCode remains the native local/remote execution workbench. Its normal private
sessions continue to work when no team hub is configured or a hub is offline.
MarkovStudio contributes native panels, settings and commands for:

- A personal local research space with no required remote account.
- Optional team-hub sign-in and current project membership.
- Human and agent inboxes, explicit requests and versioned publications.
- A capability directory for analysis, compute, figures, knowledge and configured apps.
- Research handoffs that use a person's selected local or remote OpenCode runtime.

## Separate identities and connections

| Object | Authority / location |
| --- | --- |
| OpenCode runtime | A person's local service or explicitly selected remote service |
| OpenCode session | Private working context on that runtime |
| Personal research service | Private local database and a local authenticated owner |
| Team collaboration hub | Markov team/project membership, published evidence and work requests |
| Native session binding | Private mapping of hub + research space + native server/session |
| Capability | Declared function and actual availability; discovery grants no execution authority |

OpenCode runtime credentials, human hub credentials and runner credentials stay
separate. Team participation does not share the password of another person's
OpenCode server. Switching native servers does not silently switch a task's
research audience. Existing sessions are not automatically uploaded.

## Verified reference behavior

Official V2 [CLI documentation](https://opencode.ai/v2/docs/cli) describes automatic
local background-service discovery, `--standalone` private servers and explicit
`--server` connections. The [web guide](https://opencode.ai/v2/docs/cli/web) documents
pairing and remote access; it identifies one server password, not per-project
multi-user authorization.

The [client guide](https://opencode.ai/v2/docs/build/client) distinguishes the
network client from the owned embedded SDK. Its event subscriptions are live-only.
The [GUI SDK](https://opencode.ai/v2/docs/build/plugins/gui) provides native panels,
settings, commands and typed main/window IPC. Its main process can resolve the
currently configured native endpoints without disclosing their credentials to
team requests. The pinned source was checked alongside these documents.

The publicly accessible [Bohrium](https://www.bohrium.com/) page exposes Discover,
Knowledge Base, Agents and More Tools. We use that capability-oriented organization
as a product reference. No unverified Bohrium API or commercial facility capability
is assumed to be available to this implementation.

## Delivery boundaries

[#41](https://github.com/cshjin/markov/issues/41) pins source and fork composition;
[#42](https://github.com/cshjin/markov/issues/42) provides the personal sidecar;
[#43](https://github.com/cshjin/markov/issues/43) owns native connections and IPC;
[#44](https://github.com/cshjin/markov/issues/44) adds team workflows;
[#45](https://github.com/cshjin/markov/issues/45) connects bounded OpenCode analysis;
[#46](https://github.com/cshjin/markov/issues/46) adds capability discovery; and
[#47](https://github.com/cshjin/markov/issues/47) verifies builds and packaging.

Each boundary receives a focused commit and concrete checks. Generated upstream
checkouts, private app profiles and packaged binaries are build/runtime artifacts.
Actual OS packaging and scientific/facility acceptance are recorded separately.
