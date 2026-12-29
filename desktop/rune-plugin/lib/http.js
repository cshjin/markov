const { isLoopbackHost, parseHttpUrl } = require("./url.js")

function originOf(value) {
  if (typeof value !== "string" || value.length > 2000) throw new Error("INVALID_HUB_ADDRESS")
  let u
  try {
    u = parseHttpUrl(value)
  } catch {
    throw new Error("INVALID_HUB_ADDRESS")
  }
  if (u.hasUserinfo || u.search || u.hash || (u.pathname !== "" && u.pathname !== "/")) {
    throw new Error("INVALID_HUB_ADDRESS")
  }
  if (u.protocol !== "https:" && !(u.protocol === "http:" && isLoopbackHost(u.hostname))) {
    throw new Error("HTTPS_OR_LOOPBACK_REQUIRED")
  }
  return u.origin
}

function errorCode(response) {
  const body = response && response.json
  return body && body.error && typeof body.error.code === "string"
    ? body.error.code
    : (response && response.error) || `HTTP_${(response && response.status) || 0}`
}

function validateApiPath(path) {
  if (
    typeof path !== "string" ||
    !path.startsWith("/v1/") ||
    path.startsWith("//") ||
    path.includes("\\") ||
    /[\u0000-\u0020\u007f]/.test(path)
  ) {
    throw new Error("INVALID_HUB_PATH")
  }
  const [pathname] = path.split(/[?#]/, 1)
  if (/%(?:2e|2f|5c)/i.test(pathname)) {
    throw new Error("INVALID_HUB_PATH")
  }
  const segments = pathname.split("/")
  if (segments.some((seg) => seg === ".." || seg === ".")) {
    throw new Error("INVALID_HUB_PATH")
  }
}

function createHubClient(baseUrl, token, fetchAsync) {
  const origin = originOf(baseUrl)
  if (typeof fetchAsync !== "function") throw new Error("HTTP_UNAVAILABLE")
  async function request(path, options = {}) {
    validateApiPath(path)
    const fullUrl = `${origin}${path}`
    const parsed = parseHttpUrl(fullUrl)
    if (parsed.origin !== origin || !parsed.pathname.startsWith("/v1/")) throw new Error("INVALID_HUB_PATH")
    const headers = { "X-Markov-Client": "markovstudio", "Content-Type": "application/json" }
    if (token) headers.Authorization = `Bearer ${token}`
    if (options.idempotencyKey) headers["Idempotency-Key"] = options.idempotencyKey
    const response = await fetchAsync({
      url: parsed.href,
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

function validateDeviceCode(value, expectedOrigin) {
  if (
    !value ||
    typeof value.device_code !== "string" ||
    !value.device_code ||
    typeof value.verification_uri !== "string" ||
    typeof value.expires_in !== "number" ||
    !Number.isFinite(value.expires_in) ||
    value.expires_in <= 0
  ) {
    throw new Error("INVALID_DEVICE_CODE")
  }
  let url
  try {
    url = parseHttpUrl(value.verification_uri)
  } catch {
    throw new Error("INVALID_DEVICE_CODE_URL")
  }
  if (url.hasUserinfo) throw new Error("INVALID_VERIFICATION_ADDRESS")
  if (url.protocol !== "https:" && !(url.protocol === "http:" && isLoopbackHost(url.hostname))) {
    throw new Error("INVALID_DEVICE_CODE_URL")
  }
  if (expectedOrigin && url.origin !== expectedOrigin) {
    throw new Error("INVALID_VERIFICATION_ADDRESS")
  }
  return {
    ...value,
    verification_uri: url.href,
  }
}

module.exports = { createHubClient, originOf, validateDeviceCode }
