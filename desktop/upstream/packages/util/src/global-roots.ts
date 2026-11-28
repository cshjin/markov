import os from "os"
import path from "path"

const home = os.homedir()
const data = process.env.XDG_DATA_HOME || (home ? path.join(home, ".local", "share") : undefined)
const cache = process.env.XDG_CACHE_HOME || (home ? path.join(home, ".cache") : undefined)
const config = process.env.XDG_CONFIG_HOME || (home ? path.join(home, ".config") : undefined)
const state = process.env.XDG_STATE_HOME || (home ? path.join(home, ".local", "state") : undefined)

/**
 * The XDG base directories that root opencode's global paths.
 *
 * MarkovStudio builds this engine from the pinned source and sets MARKOV_ENGINE_ROOT for its own
 * process only. The engine's data, config, state and cache then live under that root, while every
 * command it starts (terminals, git, MCP servers) keeps the host's XDG directories.
 */
export function roots(app: string) {
  const engine = process.env.MARKOV_ENGINE_ROOT?.trim()

  if (engine) {
    const root = path.resolve(engine)

    return {
      data: path.join(root, "data", app),
      cache: path.join(root, "cache", app),
      config: path.join(root, "config", app),
      state: path.join(root, "state", app),
      tmp: path.join(root, "tmp", app),
    }
  }

  return {
    data: path.join(data!, app),
    cache: path.join(cache!, app),
    config: path.join(config!, app),
    state: path.join(state!, app),
    tmp: path.join(os.tmpdir(), app),
  }
}
