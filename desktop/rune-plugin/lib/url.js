// Pure-ES2022 HTTP(S) URL parser for Psychoscript (no DOM `URL` global required).

const LOOPBACK = new Set(["127.0.0.1", "localhost", "[::1]"])
const URL_RE = /^(https?):\/\/([^/?#]+)(\/[^?#]*)?(\?[^#]*)?(#.*)?$/i
const CONTROL_OR_SPACE_RE = /[\u0000-\u0020\u007f]/

function isLoopbackHost(hostname) {
  return LOOPBACK.has(String(hostname || "").toLowerCase())
}

function parseHttpUrl(value) {
  if (typeof value !== "string" || !value || value.length > 2048 || CONTROL_OR_SPACE_RE.test(value)) {
    throw new Error("INVALID_URL")
  }
  const match = URL_RE.exec(value)
  if (!match) throw new Error("INVALID_URL")
  const protocol = `${match[1].toLowerCase()}:`
  const authority = match[2]
  const pathname = match[3] || ""
  const search = match[4] || ""
  const hash = match[5] || ""

  const hasUserinfo = authority.includes("@")
  const hostPort = hasUserinfo ? authority.slice(authority.lastIndexOf("@") + 1) : authority
  if (!hostPort) throw new Error("INVALID_URL")

  let hostname
  let port = ""
  if (hostPort.startsWith("[")) {
    const end = hostPort.indexOf("]")
    if (end < 2) throw new Error("INVALID_URL")
    hostname = hostPort.slice(0, end + 1).toLowerCase()
    const rest = hostPort.slice(end + 1)
    if (rest) {
      if (!rest.startsWith(":")) throw new Error("INVALID_URL")
      port = rest.slice(1)
    }
    if (!/^\[[0-9a-f:.]+\]$/.test(hostname)) throw new Error("INVALID_URL")
  } else {
    const colon = hostPort.indexOf(":")
    if (colon >= 0) {
      if (hostPort.indexOf(":", colon + 1) >= 0) throw new Error("INVALID_URL")
      hostname = hostPort.slice(0, colon).toLowerCase()
      port = hostPort.slice(colon + 1)
    } else {
      hostname = hostPort.toLowerCase()
    }
    if (!hostname || !/^[a-z0-9.-]+$/.test(hostname) || hostname.startsWith(".") || hostname.endsWith(".")) {
      throw new Error("INVALID_URL")
    }
  }

  if (port !== "") {
    if (!/^\d{1,5}$/.test(port)) throw new Error("INVALID_URL")
    const num = Number(port)
    if (!Number.isInteger(num) || num < 1 || num > 65535) throw new Error("INVALID_URL")
    port = String(num)
  }

  const defaultPort = protocol === "https:" ? "443" : "80"
  const canonicalPort = port && port !== defaultPort ? `:${port}` : ""
  const origin = `${protocol}//${hostname}${canonicalPort}`
  const href = `${origin}${pathname || "/"}${search}${hash}`

  return {
    protocol,
    hostname,
    port: port === defaultPort ? "" : port,
    rawPort: port,
    hasUserinfo,
    origin,
    pathname,
    search,
    hash,
    href,
  }
}

module.exports = { parseHttpUrl, isLoopbackHost, LOOPBACK }
