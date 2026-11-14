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
  if (!home) return undefined

  const root = path.join(home, "engine")
  const tmp = path.join(root, "tmp")

  return {
    home,
    root,
    file: path.join(root, "state", "opencode", "service.json"),
    env: {
      XDG_DATA_HOME: path.join(root, "data"),
      XDG_CONFIG_HOME: path.join(root, "config"),
      XDG_STATE_HOME: path.join(root, "state"),
      XDG_CACHE_HOME: path.join(root, "cache"),
      TMPDIR: tmp,
      TMP: tmp,
      TEMP: tmp,
    },
  }
}
