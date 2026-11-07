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
