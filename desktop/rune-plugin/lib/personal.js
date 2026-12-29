const { parseHttpUrl } = require("./url.js")

const MAX_HANDSHAKE = 8192
const MAX_STDERR = 4096
const DEFAULT_START_TIMEOUT_MS = 25000

function summarizeStderr(text) {
  const lines = String(text || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
  if (!lines.length) return ""
  return lines.slice(-3).join(" | ").slice(-240)
}

function parseReadyLine(text) {
  if (typeof text !== "string" || text.length > MAX_HANDSHAKE) throw new Error("INVALID_PERSONAL_HANDSHAKE")
  const end = text.indexOf("\n")
  if (end < 0) return null
  let ready
  try {
    ready = JSON.parse(text.slice(0, end).trim())
  } catch {
    throw new Error("INVALID_PERSONAL_HANDSHAKE")
  }
  if (
    !ready ||
    ready.protocol !== "markov.desktop/1" ||
    typeof ready.version !== "string" ||
    typeof ready.token !== "string" ||
    typeof ready.user_id !== "string" ||
    typeof ready.project_id !== "string" ||
    typeof ready.workspace_id !== "string"
  ) {
    throw new Error("INVALID_PERSONAL_HANDSHAKE")
  }
  let url
  try {
    url = parseHttpUrl(ready.url)
  } catch {
    throw new Error("INVALID_PERSONAL_HANDSHAKE")
  }
  if (url.protocol !== "http:" || url.hostname !== "127.0.0.1" || url.hasUserinfo) {
    throw new Error("INVALID_PERSONAL_HANDSHAKE")
  }
  return { ...ready, url: url.origin }
}

function startPersonal(Process, options = {}) {
  const handle = Process.Spawn({
    program: "markov-core",
    args: ["desktop-service", "--data-dir", options.dataDir],
    keepStdin: true,
    detached: false,
    encoding: "utf8",
  })
  let buffer = ""
  let stderr = ""
  let settled = false
  let timer = null
  let resolveReady
  let rejectReady
  const ready = new Promise((resolve, reject) => {
    resolveReady = resolve
    rejectReady = reject
  })

  const stop = () => {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
    try {
      handle.Write("", true)
    } catch {}
  }

  function finish(ok, value) {
    if (settled) return
    settled = true
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
    if (ok) resolveReady(value)
    else rejectReady(value)
  }

  const timeoutMs =
    typeof options.timeoutMs === "number" && options.timeoutMs > 0 ? options.timeoutMs : DEFAULT_START_TIMEOUT_MS
  if (typeof setTimeout === "function" && options.timeoutMs !== 0) {
    timer = setTimeout(() => {
      const detail = summarizeStderr(stderr)
      stop()
      finish(false, new Error(detail ? `PERSONAL_SERVICE_TIMEOUT: ${detail}` : "PERSONAL_SERVICE_TIMEOUT"))
    }, timeoutMs)
  }

  const onOutput = (stream, chunk) => {
    const text = String(chunk || "")
    if (stream === "stderr") {
      stderr = (stderr + text).slice(-MAX_STDERR)
      return
    }
    if (stream !== "stdout" || settled) return
    buffer += text
    if (buffer.length > MAX_HANDSHAKE) {
      stop()
      finish(false, new Error("INVALID_PERSONAL_HANDSHAKE"))
      return
    }
    if (!buffer.includes("\n")) return
    try {
      finish(true, parseReadyLine(buffer))
    } catch (error) {
      stop()
      finish(false, error)
    }
  }
  handle.Output.Connect(onOutput)

  if (handle.Exited && typeof handle.Exited.Connect === "function") {
    handle.Exited.Connect((exit) => {
      if (!settled) {
        const reason =
          (exit && exit.error) ||
          summarizeStderr(stderr) ||
          (exit && exit.code !== undefined && exit.code !== null ? `exit code ${exit.code}` : "exited")
        finish(false, new Error(`PERSONAL_SERVICE_EXITED: ${String(reason).slice(-240)}`))
      }
      if (typeof options.onExit === "function") {
        try {
          options.onExit(exit)
        } catch {}
      }
    })
  }

  return { handle, ready, stop }
}

module.exports = { parseReadyLine, startPersonal, summarizeStderr, MAX_HANDSHAKE, DEFAULT_START_TIMEOUT_MS }
