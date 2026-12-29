# OpenCode Rust/Rune desktop migration: architecture comparison, capability mapping, and phased plan

Status: **accepted & implemented** on OpenCode **v2.6.7** (`e78283a2217c8c7501c5b45a4687ab1781f8e8c2`,
`ENGINE_REVISION = 78`, Option A host-only per-origin `originAuthRef` CEF embed auth) across
Issue [#116](https://github.com/cshjin/markov/issues/116) (Phase 1 PR #117, Phase 2 PR #118,
Phase 3 PR #119, Phase 4 cutover). Original evaluation tracked in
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

## Decision (implemented in #116; original Phase 0 evaluation below)

**Accepted & implemented (Issue [#116](https://github.com/cshjin/markov/issues/116)):**
MarkovStudio has executed the phased Rust/Rune `v2.6.7` migration using **Option A**
(host-only per-origin `originAuthRef` CEF embed auth, `ENGINE_REVISION = 78`) and zero-ZIP
native x64 installers (`setup.exe` / `.AppImage` / `.deb` / `.dmg` + `.tar.zst`,
`scripts/install.sh`, `scripts/install.ps1`) across PR #117 (Phase 1 host patches),
PR #118 (Phase 2 Rune plugin + `web/src/desktop.ts` bridge), PR #119 (Phase 3 zero-ZIP
x64 packaging & cached CI workflow), and Phase 4 cutover.

*Historical Phase 0 evaluation (retained for audit trail):* when this ADR was first drafted,
MarkovStudio stayed on Electron `v2.5.1` until the decision triggers fired and the
Rust/Rune feasibility spike verified every isolation and credential boundary.

`v2.5.1` already enforces every MarkovStudio boundary — isolated `~/.markov` home,
origin-bound `/v1/` workspace authorization, main-process-only credentials, supervised
`markov-core` sidecar, stateless `POST /api/experimental/generate/text` worker with a
durable outbox, and safe third-party project import — backed by passing unit/IPC/HTTP
contract tests, native OpenCode transport checks, and Linux x64 packaged smoke checks (the
last full packaged Windows x64 smoke passed on `v0.2.0a5-windows-preview.1` commit
`383375c` with OpenCode `v2.2.5`; native Windows packaged verification on `v2.5.1`
remains pending under [#48](https://github.com/cshjin/markov/issues/48)). Porting to
Rune `v2.6.7` today would replace a small TypeScript overlay with a Rust host patch set,
a CEF sidecar packaging problem, and a heavier multi-OS Rust CI pipeline while the
upstream plugin contract is still published under `gui-experimental` and has already
advanced from `1.21` in `v2.6.0` to `1.23` in `v2.6.7`.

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
| `@opencode/plugin` GUI exports | `./gui`, `./gui/main`, `./gui/host`, `./gui/builtin`, `./gui/file`, `./gui/review`, `./gui/browser`, `./gui/updater`, `./gui/vite` (peer deps on `electron`, `vite`, `vite-plugin-solid`) | All `./gui*` runtime exports deleted; replaced by `./gui-experimental/opencode.d.ts`, `./gui-experimental/plugin.schema.json`, and `./gui-experimental/types/*` (synced by `packages/plugin/script/sync-gui-types.ts` from `packages/desktop/plugins/`), plus `./gui-experimental/tsconfig.json` (maintained directly in `packages/plugin/gui-experimental/`) |
| Plugin contract & runtime | TypeScript/SolidJS ESM + Effect `Schema` IPC (`Ipc.define`), CSS via `Style` | `crates/opencode-plugin-spec/contract.json` **contract `1.23`**: CommonJS `.js` folder (`plugin.toml`, `init.js` window half via `plugin.defineWindow`, optional `app.js` app half via `plugin.defineApp`), embedded and precompiled to `.psbc` bytecode by `apps/desktop/build.rs` (`embed_plugins.rs`), declarative GPU `ui.*` nodes + `SemanticToken` colors (no DOM or CSS) |
| Plugin privileges | Main-process Node/Electron APIs available directly to built-in plugins | 14 declarative `Capability` flags in `plugin.toml` (`process`, `network`, `workspace-write`, `terminal`, `server-write`, `servers`, `secrets`, `embeds`, `windows`, `microphone`, `clipboard-read`, `power`, `server-rpc`, `shaders`); `Tier::User`/`Tier::Package` are default-deny with SHA-256 trust prompts, `Tier::Bundled` receives `CapabilitySet::ALL` |
| Embedded web view | Built-in Electron `WebContentsView` + in-memory `session.fromPartition` + `onBeforeSendHeaders` + `embed-preload.ts` | On-demand out-of-process CEF `=158.1.0` sidecar (`apps/browser-engine`, `ENGINE_REVISION = 76`, ~128–142 MB), accessed via `Embeds` + `ui.embed` (`ContextKind::Private`) |
| Desktop profile DB | `<home>/desktop/drafts.sqlite` (Drizzle `state`/`document`/`blob` tables) | `<data>/opencode.sqlite` (`crates/opencode-storage`, bundled `rusqlite` + Windows/macOS-only mmap draft journal + 2,000 ms write-behind writer + read-only `drafts.sqlite` seeder) |
| Bundled engine CLI | `packages/cli` built from source with Bun `1.4.4`; `packages/util/src/global-roots.ts` patched for `MARKOV_ENGINE_ROOT` | **Unchanged:** `packages/cli` still built with Bun `1.4.4` and bundled as `opencode-cli`; `packages/util/src/global-roots.ts` is byte-for-byte identical |
| Stateless generation API | `POST /api/experimental/generate/text` (`opencode-v2.2.5/stateless-generation`) | **Unchanged:** `textContract` in `packages/protocol/src/groups/generate.ts` is byte-for-byte identical (`{ prompt, model? } -> { data: { text } }`) |
| Automated tests upstream | Bun unit tests and Playwright E2E/component tests in `packages/desktop` and `packages/app` | `packages/desktop` enforces **zero automated tests** by policy (`scripts/arch-check.sh` Rule 7 forbids `#[test]` and `tests/` inside `packages/desktop`); verification relies on headless `--snap`, `--tree`, `--script`, and `crates/rune-drive` (`OPENCODE_DRIVE`) |
| Downstream overlay impact | 41 path-replacement entries + 2 locale rebrand rules in `desktop/overlay.json`, 132 files in `desktop/upstream/` | 38 of 41 `desktop/overlay.json` path entries and both locale rebrand rules target deleted files (the 3 surviving `packages/ui` entries are unused by the Rust desktop); of 132 `desktop/upstream/` files, only `packages/util/src/global-roots.ts` (for `packages/cli`) and `packages/identity/*` remain relevant to the desktop build |

## Capability mapping onto Rune's contract (`1.23`)

| MarkovStudio capability | Electron `v2.5.1` implementation | Verified Rune `v2.6.7` equivalent | Port status |
| --- | --- | --- | --- |
| Main/window IPC & UI surfaces | `Ipc.define` (`Studio`), `ctx.provide`/`ctx.main`, SolidJS `Panel`/`SettingsPage`/`Slot`/`TitlebarItem`/`Command`/`MenuItem` | `app.js` (`plugin.defineApp`) + `init.js` (`plugin.defineWindow`), `Contracts.Provide`/`Use`, `ctx.AddPanel`/`AddSettingsPage`/`AddSlot` (`window.bottom`, `session.header`)/`AddTitlebarItem`/`AddCommand`/`AddMenuItem` + `ui.*` | **Maps cleanly** (rewrite SolidJS + CSS to `ui.*` + `view.Memo`) |
| Encrypted credential isolation | Electron `safeStorage` (refusing Linux `basic_text` -> memory-only) | `Secrets` (`Available`, `GetAsync`, `SetAsync`, `DeleteAsync`, `capabilities = ["secrets"]`) over `rune::credentials::Credentials::system()` | **Maps cleanly with caveats:** 128 B key / 2,560 B value caps, `SetAsync` failure fallback, profile-scoped namespacing |
| Isolated Research Studio web view | `WebContentsView` + partition + `onBeforeSendHeaders` (`/v1/` origin-bound Bearer) + `will-navigate` + `embed-preload.ts` | `Embeds` + `ui.embed` (`ContextKind::Private` ephemeral `CefRequestContext`) + `PostMessage`/`Embeds.Message` | **Genuine gaps:** no request-header hook, no off-origin `will-navigate`/popup hook, no origin metadata on `Embeds.Message`, lazy CEF download, async bridge injection |
| Attach evidence to private draft | `screen.composer.attach({ type: "note", subject, comment, icon, ... })` | `Composer.AttachNote({ text, title, href, origin })` | **Partial:** no separate JSON `subject` or custom `icon` field |
| Personal local research sidecar | `personal.ts` `child_process.spawn` (12-key env allowlist, `windowsHide`, stdio `markov.desktop/1`, stdin EOF stop) | `Process.Spawn({ keepStdin: true, detached: false })`, `handle.Output`, `handle.Write("", true)` + best-effort Win32 Job Object | **Partial:** `Procs::reap` kills immediately on quit (needs bounded graceful shutdown + exit wait), plus caller-restricted Rust `resolve_program` entry for `markov-core desktop-service --data-dir ...` and allowlisted `base_env` |
| `MARKOV_HOME`, `MARKOV_ENGINE_ROOT`, branding, scheme, About, i18n | `desktop/overlay.json`, `markov-home.ts`, `markov-engine.ts`, `global-roots.ts`, `about.tsx`, TS locale rebrand | `OPENCODE_RUNE_*` build vars (`markovstudio://`, title, bundle ID) + Rust patches in `dirs.rs`, `local_service.rs`, `launch/boot.rs`, `sources.rs`, `app_meta.rs`, `sidecar/{mod,shell_env,cli}.rs`, `win-install`, `features/{settings,connect,updater}`, `free_limit.rs`, `opencode-ui`, `crates/opencode-i18n/locales/` JSON rebrand, unchanged `global-roots.ts` | **Needs Rust overlay** (replaces `desktop/overlay.json`) |
| Stateless native task execution & durable outbox | `jobs.ts` (`@opencode/client` -> `POST /api/experimental/generate/text`), `HubClient`, synchronous `drafts.sqlite` outbox | `Server.RequestAsync` (host-authenticated engine calls) + `Http.FetchAsync` (Markov hubs) + `App.WriteDataFileAsync` (atomic outbox) + `Store.Value` | **Partial:** `Server.RequestAsync` clamps `timeout` to `300 s` (vs `1800 s`), shared 4-worker pool can starve lease renewals, no mid-flight HTTP abort, `ureq 3.5.0` defaults to 10 redirects, `Store` is 2,000 ms write-behind, `WriteDataFileAsync` resolves `{ ok: false }` on quota/I/O errors, no `node:crypto` SHA-256 |
| Safe third-party import scanning | `importing.ts` (`node:fs` + `node:sqlite` read-only + temp WAL copy) + `import.tsx` | No host-wide FS or SQLite API in Psychoscript; `Workspace.*` and `App.*DataFileAsync` are strictly confined; `Layout.OpenProject` always prompts | **Genuine gap:** implement as Lane B Rust crate `features/markov-import` (using workspace `rusqlite` + app-level host adapter for project registration) or `markov-core` helper + Home hook |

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
`opencode.plugin.<id>/<key>` (using bare `<id>` for local plugins in
`crates/opencode-plugin-runtime/src/sources/memory.rs:28-44`), and zeroizes Rust buffers
on drop via `rune::edit::Wiped`. Three design adjustments are required:

1. **Key/value caps and profile-scoped namespacing:** `Secrets` enforces a **128-byte**
   key cap (`MAX_KEY_LEN = 128`, `[A-Za-z0-9._-]`, no leading `-`, no `..`, no `/`) and a
   **2,560-byte** value cap (`MAX_SECRET_BYTES = 2560`, matching Windows
   `CRED_MAX_CREDENTIAL_BLOB_SIZE`). Connection and runner metadata stay in `Store.Value`,
   while each bearer/runner token moves to its own secret key rather than an
   `encryptedCredential` field in `Store`. Because `opencode.plugin.markovstudio/<key>` is
   shared across all profiles on one OS account, MarkovStudio must include a short hash of
   the resolved `MARKOV_HOME` path in its key prefix (or patch `secret_owner` to scope by
   profile) so separate `MARKOV_HOME` directories never overwrite each other's credentials
   in the OS keyring.
2. **`Secrets.Available()` semantics and write-failure fallback:** In
   `crates/opencode-plugin-runtime/src/secrets.rs:168-191`, `Secrets.Available()` returns
   `true` for the ephemeral memory backend (`!store.is_persistent()`, used under
   `RUNE_CREDENTIALS=memory` or headless runs), so `Available() === true` does not prove
   persistent storage. On Linux, `available_in` checks only whether a session D-Bus socket
   exists (`has_session_bus()`), not whether a Secret Service daemon is running, unlocked,
   or writable — so `Secrets.SetAsync` can still return `false` (including when the
   8-operation `MAX_IN_FLIGHT_SECRET_OPS` guard in `services/secrets.rs:22` saturates).
   `app.js` must therefore fall back to a process-local `Map` and surface the `memoryAuth`
   banner whenever `Secrets.Available()` is `false` **or** `Secrets.SetAsync` returns
   `false`, preserving the `RESULT_RECONCILIATION_REQUIRED` safeguard for unconfirmed
   outbox deliveries on restart.
3. **Half discipline:** Because `Secrets` is callable from both halves in contract `1.23`,
   keeping all secret reads and writes inside `app.js` is enforced by plugin structure and
   code review; the embedded Research Studio page itself runs in a separate CEF process
   with no access to `Secrets`, `Store`, or `Contracts`.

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
unmanaged pop-up windows suppressed (`on_before_popup` returns `1`), and full isolation
from the user's browser profile, cookies, history, and extensions. Bidirectional messaging
uses `Embeds.PostMessage(id, payload)` (dispatching an `opencode:message` `CustomEvent`)
and `window.opencode.postMessage(payload)` (received on `Embeds.Message` as
`(embedId, payload)`, capped at 1 MiB, routed only to the owning plugin VM).

Four **genuine gaps** prevent using `Embeds` unmodified for MarkovStudio:

1. **No origin-bound request header injection (`onBeforeSendHeaders`), and neither
   candidate alone satisfies ADR 0006 without explicit Phase 0 hardening.**
   `EmbedCreateOptions` (`packages/desktop/plugins/opencode.d.ts:11284`) accepts only
   `url`, `html`, `title`, `width`, `height`, `backgroundColor`, and `css`; neither
   `Embeds` nor `HostMsg::OpenTab` (`crates/browser-pane/src/protocol/host.rs`) can attach
   origin-bound `Authorization` headers to `/v1/` requests. Injecting tokens into URL
   queries, `localStorage`, or JS-readable cookies via `Embeds.EvalAsync` would break
   MarkovStudio's credential boundary by exposing the bearer token to webview scripts. Two
   candidate host designs exist, and **neither satisfies
   [ADR 0006](0006-opencode-native-workbench.md) as a sketch alone**:

    - **Option A (CEF resource-handler patch):** Extend `OpenTab` / `apps/browser-engine`
      with an optional `origin_auth: { origin, path_prefix, header_name, header_value }`
      rule applied inside `CefResourceRequestHandler::on_before_resource_load` (strictly
      matching `origin` + `"/v1/"`, never readable from JS, never forwarded on cross-origin
      redirects). **Limitation:** by itself, Option A sends the bearer token across IPC
      into the CEF sidecar process, weakening Electron's main-process-only credential
      custody unless that custody boundary is explicitly accepted and documented, and it
      requires building, signing, and pinning a patched `opencode-browser-engine`.
    - **Option B (owned loopback auth gateway — zero CEF fork):** Run a narrow loopback
      HTTP reverse proxy (`127.0.0.1:0`, inside the Rust host or `markov-core`) per active
      location that attaches `Authorization: Bearer` strictly on upstream `/v1/` requests
      to the configured Markov server. **Limitation:** by itself, Option B leaves cookie
      bootstrap unspecified, relies on cookies that RFC 6265 does **not** scope by port
      across `127.0.0.1:<port>` listeners (risking cross-port cookie leakage unless the
      gateway binds each view with an authenticated, single-use bootstrap and explicit
      per-view origin/header checks), and does **not** intercept off-origin top-level
      navigations or pop-ups inside CEF once a page links outside the loopback origin.

    Therefore, **Phase 0 exit criteria** must require any chosen design (Option A, Option B,
    or a hybrid) to demonstrate all five invariants:

    - host-controlled per-view authorization scoped strictly to the configured Markov
      origin and `/v1/` path prefix (no bearer token in URLs, `localStorage`, or
      JS-readable cookies);
    - an explicit credential custody model (either keeping bearer tokens strictly inside
      the Rust host/gateway or explicitly approving and isolating CEF-process custody);
    - if Option B is chosen, an authenticated single-use gateway bootstrap (no ambient
      unauthenticated proxy), per-view isolation that does not rely on port-unscoped
      cookies, strict `Host`/`Origin` validation, and verified SSE/streaming fidelity;
    - enforced off-origin navigation, popup, and cross-origin 3xx redirect controls;
    - document-bound bridge validation (see gap 2 below).

2. **No `will-navigate` or popup external-link hook, and no origin metadata on
   `Embeds.Message`.**
   `embeds/machine/transition.rs` only enforces the scheme policy (`https://` or loopback
   `http://`); clicking an external `https://` link inside an embed navigates the embed
   itself to that third-party site. For pop-ups,
   `apps/browser-engine/src/prompts.rs::on_before_popup` suppresses unmanaged CEF windows
   (`return 1`) and emits `EngineMsg::PopupOpen` for user-gesture pop-ups (or
   `PopupBlocked` for preview/non-gesture pop-ups), and
   `features/browser/src/openers.rs::drain_browser_popups` (`line 554`,
   `if app.is_embed_tab(popup.opener_tab_id) { continue; }`) silently drops those
   `PopupOpen` events for plugin embed tabs instead of notifying the plugin. To preserve
   MarkovStudio's rule that external links open in the system browser and never share the
   workspace view, the host must cancel off-origin navigations in
   `apps/browser-engine/src/handlers/request.rs::on_before_browse` (with origin/gesture
   checks in `prompts.rs::on_before_popup`) and route embed `PopupOpen` / off-origin events
   in `features/browser/src/openers.rs` to `System.OpenExternal` (and under Option B, CEF
   navigation enforcement is still required so external links cannot replace the workspace
   document). Furthermore, because `Embeds.Message` supplies only `(embedId, payload)` with
   no frame or origin metadata (`packages/desktop/plugins/opencode.d.ts:13578-13581`),
   checking `Embeds.State(id).url` asynchronously in JS races against navigation; Phase 0
   must require **document-bound bridge validation** (binding each message to the
   committed top-level document origin and navigation generation in the host/bridge before
   dispatching privileged actions).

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

In Rune `v2.6.7`, `app.js` can supervise `markov-core` via `Process.Spawn`
(`capabilities = ["process"]`, `crates/opencode-plugin-runtime/src/process/`):

- `keepStdin: true, detached: false, encoding: "utf8"` pipes stdin/stdout/stderr and keeps
  stdin open.
- On Windows, `Process.Spawn` sets `CREATE_NO_WINDOW` (`windowsHide`) and attempts to
  assign every non-detached child to an anonymous Win32 Job Object with
  `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (`process/mod.rs:730,748-755`). That Job Object
  assignment is **best-effort**: `AssignProcessToJobObject` silently ignores failure when
  the host already runs inside a job that forbids nesting, so crash teardown cannot rely
  on it exclusively.
- `handle.Output.Connect((stream, chunk) => ...)` accumulates the stdout readiness line up
  to `\n` (enforcing the 8,192-byte cap and `http://127.0.0.1` check).
- `handle.Write("", true)` sends zero bytes and drops `ctl.stdin` (`process/mod.rs:216-228`),
  closing the child's stdin pipe to trigger EOF shutdown. **Critical quit caveat:** calling
  `handle.Write("", true)` from `App.BeforeQuit` is **not** sufficient on its own to guarantee
  clean credential revocation. In `apps/desktop/src/plugin_host/runtime/app_half.rs:345-389`,
  `run_before_quit` polls JS synchronously for at most 8 ticks without waiting for child
  exit, and `run_dispose_all` immediately runs `services::reap` -> `Procs::reap`
  (`crates/opencode-plugin-runtime/src/process/service.rs:198-206`) -> `p.control.kill()`
  (`TerminateProcess` on Windows, `SIGTERM` on Unix), which can terminate `markov-core`
  before `desktop_service.py` finishes shutting down uvicorn and revoking its temporary
  desktop credential.

Three narrow host requirements therefore belong in the Rust overlay:

1. **Bounded graceful shutdown and stale-credential recovery:** The Rust host quit path
   must give `markov-core` a bounded graceful shutdown window after closing stdin —
   waiting for child exit confirmation before escalating to `SIGTERM` / `TerminateProcess`
   — rather than letting `Procs::reap` kill it immediately. In addition, startup must
   preserve stale-credential recovery (revoking any temporary desktop token left behind by
   a forced kill or crash, compatible with `desktop_service.py`'s single-owner
   `service.lock`).
2. **Executable path, exact argv, and allowlisted `base_env`:** Psychoscript's `App`
   service (`apps/desktop/src/plugin_host/services/app.rs:191-300`) exposes
   `PluginDataDir()`, `TempDir()`, `CliCommand()`, and `Arg(name)`, but not
   `process.resourcesPath` or `process.env`, and `ProcessSpec.env` only merges onto
   `base_env` (Unix login shell env or full Windows inherited env, so JS cannot strip
   inherited secrets like `OPENAI_API_KEY`). Adding a `"markov-core"` branch to
   `apps/desktop/src/plugin_host/services/process.rs::resolve_program` (mirroring the
   existing bare `"opencode"` resolver) solves both: the Rust host resolves the bundled
   `markov-core` binary beside the executable (or dev `MARKOV_DESKTOP_BACKEND_COMMAND`,
   preserving any command prefix arguments), supplies the exact argv
   `markov-core desktop-service --data-dir <MARKOV_HOME>/personal` (matching
   `desktop/src/native/personal.ts:66`), and supplies `base_env: Some(allowlisted)`
   matching the exact 12-key allowlist from `personal.ts`.
3. **Caller restriction on the privileged resolver:** `resolve_program` is global across
   all plugins in `v2.6.7`, so the `"markov-core"` resolver branch must be restricted to
   the bundled `"markovstudio"` plugin (never callable by `Tier::User` or `Tier::Package`
   plugins, or exposed via a dedicated bundled-only host supervisor).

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

- **`MARKOV_HOME` isolation and independent host-discovery paths:** Patching `dirs.rs`
  alone is not sufficient; six independent host paths in `v2.6.7` can still discover or
  attach to an upstream OpenCode installation unless patched together:

    - `apps/desktop/src/workspace/system/dirs.rs` (hardcodes `APP_ID = "rune-opencode"`,
      `engine()` -> `co.anomaly.opencode`, and `official()` -> `ai.opencode.desktop*`):
      root desktop data in `<home>/desktop/`, personal state in `<home>/personal/`,
      imports in `<home>/imports/`, and CEF caches under `<home>/desktop/browser-engine/`,
      and NEVER read or seed from `ai.opencode.desktop*`. Patch `FAMILY` in
      `crates/win-install/src/product.rs` to `"org.markovstudio.desktop"` so
      `boot::instance_id()` never shares OpenCode's single-instance namespace. (Do not
      rely on `RUNE_DIRS_ROOT` in production, as upstream code treats `RUNE_DIRS_ROOT` as
      an isolated test/harness run.)
    - `crates/opencode-kit/src/local_service.rs` and
      `apps/desktop/src/workspace/lifecycle/launch/boot.rs`: `local_service.rs` probes
      `<XDG_STATE_HOME>/opencode/service.json` and `<OPENCODE_CONFIG_DIR>/service.json`,
      and `boot.rs` (`initial_server`, `head_start`) calls `local_service::registered` /
      `discover_local_server` before sidecar setup. Both must resolve exclusively against
      `<home>/engine/` (never discovering an independently running host OpenCode daemon).
    - `apps/desktop/src/plugin_host/runtime/sources.rs`: `scan_roots()` hardcodes
      `parent.join("rune-opencode").join("plugins")`, `OPENCODE_CONFIG_DIR/plugins`, and
      `~/.config/opencode/plugins` (`lines 495-505`); remove those host plugin roots so
      third-party host OpenCode plugins never load inside MarkovStudio.
    - `apps/desktop/src/plugin_host/services/app_meta.rs`: `local_option_dirs()` reads
      `OPENCODE_CONFIG_DIR` and `~/.config/opencode/opencode.json(c)` (`lines 552-571`)
      for `App.PluginOptions`; restrict it strictly to `<home>/engine/config/opencode/`
      and `<home>/desktop/`.
    - `apps/desktop/src/workspace/servers/sidecar/cli.rs`: `resolve_uncached()` step 3
      (`find_system_or_official_cli`, `lines 382-385`) falls back to system-installed
      `opencode` or Official OpenCode Desktop's CLI when the bundled binary is missing;
      patch it to **bundled-only CLI resolution** (plus explicit dev override) with zero
      fallback to any host CLI.
    - `apps/desktop/src/workspace/servers/sidecar/mod.rs` and `shell_env.rs`:
      `packages/util/src/global-roots.ts` is unchanged in `v2.6.7`, so the engine-side
      `MARKOV_ENGINE_ROOT` patch carries over verbatim. The desktop-side patches move to
      `sidecar/mod.rs` (`registration_file`, `ensure_service`, `probe_initial`) and
      `shell_env.rs` (`service_env`, `apply_unix_shell_env`): preserving
      `OPENCODE_CONFIG*` / `OPENCODE_DB` under `MARKOV_IMPORT_*`, deleting them from the
      spawned engine env, allocating a free loopback port in
      `<home>/engine/config/opencode/service.json`, and injecting `MARKOV_ENGINE_ROOT`,
      `OPENCODE_CONFIG_DIR`, and `OPENCODE_DB` into the bundled `opencode-cli` process
      only. Because `ensure_service` calls `shell_env::apply_saved_service_env(&mut env, saved)`
      (`sidecar/mod.rs:703-712`), Markov's protected isolation overrides
      (`MARKOV_ENGINE_ROOT`, `OPENCODE_CONFIG_DIR`, `OPENCODE_DB`, `XDG_STATE_HOME`) must
      be **reapplied after** `saved_service_env` merging so a saved `service.json` entry
      can never redirect the engine out of `<home>`. Isolation acceptance tests must run
      with a custom `MARKOV_HOME` alongside an independently running host OpenCode daemon
      and populated `~/.config/opencode/` files.

- **Updater disabling:** Patch `features/updater/src/config.rs` / `host.rs` to force
  `UpdaterPhase::Disabled` unconditionally (removing `https://opencode.ai/update` feed
  defaults rather than relying on `OPENCODE_DISABLE_AUTOUPDATE`).
- **About dialog, provider de-promotion, links, theme, and icons:**

    - Replace `features/settings/src/pages/about.rs` with MarkovStudio's version, data
      home, OpenCode engine version, MIT attribution, and Third-Party Notices trigger.
    - Remove `"opencode-go"` / `"opencode"` priority and `dialog.provider.tag.recommended`
      badges in `features/connect/src/view.rs` (`POPULAR`),
      `features/settings/src/pages/models.rs` (`POPULAR`), and
      `features/settings/src/pages/providers/view.rs`; suppress Go free-limit upsells in
      `apps/desktop/src/session/composer/free_limit.rs` (note:
      `features/history/src/rewind/limit_recall.rs` only recalls a refused user prompt
      into the composer and is not an upsell); repoint docs/help links in
      `features/settings/src/pages/{appearance,console_link}.rs`; omit the `install_cli`
      menu action.
    - Replace default `oc-2` palette tokens in `crates/opencode-ui/src/{themes,palette}.rs`
      and `apps/desktop/assets/themes.json`, replace brand icons under
      `apps/desktop/assets/icon-{prod,dev}/` and `packages/identity/*`, and disable the
      upstream wordmark Easter egg (`features/egg`).

- **`opencode-i18n` locale patching:** Replaces `desktop/overlay.json`'s TS regex rules.
  `crates/opencode-i18n/locales/` contains **255 JSON catalog files** across **64 locales**
  and **4 layers** (`fill`, `official`, `intl`, `rune`) plus the `locales.json` index
  (**256 JSON files total**), compiled at build time by `crates/opencode-i18n/build.rs`
  with key validation (`t!` and `scripts/tables-check.sh`), alongside
  `plugins/<id>/locales/*.json` compiled by `embed_plugins.rs`. Applying rebrand rules
  over JSON key/value maps in `prepare_opencode.py` (with explicit key exclusions and
  pinned replacement counts) is more deterministic than line-scanning TypeScript object
  literals.

### 5. Stateless native task execution and durable outbox

`POST /api/experimental/generate/text` is unchanged in `v2.6.7`
(`packages/protocol/src/groups/generate.ts:26-47`), so Markov's server protocol
`opencode-v2.2.5/stateless-generation` and its frozen-prompt isolation guarantees remain
intact.

- **Markov hub traffic (`Http.FetchAsync`):** `Http.FetchAsync`
  (`capabilities = ["network"]`, `apps/desktop/src/plugin_host/services/net/http.rs`) runs
  pooled, cookie-free `ureq` requests off the UI thread with loopback proxy bypass,
  custom `Authorization: Bearer` headers, 16 MiB text / 64 MiB binary limits, and
  configurable timeouts (`0.1..3600` s). **Redirect gap:** `packages/desktop/Cargo.lock`
  pins `ureq 3.5.0`, and unlike upstream's own `opencode-kit/src/client/http.rs` (which
  sets `.max_redirects(0)`), `services/net/http.rs` leaves `ureq`'s default of up to
  **10 redirects** (with `RedirectAuthHeaders::Never`). Markov hub and device-auth traffic
  must configure **zero redirects** (`max_redirects(0)`) and **explicit 3xx rejection**
  (matching Electron `HubClient`'s `redirect: "error"` in `desktop/src/native/http.ts:86`)
  so unexpected redirects fail closed instead of silently following or stripping auth
  headers.
- **OpenCode engine traffic (`Server.RequestAsync`):** Unlike Electron, where `jobs.ts`
  called `ctx.serverEndpoints.get(id)` to receive raw headers and instantiate
  `@opencode/client`, Rune's `Servers.Endpoint` never exposes engine credentials. Instead,
  `Server.RequestAsync(method, path, body, { server, timeout })`
  (`capabilities = ["server-write"]`) routes `GET /api/info`, `GET /api/model/default`,
  and `POST /api/experimental/generate/text` to `server: "local"` or any remote
  `ServerInfo.key` through `opencode_kit::client::Server::plugin_request`
  (`crates/opencode-kit/src/integration.rs:373`), attaching engine credentials inside Rust
  while stripping any plugin-supplied `Authorization` header.
- **Four concrete gaps in `Server.RequestAsync` / Psychoscript for `jobs.ts`:**

    1. **Shared 4-worker pool starving lease renewals (must be fixed before raising
       timeouts):** Both `Server.RequestAsync` (`services/net/response.rs:72,94,134`) and
       `Http.FetchAsync` (`services/net/http.rs:42`) dispatch blocking `ureq` calls onto
       the same 4-worker `BACKGROUND` pool (`BACKGROUND_SPEC.max_workers = 4` in
       `crates/opencode-plugin-runtime/src/tasks.rs:49-54`). Four concurrent long-running
       `POST /api/experimental/generate/text` calls therefore pin all four workers and
       starve `/heartbeat` lease renewals (and `/cancelled` or `/result` deliveries) past
       Markov's 60-second lease window. The Rust overlay must isolate long-running
       generation calls from lease-control HTTP traffic (for example via a dedicated
       generation worker lane or reserved renewal capacity) and prove concurrency across
       at least 4 simultaneous generations, cancellation, and lease expiry before raising
       the timeout ceiling.
    2. **300-second timeout clamp:** `apps/desktop/src/plugin_host/services/net/mod.rs:131`
       clamps `ServerRequestOptions.timeout` to `1.0..=300.0` seconds, whereas Markov's
       `Claim.native_runtime.max_duration_seconds` allows up to **1,800 seconds**.
       (Upstream only special-cases `/api/session/*/generate` as untimed in
       `integration.rs:449`.) Once worker-pool isolation is in place, the Rust overlay
       must raise the ceiling for `POST /api/experimental/generate/text` to `1800.0` s.
    3. **No mid-flight socket abort — preserving the cancellation vs. lease-failure state
       machine:** Cancelling a Psychoscript task via `task.cancel` drops its `Completer`
       (preventing stale delivery), but does not cancel the blocking `ureq` request
       already running on a worker thread. Crucially, the port must keep Markov's strict
       separation between **server-requested cancellation** and **heartbeat/transport
       failure** (`desktop/src/native/jobs.ts:409-437,509`):

        - Only when `/ack` or `/heartbeat` returns `cancellation_requested: true`
          (`monitoring.cancelled`) may the worker stop upload and `POST .../cancelled`.
        - A heartbeat, lease, or transport failure (`monitoring.failed`) must **never**
          send `/cancelled` — Markov rejects `/cancelled` with `409 Conflict` when
          `task.status != "cancellation_requested"` (`src/markov/tasks.py:1597-1598`).
          Instead, if generation also fails (`monitoring.failed && answer.failed`), the
          job transitions to `OUTCOME_UNCERTAIN`; if generation succeeds after
          `monitoring.failed`, the worker **persists the durable receipt first** and then
          transitions to `OUTCOME_UNCERTAIN` for human/server reconciliation rather than
          regenerating or falsely cancelling.

        Stopping the upstream provider call early on cancellation still requires a
        cancellable request handle in the Rust overlay (or bounded request timeouts).

    4. **Prompt SHA-256 verification:** Psychoscript lacks `node:crypto`. Checking
       `sha256(runtime.prompt) === runtime.prompt_sha256` (up to 1 MiB) uses either a
       small pure-JS SHA-256 module bundled in `app.js` or a tiny host binding over
       workspace `rune-sha`.

- **Durable outbox (`Store` + `App.WriteDataFileAsync`):** `Store.Value("research", ...)`
  persists plugin JSON into `<home>/desktop/opencode.sqlite`, shared across `app.js` and
  all windows. However, despite `api.md:221`'s outdated "250 ms" note, `Store.Value.Set`
  is **write-behind coalesced at 2,000 ms** (`const STATE_MS: u64 = 2_000` in
  `crates/opencode-storage/src/native/writer.rs:97`), and window-hide flushing is
  **nonblocking** (`storage::flush(opencode_storage::FlushReason::Hide, false)` in
  `apps/desktop/src/tick.rs:780`). To preserve Markov's "save completed model output to
  disk *before* any upload or clarification; never regenerate after a crash" invariant
  without a 2-second crash window:

    - `app.js` must persist each pending receipt atomically via
      `const res = await App.WriteDataFileAsync("outbox/<attempt_id>.json", json)` (which
      runs `write_confined_atomic` inside `<data>/plugin-data/markovstudio` under a
      serialized 64 MiB / 16,384-entry quota;
      `apps/desktop/src/plugin_host/services/app/data_fs.rs:260-366`), and **explicitly
      verify `res.ok === true`** before sending any clarification or result upload —
      because `WriteDataFileAsync` resolves (rather than rejecting) `{ ok: false, error }`
      on quota exhaustion, path confinement, or I/O errors.
    - On startup, `app.js` must reconstruct pending deliveries by enumerating and reading
      persisted `outbox/*.json` receipt files (`App.ListDataDirAsync` /
      `App.ReadDataFileAsync`) **before** accepting new work, keeping `Store.Value` for UI
      state and connection/runner metadata (or adding a `storage::flush_confirmed` host
      hook).

### 6. Safe third-party import scanning (`importing.ts`)

In Electron `v2.5.1`, `desktop/src/native/importing.ts` runs in the Node main process with
`node:fs` and `node:sqlite` (`DatabaseSync` read-only plus temp-copy WAL fallback) to scan
OpenCode (`$XDG_CONFIG_HOME/opencode/opencode.json(c)` and `$XDG_DATA_HOME/opencode/*.db`),
Claude Code (`~/.claude.json` and `~/.claude/projects`), and Antigravity
(`~/.gemini/antigravity-cli/conversation_summaries.db` and `~/.gemini/projects.json`),
back up and copy `opencode.json(c)` into `<home>/engine/config/opencode/`, reload the
local engine, and append to `<home>/imports/imports.jsonl`. Conversations and separate
credential stores are never read; however, when the user opts into importing OpenCode
configuration, `importing.ts:582` (`copyFileSync`) copies the entire selected
`opencode.json(c)` file verbatim — including any inline API keys or tokens stored in that
file — so the Rune port must preserve and explicitly disclose that risk in the import
dialog.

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
  WAL cleanup, backup-before-replace config writing, `imports.jsonl` logging, and local
  engine reload from a native Rune `DialogSize::Large` dialog triggered from Home.
  Because `packages/desktop/scripts/arch-check.sh` **Rule 2 forbids cross-feature crate
  dependencies under `features/*`** (resolved transitively via `cargo metadata`),
  `features/markov-import` must **not** depend on `opencode-feature-projects` directly;
  project registration must route through an app-level host adapter trait wired in
  `apps/desktop/` (matching `RewindHost` and `BrowserSurfaceHost`) so `scripts/arch-check.sh`
  stays clean.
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
  into `packages/desktop/plugins/markovstudio/`. Because `prepare_opencode.py:249-252`
  rejects any checkout whose `HEAD` differs from `desktop/upstream.json`, Phases 1–3
  pre-cutover work must use an **isolated candidate pin and lockfile** (for example
  `desktop/upstream.rune.json` and `desktop/upstream.rune.lock.json` via an explicit
  `--pin` flag) so `v2.5.1` builds and `scripts/versions.py` remain green until Phase 4.
- **`scripts/build_desktop.py`:** Replace `bun run build` + `electron-builder` in
  `packages/desktop` with `cargo build --locked --profile release-thin -p opencode-desktop`
  (with `OPENCODE_RUNE_*` identity env vars), platform packagers (`package-linux.sh`,
  `apps/installer/scripts/package.ps1`, `build-app.sh`), sibling `markov-core` staging,
  and CEF sidecar staging. Stage the source-built patched `packages/cli` binary via
  `OPENCODE_RUNE_CLI_BIN` alongside an explicit `OPENCODE_CLI_VERSION` / `--version`
  (`packages/desktop/scripts/fetch-cli.mjs:238-254`), and preserve the native worker's
  exact-version check (`info.version === ENGINE_VERSION` in `desktop/src/native/jobs.ts:352`).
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
  fresh-`MARKOV_HOME` startup checks. **Live CEF requirement:** headless Rune runs default
  to a mock browser (`use_mock_browser()` in
  `apps/desktop/src/surfaces/browser/mod.rs:313-317`) unless `OPENCODE_BROWSER_LIVE_TEST=1`
  (or a socket override) is set, so CI must run live CEF integration tests
  (`OPENCODE_BROWSER_LIVE_TEST=1` or packaged live smoke) to validate `Embeds`
  authorization, off-origin navigation/popup blocking, and `PostMessage` delivery.

## Database migration and rollback boundary (`~/.markov`)

Three separate SQLite databases live under `~/.markov` (`%USERPROFILE%\.markov` on
Windows), and each crosses the `v2.5.1` -> `v2.6.x` boundary differently:

| Store under `~/.markov` | `v2.5.1` -> `v2.6.7` change | Rollback behavior |
| --- | --- | --- |
| `engine/data/opencode/opencode.db` | **5 new forward-only engine migrations** added between `v2.5.1` and `v2.6.7` (`20261209191917_session_media_blobs`, `20261210063519_automation_timeout`, `20261211112203_session_asset`, `20261218030000_session_doorbell`, `20261220221803_clear_env_secret`, plus edits to `20260804233008_loose_psylocke` and `20261130201611_blob_catalog`). **Destructive data migration:** `20261220221803_clear_env_secret.ts` executes `DELETE FROM env_secret;`, permanently removing any prior plaintext `env_secret` rows (the empty table stays for downgrade schema compatibility) | **One-way.** `v2.5.1` may not open an engine database migrated by `v2.6.x` and deleted `env_secret` rows cannot be recovered without a snapshot; rolling back requires restoring the pre-upgrade `MARKOV_HOME` backup (while preserving the upgraded home separately) |
| `desktop/drafts.sqlite` -> `desktop/opencode.sqlite` | Rune creates a new `opencode.sqlite`. Its upstream read-only seeder (`crates/opencode-storage/src/native/seed/plugins.rs`) enforces a **128 KiB** per-row cap (`MAX_PLUGIN_VALUE_BYTES`) and a shared **1 MiB** plugin budget (`PLUGIN_BUDGET_BYTES` in `seed/mod.rs:91`), silently skipping oversized rows, and **does not migrate `plugin.markovstudio`**. MarkovStudio's Phase 1 overlay adds a **dedicated bounded decoder** for `plugin.markovstudio/research` with its own reserved budget that strips all `encryptedCredential` fields, normalizes runtime keys, idempotently writes pending `outbox` receipts into atomic `outbox/<attempt_id>.json` files (recorded in `<home>/migration-rune.json`), leaves `drafts.sqlite` unmodified, and **refuses silent skips** on oversized or malformed state | `drafts.sqlite` stays untouched on disk, so rolling back the desktop profile does not lose `v2.5.1` state; new Rune-era bindings live only in `opencode.sqlite` and `desktop/plugin-data/markovstudio/` |
| Credentials (`safeStorage` -> `Secrets`) | Electron `safeStorage` ciphertext stored in `drafts.sqlite` **cannot be decrypted** by Rune's `Secrets` (`rune::credentials::Credentials::system()`). Migrated team servers start as `auth_required` (one browser device sign-in per server, verified against `user.id`); runner tokens cannot be recovered across the cutover | **Pre-upgrade requirement:** stop new claims and drain or reconcile every unarchived `outbox` delivery on `v2.5.1` before upgrading. Any leftover outbox items remain inspectable after cutover and follow the existing **Archive after reconciliation** path |
| `personal/personal.sqlite3` & `identity.json` | Owned exclusively by `markov-core` (Alembic); unchanged by the Electron -> Rune switch | Fully compatible across rollback for the same Markov server version; preserve upgraded files separately on rollback so newer personal work is not lost |

**Mandatory pre-upgrade backup and rollback contract:** Before launching a `v2.6.x` Rune
build against an existing `MARKOV_HOME` (default `~/.markov` or `%USERPROFILE%\.markov`,
or any custom `MARKOV_HOME` path):

1. Stop all native agent workers so no new task claims begin, and drain or reconcile every
   unarchived delivery in **Settings → Local & servers**.
2. Turn off **Settings → General → Keep running in the background**, quit MarkovStudio,
   and confirm **all writers are quiesced** — desktop (`desktop/drafts.sqlite`), personal
   (`personal/personal.sqlite3`), and the local engine (`engine/data/opencode/opencode.db`
   plus any SQLite WAL/SHM files and blob files under `engine/data/opencode/`).
3. Copy the entire **resolved `MARKOV_HOME`** directory (preserving
   `personal/identity.json`, `personal/personal.sqlite3`, `desktop/drafts.sqlite`, and
   `engine/data/opencode/` database + blobs) into a **protected backup location** with
   restricted user-only permissions (`0700` / equivalent ACLs), treating the backup as
   sensitive data because it holds identity keys, local databases, and engine
   configuration.
4. **Rollback preservation:** If rolling back from `v2.6.x` to `v2.5.1`, move or rename
   the upgraded `MARKOV_HOME` aside before restoring the pre-upgrade backup — never
   overwrite newer Rune-era personal databases, engine history, or outbox receipts
   blindly.

## Phased migration plan

When a decision trigger fires, execute the port across five bounded pull requests:

1. **Phase 0 — Feasibility spike (time-boxed, non-shipping branch):**

    - Build `packages/desktop` (`--profile release-quick`) and `apps/browser-engine` on
      Linux x64 and Windows x64; record cold/incremental times and peak RAM.
    - Prototype and compare **Option A** (`apps/browser-engine` `on_before_resource_load` +
      `on_before_browse`/`prompts.rs::on_before_popup` + `features/browser/src/openers.rs`
      patch) vs. **Option B** (authenticated local loopback auth gateway + CEF off-origin
      navigation/popup enforcement) against all five ADR 0006 exit criteria:
      host-controlled per-view `/v1/` authorization, explicit credential custody,
      authenticated non-cookie-port-dependent gateway bootstrap (if Option B), off-origin
      navigation/popup/3xx redirect enforcement, and document-bound `Embeds.Message`
      bridge validation, plus `window.opencode.postMessage` readiness timing in
      `web/src/desktop.ts`.
    - Verify `Process.Spawn({ keepStdin: true })` supervision of `markov-core` with
      bounded graceful stdin-EOF shutdown + exit wait before forced kill, stale-credential
      recovery, best-effort Windows Job Object teardown, `ureq 3.5.0` `max_redirects(0)`
      explicit 3xx rejection, isolating `POST /api/experimental/generate/text` from the
      shared 4-worker `BACKGROUND` pool (tested with >= 4 concurrent generations +
      cancellation + lease expiry) before raising the `1,800 s` timeout ceiling, and
      `App.WriteDataFileAsync` `result.ok === true` enforcement.
    - **Exit gate:** Written recommendation on [#76](https://github.com/cshjin/markov/issues/76)
      proving all ADR 0006 embed exit criteria, selecting Option A or Option B (or a
      hybrid), and confirming CI runner budget.

2. **Phase 1 — Rust host isolation, branding, and `prepare_opencode.py` overlay (PR 1):**

    - Introduce an isolated candidate pin/lock (`desktop/upstream.rune.json` and
      `desktop/upstream.rune.lock.json` via `--pin`) in `scripts/prepare_opencode.py` so
      `v2.5.1` builds stay green during Phases 1–3.
    - Implement complete `MARKOV_HOME` isolation across all six paths: `dirs.rs`,
      `crates/win-install/src/product.rs`, `crates/opencode-kit/src/local_service.rs`,
      `launch/boot.rs`, `plugin_host/runtime/sources.rs`, `plugin_host/services/app_meta.rs`,
      bundled-only CLI resolution in `sidecar/cli.rs`, and `MARKOV_ENGINE_ROOT` +
      free-port + post-`saved_service_env` protected-override reapplication in
      `sidecar/{mod,shell_env}.rs` + `packages/util/src/global-roots.ts`.
    - Add the caller-restricted `"markov-core"` resolver (`markov-core desktop-service
      --data-dir <MARKOV_HOME>/personal` + 12-key `base_env`) and bounded graceful quit
      hook, the Phase 0 `Embeds` auth/nav/bridge-origin guard, `max_redirects(0)` for
      Markov HTTP calls, and generation worker-lane isolation + `1,800 s` timeout ceiling.
    - Port branding (`OPENCODE_RUNE_*` build vars, `markovstudio://` scheme, icons, `oc-2`
      theme, `about.rs`, provider de-promotion, `apps/desktop/src/session/composer/free_limit.rs`,
      disabled `features/updater`, `crates/opencode-i18n` JSON rebrand rules across the
      255 catalog files).
    - Add the dedicated bounded read-only `drafts.sqlite` -> `opencode.sqlite` + atomic
      `outbox/*.json` decoder for `plugin.markovstudio/research` (refusing silent skips),
      and implement `features/markov-import` with an app-level host adapter trait for
      project registration (keeping `scripts/arch-check.sh` Rule 2 clean) plus explicit
      config-copy inline-key disclosure.
    - Confirm `packages/desktop/scripts/guardrails.sh` passes.

3. **Phase 2 — Psychoscript plugin and `web/src/desktop.ts` bridge (PR 2):**

    - Implement `packages/desktop/plugins/markovstudio/` (`plugin.toml` targeting contract
      `1.23`, CommonJS `app.js` + `init.js` + `locales/{en,zh}.json`) covering personal
      service supervision, device-code sign-in + profile-scoped `Secrets` + `SetAsync`
      write-failure fallback to memory-only mode, `NativeJobs` (`POST /api/experimental/generate/text`,
      strict separation of server-requested `/cancelled` vs. lease-failure
      `OUTCOME_UNCERTAIN`, `App.WriteDataFileAsync` `result.ok === true` checks, startup
      `outbox/*.json` receipt reconstruction before claiming new work, and `Store`),
      `Studio` side panel (`ui.embed`), `Locations` settings page, status bar
      (`window.bottom`), private-session label (`session.header`), titlebar/menu/commands,
      and `Composer.AttachNote`.
    - Extend `web/src/desktop.ts` with the Rune `PostMessage` request/response bridge.
    - Pass `tsc --noEmit -p plugins/tsconfig.json`, unit/contract tests for state/HTTP/outbox
      and cancellation/reconciliation logic, headless Rune UI checks (`--snap`, `--tree`,
      `--script` / `rune-drive`), and live CEF embed checks (`OPENCODE_BROWSER_LIVE_TEST=1`).

4. **Phase 3 — Packaging, CEF bundling, and cross-OS CI smoke (PR 3):**

    - Update `scripts/build_desktop.py` for Cargo builds, PyInstaller `markov-core`,
      `MARKOV_ENGINE_ROOT` `packages/cli` staged via `OPENCODE_RUNE_CLI_BIN` with explicit
      `OPENCODE_CLI_VERSION` (preserving `info.version === ENGINE_VERSION`), bundled/pinned
      CEF sidecar, and Linux (`.tar.zst`, AppImage), Windows (thin-exe/DLL portable ZIP),
      and optional macOS (`.app`/DMG) packaging.
    - Add cross-OS GitHub Actions workflows with Cargo caching and packaged fresh-`MARKOV_HOME`
      smoke tests (including a custom `MARKOV_HOME` run alongside an independently running
      host OpenCode daemon and populated `~/.config/opencode/`) verifying engine isolation,
      `markov-core` bounded graceful EOF shutdown + credential revocation, live CEF
      origin-bound embed auth + off-origin externalization + document-bound bridge checks,
      and private-session isolation during concurrent stateless generation.

5. **Phase 4 — Pin cutover, docs, and preview release (PR 4):**

    - Promote the verified `>= v2.6.x` candidate pin into `desktop/upstream.json`
      (automatically lifting `OPENCODE_COMPATIBLE_CEILING` in `scripts/versions.py`) and
      remove the temporary candidate pin file, update `scripts/versions.py` for the Rune
      pin schema, remove Electron-only files (`desktop/src/native/`,
      `desktop/packaging.config.ts`), update desktop guides, `AGENTS.md`,
      `CONTRIBUTING.md`, `docs/testing.md`, and `docs/adapters/runtime-capabilities.md`,
      and publish a preview release with the `MARKOV_HOME` backup, destructive
      `env_secret` notice, rollback-preservation, and re-sign-in checklist.

## See also

- [ADR 0006](0006-opencode-native-workbench.md): pinned native OpenCode composition and
  private-context boundary.
- [ADR 0010](0010-acp-coding-agents.md): ACP coding-agent adapter (unaffected by the
  desktop shell).
- [MarkovStudio desktop guide](../opencode-desktop.md) and
  [中文使用与验收](../opencode-desktop.zh-CN.md): Rust/Rune `v2.6.7` architecture,
  `~/.markov` layout, zero-ZIP x64 installers, and release policy.

## Deferred follow-ups (not decided in #116)

- Interactive remote OpenCode engine runtime selection UI (`Servers` capability +
  `setRuntime`; migrated non-`"sidecar"` runtime values are preserved in `app.js`).
- `arm64` desktop installers (Phase 3 ships x64 across Linux, Windows, and macOS).
- Shipping Rune's `apps/web` (`wasm32`/WebGPU) build as a MarkovStudio surface (Markov
  already ships its own React browser workspace, and `wasm32` lacks `Process`, `Embeds`,
  and `Secrets`).
- Adopting `packages/cli-rs` in place of the Bun-built `packages/cli` engine (in `v2.6.7`,
  upstream desktop releases still bundle `packages/cli`).
- Production macOS Apple Developer ID notarization, Windows Authenticode signing
  infrastructure, and MarkovStudio-hosted `ocpatch-v1` delta auto-updates.
