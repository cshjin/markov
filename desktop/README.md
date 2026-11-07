# OpenCode-native MarkovStudio

This directory owns MarkovStudio's native OpenCode V2 extension and downstream
desktop overlay. `upstream.json` pins the exact upstream source and SDK contract.
The fork retains OpenCode's session, provider, local-service and remote-runtime
experience, and adds collaboration through native GUI contributions.

The maintained integration belongs here rather than in a copied upstream tree.
The prepared upstream checkout is a build artifact. Changes to upstream source
are narrow, version-checked overlays; an installed plugin bundle is also useful
for compatibility testing. See the [architecture and scope](../docs/opencode-desktop.md).

The upstream OpenCode code is MIT-licensed; its notice is retained in
`UPSTREAM-LICENSE`. Markov-specific source keeps this repository's license.
No OpenCode private database, user config, provider credential or session export
is part of this source tree.

## Build and verification

Use the maintained [desktop guide](../docs/opencode-desktop.md#build-and-open) or
[中文指南](../docs/opencode-desktop.zh-CN.md). From the repository root, with the
pinned Bun 1.4.4 on `PATH`:

```bash
uv sync --all-extras --all-groups
uv run --all-extras --group desktop-build python scripts/build_desktop.py \
  --source .markov/opencode-source
```

The Linux x64 archive/AppImage and Windows x64 portable ZIP include the standalone
personal service, migrations and research web assets. Windows builds run on Windows;
use `--target zip`. Outputs and source/lockfile fingerprints are written to
`.markov/releases/native/`.

```bash
npm --prefix desktop run typecheck
npm --prefix desktop test
MARKOV_OPENCODE_SOURCE=/absolute/prepared/source npm --prefix desktop run test:native
MARKOV_OPENCODE_SOURCE=/absolute/prepared/source npm --prefix desktop run test:desktop
```

The Node contracts exercise decoded native IPC with real HTTP services. The native
transport scenario uses an isolated real OpenCode server and localhost model fixture;
the Electron smoke exercises the actual native panel and main-process bridge. Set
`MARKOV_DESKTOP_EXECUTABLE` to an unpacked `markovstudio` or `MarkovStudio.exe` executable to run that smoke
against the packaged sidecar instead of the development Python command.

`overlay.json` also keeps upstream's source-checked plugin documentation synchronized.
The preparation script records ownership hashes in the checkout's Git metadata and
rejects unrelated edits. Its only native-source normalization removes relative TS
extensions for upstream's declaration-emitting compiler.
