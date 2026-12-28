const plugin = require("@opencode/plugin")
const { createHubClient } = require("./lib/http.js")
const { createJobs } = require("./lib/jobs.js")
const { createOutbox } = require("./lib/outbox.js")
const { startPersonal } = require("./lib/personal.js")
const { createSecrets } = require("./lib/secrets.js")

const ENGINE_VERSION = "2.6.7"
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
  const saved = Store.Value("research", DEFAULT_STATE)
  const secrets = createSecrets(Secrets)
  const state = Object.assign({}, DEFAULT_STATE, saved.Get() || {})
  const embedAuth = new Map()
  const runnerProfiles = new Map()
  const workerHandles = new Map()
  let personal = null
  let personalReady = null
  let pendingDevice = null
  const jobs = new Map()
  let disposed = false
  let contribution
  let publish = () => {}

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

  function persist() {
    saved.Set(state)
    publish()
  }
  function publicLocations() {
    return {
      personal: {
        id: "personal",
        kind: "personal",
        name: "Local",
        status: state.local || (personalReady ? "ready" : "stopped"),
        url: personalReady && personalReady.url,
      },
      connections: (state.connections || []).map(({ credentialKey: _secretRef, ...connection }) => connection),
      selected: state.selected || "personal",
    }
  }
  function publicContext() {
    const locations = publicLocations()
    const selected =
      locations.selected === "personal"
        ? locations.personal
        : locations.connections.find((c) => c.id === locations.selected)
    return {
      location: selected || locations.personal,
      workspaceUrl: (selected && selected.url) || (personalReady && personalReady.url) || null,
      runtime: (selected && selected.runtime) || "sidecar",
      runtimeName: (selected && selected.runtimeName) || null,
      user:
        (selected && selected.user) ||
        (personalReady ? { id: personalReady.user_id, handle: "local-owner", name: "Local owner" } : null),
      session: null,
      workers: (state.workers || []).map(({ token: _token, ...worker }) => worker),
      outbox: (state.outbox || []).map(({ payload: _payload, ...item }) => item),
      credentialStorage: secrets.storage(),
    }
  }
  function fetchAsync(request) {
    return Http.FetchAsync(request)
  }
  async function ensurePersonal() {
    if (disposed) throw new Error("DESKTOP_CLOSED")
    if (!personal) {
      personal = startPersonal(Process, { dataDir: "personal" })
      personal.ready
        .then((ready) => {
          personalReady = ready
          state.local = "ready"
          persist()
        })
        .catch((error) => {
          state.local = "failed"
          state.localError = String((error && error.message) || error).slice(0, 200)
          persist()
        })
    }
    personalReady = await personal.ready
    state.local = "ready"
    persist()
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
    const info = id === "personal" ? personalReady || (await ensurePersonal(), personalReady) : connectionFor(id)
    if (!info) throw new Error("LOCATION_NOT_READY")
    const origin = new URL(info.url).origin
    const previous = embedAuth.get(id)
    if (previous && previous.origin === origin && previous.token === info.token) {
      return { originAuthRef: previous.handle, allowedOrigin: origin, baseUrl: info.url }
    }
    if (previous) {
      try {
        App.ClearMarkovEmbedAuth(previous.handle)
      } catch {}
      embedAuth.delete(id)
    }
    const handle = App.RegisterMarkovEmbedAuth(info.url, info.token)
    embedAuth.set(id, { handle, origin, token: info.token })
    return { originAuthRef: handle, allowedOrigin: origin, baseUrl: info.url }
  }
  async function startAgent(agentId, projectId) {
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
    let runnerToken = profile && profile.credentialKey ? await secrets.get(profile.credentialKey) : null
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
      runnerToken = runnerProfiles.get(`runner:${runnerKey}`) || runnerToken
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
        let timer
        let wake
        const loop = async () => {
          while (!stopped) {
            await new Promise((resolve) => {
              wake = resolve
              timer = setTimeout(resolve, Math.max(1000, Math.min(5000, (leaseSeconds * 1000) / 3)))
            })
            wake = null
            if (!stopped) await callback()
          }
        }
        const promise = loop()
        return {
          async stop() {
            stopped = true
            if (timer) clearTimeout(timer)
            if (wake) wake()
            await promise
          },
        }
      },
    }
    const runnerJobs = createJobs({
      server,
      outbox: createOutbox(App, `outbox/${runnerId}`),
      sleep: (ms) => new Promise((resolve) => task.delay(ms / 1000, resolve)),
    })
    await runnerJobs.replayOutbox()
    const handle = await runnerJobs.start(runnerId, async () =>
      runnerClient.request(`/v1/runners/${runnerId}/claim`, { method: "POST", data: {} }),
    )
    jobs.set(agentId, runnerJobs)
    const worker = { id: runnerId, agent: agentId, project: projectId, location: connectionId, status: "running" }
    workerHandles.set(agentId, handle)
    state.workers = [...(state.workers || []).filter((item) => item.agent !== agentId), worker]
    persist()
    return { id: runnerId, status: "running" }
  }

  const api = {
    context: async () => publicContext(),
    listLocations: () => publicLocations(),
    ensurePersonal,
    ensureAuth: () => registerEmbedAuth(state.selected || "personal"),
    revokeEmbedAuths: () => {
      for (const { handle } of embedAuth.values()) {
        try {
          App.ClearMarkovEmbedAuth(handle)
        } catch {}
      }
      embedAuth.clear()
      return true
    },
    addTeamServer: async (url, name) => {
      const client = createHubClient(url, "", fetchAsync)
      const device = await client.request("/v1/auth/device/start", {
        method: "POST",
        data: { name: String(name || "MarkovStudio Rune").slice(0, 100) },
      })
      if (!device || typeof device.device_code !== "string") throw new Error("DEVICE_AUTH_UNAVAILABLE")
      pendingDevice = {
        url: client.origin,
        name: String(name || client.origin).slice(0, 100),
        device: device.device_code,
        userCode: device.user_code || "",
        verificationUri: device.verification_uri || "",
        expiresAt: Date.now() + Number(device.expires_in || 600) * 1000,
      }
      persist()
      return {
        user_code: pendingDevice.userCode,
        verification_uri: pendingDevice.verificationUri,
        expires_at: pendingDevice.expiresAt,
      }
    },
    pollTeamServer: async () => {
      const pending = pendingDevice
      if (!pending) throw new Error("NO_DEVICE_AUTH")
      const client = createHubClient(pending.url, "", fetchAsync)
      const result = await client.request("/v1/auth/device/token", {
        method: "POST",
        data: { device_code: pending.device },
      })
      if (!result || result.status !== "approved" || typeof result.token !== "string")
        return { status: (result && result.status) || "pending" }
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
      persist()
      return { status: "ready", location: publicLocations().connections.find((item) => item.id === id) }
    },
    selectLocation: async (id) => {
      if (id === "personal") await ensurePersonal()
      else if (!(state.connections || []).some((c) => c.id === id)) throw new Error("CONNECTION_NOT_FOUND")
      state.selected = id
      persist()
      return publicContext()
    },
    disconnect: async (id) => {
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
      for (const [agent, worker] of workerHandles) {
        if (state.workers.find((w) => w.agent === agent && w.location === id)) {
          await worker.stop()
          workerHandles.delete(agent)
        }
      }
      state.connections = state.connections.filter((c) => c.id !== id)
      if (state.selected === id) state.selected = "personal"
      persist()
      return true
    },
    runAgent: startAgent,
    stopAgent: async (agent) => {
      const handle = workerHandles.get(agent)
      if (handle) await handle.stop()
      workerHandles.delete(agent)
      jobs.delete(agent)
      state.workers = (state.workers || []).filter((item) => item.agent !== agent)
      persist()
    },
    outbox: async () => {
      const folders = ((await App.ListDataDirAsync("outbox")) || []).filter((entry) => entry.isDir)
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
      return all
    },
    archiveReceipt: async (id, runnerFolder) => {
      if (!/^[a-f0-9]{32}$/.test(String(runnerFolder || ""))) throw new Error("INVALID_RUNNER_ID")
      return createOutbox(App, `outbox/${runnerFolder}`).archiveAfterReconciliation(id)
    },
    changed: () => publish(),
  }

  contribution = Contracts.Provide("markovstudio.bridge", api)
  publish = () => {
    try {
      contribution.Refresh()
    } catch {}
  }
  App.BeforeQuit.Connect(() => {
    disposed = true
    for (const { handle } of embedAuth.values()) {
      try {
        App.ClearMarkovEmbedAuth(handle)
      } catch {}
    }
    embedAuth.clear()
    for (const runnerJobs of jobs.values()) runnerJobs.stopAll()
    if (personal) personal.stop()
  })
  ctx.Disposing.Connect(() => {
    disposed = true
    for (const { handle } of embedAuth.values()) {
      try {
        App.ClearMarkovEmbedAuth(handle)
      } catch {}
    }
    embedAuth.clear()
    for (const runnerJobs of jobs.values()) runnerJobs.stopAll()
    if (personal) personal.stop()
  })
  return contribution
})
