# OpenCode Rust/Rune desktop migration: architecture comparison, capability mapping, and phased plan

Status: proposed (stay on Electron `v2.5.1` until decision triggers are met). Tracked in
[#76](https://github.com/cshjin/markov/issues/76). This record extends
[ADR 0006](0006-opencode-native-workbench.md) and leaves Markov's server authorization,
publication, and stateless generation contracts unchanged.

MarkovStudio currently ships as a downstream distribution of OpenCode **v2.5.1**
(`d98c6c183c72d0f9aa66108721b2a27c04936df2`), composed over the Electron/SolidJS desktop
and the experimental `@opencode/plugin/gui` SDK. Starting at **v2.6.0**, upstream
replaced the Electron/SolidJS desktop with a Rust desktop built on
[Rune](https://github.com/anomalyco/rune) and a CommonJS JavaScript plugin runtime
(Psychoscript). Every comparison and symbol below is verified directly against upstream
`v2.5.1` and `v2.6.7` (`e78283a2217c8c7501c5b45a4687ab1781f8e8c2`).

Moving MarkovStudio onto `v2.6.0+` is an architectural port rather than a version bump:
38 of 41 anchored file entries and both locale rebrand rules in `desktop/overlay.json`
target deleted paths (the remaining 3 `packages/ui` entries are no longer consumed by the
desktop), the Electron/SolidJS GUI SDK exports were deleted, and several MarkovStudio
security and product boundaries have no pure-plugin equivalent in Rune's `1.23` contract.

## Decision

**Stay on the pinned Electron `v2.5.1` line for now, and defer executing the Rust/Rune
port until a concrete trigger below fires.**

`v2.5.1` already enforces every MarkovStudio boundary — isolated `~/.markov` home,
origin-bound `/v1/` workspace authorization, main-process-only credentials, supervised
`markov-core` sidecar, stateless `POST /api/experimental/generate/text` worker with a
durable outbox, and safe third-party project import — with automated contract, native
transport, and packaged smoke checks passing on Linux x64 and Windows x64. Porting to
Rune `v2.6.7` today would replace a small TypeScript overlay with a Rust host patch set,
a CEF sidecar packaging problem, and a heavier multi-OS Rust CI pipeline while the
upstream plugin contract is still published under `gui-experimental` and moving rapidly
(`1.14` through `1.23`).

### Decision triggers

Execute the phased migration plan below (starting with Phase 0) when **any** of these
triggers occurs:

- **Security or engine defect on `< v2.6.0`.** An unpatched vulnerability in Electron
  `44.9.1` or the OpenCode `v2.5.1` engine lacks a backport below `v2.6.0`, or a
  provider, model, or protocol fix needed by researchers lands only on `v2.6.x+` and
  requires matching desktop support.
- **Cross-OS acceptance of `v2.5.1` completes with Electron blockers.** Windows x64
  ([#48](https://github.com/cshjin/markov/issues/48)) and macOS
  ([#39](https://github.com/cshjin/markov/issues/39)) trials finish, and Electron's
  memory footprint, startup latency, or upstream signing/packaging drift outweighs the
  cost of maintaining a Rust/Rune + CEF build matrix.
- **Psychoscript contract maturity.** Upstream moves the Rune plugin surface past
  `gui-experimental` or adds native `Embeds` support for origin-bound request headers and
  off-origin navigation callbacks, shrinking MarkovStudio's Rust patch surface.
- **Upstream engine divergence.** OpenCode stops issuing `< v2.6.0` compatibility fixes
  while scientific trials need newer engine capabilities (`v2.6.x` providers or database
  features).

Stay on `v2.5.1` while none of those triggers fire, `uv run python scripts/versions.py --upstream`
confirms no newer compatible Electron-line release exists below `v2.6.0`, and project
effort is better spent on scientific and facility validation
([#38](https://github.com/cshjin/markov/issues/38)) than on a shell rewrite.

## Architecture comparison: Electron `v2.5.1` vs. Rust/Rune `v2.6.7`

| Dimension | Electron line (`v2.5.1`, `d98c6c183c72`) | Rust/Rune line (`v2.6.7`, `e78283a2217c`) |
| --- | --- | --- |
| Desktop shell | Electron `44.9.1` + SolidJS `1.9.17` + `electron-vite` + `electron-builder` | 76-member Rust Cargo workspace (`edition = "2024"`, `rust-toolchain.toml` `1.99.1`) over `anomalyco/rune` (`591bc516d500`), GPU-rendered (Metal / DX12 / Vulkan) |
| Workspace layout | `packages/desktop/src/{main,preload,renderer}`, `packages/app`, `packages/gui-plugins`, `packages/ui` | Four-tier `packages/desktop`: Tier 1 `plugins/` (Psychoscript JS), Tier 2 `features/` (39 decoupled `opencode-feature-*` crates), Tier 3 `crates/` (32 workspace crates), Tier 4 `apps/` (5 workspace members: `desktop`, `desktop-thin`, `desktop-library`, `installer`, `web`), plus 4 excluded manifests (`apps/browser-engine`, `apps/office-engine`, `crates/office-preview`, `tools/terminal-wasm`) |
| Deleted packages | — | `packages/app`, `packages/gui-plugins`, `packages/lab`, `packages/patchmark`, `packages/session-ui` deleted in `v2.6.7` |
| `@opencode/plugin` GUI exports | `./gui`, `./gui/main`, `./gui/host`, `./gui/builtin`, `./gui/file`, `./gui/review`, `./gui/browser`, `./gui/updater`, `./gui/vite` (peer deps on `electron`, `vite`, `vite-plugin-solid`) | All `./gui*` runtime exports deleted; replaced by `./gui-experimental/tsconfig.json`, `./gui-experimental/plugin.schema.json`, `./gui-experimental/opencode.d.ts`, `./gui-experimental/types/*` (synced by `packages/plugin/script/sync-gui-types.ts` from `packages/desktop/plugins/`) |
| Plugin contract & runtime | TypeScript/SolidJS ESM + Effect `Schema` IPC (`Ipc.define`), CSS via `Style` | `crates/opencode-plugin-spec/contract.json` **contract `1.23`**: CommonJS `.js` folder (`plugin.toml`, `init.js` window half via `plugin.defineWindow`, optional `app.js` app half via `plugin.defineApp`), embedded and precompiled to `.psbc` bytecode by `apps/desktop/build.rs` (`embed_plugins.rs`), declarative GPU `ui.*` nodes + `SemanticToken` colors (no DOM or CSS) |
| Plugin privileges | Main-process Node/Electron APIs available directly to built-in plugins | 14 declarative `Capability` flags in `plugin.toml` (`process`, `network`, `workspace-write`, `terminal`, `server-write`, `servers`, `secrets`, `embeds`, `windows`, `microphone`, `clipboard-read`, `power`, `server-rpc`, `shaders`); `Tier::User`/`Tier::Package` are default-deny with SHA-256 trust prompts, `Tier::Bundled` receives `CapabilitySet::ALL` |
| Embedded web view | Built-in Electron `WebContentsView` + in-memory `session.fromPartition` + `onBeforeSendHeaders` + `embed-preload.ts` | On-demand out-of-process CEF `=158.1.0` sidecar (`apps/browser-engine`, `ENGINE_REVISION = 76`, ~128–142 MB), accessed via `Embeds` + `ui.embed` (`ContextKind::Private`) |
| Desktop profile DB | `<home>/desktop/drafts.sqlite` (Drizzle `state`/`document`/`blob` tables) | `<data>/opencode.sqlite` (`crates/opencode-storage`, bundled `rusqlite` + mmap draft journal + write-behind writer + read-only `drafts.sqlite` seeder) |
| Bundled engine CLI | `packages/cli` built from source with Bun `1.4.4`; `packages/util/src/global-roots.ts` patched for `MARKOV_ENGINE_ROOT` | **Unchanged:** `packages/cli` still built with Bun `1.4.4` and bundled as `opencode-cli`; `packages/util/src/global-roots.ts` is byte-for-byte identical |
| Stateless generation API | `POST /api/experimental/generate/text` (`opencode-v2.2.5/stateless-generation`) | **Unchanged:** `textContract` in `packages/protocol/src/groups/generate.ts` is byte-for-byte identical (`{ prompt, model? } -> { data: { text } }`) |
| Automated tests upstream | Vitest/Bun tests in `packages/desktop` and `packages/app` | `packages/desktop` enforces **zero automated tests** by policy (`scripts/arch-check.sh` Rule 7 forbids `#[test]` and `tests/` inside `packages/desktop`); verification relies on headless `--snap`, `--tree`, `--script`, and `crates/rune-drive` (`OPENCODE_DRIVE`) |
| Downstream overlay impact | 41 path-replacement entries + 2 locale rebrand rules in `desktop/overlay.json`, 132 files in `desktop/upstream/` | 38 of 41 `desktop/overlay.json` path entries and both locale rebrand rules target deleted files (the 3 surviving `packages/ui` entries are unused by the Rust desktop); of 132 `desktop/upstream/` files, only `packages/util/src/global-roots.ts` (for `packages/cli`) and `packages/identity/*` remain relevant to the desktop build |

## Capability mapping onto Rune's contract (`1.23`)

| MarkovStudio capability | Electron `v2.5.1` implementation | Verified Rune `v2.6.7` equivalent | Port status |
| --- | --- | --- | --- |
| Main/window IPC & UI surfaces | `Ipc.define` (`Studio`), `ctx.provide`/`ctx.main`, SolidJS `Panel`/`SettingsPage`/`Slot`/`TitlebarItem`/`Command`/`MenuItem` | `app.js` (`plugin.defineApp`) + `init.js` (`plugin.defineWindow`), `Contracts.Provide`/`Use`, `ctx.AddPanel`/`AddSettingsPage`/`AddSlot` (`window.bottom`, `session.header`)/`AddTitlebarItem`/`AddCommand`/`AddMenuItem` + `ui.*` | **Maps cleanly** (rewrite SolidJS + CSS to `ui.*` + `view.Memo`) |
| Encrypted credential isolation | Electron `safeStorage` (refusing Linux `basic_text` -> memory-only) | `Secrets` (`Available`, `GetAsync`, `SetAsync`, `DeleteAsync`, `capabilities = ["secrets"]`) over `rune::credentials::Credentials::system()` | **Maps cleanly** (per-secret keys <= 2,560 B; keep memory-only fallback) |
| Isolated Research Studio web view | `WebContentsView` + partition + `onBeforeSendHeaders` (`/v1/` origin-bound Bearer) + `will-navigate` + `embed-preload.ts` | `Embeds` + `ui.embed` (`ContextKind::Private` ephemeral `CefRequestContext`) + `PostMessage`/`Embeds.Message` | **Genuine gaps:** no request-header hook, no off-origin `will-navigate`/popup hook, lazy CEF download, async bridge injection |
| Attach evidence to private draft | `screen.composer.attach({ type: "note", subject, comment, icon, ... })` | `Composer.AttachNote({ text, title, href, origin })` | **Partial:** no separate JSON `subject` or custom `icon` field |
| Personal local research sidecar | `personal.ts` `child_process.spawn` (12-key env allowlist, `windowsHide`, stdio `markov.desktop/1`, stdin EOF stop) | `Process.Spawn({ keepStdin: true, detached: false })`, `handle.Output`, `handle.Write("", true)` + `App.BeforeQuit` + Win32 Job Object | **Partial:** needs narrow Rust `resolve_program` entry for bundled `markov-core` path, `MARKOV_HOME`, and allowlisted `base_env` |
| `MARKOV_HOME`, `MARKOV_ENGINE_ROOT`, branding, scheme, About, i18n | `desktop/overlay.json`, `markov-home.ts`, `markov-engine.ts`, `global-roots.ts`, `about.tsx`, TS locale rebrand | `OPENCODE_RUNE_*` build vars (`markovstudio://`, title, bundle ID) + Rust patches in `dirs.rs`, `sidecar/{mod,shell_env}.rs`, `win-install`, `features/{settings,connect,updater,history}`, `opencode-ui`, `crates/opencode-i18n/locales/` JSON rebrand, unchanged `global-roots.ts` | **Needs Rust overlay** (replaces `desktop/overlay.json`) |
| Stateless native task execution & durable outbox | `jobs.ts` (`@opencode/client` -> `POST /api/experimental/generate/text`), `HubClient`, synchronous `drafts.sqlite` outbox | `Server.RequestAsync` (host-authenticated engine calls) + `Http.FetchAsync` (Markov hubs) + `App.WriteDataFileAsync` (atomic outbox) + `Store.Value` | **Partial:** `Server.RequestAsync` clamps `timeout` to `300 s` (vs `1800 s`), no mid-flight HTTP abort, `Store` is 250 ms write-behind, no `node:crypto` SHA-256 |
| Safe third-party import scanning | `importing.ts` (`node:fs` + `node:sqlite` read-only + temp WAL copy) + `import.tsx` | No host-wide FS or SQLite API in Psychoscript; `Workspace.*` and `App.*DataFileAsync` are strictly confined; `Layout.OpenProject` always prompts | **Genuine gap:** implement as Lane B Rust crate `features/markov-import` (using workspace `rusqlite`) or `markov-core` helper + Home project-add hook |

### 1. Main-process IPC and credential isolation

In Electron `v2.5.1`, `desktop/src/native/contract.ts` defines the typed `Studio` IPC
contract (`Ipc.define`), `main.ts` holds all team and runner tokens in the main process
behind `safeStorage` (explicitly rejecting Linux `basic_text` in favor of memory-only
mode), and `embed-preload.ts` restricts the webview to six methods over
`markovstudio:desktop`.

In Rune `v2.6.7`, MarkovStudio splits into a single process-wide **app half** (`app.js`,
`plugin.defineApp`) and one **window half** per window (`init.js`, `plugin.defineWindow`),
communicating through `Contracts.Provide("markovstudio.bridge", api)` and
`Contracts.Use("markovstudio.bridge")` (`apps/desktop/src/plugin_host/services/store.rs`).
Values crossing `invoke_contract_in_vm` are copy-isolated `Data` values, so bearer and
runner tokens retained inside `app.js` closures never enter `init.js`, UI node trees,
`Embeds`, or private session prompts. Production builds disable `Console.Eval`
(`store.rs:183`, allowed only on `local` and `beta` channels).

Encrypted persistence moves from Electron `safeStorage` to the `Secrets` service
(`capabilities = ["secrets"]`, `crates/opencode-plugin-runtime/src/secrets.rs`), which
wraps `rune::credentials::Credentials::system()`:

- macOS Keychain via Security.framework (no subprocess);
- Windows Credential Manager (`CredReadW` / `CredWriteW` / `CredDeleteW`);
- Linux freedesktop Secret Service over session D-Bus (checked via
  `DBUS_SESSION_BUS_ADDRESS` or `$XDG_RUNTIME_DIR/bus`, no `secret-tool`);
- Headless runs (`RUNE_CREDENTIALS=memory` or `rune::is_headless()`) use an isolated
  process-local in-memory store.

`Secrets` is fail-closed (never falls back to plaintext files), namespaces entries under
`opencode.plugin.<id>/<key>`, and zeroizes Rust buffers on drop via `rune::edit::Wiped`.
Two design adjustments are required:

1. **Key/value layout:** `Secrets` enforces keys matching `[A-Za-z0-9._-]` (1–128 bytes,
   no leading `-`, no `..`, no `/`) and caps values at **2,560 bytes** (`MAX_SECRET_BYTES`,
   matching Windows `CRED_MAX_CREDENTIAL_BLOB_SIZE`). Connection and runner metadata stay
   in `Store.Value`, while each bearer/runner token moves to its own secret key (such as
   `conn.<id>` and `runner.<sha256-prefix>`) rather than an `encryptedCredential` field in
   `Store`.
2. **Linux fail-closed fallback & half discipline:** When `Secrets.Available()` is
   `false` (for example on Linux without a session D-Bus Secret Service), `app.js` keeps
   tokens in a process-local `Map`, surfaces the `memoryAuth` banner, and preserves the
   `RESULT_RECONCILIATION_REQUIRED` safeguard for unconfirmed outbox deliveries on restart.
   Because `Secrets` is callable from both halves in contract `1.23`, keeping all secret
   reads and writes inside `app.js` is enforced by plugin structure and code review; the
   embedded Research Studio page itself runs in a separate CEF process with no access to
   `Secrets`, `Store`, or `Contracts`.

### 2. Isolated Research Studio web view and composer bridge

In Electron `v2.5.1`, `main.ts` creates a `WebContentsView` inside a non-persistent
per-connection partition (`session.fromPartition("markovstudio-" + connection)`), denies
all web permission prompts, attaches `Authorization: Bearer` inside
`partition.webRequest.onBeforeSendHeaders` strictly when `target.origin === client.origin`
and `target.pathname.startsWith("/v1/")` (`http.ts:46-52`), intercepts off-origin
`will-navigate` and `setWindowOpenHandler` to call `shell.openExternal`, and injects
`embed-preload.ts` before page scripts.

In Rune `v2.6.7`, `Embeds` (`capabilities = ["embeds"]`, window half only) and the native
node `ui.embed` (`apps/desktop/src/plugin_host/native/embeds/`) back each embed with an
out-of-process CEF tab created under `ContextKind::Private`
(`apps/browser-engine/src/context/isolated.rs`): empty `cache_path`,
`persist_session_cookies: 0`, `file://` and `chrome-extension://` blocked in every frame,
pop-ups suppressed (`on_before_popup` returns `1`), and full isolation from the user's
browser profile, cookies, history, and extensions. Bidirectional messaging uses
`Embeds.PostMessage(id, payload)` (dispatching an `opencode:message` `CustomEvent`) and
`window.opencode.postMessage(payload)` (received on `Embeds.Message`, capped at 1 MiB,
routed only to the owning plugin VM).

Four **genuine gaps** prevent using `Embeds` unmodified for MarkovStudio:

1. **No origin-bound request header injection (`onBeforeSendHeaders`).**
   `EmbedCreateOptions` (`packages/desktop/plugins/opencode.d.ts:11284`) accepts only
   `url`, `html`, `title`, `width`, `height`, `backgroundColor`, and `css`; neither
   `Embeds` nor `HostMsg::OpenTab` (`crates/browser-pane/src/protocol/host.rs`) can attach
   origin-bound `Authorization` headers to `/v1/` requests. Injecting tokens into URL
   queries, `localStorage`, or JS-readable cookies via `Embeds.EvalAsync` would break
   MarkovStudio's credential boundary by exposing the bearer token to webview scripts.
   Closing this gap requires choosing between two host mechanisms in Phase 0:
   - **Option A (CEF resource-handler patch — preferred if MarkovStudio builds its own
     browser engine):** Extend `OpenTab` / `apps/browser-engine` with an optional
     `origin_auth: { origin, path_prefix, header_name, header_value }` rule applied inside
     `CefResourceRequestHandler::on_before_resource_load` (strictly matching
     `origin` + `"/v1/"`, never readable from JS, never forwarded on cross-origin
     redirects).
   - **Option B (owned loopback auth gateway — zero CEF fork):** Run a narrow loopback
     HTTP reverse proxy (`127.0.0.1:0`, inside the Rust host or `markov-core`) per active
     location that issues a short-lived `HttpOnly; SameSite=Strict` cookie for its own
     loopback origin and attaches `Authorization: Bearer` strictly on upstream `/v1/`
     requests to the configured Markov server. This keeps upstream `opencode-browser-engine`
     untouched, at the cost of proxying HTTPS/SSE streams locally and rewriting origin
     checks.
2. **No `will-navigate` or popup external-link hook.**
   `embeds/machine/transition.rs` only enforces the scheme policy (`https://` or loopback
   `http://`); clicking an external `https://` link inside an embed navigates the embed
   itself to that third-party site, and `on_before_popup` drops target URLs without
   notifying the plugin. To preserve MarkovStudio's rule that external links open in the
   system browser and never share the workspace view, Option A adds an `allowed_origin`
   guard in `apps/browser-engine/src/handlers/request.rs::on_before_browse` and
   `prompts.rs::on_before_popup` that cancels off-origin navigations and emits an event
   routed to `System.OpenExternal` (under Option B, the loopback proxy refuses non-Markov
   hosts and the web app routes external links through `openExternal` over `PostMessage`).
   In both designs, the plugin also verifies `Embeds.State(id).url` matches the embed's
   expected origin before acting on `Embeds.Message`.
3. **CEF sidecar delivery and offline self-containment.**
   Upstream Rune intentionally ships with zero Chromium at startup and downloads
   `opencode-browser-engine` (~128–142 MB, CEF `=158.1.0`, `ENGINE_REVISION = 76`) on
   demand from `https://opencode.ai/update/api/latest/browser-engine/opencode`, verified
   against Anomaly's Windows Authenticode publisher, Apple Team ID `5NZ4Q7NXJ4`, or
   compile-time Linux `sha256:` pins (`crates/browser-pane/src/source.rs`). Because
   MarkovStudio opens the Research Studio panel on first use and disables upstream
   update/download dependencies, MarkovStudio must bundle `opencode-browser-engine` inside
   its own distribution (loading it from an app-relative directory or `file:` index) — and
   under Option A, MarkovStudio must compile and sign/pin its own patched engine binary.
4. **Async bridge readiness and `Composer.AttachNote` shape.**
   Unlike Electron's pre-script `embed-preload.ts`, Rune installs
   `window.opencode.postMessage` via CDP `Runtime.evaluate` (`BRIDGE_INSTALL_JS` in
   `embeds/bridge.rs:181`) only *after* `EmbedPhase::Ready`. `web/src/desktop.ts` currently
   reads `window.markovDesktop` synchronously at module load (`web/src/desktop.ts:32`);
   porting it requires an async correlation-ID transport over `window.opencode.postMessage`
   / `opencode:message` that detects readiness lazily (for example listening for a host
   `markov:ready` event). For **Use in my session**, Electron's
   `screen.composer.attach({ type: "note", subject: JSON.stringify(...), comment, icon })`
   maps to `Composer.AttachNote({ text, title, href, origin })`
   (`apps/desktop/src/plugin_host/services/composer_state.rs:415-446`), which derives
   `subject` from `title`/`href`/`origin` and has no separate structured JSON `subject` or
   `icon` field; the published provenance reference therefore goes into `text` alongside
   `title` and `href` (or `ComposerNoteAttachmentSpec` is extended in the Rust overlay).

### 3. Owned personal local research sidecar (`markov-core`)

In Electron `v2.5.1`, `desktop/src/native/personal.ts` spawns the frozen PyInstaller
`markov-core` binary (or dev `MARKOV_DESKTOP_BACKEND_COMMAND`) via Node `child_process`
with a 12-key environment allowlist, `windowsHide: true`, and piped stdio; reads a single
bounded (`<= 8192` bytes) `markov.desktop/1` JSON line on stdout; asserts `http://127.0.0.1`;
and shuts the service down cleanly by closing `stdin` (EOF wakes `watch_parent()` in
`src/markov/desktop_service.py`, which exits uvicorn and revokes the temporary credential).
The OS single-owner lock (`service.lock` via `fcntl.flock` / `msvcrt.locking`) and
`identity.json` validation live entirely inside `src/markov/desktop_service.py` and need
no change.

In Rune `v2.6.7`, `app.js` supervises `markov-core` via `Process.Spawn`
(`capabilities = ["process"]`, `crates/opencode-plugin-runtime/src/process/`):

- `keepStdin: true, detached: false, encoding: "utf8"` pipes stdin/stdout/stderr and keeps
  stdin open.
- On Windows, `Process.Spawn` sets `CREATE_NO_WINDOW` (`windowsHide`) and assigns every
  non-detached child to an anonymous Win32 Job Object with
  `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (`process/mod.rs:730`) — strictly stronger crash
  cleanup than Electron's `child_process`.
- `handle.Output.Connect((stream, chunk) => ...)` accumulates the stdout readiness line up
  to `\n` (enforcing the 8,192-byte cap and `http://127.0.0.1` check).
- `handle.Write("", true)` sends zero bytes and drops `ctl.stdin` (`process/mod.rs:216-228`),
  closing the child's stdin pipe for clean EOF shutdown and credential revocation; hooking
  both `App.BeforeQuit` and `ctx.Disposing` closes stdin before `Procs::reap` escalates to
  `SIGTERM` / `TerminateProcess`.

Two narrow host gaps remain, both solvable in one place:

1. **Executable path & `MARKOV_HOME` discovery.** Psychoscript's `App` service
   (`apps/desktop/src/plugin_host/services/app.rs:191-300`) exposes `PluginDataDir()`,
   `TempDir()`, `CliCommand()`, and `Arg(name)`, but not `process.resourcesPath` or
   `process.env`.
2. **Environment allowlist.** `ProcessSpec.env` only merges onto `base_env` (Unix login
   shell env from `resolve_program` or full inherited process env on Windows); JS cannot
   clear inherited secrets such as `OPENAI_API_KEY`.

Adding a `"markov-core"` branch to
`apps/desktop/src/plugin_host/services/process.rs::resolve_program` (mirroring the
existing bare `"opencode"` resolver) solves both cleanly: the Rust host resolves the
bundled `markov-core` binary beside the executable (or dev `MARKOV_DESKTOP_BACKEND_COMMAND`),
passes `--data-dir <MARKOV_HOME>/personal`, and supplies `base_env: Some(allowlisted)`
matching the exact 12-key allowlist from `personal.ts`.

### 4. `MARKOV_HOME`, `MARKOV_ENGINE_ROOT`, branding, scheme, About, and `opencode-i18n`

Upstream Rune `v2.6.7` already exposes compile-time product identity knobs across
`apps/desktop/build.rs`, `apps/desktop/src/workspace/lifecycle/launch/boot.rs`,
`crates/win-install/src/product.rs`, `apps/desktop/scripts/package-linux.sh`,
`apps/desktop/scripts/build-app.sh`, and `apps/installer/scripts/package.ps1`:

- `OPENCODE_RUNE_WINDOW_TITLE="MarkovStudio"` and `OPENCODE_RUNE_APP_NAME="MarkovStudio"`;
- `OPENCODE_RUNE_BUNDLE_ID="org.markovstudio.desktop"` (`.dev` for dev builds);
- `OPENCODE_RUNE_URL_SCHEME="markovstudio"` (registers `markovstudio://` in Linux
  `.desktop`, macOS `Info.plist`, and Windows registry without claiming `opencode://`);
- `OPENCODE_RUNE_VERSION` and `OPENCODE_RUNE_BUILD_CHANNEL`.

Everything else currently in `desktop/overlay.json` moves to a focused Rust overlay
applied by `scripts/prepare_opencode.py`:

- **`MARKOV_HOME` isolation:** Patch `apps/desktop/src/workspace/system/dirs.rs` (which
  hardcodes `APP_ID = "rune-opencode"`, `engine()` -> `co.anomaly.opencode`, and
  `official()` -> `ai.opencode.desktop*`) so MarkovStudio roots desktop data in
  `<home>/desktop/`, personal state in `<home>/personal/`, imports in `<home>/imports/`,
  and CEF caches under `<home>/desktop/browser-engine/`, and NEVER reads or seeds from
  `ai.opencode.desktop*`. Patch `FAMILY` in `crates/win-install/src/product.rs` to
  `"org.markovstudio.desktop"` so `boot::instance_id()` never shares OpenCode's
  single-instance namespace. (Do not rely on `RUNE_DIRS_ROOT` in production, as upstream
  code treats `RUNE_DIRS_ROOT` as an isolated test/harness run.)
- **`MARKOV_ENGINE_ROOT`, free port, and shell-env sanitizer:** `packages/util/src/global-roots.ts`
  is unchanged in `v2.6.7`, so the engine-side `MARKOV_ENGINE_ROOT` patch carries over
  verbatim. The desktop-side patches (`markov-engine.ts`, `background-service.ts`,
  `sidecar-probe.ts`, `environment.ts`) move directly to
  `apps/desktop/src/workspace/servers/sidecar/mod.rs` (`registration_file`,
  `ensure_service`, `probe_initial`) and `shell_env.rs` (`service_env`,
  `apply_unix_shell_env`): preserving `OPENCODE_CONFIG*` / `OPENCODE_DB` under
  `MARKOV_IMPORT_*`, deleting them from the spawned engine env, allocating a free loopback
  port in `<home>/engine/config/opencode/service.json`, and injecting `MARKOV_ENGINE_ROOT`,
  `OPENCODE_CONFIG_DIR`, and `OPENCODE_DB` into the bundled `opencode-cli` process only.
- **Updater disabling:** Patch `features/updater/src/config.rs` / `host.rs` to force
  `UpdaterPhase::Disabled` unconditionally (removing `https://opencode.ai/update` feed
  defaults rather than relying on `OPENCODE_DISABLE_AUTOUPDATE`).
- **About dialog, provider de-promotion, links, theme, and icons:**
  - Replace `features/settings/src/pages/about.rs` with MarkovStudio's version, data home,
    OpenCode engine version, MIT attribution, and Third-Party Notices trigger.
  - Remove `"opencode-go"` / `"opencode"` priority and `dialog.provider.tag.recommended`
    badges in `features/connect/src/view.rs` (`POPULAR`),
    `features/settings/src/pages/models.rs` (`POPULAR`), and
    `features/settings/src/pages/providers/view.rs`; suppress Go free-limit upsells in
    `features/history/src/rewind/limit_recall.rs`; repoint docs/help links in
    `features/settings/src/pages/{appearance,console_link}.rs`; omit the `install_cli`
    menu action.
  - Replace default `oc-2` palette tokens in `crates/opencode-ui/src/{themes,palette}.rs`
    and `apps/desktop/assets/themes.json`, replace brand icons under
    `apps/desktop/assets/icon-{prod,dev}/` and `packages/identity/*`, and disable the
    upstream wordmark Easter egg (`features/egg`).
- **`opencode-i18n` locale patching:** Replaces `desktop/overlay.json`'s TS regex rules.
  `crates/opencode-i18n/locales/` contains **256 JSON files** across **64 locales** and
  **4 layers** (`fill`, `official`, `intl`, `rune`, indexed by `locales.json`), compiled
  at build time by `crates/opencode-i18n/build.rs` with key validation (`t!` and
  `scripts/tables-check.sh`), alongside `plugins/<id>/locales/*.json` compiled by
  `embed_plugins.rs`. Applying rebrand rules over JSON key/value maps in
  `prepare_opencode.py` (with explicit key exclusions and pinned replacement counts) is
  more deterministic than line-scanning TypeScript object literals.

### 5. Stateless native task execution and durable outbox

`POST /api/experimental/generate/text` is unchanged in `v2.6.7`
(`packages/protocol/src/groups/generate.ts:26-47`), so Markov's server protocol
`opencode-v2.2.5/stateless-generation` and its frozen-prompt isolation guarantees remain
intact.

- **Markov hub traffic (`Http.FetchAsync`):** `Http.FetchAsync`
  (`capabilities = ["network"]`, `apps/desktop/src/plugin_host/services/net/http.rs`) runs
  pooled, cookie-free `ureq` requests off the UI thread with loopback proxy bypass,
  custom `Authorization: Bearer` headers, 16 MiB text / 64 MiB binary limits, and
  configurable timeouts (`0.1..3600` s). **Caveat to verify in Phase 0:** Electron's
  `HubClient` sets `redirect: "error"` (`http.ts:86`) so an unexpected 3xx never forwards
  bearer credentials; `net/http.rs` must be checked (and patched if needed) to avoid
  following cross-origin redirects with `Authorization` headers.
- **OpenCode engine traffic (`Server.RequestAsync`):** Unlike Electron, where `jobs.ts`
  called `ctx.serverEndpoints.get(id)` to receive raw headers and instantiate
  `@opencode/client`, Rune's `Servers.Endpoint` never exposes engine credentials. Instead,
  `Server.RequestAsync(method, path, body, { server, timeout })`
  (`capabilities = ["server-write"]`) routes `GET /api/info`, `GET /api/model/default`,
  and `POST /api/experimental/generate/text` to `server: "local"` or any remote
  `ServerInfo.key` through `opencode_kit::client::Server::plugin_request`
  (`crates/opencode-kit/src/integration.rs:373`), attaching engine credentials inside Rust
  while stripping any plugin-supplied `Authorization` header.
- **Three concrete gaps in `Server.RequestAsync` / Psychoscript for `jobs.ts`:**
  1. **300-second timeout clamp:** `apps/desktop/src/plugin_host/services/net/mod.rs:131`
     clamps `ServerRequestOptions.timeout` to `1.0..=300.0` seconds, whereas Markov's
     `Claim.native_runtime.max_duration_seconds` allows up to **1,800 seconds**. (Upstream
     only special-cases `/api/session/*/generate` as untimed in `integration.rs:449`.) The
     Rust overlay must raise the ceiling for `POST /api/experimental/generate/text` (or
     general `ServerRequestOptions.timeout`) to `1800.0` s.
  2. **No mid-flight socket abort:** Cancelling a Psychoscript task via `task.cancel`
     drops its `Completer` (preventing stale delivery), but does not cancel the blocking
     `ureq` request already running on a worker thread. Lease cancellation and heartbeat
     failure still stop result upload and report `/cancelled` immediately; stopping the
     upstream provider call early requires either a cancellable request handle in the Rust
     overlay or bounded request timeouts.
  3. **Prompt SHA-256 verification:** Psychoscript lacks `node:crypto`. Checking
     `sha256(runtime.prompt) === runtime.prompt_sha256` (up to 1 MiB) uses either a small
     pure-JS SHA-256 module bundled in `app.js` or a tiny host binding over workspace
     `rune-sha`.
- **Durable outbox (`Store` + `App.WriteDataFileAsync`):** `Store.Value("research", ...)`
  persists plugin JSON into `<home>/desktop/opencode.sqlite`, shared across `app.js` and
  all windows. However, `Store.Value.Set` is **write-behind coalesced** (flushed to SQLite
  within ~250 ms, and synchronously on hide/close/quit — `api.md:221`,
  `apps/desktop/src/workspace/lifecycle/storage.rs`). To preserve Markov's "save completed
  model output to disk *before* any upload; never regenerate after a crash" invariant
  without a 250 ms crash window, `app.js` persists each pending receipt atomically via
  `await App.WriteDataFileAsync("outbox/<attempt_id>.json", json)` (which executes
  `write_confined_atomic` — temp file + rename — inside `<data>/plugin-data/markovstudio`
  under a 64 MiB serialized quota, settling its Promise only after the write completes;
  `apps/desktop/src/plugin_host/services/app/data_fs.rs`), keeping `Store.Value` for UI
  state and metadata (or adding a `storage::flush_confirmed` host hook).

### 6. Safe third-party import scanning (`importing.ts`)

In Electron `v2.5.1`, `desktop/src/native/importing.ts` runs in the Node main process with
`node:fs` and `node:sqlite` (`DatabaseSync` read-only plus temp-copy WAL fallback) to scan
OpenCode (`$XDG_CONFIG_HOME/opencode/opencode.json(c)` and `$XDG_DATA_HOME/opencode/*.db`),
Claude Code (`~/.claude.json` and `~/.claude/projects`), and Antigravity
(`~/.gemini/antigravity-cli/conversation_summaries.db` and `~/.gemini/projects.json`),
back up and copy `opencode.json(c)` into `<home>/engine/config/opencode/`, reload the
local engine, and append to `<home>/imports/imports.jsonl`. Only project names, folders,
and OpenCode configuration are read; conversations and credentials are never imported.

**Genuine gap:** This cannot be implemented inside a pure Psychoscript plugin.
Psychoscript exposes neither `node:fs` nor SQLite; `Workspace.*` is confined to the active
workspace root (`browser_policy::verify_within_root`), `App.*DataFileAsync` is confined
to `PluginDataDir`/`TempDir`, and `Layout.OpenProject` always opens a native picker rather
than adding a user-confirmed batch of scanned directories to Home.

Two viable implementations exist:

- **Preferred — Lane B Rust feature crate (`features/markov-import`):** Port
  `importing.ts` to pure Rust using `rusqlite` (already a workspace dependency in
  `opencode-storage`) and `serde_json`, honoring `MARKOV_IMPORT_OPENCODE_*`,
  `CLAUDE_CONFIG_DIR`, `GEMINI_HOME`, and XDG variables, with read-only SQLite + temp-copy
  WAL cleanup, backup-before-replace config writing, `imports.jsonl` logging, local engine
  reload, and direct registration into `opencode-feature-projects` (`open_project_dir`)
  from a native Rune `DialogSize::Large` dialog triggered from Home.
- **Alternative — `markov-core` CLI helper (`markov desktop-import`) + thin Rust hook:**
  Run the read-only scanner/writer in Python (stdlib `sqlite3`) via `Process.RunAsync`,
  paired with a minimal Rust host hook to add selected directories to Home without manual
  folder-picker prompts. This keeps less Rust code in the overlay, at the cost of
  maintaining a second CLI contract alongside `desktop-service`.

## Toolchain, CI, and verification requirements

### Build and packaging toolchain

Verified against `v2.6.7`'s `packages/desktop/rust-toolchain.toml`, `Cargo.toml`,
`.github/workflows/_build-desktop.yml`, `_build-engines.yml`, and
`packages/desktop/docs/releasing.md`:

| Component | Exact requirement in `v2.6.7` | Notes for MarkovStudio |
| --- | --- | --- |
| Rust & Cargo | `rustc` / `cargo` **1.99.1** (`edition = "2024"`, `clippy`, `rustfmt`); pinned `anomalyco/rune` git rev (`591bc516d500`) | Cargo 1.99 is required for workspace member `default-features = false`. `--profile release` (`lto = "fat"`, `codegen-units = 1`) takes **25–60 min** and **~10 GB RAM** per `rustc`; use `--profile release-thin` (`lto = "thin"`, `codegen-units = 16`) for CI and preview releases |
| Linux (`ubuntu-24.04`) | `clang`, `cmake`, `pkg-config`, `nasm`, `binutils`, `zstd`, `jq`, `libfontconfig1-dev`, `libxkbcommon-dev`, `libwayland-dev`, `libx11-dev`, `libxcb1-dev`, `libdbus-1-dev`, `libudev-dev`, `libssl-dev`, `rpm`, `squashfs-tools`, plus Zig C/C++ linker (`scripts/setup-linux-zig-cc.sh --glibc 2.31`) | Produces `.tar.zst`, AppImage, `.deb`, `.rpm` via `apps/desktop/scripts/package-linux.sh` |
| Windows (`windows-2025`) | MSVC (`x86_64-pc-windows-msvc`), PowerShell (`pwsh`), `cmake` + `ninja` (for CEF) | `apps/installer/scripts/package.ps1` produces thin-loader `opencode-desktop.exe` + `opencode-desktop.dll` (`apps/desktop-thin` + `apps/desktop-library`, avoiding Defender per-MiB launch scan overhead) + `i18n/` + ZIP / `.tar.zst` / setup EXE |
| macOS (`macos-26`) | Xcode / `clang`, `dsymutil`, optional `actool`, `nasm` (x64), `cmake` + `ninja` (for CEF); Developer ID signing & notarization for production | `apps/desktop/scripts/build-app.sh` produces `.app` (ad-hoc signed in dev/dry-run) |
| CEF sidecar (`apps/browser-engine`) | Excluded Cargo manifest pinning `cef = "=158.1.0"`, `cef-dll-sys = "=158.1.0"`, `ENGINE_REVISION = 76`, fetching prebuilt CEF from `anomalyco/cef-builds` (~128–142 MB); Linux adds `ninja-build`, `libnss3`, `libnspr4`, `libatk*`, `libcups2`, `libdrm2`, `libgbm1`, `libpango-1.0-0`, `libcairo2`, `libasound2t64` | Must be bundled or served from a Markov-pinned source if MarkovStudio avoids runtime downloads from `opencode.ai` |
| Engine CLI, Web, Sidecar | **Still required:** Bun **1.4.4** (`packages/cli` engine build), Node **24+** (`web/dist` build + `tsc --noEmit -p plugins/tsconfig.json`), Python **3.11+** + `uv` + PyInstaller (`markov-core` sidecar) | Switching to Rune **adds** Rust + CEF on top of Bun/Node/Python; it only removes Electron (`44.9.1`) and `electron-builder` |

### Repository scripts and CI changes

- **`scripts/prepare_opencode.py`:** Extend overlay support from Electron TS paths to the
  Rust crate patch set (`packages/desktop/{apps,crates,features}`), JSON-aware
  `crates/opencode-i18n` locale rebranding, and copying MarkovStudio's Psychoscript plugin
  into `packages/desktop/plugins/markovstudio/`.
- **`scripts/build_desktop.py`:** Replace `bun run build` + `electron-builder` in
  `packages/desktop` with `cargo build --locked --profile release-thin -p opencode-desktop`
  (with `OPENCODE_RUNE_*` identity env vars), platform packagers (`package-linux.sh`,
  `apps/installer/scripts/package.ps1`, `build-app.sh`), sibling `markov-core` staging,
  and CEF sidecar staging.
- **`scripts/versions.py`:** Remove Electron pin checks (`desktop/package.json` `electron`
  devDependency, `electron` guide pattern, `about.tsx` path) and add Rust toolchain /
  Rune rev / CEF pin checks against `desktop/upstream.json`. Notably,
  `OPENCODE_COMPATIBLE_CEILING = (2, 6, 0)` in `scripts/versions.py` (`pin_problems()`
  lines 240–246 and `upstream_status()` lines 286–290) **drops automatically once
  `desktop/upstream.json` pins a release `>= v2.6.0`**: `release_key(tag) < OPENCODE_COMPATIBLE_CEILING`
  becomes `False`, `ceiling` resolves to `None`, and `--upstream` resumes tracking all
  newest stable `2.x` releases without a separate flag.
- **CI workflows & verification:** Replace/extend `.github/workflows/desktop-windows.yml`
  with a multi-OS matrix (`linux-x64`, `windows-x64`, and `macos-arm64` once signing is
  validated) using Cargo/sccache caching and 90–120 minute job timeouts. Because upstream
  `packages/desktop/scripts/arch-check.sh` Rule 7 forbids `#[test]` inside
  `packages/desktop/`, MarkovStudio's unit and IPC contract tests remain in Markov's own
  `desktop/test/` and `tests/`, while desktop UI smoke tests (`desktop/scripts/smoke-desktop.mjs`)
  migrate from Electron/Playwright to Rune's headless flags (`--snap`, `--tree`,
  `--script`) and `crates/rune-drive` (`OPENCODE_DRIVE` WebSocket protocol), plus packaged
  fresh-`MARKOV_HOME` startup checks.

## Database migration and rollback boundary (`~/.markov`)

Three separate SQLite databases live under `~/.markov` (`%USERPROFILE%\.markov` on
Windows), and each crosses the `v2.5.1` -> `v2.6.x` boundary differently:

| Store under `~/.markov` | `v2.5.1` -> `v2.6.7` change | Rollback behavior |
| --- | --- | --- |
| `engine/data/opencode/opencode.db` | **5 new forward-only engine migrations** added between `v2.5.1` and `v2.6.7` (`20261209191917_session_media_blobs`, `20261210063519_automation_timeout`, `20261211112203_session_asset`, `20261218030000_session_doorbell`, `20261220221803_clear_env_secret`, plus edits to `20260804233008_loose_psylocke` and `20261130201611_blob_catalog`) | **One-way.** `v2.5.1` may not open an engine database migrated by `v2.6.x`; rolling back requires restoring the pre-upgrade `~/.markov` backup |
| `desktop/drafts.sqlite` -> `desktop/opencode.sqlite` | Rune creates a new `opencode.sqlite`. Its upstream read-only seeder (`crates/opencode-storage/src/native/seed/plugins.rs`) migrates built-in upstream plugins but **does not migrate `plugin.markovstudio`**. MarkovStudio's Phase 1 overlay extends the seeder (once, recorded in `<home>/migration-rune.json`) to copy **non-secret** `connections`, `bindings`, `selected`, `runners` metadata, and `outbox` rows while leaving `drafts.sqlite` unmodified | `drafts.sqlite` stays untouched on disk, so rolling back the desktop profile does not lose `v2.5.1` state; new Rune-era bindings live only in `opencode.sqlite` |
| Credentials (`safeStorage` -> `Secrets`) | Electron `safeStorage` ciphertext stored in `drafts.sqlite` **cannot be decrypted** by Rune's `Secrets` (`rune::credentials::Credentials::system()`). Migrated team servers start as `auth_required` (one browser device sign-in per server, verified against `user.id`); runner tokens cannot be recovered across the cutover | **Pre-upgrade requirement:** drain or reconcile every unarchived `outbox` delivery on `v2.5.1` before upgrading. Any leftover outbox items remain inspectable after cutover and follow the existing **Archive after reconciliation** path |
| `personal/personal.sqlite3` & `identity.json` | Owned exclusively by `markov-core` (Alembic); unchanged by the Electron -> Rune switch | Fully compatible across rollback for the same Markov server version |

**Mandatory pre-upgrade backup contract:** Before launching a `v2.6.x` Rune build against
an existing `~/.markov`:

1. Drain or reconcile any unarchived deliveries in **Settings → Local & servers**.
2. Turn off **Settings → General → Keep running in the background** and quit MarkovStudio
   (or stop the local engine / snapshot `engine/data/opencode/opencode.db` with
   `sqlite3 ... ".backup ..."`).
3. Copy the entire `~/.markov` (`%USERPROFILE%\.markov`) directory, preserving
   `personal/identity.json`, `personal/personal.sqlite3`, `desktop/drafts.sqlite`, and
   `engine/data/opencode/opencode.db`.

## Phased migration plan

When a decision trigger fires, execute the port across five bounded pull requests:

1. **Phase 0 — Feasibility spike (time-boxed, non-shipping branch):**
   - Build `packages/desktop` (`--profile release-quick`) and `apps/browser-engine` on
     Linux x64 and Windows x64; record cold/incremental times and peak RAM.
   - Prototype and compare **Option A** (`apps/browser-engine` `on_before_resource_load` +
     `on_before_browse`/`on_before_popup` patch) vs. **Option B** (local loopback auth
     gateway) for the Research Studio embed, including `window.opencode.postMessage`
     readiness timing in `web/src/desktop.ts`.
   - Verify `Process.Spawn({ keepStdin: true })` supervision of `markov-core` (handshake,
     EOF shutdown, credential revocation, Windows Job Object teardown), `Http.FetchAsync`
     redirect behavior, `Server.RequestAsync` 1,800 s timeout patch, and
     `App.WriteDataFileAsync` atomic outbox writes.
   - **Exit gate:** Written recommendation on [#76](https://github.com/cshjin/markov/issues/76)
     selecting Option A or Option B and confirming CI runner budget.
2. **Phase 1 — Rust host isolation, branding, and `prepare_opencode.py` overlay (PR 1):**
   - Implement `MARKOV_HOME` (`dirs.rs`, `launch/boot.rs`, `win-install/src/product.rs`),
     `MARKOV_ENGINE_ROOT` + free-port + shell-env sanitizer (`sidecar/{mod,shell_env}.rs`,
     `packages/util/src/global-roots.ts`), `markov-core` resolver with allowlisted
     `base_env` (`plugin_host/services/process.rs`), chosen Phase 0 `Embeds` auth/nav
     guard, and `Server.RequestAsync` 1,800 s timeout ceiling.
   - Port branding (`OPENCODE_RUNE_*` build vars, `markovstudio://` scheme, icons, `oc-2`
     theme, `about.rs`, provider de-promotion, disabled `features/updater`,
     `crates/opencode-i18n` JSON rebrand rules).
   - Add read-only `drafts.sqlite` -> `opencode.sqlite` non-secret `plugin.markovstudio`
     seeder and `features/markov-import` (or `markov-core` import helper + Home hook).
   - Update `scripts/prepare_opencode.py` and `desktop/upstream.lock.json`; confirm
     `packages/desktop/scripts/guardrails.sh` passes.
3. **Phase 2 — Psychoscript plugin and `web/src/desktop.ts` bridge (PR 2):**
   - Implement `packages/desktop/plugins/markovstudio/` (`plugin.toml` targeting contract
     `1.23`, CommonJS `app.js` + `init.js` + `locales/{en,zh}.json`) covering personal
     service supervision, device-code sign-in + `Secrets` + memory-only fallback,
     `NativeJobs` (`POST /api/experimental/generate/text` + atomic `App.WriteDataFileAsync`
     outbox + `Store`), `Studio` side panel (`ui.embed`), `Locations` settings page,
     status bar (`window.bottom`), private-session label (`session.header`), titlebar/menu/
     commands, and `Composer.AttachNote`.
   - Extend `web/src/desktop.ts` with the Rune `PostMessage` request/response bridge.
   - Pass `tsc --noEmit -p plugins/tsconfig.json`, unit/contract tests for state/HTTP/outbox
     logic, and headless Rune UI checks (`--snap`, `--tree`, `--script` / `rune-drive`).
4. **Phase 3 — Packaging, CEF bundling, and cross-OS CI smoke (PR 3):**
   - Update `scripts/build_desktop.py` for Cargo builds, PyInstaller `markov-core`,
     `MARKOV_ENGINE_ROOT` `packages/cli` build, bundled/pinned CEF sidecar, and Linux
     (`.tar.zst`, AppImage), Windows (thin-exe/DLL portable ZIP), and optional macOS
     (`.app`/DMG) packaging.
   - Add cross-OS GitHub Actions workflows with Cargo caching and packaged fresh-`MARKOV_HOME`
     smoke tests verifying engine isolation, `markov-core` EOF cleanup, origin-bound
     embed auth, and private-session isolation during stateless generation.
5. **Phase 4 — Pin cutover, docs, and preview release (PR 4):**
   - Pin `desktop/upstream.json` to the verified `>= v2.6.x` release (automatically
     lifting `OPENCODE_COMPATIBLE_CEILING` in `scripts/versions.py`), update
     `scripts/versions.py` for the Rune pin schema, remove Electron-only files
     (`desktop/src/native/`, `desktop/packaging.config.ts`), update desktop guides,
     `AGENTS.md`, `CONTRIBUTING.md`, `docs/testing.md`, and
     `docs/adapters/runtime-capabilities.md`, and publish a preview release with the
     `~/.markov` backup and re-sign-in checklist.

## See also

- [ADR 0006](0006-opencode-native-workbench.md): pinned native OpenCode composition and
  private-context boundary.
- [ADR 0010](0010-acp-coding-agents.md): ACP coding-agent adapter (unaffected by the
  desktop shell).
- [MarkovStudio desktop guide](../opencode-desktop.md) and
  [中文使用与验收](../opencode-desktop.zh-CN.md): current `v2.5.1` Electron architecture,
  `~/.markov` layout, and release policy.

## Not decided here

- Selecting between Option A (patched CEF `apps/browser-engine`) and Option B (loopback
  auth gateway) for `Embeds` origin-bound authorization (decided by the Phase 0 spike).
- Shipping Rune's `apps/web` (`wasm32`/WebGPU) build as a MarkovStudio surface (Markov
  already ships its own React browser workspace, and `wasm32` lacks `Process`, `Embeds`,
  and `Secrets`).
- Adopting `packages/cli-rs` in place of the Bun-built `packages/cli` engine (in `v2.6.7`,
  upstream desktop releases still bundle `packages/cli`).
- Production macOS notarization, Windows Authenticode signing infrastructure, and
  MarkovStudio-hosted `ocpatch-v1` delta auto-updates.
