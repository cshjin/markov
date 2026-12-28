const MAX_HANDSHAKE = 8192
function parseReadyLine(text) {
  if (typeof text !== "string" || text.length > MAX_HANDSHAKE) throw new Error("INVALID_PERSONAL_HANDSHAKE")
  const end = text.indexOf("\n")
  if (end < 0) return null
  let ready
  try {
    ready = JSON.parse(text.slice(0, end))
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
  )
    throw new Error("INVALID_PERSONAL_HANDSHAKE")
  let url
  try {
    url = new URL(ready.url)
  } catch {
    throw new Error("INVALID_PERSONAL_HANDSHAKE")
  }
  if (url.protocol !== "http:" || url.hostname !== "127.0.0.1" || url.username || url.password)
    throw new Error("INVALID_PERSONAL_HANDSHAKE")
  return ready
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
  let resolveReady, rejectReady
  const ready = new Promise((resolve, reject) => {
    resolveReady = resolve
    rejectReady = reject
  })
  const onOutput = (stream, chunk) => {
    if (stream !== "stdout" || resolveReady === null) return
    buffer += String(chunk)
    if (buffer.length > MAX_HANDSHAKE) {
      rejectReady(new Error("INVALID_PERSONAL_HANDSHAKE"))
      resolveReady = null
      rejectReady = null
      return
    }
    if (!buffer.includes("\n")) return
    try {
      resolveReady(parseReadyLine(buffer))
      resolveReady = null
      rejectReady = null
    } catch (error) {
      rejectReady(error)
      resolveReady = null
      rejectReady = null
    }
  }
  handle.Output.Connect(onOutput)
  const stop = () => {
    try {
      handle.Write("", true)
    } catch {}
  }
  return { handle, ready, stop }
}
module.exports = { parseReadyLine, startPersonal, MAX_HANDSHAKE }
