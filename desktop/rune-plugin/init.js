const plugin = require("@opencode/plugin")
const ui = require("@opencode/ui")

module.exports = plugin.defineWindow((ctx) => {
  const App = ctx.GetService("App")
  const Embeds = ctx.GetService("Embeds")
  const Composer = ctx.GetService("Composer")
  const Contracts = ctx.GetService("Contracts")
  const I18n = ctx.GetService("I18n")
  const System = ctx.GetService("System")
  const Store = ctx.GetService("Store")
  const sessionLinks = Store.SessionValue("workspace-links", null)
  const bridge = Contracts.Use("markovstudio.bridge")
  const serverUrlEditor = ctx.CreateEditor("https://")
  const serverNameEditor = ctx.CreateEditor("")
  const embedBySession = new Map()
  const sessionByEmbed = new Map()
  const readyNotified = new Set()
  const embedding = new Map()
  let revision = 0
  let deviceInfo = null
  let selectedLocation
  let switchingEmbeds = false

  function changed() {
    revision += 1
    const api = bridge.Get()
    const selected = api && api.listLocations().selected
    if (
      typeof selected === "string" &&
      selectedLocation !== undefined &&
      selected !== selectedLocation &&
      !switchingEmbeds
    ) {
      switchingEmbeds = true
      task.spawn(async () => {
        try {
          if (api.revokeEmbedAuths) api.revokeEmbedAuths()
          const sessions = Array.from(embedBySession.keys())
          for (const [sessionId, embedId] of Array.from(embedBySession.entries())) {
            Embeds.Close(embedId)
            embedBySession.delete(sessionId)
            sessionByEmbed.delete(embedId)
            readyNotified.delete(embedId)
          }
          for (const sessionId of sessions) await ensureEmbed(sessionId)
        } catch (error) {
          App.Announce(`Markov location changed but the embedded workspace could not reload: ${error.message}`)
        } finally {
          switchingEmbeds = false
        }
      })
    }
    if (typeof selected === "string") selectedLocation = selected
    for (const [sessionId, embedId] of embedBySession) {
      try {
        Embeds.PostMessage(embedId, { channel: "markovstudio:desktop:changed", sessionId })
      } catch {
        /* embed may be closing */
      }
    }
  }
  bridge.Changed.Connect(changed)
  serverUrlEditor.Changed.Connect(changed)
  serverNameEditor.Changed.Connect(changed)
  Embeds.Changed.Connect((id) => {
    if (!Array.from(embedBySession.values()).includes(id)) return
    const status = Embeds.State(id)
    if (status.status === "ready" && !readyNotified.has(id)) {
      readyNotified.add(id)
      Embeds.PostMessage(id, { channel: "markov:ready" })
    }
    changed()
  })

  async function ensureEmbed(sessionId) {
    if (embedBySession.has(sessionId)) return embedBySession.get(sessionId)
    if (embedding.has(sessionId)) return embedding.get(sessionId)
    const pending = (async () => {
      const api = bridge.Get()
      if (!api) throw new Error("MARKOVSTUDIO_BRIDGE_UNAVAILABLE")
      const context = await api.ensurePersonal()
      const authRef = await api.ensureAuth()
      if (!context.workspaceUrl || !authRef || typeof authRef.originAuthRef !== "string")
        throw new Error("PERSONAL_SERVICE_UNAVAILABLE")
      const origin = new URL(context.workspaceUrl).origin
      const id = await Embeds.CreateAsync({
        url: `${origin}/`,
        title: "Markov Research Studio",
        width: 1100,
        height: 760,
        backgroundColor: "#f7f6f1",
        allowedOrigin: origin,
        originAuthRef: authRef.originAuthRef,
      })
      embedBySession.set(sessionId, id)
      sessionByEmbed.set(id, sessionId)
      const status = Embeds.State(id)
      if (status.status === "ready") {
        readyNotified.add(id)
        Embeds.PostMessage(id, { channel: "markov:ready" })
      }
      changed()
      return id
    })()
    embedding.set(sessionId, pending)
    try {
      return await pending
    } finally {
      embedding.delete(sessionId)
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
      const api = bridge.Get()
      try {
        if (!api) throw new Error("MARKOVSTUDIO_BRIDGE_UNAVAILABLE")
        let data
        switch (payload.method) {
          case "context": {
            data = await api.context()
            const sessionId = sessionByEmbed.get(embedId)
            const linkedWorkspace = sessionId ? sessionLinks.Get(sessionId) : null
            data = {
              ...data,
              session: {
                title: `OpenCode session ${sessionId || ""}`.trim(),
                workspace: (linkedWorkspace && linkedWorkspace.workspace) || null,
              },
            }
            break
          }
          case "link": {
            const sessionId = sessionByEmbed.get(embedId)
            const workspace = payload.payload && payload.payload.workspace
            if (!sessionId || typeof workspace !== "string" || !workspace) throw new Error("NATIVE_SESSION_REQUIRED")
            const context = await api.context()
            sessionLinks.Set(sessionId, {
              workspace,
              location: (context.location && context.location.id) || "personal",
            })
            data = { linked: true }
            break
          }
          case "openExternal": {
            const target = new URL(payload.payload && payload.payload.url)
            if (!["https:", "http:"].includes(target.protocol)) throw new Error("UNSAFE_EXTERNAL_URL")
            System.OpenExternal(target.href)
            data = null
            break
          }
          case "runAgent":
            data = await api.runAgent(
              payload.payload && payload.payload.agent,
              payload.payload && payload.payload.project,
            )
            break
          case "stopAgent":
            data = await api.stopAgent(payload.payload && payload.payload.agent)
            break
          case "openExternal":
            data = await api.openExternal(payload.payload && payload.payload.url)
            break
          case "attach": {
            const item = payload.payload
            if (
              !item ||
              typeof item.workspace !== "string" ||
              typeof item.target !== "string" ||
              typeof item.label !== "string"
            )
              throw new Error("INVALID_ATTACHMENT")
            const attached = Composer.AttachNote({
              title: item.label,
              text: `Markov ${item.kind}: ${item.label}\nExploration: ${item.workspace}\nReference: ${item.target}`,
              href: item.href,
              origin: "markovstudio",
            })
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
    render: (view, props) =>
      view.Memo("research-studio", `${props.sessionId}:${revision}:${bridge.Generation()}`, () => {
        const embedId = embedBySession.get(props.sessionId)
        if (!embedId) {
          task.spawn(() =>
            ensureEmbed(props.sessionId).catch((error) => {
              App.Announce(`MarkovStudio: ${error.message}`)
              changed()
            }),
          )
          return ui.col({ key: "loading", pad: 16, gap: 8 }, [
            ui.text("Starting Markov Research Studio…", { color: "text-muted" }),
            ui.text("The personal service remains local. Team access requires explicit sign-in.", {
              color: "text-muted",
            }),
          ])
        }
        const status = Embeds.State(embedId)
        if (status.status === "error")
          return ui.col({ key: "embed-error", pad: 16, gap: 8 }, [
            ui.text("Research Studio could not be opened."),
            ui.text(status.error || "Check the local service and retry.", { color: "text-muted" }),
            ui.button({
              text: "Retry",
              onPress: () => {
                Embeds.Reload(embedId)
                changed()
              },
            }),
          ])
        return ui.embed({ key: `markov:${props.sessionId}`, embed: embedId, grow: 1, minW: 280, minH: 240 })
      }),
    onClose: (props) => {
      const id = embedBySession.get(props.sessionId)
      if (id) {
        Embeds.Close(id)
        embedBySession.delete(props.sessionId)
        sessionByEmbed.delete(id)
        readyNotified.delete(id)
        changed()
      }
    },
  })

  ctx.AddSettingsPage({
    id: "local-servers",
    title: "Local & servers",
    description: "Personal research service, team locations, worker status and saved receipts.",
    entries: [
      { id: "local-status", title: "Personal research service", keywords: "markov local sidecar" },
      { id: "team-servers", title: "Team servers", keywords: "markov device code sign in" },
      { id: "native-workers", title: "Agent work on this computer", keywords: "markov worker runtime" },
      { id: "saved-results", title: "Saved result deliveries", keywords: "markov outbox reconcile" },
    ],
    render: (view) =>
      view.Memo("settings", `${revision}:${bridge.Generation()}`, () => {
        const api = bridge.Get()
        const locations = api
          ? api.listLocations()
          : { personal: { status: "starting" }, connections: [], selected: "personal" }
        const local = locations.personal
        const storage = api ? api.publicContext().credentialStorage : "unavailable"
        const switchButtons = [locations.personal, ...locations.connections].map((location) =>
          ui.button({
            key: `location-${location.id}`,
            text: `${locations.selected === location.id ? "Current · " : "Use · "}${location.name}`,
            disabled: locations.selected === location.id,
            onPress: () =>
              task.spawn(async () => {
                try {
                  await api.selectLocation(location.id)
                  changed()
                } catch (e) {
                  App.Announce(`Location switch failed: ${e.message}`)
                }
              }),
          }),
        )
        return ui.col({ key: "settings-root", pad: 16, gap: 12 }, [
          ui.text("MarkovStudio · OpenCode Rune 2.6.7", { size: 16, weight: "semibold" }),
          ui.text(`Personal service: ${local.status}`, {
            color: local.status === "ready" ? "status-success" : "text-weak",
          }),
          ...switchButtons,
          ui.button({
            text: local.status === "ready" ? "Open Research Studio" : "Start personal service",
            onPress: () =>
              task.spawn(() =>
                ensureEmbed(App.Route().sessionId || "settings").catch((e) =>
                  App.Announce(`MarkovStudio: ${e.message}`),
                ),
              ),
          }),
          ui.divider(),
          ui.text(
            "Add a Markov team server with device-code sign-in. Credentials use the OS keychain when available; otherwise they stay in memory only.",
            { color: "text-weak", wrap: true },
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
          ui.button({
            text: deviceInfo ? `Device code: ${deviceInfo.user_code} · Open sign-in page` : "Start team sign-in",
            disabled: !api || !serverUrlEditor.Text().trim(),
            onPress: () =>
              task.spawn(async () => {
                try {
                  if (deviceInfo) System.OpenExternal(deviceInfo.verification_uri)
                  else {
                    deviceInfo = await api.addTeamServer(serverUrlEditor.Text().trim(), serverNameEditor.Text().trim())
                    System.OpenExternal(deviceInfo.verification_uri)
                    changed()
                  }
                } catch (e) {
                  App.Announce(`Team sign-in failed: ${e.message}`)
                }
              }),
          }),
          deviceInfo &&
            ui.button({
              text: "I approved the code · Check sign-in",
              onPress: () =>
                task.spawn(async () => {
                  try {
                    const result = await api.pollTeamServer()
                    if (result.status === "ready") deviceInfo = null
                    else App.Announce(`Team sign-in: ${result.status}`)
                    changed()
                  } catch (e) {
                    App.Announce(`Team sign-in failed: ${e.message}`)
                  }
                }),
            }),
          ui.text(`Credential storage: ${storage}`, {
            color: storage === "system" ? "status-success" : "status-warning",
          }),
          ui.text(`Registered team servers: ${(api ? api.listLocations().connections : []).length}`, {
            color: "text-muted",
          }),
          ui.text(`Native worker jobs: ${(api ? api.publicContext().workers : []).length}`, { color: "text-muted" }),
          ui.text(`Saved receipts awaiting reconciliation: ${(api ? api.publicContext().outbox : []).length}`, {
            color: "text-muted",
          }),
          ui.button({ text: "Refresh status", onPress: changed }),
        ])
      }),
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
      view.Memo("status", `${revision}:${bridge.Generation()}`, () =>
        ui.pill({ text: "MarkovStudio · Local research", tone: "accent" }),
      ),
  })
  ctx.AddTitlebarItem({
    id: "open-research-studio",
    alwaysInTitlebar: true,
    show: () => ({ label: "Research Studio", icon: "flask" }),
    run: () =>
      task.spawn(() =>
        ensureEmbed(App.Route().sessionId || "titlebar").catch((e) => App.Announce(`MarkovStudio: ${e.message}`)),
      ),
  })
  ctx.AddCommand({
    id: "open-research-studio",
    title: "Open Research Studio",
    group: "MarkovStudio",
    run: () =>
      task.spawn(() =>
        ensureEmbed(App.Route().sessionId || "command").catch((e) => App.Announce(`MarkovStudio: ${e.message}`)),
      ),
  })

  App.VisibilityChanged.Connect((visible) => {
    if (visible) changed()
  })
  ctx.Disposing.Connect(() => {
    for (const id of embedBySession.values()) Embeds.Close(id)
    embedBySession.clear()
  })
  return true
})
