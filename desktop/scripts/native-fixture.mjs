import { createServer } from "node:http"
import { createServer as createSocket } from "node:net"
import { mkdir, mkdtemp, writeFile } from "node:fs/promises"
import { existsSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { randomBytes } from "node:crypto"
import { spawn } from "node:child_process"

export function temporaryDirectory(prefix) {
  return mkdtemp(join(existsSync("/tmp/opencode") ? "/tmp/opencode" : tmpdir(), prefix))
}

export async function bounded(promise, milliseconds) {
  let timer
  try {
    return await Promise.race([
      promise,
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error("Fixture deadline exceeded")), milliseconds)
      }),
    ])
  } finally {
    clearTimeout(timer)
  }
}

export async function fixtureModel() {
  const requests = []
  const held = []
  const server = createServer(async (request, response) => {
    const parts = []
    for await (const part of request) parts.push(part)
    const body = JSON.parse(Buffer.concat(parts).toString() || "{}")
    requests.push(body)
    const gate = held.shift()
    if (gate) {
      response.once("close", gate.closed.resolve)
      gate.received.resolve(body)
      await Promise.race([gate.released.promise, gate.closed.promise])
      if (response.destroyed) return
    }
    const shared = JSON.stringify(body.messages).includes("You are a named personal agent participating in Markov")
    const content = shared
      ? JSON.stringify({
          summary: "Controlled OpenCode runtime fixture: shared evidence was received. No experiment was run.",
          citations: ["checkpoint"],
          unknowns: ["Scientific validity requires the referenced experiments."],
        })
      : "Private session fixture response. This is controlled test output."
    const data = {
      id: "fixture-completion",
      object: "chat.completion",
      created: 1,
      model: "fixture",
      choices: [{ index: 0, message: { role: "assistant", content }, finish_reason: "stop" }],
      usage: { prompt_tokens: 10, completion_tokens: 10, total_tokens: 20 },
    }
    if (body.stream) {
      response.writeHead(200, { "Content-Type": "text/event-stream" })
      response.write(
        `data: ${JSON.stringify({ ...data, object: "chat.completion.chunk", choices: [{ index: 0, delta: { role: "assistant", content }, finish_reason: null }] })}\n\n`,
      )
      response.end(
        `data: ${JSON.stringify({ ...data, object: "chat.completion.chunk", choices: [{ index: 0, delta: {}, finish_reason: "stop" }] })}\n\ndata: [DONE]\n\n`,
      )
      return
    }
    response.writeHead(200, { "Content-Type": "application/json" })
    response.end(JSON.stringify(data))
  })
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve))
  const address = server.address()
  if (!address || typeof address === "string") throw new Error("Model fixture failed to bind")
  return {
    url: `http://127.0.0.1:${address.port}/v1`,
    requests,
    holdNext() {
      const gate = {
        received: Promise.withResolvers(),
        released: Promise.withResolvers(),
        closed: Promise.withResolvers(),
      }
      held.push(gate)
      return { received: gate.received.promise, closed: gate.closed.promise, release: gate.released.resolve }
    },
    close: () =>
      new Promise((resolve) => {
        server.close(resolve)
        server.closeAllConnections()
      }),
  }
}

export async function freePort() {
  const socket = createSocket()
  await new Promise((resolve) => socket.listen(0, "127.0.0.1", resolve))
  const address = socket.address()
  if (!address || typeof address === "string") throw new Error("Port allocation failed")
  await new Promise((resolve) => socket.close(resolve))
  return address.port
}

export async function isolatedEnvironment(root, model) {
  const environment = Object.fromEntries(
    Object.entries(process.env).filter(([key]) =>
      [
        "PATH",
        "LANG",
        "LC_ALL",
        "LD_LIBRARY_PATH",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "TMPDIR",
      ].includes(key.toUpperCase()),
    ),
  )
  // Windows Known Folder lookups require the directories of the isolated profile to exist.
  for (const path of [
    "data",
    "config",
    "cache",
    "state",
    "home",
    "home/Documents",
    "home/Desktop",
    "home/Downloads",
    "project",
  ])
    await mkdir(join(root, path), { recursive: true })
  const configuration = {
    $schema: "https://opencode.ai/config.json",
    update: "disable",
    model: "markov-fixture/fixture",
    snapshots: false,
    policies: [
      { action: "provider.use", resource: "*", effect: "deny" },
      { action: "provider.use", resource: "markov-fixture", effect: "allow" },
    ],
    providers: {
      "markov-fixture": {
        name: "Controlled local fixture",
        package: "@opencode/ai/providers/openai-compatible",
        settings: { baseURL: model, apiKey: randomBytes(24).toString("hex") },
        models: { fixture: { name: "Fixture", limit: { context: 128000, output: 4096 } } },
      },
    },
  }
  await writeFile(join(root, "config", "opencode.json"), JSON.stringify(configuration))
  return {
    ...environment,
    HOME: join(root, "home"),
    USERPROFILE: join(root, "home"),
    APPDATA: join(root, "config"),
    LOCALAPPDATA: join(root, "cache"),
    XDG_CONFIG_HOME: join(root, "config"),
    XDG_CACHE_HOME: join(root, "cache"),
    XDG_DATA_HOME: join(root, "data"),
    XDG_STATE_HOME: join(root, "state"),
    OPENCODE_CONFIG_DIR: join(root, "config"),
    OPENCODE_CONFIG_CONTENT: JSON.stringify(configuration),
    OPENCODE_TEST_HOME: join(root, "home"),
    OPENCODE_DB: join(root, "opencode.sqlite3"),
    OPENCODE_DISABLE_MODELS_FETCH: "true",
    OPENCODE_DISABLE_FILEWATCHER: "true",
    PYTHON_DOTENV_DISABLED: "1",
    PYTHONUTF8: "1",
  }
}

export function command(binary, args, environment, timeout = 20000) {
  return new Promise((resolve, reject) => {
    const child = spawn(binary, args, { env: environment, stdio: ["ignore", "pipe", "pipe"], windowsHide: true })
    const timer = setTimeout(() => {
      child.kill("SIGKILL")
      reject(new Error("Fixture command timed out"))
    }, timeout)
    let output = ""
    child.stdout.on("data", (data) => {
      output += data.toString()
    })
    child.stderr.resume()
    child.once("error", (error) => {
      clearTimeout(timer)
      reject(error)
    })
    child.once("exit", (code) => {
      clearTimeout(timer)
      code === 0 ? resolve(output.trim()) : reject(new Error(`Fixture command failed (${code})`))
    })
  })
}
