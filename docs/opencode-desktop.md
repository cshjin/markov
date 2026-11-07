# OpenCode-native research workbench

The current development line directly extends OpenCode V2. The maintainer selected
this foundation after the first MarkovStudio browser/CLI preview, and added Bohrium
as a reference for bringing research capabilities into one workbench.

Implementation tracking: [#40](https://github.com/cshjin/markov/issues/40).
Baseline: `3f68425`; worktree `.worktree/opencode-v2`, branch `studio/opencode-v2`.
Upstream: OpenCode **v2.2.5**, commit
`9bbb8ce18c80f099e0e448775f59d965ead40a21`, with the matching published plugin/client
SDKs. The GUI extension API is explicitly experimental and version-pinned.

[中文使用与验收](opencode-desktop.zh-CN.md).
[Candidate and rollback landmarks](releases/v0.2.0a2.md).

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

The **Execution runtime** selector lists native OpenCode connections. The
**Collaboration connection** selector lists personal/team research services. A
remote runtime is added through OpenCode's existing server connection controls;
team-hub device authorization is a separate action.

## Build and open

The native distribution workflow targets **Linux x86-64** and **Windows x64**. Source builds require
Git, uv/Python 3.11+, Node 24+ and **Bun 1.4.4**. Electron is pinned to 44.9.1.

```bash
uv sync --all-extras --all-groups
bun --version
uv run --all-extras --group desktop-build python scripts/build_desktop.py \
  --source .markov/opencode-source
```

The script checks the exact upstream commit, prepares the native contributions,
verifies the upstream CLI archive and binary SHA-256, builds the research web
assets, freezes the Python sidecar, and packages the desktop. It also builds the
optional `desktop/dist/gui-experimental.cjs` compatibility bundle. The distribution
contains its own personal service and web assets, so running it does not require
Python or Node on the destination machine.

Outputs are in `.markov/releases/native/`, with checksums and a `build.json` recording
the source fingerprints and exact runtime/lockfile versions. To build only the
portable archive, add `--target tar.gz`. To unpack and launch it:

```bash
mkdir -p .markov/native-app
tar -xzf .markov/releases/native/MarkovStudio-0.2.0-alpha.2-linux-x64.tar.gz \
  -C .markov/native-app --strip-components=1
.markov/native-app/markovstudio
```

On Windows, run the same Python build script from PowerShell with `--target zip`.
It uses the separately pinned Windows CLI and freezes the sidecar on Windows.
The portable ZIP contains `MarkovStudio.exe` and its resources. See the
[Windows trial guide](windows-client.zh-CN.md) for downloads and first launch.

The AppImage is another Linux entry point. Desktop state uses the
`org.markovstudio.desktop` identity; development builds use
`org.markovstudio.desktop.dev`. The upstream automatic updater is disabled for this
downstream distribution. Install subsequent MarkovStudio builds explicitly.

For an incremental source build, prepare with
`uv run python scripts/prepare_opencode.py --source SOURCE --download-cli`,
run `bun install --frozen-lockfile` in that source, and run
`OPENCODE_CHANNEL=prod OPENCODE_VERSION=2.2.5 bun run build` in `packages/desktop`.
Point `MARKOV_DESKTOP_BACKEND_COMMAND` at a JSON argv array such as
`["/absolute/path/to/markov/.venv/bin/python", "-m", "markov.cli"]` when launching
the development Electron app. This process-level setting is never accepted from a
team request.

The preparation script preserves unrelated or manually changed downstream files.
Edit `desktop/src/native/` and `desktop/overlay.json`, then prepare again. The copy
step normalizes relative TypeScript import extensions for the pinned upstream
compiler; the authoritative sources retain explicit extensions for Node contract
tests. A source/SDK upgrade requires a new compatibility check.

## A native research handoff

1. Open a normal OpenCode session. Choose **Open research collaboration** in the
   titlebar or command palette. A routed session gets a side panel; Home/drafts
   open the research settings page. The settings entry is
   **Research connections & capabilities**.
2. Select **Open personal research**. Its owned loopback service starts on demand,
   creates a local owner and database once, and reuses them on later launches.
3. Optionally select **Connect a team hub**, enter its HTTPS origin (loopback HTTP
   also works), and approve the displayed code in that hub's browser login.
4. Choose the project, research space and execution runtime. **Link this native
   session** stores a private association with the current hub/space. Opening that
   native session restores its association.
5. In **People & agents**, create an OpenCode agent identity and select
   **Start receiving shared analysis requests**. The worker uses that runtime's
   default model resolved at startup. Stop it before changing its execution runtime.
6. In **Discussion**, choose **Preview selected publication**. Enter findings and
   the particular excerpt you want to share. Review the manifest and warnings,
   then publish the exact checkpoint.
7. Select **Request agent analysis** and address the agent. A teammate with access
   can make the request from their own client. Ordinary mentions only notify.
8. Inspect the work queue/result, record a human decision, or use **Evidence &
   checkpoints** to attach a versioned reference to your private native composer.
   Attachment does not send the composer or publish the private conversation.
9. **Open full research workbench** exposes experiments, campaigns, scientific
   results, figures and annotations in an authenticated, isolated native web view.

Native analysis uses OpenCode 2.2.5's stateless generation endpoint. The only model
input is the bounded frozen shared prompt. It does not open a native session,
invoke native tools, read private history, or execute a scientific experiment.
Runtime and published-output character limits are enforced. The pinned endpoint
accepts `prompt` and an optional `model`, so its provider configuration owns token
limits; manifests say `max_output_tokens: null` and
`output_token_policy: native_provider_configuration`. Token usage and cost remain
unknown when the endpoint does not report them. Results are `self_reported`, with
validation `not_run`; human acceptance is separate.

## Capability directory

| Capability | Entry / execution contract |
| --- | --- |
| OpenCode analysis | Address a native agent with a fixed shared checkpoint |
| Computational experiments | Versioned definitions, campaign plans and explicit approvals |
| Installed numerical adapter | Owner-enrolled `science` runner and its reviewed plugin |
| Slurm facility jobs | Owner-enrolled facility profile and approved resource plan |
| Versioned figures | Fixed result references, comparisons and semantic annotations |
| Shared knowledge and evidence | Selected checkpoints, artifacts and research publications |
| Notebook / external application | Owner-registered stable HTTPS launch address |

The project owner can register an application from **Capabilities**. Registration
creates an immutable descriptor version. API updates name the current `previous_id`;
older versions remain readable by current project members. Descriptors contain no
shell command, credentials, query secrets or executable plugin code.

`configured_endpoints` and `online_endpoints` describe actual enrolled runners.
`connection_required` means a compatible endpoint has not been enrolled. A configured
link opens the external application under its own access rules; its external login
and availability have not been verified by the catalog. A Bohrium portal link can
be registered this way. That is a launch descriptor, not a Bohrium API adapter.

## Disconnection, storage and recovery

- Native private sessions and personal research remain usable when a team hub is
  unavailable. Reads and actions carry an explicit connection and research scope.
- Team and runner credentials stay in the Electron main process. They persist only
  when Electron provides encryption; Linux `basic_text` storage uses memory-only
  credentials and shows that state. **Sign out** removes the team credential while
  retaining connection metadata, bindings and saved results. **Sign in again**
  preserves the same connection identity and checks the account matches.
- Each completed native answer is saved before upload. **Retry result delivery**
  sends the same result under the same attempt/epoch, including after a lost response
  to a successful commit. It never repeats model execution.
- A lost lease remains uncertain and requires the hub's reconciliation workflow.
  Memory-only runner credentials cannot be recovered after app exit. The saved
  result remains inspectable; after the hub records a terminal outcome, **Archive
  after hub reconciliation** retains the local payload and permits new work.
- Cancellation is acknowledged by the worker. **Stop after the current analysis**
  stops taking new tasks and lets an active one finish.

On Linux, personal state lives under
`~/.config/org.markovstudio.desktop/markovstudio/personal/`, including
`identity.json` and `personal.sqlite3`. Bindings, encrypted credentials and the
result outbox use OpenCode's main-process storage in the same app profile
(`drafts.sqlite`). Close the desktop before backing up that profile. Preserve both
the identity marker and the personal database. A second owner process is rejected;
EOF on the owning private pipe shuts down the service and revokes its temporary
credential.

## Verification and acceptance

After preparation/build, set `MARKOV_OPENCODE_SOURCE` to the prepared absolute path:

```bash
npm --prefix desktop run typecheck
npm --prefix desktop test
MARKOV_OPENCODE_SOURCE=/absolute/prepared/source npm --prefix desktop run test:native
MARKOV_OPENCODE_SOURCE=/absolute/prepared/source npm --prefix desktop run test:desktop
MARKOV_OPENCODE_SOURCE=/absolute/prepared/source \
  MARKOV_DESKTOP_EXECUTABLE=/absolute/unpacked/markovstudio \
  npm --prefix desktop run test:desktop
```

The native transport scenario launches a real pinned OpenCode service with a
controlled localhost model fixture. It checks two-person attribution, frozen-only
prompts, unchanged private native sessions, delivery loss before/after commit,
cancellation, uncertain outcomes and memory-only restart recovery. The Electron
scenario uses an isolated profile and Xvfb on headless Linux. Reports/screenshots
are local artifacts under `.markov/verification/`.

The downstream GUI and desktop packages have targeted type checks, and
`bun run lint:changed PINNED_COMMIT` checks every changed upstream file. The pinned
repository's full `bun run check` currently encounters an unrelated Figma-package
`node:zlib.zstdCompressSync` typing error; the official TypeScript compiler reports
the same error. Track that separately from the downstream package checks.

For human acceptance, repeat the native handoff with two accounts, your own native
model, a remote runtime, and a deliberately disconnected team hub. Compare the
published excerpt with your private conversation, inspect result attribution and
unknowns, then open a figure in the full research view. Real scientific/facility
acceptance remains tracked in [#38](https://github.com/cshjin/markov/issues/38);
heterogeneous OS and deployment acceptance remains in
[#39](https://github.com/cshjin/markov/issues/39). Windows x64 packaging and extracted-ZIP
native interaction have their own successful Windows validation recorded in
[#48](https://github.com/cshjin/markov/issues/48). macOS packaging and production
signing/updating still require their own validation.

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

The earlier browser/CLI preview remains at `3f68425` on `studio/v0.2`. Switching back
to that source is a code rollback. Keep the newer native profile and published hub
database intact; restoring an older database is a separate recovery decision.
