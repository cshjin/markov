import { randomUUID } from "node:crypto"
import type { IpcImpl } from "@opencode/plugin/gui"
import type { ServerEndpoint } from "@opencode/plugin/gui/main"
import { Schema } from "effect"
import {
  Agent,
  Catalog,
  Project,
  ProjectState,
  Studio,
  Task,
  User,
  Workspace,
  WorkspaceState,
  type AttachmentInfo,
  type NativeContextInfo,
  type WorkbenchState,
} from "./contract.ts"
import { Connections, LOCAL_RUNTIME, type CredentialCipher, type StateStore } from "./connections.ts"
import { HubError } from "./http.ts"
import { NativeJobs } from "./jobs.ts"
import { PersonalService } from "./personal.ts"

type LocalServiceState = { status: WorkbenchState["local"] }

export function createWorkbench(options: {
  store: StateStore
  cipher: CredentialCipher
  command: readonly string[]
  directory: string
  endpoint(id: string): ServerEndpoint | undefined
  changed(): void
  signal: AbortSignal
  /** Shows the location's own web interface at `path` in a window; resolves the embed id. */
  showWorkspace(connection: string, path: string, window: number, signal: AbortSignal, claim: string): Promise<string>
}) {
  const contexts = new Map<number, NativeContextInfo>()
  const runtimeNames = new Map<string, string>()
  const attachments: AttachmentInfo[] = []
  const local: LocalServiceState = { status: "stopped" }
  const connections = new Connections(options.store, options.cipher, options.changed)

  const personal = new PersonalService(options.command, options.directory, (status) => {
    local.status = status

    if (status === "stopped" || status === "failed") connections.offlinePersonal()
    options.changed()
  })

  const jobs = new NativeJobs(
    options.store,
    options.cipher,
    connections,
    options.endpoint,
    options.changed,
    options.signal,
  )

  const selected = () => {
    const value = options.store.value.selected ?? "personal"

    return connections.list().some((item) => item.id === value) || value === "personal" ? value : "personal"
  }

  /** Personal research is the Local location; it starts on first use and is reused afterwards. */
  const ensureLocal = async () => {
    const ready = await personal.ensure()

    if (options.signal.aborted) throw new HubError("DESKTOP_CLOSED")
    const user = Schema.decodeUnknownSync(User)({ id: ready.user_id, name: "Local owner", handle: "local-owner" })

    return connections.setPersonal(ready.url, ready.token, user)
  }

  const location = async (connection: string) => {
    if (connection === "personal") return ensureLocal()
    const info = connections.list().find((item) => item.id === connection)

    if (!info) throw new HubError("CONNECTION_NOT_FOUND")

    return info
  }

  const bindingFor = (window: number, connection: string) => {
    const context = contexts.get(window)

    if (!context) return undefined

    return options.store.value.bindings.find(
      (item) =>
        item.nativeServer === context.server &&
        item.nativeSession === context.session &&
        item.connection === connection,
    )
  }

  const link = async (window: number, connection: string, workspace: string, signal?: AbortSignal) => {
    const context = contexts.get(window)

    if (!context) throw new HubError("NATIVE_SESSION_REQUIRED")
    const data = await connections.client(connection).request(`/workspaces/${workspace}`, WorkspaceState, { signal })

    options.store.set({
      ...options.store.value,
      bindings: [
        ...options.store.value.bindings.filter(
          (item) => item.nativeServer !== context.server || item.nativeSession !== context.session,
        ),
        {
          nativeServer: context.server,
          nativeSession: context.session,
          connection,
          workspace,
          project: data.workspace.project_id,
        },
      ].slice(-200),
    })
    options.changed()
  }

  /** What the embedded workspace may ask of this desktop. Every call is scoped by the embed's connection. */
  const desktop = {
    context: (window: number, connection: string) => {
      const info = connections.list().find((item) => item.id === connection)
      const session = contexts.get(window)
      const binding = bindingFor(window, connection)

      const runtime = info?.runtime ?? LOCAL_RUNTIME

      return {
        location: info ? { id: info.id, kind: info.kind, name: info.name } : undefined,
        runtime,
        runtimeName: runtime === LOCAL_RUNTIME ? null : (runtimeNames.get(runtime) ?? runtime),
        session: session ? { title: session.title, workspace: binding?.workspace ?? null } : null,
        jobs: jobs
          .list()
          .filter((job) => job.connection === connection)
          .map(({ id, agent, status, task, error }) => ({ id, agent, status, task, error })),
      }
    },
    link: (window: number, connection: string, workspace: string) => link(window, connection, workspace),
    attach: (window: number, connection: string, item: Omit<AttachmentInfo, "id" | "window" | "connection">) => {
      if (!contexts.get(window)) throw new HubError("NATIVE_SESSION_REQUIRED")
      // A newer request from the same window replaces an unsettled one.
      const stale = attachments.findIndex((entry) => entry.window === window)

      if (stale >= 0) attachments.splice(stale, 1)
      attachments.push({ ...item, id: randomUUID(), window, connection })
      options.changed()
    },
    runAgent: async (connection: string, agent: string, project: string) => {
      const info = await location(connection)

      return jobs.start({ connection, project, agent, runtime: info.runtime })
    },
    stopAgent: (connection: string, agent: string) => {
      jobs
        .list()
        .filter((job) => job.connection === connection && job.agent === agent)
        .forEach((job) => jobs.stop(job.id))
    },
  }

  const handlers: IpcImpl<typeof Studio.spec> = {
    state: (window) => ({
      connections: connections.list(),
      selected: selected(),
      local: local.status,
      jobs: jobs.list(),
      outbox: options.store.value.outbox,
      attachments: attachments.filter((item) => item.window === window),
      bindings: options.store.value.bindings,
    }),
    operation: () => randomUUID(),
    personal: async () => {
      const connection = await ensureLocal()
      options.store.set({ ...options.store.value, selected: "personal" })
      options.changed()

      return connection
    },
    connect: (input, caller) => connections.connect(input.name, input.url, caller.signal, input.connection),
    connectPoll: async (input, caller) => {
      const result = await connections.poll(input.id, caller.signal)

      if (result.connection) options.store.set({ ...options.store.value, selected: result.connection.id })
      options.changed()

      return result
    },
    disconnect: async (input) => {
      jobs.stopConnection(input.connection)
      await connections.disconnect(input.connection)
      options.changed()
    },
    select: (input) => {
      if (input.connection !== "personal" && !connections.list().some((item) => item.id === input.connection))
        throw new HubError("CONNECTION_NOT_FOUND")
      options.store.set({ ...options.store.value, selected: input.connection })
      options.changed()
    },
    setRuntime: (input) => {
      if (
        jobs.list().some((job) => job.connection === input.connection && !["stopped", "blocked"].includes(job.status))
      )
        throw new HubError("STOP_AGENT_WORK_BEFORE_CHANGING_RUNTIME")
      connections.setRuntime(input.connection, input.runtime)
    },
    forget: async (input) => {
      jobs.stopConnection(input.connection)
      await connections.forget(input.connection)
      options.changed()
    },
    context: (input, caller) => {
      if (input.session) contexts.set(caller.window, input.session)
      else contexts.delete(caller.window)
      input.runtimes.forEach((item) => runtimeNames.set(item.id, item.name))
      options.changed()
    },
    showWorkspace: async (input, caller) => {
      await location(input.connection)

      if (!input.path.startsWith("/") || input.path.startsWith("//")) throw new HubError("INVALID_WORKSPACE_PATH")

      return options.showWorkspace(input.connection, input.path, caller.window, caller.signal, input.claim)
    },
    closeWorkspace: () => {
      throw new HubError("WORKSPACE_VIEW_UNAVAILABLE")
    },
    settleAttachment: (input, caller) => {
      const index = attachments.findIndex((item) => item.id === input.id && item.window === caller.window)

      if (index >= 0) attachments.splice(index, 1)
      options.changed()
    },
    projects: async (input, caller) => {
      await connections.verify(input.connection, caller.signal)

      return connections.client(input.connection).request("/projects", Schema.Array(Project), { signal: caller.signal })
    },
    project: (input, caller) =>
      connections
        .client(input.connection)
        .request(`/projects/${input.project}`, ProjectState, { signal: caller.signal }),
    workspace: (input, caller) =>
      connections
        .client(input.connection)
        .request(`/workspaces/${input.workspace}`, WorkspaceState, { signal: caller.signal }),
    createWorkspace: (input, caller) =>
      connections.client(input.connection).request(`/projects/${input.project}/workspaces`, Workspace, {
        method: "POST",
        data: { title: input.title, goal: input.goal },
        signal: caller.signal,
      }),
    bind: async (input, caller) => {
      contexts.set(caller.window, {
        server: input.nativeServer,
        session: input.nativeSession,
        title: contexts.get(caller.window)?.title ?? "",
      })

      return link(caller.window, input.connection, input.workspace, caller.signal)
    },
    binding: (input) =>
      options.store.value.bindings.find(
        (item) => item.nativeServer === input.nativeServer && item.nativeSession === input.nativeSession,
      ) ?? null,
    message: (input, caller) =>
      connections.client(input.connection).request(`/workspaces/${input.workspace}/messages`, Schema.JsonObject, {
        method: "POST",
        data: { body: input.body, checkpoint_id: input.checkpoint },
        operation: input.operation,
        signal: caller.signal,
      }),
    request: (input, caller) =>
      connections
        .client(input.connection)
        .request(
          `/workspaces/${input.workspace}/requests`,
          Schema.Struct({ task: Schema.NullOr(Task), request: Schema.JsonObject }),
          {
            method: "POST",
            data: {
              title: input.title,
              body: input.body,
              checkpoint_id: input.checkpoint,
              target_kind: "agent",
              target_id: input.target,
              kind: "analysis",
            },
            operation: input.operation,
            signal: caller.signal,
          },
        ),
    preview: (input, caller) =>
      connections.client(input.connection).request(
        `/workspaces/${input.workspace}/checkpoint-drafts`,
        Schema.Struct({
          draft: Schema.JsonObject,
          manifest: Schema.JsonObject,
          warnings: Schema.Array(Schema.String),
        }),
        {
          method: "POST",
          data: {
            title: input.title,
            summary: input.summary,
            base_checkpoint_id: input.checkpoint,
            files: input.excerpt ? [{ path: "selected-excerpt.md", content: input.excerpt, kind: "document" }] : [],
            coverage: input.excerpt ? "selected_files" : "document_only",
          },
          signal: caller.signal,
        },
      ),
    publish: (input, caller) =>
      connections.client(input.connection).request(`/checkpoint-drafts/${input.draft}/publish`, Schema.JsonObject, {
        method: "POST",
        data: { manifest_sha256: input.hash, acknowledge_warnings: input.acknowledge },
        signal: caller.signal,
      }),
    decision: (input, caller) =>
      connections.client(input.connection).request(`/workspaces/${input.workspace}/decisions`, Schema.JsonObject, {
        method: "POST",
        data: { title: input.title, rationale: input.rationale, checkpoint_id: input.checkpoint },
        signal: caller.signal,
      }),
    approve: (input, caller) =>
      connections.client(input.connection).request(`/approvals/${input.approval}/resolve`, Task, {
        method: "POST",
        data: { manifest_sha256: input.hash, approved: input.approved },
        signal: caller.signal,
      }),
    inbox: (input, caller) =>
      connections
        .client(input.connection)
        .request("/inbox", Schema.Array(Schema.JsonObject), { signal: caller.signal }),
    createAgent: (input, caller) =>
      connections.client(input.connection).request("/agents", Agent, {
        method: "POST",
        data: {
          project_id: input.project,
          name: input.name,
          handle: input.handle,
          execution_mode: "opencode",
          policy: "auto",
        },
        signal: caller.signal,
      }),
    task: (input, caller) =>
      connections.client(input.connection).request(`/tasks/${input.task}`, Task, { signal: caller.signal }),
    catalog: (input, caller) =>
      connections
        .client(input.connection)
        .request(`/projects/${input.project}/capabilities`, Catalog, { signal: caller.signal }),
    addCapability: (input, caller) =>
      connections.client(input.connection).request(`/projects/${input.project}/capabilities`, Schema.JsonObject, {
        method: "POST",
        data: {
          key: input.key,
          title: input.title,
          category: input.category,
          provider: input.provider,
          description: input.description,
          launch_url: input.url,
        },
        signal: caller.signal,
      }),
    cancelTask: (input, caller) =>
      connections.client(input.connection).request(`/tasks/${input.task}/cancel`, Task, {
        method: "POST",
        data: {},
        signal: caller.signal,
      }),
    research: (input, caller) =>
      connections
        .client(input.connection)
        .request(`/workspaces/${input.workspace}/research/publications`, Schema.Array(Schema.JsonObject), {
          signal: caller.signal,
        }),
    runAgent: (input) => jobs.start(input),
    stopAgent: (input) => jobs.stop(input.id),
    retryResults: (input) => jobs.retry(input.connection),
    archiveResult: async (input, caller) => {
      const saved = options.store.value.outbox.find(
        (item) => item.connection === input.connection && item.id === input.id,
      )

      if (!saved) throw new HubError("RESULT_NOT_FOUND")

      const task = await connections
        .client(input.connection)
        .request(`/tasks/${saved.task}`, Task, { signal: caller.signal })

      if (!["succeeded", "failed", "cancelled"].includes(task.status))
        throw new HubError("RESULT_RECONCILIATION_REQUIRED")

      options.store.set({
        ...options.store.value,
        outbox: options.store.value.outbox.map((item) => (item.id === saved.id ? { ...item, archived: true } : item)),
      })
      options.changed()
    },
    openResearch: (input, caller) =>
      options.showWorkspace(
        input.connection,
        `/explorations/${input.workspace}?tab=research`,
        caller.window,
        caller.signal,
        "legacy-research",
      ),
    closeResearch: () => {
      throw new HubError("RESEARCH_VIEW_UNAVAILABLE")
    },
  }

  return {
    handlers,
    connections,
    desktop,
    close: () => personal.close(),
    forgetWindow: (window: number) => {
      contexts.delete(window)

      for (let index = attachments.length - 1; index >= 0; index--)
        if (attachments[index].window === window) attachments.splice(index, 1)
    },
  }
}
