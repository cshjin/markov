import fs from "node:fs"
import { createServer } from "node:net"
import path from "node:path"
import { Option, Schema } from "effect"

/** Where MarkovStudio's engine keeps its own configuration, database, service registration and temp files. */
export type MarkovEngine = {
  readonly home: string
  readonly root: string
  readonly file: string
  readonly env: Readonly<Record<string, string>>
}

const PortAddress = Schema.Struct({ port: Schema.Number })

const ServiceConfig = Schema.Record(Schema.String, Schema.Json)

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = createServer()
    server.unref()
    server.once("error", reject)
    server.listen(0, "127.0.0.1", () => {
      const address = Option.getOrUndefined(Schema.decodeUnknownOption(PortAddress)(server.address()))
      const port = address?.port ?? 0

      server.close(() => (port ? resolve(port) : reject(new Error("No free port"))))
    })
  })
}

function occupied(port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const server = createServer()
    server.once("error", () => resolve(true))
    server.listen(port, "127.0.0.1", () => server.close(() => resolve(false)))
  })
}

/**
 * The engine's default port is shared with a normal OpenCode install. Give MarkovStudio's own service a
 * free port in its isolated configuration, so both engines can run at once without competing.
 */
export async function ensureEnginePort(engine: MarkovEngine): Promise<void> {
  const directory = path.join(engine.root, "config", "opencode")
  const file = path.join(directory, "service.json")
  const registration = path.join(engine.root, "state", "opencode", "service.json")

  if (fs.existsSync(registration)) return

  fs.mkdirSync(directory, { recursive: true })

  const config = (() => {
    try {
      return Option.getOrElse(
        Schema.decodeUnknownOption(ServiceConfig)(JSON.parse(fs.readFileSync(file, "utf8"))),
        () => Schema.decodeUnknownSync(ServiceConfig)({}),
      )
    } catch {
      // A missing configuration is the normal first launch.
      return Schema.decodeUnknownSync(ServiceConfig)({})
    }
  })()

  const current = Option.getOrUndefined(Schema.decodeUnknownOption(Schema.Number)(config.port))

  if (current !== undefined && !(await occupied(current))) return

  const port = await freePort()

  fs.writeFileSync(file, JSON.stringify({ ...config, port }, null, 2), { mode: 0o600 })
}

/**
 * The bundled engine is the official OpenCode binary, so its directories move by environment. Only the
 * engine process and the commands it starts receive these roots; the desktop app keeps the user's own
 * XDG directories, and nothing outside MarkovStudio changes.
 */
export function markovEngine(home = process.env.MARKOV_HOME): MarkovEngine | undefined {
  const trimmed = home?.trim()

  if (!trimmed) return undefined

  const root = path.join(trimmed, "engine")

  return {
    home: trimmed,
    root,
    file: path.join(root, "state", "opencode", "service.json"),
    env: {
      MARKOV_ENGINE_ROOT: root,
      OPENCODE_CONFIG_DIR: path.join(root, "config", "opencode"),
      OPENCODE_DB: path.join(root, "data", "opencode", "opencode.db"),
    },
  }
}

/**
 * Resolves MarkovStudio's isolated engine unless an unpackaged development override (reused server,
 * isolated dev server, local server channel) or a test root that cleared MARKOV_HOME owns routing.
 * Packaged builds always manage MarkovStudio's own engine when MARKOV_HOME is set.
 */
export function activeMarkovEngine(input: {
  readonly packaged: boolean
  readonly env?: NodeJS.ProcessEnv
}): MarkovEngine | undefined {
  const env = input.env ?? process.env

  if (!input.packaged) {
    if (env.OPENCODE_DESKTOP_SERVER_CHANNEL === "local") return undefined
    if (env.OPENCODE_DESKTOP_REUSE_SERVER === "1") return undefined
    if (env.OPENCODE_DESKTOP_ISOLATED_SERVER === "1") return undefined
  }

  const home = env.MARKOV_HOME?.trim()

  return home ? markovEngine(home) : undefined
}
