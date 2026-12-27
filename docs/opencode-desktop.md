# MarkovStudio desktop

MarkovStudio is the Markov desktop client. It is a downstream distribution of the
OpenCode V2 desktop: the OpenCode engine still runs private agent sessions, models and
tools, while every visible surface is MarkovStudio's and collaboration happens in the
same Markov interface that a server shows in a browser.

Implementation tracking: [#40](https://github.com/cshjin/markov/issues/40); Windows trial
feedback: [#48](https://github.com/cshjin/markov/issues/48). Upstream: OpenCode
**v2.5.1**, commit `d98c6c183c72d0f9aa66108721b2a27c04936df2`, with the matching
published plugin/client SDKs. The GUI extension API is explicitly experimental and
version-pinned.

[中文使用与验收](opencode-desktop.zh-CN.md) ·
[Windows 试用](windows-client.zh-CN.md) ·
[Release notes](releases/v0.2.0a5.md)

## Local and servers

MarkovStudio always works in one **location**, shown in the status bar at the bottom of
every window and in the MarkovStudio panel:

| Location | Collaboration | Agent work |
| --- | --- | --- |
| **Local** | The personal research service on this computer; no account is needed | This computer's engine |
| **Server** | A Markov team server, after browser device sign-in | The runtime chosen for that server |

Choosing a location is one action: click the location in the status bar, use
**Switch MarkovStudio location** in the command palette, or open **Settings → Local &
servers**. The location decides which workspace the panel opens and which runtime
receives your agents' requests. A server's runtime is either this computer or a remote
engine you added under **Settings → Engines** (for example over SSH to a cluster node).
That page is the upstream server list, relabelled so engines and locations stay distinct.
Change it in **Local & servers**; stop that server's agent work first.

### Where MarkovStudio keeps its data

MarkovStudio owns its data instead of reading an OpenCode installation's projects and
sessions. Everything lives under `~/.markov` (Windows: `%USERPROFILE%\.markov`):

| Path | Contents |
| --- | --- |
| `desktop/` | Window and layout state, local storage and the app profile |
| `engine/` | The bundled engine's configuration, database, service registration, cache and temporary files |
| `personal/` | The personal research service's identity and database |
| `imports/` | `imports.jsonl`, the record of every import |

Set `MARKOV_HOME` before starting MarkovStudio to use another directory. The engine is
built from the pinned source with `MARKOV_ENGINE_ROOT`, so its configuration, database,
projects, service registration, cache and temporary files are these directories. The
engine process and the commands it starts keep the host's real XDG directories and temp
directory; terminals, git, gh, uv/pip caches and MCP servers therefore see the user's
normal `~/.config`, caches and home. The engine also writes a free service port into its
isolated configuration, so it can run beside an OpenCode service without competing for the
default port.

The first launch of this version copies the previous MarkovStudio profile from the
`org.markovstudio.desktop` application directory into the new home once, and keeps the old
directory. OpenCode's own projects, sessions and engine database are not read or copied;
the engine starts with MarkovStudio's own database.

Private sessions stay on the engine where you started them and are never uploaded. A
session can be **linked** to an exploration; it then reopens that exploration in its own
location, and the panel offers to switch back when another location is selected.

| Object | Authority / location |
| --- | --- |
| Engine runtime | This computer's OpenCode engine, or an explicitly added remote engine |
| Private session | Private working context on that engine |
| Local location | Private local database and a local owner named after the OS account |
| Server location | Markov team/project membership, published evidence and work requests |
| Session link | Private mapping of location + exploration + engine/session |
| Capability | Declared function and actual availability; discovery grants no execution authority |

Engine credentials, human server credentials and runner credentials stay separate and
remain in the Electron main process. Joining a team does not share another person's
engine password, and switching location never changes a task's research audience.

## One workspace interface

The **MarkovStudio** panel is pinned beside every session. It shows the selected
location's own web interface — Home, Inbox, Explorations (each with its Research tab),
People & agents, Agent fleets, Capabilities, Activity and Settings — with the same names,
structure and design a browser shows for that server. There is no separate native copy of
these pages.

The workspace runs in an isolated view. Its requests to the location's origin are
authorized by the desktop, and links to other sites open in the system browser. Inside
MarkovStudio the workspace gains a few desktop actions, all scoped to the panel's own
location and window:

| Action | Where | Effect |
| --- | --- | --- |
| **Link to my session** | Exploration header | Reopens this exploration with the session beside it; nothing is published |
| **Use in my session** | Checkpoints and task results | Places the exact published reference in your private draft; nothing is sent |
| **Receive requests here** | Your MarkovStudio agents in People & agents | Starts agent work on the location's runtime |

Sign-out happens in **Local & servers**, not in the embedded page, so the desktop keeps
control of its credential.

## Bringing projects from another agent

The Home project list starts with MarkovStudio's own project. To bring work from another
agent, choose **Import from another agent** next to **Projects** (the same action is in
the project menu and in the empty state):

| Source | What is read |
| --- | --- |
| OpenCode | `$XDG_CONFIG_HOME/opencode/opencode.json(c)` and the project table of its database under `$XDG_DATA_HOME/opencode` |
| Claude Code | `~/.claude.json` and conversation counts from `~/.claude/projects` |
| Antigravity | `~/.gemini/projects.json` and its project history folders |

Only project names and folders — and whether an OpenCode configuration exists — are read.
Conversation history, credentials and session contents are deliberately not imported, so
the default Home view never mixes in another agent's sessions. Selected projects are added
to the Home list exactly as opening their folders would; they remain local and nothing is
uploaded. Directories already in the project list are marked and not selected again.

**Import OpenCode configuration** copies `opencode.json(c)` into
`<home>/engine/config/opencode/` and backs up the previous file. The option starts cleared
when MarkovStudio already has a configuration; enabling it shows that the current file is
replaced. After the copy the local engine reloads immediately; provider sign-in is separate.
Each import appends an entry to `<home>/imports/imports.jsonl`.

The scan honors `CLAUDE_CONFIG_DIR`, `GEMINI_HOME` and the XDG variables. A shell
`OPENCODE_CONFIG` or `OPENCODE_CONFIG_DIR` is recorded for the import and is not used by
the bundled engine, so the shell's OpenCode setup never decides what MarkovStudio reads.

## Identity

The application name, window titles, menus, icons, start screen wordmark, splash, About
page, settings descriptions, default theme and help links are MarkovStudio's. OpenCode Go,
Console and Zen are no longer promoted as recommended providers, and the upstream
updater is disabled. OpenCode remains named where it is literally the engine: engine
version and compatibility messages, remote engine installation, `opencode.json`
configuration and third-party provider names. **About** keeps OpenCode's MIT attribution
and the open source notices. MarkovStudio registers its own `markovstudio://` scheme; it
never claims or replaces an installed OpenCode's `opencode://` handler.

## Engine configuration

The bundled OpenCode 2.5.1 engine reads its configuration from
`<home>/engine/config/opencode/opencode.json(c)`, so provider, model, MCP, skill, theme
and keybind settings keep working. Their formats are documented in the
[OpenCode V2 documentation](https://opencode.ai/v2/docs). Import an existing OpenCode
configuration from the Home import action, or place the file there yourself. The engine
CLI ships inside the application as `opencode-cli`; MarkovStudio does not install an
`opencode` command on your `PATH`.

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
builds the pinned engine from source (with the engine-root patch) and records its SHA-256,
builds the research web assets, freezes the Python sidecar, and packages the desktop. It also builds the
optional `desktop/dist/gui-experimental.cjs` compatibility bundle. The distribution
contains its own personal service and web assets, so running it does not require
Python or Node on the destination machine.

Outputs are in `.markov/releases/native/`, with checksums and a `build.json` recording
the source fingerprints and exact runtime/lockfile versions. To build only the
portable archive, add `--target tar.gz`. To unpack and launch it:

```bash
mkdir -p .markov/native-app
tar -xzf .markov/releases/native/MarkovStudio-0.2.0-alpha.5-linux-x64.tar.gz \
  -C .markov/native-app --strip-components=1
.markov/native-app/markovstudio
```

On Windows, run the same Python build script from PowerShell with `--target zip`.
It uses the separately pinned Windows CLI and freezes the sidecar on Windows.
The portable ZIP contains `MarkovStudio.exe` and its resources. See the
[Windows trial guide](windows-client.zh-CN.md) for downloads and first launch.

The AppImage is another Linux entry point. Desktop state lives under the MarkovStudio
home described above; the application identity remains `org.markovstudio.desktop` (and
`org.markovstudio.desktop.dev` for development builds) so the previous profile can be
migrated once. The upstream automatic updater is disabled for this downstream
distribution. Install subsequent MarkovStudio builds explicitly.

For an incremental source build, prepare with
`uv run python scripts/prepare_opencode.py --source SOURCE`, run
`bun install --frozen-lockfile` in that source, and build the pinned engine from source:
`cd packages/cli && OPENCODE_CHANNEL=latest OPENCODE_VERSION=2.5.1
OPENCODE_TARGET=linux-x64-baseline bun run script/build.ts --skip-web-ui` (use
`windows-x64-baseline` on Windows). Then run
`OPENCODE_CHANNEL=prod OPENCODE_VERSION=2.5.1 bun run build` in `packages/desktop`; it
copies the built engine and its version.
Point `MARKOV_DESKTOP_BACKEND_COMMAND` at a JSON argv array such as
`["/absolute/path/to/markov/.venv/bin/python", "-m", "markov.cli"]` when launching
the development Electron app. This process-level setting is never accepted from a
team request.

### Maintaining the downstream fork

The upstream checkout is a build artifact; MarkovStudio's changes live in this repository
and `scripts/prepare_opencode.py` applies them to the pinned commit:

| Source | Applied as |
| --- | --- |
| `desktop/src/native/` | The MarkovStudio GUI plugin, copied into `packages/gui-plugins/src/markovstudio` |
| `desktop/overlay.json` replacements | Exact anchored edits; a missing anchor stops preparation |
| `desktop/overlay.json` rebrand rules | Product-name changes across every locale, skipping excluded keys (engine, provider and third-party wording); the total count is pinned |
| `desktop/upstream/` | Whole-file replacements and additions at the same path, such as icons, favicons, the wordmark, splash, About page and default theme |
| `desktop/upstream.lock.json` | The SHA-256 of each pinned original replaced from `desktop/upstream/` |

Preparation refuses to overwrite manual or unrelated changes in the checkout, and
releasing a replacement restores the pinned original. An upstream upgrade fails on any
changed anchor, rebrand count or locked original until the downstream change has been
reviewed. Regenerate the brand assets from the Markov mark, then record the originals:

```bash
uv run --with pillow python scripts/brand_assets.py --source .markov/opencode-source
uv run python scripts/prepare_opencode.py --source .markov/opencode-source --lock
```

Edit `desktop/src/native/` or the overlay, then prepare again. The copy step normalizes
relative TypeScript import extensions for the pinned upstream compiler; the
authoritative sources retain explicit extensions for Node contract tests.

### Following OpenCode releases

MarkovStudio follows the newest compatible stable OpenCode V2 release on the Electron line
(below `v2.6.0`). OpenCode `v2.6.0` replaced the Electron/SolidJS desktop and
`@opencode/plugin/gui` SDK with a Rust/Rune rewrite, so moving to the Rune line — like
moving to a new major version — is a separate architectural migration (evaluated in
[ADR 0012](adr/0012-opencode-rune-migration.md) and tracked in
[#76](https://github.com/cshjin/markov/issues/76)) rather than a pin bump. Check the pin
before desktop work or a release:

```bash
uv run python scripts/versions.py --upstream
```

An upgrade is a pull request of its own. It changes `desktop/upstream.json` (tag,
commit, SDK, Bun and Electron versions, and the CLI archives with their SHA-256), then
prepares the new source and reviews every changed anchor, rebrand count and locked
original before recording them again with `--lock`. `uv run python scripts/versions.py`
names every reference that still disagrees with the pin: the SDK packages, Electron and
the description in `desktop/package.json`, Bun in the Windows workflow, the About page
fallback, the native runner's `ENGINE_VERSION` (it refuses any other engine release),
the desktop guides, `desktop/README.md`, `docs/testing.md` and the runtime matrix in
`docs/adapters/runtime-capabilities.md`. Release notes and the Windows trial page keep
the version their build shipped, and so does the rollback note below, which describes
the 2.2.5/2.4.2 engine-database migrations.

## A research handoff

1. Start MarkovStudio. The status bar shows **Local · Agent work runs on this
   computer**; no account is needed. Start a private session as usual.
2. Choose **Open MarkovStudio workspace** in the status bar (or the pinned
   **MarkovStudio** panel tab). Local research starts on first use and keeps its
   project and explorations on later launches.
3. To work with a team, open **Settings → Local & servers**, add the server's HTTPS
   address (loopback HTTP through a tunnel also works) and approve the displayed code
   in that server's browser sign-in. Choose the server's agent runtime there.
4. Switch location from the status bar. The panel now shows that server's workspace.
5. Open an exploration and choose **Link to my session** so the session reopens it.
6. Publish a checkpoint with the exact findings you choose to share. Your private
   conversation is not included.
7. In **People & agents**, add an agent that runs with MarkovStudio and choose
   **Receive requests here**. It uses the location's runtime and that engine's default
   model. A teammate can then **Ask an agent** from their own client; ordinary
   mentions only notify.
8. Inspect the result, record a human decision, or choose **Use in my session** to put
   a versioned reference in your private draft. Nothing is sent or published by that.

Agent analysis uses the engine's stateless generation endpoint,
`POST /api/experimental/generate/text`. Its contract has not changed since the 2.2.5 engine,
so Markov still names it `opencode-v2.2.5/stateless-generation`. The only model input
is the bounded frozen shared prompt. It does not open a private session, invoke engine
tools, read private history, or execute a scientific experiment. Runtime and
published-output character limits are enforced. The pinned endpoint accepts `prompt`
and an optional `model`, so its provider configuration owns token limits; manifests say
`max_output_tokens: null` and `output_token_policy: native_provider_configuration`.
Token usage and cost remain unknown when the endpoint does not report them. Results are
`self_reported`, with validation `not_run`; human acceptance is separate.

## Capability directory

| Capability | Entry / execution contract |
| --- | --- |
| Agent analysis | Ask a MarkovStudio agent about a fixed shared checkpoint |
| Computational experiments | Versioned definitions, campaign plans and explicit approvals |
| Installed numerical adapter | Owner-enrolled `science` runner and its reviewed plugin |
| Slurm facility jobs | Owner-enrolled facility profile and approved resource plan |
| Versioned figures | Fixed result references, comparisons and semantic annotations |
| Shared knowledge and evidence | Selected checkpoints, artifacts and research publications |
| Notebook / external application | Owner-registered stable HTTPS launch address |

**Capabilities** in the workspace navigation lists them for every project member, in the
browser and in MarkovStudio alike. Built-in entries open the part of the workspace that
does the work. The project owner can **Register an application**; registration
creates an immutable descriptor version, and each edit publishes the next one (API
updates name the current `previous_id`). Older versions remain readable by current
project members. Descriptors contain no shell command, credentials, query secrets or
executable plugin code.

`configured_endpoints` and `online_endpoints` describe actual enrolled runners.
`connection_required` means a compatible endpoint has not been enrolled. A configured
link opens the external application under its own access rules; its external login
and availability have not been verified by the catalog. A Bohrium portal link can
be registered this way. That is a launch descriptor, not a Bohrium API adapter.

## Disconnection, storage and recovery

- Private sessions and the Local location remain usable when a server is unavailable.
  The panel shows the server as offline and offers a retry; it never falls back to
  another location silently.
- Team and runner credentials stay in the Electron main process. They persist only
  when Electron provides encryption; Linux `basic_text` storage uses memory-only
  credentials and shows that state. **Sign out** removes the server credential while
  retaining the location, session links and saved results. **Sign in** again
  preserves the same location and checks the account matches. **Remove** forgets the
  server; saved result deliveries stay until archived.
- Each completed agent answer is saved before upload. **Retry delivery**
  sends the same result under the same attempt/epoch, including after a lost response
  to a successful commit. It never repeats model execution.
- A lost lease remains uncertain and requires the server's reconciliation workflow.
  Memory-only runner credentials cannot be recovered after app exit. The saved
  result remains inspectable; after the server records a terminal outcome, **Archive
  after reconciliation** in **Local & servers** retains the local payload and permits
  new work.
- Cancellation is acknowledged by the worker. **Stop after the current task** stops
  taking new tasks and lets an active one finish.

The personal research service keeps `identity.json` and `personal.sqlite3` under
`<home>/personal/` (on Linux, `~/.markov/personal/`; on Windows,
`%USERPROFILE%\.markov\personal\`). Bindings, encrypted credentials and the result
outbox use the app profile under `<home>/desktop/` (`drafts.sqlite`). Closing the desktop
leaves the local session engine running in the background by default; before copying that
home for a SQLite-consistent backup, turn off **Settings → General → Keep running in the
background** and quit (or stop the engine / back up `engine/data/opencode/opencode.db` with
`sqlite3 ... ".backup ..."`). Preserve both the identity marker and the personal
database. A second owner process is rejected;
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

The contract tests drive the decoded IPC boundary with real HTTP services: Local and
server locations, persisted selection, server runtimes, removal, session links and
window-scoped attachments. The transport scenario launches a real pinned OpenCode
service with a controlled localhost model fixture. It checks two-person attribution,
frozen-only prompts, unchanged private sessions, delivery loss before/after commit,
cancellation, uncertain outcomes and memory-only restart recovery.

`test:desktop` drives the interface on the unpackaged build. Packaged production builds
turn off the Node inspector and remote debugging (Electron fuses, since OpenCode 2.4), so
no test can drive their windows. With `MARKOV_DESKTOP_EXECUTABLE` set, it instead checks
the package's resources and pinned engine, launches it with a fresh `MARKOV_HOME`, and
waits for the bundled engine to start and keep its data under that home.

`npm --prefix desktop test` also covers the Markov home and its migration, the host shell
environment sanitizer, and the import scanner and writer: a custom `OPENCODE_DB`,
Antigravity's real `conversation_summaries.db`, fallbacks, temporary-copy cleanup, Windows
path identity and the target configuration. Only project names, folders and an OpenCode
configuration are read, and one directory is offered once across sources.

The Electron scenario runs with `MARKOV_HOME` set to a fresh production home, and Xvfb on
headless Linux. It first asserts that the app profile, the engine service registration and
the engine database are under that home, then checks
the MarkovStudio window title, status bar and About page; a private session; the Local
workspace in the panel; **Link to my session**; a published checkpoint attached with
**Use in my session**; the capability directory; an agent receiving requests on this
computer; and its result, with the private session absent from the shared prompt.
Reports and screenshots are local artifacts under `.markov/verification/`.

The downstream GUI and desktop packages have targeted type checks (`tsc -b` in
`packages/desktop`), and `bun run lint:changed PINNED_COMMIT` checks every changed
upstream file. Its remaining findings are in `packages/ui/src/theme/context.tsx`, which
changes only to name the default theme; they concern unchanged upstream code. The
pinned repository's full `bun run check` currently encounters an unrelated
Figma-package `node:zlib.zstdCompressSync` typing error; the official TypeScript
compiler reports the same error.

For human acceptance, repeat the handoff with two accounts, your own model, a server
whose runtime is a remote engine, and a deliberately disconnected server. Compare the
published excerpt with your private conversation, inspect result attribution and
unknowns, then open a figure in an exploration's Research tab. Real scientific/facility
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
[#46](https://github.com/cshjin/markov/issues/46) adds capability discovery;
[#47](https://github.com/cshjin/markov/issues/47) verifies builds and packaging; and
[#48](https://github.com/cshjin/markov/issues/48) delivers the Windows trial, whose
feedback led to the MarkovStudio identity, the Local/Server location model and the single
workspace interface.

Each boundary receives a focused commit and concrete checks. Generated upstream
checkouts, private app profiles and packaged binaries are build/runtime artifacts.
Actual OS packaging and scientific/facility acceptance are recorded separately.

The previous native candidate is the `v0.2.0a5-windows-preview.1` release (`383375c`),
which bundles the 2.2.5 engine; the earlier browser/CLI preview remains at `3f68425`
on `studio/v0.2`. Switching back is a code rollback. Keep the newer desktop profile and
published server database intact; restoring an older database is a separate recovery
decision. Both the 2.4.2 migration and the 2.5.1 upgrade (which adds 11 further
forward-only SQLite engine migrations) move the engine database in the Markov home
forward so an earlier engine (`2.2.5` or `2.4.2`) may not open it afterwards; back up
`~/.markov` (`%USERPROFILE%\.markov` on Windows) before trying a newer build — turning off
**Settings → General → Keep running in the background** before quitting (or stopping the
engine / running `sqlite3 ... ".backup ..."`) so the SQLite engine database is not copied
while live. Saved session links and server entries from the earlier preview are reused;
its per-window selection becomes the global location, starting with Local.
