const plugin = require("@opencode/plugin")
const { createHubClient, validateDeviceCode } = require("./lib/http.js")
const { createJobs, ENGINE_VERSION } = require("./lib/jobs.js")
const { createOutbox, safeId } = require("./lib/outbox.js")
const { startPersonal } = require("./lib/personal.js")
const { createSecrets, profileKey } = require("./lib/secrets.js")
const { parseHttpUrl } = require("./lib/url.js")

const RESULTS_KEPT = 64
const TERMINAL_TASK_STATUSES = new Set(["succeeded", "failed", "cancelled"])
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

  const profileDir = typeof App.PluginDataDir === "function" ? App.PluginDataDir() : "default"
  const saved = Store.Value("research", DEFAULT_STATE)
  const secrets = createSecrets(Secrets)
  const outbox = createOutbox(App, "outbox")
  const loaded = /** @type {any} */ (saved.Get() || {})
  const state = {
    selected: typeof loaded.selected === "string" && loaded.selected ? loaded.selected : "personal",
    connections: Array.isArray(loaded.connections) ? loaded.connections.map((c) => ({ ...c })) : [],
    runners: Array.isArray(loaded.runners) ? loaded.runners.map((r) => ({ ...r })) : [],
    workers: [],
    outbox: [],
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

  function workerKey(connectionId, agentId) {
    return `${connectionId}:${agentId}`
  }

  function runnerCompositeKey(connectionId, agentId, runtime) {
    return `${connectionId}:${agentId}:${runtime || "sidecar"}`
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
        persistentAuth: true,
      },
      connections: (state.connections || []).map(({ credentialKey: _secretRef, ...connection }) => ({
        ...connection,
        kind: "team",
        status: connection.status || "auth_required",
        persistentAuth: connection.persistentAuth === true,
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
    const storage = secrets.storage()
    const hasMemoryAuth =
      storage !== "system" || locations.connections.some((c) => c.status === "ready" && c.persistentAuth === false)
    return {
      engineVersion: ENGINE_VERSION,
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
      credentialStorage: storage,
      memoryAuth: hasMemoryAuth,
      pendingDevice: pendingDevice
        ? {
            connectionId: pendingDevice.connectionId || null,
            name: pendingDevice.name,
            userCode: pendingDevice.userCode,
            verificationUri: pendingDevice.verificationUri,
            expiresAt: pendingDevice.expiresAt,
          }
        : null,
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

  async function refreshOutbox() {
    const items = await outbox.readAll()
    state.outbox = items
      .filter((receipt) => !receipt.archived)
      .map((receipt) => ({
        id: receipt.id,
        attemptId: receipt.attemptId,
        task: receipt.task,
        taskId: receipt.taskId,
        connection: receipt.connection || "personal",
        runnerKey: receipt.runnerKey,
        runnerId: receipt.runnerId,
        createdAt: receipt.createdAt,
        status: receipt.status || "pending",
        error: receipt.error || null,
        relPath: receipt.relPath,
      }))
    publish()
    return state.outbox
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
          if (disposed || personal !== current) {
            current.stop()
            return
          }
          personalReady = ready
        })
        .catch((error) => {
          current.stop()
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
    const current = personal
    const ready = await current.ready
    if (disposed || personal !== current) {
      current.stop()
      throw new Error("DESKTOP_CLOSED")
    }
    try {
      const me = await createHubClient(ready.url, ready.token, fetchAsync).request("/v1/me")
      if (!me || !me.user || me.user.id !== ready.user_id) {
        throw new Error("PERSONAL_IDENTITY_MISMATCH")
      }
    } catch (error) {
      current.stop()
      if (personal === current) {
        personal = null
        personalReady = null
      }
      localStatus = "failed"
      localError = String((error && error.message) || error).slice(0, 240)
      publish()
      throw error
    }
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
    return { ...item, token: cached, runtime: item.runtime || "sidecar" }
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
    const origin = parseHttpUrl(info.url).origin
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

  function makeEngineServer(runtime, runnerClient) {
    const targetServer = runtime === "sidecar" || !runtime ? "local" : runtime
    return {
      async engineInfo() {
        const response = await Server.RequestAsync("GET", "/api/info", undefined, {
          server: targetServer,
          timeout: 15,
        })
        if (!response.ok) throw new Error("NATIVE_RUNTIME_UNAVAILABLE")
        return response.json || {}
      },
      async defaultModel() {
        const response = await Server.RequestAsync("GET", "/api/model/default", undefined, {
          server: targetServer,
          timeout: 15,
        })
        if (!response.ok) return null
        const body = response.json
        const found = body && (body.data || body)
        return found && typeof found.providerID === "string" && typeof found.id === "string" ? found : null
      },
      async request(path, options = {}) {
        return runnerClient.request(`/v1${path}`, options)
      },
      async generate(input) {
        const response = await Server.RequestAsync(
          "POST",
          "/api/experimental/generate/text",
          { prompt: input.prompt, model: input.model },
          { server: targetServer, timeout: input.timeout },
        )
        if (!response.ok) {
          const body = response.json
          const errTag =
            (body && body.error && (body.error._tag || body.error.code || body.error.name)) ||
            response.error ||
            `ENGINE_HTTP_${response.status}`
          const err = Object.assign(new Error(String(errTag)), { _tag: String(errTag) })
          throw err
        }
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
  }

  async function startAgent(agentId, projectId) {
    if (!safeId(agentId) || !safeId(projectId)) {
      throw new Error("INVALID_AGENT_REQUEST")
    }
    const connectionId = state.selected || "personal"
    if (connectionId === "personal") await ensurePersonal()
    const { info, client } = hubFor(connectionId)
    const runtime = info.runtime || "sidecar"
    const wKey = workerKey(connectionId, agentId)

    const activeWorker = (state.workers || []).find(
      (item) =>
        item.location === connectionId &&
        item.agent === agentId &&
        item.status !== "stopped" &&
        item.status !== "blocked",
    )
    if (activeWorker) {
      if (activeWorker.project !== projectId) throw new Error("NATIVE_AGENT_SCOPE_MISMATCH")
      if (activeWorker.runtime && activeWorker.runtime !== runtime) {
        throw new Error("WORKER_ALREADY_RUNNING_ON_ANOTHER_RUNTIME")
      }
      return { id: activeWorker.id, status: activeWorker.status }
    }

    const project = await client.request(`/v1/projects/${projectId}`)
    const agent = (project.agents || []).find((item) => item.id === agentId)
    if (!agent || agent.owner_id !== (info.user && info.user.id) || agent.execution_mode !== "opencode") {
      throw new Error("NATIVE_AGENT_SCOPE_MISMATCH")
    }

    const runnerKey = runnerCompositeKey(connectionId, agentId, runtime)
    let profile = (state.runners || []).find((item) => item.key === runnerKey)
    let runnerId
    let runnerToken =
      runnerProfiles.get(`runner:${runnerKey}`) ||
      (profile && profile.credentialKey ? await secrets.get(profile.credentialKey) : null)

    const diskReceipts = (await outbox.readAll()).filter((item) => !item.archived)
    const hasPendingForRunner = diskReceipts.some(
      (item) =>
        item.runnerKey === runnerKey ||
        (profile && profile.runner && item.runnerId && item.runnerId === profile.runner),
    )
    if (hasPendingForRunner && !runnerToken) {
      throw new Error("RESULT_RECONCILIATION_REQUIRED")
    }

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
      ) {
        throw new Error("RUNNER_ENROLLMENT_FAILED")
      }
      const credentialKey = profileKey(profileDir, "runner", runnerKey)
      const stored = await secrets.set(credentialKey, registered.token)
      runnerId = registered.runner.id
      runnerToken = registered.token
      profile = {
        key: runnerKey,
        connection: connectionId,
        agent: agentId,
        runtime,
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
    const server = makeEngineServer(runtime, runnerClient)

    const updateWorker = (patch) => {
      state.workers = (state.workers || []).map((item) =>
        item.location === connectionId && item.agent === agentId ? { ...item, ...patch } : item,
      )
      publish()
    }

    const runnerJobs = createJobs({
      server,
      outbox,
      connection: connectionId,
      runnerKey,
      runnerId,
      owner: (info.user && info.user.id) || "",
      sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
      onOutboxChange: refreshOutbox,
      onStatusChange: updateWorker,
    })

    const worker = {
      id: runnerId,
      agent: agentId,
      project: projectId,
      location: connectionId,
      runtime,
      status: "starting",
      task: null,
      error: null,
    }
    state.workers = [
      ...(state.workers || []).filter((item) => !(item.location === connectionId && item.agent === agentId)),
      worker,
    ]
    publish()

    try {
      await runnerJobs.replayOutbox()
      const handle = await runnerJobs.start(runnerId, async () =>
        runnerClient.request(`/v1/runners/${runnerId}/claim`, { method: "POST", data: {} }),
      )
      jobs.set(wKey, runnerJobs)
      workerHandles.set(wKey, handle)
      updateWorker({ status: "waiting", error: null })
      return { id: runnerId, status: "waiting" }
    } catch (error) {
      const code = (error && error.message) || "NATIVE_RUNTIME_UNAVAILABLE"
      updateWorker({ status: "blocked", error: code })
      throw error
    }
  }

  async function stopWorker(agentId, connectionId) {
    const targetConn = connectionId || state.selected || "personal"
    const wKey = workerKey(targetConn, agentId)
    const handle = workerHandles.get(wKey)
    if (handle) await handle.stop()
    workerHandles.delete(wKey)
    jobs.delete(wKey)
    state.workers = (state.workers || []).filter((item) => !(item.agent === agentId && item.location === targetConn))
    publish()
    return { stopped: true }
  }

  async function retryOutbox(connectionId, receiptId) {
    const targetConn = connectionId || state.selected || "personal"
    if (targetConn === "personal") await ensurePersonal()
    const { info } = hubFor(targetConn)
    const receipts = (await outbox.readAll()).filter(
      (item) =>
        !item.archived && (item.connection || "personal") === targetConn && (!receiptId || item.id === receiptId),
    )
    const delivered = []
    for (const receipt of receipts) {
      const profile = (state.runners || []).find(
        (r) => r.key === receipt.runnerKey || (receipt.runnerId && r.runner === receipt.runnerId),
      )
      const rKey = receipt.runnerKey || (profile && profile.key) || ""
      const runnerToken =
        (rKey && runnerProfiles.get(`runner:${rKey}`)) ||
        (profile && profile.credentialKey ? await secrets.get(profile.credentialKey) : null)
      if (!runnerToken) throw new Error("RESULT_RECONCILIATION_REQUIRED")
      const runnerClient = createHubClient(info.url, runnerToken, fetchAsync)
      const helper = createJobs({
        server: {
          request: (path, options = {}) => runnerClient.request(`/v1${path}`, options),
        },
        outbox,
        onOutboxChange: refreshOutbox,
      })
      try {
        await helper.deliverReceipt(receipt)
      } catch (error) {
        const code = (error && error.message) || "RESULT_DELIVERY_UNCERTAIN"
        await outbox.persist({ ...receipt, error: code })
        await refreshOutbox()
        throw error
      }
      await outbox.remove(receipt.attemptId, receipt.relPath)
      delivered.push(receipt.attemptId)
    }
    await refreshOutbox()
    return { delivered }
  }

  async function archiveReceipt(id, connectionId) {
    if (!safeId(id)) throw new Error("INVALID_ATTEMPT_ID")
    const receipts = await outbox.readAll()
    const receipt = receipts.find((item) => item.id === id)
    if (!receipt) throw new Error("RESULT_NOT_FOUND")
    const targetConn = connectionId || receipt.connection || state.selected || "personal"
    if (targetConn === "personal") await ensurePersonal()
    const { client } = hubFor(targetConn)
    if (!safeId(receipt.task)) throw new Error("RESULT_RECONCILIATION_REQUIRED")
    const task = await client.request(`/v1/tasks/${receipt.task}`)
    if (!task || !TERMINAL_TASK_STATUSES.has(task.status)) {
      throw new Error("RESULT_RECONCILIATION_REQUIRED")
    }
    const removed = await outbox.archiveAfterReconciliation(receipt.attemptId, receipt.relPath)
    if (!state.archivedOutbox.includes(id)) state.archivedOutbox.push(id)
    await refreshOutbox()
    persist()
    return removed
  }

  async function handleRequest(kind, payload) {
    await hydration
    const input = payload && typeof payload === "object" ? payload : {}
    switch (kind) {
      case "context":
        return publicContext()
      case "ensurePersonal":
        return ensurePersonal()
      case "ensureAuth":
        return registerEmbedAuth(input.id || state.selected || "personal")
      case "verifyWorkspace": {
        const workspace = input.workspace
        if (!safeId(workspace)) throw new Error("INVALID_WORKSPACE_ID")
        const targetId = input.location || state.selected || "personal"
        if (targetId === "personal") await ensurePersonal()
        const { client } = hubFor(targetId)
        await client.request(`/v1/workspaces/${workspace}`)
        return { ok: true, workspace, location: targetId }
      }
      case "addTeamServer": {
        const existing =
          typeof input.connectionId === "string" && input.connectionId
            ? (state.connections || []).find((c) => c.id === input.connectionId) || null
            : null
        const targetUrl = existing ? existing.url : input.url
        const client = createHubClient(targetUrl, "", fetchAsync)
        const device = validateDeviceCode(
          await client.request("/v1/auth/device/start", {
            method: "POST",
            data: { name: String((existing && existing.name) || input.name || "MarkovStudio Rune").slice(0, 100) },
          }),
          client.origin,
        )
        const expiresIn = Math.min(Math.max(Number(device.expires_in) || 600, 1), 600)
        const interval = Math.max(Number(device.interval) || 5, 5)
        pendingDevice = {
          connectionId: existing ? existing.id : null,
          expectedUserId: (existing && existing.user && existing.user.id) || null,
          url: client.origin,
          name: String((existing && existing.name) || input.name || client.origin).slice(0, 100),
          device: device.device_code,
          userCode: device.user_code || "",
          verificationUri: device.verification_uri || "",
          expiresAt: Date.now() + expiresIn * 1000,
          interval,
          nextPoll: 0,
        }
        publish()
        return {
          connection_id: pendingDevice.connectionId,
          user_code: pendingDevice.userCode,
          verification_uri: pendingDevice.verificationUri,
          expires_at: pendingDevice.expiresAt,
          interval,
        }
      }
      case "cancelTeamServer": {
        pendingDevice = null
        publish()
        return { cancelled: true }
      }
      case "pollTeamServer": {
        const pending = pendingDevice
        if (!pending) throw new Error("NO_DEVICE_AUTH")
        if (pending.expiresAt <= Date.now()) {
          pendingDevice = null
          publish()
          return { status: "expired" }
        }
        if (pending.nextPoll > Date.now()) {
          return { status: "authorization_pending" }
        }
        pending.nextPoll = Date.now() + pending.interval * 1000
        const client = createHubClient(pending.url, "", fetchAsync)
        const result = await client.request("/v1/auth/device/token", {
          method: "POST",
          data: { device_code: pending.device },
        })
        if (!result || result.status !== "approved" || typeof result.token !== "string") {
          const st = (result && result.status) || "pending"
          if (st === "expired" || st === "denied") {
            pendingDevice = null
            publish()
          }
          return { status: st }
        }
        const authedClient = createHubClient(pending.url, result.token, fetchAsync)
        const me = await authedClient.request("/v1/me")
        if (pending.expectedUserId && (!me || !me.user || me.user.id !== pending.expectedUserId)) {
          await authedClient.request("/v1/auth/logout", { method: "POST", data: {} }).catch(() => {})
          pendingDevice = null
          publish()
          throw new Error("CONNECTION_ACCOUNT_MISMATCH")
        }
        const id = pending.connectionId || `team-${Date.now().toString(36)}`
        const previous = (state.connections || []).find((c) => c.id === id)
        const credentialKey = profileKey(profileDir, "team", id)
        const stored = await secrets.set(credentialKey, result.token)
        runnerProfiles.set(`credential:${id}`, result.token)
        const updated = {
          id,
          name: pending.name,
          url: pending.url,
          user: (me && me.user) || (previous && previous.user) || null,
          status: "ready",
          persistentAuth: stored.storage === "system",
          credentialKey: stored.storage === "system" ? credentialKey : null,
          runtime: (previous && previous.runtime) || "sidecar",
        }
        state.connections = [...(state.connections || []).filter((c) => c.id !== id), updated]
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
        const token =
          runnerProfiles.get(`credential:${id}`) || (item.credentialKey ? await secrets.get(item.credentialKey) : null)
        if (token) {
          await createHubClient(item.url, token, fetchAsync)
            .request("/v1/auth/logout", { method: "POST", data: {} })
            .catch(() => {})
        }
        if (item.credentialKey) await secrets.remove(item.credentialKey)
        runnerProfiles.delete(`credential:${id}`)
        const embedCredential = embedAuth.get(id)
        if (embedCredential) {
          try {
            App.ClearMarkovEmbedAuth(embedCredential.handle)
          } catch {}
          embedAuth.delete(id)
        }
        for (const worker of (state.workers || []).filter((w) => w.location === id)) {
          const wKey = workerKey(id, worker.agent)
          const handle = workerHandles.get(wKey)
          if (handle) await handle.stop()
          workerHandles.delete(wKey)
          jobs.delete(wKey)
        }
        state.workers = (state.workers || []).filter((w) => w.location !== id)

        const pendingReceipts = (await outbox.readAll()).filter((r) => !r.archived)
        const keptRunners = []
        for (const runner of state.runners || []) {
          if (runner.connection !== id) {
            keptRunners.push(runner)
            continue
          }
          const hasPending = pendingReceipts.some(
            (r) => r.runnerKey === runner.key || (r.runnerId && r.runnerId === runner.runner),
          )
          if (hasPending) {
            keptRunners.push(runner)
          } else {
            if (runner.credentialKey) await secrets.remove(runner.credentialKey)
            runnerProfiles.delete(`runner:${runner.key}`)
          }
        }
        state.runners = keptRunners
        state.connections = (state.connections || []).filter((c) => c.id !== id)
        if (state.selected === id) {
          state.selected = "personal"
          revokeAllEmbedAuths()
        }
        persist()
        return true
      }
      case "runAgent":
        return startAgent(input.agent, input.project)
      case "stopAgent":
        return stopWorker(input.agent, input.location)
      case "outbox":
        return refreshOutbox()
      case "retryOutbox":
        return retryOutbox(input.connection, input.id)
      case "archiveReceipt":
        return archiveReceipt(input.id, input.connection)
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

  const hydration = new Promise((resolve) => {
    task.spawn(async () => {
      try {
        for (const connection of state.connections || []) {
          const token = connection.credentialKey ? await secrets.get(connection.credentialKey) : null
          if (!(state.connections || []).some((c) => c.id === connection.id)) continue
          if (token) {
            runnerProfiles.set(`credential:${connection.id}`, token)
            connection.status = "ready"
            connection.persistentAuth = true
          } else {
            connection.status = "auth_required"
            connection.persistentAuth = false
          }
        }
        for (const runner of state.runners || []) {
          if (!runner.credentialKey) continue
          const token = await secrets.get(runner.credentialKey)
          if (!(state.runners || []).some((r) => r.key === runner.key)) continue
          if (token) runnerProfiles.set(`runner:${runner.key}`, token)
        }
        try {
          await refreshOutbox()
        } catch (error) {
          logError(`initial outbox scan failed: ${(error && error.message) || error}`)
          publish()
        }
      } finally {
        resolve()
      }
    })
  })

  App.BeforeQuit.Connect(shutdown)
  ctx.Disposing.Connect(shutdown)
  return provided
})
