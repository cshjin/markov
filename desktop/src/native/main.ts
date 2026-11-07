import { existsSync } from "node:fs"
import { join } from "node:path"
import { randomUUID } from "node:crypto"
import { app, safeStorage, session, WebContentsView } from "electron"
import { Schema } from "effect"
import type { Plugin } from "@opencode/plugin/gui/main"
import { PersistentState, Studio, WorkspaceState } from "./contract.ts"
import { HubError } from "./http.ts"
import { createWorkbench } from "./workbench.ts"

const setup: Plugin.MainSetup = (ctx) => {
  const store = ctx.storage.store("research", {
    schema: PersistentState,
    initial: { connections: [], bindings: [], runners: [], outbox: [] },
  })

  const binary = join(process.resourcesPath, "markov", process.platform === "win32" ? "markov-core.exe" : "markov-core")
  const configured = process.env.MARKOV_DESKTOP_BACKEND_COMMAND

  const command = configured
    ? Schema.decodeUnknownSync(Schema.Array(Schema.String))(JSON.parse(configured))
    : existsSync(binary)
      ? [binary]
      : ["markov"]

  const notifications = { changed: () => {} }
  const embedded = new Map<string, { connection: string; window: number; view: WebContentsView; close(): void }>()

  const encrypted = () =>
    safeStorage.isEncryptionAvailable() &&
    (process.platform !== "linux" || safeStorage.getSelectedStorageBackend() !== "basic_text")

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
    directory: join(app.getPath("userData"), "markovstudio", "personal"),
    command,
    endpoint: (id) => ctx.serverEndpoints.get(id),
    changed: () => notifications.changed(),
    signal: ctx.signal,
    openResearch: async (connection, workspace, windowId, signal) => {
      const window = ctx.windows.get(windowId)

      if (!window || ctx.signal.aborted) throw new HubError("WINDOW_UNAVAILABLE")
      const client = workbench.connections.client(connection)
      await client.request(`/workspaces/${workspace}`, WorkspaceState, {
        signal: AbortSignal.any([ctx.signal, signal]),
      })

      if (ctx.signal.aborted || signal.aborted || window.isDestroyed()) throw new HubError("WINDOW_UNAVAILABLE")
      embedded.forEach((value) => {
        if (value.window === windowId) value.close()
      })
      const partition = session.fromPartition(`markovstudio-${randomUUID()}`, { cache: false })
      partition.setPermissionRequestHandler((_contents, _permission, callback) => callback(false))
      partition.webRequest.onBeforeSendHeaders((details, callback) =>
        callback({
          requestHeaders: { ...details.requestHeaders, ...client.authorize(details.url) },
        }),
      )

      const view = new WebContentsView({
        webPreferences: {
          session: partition,
          nodeIntegration: false,
          contextIsolation: true,
          sandbox: true,
        },
      })

      view.webContents.setWindowOpenHandler(() => ({ action: "deny" }))
      view.webContents.on("will-navigate", (event, url) => {
        if (new URL(url).origin !== client.origin) event.preventDefault()
      })
      const embed = ctx.embeds.create(view, window)

      const close = () => {
        embed.dispose()

        if (!view.webContents.isDestroyed()) view.webContents.close()
        embedded.delete(embed.id)
      }

      embedded.set(embed.id, { connection, window: windowId, view, close })

      try {
        await view.webContents.loadURL(`${client.origin}/explorations/${workspace}?tab=research`)

        if (ctx.signal.aborted || signal.aborted || window.isDestroyed()) {
          close()
          throw new HubError("WINDOW_UNAVAILABLE")
        }

        embed.show(true)

        return embed.id
      } catch {
        close()
        throw new HubError("RESEARCH_VIEW_UNAVAILABLE")
      }
    },
  })

  const provider = ctx.provide(Studio, {
    ...workbench.handlers,
    disconnect: async (input, caller) => {
      embedded.forEach((value) => {
        if (value.connection === input.connection) value.close()
      })

      return workbench.handlers.disconnect(input, caller)
    },
    closeResearch: (input, caller) => {
      const item = embedded.get(input.id)

      if (item?.window === caller.window) item.close()
    },
  })

  notifications.changed = () => {
    if (!ctx.signal.aborted) provider.changed()
  }

  ctx.windows.on("close", (window) =>
    embedded.forEach((value) => {
      if (value.window === window.id) value.close()
    }),
  )
  ctx.onCleanup(() => {
    embedded.forEach((value) => value.close())

    return workbench.close()
  })
}

export default setup
