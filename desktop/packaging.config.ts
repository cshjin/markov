import type { Configuration } from "electron-builder"
import { getConfig } from "./electron-builder.config"

const upstream = getConfig()

const appId = "org.markovstudio.desktop"

export default {
  ...upstream,
  appId,
  productName: "MarkovStudio",
  artifactName: "MarkovStudio-${version}-${os}-${arch}.${ext}",
  publish: null,
  extraMetadata: {
    ...upstream.extraMetadata,
    name: "markovstudio",
    version: process.env.MARKOV_STUDIO_VERSION,
    description: "OpenCode-native collaborative research workbench",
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
