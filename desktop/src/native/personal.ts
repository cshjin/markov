import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process"
import { Schema } from "effect"
import { HubError, HubClient } from "./http.ts"
import { Id } from "./contract.ts"

const Ready = Schema.Struct({
  protocol: Schema.Literal("markov.desktop/1"),
  version: Schema.String,
  url: Schema.String,
  token: Schema.String,
  user_id: Id,
  project_id: Id,
  workspace_id: Id,
})

export type PersonalReady = typeof Ready.Type

export class PersonalService {
  private process?: ChildProcessWithoutNullStreams
  private pending?: Promise<PersonalReady>
  private endpoint?: PersonalReady
  private closed = false
  private readonly command: readonly string[]
  private readonly directory: string
  private readonly changed: (status: "stopped" | "starting" | "ready" | "failed") => void

  constructor(
    command: readonly string[],
    directory: string,
    changed: (status: "stopped" | "starting" | "ready" | "failed") => void,
  ) {
    if (!command.length || command.some((part) => !part || part.includes("\0")))
      throw new HubError("INVALID_BACKEND_COMMAND")
    this.command = command
    this.directory = directory
    this.changed = changed
  }

  ensure(): Promise<PersonalReady> {
    if (this.closed) return Promise.reject(new HubError("DESKTOP_CLOSED"))

    if (this.endpoint) return Promise.resolve(this.endpoint)

    if (this.pending) return this.pending
    this.changed("starting")

    const env = Object.fromEntries(
      Object.entries(process.env).filter(([key]) =>
        [
          "PATH",
          "LANG",
          "LC_ALL",
          "SYSTEMROOT",
          "WINDIR",
          "TEMP",
          "TMP",
          "TMPDIR",
          "PATHEXT",
          "USERPROFILE",
          "HOMEDRIVE",
          "HOMEPATH",
        ].includes(key.toUpperCase()),
      ),
    )

    const child = spawn(this.command[0], [...this.command.slice(1), "desktop-service", "--data-dir", this.directory], {
      env,
      windowsHide: true,
      stdio: "pipe",
    })

    this.process = child
    child.stderr.resume() // Service errors are surfaced as codes; credentials/paths are never logged.

    const pending = new Promise<PersonalReady>((resolve, reject) => {
      const timer = setTimeout(() => reject(new HubError("PERSONAL_START_TIMEOUT")), 20000)
      const chunks: Buffer[] = []

      const receive = (chunk: Buffer) => {
        chunks.push(chunk)
        const text = Buffer.concat(chunks).toString("utf8")

        if (text.length > 8192) return reject(new HubError("INVALID_PERSONAL_HANDSHAKE"))

        if (!text.includes("\n")) return
        child.stdout.removeListener("data", receive)
        clearTimeout(timer)

        try {
          const ready = Schema.decodeUnknownSync(Ready)(JSON.parse(text.slice(0, text.indexOf("\n"))))
          const url = new URL(ready.url)

          if (url.protocol !== "http:" || url.hostname !== "127.0.0.1") throw new HubError("INVALID_PERSONAL_HANDSHAKE")
          resolve(ready)
        } catch {
          reject(new HubError("INVALID_PERSONAL_HANDSHAKE"))
        }
      }

      child.stdout.on("data", receive)
      child.once("error", () => {
        clearTimeout(timer)
        reject(new HubError("PERSONAL_START_FAILED"))
      })
      child.once("exit", () => {
        clearTimeout(timer)
        reject(new HubError("PERSONAL_SERVICE_STOPPED"))
      })
    })

    child.once("exit", () => {
      if (this.process !== child) return
      this.endpoint = undefined
      this.pending = undefined

      if (!this.closed) this.changed("stopped")
    })
    this.pending = pending
      .then(async (ready) => {
        await new HubClient(ready.url, ready.token).request("/me", Schema.JsonObject)

        if (this.closed) throw new HubError("DESKTOP_CLOSED")
        this.endpoint = ready
        this.changed("ready")

        return ready
      })
      .catch((error) => {
        child.stdin.end()
        child.kill()
        this.pending = undefined

        if (!this.closed) this.changed("failed")
        throw error
      })

    return this.pending
  }

  async close() {
    this.closed = true
    this.endpoint = undefined
    const child = this.process

    if (!child || child.exitCode !== null) return
    child.stdin.end()
    await new Promise<void>((resolve) => {
      const timer = setTimeout(() => {
        child.kill("SIGKILL")
        resolve()
      }, 2000)

      child.once("exit", () => {
        clearTimeout(timer)
        resolve()
      })
    })
    this.changed("stopped")
  }
}
