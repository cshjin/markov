import { Option, Schema } from "effect"

export class HubError extends Error {
  readonly code: string
  readonly status: number

  constructor(code: string, status = 0) {
    super(code)
    this.name = "HubError"
    this.code = code
    this.status = status
  }
}

export function hubOrigin(value: string) {
  const parsed = URL.parse(value)

  if (
    !parsed ||
    value.length > 2000 ||
    parsed.username ||
    parsed.password ||
    parsed.search ||
    parsed.hash ||
    !["", "/"].includes(parsed.pathname)
  )
    throw new HubError("INVALID_HUB_ADDRESS")
  const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(parsed.hostname)

  if (parsed.protocol !== "https:" && !(parsed.protocol === "http:" && loopback))
    throw new HubError("HTTPS_OR_LOOPBACK_REQUIRED")

  return parsed.origin
}

export class HubClient {
  readonly origin: string
  private readonly credential: string

  constructor(origin: string, credential = "") {
    this.origin = hubOrigin(origin)
    this.credential = credential
  }

  /** Main-process-only headers for the isolated research web view's own API origin. */
  authorize(url: string): Record<string, string> {
    const target = URL.parse(url)

    return target?.origin === this.origin && target.pathname.startsWith("/v1/") && this.credential
      ? { Authorization: `Bearer ${this.credential}` }
      : {}
  }

  async request<S extends Schema.ConstraintCodec<unknown, unknown>>(
    path: string,
    schema: S,
    options: {
      method?: string
      data?: Schema.Json
      operation?: string
      version?: number
      signal?: AbortSignal
    } = {},
  ): Promise<S["Type"]> {
    const body = options.data === undefined ? undefined : JSON.stringify(options.data)

    if (body && Buffer.byteLength(body, "utf8") > 5 * 1024 * 1024) throw new HubError("REQUEST_TOO_LARGE")

    const headers = new Headers({
      "X-Markov-Client": "opencode",
      "Content-Type": "application/json",
    })

    if (this.credential) headers.set("Authorization", `Bearer ${this.credential}`)

    if (options.operation) headers.set("Idempotency-Key", options.operation)

    if (options.version !== undefined) headers.set("If-Match", String(options.version))
    const signal = AbortSignal.any([AbortSignal.timeout(20000), ...(options.signal ? [options.signal] : [])])

    const response = await fetch(this.origin + "/v1" + path, {
      method: options.method ?? "GET",
      body,
      headers,
      signal,
      redirect: "error",
    }).catch(() => {
      throw new HubError(signal.aborted ? "REQUEST_INTERRUPTED" : "HUB_OFFLINE")
    })

    const reader = response.body?.getReader()

    if (!reader) throw new HubError("INVALID_HUB_RESPONSE")
    const chunks: Uint8Array[] = []
    let size = 0

    while (true) {
      const part = await reader.read()

      if (part.done) break
      size += part.value.byteLength

      if (size > 8 * 1024 * 1024) {
        await reader.cancel()
        throw new HubError("RESPONSE_TOO_LARGE")
      }

      chunks.push(part.value)
    }

    let data: unknown

    try {
      data = JSON.parse(Buffer.concat(chunks).toString("utf8"))
    } catch {
      throw new HubError("INVALID_HUB_RESPONSE")
    }

    if (!response.ok) {
      const error = Schema.decodeUnknownOption(Schema.Struct({ error: Schema.Struct({ code: Schema.String }) }))(data)

      const code =
        Option.isSome(error) && /^[A-Z0-9_]{1,80}$/.test(error.value.error.code)
          ? error.value.error.code
          : "HUB_REQUEST_FAILED"

      throw new HubError(code, response.status)
    }

    try {
      return Schema.decodeUnknownSync(schema)(data)
    } catch {
      throw new HubError("INVALID_HUB_RESPONSE")
    }
  }
}
