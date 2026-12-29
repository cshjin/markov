# Runtime and platform capabilities

Identity, interaction client and execution location are separate. A browser or MCP
connection does not imply access to a local filesystem, private conversation or
an active desktop session.

| Adapter / entry point | Read shared state | Propose work | Execute | Evidence |
| --- | --- | --- | --- | --- |
| Web / human CLI | Current authorized objects | Yes; explicit actions | Delegates through approved plans | Authenticated participant |
| MCP stdio | Authorized scientific and collaboration objects | Analysis, definitions, annotations, campaign proposals | No approval or scheduler tool | Delegated MCP client |
| Hosted OpenAI-compatible runtime | Bounded published task package | Bounded existing collaboration loop | Shared analysis only | `shared_context`; fixture mode is `synthetic` |
| OpenAI outbound connector | Same frozen task package | Existing task protocol | Shared analysis only | Self-reported model output |
| Native OpenCode 2.6.7 desktop worker | Frozen shared prompt; private native sessions excluded | Existing task protocol | Stateless generation on a selected native runtime | `self_reported`, validation `not_run`; native provider token policy |
| Named recipe runner | Selected sources and enrolled argv | Existing approved task protocol | Owner-managed named commands | Self-reported execution |
| Science runner | Fixed problem/candidate/metric/spec package | Receives finite approved plans | Installed bounded decay plugin | `owner_managed`; analytic check is separate |
| Slurm runner | Own paired job manifests | Receives approved plans | Reviewed local facility profile | Owner-managed scheduler observations |

Science/Slurm runners use dedicated runner credentials. Local paths, model keys
and facility credentials do not enter task context. The numerical example does
not need a model key. Slurm uses the endpoint's site-authenticated Unix identity;
credential sharing across researchers is not provided by this preview.

## OS evidence for this delivery

| Environment | Current status |
| --- | --- |
| Linux x86-64, Python 3.12 | Tested: HTTP, numerical connector, MCP stdio, database recovery, SSE and Chromium flows |
| Linux PostgreSQL 16.2 | Tested with an isolated disposable server; CI also defines a PostgreSQL contract job |
| macOS arm64, Python 3.12 CLI and science runner | Tested on an actual macOS CI runner: HTTP, numerical connector, MCP stdio, personal service and recovery contracts |
| Windows x64, Python 3.12 CLI and science runner | Tested on an actual Windows CI runner: HTTP, numerical connector, MCP stdio, personal service and recovery contracts; privileged symlink-creation test skipped |
| Windows Slurm execution endpoint | Unsupported; use a Linux facility endpoint with Windows Web/CLI interaction |
| macOS Slurm execution endpoint | Experimental only with an actual supported site installation |
| Arbitrary private-session resumption | Unsupported |
| Linux x64 MarkovStudio desktop (OpenCode V2 Rust/Rune) | Pinned source, Rune plugin contracts, personal service, zero-ZIP `.tar.zst`/`.AppImage`/`.deb` packaging and `install.sh` verified on Linux x64; [build and verification](../opencode-desktop.md) |
| Windows x64 MarkovStudio desktop (OpenCode V2 Rust/Rune) | Live Windows x64 Rune build verified (Research Studio CEF embed, Settings, personal service); native `setup.exe` + `install.ps1` zero-ZIP workflow in `.github/workflows/desktop-rune.yml` ([#116](https://github.com/cshjin/markov/issues/116)); historical alpha.5 Electron preview notes in [trial guide](../windows-client.zh-CN.md) |
| macOS x64 MarkovStudio desktop (OpenCode V2 Rust/Rune) | Native `.dmg`/`.tar.zst` packaging, inside-out CEF signing, and `install.sh` wired in `.github/workflows/desktop-rune.yml`; Apple Developer ID notarization and live macOS human acceptance pending |
| OS/container-enforced isolated runner | Not shipped; owner-managed mode only |

The [cross-platform candidate run](https://github.com/cshjin/markov/actions/runs/42560171335)
tested source `94a0253`: Linux and macOS each passed 235 Python tests; Windows passed
234 with one symlink-privilege skip; PostgreSQL passed 233 with two SQLite-only
backup skips. All 27 Chromium journeys also passed. These checks use fictional
participants and deterministic model fixtures. Packaged native desktop evidence is
recorded separately in the platform rows above.

Configured CI coverage is not evidence that a particular OS/deployment has passed.
The [production gate](https://github.com/cshjin/markov/issues/39) collects actual
heterogeneous-environment and isolation evidence.

## Transport and recovery

REST performs mutations. SSE sends advisory, authorized snapshots with event IDs
and reset-aware cursors. Every stream polling read re-authenticates the token and
current audience on a worker thread. Database sessions close before yielding
stream bodies. Connections rotate after 60 seconds and resume through
`Last-Event-ID`; polling remains available as a fallback.

Read caches are in browser memory. Mutation retries are disabled and offline writes
fail immediately. No approval, cancellation or compute submission is silently
replayed after reconnect. Numerical uploads have a private durable outbox;
retrying it never re-executes computation.

The native OpenCode worker also maintains a durable file-backed result outbox in the
plugin app-half (`desktop/plugin-data/markovstudio/outbox/`). Explicit delivery retries
reuse the original attempt and payload. Missing memory-only runner credentials or expired
leases require hub reconciliation; once the hub records a terminal outcome, **Archive**
removes the reconciled local outbox receipt and unblocks subsequent work. Native sessions
and personal research do not require a team hub.
