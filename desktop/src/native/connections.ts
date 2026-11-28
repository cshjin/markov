import { randomUUID } from "node:crypto"
import { Schema } from "effect"
import { User, type ConnectionInfo, type Persistent } from "./contract.ts"
import { HubClient, HubError, hubOrigin } from "./http.ts"

export interface StateStore {
  readonly value: Persistent
  set(value: Persistent): void
}

export interface CredentialCipher {
  seal(value: string): string | undefined
  open(value: string): string | undefined
}

type Attempt = {
  id: string
  name: string
  url: string
  device: string
  expiresAt: number
  interval: number
  nextPoll: number
  connection?: string
  user?: string
}

const Me = Schema.Struct({ user: User, teams: Schema.Array(Schema.JsonObject) })

/** The native server id of the app's own OpenCode engine: this computer. */
export const LOCAL_RUNTIME = "sidecar"

export class Connections {
  private readonly memory = new Map<string, string>()
  private readonly attempts = new Map<string, Attempt>()
  private readonly live = new Map<string, ConnectionInfo>()
  private readonly epochs = new Map<string, number>()
  readonly store: StateStore
  private readonly cipher: CredentialCipher
  private readonly changed: () => void

  constructor(store: StateStore, cipher: CredentialCipher, changed: () => void) {
    this.store = store
    this.cipher = cipher
    this.changed = changed
    store.value.connections.forEach((saved) =>
      this.live.set(saved.id, {
        id: saved.id,
        name: saved.name,
        url: saved.url,
        kind: "team",
        status: "auth_required",
        persistentAuth: !!saved.encryptedCredential,
        runtime: saved.runtime ?? LOCAL_RUNTIME,
      }),
    )
  }

  list() {
    return Array.from(this.live.values())
  }

  setPersonal(url: string, token: string, user: typeof User.Type) {
    this.epochs.set("personal", (this.epochs.get("personal") ?? 0) + 1)
    this.memory.set("personal", token)
    this.live.set("personal", {
      id: "personal",
      name: "Local",
      kind: "personal",
      url,
      user,
      status: "ready",
      persistentAuth: false,
      runtime: LOCAL_RUNTIME,
    })
    this.changed()

    return this.live.get("personal")!
  }

  offlinePersonal() {
    this.epochs.set("personal", (this.epochs.get("personal") ?? 0) + 1)
    const info = this.live.get("personal")

    if (info) this.live.set("personal", { ...info, status: "offline" })
    this.memory.delete("personal")
    this.changed()
  }

  client(id: string) {
    const info = this.live.get(id)

    if (!info) throw new HubError("CONNECTION_NOT_FOUND")
    const saved = this.store.value.connections.find((item) => item.id === id)

    const token =
      this.memory.get(id) ?? (saved?.encryptedCredential ? this.cipher.open(saved.encryptedCredential) : undefined)

    if (!token) throw new HubError("SIGN_IN_REQUIRED")
    this.memory.set(id, token)

    return new HubClient(info.url, token)
  }

  async verify(id: string, signal?: AbortSignal) {
    const info = this.live.get(id)
    const epoch = this.epochs.get(id)

    if (!info) throw new HubError("CONNECTION_NOT_FOUND")

    try {
      const me = await this.client(id).request("/me", Me, { signal })
      signal?.throwIfAborted()

      if (this.epochs.get(id) !== epoch) throw new HubError("CONNECTION_CHANGED")
      this.live.set(id, { ...info, user: me.user, status: "ready" })
      this.changed()

      return me
    } catch (error) {
      if (signal?.aborted || this.epochs.get(id) !== epoch) throw error
      this.live.set(id, {
        ...info,
        status:
          error instanceof HubError && (error.status === 401 || error.code === "SIGN_IN_REQUIRED")
            ? "auth_required"
            : "offline",
      })
      this.changed()
      throw error
    }
  }

  async connect(name: string, value: string, signal?: AbortSignal, connection?: string) {
    const url = hubOrigin(value)
    const saved = connection ? this.store.value.connections.find((item) => item.id === connection) : undefined

    if (connection && (!saved || saved.url !== url)) throw new HubError("CONNECTION_CHANGED")

    if (!name.trim() || name.length > 180) throw new HubError("INVALID_CONNECTION_NAME")

    const data = await new HubClient(url).request(
      "/auth/device/start",
      Schema.Struct({
        device_code: Schema.String,
        user_code: Schema.String,
        verification_uri: Schema.String,
        expires_in: Schema.Number,
        interval: Schema.Number,
      }),
      { method: "POST", data: { name: "MarkovStudio desktop" }, signal },
    )

    signal?.throwIfAborted()
    const verification = new URL(data.verification_uri)

    if (verification.origin !== url || verification.username || verification.password)
      throw new HubError("INVALID_VERIFICATION_ADDRESS")
    const id = randomUUID()
    this.attempts.set(id, {
      id,
      name,
      url,
      device: data.device_code,
      expiresAt: Date.now() + Math.min(data.expires_in, 600) * 1000,
      interval: Math.max(data.interval, 5),
      nextPoll: 0,
      connection,
      user: saved?.user?.id,
    })

    return {
      id,
      userCode: data.user_code,
      verificationUrl: verification.toString(),
      expiresAt: Date.now() + Math.min(data.expires_in, 600) * 1000,
      interval: Math.max(data.interval, 5),
    }
  }

  async poll(id: string, signal?: AbortSignal) {
    const attempt = this.attempts.get(id)

    if (!attempt || attempt.expiresAt <= Date.now()) {
      this.attempts.delete(id)

      return { status: "expired" }
    }

    if (attempt.nextPoll > Date.now()) return { status: "authorization_pending" }
    attempt.nextPoll = Date.now() + attempt.interval * 1000

    const data = await new HubClient(attempt.url).request(
      "/auth/device/token",
      Schema.Struct({
        status: Schema.String,
        token: Schema.optional(Schema.String),
        expires_at: Schema.optional(Schema.Number),
      }),
      { method: "POST", data: { device_code: attempt.device }, signal },
    )

    if (data.status !== "approved" || !data.token) return { status: data.status }
    const me = await new HubClient(attempt.url, data.token).request("/me", Me, { signal })
    signal?.throwIfAborted()

    if (attempt.user && attempt.user !== me.user.id) {
      await new HubClient(attempt.url, data.token).request("/auth/logout", Schema.JsonObject, {
        method: "POST",
        data: {},
        signal,
      })
      this.attempts.delete(id)
      throw new HubError("CONNECTION_ACCOUNT_MISMATCH")
    }

    const connectionID = attempt.connection ?? id
    this.epochs.set(connectionID, (this.epochs.get(connectionID) ?? 0) + 1)
    const encryptedCredential = this.cipher.seal(data.token)

    const previous = this.store.value.connections.find((item) => item.id === connectionID)

    const connection: ConnectionInfo = {
      id: connectionID,
      name: attempt.name,
      url: attempt.url,
      kind: "team",
      status: "ready",
      user: me.user,
      persistentAuth: !!encryptedCredential,
      runtime: previous?.runtime ?? LOCAL_RUNTIME,
    }

    this.memory.set(connectionID, data.token)
    this.live.set(connectionID, connection)
    this.store.set({
      ...this.store.value,
      connections: [
        ...this.store.value.connections.filter((item) => item.id !== connectionID),
        {
          id: connectionID,
          name: attempt.name,
          url: attempt.url,
          encryptedCredential,
          user: me.user,
          runtime: previous?.runtime,
        },
      ],
    })
    this.attempts.delete(id)
    this.changed()

    return { status: "connected", connection }
  }

  /** A team location's agent work runs on this native server; Local always runs on this computer. */
  setRuntime(id: string, runtime: string) {
    const info = this.live.get(id)

    if (!info) throw new HubError("CONNECTION_NOT_FOUND")

    if (info.kind === "personal") {
      if (runtime !== LOCAL_RUNTIME) throw new HubError("LOCAL_RUNS_ON_THIS_COMPUTER")

      return
    }

    if (!runtime.trim() || runtime.length > 200) throw new HubError("INVALID_RUNTIME")
    this.live.set(id, { ...info, runtime })
    this.store.set({
      ...this.store.value,
      connections: this.store.value.connections.map((item) => (item.id === id ? { ...item, runtime } : item)),
    })
    this.changed()
  }

  /** Signs out and forgets a team location. Saved results stay in the outbox until archived. */
  async forget(id: string) {
    await this.disconnect(id)
    this.live.delete(id)
    this.store.set({
      ...this.store.value,
      connections: this.store.value.connections.filter((item) => item.id !== id),
      selected: this.store.value.selected === id ? "personal" : this.store.value.selected,
    })
    this.changed()
  }

  async disconnect(id: string) {
    if (id === "personal") throw new HubError("PERSONAL_CONNECTION_REQUIRED")
    const info = this.live.get(id)
    const saved = this.store.value.connections.find((item) => item.id === id)

    const token =
      this.memory.get(id) ?? (saved?.encryptedCredential ? this.cipher.open(saved.encryptedCredential) : undefined)

    this.memory.delete(id)
    this.epochs.set(id, (this.epochs.get(id) ?? 0) + 1)

    if (info) this.live.set(id, { ...info, status: "auth_required", persistentAuth: false })
    this.store.set({
      ...this.store.value,
      connections: this.store.value.connections.map((c) =>
        c.id === id ? { ...c, encryptedCredential: undefined } : c,
      ),
    })
    this.changed()

    if (info && token)
      await new HubClient(info.url, token)
        .request("/auth/logout", Schema.JsonObject, { method: "POST", data: {} })
        .catch(() => undefined)
  }
}
