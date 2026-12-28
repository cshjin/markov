const LOOPBACK = new Set(["127.0.0.1", "localhost", "[::1]"])

function originOf(value) {
  if (typeof value !== "string" || value.length > 2000) throw new Error("INVALID_HUB_ADDRESS")
  let u
  try {
    u = new URL(value)
  } catch {
    throw new Error("INVALID_HUB_ADDRESS")
  }
  if (u.username || u.password || u.search || u.hash || !["", "/"].includes(u.pathname))
    throw new Error("INVALID_HUB_ADDRESS")
  if (u.protocol !== "https:" && !(u.protocol === "http:" && LOOPBACK.has(u.hostname)))
    throw new Error("HTTPS_OR_LOOPBACK_REQUIRED")
  return u.origin
}

function errorCode(response) {
  const body = response && response.json
  return body && body.error && typeof body.error.code === "string"
    ? body.error.code
    : (response && response.error) || `HTTP_${(response && response.status) || 0}`
}

function createHubClient(baseUrl, token, fetchAsync) {
  const origin = originOf(baseUrl)
  if (typeof fetchAsync !== "function") throw new Error("HTTP_UNAVAILABLE")
  async function request(path, options = {}) {
    if (typeof path !== "string" || !path.startsWith("/v1/") || path.startsWith("//"))
      throw new Error("INVALID_HUB_PATH")
    const url = new URL(path, origin)
    if (url.origin !== origin || !url.pathname.startsWith("/v1/")) throw new Error("INVALID_HUB_PATH")
    const headers = { "X-Markov-Client": "markovstudio", "Content-Type": "application/json" }
    if (token) headers.Authorization = `Bearer ${token}`
    if (options.idempotencyKey) headers["Idempotency-Key"] = options.idempotencyKey
    const response = await fetchAsync({
      url: url.href,
      method: options.method || "GET",
      headers,
      json: options.data,
      timeout: options.timeout || 20,
    })
    if (!response || typeof response.status !== "number") throw new Error("INVALID_HTTP_RESPONSE")
    if (response.status >= 300 && response.status < 400) throw new Error("REDIRECT_REFUSED")
    if (!response.ok) throw new Error(errorCode(response))
    return response.json === undefined ? response.text : response.json
  }
  return { origin, request }
}

function validateDeviceCode(value) {
  if (
    !value ||
    typeof value.device_code !== "string" ||
    typeof value.verification_uri !== "string" ||
    typeof value.expires_in !== "number"
  )
    throw new Error("INVALID_DEVICE_CODE")
  const url = new URL(value.verification_uri)
  if (url.protocol !== "https:" && !(url.protocol === "http:" && LOOPBACK.has(url.hostname)))
    throw new Error("INVALID_DEVICE_CODE_URL")
  return value
}

module.exports = { createHubClient, originOf, validateDeviceCode }
