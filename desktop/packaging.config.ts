import type { Configuration } from "electron-builder"
import { getConfig } from "./electron-builder.config"

const upstream = getConfig()

const appId = "org.markovstudio.desktop"

export default {
  ...upstream,
  appId,
  productName: "MarkovStudio",
  artifactName: "MarkovStudio-${version}-${os}-${arch}.${ext}",
  copyright: "Copyright © 2026 Markov contributors. Includes OpenCode (MIT).",
  publish: null,
  // MarkovStudio registers its own scheme; it never takes over an installed OpenCode's opencode:// handler.
  protocols: { name: "MarkovStudio", schemes: ["markovstudio"] },
  extraMetadata: {
    ...upstream.extraMetadata,
    name: "markovstudio",
    version: process.env.MARKOV_STUDIO_VERSION,
    description: "MarkovStudio: collaborative research with your agents",
    author: { name: "Markov contributors" },
    homepage: "https://github.com/cshjin/markov",
    desktopName: `${appId}.desktop`,
  },
  files: [...(upstream.files ?? []), "!resources/markov{,/**/*}"],
  extraResources: [
    { from: "resources", to: "", filter: ["opencode-cli", "opencode-cli.exe", "opencode-cli.version"] },
    { from: "resources/markov", to: "markov" },
  ],
  linux: {
    ...upstream.linux,
    executableName: "markovstudio",
    target: ["tar.gz", "AppImage"],
    desktop: { entry: { StartupWMClass: appId } },
  },
  win: {
    ...upstream.win,
    target: ["zip"],
  },
} satisfies Configuration
