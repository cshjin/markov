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
| Windows / macOS CLI and science runner | Experimental for v0.2: CI matrix configured, actual v0.2 OS trial pending |
| Windows Slurm execution endpoint | Unsupported; use a Linux facility endpoint with Windows Web/CLI interaction |
| macOS Slurm execution endpoint | Experimental only with an actual supported site installation |
| Arbitrary private-session resumption | Unsupported |
| OS/container-enforced isolated runner | Not shipped; owner-managed mode only |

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
