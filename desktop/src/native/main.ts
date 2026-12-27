import { existsSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"
import { app, ipcMain, safeStorage, session, shell, WebContentsView, type IpcMainInvokeEvent } from "electron"
import { Schema } from "effect"
import type { Plugin } from "@opencode/plugin/gui/main"
import { DesktopRequest, PersistentState, Studio, WorkspaceState } from "./contract.ts"
import { HubError } from "./http.ts"
import { applyImport, ImportRequestSchema, scanImports } from "./importing.ts"
import { allowEmbeddedPermission } from "./permissions.ts"
import { createWorkbench } from "./workbench.ts"

const DESKTOP = "markovstudio:desktop"

const IMPORT = "markovstudio:import"

const ImportCall = Schema.Struct({
  action: Schema.Literals(["scan", "apply", "home"]),
  input: Schema.optional(Schema.Json),
})

type JsonValue = typeof Schema.Json.Type

const CHANGED = "markovstudio:changed"

const web = (value: string) => {
  try {
    const url = new URL(value)

    return url.protocol === "https:" || url.protocol === "http:" ? url : undefined
  } catch {
    return undefined
  }
}

type View = {
  connection: string
  window: number
  view: WebContentsView
  claims: Set<string>
  close(): void
}

const setup: Plugin.MainSetup = (ctx) => {
  const store = ctx.storage.store("research", {
    schema: PersistentState,
    initial: { connections: [], bindings: [], runners: [], outbox: [] },
  })

  const binary = join(process.resourcesPath, "markov", process.platform === "win32" ? "markov-core.exe" : "markov-core")
  const configured = process.env.MARKOV_DESKTOP_BACKEND_COMMAND
  // Built next to the desktop's own preload; see the overlay for electron.vite.config.ts.
  const preload = join(dirname(fileURLToPath(import.meta.url)), "../preload/markovstudio.cjs")

  const command = configured
    ? Schema.decodeUnknownSync(Schema.Array(Schema.String))(JSON.parse(configured))
    : existsSync(binary)
      ? [binary]
      : ["markov"]

  const notifications = { changed: () => {} }
  const embedded = new Map<string, View>()

  const encrypted = () =>
    safeStorage.isEncryptionAvailable() &&
    (process.platform !== "linux" || safeStorage.getSelectedStorageBackend() !== "basic_text")

  const show = async (connection: string, path: string, windowId: number, signal: AbortSignal, claim: string) => {
    const window = ctx.windows.get(windowId)

    if (!window || ctx.signal.aborted) throw new HubError("WINDOW_UNAVAILABLE")
    const client = workbench.connections.client(connection)
    await client.request("/me", Schema.JsonObject, { signal: AbortSignal.any([ctx.signal, signal]) })

    if (ctx.signal.aborted || signal.aborted || window.isDestroyed()) throw new HubError("WINDOW_UNAVAILABLE")
    const url = new URL(path, client.origin)

    if (url.origin !== client.origin) throw new HubError("INVALID_WORKSPACE_PATH")

    const existing = Array.from(embedded.entries()).find(
      ([, item]) => item.window === windowId && item.connection === connection,
    )

    if (existing) {
      const [id, item] = existing
      item.claims.add(claim)

      if (item.view.webContents.getURL() !== url.href) await item.view.webContents.loadURL(url.href)

      return id
    }

    // One workspace view per window: switching location replaces it.
    embedded.forEach((item) => {
      if (item.window === windowId) item.close()
    })
    const partition = session.fromPartition(`markovstudio-${connection}`, { cache: true })
    partition.setPermissionRequestHandler((contents, permission, callback, details) => {
      callback(allowEmbeddedPermission(permission, details?.requestingUrl, contents.getURL(), client.origin))
    })
    partition.webRequest.onBeforeSendHeaders((details, callback) => {
      const headers = (() => {
        try {
          return workbench.connections.client(connection).authorize(details.url)
        } catch {
          // Signed out since the view opened: the hub answers 401 and the view shows it.
          return {}
        }
      })()

      callback({ requestHeaders: { ...details.requestHeaders, ...headers } })
    })

    const view = new WebContentsView({
      webPreferences: {
        session: partition,
        preload,
        nodeIntegration: false,
        contextIsolation: true,
        sandbox: true,
      },
    })

    const external = (target: string) => {
      const parsed = web(target)

      if (parsed && parsed.origin !== client.origin) void shell.openExternal(parsed.href)
    }

    view.webContents.setWindowOpenHandler((details) => {
      external(details.url)

      return { action: "deny" }
    })
    view.webContents.on("will-navigate", (event, target) => {
      if (web(target)?.origin === client.origin) return
      event.preventDefault()
      external(target)
    })
    const embed = ctx.embeds.create(view, window)

    const item: View = {
      connection,
      window: windowId,
      view,
      claims: new Set([claim]),
      close: () => {
        embed.dispose()

        if (!view.webContents.isDestroyed()) view.webContents.close()
        embedded.delete(embed.id)
      },
    }

    embedded.set(embed.id, item)

    try {
      await view.webContents.loadURL(url.href)

      if (ctx.signal.aborted || signal.aborted || window.isDestroyed()) {
        item.close()
        throw new HubError("WINDOW_UNAVAILABLE")
      }

      embed.show(true)

      return embed.id
    } catch {
      item.close()
      throw new HubError("WORKSPACE_VIEW_UNAVAILABLE")
    }
  }

  const workbench: ReturnType<typeof createWorkbench> = createWorkbench({
    store,
    cipher: {
      seal: (value) => {
        try {
          return encrypted() ? safeStorage.encryptString(value).toString("base64") : undefined
        } catch {
          return undefined
        }
      },
      open: (value) => {
        try {
          return encrypted() ? safeStorage.decryptString(Buffer.from(value, "base64")) : undefined
        } catch {
          return undefined
        }
      },
    },
    directory: process.env.MARKOV_HOME
      ? join(process.env.MARKOV_HOME, "personal")
      : join(app.getPath("userData"), "markovstudio", "personal"),
    command,
    endpoint: (id) => ctx.serverEndpoints.get(id),
    changed: () => notifications.changed(),
    signal: ctx.signal,
    showWorkspace: show,
  })

  // Requests from the embedded workspace. Only this plugin's own views may call, always within their location.
  const answer = async (event: IpcMainInvokeEvent, request: typeof DesktopRequest.Type) => {
    const item = Array.from(embedded.values()).find((entry) => entry.view.webContents.id === event.sender.id)

    if (!item) throw new HubError("MARKOVSTUDIO_EMBED_ONLY")
    const { window, connection } = item

    switch (request.method) {
      case "context":
        return workbench.desktop.context(window, connection)
      case "link":
        return workbench.desktop.link(window, connection, request.workspace)
      case "attach":
        await workbench.connections
          .client(connection)
          .request(`/workspaces/${request.item.workspace}`, WorkspaceState, { signal: ctx.signal })

        return workbench.desktop.attach(window, connection, request.item)
      case "runAgent":
        await workbench.desktop.runAgent(connection, request.agent, request.project)

        return null
      case "stopAgent":
        return workbench.desktop.stopAgent(connection, request.agent)
      case "openExternal": {
        const url = web(request.url)

        if (!url) throw new HubError("INVALID_URL")
        await shell.openExternal(url.href)

        return null
      }
    }
  }

  ipcMain.handle(DESKTOP, (event, request) => answer(event, Schema.decodeUnknownSync(DesktopRequest)(request)))

  // The main window asks to add projects or import configuration from another agent. Only its own
  // renderer may call, and only directories the scan found can be added.
  ipcMain.handle(IMPORT, (event, request: JsonValue) => {
    const call = Schema.decodeUnknownSync(ImportCall)(request)

    if (!ctx.windows.list().some((window) => window.webContents.id === event.sender.id))
      throw new HubError("MARKOVSTUDIO_WINDOW_ONLY")
    const home = process.env.MARKOV_HOME

    if (!home) throw new HubError("MARKOV_HOME_UNAVAILABLE")

    const scan = () => scanImports({ home: app.getPath("home"), markovHome: home })

    if (call.action === "home") return home

    if (call.action === "scan") return scan()

    return applyImport(Schema.decodeUnknownSync(ImportRequestSchema)(call.input), scan(), { markovHome: home })
  })

  const close = (id: string, claim: string, caller: number) => {
    const item = embedded.get(id)

    if (!item || item.window !== caller) return
    item.claims.delete(claim)

    if (!item.claims.size) item.close()
  }

  const provider = ctx.provide(Studio, {
    ...workbench.handlers,
    disconnect: async (input, caller) => {
      embedded.forEach((value) => {
        if (value.connection === input.connection) value.close()
      })

      return workbench.handlers.disconnect(input, caller)
    },
    forget: async (input, caller) => {
      embedded.forEach((value) => {
        if (value.connection === input.connection) value.close()
      })

      return workbench.handlers.forget(input, caller)
    },
    closeWorkspace: (input, caller) => close(input.id, input.claim, caller.window),
    closeResearch: (input, caller) => close(input.id, "legacy-research", caller.window),
  })

  notifications.changed = () => {
    if (ctx.signal.aborted) return
    provider.changed()
    embedded.forEach((item) => {
      if (!item.view.webContents.isDestroyed()) item.view.webContents.send(CHANGED)
    })
  }

  ctx.windows.on("close", (window) => {
    workbench.forgetWindow(window.id)
    embedded.forEach((value) => {
      if (value.window === window.id) value.close()
    })
  })
  ctx.onCleanup(() => {
    ipcMain.removeHandler(DESKTOP)
    ipcMain.removeHandler(IMPORT)
    embedded.forEach((value) => value.close())

    return workbench.close()
  })
}

export default setup
