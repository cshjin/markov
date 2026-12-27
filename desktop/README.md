# MarkovStudio desktop

This directory owns MarkovStudio, the downstream distribution of the OpenCode V2
desktop. `upstream.json` pins the exact upstream source and SDK contract. The bundled
OpenCode engine keeps its sessions, providers, configuration and remote runtimes;
MarkovStudio supplies the visible identity, the Local/Server location model and the
embedded Markov workspace. See the [desktop guide](../docs/opencode-desktop.md).

The maintained integration belongs here rather than in a copied upstream tree. The
prepared upstream checkout is a build artifact:

| Source | Applied to the pinned checkout as |
| --- | --- |
| `src/native/` | The MarkovStudio GUI plugin in `packages/gui-plugins/src/markovstudio` |
| `overlay.json` replacements | Exact anchored edits; preparation stops when an anchor changes |
| `overlay.json` rebrand rules | Product-name changes across locale files, skipping excluded keys, with a pinned total count |
| `upstream/` | Whole-file replacements and additions at the same upstream path |
| `upstream.lock.json` | The SHA-256 of each pinned original that `upstream/` replaces (`null` for additions) |
| `packaging.config.ts` | The electron-builder identity, copied to `packages/desktop/markov.config.ts` |

`upstream/` holds the generated brand assets (application icons, favicons and identity
marks) and owned source files: the wordmark, logo and splash marks, the new-session
wordmark, the About page and the default theme. Generate the assets from the Markov mark
and record the replaced originals from the repository root:

```bash
uv run --with pillow python scripts/brand_assets.py --source .markov/opencode-source
uv run python scripts/prepare_opencode.py --source .markov/opencode-source --lock
```

An upstream upgrade fails on a changed anchor, a different rebrand count or a changed
original under a replacement until the downstream change is reviewed. Preparation
records ownership hashes in the checkout's Git metadata, rejects unrelated edits, and
restores the pinned original when a replacement is released. Its only native-source
normalization removes relative TS extensions for upstream's declaration-emitting
compiler. `overlay.json` also keeps upstream's source-checked plugin documentation
synchronized.

The upstream OpenCode code is MIT-licensed; its notice is retained in
`UPSTREAM-LICENSE` and on the About page. Markov-specific source keeps this repository's
license. No OpenCode private database, user config, provider credential or session
export is part of this source tree.

## Data home and imports

MarkovStudio keeps its own data under `~/.markov` (Windows: `%USERPROFILE%\.markov`;
`MARKOV_HOME` overrides it): `desktop/` for the app profile, `engine/` for the bundled
engine, `personal/` for the personal research service and `imports/` for the import
record. The engine is built from the pinned source with `MARKOV_ENGINE_ROOT`; only its
process uses that root, while terminals, git, MCP servers and other commands keep the host
XDG and temporary directories. The engine also selects a free service port in its isolated
configuration, so it can run beside a normal OpenCode service, and MarkovStudio registers
its own `markovstudio://` scheme instead of `opencode://`. The first launch copies the
previous `org.markovstudio.desktop` profile once and leaves the old directory; OpenCode's
own engine data is not read.

The Home project list imports projects from OpenCode, Claude Code and Antigravity on
request (`src/native/importing.ts`), and can copy an OpenCode `opencode.json(c)` into the
engine configuration. Only project names, folders and the configuration are read;
conversations are never imported. The dialog marks directories already in the project
list, clears the configuration option when one already exists (with an explicit replace
warning), and reloads the local engine after a configuration import. The ledger records
each import. The renderer side lives in
`upstream/packages/app/src/home/projects/import.tsx` and the main window's preload bridge
in `overlay.json`.

## Build and verification

Use the maintained [desktop guide](../docs/opencode-desktop.md#build-and-open) or
[中文指南](../docs/opencode-desktop.zh-CN.md). From the repository root, with the
pinned Bun 1.4.4 on `PATH`:

```bash
uv sync --all-extras --all-groups
uv run --all-extras --group desktop-build python scripts/build_desktop.py \
  --source .markov/opencode-source
```

The build compiles the pinned engine from source (the `cli_build` SHA-256 is recorded in
`build.json`) and includes the standalone personal service, migrations and research web
assets in the Linux x64 archive/AppImage and Windows x64 portable ZIP. Windows builds run on Windows;
use `--target zip`. Outputs and source/lockfile fingerprints are written to
`.markov/releases/native/`.

```bash
npm --prefix desktop run typecheck
npm --prefix desktop test
MARKOV_OPENCODE_SOURCE=/absolute/prepared/source npm --prefix desktop run test:native
MARKOV_OPENCODE_SOURCE=/absolute/prepared/source npm --prefix desktop run test:desktop
```

The Node contracts exercise decoded native IPC with real HTTP services (16 tests), and
cover the Markov home/migration, the host shell environment sanitizer and the import
scanner/writer (a custom `OPENCODE_DB`, Antigravity's real summaries, temporary-copy
cleanup and Windows path identity). The native transport scenario uses an isolated real
OpenCode server and localhost model fixture; the Electron smoke runs with a fresh production
`MARKOV_HOME`, asserts the profile and engine data are under it, the protocol and engine
environment are isolated, and drives the embedded Local workspace through the
main-process bridge on the unpackaged build. Set `MARKOV_DESKTOP_EXECUTABLE` to an
unpacked `markovstudio` or `MarkovStudio.exe` executable to check a package instead: its
Electron fuses turn off the inspector and remote debugging, so the check verifies its
resources and pinned engine, launches it, and waits for the bundled engine to start under
the fresh `MARKOV_HOME`.
