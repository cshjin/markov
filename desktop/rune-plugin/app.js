const plugin = require("@opencode/plugin")
const { createHubClient, validateDeviceCode } = require("./lib/http.js")
const { createJobs } = require("./lib/jobs.js")
const { createOutbox } = require("./lib/outbox.js")
const { startPersonal } = require("./lib/personal.js")
const { createSecrets } = require("./lib/secrets.js")

const ENGINE_VERSION = "2.6.7"
const RESULTS_KEPT = 64
const DEFAULT_STATE = {
  selected: "personal",
  connections: [],
  runners: [],
  workers: [],
  outbox: [],
  archivedOutbox: [],
}

module.exports = plugin.defineApp((ctx) => {
  const App = ctx.GetService("App")
  const Process = ctx.GetService("Process")
  const Server = ctx.GetService("Server")
  const Http = ctx.GetService("Http")
  const Store = ctx.GetService("Store")
  const Contracts = ctx.GetService("Contracts")
  const Secrets = ctx.GetService("Secrets")
  const Console = (() => {
    try {
      return ctx.GetService("Console")
    } catch {
      return null
    }
  })()

  const saved = Store.Value("research", DEFAULT_STATE)
  const secrets = createSecrets(Secrets)
  const loaded = /** @type {any} */ (saved.Get() || {})
  const state = {
    selected: typeof loaded.selected === "string" && loaded.selected ? loaded.selected : "personal",
    connections: Array.isArray(loaded.connections) ? loaded.connections.map((c) => ({ ...c })) : [],
    runners: Array.isArray(loaded.runners) ? loaded.runners.map((r) => ({ ...r })) : [],
    workers: [],
    outbox: Array.isArray(loaded.outbox) ? loaded.outbox.map((o) => ({ ...o })) : [],
    archivedOutbox: Array.isArray(loaded.archivedOutbox) ? loaded.archivedOutbox.slice() : [],
  }
  if (state.selected !== "personal" && !state.connections.some((c) => c.id === state.selected)) {
    state.selected = "personal"
  }

  const embedAuth = new Map()
  const runnerProfiles = new Map()
  const workerHandles = new Map()
  const jobs = new Map()
  const results = {}
  const resultOrder = []
  let callSeq = 0
  let personal = null
  let personalReady = null
  let localStatus = "stopped"
  let localError = null
  let pendingDevice = null
  let disposed = false
  let provided = null

  function logError(message) {
    if (Console && typeof Console.Error === "function") Console.Error(`[markovstudio] ${message}`)
  }

  function persist() {
    saved.Set({
      selected: state.selected,
      connections: state.connections,
      runners: state.runners,
      workers: [],
      outbox: state.outbox,
      archivedOutbox: state.archivedOutbox,
    })
    publish()
  }

  function publicLocations() {
    return {
      personal: {
        id: "personal",
        kind: "personal",
        name: "Local",
        status: localStatus,
        url: (personalReady && personalReady.url) || null,
      },
      connections: (state.connections || []).map(({ credentialKey: _secretRef, ...connection }) => ({
        ...connection,
        kind: "team",
      })),
      selected: state.selected || "personal",
    }
  }

  function publicContext() {
    const locations = publicLocations()
    const selected =
      locations.selected === "personal"
        ? locations.personal
        : locations.connections.find((c) => c.id === locations.selected) || locations.personal
    const workerList = (state.workers || []).map(({ token: _token, ...worker }) => ({ ...worker }))
    return {
      location: selected,
      workspaceUrl: (selected && selected.url) || (personalReady && personalReady.url) || null,
      runtime: (selected && selected.runtime) || "sidecar",
      runtimeName: (selected && selected.runtimeName) || null,
      user:
        (selected && selected.user) ||
        (personalReady ? { id: personalReady.user_id, handle: "local-owner", name: "Local owner" } : null),
      session: null,
      jobs: workerList,
      workers: workerList,
      outbox: (state.outbox || []).map(({ payload: _payload, ...item }) => ({ ...item })),
      credentialStorage: secrets.storage(),
    }
  }

  function revokeAllEmbedAuths() {
    for (const { handle } of embedAuth.values()) {
      try {
        App.ClearMarkovEmbedAuth(handle)
      } catch {}
    }
    embedAuth.clear()
    return true
  }

  function finishCall(callId, value, error) {
    const key = String(callId)
    results[key] = error
      ? { ok: false, error: String(error).slice(0, 500) }
      : { ok: true, value: value === undefined ? null : value }
    resultOrder.push(key)
    while (resultOrder.length > RESULTS_KEPT) {
      const oldest = resultOrder.shift()
      if (oldest != null) delete results[oldest]
    }
    publish()
  }

  function fetchAsync(request) {
    return Http.FetchAsync(request)
  }

  async function ensurePersonal() {
    if (disposed) throw new Error("DESKTOP_CLOSED")
    if (personalReady && personal) {
      localStatus = "ready"
      localError = null
      return publicContext()
    }
    if (!personal) {
      localStatus = "starting"
      localError = null
      publish()
      const current = startPersonal(Process, {
        dataDir: "personal",
        onExit: () => {
          if (personal === current) {
            personal = null
            personalReady = null
            if (!disposed) {
              if (localStatus === "ready") localStatus = "stopped"
              publish()
            }
          }
        },
      })
      personal = current
      current.ready
        .then((ready) => {
          if (personal !== current) return
          personalReady = ready
          localStatus = "ready"
          localError = null
          publish()
        })
        .catch((error) => {
          if (personal === current) {
            personal = null
            personalReady = null
          }
          localStatus = "failed"
          localError = String((error && error.message) || error).slice(0, 240)
          logError(`personal service failed: ${localError}`)
          publish()
        })
    }
    const ready = await personal.ready
    personalReady = ready
    localStatus = "ready"
    localError = null
    publish()
    return publicContext()
  }

  function connectionFor(id) {
    if (id === "personal") {
      if (!personalReady) throw new Error("PERSONAL_SERVICE_NOT_READY")
      return {
        id: "personal",
        name: "Local",
        url: personalReady.url,
        token: personalReady.token,
        user: { id: personalReady.user_id, handle: "local-owner", name: "Local owner" },
        runtime: "sidecar",
      }
    }
    const item = (state.connections || []).find((c) => c.id === id)
    if (!item) throw new Error("CONNECTION_NOT_FOUND")
    const cached = runnerProfiles.get(`credential:${id}`)
    if (!cached) throw new Error("SIGN_IN_REQUIRED")
    return { ...item, token: cached }
  }

  function hubFor(id) {
    const info = connectionFor(id)
    return { info, client: createHubClient(info.url, info.token, fetchAsync) }
  }

  async function registerEmbedAuth(id) {
    const targetId = id || state.selected || "personal"
    if (targetId === "personal") await ensurePersonal()
    const info = connectionFor(targetId)
    if (!info || !info.url || !info.token) throw new Error("LOCATION_NOT_READY")
    const origin = new URL(info.url).origin
    const previous = embedAuth.get(targetId)
    if (previous && previous.origin === origin && previous.token === info.token) {
      return { originAuthRef: previous.handle, allowedOrigin: origin, baseUrl: info.url }
    }
    if (previous) {
      try {
        App.ClearMarkovEmbedAuth(previous.handle)
      } catch {}
      embedAuth.delete(targetId)
    }
    const handle = App.RegisterMarkovEmbedAuth(origin, info.token)
    embedAuth.set(targetId, { handle, origin, token: info.token })
    return { originAuthRef: handle, allowedOrigin: origin, baseUrl: info.url }
  }

  async function startAgent(agentId, projectId) {
    if (typeof agentId !== "string" || !agentId || typeof projectId !== "string" || !projectId) {
      throw new Error("INVALID_AGENT_REQUEST")
    }
    const connectionId = state.selected || "personal"
    if (connectionId === "personal") await ensurePersonal()
    const { info, client } = hubFor(connectionId)
    const project = await client.request(`/v1/projects/${projectId}`)
    const agent = (project.agents || []).find((item) => item.id === agentId)
    if (!agent || agent.owner_id !== (info.user && info.user.id) || agent.execution_mode !== "opencode")
      throw new Error("NATIVE_AGENT_SCOPE_MISMATCH")
    const runnerKey = `runner-${connectionId}-${agentId}-sidecar`
    let profile = (state.runners || []).find((item) => item.key === runnerKey)
    let runnerId
    let runnerToken =
      runnerProfiles.get(`runner:${runnerKey}`) ||
      (profile && profile.credentialKey ? await secrets.get(profile.credentialKey) : null)
    if (!profile || !runnerToken) {
      const enrollment = await client.request(`/v1/agents/${agentId}/enrollments`, { method: "POST", data: {} })
      if (!enrollment || typeof enrollment.enrollment_token !== "string") throw new Error("ENROLLMENT_FAILED")
      const registered = await client.request("/v1/runners/enroll", {
        method: "POST",
        data: {
          enrollment_token: enrollment.enrollment_token,
          name: "MarkovStudio Rune agent runtime",
          platform: `MarkovStudio Rune (OpenCode ${ENGINE_VERSION})`,
          adapter: "opencode",
        },
      })
      if (
        !registered ||
        !registered.runner ||
        typeof registered.runner.id !== "string" ||
        typeof registered.token !== "string"
      )
        throw new Error("RUNNER_ENROLLMENT_FAILED")
      const credentialKey = `ms-v1-${runnerKey}-credential`.slice(0, 128)
      const stored = await secrets.set(credentialKey, registered.token)
      runnerId = registered.runner.id
      runnerToken = registered.token
      profile = {
        key: runnerKey,
        connection: connectionId,
        agent: agentId,
        runner: runnerId,
        credentialKey: stored.storage === "system" ? credentialKey : null,
      }
      state.runners = [...(state.runners || []).filter((item) => item.key !== runnerKey), profile]
      runnerProfiles.set(`runner:${runnerKey}`, runnerToken)
      persist()
    } else {
      runnerId = profile.runner
      runnerProfiles.set(`runner:${runnerKey}`, runnerToken)
    }
    const runnerClient = createHubClient(info.url, runnerToken, fetchAsync)
    const server = {
      async engineInfo() {
        const response = await Server.RequestAsync("GET", "/api/info", undefined, { server: "local", timeout: 15 })
        if (!response.ok) throw new Error("NATIVE_RUNTIME_UNAVAILABLE")
        return response.json || {}
      },
      async request(path, options = {}) {
        return runnerClient.request(`/v1${path}`, options)
      },
      async generate(input) {
        const response = await Server.RequestAsync(
          "POST",
          "/api/experimental/generate/text",
          { prompt: input.prompt, model: input.model },
          { server: "local", timeout: input.timeout },
        )
        if (!response.ok) throw new Error(response.error || `ENGINE_HTTP_${response.status}`)
        return (response.json && (response.json.data || response.json)) || {}
      },
      startHeartbeat(callback, leaseSeconds) {
        let stopped = false
        let timer = null
        let wake = null
        const loop = async () => {
          while (!stopped) {
            await new Promise((resolve) => {
              wake = resolve
              timer = setTimeout(resolve, Math.max(1000, Math.min(5000, (leaseSeconds * 1000) / 3)))
            })
            wake = null
            timer = null
            if (!stopped) await callback()
          }
        }
        const promise = loop()
        return {
          async stop() {
            stopped = true
            if (timer !== null) clearTimeout(timer)
            if (wake) wake()
            await promise
          },
        }
      },
    }
    const runnerJobs = createJobs({
      server,
      outbox: createOutbox(App, `outbox/${runnerId}`),
      sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    })
    await runnerJobs.replayOutbox()
    const handle = await runnerJobs.start(runnerId, async () =>
      runnerClient.request(`/v1/runners/${runnerId}/claim`, { method: "POST", data: {} }),
    )
    jobs.set(agentId, runnerJobs)
    const worker = { id: runnerId, agent: agentId, project: projectId, location: connectionId, status: "running" }
    workerHandles.set(agentId, handle)
    state.workers = [...(state.workers || []).filter((item) => item.agent !== agentId), worker]
    publish()
    return { id: runnerId, status: "running" }
  }

  async function listOutbox() {
    const folders = ((await App.ListDataDirAsync("outbox")) || []).filter((entry) => entry && entry.isDir)
    const all = []
    for (const folder of folders) {
      const box = createOutbox(App, `outbox/${folder.name}`)
      for (const entry of await box.list()) {
        const receipt = await box.read(entry)
        all.push({
          attemptId: receipt.attemptId,
          taskId: receipt.taskId,
          runnerFolder: folder.name,
          createdAt: receipt.createdAt,
          status: receipt.status || "pending",
        })
      }
    }
    state.outbox = all
    publish()
    return all
  }

  async function handleRequest(kind, payload) {
    const input = payload && typeof payload === "object" ? payload : {}
    switch (kind) {
      case "context":
        return publicContext()
      case "ensurePersonal":
        return ensurePersonal()
      case "ensureAuth":
        return registerEmbedAuth(input.id || state.selected || "personal")
      case "addTeamServer": {
        const client = createHubClient(input.url, "", fetchAsync)
        const device = validateDeviceCode(
          await client.request("/v1/auth/device/start", {
            method: "POST",
            data: { name: String(input.name || "MarkovStudio Rune").slice(0, 100) },
          }),
        )
        pendingDevice = {
          url: client.origin,
          name: String(input.name || client.origin).slice(0, 100),
          device: device.device_code,
          userCode: device.user_code || "",
          verificationUri: device.verification_uri || "",
          expiresAt: Date.now() + Number(device.expires_in || 600) * 1000,
        }
        publish()
        return {
          user_code: pendingDevice.userCode,
          verification_uri: pendingDevice.verificationUri,
          expires_at: pendingDevice.expiresAt,
        }
      }
      case "pollTeamServer": {
        const pending = pendingDevice
        if (!pending) throw new Error("NO_DEVICE_AUTH")
        const client = createHubClient(pending.url, "", fetchAsync)
        const result = await client.request("/v1/auth/device/token", {
          method: "POST",
          data: { device_code: pending.device },
        })
        if (!result || result.status !== "approved" || typeof result.token !== "string") {
          return { status: (result && result.status) || "pending" }
        }
        const id = `team-${Date.now().toString(36)}`
        const credentialKey = `ms-v1-${id}-credential`
        const stored = await secrets.set(credentialKey, result.token)
        const me = await createHubClient(pending.url, result.token, fetchAsync).request("/v1/me")
        runnerProfiles.set(`credential:${id}`, result.token)
        state.connections.push({
          id,
          name: pending.name,
          url: pending.url,
          user: me.user || null,
          status: "ready",
          persistentAuth: stored.storage === "system",
          credentialKey,
          runtime: "sidecar",
        })
        state.selected = id
        pendingDevice = null
        revokeAllEmbedAuths()
        persist()
        return { status: "ready", location: publicLocations().connections.find((item) => item.id === id) || null }
      }
      case "selectLocation": {
        const id = input.id
        if (id === "personal") await ensurePersonal()
        else if (!(state.connections || []).some((c) => c.id === id)) throw new Error("CONNECTION_NOT_FOUND")
        state.selected = id
        revokeAllEmbedAuths()
        persist()
        return publicContext()
      }
      case "disconnect": {
        const id = input.id
        const item = (state.connections || []).find((c) => c.id === id)
        if (!item) return false
        if (item.credentialKey) await secrets.remove(item.credentialKey)
        runnerProfiles.delete(`credential:${id}`)
        const embedCredential = embedAuth.get(id)
        if (embedCredential) {
          try {
            App.ClearMarkovEmbedAuth(embedCredential.handle)
          } catch {}
          embedAuth.delete(id)
        }
        for (const [agent, worker] of Array.from(workerHandles.entries())) {
          if (state.workers.find((w) => w.agent === agent && w.location === id)) {
            await worker.stop()
            workerHandles.delete(agent)
            jobs.delete(agent)
          }
        }
        state.workers = (state.workers || []).filter((w) => w.location !== id)
        state.connections = (state.connections || []).filter((c) => c.id !== id)
        if (state.selected === id) state.selected = "personal"
        persist()
        return true
      }
      case "runAgent":
        return startAgent(input.agent, input.project)
      case "stopAgent": {
        const agent = input.agent
        const handle = workerHandles.get(agent)
        if (handle) await handle.stop()
        workerHandles.delete(agent)
        jobs.delete(agent)
        state.workers = (state.workers || []).filter((item) => item.agent !== agent)
        publish()
        return { stopped: true }
      }
      case "outbox":
        return listOutbox()
      case "archiveReceipt": {
        if (!/^[a-f0-9]{32}$/.test(String(input.runnerFolder || ""))) throw new Error("INVALID_RUNNER_ID")
        const ok = await createOutbox(App, `outbox/${input.runnerFolder}`).archiveAfterReconciliation(input.id)
        await listOutbox()
        return ok
      }
      default:
        throw new Error(`UNKNOWN_APP_REQUEST:${kind}`)
    }
  }

  function dispatchRequest(kind, payload) {
    const callId = String(++callSeq)
    task.spawn(async () => {
      try {
        const value = await handleRequest(kind, payload)
        finishCall(callId, value, null)
      } catch (error) {
        const message = (error && error.message) || String(error || "MARKOV_APP_ERROR")
        logError(`${kind} failed: ${message}`)
        finishCall(callId, null, message)
      }
    })
    return callId
  }

  function publish() {
    if (disposed) return
    provided = Contracts.Provide("markovstudio.bridge", {
      locations: publicLocations(),
      context: publicContext(),
      localError,
      results,
      request: (kind, payload) => dispatchRequest(kind, payload),
      revokeEmbedAuths: () => revokeAllEmbedAuths(),
    })
  }

  function shutdown() {
    disposed = true
    revokeAllEmbedAuths()
    for (const runnerJobs of jobs.values()) runnerJobs.stopAll()
    if (personal) {
      personal.stop()
      personal = null
      personalReady = null
    }
  }

  publish()

  task.spawn(async () => {
    for (const connection of state.connections || []) {
      if (!connection.credentialKey) continue
      const token = await secrets.get(connection.credentialKey)
      if (token) runnerProfiles.set(`credential:${connection.id}`, token)
      else connection.status = "auth_required"
    }
    for (const runner of state.runners || []) {
      if (!runner.credentialKey) continue
      const token = await secrets.get(runner.credentialKey)
      if (token) runnerProfiles.set(`runner:${runner.key}`, token)
    }
    publish()
  })

  App.BeforeQuit.Connect(shutdown)
  ctx.Disposing.Connect(shutdown)
  return provided
})
