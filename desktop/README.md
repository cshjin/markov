# MarkovStudio desktop

This directory owns MarkovStudio, the downstream distribution of the OpenCode **v2.6.7**
Rust/Rune desktop (pinned in `upstream.json`). The bundled OpenCode engine keeps
its private sessions, providers and configuration; MarkovStudio supplies
the visible identity, the Local/Server location model, isolated `~/.markov` storage, and
the embedded Markov workspace over CEF with host-only per-origin auth. See the
[desktop guide](../docs/opencode-desktop.md).

The maintained integration belongs here rather than in a copied upstream tree. The
prepared upstream checkout is a build artifact:

| Source | Applied to the pinned checkout as |
| --- | --- |
| `rune-plugin/` | Bundled MarkovStudio Rune plugin (`packages/desktop/plugins/markovstudio`, contract `1.23`), including its prebaked dormancy record |
| `overlay.json` replacements | Exact anchored edits across the Rust/Rune workspace and CLI; preparation stops when an anchor changes |
| `overlay.json` rebrand rules | Product-name changes across JSON locale files, skipping excluded keys, with a pinned total count |
| `upstream/` | Whole-file replacements and additions at the same upstream path (MarkovStudio home isolation, CEF `originAuthRef` auth/policy, third-party import feature, `drafts.sqlite` migrator, About page, icons, identity marks) |
| `upstream.lock.json` | The SHA-256 of each pinned original that `upstream/` replaces (`null` for additions) |

Regenerate brand assets from `web/public/markov.svg` and record replaced originals from
the repository root:

```bash
uv run --with pillow python scripts/brand_assets.py --source .markov/opencode-source
uv run python scripts/prepare_opencode.py --source .markov/opencode-source --lock
```

An upstream upgrade fails on a changed anchor, a different rebrand count or a changed
original under a replacement until the downstream change is reviewed. Preparation
records ownership hashes in the checkout's Git metadata, rejects unrelated edits, and
restores the pinned original when a replacement is released.

The upstream OpenCode code is MIT-licensed; its notice is retained in `UPSTREAM-LICENSE`
and on the About page. Markov-specific source keeps this repository's license. No
OpenCode private database, user config, provider credential or session export is part of
this source tree.

## Data home and imports

MarkovStudio keeps its own data under `~/.markov` (Windows: `%USERPROFILE%\.markov`;
`MARKOV_HOME` overrides it): `desktop/` for the Rune database (`opencode.sqlite`),
plugin data and isolated CEF browser-engine state (`desktop/browser-engine/`), `engine/`
for the bundled OpenCode engine, `personal/` for the personal research service, and
`imports/` for the import ledger (`imports.jsonl`). On first launch after upgrading from
Electron `v2.5.1`, MarkovStudio safely migrates `plugin.markovstudio` bindings and
pending outbox receipts from `desktop/drafts.sqlite` without modifying `drafts.sqlite` or
carrying plaintext credentials.

The native `markov-import` feature (`upstream/packages/desktop/features/markov-import/`)
scans projects from OpenCode, Claude Code and Antigravity on explicit user request, and
can copy an OpenCode `opencode.json(c)` into `<home>/engine/config/opencode/`. Only
project names, folders and configuration are read; conversations and separate credential
stores are never imported (opting into **Import OpenCode configuration** copies
`opencode.json(c)` verbatim, including any inline keys or tokens).

## Build and verification

Use the maintained [desktop guide](../docs/opencode-desktop.md#build-and-open) or
[中文指南](../docs/opencode-desktop.zh-CN.md). Source builds target **Linux x64**,
**Windows x64**, and **macOS x64** with zero monolithic `.zip` packages, requiring
**Rust 1.99.1**, **Bun 1.4.4**, Node 24+, Python 3.12+ (`uv`), CMake, Ninja, and `zstd`:

```bash
uv sync --all-extras --all-groups
uv run --all-extras --group desktop-build python scripts/build_desktop.py \
  --source .markov/opencode-source
```

Outputs are written to `.markov/releases/rune/` with LF `.sha256` sidecars and
`build.json`:

- **Windows x64**: `MarkovStudio-0.2.0-alpha.5-windows-x64-setup.exe` + `.tar.zst`
- **Linux x64**: `MarkovStudio-0.2.0-alpha.5-linux-x64.AppImage` + `.tar.zst` (+ `--target deb`)
- **macOS x64**: `MarkovStudio-0.2.0-alpha.5-macos-x64.dmg` + `.tar.zst`

Run the plugin typecheck, plugin contract tests, and Python packaging/installer tests:

```bash
npm --prefix desktop run typecheck
npm --prefix desktop test
uv run pytest tests/test_desktop_prepare.py tests/test_desktop_service.py tests/test_rune_desktop_build.py tests/test_install_scripts.py
```
