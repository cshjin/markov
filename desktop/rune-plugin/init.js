const plugin = require("@opencode/plugin")
const ui = require("@opencode/ui")
const { ENGINE_VERSION } = require("./lib/jobs.js")
const { safeId } = require("./lib/outbox.js")
const { parseHttpUrl } = require("./lib/url.js")

const CALL_TIMEOUT_MS = 35000
const ATTACHMENT_KINDS = new Set(["exploration", "checkpoint", "artifact", "task", "publication"])

module.exports = plugin.defineWindow((ctx) => {
  const App = ctx.GetService("App")
  const Embeds = ctx.GetService("Embeds")
  const Composer = ctx.GetService("Composer")
  const Contracts = ctx.GetService("Contracts")
  const Layout = ctx.GetService("Layout")
  const System = ctx.GetService("System")
  const Store = ctx.GetService("Store")
  const Toast = (() => {
    try {
      return ctx.GetService("Toast")
    } catch {
      return null
    }
  })()
  const Tabs = (() => {
    try {
      return ctx.GetService("Tabs")
    } catch {
      return null
    }
  })()
  const Console = (() => {
    try {
      return ctx.GetService("Console")
    } catch {
      return null
    }
  })()

  const rev = ctx.CreateSignal()
  const sessionLinks = Store.SessionValue("workspace-links", null)
  const bridge = Contracts.Use("markovstudio.bridge")
  const serverUrlEditor = ctx.CreateEditor("https://")
  const serverNameEditor = ctx.CreateEditor("")
  const embedBySession = new Map()
  const sessionByEmbed = new Map()
  const readyNotified = new Set()
  const embedding = new Map()
  const embedErrors = new Map()
  const pendingCalls = new Map()
  const bridgeWaiters = []
  let deviceInfo = null
  const initialSnap = snapshot()
  let selectedLocation =
    initialSnap && initialSnap.locations && typeof initialSnap.locations.selected === "string"
      ? initialSnap.locations.selected
      : undefined
  let locationEpoch = 0
  let disposed = false

  function logError(message) {
    if (Console && typeof Console.Error === "function") Console.Error(`[markovstudio] ${message}`)
  }

  function showToast(kind, title, description) {
    if (!Toast) return
    try {
      if (kind === "error" && typeof Toast.Error === "function") Toast.Error(title, description)
      else if (kind === "success" && typeof Toast.Success === "function") Toast.Success(title, description)
      else if (typeof Toast.Info === "function") Toast.Info(title, description)
    } catch {}
  }

  function snapshot() {
    if (typeof bridge.State === "function" && bridge.State() !== "active") return null
    return bridge.Get() || null
  }

  function notifyEmbeds() {
    for (const [sessionId, embedId] of embedBySession) {
      try {
        Embeds.PostMessage(embedId, { channel: "markovstudio:desktop:changed", sessionId })
      } catch {
        /* embed may be closing */
      }
    }
  }

  function markChanged() {
    if (disposed) return
    rev.Fire()
    notifyEmbeds()
  }

  function collectResults(snap) {
    if (!snap || !snap.results) return
    for (const [callId, waiter] of Array.from(pendingCalls.entries())) {
      const entry = snap.results[callId]
      if (!entry) continue
      pendingCalls.delete(callId)
      if (waiter.timer !== null) clearTimeout(waiter.timer)
      if (entry.ok === false) waiter.reject(new Error(entry.error || "MARKOV_APP_ERROR"))
      else waiter.resolve(entry.value)
    }
  }

  function wakeBridgeWaiters(snap) {
    if (!snap || typeof snap.request !== "function") return
    while (bridgeWaiters.length > 0) {
      const waiter = bridgeWaiters.shift()
      if (waiter.timer !== null) clearTimeout(waiter.timer)
      waiter.resolve(snap)
    }
  }

  function waitForBridge(timeoutMs) {
    const existing = snapshot()
    if (existing && typeof existing.request === "function") return Promise.resolve(existing)
    return new Promise((resolve, reject) => {
      const entry = { resolve, reject, timer: null }
      if (typeof setTimeout === "function") {
        entry.timer = setTimeout(() => {
          const idx = bridgeWaiters.indexOf(entry)
          if (idx >= 0) bridgeWaiters.splice(idx, 1)
          reject(new Error("MARKOVSTUDIO_BRIDGE_UNAVAILABLE"))
        }, timeoutMs)
      }
      bridgeWaiters.push(entry)
    })
  }

  async function callApp(kind, payload, timeoutMs = CALL_TIMEOUT_MS) {
    if (disposed) throw new Error("WINDOW_DISPOSED")
    const snap = await waitForBridge(Math.min(timeoutMs, 10000))
    const callId = String(snap.request(kind, payload))
    const immediate = snapshot()
    if (immediate && immediate.results && immediate.results[callId]) {
      const entry = immediate.results[callId]
      if (entry.ok === false) throw new Error(entry.error || "MARKOV_APP_ERROR")
      return entry.value
    }
    return new Promise((resolve, reject) => {
      const entry = { resolve, reject, timer: null }
      if (typeof setTimeout === "function") {
        entry.timer = setTimeout(() => {
          pendingCalls.delete(callId)
          reject(new Error(`MARKOV_APP_TIMEOUT:${kind}`))
        }, timeoutMs)
      }
      pendingCalls.set(callId, entry)
    })
  }

  function onBridgeChanged() {
    const snap = snapshot()
    wakeBridgeWaiters(snap)
    collectResults(snap)
    const selected = snap && snap.locations && snap.locations.selected
    if (typeof selected === "string" && selectedLocation !== undefined && selected !== selectedLocation) {
      selectedLocation = selected
      locationEpoch += 1
      const epoch = locationEpoch
      const sessions = new Set([...embedBySession.keys(), ...embedding.keys()])
      for (const [sessionId, embedId] of Array.from(embedBySession.entries())) {
        Embeds.Close(embedId)
        embedBySession.delete(sessionId)
        sessionByEmbed.delete(embedId)
        readyNotified.delete(embedId)
        embedErrors.delete(sessionId)
      }
      embedding.clear()
      if (sessions.size > 0) {
        task.spawn(async () => {
          try {
            for (const sessionId of sessions) {
              if (disposed || epoch !== locationEpoch) return
              await ensureEmbed(sessionId)
            }
          } catch (error) {
            if (disposed || epoch !== locationEpoch) return
            const msg = (error && error.message) || String(error)
            logError(`location reload failed: ${msg}`)
            showToast("error", "Could not reload Research Studio", msg)
            App.Announce(`Markov location changed but the embedded workspace could not reload: ${msg}`)
          } finally {
            markChanged()
          }
        })
      }
    } else if (typeof selected === "string") {
      selectedLocation = selected
    }
    markChanged()
  }

  bridge.Changed.Connect(onBridgeChanged)
  serverUrlEditor.Changed.Connect(() => rev.Fire())
  serverNameEditor.Changed.Connect(() => rev.Fire())
  Embeds.Changed.Connect((id) => {
    if (!sessionByEmbed.has(id)) return
    const status = Embeds.State(id)
    if (!status || status.status !== "ready" || status.loading === true) {
      readyNotified.delete(id)
    } else if (!readyNotified.has(id)) {
      readyNotified.add(id)
      Embeds.PostMessage(id, { channel: "markov:ready" })
    }
    markChanged()
  })

  function linkedWorkspaceFor(sid, locationId) {
    const linked = sid ? sessionLinks.Get(sid) : null
    if (linked && typeof linked === "object" && linked.location === locationId && safeId(linked.workspace)) {
      return linked.workspace
    }
    const snap = snapshot()
    const bindings = snap && snap.context && Array.isArray(snap.context.bindings) ? snap.context.bindings : []
    const migrated = bindings.find(
      (b) => b && b.nativeSession === sid && b.connection === locationId && safeId(b.workspace),
    )
    return migrated ? migrated.workspace : null
  }

  async function ensureEmbed(sessionId) {
    const sid = sessionId || "default"
    if (embedBySession.has(sid)) return embedBySession.get(sid)
    const epoch = locationEpoch
    const active = embedding.get(sid)
    if (active && active.epoch === epoch) return active.promise
    embedErrors.delete(sid)
    const entry = { epoch, promise: null }
    const pending = (async () => {
      try {
        const auth = await callApp("ensureAuth")
        if (disposed || epoch !== locationEpoch) throw new Error("LOCATION_CHANGED")
        if (!auth || typeof auth.originAuthRef !== "string" || typeof auth.allowedOrigin !== "string") {
          throw new Error("PERSONAL_SERVICE_UNAVAILABLE")
        }
        const origin = parseHttpUrl(auth.allowedOrigin).origin
        const snap = snapshot()
        const currentLocationId = (snap && snap.locations && snap.locations.selected) || selectedLocation || "personal"
        const linkedWorkspace = linkedWorkspaceFor(sid, currentLocationId)
        const initialUrl = linkedWorkspace ? `${origin}/explorations/${linkedWorkspace}` : `${origin}/`
        const id = await Embeds.CreateAsync({
          url: initialUrl,
          title: "Markov Research Studio",
          width: 1100,
          height: 760,
          backgroundColor: "#f7f6f1",
          allowedOrigin: origin,
          originAuthRef: auth.originAuthRef,
        })
        if (disposed || epoch !== locationEpoch) {
          Embeds.Close(id)
          throw new Error(disposed ? "WINDOW_DISPOSED" : "LOCATION_CHANGED")
        }
        embedBySession.set(sid, id)
        sessionByEmbed.set(id, sid)
        embedErrors.delete(sid)
        const status = Embeds.State(id)
        if (status && status.status === "ready") {
          readyNotified.add(id)
          Embeds.PostMessage(id, { channel: "markov:ready" })
        }
        markChanged()
        return id
      } catch (error) {
        if (!disposed && epoch === locationEpoch) {
          const message = (error && error.message) || String(error || "PERSONAL_SERVICE_UNAVAILABLE")
          embedErrors.set(sid, message)
          logError(`ensureEmbed(${sid}) failed: ${message}`)
          showToast("error", "Markov Research Studio failed to start", message)
          App.Announce(`MarkovStudio: ${message}`)
          rev.Fire()
        }
        throw error
      } finally {
        if (embedding.get(sid) === entry) embedding.delete(sid)
      }
    })()
    entry.promise = pending
    embedding.set(sid, entry)
    rev.Fire()
    return pending
  }

  function findOpenSessionTab() {
    if (!Tabs || typeof Tabs.List !== "function") return null
    const list = Tabs.List() || []
    return list.find((t) => t && t.active && t.sessionId) || list.find((t) => t && t.sessionId) || null
  }

  function openStudio(toggle) {
    const route = typeof App.Route === "function" ? App.Route() : null
    if (route && route.sessionId) {
      if (toggle && typeof Layout.TogglePanel === "function") {
        Layout.TogglePanel("research-studio", { sessionId: route.sessionId })
      } else if (typeof Layout.OpenPanel === "function") {
        Layout.OpenPanel("research-studio", { sessionId: route.sessionId })
      }
      return
    }
    const tab = findOpenSessionTab()
    if (tab && tab.sessionId) {
      if (Tabs && typeof Tabs.Focus === "function") Tabs.Focus(tab.id)
      if (typeof Layout.OpenPanel === "function") {
        Layout.OpenPanel("research-studio", { sessionId: tab.sessionId })
      }
      return
    }
    showToast(
      "info",
      "Open a session to use Research Studio",
      "Research Studio opens beside any active session. Showing MarkovStudio settings.",
    )
    if (
      (!route || route.kind !== "settings" || route.settingsPage !== "markovstudio.local-servers") &&
      typeof Layout.OpenSettings === "function"
    ) {
      Layout.OpenSettings("local-servers")
    }
  }

  function reply(embedId, request, ok, data, error) {
    if (!request || typeof request.id !== "string") return
    Embeds.PostMessage(embedId, {
      channel: "markovstudio:desktop:reply",
      id: request.id,
      ok,
      data: ok ? (data === undefined ? null : data) : undefined,
      error: ok ? undefined : String(error || "DESKTOP_REQUEST_FAILED"),
    })
  }

  Embeds.Message.Connect((embedId, payload) => {
    if (!payload || payload.channel !== "markovstudio:desktop" || typeof payload.method !== "string") return
    task.spawn(async () => {
      try {
        let data
        switch (payload.method) {
          case "context": {
            const base = await callApp("context")
            const sessionId = sessionByEmbed.get(embedId)
            const locationId = (base && base.location && base.location.id) || "personal"
            const workspace = linkedWorkspaceFor(sessionId, locationId)
            data = {
              ...base,
              jobs: Array.isArray(base && base.jobs) ? base.jobs : [],
              session: sessionId
                ? {
                    title: `OpenCode session ${sessionId}`.trim(),
                    workspace,
                  }
                : null,
            }
            break
          }
          case "link": {
            const sessionId = sessionByEmbed.get(embedId)
            const workspace = payload.payload && payload.payload.workspace
            if (!sessionId) throw new Error("NATIVE_SESSION_REQUIRED")
            if (!safeId(workspace)) throw new Error("INVALID_WORKSPACE_ID")
            const verified = await callApp("verifyWorkspace", { workspace })
            sessionLinks.Set(sessionId, {
              workspace,
              location: (verified && verified.location) || "personal",
            })
            notifyEmbeds()
            data = { linked: true }
            break
          }
          case "openExternal": {
            const rawUrl = payload.payload && payload.payload.url
            let target
            try {
              target = parseHttpUrl(rawUrl)
            } catch {
              throw new Error("UNSAFE_EXTERNAL_URL")
            }
            if (target.hasUserinfo || !["https:", "http:"].includes(target.protocol)) {
              throw new Error("UNSAFE_EXTERNAL_URL")
            }
            System.OpenExternal(target.href)
            data = null
            break
          }
          case "runAgent":
            data = await callApp("runAgent", {
              agent: payload.payload && payload.payload.agent,
              project: payload.payload && payload.payload.project,
            })
            break
          case "stopAgent":
            data = await callApp("stopAgent", { agent: payload.payload && payload.payload.agent })
            break
          case "attach": {
            const item = payload.payload
            if (
              !item ||
              !safeId(item.workspace) ||
              !ATTACHMENT_KINDS.has(item.kind) ||
              typeof item.target !== "string" ||
              !item.target.trim() ||
              item.target.length > 256 ||
              typeof item.label !== "string" ||
              !item.label.trim() ||
              item.label.length > 240
            ) {
              throw new Error("INVALID_ATTACHMENT")
            }
            const verified = await callApp("verifyWorkspace", { workspace: item.workspace })
            const origin = verified && typeof verified.origin === "string" ? verified.origin : null
            let href = origin ? `${origin}/explorations/${item.workspace}` : undefined
            if (item.href !== undefined && item.href !== null && item.href !== "") {
              if (typeof item.href !== "string") throw new Error("INVALID_ATTACHMENT")
              let parsedHref
              try {
                parsedHref = parseHttpUrl(item.href)
              } catch {
                throw new Error("INVALID_ATTACHMENT")
              }
              if (parsedHref.hasUserinfo || (origin && parsedHref.origin !== origin)) {
                throw new Error("INVALID_ATTACHMENT")
              }
              href = parsedHref.href
            }
            const note = {
              title: item.label.trim(),
              text: `Markov ${item.kind}: ${item.label.trim()}\nExploration: ${item.workspace}\nReference: ${item.target.trim()}`,
              origin: "markovstudio",
              ...(href ? { href } : {}),
            }
            const attached = Composer.AttachNote(note)
            if (!attached) throw new Error("SESSION_NOT_AVAILABLE")
            data = { attached: true }
            break
          }
          default:
            throw new Error("UNKNOWN_DESKTOP_METHOD")
        }
        reply(embedId, payload, true, data)
      } catch (error) {
        reply(embedId, payload, false, undefined, (error && error.message) || error)
      }
    })
  })

  ctx.AddPanel({
    id: "research-studio",
    title: "Research Studio",
    description: "Shared scientific workspaces with private session boundaries.",
    icon: "flask",
    launcher: true,
    transient: false,
    render: (view, props) => {
      const sid = (props && props.sessionId) || "default"
      return view.Memo("research-studio", `${sid}:${rev.Version()}:${bridge.Generation()}`, () => {
        const snap = snapshot()
        const embedId = embedBySession.get(sid)
        const errorText = embedErrors.get(sid)
        if (!embedId) {
          if (errorText) {
            return ui.col({ key: "embed-start-error", pad: 16, gap: 10 }, [
              ui.text("Research Studio could not start.", { weight: "semibold", color: "status-danger" }),
              ui.text(errorText, { color: "text-weak", wrap: true }),
              ui.row({ gap: 8 }, [
                ui.button({
                  key: "retry-start",
                  text: "Retry",
                  onPress: () => {
                    embedErrors.delete(sid)
                    rev.Fire()
                    task.spawn(() => ensureEmbed(sid).catch(() => {}))
                  },
                }),
                ui.button({
                  key: "open-settings",
                  text: "MarkovStudio Settings",
                  variant: "ghost",
                  onPress: () => {
                    if (typeof Layout.OpenSettings === "function") Layout.OpenSettings("local-servers")
                  },
                }),
              ]),
            ])
          }
          if (!embedding.has(sid)) {
            task.delay(0, () => {
              if (!disposed && !embedBySession.has(sid) && !embedding.has(sid) && !embedErrors.has(sid)) {
                ensureEmbed(sid).catch(() => {})
              }
            })
          }
          const localState =
            (snap && snap.locations && snap.locations.personal && snap.locations.personal.status) || "starting"
          return ui.col({ key: "loading", pad: 16, gap: 8 }, [
            ui.text(`Starting Markov Research Studio (${localState})…`, { color: "text-strong" }),
            ui.text("The personal service remains local. Team access requires explicit sign-in.", {
              color: "text-weak",
              wrap: true,
            }),
            ui.button({
              key: "loading-settings",
              text: "Open MarkovStudio Settings",
              variant: "ghost",
              size: "small",
              onPress: () => {
                if (typeof Layout.OpenSettings === "function") Layout.OpenSettings("local-servers")
              },
            }),
          ])
        }
        const status = Embeds.State(embedId)
        if (!status || status.status === "error" || status.status === "unavailable" || status.status === "closed") {
          return ui.col({ key: "embed-error", pad: 16, gap: 10 }, [
            ui.text("Research Studio could not be displayed.", { weight: "semibold", color: "status-danger" }),
            ui.text((status && status.error) || "Check the local service or browser engine and retry.", {
              color: "text-weak",
              wrap: true,
            }),
            ui.row({ gap: 8 }, [
              ui.button({
                key: "retry-embed",
                text: "Retry",
                onPress: () => {
                  if (status && status.status === "error") {
                    readyNotified.delete(embedId)
                    Embeds.Reload(embedId)
                    rev.Fire()
                  } else {
                    Embeds.Close(embedId)
                    embedBySession.delete(sid)
                    sessionByEmbed.delete(embedId)
                    readyNotified.delete(embedId)
                    embedErrors.delete(sid)
                    rev.Fire()
                    task.spawn(() => ensureEmbed(sid).catch(() => {}))
                  }
                },
              }),
              ui.button({
                key: "error-settings",
                text: "MarkovStudio Settings",
                variant: "ghost",
                onPress: () => {
                  if (typeof Layout.OpenSettings === "function") Layout.OpenSettings("local-servers")
                },
              }),
            ]),
          ])
        }
        return ui.embed({ key: `markov:${sid}`, embed: embedId, grow: 1, minW: 280, minH: 240 })
      })
    },
    onClose: (props) => {
      const sid = (props && props.sessionId) || "default"
      const id = embedBySession.get(sid)
      if (id) {
        Embeds.Close(id)
        embedBySession.delete(sid)
        sessionByEmbed.delete(id)
        readyNotified.delete(id)
      }
      embedErrors.delete(sid)
      rev.Fire()
    },
  })

  ctx.AddSettingsPage({
    id: "local-servers",
    title: "MarkovStudio",
    icon: "flask",
    description: "Personal research service, team locations, worker status and saved receipts.",
    entries: [
      { id: "local-status", title: "Personal research service", keywords: "markov local sidecar personal" },
      { id: "team-servers", title: "Team servers", keywords: "markov device code sign in team hub" },
      { id: "credential-storage", title: "Credential storage", keywords: "markov secrets keyring credentials memory" },
      { id: "native-workers", title: "Agent work on this computer", keywords: "markov worker runtime" },
      { id: "saved-results", title: "Saved result deliveries", keywords: "markov outbox reconcile" },
    ],
    render: (view) =>
      view.Memo(
        "settings",
        `${rev.Version()}:${bridge.Generation()}:${serverUrlEditor.Version()}:${serverNameEditor.Version()}`,
        () => {
          const snap = snapshot()
          const locations = (snap && snap.locations) || {
            personal: {
              id: "personal",
              kind: "personal",
              name: "Local",
              status: "stopped",
              url: null,
              persistentAuth: true,
            },
            connections: [],
            selected: "personal",
          }
          const context = (snap && snap.context) || {
            engineVersion: ENGINE_VERSION,
            credentialStorage: "unavailable",
            memoryAuth: true,
            workers: [],
            jobs: [],
            outbox: [],
            pendingDevice: null,
          }
          const local = locations.personal || {
            id: "personal",
            name: "Local",
            status: "stopped",
            url: null,
            persistentAuth: true,
          }
          const localError = snap && snap.localError
          const storage = context.credentialStorage || "unavailable"
          const memoryAuth = context.memoryAuth === true || storage !== "system"
          const connections = Array.isArray(locations.connections) ? locations.connections : []
          const workers = Array.isArray(context.workers) ? context.workers : []
          const outboxItems = Array.isArray(context.outbox) ? context.outbox : []
          const activeDevice =
            deviceInfo ||
            (context.pendingDevice
              ? {
                  connection_id: context.pendingDevice.connectionId,
                  user_code: context.pendingDevice.userCode,
                  verification_uri: context.pendingDevice.verificationUri,
                }
              : null)

          const locationRows = [local, ...connections].map((location) => {
            const needsAuth = location.id !== "personal" && location.status === "auth_required"
            const memNote =
              location.id !== "personal" && location.status === "ready" && location.persistentAuth === false
                ? " · memory-only auth"
                : ""
            return ui.settingsRow(
              {
                key: `row-location-${location.id}`,
                id: location.id === "personal" ? "local-status" : `team-${location.id}`,
                title: location.name || location.id,
                description:
                  location.id === "personal"
                    ? `Local sidecar · ${local.status}${local.url ? ` (${local.url})` : ""}`
                    : `${location.url || ""} · ${needsAuth ? "sign-in required" : location.status || "ready"}${memNote}`,
              },
              ui.row({ key: `actions-location-${location.id}`, gap: 8 }, [
                needsAuth
                  ? ui.button({
                      key: `resignin-${location.id}`,
                      text: "Sign in again",
                      disabled: !snap,
                      onPress: () =>
                        task.spawn(async () => {
                          try {
                            deviceInfo = await callApp("addTeamServer", {
                              connectionId: location.id,
                              url: location.url,
                              name: location.name,
                            })
                            System.OpenExternal(deviceInfo.verification_uri)
                            rev.Fire()
                          } catch (e) {
                            const msg = (e && e.message) || String(e)
                            logError(`re-sign-in failed: ${msg}`)
                            showToast("error", "Team sign-in failed", msg)
                          }
                        }),
                    })
                  : ui.button({
                      key: `location-${location.id}`,
                      text: locations.selected === location.id ? "Current" : "Use",
                      disabled: !snap || locations.selected === location.id,
                      onPress: () =>
                        task.spawn(async () => {
                          try {
                            await callApp("selectLocation", { id: location.id })
                            showToast("success", "Markov location updated", `Active location: ${location.name}`)
                          } catch (e) {
                            const msg = (e && e.message) || String(e)
                            logError(`selectLocation failed: ${msg}`)
                            showToast("error", "Location switch failed", msg)
                            App.Announce(`Location switch failed: ${msg}`)
                          }
                        }),
                    }),
                location.id !== "personal"
                  ? ui.button({
                      key: `disconnect-${location.id}`,
                      text: "Disconnect",
                      variant: "ghost",
                      disabled: !snap,
                      onPress: () =>
                        task.spawn(async () => {
                          try {
                            await callApp("disconnect", { id: location.id })
                            showToast("info", "Disconnected team server", location.name)
                          } catch (e) {
                            const msg = (e && e.message) || String(e)
                            showToast("error", "Disconnect failed", msg)
                          }
                        }),
                    })
                  : null,
              ]),
            )
          })

          const summaryRows = [
            ui.settingsRow(
              {
                key: "row-credential-storage",
                id: "credential-storage",
                title: "Credential storage",
                description: !memoryAuth
                  ? "Encrypted OS keychain active."
                  : "Memory-only fallback active (credentials are not saved across restarts).",
              },
              ui.text(!memoryAuth ? "OS keychain" : "Memory only", {
                color: !memoryAuth ? "status-success" : "status-warning",
              }),
            ),
            ui.settingsRow(
              {
                key: "row-native-workers",
                id: "native-workers",
                title: "Agent work on this computer",
                description: "Stateless native generation workers bound to this computer.",
              },
              ui.text(`${workers.length} active`, { color: "text-muted" }),
            ),
            ...workers.map((worker) =>
              ui.settingsRow(
                {
                  key: `row-worker-${worker.location}-${worker.agent}`,
                  id: `worker-${worker.location}-${worker.agent}`,
                  title: `Agent ${String(worker.agent || "").slice(0, 8)}`,
                  description: `${worker.location || "personal"} · ${worker.status || "running"}${worker.error ? ` (${worker.error})` : ""}`,
                },
                ui.button({
                  key: `stop-worker-${worker.location}-${worker.agent}`,
                  text: "Stop",
                  variant: "ghost",
                  size: "small",
                  disabled: !snap,
                  onPress: () =>
                    task.spawn(async () => {
                      try {
                        await callApp("stopAgent", { agent: worker.agent, location: worker.location })
                        showToast("info", "Stopped native worker")
                      } catch (e) {
                        showToast("error", "Could not stop worker", (e && e.message) || String(e))
                      }
                    }),
                }),
              ),
            ),
            ui.settingsRow(
              {
                key: "row-saved-results",
                id: "saved-results",
                title: "Saved result deliveries",
                description: "Atomic outbox receipts awaiting server confirmation or reconciliation.",
              },
              ui.text(`${outboxItems.length} pending`, { color: "text-muted" }),
            ),
            ...outboxItems.map((item) =>
              ui.settingsRow(
                {
                  key: `row-outbox-${item.id}`,
                  id: `outbox-${item.id}`,
                  title: `Task ${String(item.task || item.taskId || "").slice(0, 8)} · Attempt ${String(item.id || "").slice(0, 8)}`,
                  description: `${item.connection || "personal"} · ${item.error || item.status || "pending"}`,
                },
                ui.row({ key: `actions-outbox-${item.id}`, gap: 6 }, [
                  ui.button({
                    key: `retry-outbox-${item.id}`,
                    text: "Retry",
                    size: "small",
                    disabled: !snap,
                    onPress: () =>
                      task.spawn(async () => {
                        try {
                          await callApp("retryOutbox", { connection: item.connection, id: item.id })
                          showToast("success", "Delivered saved result")
                        } catch (e) {
                          showToast("error", "Retry failed", (e && e.message) || String(e))
                        }
                      }),
                  }),
                  ui.button({
                    key: `archive-outbox-${item.id}`,
                    text: "Archive",
                    variant: "ghost",
                    size: "small",
                    disabled: !snap,
                    onPress: () =>
                      task.spawn(async () => {
                        try {
                          await callApp("archiveReceipt", { connection: item.connection, id: item.id })
                          showToast("info", "Archived reconciled receipt")
                        } catch (e) {
                          showToast("error", "Archive refused", (e && e.message) || String(e))
                        }
                      }),
                  }),
                ]),
              ),
            ),
          ]

          const children = [
            ui.text(`MarkovStudio · Local & team servers (OpenCode Rune ${context.engineVersion || ENGINE_VERSION})`, {
              key: "settings-heading",
              size: 16,
              weight: "semibold",
            }),
            localError
              ? ui.text(`Personal service error: ${localError}`, {
                  key: "settings-local-error",
                  color: "status-danger",
                  wrap: true,
                })
              : null,
            ui.settingsList({ key: "markov-locations-list" }, locationRows),
            ui.row({ key: "settings-personal-actions", gap: 8 }, [
              ui.button({
                key: "start-personal-btn",
                text: local.status === "ready" ? "Open Research Studio" : "Start personal service",
                disabled: !snap,
                onPress: () =>
                  task.spawn(async () => {
                    try {
                      await callApp("ensurePersonal")
                      showToast("success", "Personal research service ready")
                      openStudio(false)
                    } catch (e) {
                      const msg = (e && e.message) || String(e)
                      logError(`ensurePersonal failed: ${msg}`)
                      showToast("error", "Personal service failed", msg)
                      App.Announce(`MarkovStudio: ${msg}`)
                    }
                  }),
              }),
              ui.button({
                key: "refresh-status-btn",
                text: "Refresh status",
                variant: "ghost",
                onPress: () =>
                  task.spawn(async () => {
                    try {
                      if (snap) await callApp("outbox")
                    } catch {}
                    rev.Fire()
                  }),
              }),
            ]),
            ui.divider({ key: "settings-divider-team" }),
            ui.settingsRow(
              {
                key: "settings-team-header",
                id: "team-servers",
                title: "Connect a Markov team server",
                description:
                  "Device-code sign-in. Credentials stay in the OS keychain when available; otherwise memory only.",
              },
              ui.text(`${connections.length} connected`, { color: "text-muted" }),
            ),
            ui.field({
              key: "team-server-url",
              editor: serverUrlEditor,
              label: "Markov server URL",
              placeholder: "https://markov.example.org",
              clearable: true,
            }),
            ui.field({
              key: "team-server-name",
              editor: serverNameEditor,
              label: "Location name",
              placeholder: "Research team",
              clearable: true,
            }),
            ui.row({ key: "settings-team-actions", gap: 8 }, [
              ui.button({
                key: "start-team-signin",
                text: activeDevice
                  ? `Device code: ${activeDevice.user_code} · Open sign-in page`
                  : "Start team sign-in",
                disabled: !snap || (!activeDevice && !serverUrlEditor.Text().trim()),
                onPress: () =>
                  task.spawn(async () => {
                    try {
                      if (activeDevice) {
                        System.OpenExternal(activeDevice.verification_uri)
                      } else {
                        deviceInfo = await callApp("addTeamServer", {
                          url: serverUrlEditor.Text().trim(),
                          name: serverNameEditor.Text().trim(),
                        })
                        System.OpenExternal(deviceInfo.verification_uri)
                        rev.Fire()
                      }
                    } catch (e) {
                      const msg = (e && e.message) || String(e)
                      logError(`addTeamServer failed: ${msg}`)
                      showToast("error", "Team sign-in failed", msg)
                      App.Announce(`Team sign-in failed: ${msg}`)
                    }
                  }),
              }),
              activeDevice
                ? ui.button({
                    key: "poll-team-signin",
                    text: "I approved the code · Check sign-in",
                    onPress: () =>
                      task.spawn(async () => {
                        try {
                          const result = await callApp("pollTeamServer")
                          if (result && result.status === "ready") {
                            deviceInfo = null
                            showToast("success", "Connected to Markov team server")
                          } else if (result && (result.status === "expired" || result.status === "denied")) {
                            deviceInfo = null
                            showToast("error", "Team sign-in ended", result.status)
                          } else {
                            showToast("info", "Team sign-in status", (result && result.status) || "pending")
                          }
                          rev.Fire()
                        } catch (e) {
                          const msg = (e && e.message) || String(e)
                          if (
                            msg === "CONNECTION_ACCOUNT_MISMATCH" ||
                            msg === "EXPIRED_DEVICE_CODE" ||
                            msg === "INVALID_DEVICE_CODE"
                          ) {
                            deviceInfo = null
                          }
                          logError(`pollTeamServer failed: ${msg}`)
                          showToast("error", "Team sign-in failed", msg)
                          App.Announce(`Team sign-in failed: ${msg}`)
                          rev.Fire()
                        }
                      }),
                  })
                : null,
              activeDevice
                ? ui.button({
                    key: "cancel-team-signin",
                    text: "Cancel",
                    variant: "ghost",
                    onPress: () =>
                      task.spawn(async () => {
                        deviceInfo = null
                        try {
                          await callApp("cancelTeamServer")
                        } catch {}
                        rev.Fire()
                      }),
                  })
                : null,
            ]),
            ui.divider({ key: "settings-divider-summary" }),
            ui.settingsList({ key: "markov-summary-list" }, summaryRows),
          ]

          return ui.col({ key: "settings-root", w: "full", gap: 14 }, children)
        },
      ),
  })

  ctx.AddSlot({
    id: "private-boundary",
    at: "session.header",
    order: 50,
    render: (view) =>
      view.Memo("privacy", bridge.Generation(), () =>
        ui.pill({ text: "Private session · Markov sharing is explicit", tone: "accent" }),
      ),
  })
  ctx.AddSlot({
    id: "markov-status",
    at: "window.bottom",
    order: 50,
    render: (view) =>
      view.Memo("status", `${rev.Version()}:${bridge.Generation()}`, () => {
        const snap = snapshot()
        const loc = snap && snap.context && snap.context.location
        const label = loc && loc.kind === "team" ? `MarkovStudio · ${loc.name}` : "MarkovStudio · Local research"
        return ui.pill({
          text: label,
          icon: "flask",
          tone: "accent",
          onPress: () => {
            if (typeof Layout.OpenSettings === "function") Layout.OpenSettings("local-servers")
          },
        })
      }),
  })
  ctx.AddTitlebarItem({
    id: "open-research-studio",
    alwaysInTitlebar: true,
    show: () => ({
      label: "Research Studio",
      title: "Open or toggle Markov Research Studio",
      icon: "flask",
    }),
    run: () => openStudio(true),
  })
  ctx.AddCommand({
    id: "open-research-studio",
    title: "Open Research Studio",
    group: "MarkovStudio",
    run: () => openStudio(false),
  })

  App.VisibilityChanged.Connect((visible) => {
    if (visible) markChanged()
  })
  ctx.Disposing.Connect(() => {
    disposed = true
    for (const waiter of pendingCalls.values()) {
      if (waiter.timer !== null) clearTimeout(waiter.timer)
      waiter.reject(new Error("WINDOW_DISPOSED"))
    }
    pendingCalls.clear()
    while (bridgeWaiters.length > 0) {
      const waiter = bridgeWaiters.shift()
      if (waiter.timer !== null) clearTimeout(waiter.timer)
      waiter.reject(new Error("WINDOW_DISPOSED"))
    }
    for (const id of embedBySession.values()) Embeds.Close(id)
    embedBySession.clear()
    sessionByEmbed.clear()
    readyNotified.clear()
    embedErrors.clear()
  })
  return true
})
