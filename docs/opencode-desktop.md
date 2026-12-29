# MarkovStudio desktop

MarkovStudio is the Markov desktop client. It is a downstream distribution of the
OpenCode V2 desktop: the OpenCode engine still runs private agent sessions, models and
tools, while every visible surface is MarkovStudio's and collaboration happens in the
same Markov interface that a server shows in a browser.

Implementation tracking: [#40](https://github.com/cshjin/markov/issues/40), Rust/Rune
migration: [#116](https://github.com/cshjin/markov/issues/116)
([ADR 0012](adr/0012-opencode-rune-migration.md)); Windows trial feedback:
[#48](https://github.com/cshjin/markov/issues/48). Upstream: OpenCode **v2.6.7**, commit
`e78283a2217c8c7501c5b45a4687ab1781f8e8c2` (Rust/Rune desktop, plugin contract `1.23`,
CEF **158.1.0**, `ENGINE_REVISION = 78`). The GUI extension API is explicitly
experimental and version-pinned.

[中文使用与验收](opencode-desktop.zh-CN.md) ·
[Windows 试用](windows-client.zh-CN.md) ·
[Release notes](releases/v0.2.0a5.md)

## Local and servers

MarkovStudio always works in one **location**, shown in the status bar at the bottom of
every window and in the MarkovStudio panel:

| Location | Collaboration | Agent work |
| --- | --- | --- |
| **Local** | The personal research service on this computer; no account is needed | This computer's bundled engine |
| **Server** | A Markov team server, after browser device sign-in | This computer's bundled engine (migrated remote runtime bindings are preserved; interactive remote-engine switching UI is a tracked follow-up) |

Choosing a location is one action: click the `MarkovStudio · ...` status pill at the
bottom of the window (which opens **Settings → MarkovStudio**) and select **Use** beside
Local research or a signed-in team server. Open the workspace anytime from the
**Research Studio** titlebar button or the **Open Research Studio** command. The location
decides which workspace the Research Studio panel opens and where your agents receive
requests.

### Where MarkovStudio keeps its data

MarkovStudio owns its data instead of reading an OpenCode installation's projects and
sessions. Everything lives under `~/.markov` (Windows: `%USERPROFILE%\.markov`):

| Path | Contents |
| --- | --- |
| `desktop/` | Rune state (`opencode.sqlite`), plugin data, logs, cache and isolated CEF browser engine (`desktop/browser-engine/`) |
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

The first launch on an existing Electron `v2.5.1` home safely migrates MarkovStudio's
bindings and pending outbox receipts from `<home>/desktop/drafts.sqlite` into Rune's
`opencode.sqlite` and `desktop/plugin-data/markovstudio/`, stripping any stored
credentials and leaving `drafts.sqlite` unmodified. OpenCode's own projects, sessions
and engine database are never read or copied; the engine starts with MarkovStudio's own
database.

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

Engine credentials, human server credentials and runner credentials stay separate inside
the Rust/Rune host and plugin app-half (never exposed to the embedded web page or window
UI). Joining a team does not share another person's engine password, and switching
location never changes a task's research audience.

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

Sign-out / disconnection happens in **Settings → MarkovStudio** (**Disconnect**), not in
the embedded page, so the desktop keeps control of its credential.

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
Conversation history, separate credential stores, and session contents are deliberately
not imported, so the default Home view never mixes in another agent's sessions (opting
into **Import OpenCode configuration** copies `opencode.json(c)` verbatim, including any
inline keys or tokens, with an explicit warning in the dialog). Selected projects are
added to the Home list exactly as opening their folders would; they remain local and
nothing is uploaded. Directories already in the project list are marked and not selected
again.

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

The bundled OpenCode 2.6.7 engine reads its configuration from
`<home>/engine/config/opencode/opencode.json(c)`, so provider, model, MCP, skill, theme
and keybind settings keep working. Their formats are documented in the
[OpenCode V2 documentation](https://opencode.ai/v2/docs). Import an existing OpenCode
configuration from the Home import action, or place the file there yourself. The engine
CLI ships inside the application as `opencode-cli`; MarkovStudio does not install an
`opencode` command on your `PATH`.

## Install (zero-ZIP x64)

MarkovStudio ships native x64 installers and compact `.tar.zst` archives with SHA-256
verification — never a monolithic manual-extraction `.zip`.

**Linux x64 & macOS x64** (`scripts/install.sh`):

```bash
curl -fsSL https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.sh | sh
```

Pass `--method appimage` on Linux for a single-file `.AppImage`, `--version <tag>` for a
specific release (`v0.2.0a5`, `v0.2.0a5-preview.1`, or `0.2.0a5`), or `--dry-run` to
inspect URLs first.

**Windows x64** (`scripts/install.ps1`):

```powershell
irm https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.ps1 | iex
```

`install.ps1` downloads `MarkovStudio-0.2.0-alpha.5-windows-x64-setup.exe`, enforces
strict hop-by-hop HTTPS and SHA-256 verification, and runs the native Rust setup
silently (pass `-Interactive` for the GUI wizard or `-InstallDir` for a custom folder).

## Build and open

The native distribution workflow targets **Linux x64**, **Windows x64**, and **macOS
x64** (`arm64` is deferred). Source builds require Git, uv/Python 3.12+, Node 24+,
**Rust 1.99.1**, **Bun 1.4.4**, CMake, Ninja, and `zstd` (CEF is pinned to **CEF 158.1.0**,
`ENGINE_REVISION = 78`).

```bash
uv sync --all-extras --all-groups
rustc --version
bun --version
uv run --all-extras --group desktop-build python scripts/build_desktop.py \
  --source .markov/opencode-source
```

`scripts/build_desktop.py` delegates to `scripts/build_rune_desktop.py`: it checks the
exact upstream commit, prepares the Rune overlay and bundled `markovstudio` plugin,
compiles the patched OpenCode engine CLI from source (with `MARKOV_ENGINE_ROOT`),
compiles or reuses the CEF browser engine bundle (`--browser-engine-dir` / `--cli-bin`),
builds the research web assets, freezes the `markov-core` Python sidecar, runs packaged
smoke verification (including 12-key allowlisted `markov-core` startup and stdin-EOF
credential revocation), and emits native zero-ZIP packages. Running the installed app
does not require Python, Node, Bun, or Rust on the destination machine.

Outputs are in `.markov/releases/rune/`, with LF `.sha256` sidecars and a `build.json`
recording source fingerprints and exact runtime versions:

- **Linux x64**: `MarkovStudio-0.2.0-alpha.5-linux-x64.tar.zst`,
  `MarkovStudio-0.2.0-alpha.5-linux-x64.AppImage`, and optional `--target deb` (with an
  Ubuntu 24.04 AppArmor 4.0 profile)
- **Windows x64**: `MarkovStudio-0.2.0-alpha.5-windows-x64-setup.exe` and
  `MarkovStudio-0.2.0-alpha.5-windows-x64.tar.zst`
- **macOS x64**: `MarkovStudio-0.2.0-alpha.5-macos-x64.dmg` and
  `MarkovStudio-0.2.0-alpha.5-macos-x64.tar.zst`

To test a locally built archive through the one-line installer on Linux or macOS:

```bash
sh scripts/install.sh --version v0.2.0a5 \
  --base-url "file://$PWD/.markov/releases/rune"
```

Desktop state lives under `~/.markov` (`%USERPROFILE%\.markov` on Windows); the
application identity is `org.markovstudio.desktop`. The upstream automatic updater is
disabled for this downstream distribution; install subsequent MarkovStudio builds
explicitly.

For an incremental source build, prepare with
`uv run python scripts/prepare_opencode.py --source SOURCE`, run
`bun install --frozen-lockfile` in that source, and build the patched engine CLI:
`cd packages/cli && OPENCODE_CHANNEL=latest OPENCODE_VERSION=2.6.7
OPENCODE_TARGET=linux-x64-baseline bun run script/build.ts --skip-web-ui` (use
`windows-x64-baseline` on Windows or `darwin-x64-baseline` on macOS). Then build the
desktop from `packages/desktop` with `cargo build --locked -p opencode-desktop`.
Point `MARKOV_DESKTOP_BACKEND_COMMAND` at a JSON argv array such as
`["/absolute/path/to/markov/.venv/bin/python", "-m", "markov.cli"]` when launching
a development Rune build. This process-level setting is never accepted from a team
request.

### Maintaining the downstream fork

The upstream checkout is a build artifact; MarkovStudio's changes live in this repository
and `scripts/prepare_opencode.py` applies them to the pinned commit:

| Source | Applied as |
| --- | --- |
| `desktop/rune-plugin/` | The bundled MarkovStudio Rune plugin in `packages/desktop/plugins/markovstudio` (plus prebaked dormancy hash in `prebaked_en.json`) |
| `desktop/overlay.json` replacements | Exact anchored edits across Rust crates and the CLI; a missing anchor stops preparation |
| `desktop/overlay.json` rebrand rules | Product-name changes across JSON locale files, skipping excluded keys (engine, provider and third-party wording); the total count is pinned |
| `desktop/upstream/` | Whole-file replacements and additions at the same path (`markov_home.rs`, `markov_embed.rs`, `markov_auth.rs`, `bundled.rs`, `markov-import`, `seed/markov.rs`, `about.rs`, icons and identity marks) |
| `desktop/upstream.lock.json` | The SHA-256 of each pinned original replaced from `desktop/upstream/` (`null` for additions) |

Preparation refuses to overwrite manual or unrelated changes in the checkout, and
releasing a replacement restores the pinned original. An upstream upgrade fails on any
changed anchor, rebrand count or locked original until the downstream change has been
reviewed. Regenerate the brand assets from the Markov mark, then record the originals:

```bash
uv run --with pillow python scripts/brand_assets.py --source .markov/opencode-source
uv run python scripts/prepare_opencode.py --source .markov/opencode-source --lock
```

### Following OpenCode releases

MarkovStudio follows the newest stable OpenCode V2 Rust/Rune release (`v2.6.0+`). Check
the pin before desktop work or a release:

```bash
uv run python scripts/versions.py --upstream
```

An upgrade is a pull request of its own. It updates `desktop/upstream.json` (tag, commit,
SDK, Rust, Bun, CEF version/revision, plugin contract, and CLI archive checksums),
prepares the new source, reviews every changed anchor, rebrand count and locked original
before recording them again with `--lock`, and verifies upstream's 14 Rune guardrails
(`packages/desktop/scripts/guardrails.sh`). `uv run python scripts/versions.py` names
every reference that still disagrees with the pin: `desktop/package.json`,
`.github/workflows/desktop-rune.yml`, `desktop/upstream/.../about.rs`,
`desktop/rune-plugin/lib/jobs.js` (`ENGINE_VERSION`), the desktop guides,
`desktop/README.md`, `docs/testing.md`, and `docs/adapters/runtime-capabilities.md`.
Release notes and historical trial pages keep the version their build shipped.

## A research handoff

1. Start MarkovStudio. The bottom status pill shows **MarkovStudio · Local research**; no
   account is needed. Start a private session as usual.
2. Click **Research Studio** in the titlebar (or run **Open Research Studio** from the
   command palette). Local research starts on first use and keeps its project and
   explorations on later launches.
3. To work with a team, open **Settings → MarkovStudio**, add the server's HTTPS address
   (loopback HTTP through a tunnel also works), and approve the displayed code in that
   server's browser sign-in.
4. Click **Use** beside that server in **Settings → MarkovStudio**. The Research Studio
   panel now shows that server's workspace.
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
- Team and runner credentials stay inside the Rust/Rune host and plugin app-half. They
  persist only when the OS credential store (`Secrets`) succeeds; if unavailable,
  MarkovStudio degrades explicitly to memory-only credentials and shows that state in
  **Settings → MarkovStudio**. **Disconnect** clears the server's stored credentials and
  removes the server entry when no unarchived outbox receipts remain (if pending outbox
  receipts exist, the server entry stays in `auth_required` until those receipts are
  delivered or archived). Signing in again to the same server URL checks that the account
  matches before re-enabling access.
- Each completed agent answer is written to `desktop/plugin-data/markovstudio/outbox/`
  before upload. **Retry** sends the same result under the same attempt/epoch, including
  after a lost response to a successful commit. It never repeats model execution.
- A lost lease remains uncertain and requires the server's reconciliation workflow.
  Memory-only runner credentials (and Electron `safeStorage` tokens from a prior `v2.5.1`
  home) cannot be recovered after exit. Pending receipts stay inspectable in
  **Settings → MarkovStudio**; once the server records a terminal outcome, **Archive**
  verifies the server's terminal status, removes the local `outbox/<attempt_id>.json`
  receipt file, and unblocks subsequent work.
- Cancellation is acknowledged by the worker. **Stop** in **Settings → MarkovStudio**
  stops polling new tasks for that agent.

The personal research service keeps `identity.json` and `personal.sqlite3` under
`<home>/personal/` (on Linux, `~/.markov/personal/`; on Windows,
`%USERPROFILE%\.markov\personal\`). Bindings and the durable result outbox live under
`<home>/desktop/` (`opencode.sqlite` and `desktop/plugin-data/markovstudio/`), while
credentials use the OS keyring via `Secrets`. Closing the desktop leaves the local
session engine running in the background by default; before copying that home for a
SQLite-consistent backup, turn off **Settings → General → Keep running in the
background** and quit (or stop the engine / back up `engine/data/opencode/opencode.db`
with `sqlite3 ... ".backup ..."`). Preserve both the identity marker and the personal
database. A second owner process is rejected; EOF on the owning private pipe shuts down
the service and revokes its temporary credential.

## Verification and acceptance

Run the Rune plugin typecheck, plugin contract tests, and Python packaging/installer
suites from the repository root:

```bash
npm --prefix desktop run typecheck
npm --prefix desktop test
uv run pytest tests/test_desktop_prepare.py tests/test_desktop_service.py \
  tests/test_opencode_contract.py tests/test_rune_desktop_build.py \
  tests/test_install_scripts.py tests/test_versions.py
```

`npm --prefix desktop test` drives the bundled `markovstudio` Rune plugin (`init.js` +
`app.js`) across SHA-256, URL validation, origin-bound HTTP without redirects, durable
outbox reads/writes (including migrated Electron `v2.5.1` receipts), keyring /
memory-only fallback, `markov-core` stdio handshake, stateless agent jobs, cancellation,
lease reconciliation, disconnect cleanup, and multi-window reload isolation.

`tests/test_rune_desktop_build.py` and `tests/test_install_scripts.py` verify x64
zero-ZIP packaging, 12-key allowlisted `markov-core` smoke startup and stdin-EOF
credential revocation, macOS `Info.plist` branding, PEP 440 / channel tag normalization,
and end-to-end `install.sh` (Linux native `.tar.zst`, `.AppImage`, simulated macOS `.app`
with stock `bsdtar`) and `install.ps1` contracts. Inside a prepared Rune checkout, run
`bash packages/desktop/scripts/guardrails.sh` (14 upstream architectural guardrails) and
`cargo test` for `markov_home`, `markov_embed`, `markov-import`, and `seed/markov.rs`.
Three-platform x64 installer builds and post-install smoke checks run on demand or on
release tags via `.github/workflows/desktop-rune.yml`.

For human acceptance, repeat the handoff with two accounts, your own model, and a
deliberately disconnected server. Compare the published excerpt with your private
conversation, inspect result attribution and unknowns, then open a figure in an
exploration's Research tab. Real scientific/facility acceptance remains tracked in
[#38](https://github.com/cshjin/markov/issues/38); heterogeneous OS and deployment
acceptance remains in [#39](https://github.com/cshjin/markov/issues/39). Live Windows x64
Rune verification (Research Studio CEF embed, Settings, personal service) is recorded in
[#116](https://github.com/cshjin/markov/issues/116); interactive remote-engine switching
UI, Apple Developer ID notarization, and Authenticode code signing remain follow-ups.

## Verified reference behavior

Official V2 [CLI documentation](https://opencode.ai/v2/docs/cli) describes automatic
local background-service discovery, `--standalone` private servers and explicit
`--server` connections. The [web guide](https://opencode.ai/v2/docs/cli/web) documents
pairing and remote access; it identifies one server password, not per-project
multi-user authorization.

In OpenCode **v2.6.7** Rust/Rune, bundled plugins declare explicit capabilities in
`plugin.toml` (contract `1.23`), split logic between an isolated app-half (`init.js` /
`app.js`) and UI window-half, store secrets via the host `Secrets` service, spawn
supervised sidecars via `Process`, and host private web views via `Embeds` with
MarkovStudio's host-only per-origin `originAuthRef` policy (`markov_embed.rs` /
`markov_auth.rs`). The pinned source was checked alongside these contracts.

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

### Upgrading from Electron (`v2.2.5` / `v2.4.2` / `v2.5.1`) and rollback

The previous Electron preview release is `v0.2.0a5-windows-preview.1` (`383375c`,
bundling the `2.2.5` engine); the earlier browser/CLI preview remains at `3f68425` on
`studio/v0.2`. Before launching a Rust/Rune (`v2.6.7`) build on an existing `~/.markov`
(`%USERPROFILE%\.markov` on Windows):

1. **Drain pending agent outbox deliveries first**: Electron `safeStorage` runner tokens
   cannot be decrypted by Rune's OS keyring (`Secrets`). Deliver any unarchived results
   on Electron before upgrading; migrated receipts lacking valid runner credentials need
   hub reconciliation and **Archive** in **Settings → MarkovStudio** before re-enrolling.
2. **Back up `~/.markov` cleanly**: turn off **Settings → General → Keep running in the
   background** and quit MarkovStudio completely (or stop the engine / run
   `sqlite3 ... ".backup ..."` on `engine/data/opencode/opencode.db`) so SQLite is not
   copied while live.
3. **Expect forward-only and destructive engine migrations**: upgrading through `2.4.2`,
   `2.5.1`, and `2.6.7` runs forward-only SQLite migrations, including upstream's
   destructive `20261220221803_clear_env_secret` (`DELETE FROM env_secret;`). Earlier
   engines may not reopen the migrated engine database.
4. **Re-sign into team servers**: `seed/markov.rs` preserves session links, locations,
   and pending outbox receipts from `drafts.sqlite` (leaving `drafts.sqlite` unmodified)
   while stripping stored `encryptedCredential` values, so each team server requires a
   fresh device sign-in in **Settings → MarkovStudio**.
5. **Rolling back**: if rolling back to an earlier Electron build, move the upgraded
   `MARKOV_HOME` aside first and restore your pre-upgrade backup rather than starting an
   older engine against the migrated database.
