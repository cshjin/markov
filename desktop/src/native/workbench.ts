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
  type WorkbenchState,
} from "./contract.ts"
import { Connections, type CredentialCipher, type StateStore } from "./connections.ts"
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
  openResearch(connection: string, workspace: string, window: number, signal: AbortSignal): Promise<string>
}) {
  const selected = new Map<number, string>()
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

  const handlers: IpcImpl<typeof Studio.spec> = {
    state: (window) => ({
      connections: connections.list(),
      selected: selected.get(window),
      local: local.status,
      jobs: jobs.list(),
      outbox: options.store.value.outbox,
    }),
    operation: () => randomUUID(),
    personal: async (_, caller) => {
      const ready = await personal.ensure()

      if (options.signal.aborted) throw new HubError("DESKTOP_CLOSED")

      const user = Schema.decodeUnknownSync(User)({
        id: ready.user_id,
        name: "Personal owner",
        handle: "local-owner",
      })

      const connection = connections.setPersonal(ready.url, ready.token, user)
      selected.set(caller.window, "personal")
      options.changed()

      return connection
    },
    connect: (input, caller) => connections.connect(input.name, input.url, caller.signal, input.connection),
    connectPoll: async (input, caller) => {
      const result = await connections.poll(input.id, caller.signal)

      if (result.connection) selected.set(caller.window, result.connection.id)
      options.changed()

      return result
    },
    disconnect: async (input) => {
      jobs.stopConnection(input.connection)
      await connections.disconnect(input.connection)
      selected.forEach((value, window) => {
        if (value === input.connection) selected.delete(window)
      })
      options.changed()
    },
    select: (input, caller) => {
      if (!connections.list().some((item) => item.id === input.connection)) throw new HubError("CONNECTION_NOT_FOUND")
      selected.set(caller.window, input.connection)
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
      const workspace = await connections
        .client(input.connection)
        .request(`/workspaces/${input.workspace}`, WorkspaceState, { signal: caller.signal })

      options.store.set({
        ...options.store.value,
        bindings: [
          ...options.store.value.bindings.filter(
            (item) => item.nativeServer !== input.nativeServer || item.nativeSession !== input.nativeSession,
          ),
          { ...input, project: workspace.workspace.project_id },
        ].slice(-200),
      })
      options.changed()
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
      options.openResearch(input.connection, input.workspace, caller.window, caller.signal),
    closeResearch: () => {
      throw new HubError("RESEARCH_VIEW_UNAVAILABLE")
    },
  }

  return { handlers, connections, close: () => personal.close() }
}
