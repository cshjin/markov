import { For, Show, createMemo, onCleanup, type JSX } from "solid-js"
import { createStore } from "solid-js/store"
import { createKeyed, createLatest, type MountedSession, type Plugin, type SessionScreen } from "@opencode/plugin/gui"
import { Match, Schema } from "effect"
import { Studio, type TaskInfo, type WorkspaceData } from "./contract.ts"
import type definition from "./index.ts"

type Context = Parameters<Plugin.Setup<typeof definition>>[0]

type Props = { ctx: Context; native?: MountedSession; screen?: SessionScreen }

type Scope = { connection: string; workspace: string }

type Device = { id: string; userCode: string; verificationUrl: string; expiresAt: number }

type Mode = "connect" | "space" | "agent" | "message" | "request" | "publish" | "decision" | "capability"

type Preview = {
  draft: Schema.JsonObject
  manifest: Schema.JsonObject
  warnings: readonly string[]
}

type PageState = {
  project: string
  workspace: string
  selectionConnection: string
  revision: number
  view: string
  dialog: Mode | ""
  error: string
  busy: string
  device?: Device
  embed: string
  task?: TaskInfo
  taskConnection?: string
  runtime: string
}

type EditorState = {
  title: string
  body: string
  excerpt: string
  url: string
  handle: string
  target: string
  category: "application" | "knowledge" | "notebook"
  provider: string
  key: string
  operation: string
  preview?: Preview
  acknowledge: boolean
  saving: boolean
  pending: boolean
}

export default function Page(props: Props) {
  const ctx = props.ctx
  const bridge = ctx.main(Studio)
  const lifetime = new AbortController()
  const signal = AbortSignal.any([ctx.signal, lifetime.signal])
  onCleanup(() => lifetime.abort())

  const [state, set] = createStore<PageState>({
    project: "",
    workspace: "",
    selectionConnection: "",
    revision: 0,
    view: "discussion",
    dialog: "",
    error: "",
    busy: "",
    embed: "",
    runtime: "",
  })

  const snapshot = () => bridge.state()

  const binding = createLatest(
    () => props.native?.key,
    async (key, signal) => {
      const native = props.native

      if (!native || native.key !== key) return { key, binding: null }

      return {
        key,
        binding: await bridge.binding({ nativeServer: native.server.id, nativeSession: native.id }, { signal }),
      }
    },
  )

  const bound = () => (binding.latest?.key === props.native?.key ? binding.latest?.binding : undefined)
  const connection = () => state.selectionConnection || bound()?.connection || snapshot()?.selected || ""
  const current = () => snapshot()?.connections.find((item) => item.id === connection())

  const nativeServers = () =>
    ctx.servers.list().flatMap((id) => {
      const server = ctx.servers.get(id)

      return server ? [server] : []
    })

  const runtime = () =>
    state.runtime || props.native?.server.id || nativeServers().find((server) => server.builtin)?.id || "sidecar"

  const projects = createLatest(
    () => (connection() ? `${connection()}|${state.revision}` : undefined),
    async (key, signal) => ({
      key,
      items: await bridge.projects({ connection: key.split("|")[0] }, { signal }),
    }),
  )

  const projectItems = () => (projects.latest?.key.startsWith(connection() + "|") ? projects.latest.items : [])

  const projectID = () =>
    state.selectionConnection === connection() && projectItems().some((p) => p.id === state.project)
      ? state.project
      : (projectItems().find((item) => item.id === bound()?.project)?.id ?? projectItems()[0]?.id)

  const project = createLatest(
    () => (projectID() ? `${connection()}|${projectID()}|${state.revision}` : undefined),
    async (key, signal) => ({
      key,
      data: await bridge.project({ connection: key.split("|")[0], project: key.split("|")[1] }, { signal }),
    }),
  )

  const projectData = () =>
    project.latest?.key.startsWith(`${connection()}|${projectID()}|`) ? project.latest.data : undefined

  const workspaceID = () =>
    state.selectionConnection === connection() && projectData()?.workspaces.some((w) => w.id === state.workspace)
      ? state.workspace
      : (projectData()?.workspaces.find((item) => item.id === bound()?.workspace)?.id ??
        projectData()?.workspaces.toSorted((a, b) => a.created_at - b.created_at)[0]?.id)

  const space = createLatest(
    () => (workspaceID() ? `${connection()}|${workspaceID()}|${state.revision}` : undefined),
    async (key, signal) => ({
      key,
      data: await bridge.workspace({ connection: key.split("|")[0], workspace: key.split("|")[1] }, { signal }),
    }),
  )

  const workspace = () =>
    space.latest?.key.startsWith(`${connection()}|${workspaceID()}|`) ? space.latest.data : undefined

  const taskSnapshot = () =>
    state.taskConnection === connection() && state.task?.workspace_id === workspaceID() ? state.task : undefined

  const details = createLatest(
    () => (taskSnapshot() ? `${connection()}|${taskSnapshot()!.id}|${state.revision}` : undefined),
    async (key, signal) => ({
      key,
      data: await bridge.task({ connection: key.split("|")[0], task: key.split("|")[1] }, { signal }),
    }),
  )

  const selectedTask = () =>
    details.latest?.key.startsWith(`${connection()}|${taskSnapshot()?.id}|`) ? details.latest.data : taskSnapshot()

  const selectTask = (task: TaskInfo) => set({ task, taskConnection: connection() })

  const catalog = createLatest(
    () =>
      state.view === "capabilities" && projectID() ? `${connection()}|${projectID()}|${state.revision}` : undefined,
    async (key, signal) => ({
      key,
      data: await bridge.catalog({ connection: key.split("|")[0], project: key.split("|")[1] }, { signal }),
    }),
  )

  const catalogItems = () =>
    catalog.latest?.key.startsWith(`${connection()}|${projectID()}|`) ? catalog.latest.data.capabilities : []

  const inbox = createLatest(
    () => (state.view === "inbox" && connection() ? `${connection()}|${state.revision}` : undefined),
    async (key, signal) => ({
      key,
      items: await bridge.inbox({ connection: key.split("|")[0] }, { signal }),
    }),
  )

  const inboxItems = () => (inbox.latest?.key.startsWith(connection() + "|") ? inbox.latest.items : [])

  const research = createLatest(
    () =>
      state.view === "evidence" && workspaceID() ? `${connection()}|${workspaceID()}|${state.revision}` : undefined,
    async (key, signal) => ({
      key,
      items: await bridge.research({ connection: key.split("|")[0], workspace: key.split("|")[1] }, { signal }),
    }),
  )

  const publications = () =>
    research.latest?.key.startsWith(`${connection()}|${workspaceID()}|`) ? research.latest.items : []

  const owner = () => current()?.user?.id === projectData()?.project.owner_id
  const scope = (): Scope => ({ connection: connection(), workspace: workspaceID() ?? "" })
  const refresh = () => set("revision", (value) => value + 1)

  const timer = setInterval(() => {
    // Let a slow read finish or reach its deadline instead of aborting it every poll.
    if (
      connection() &&
      !state.dialog &&
      !state.embed &&
      ![projects, project, space, catalog, inbox, research, details].some((resource) => resource.loading)
    )
      refresh()
  }, 5000)

  onCleanup(() => clearInterval(timer))
  // The main-process web view belongs to this selected embed, including a scope change.
  createKeyed(
    () => state.embed || undefined,
    (id) => {
      onCleanup(() => void bridge.closeResearch({ id }).catch(() => undefined))
    },
  )
  const actionSequence = { value: 0 }

  const action = async <T,>(name: string, execute: () => Promise<T>, done?: (result: T) => void) => {
    const active = `${connection()}|${workspaceID()}`
    const sequence = ++actionSequence.value
    set({ busy: name, error: "" })

    try {
      const result = await execute()

      if (
        !signal.aborted &&
        sequence === actionSequence.value &&
        (name === "personal" || name === "connectPoll" || active === `${connection()}|${workspaceID()}`)
      ) {
        done?.(result)
        refresh()
      }
    } catch (error) {
      if (!signal.aborted && sequence === actionSequence.value && active === `${connection()}|${workspaceID()}`)
        set("error", error instanceof Error ? error.message : "REQUEST_FAILED")
    } finally {
      if (!signal.aborted && sequence === actionSequence.value) set("busy", "")
    }
  }

  const resourceError = createMemo(
    () =>
      projects.error || project.error || space.error || catalog.error || inbox.error || research.error || details.error,
  )

  const resourceMessage = () => {
    const error = resourceError()

    return error instanceof Error ? error.message : "HUB_UNAVAILABLE"
  }

  const attach = async (label: string, value: Schema.Json) => {
    const key = props.native?.key
    const source = { hub: current()?.url, workspace: workspaceID(), publication: value }
    const selected = connection()
    const id = await bridge.operation({ signal })

    if (!key || key !== props.native?.key || selected !== connection() || source.workspace !== workspaceID())
      throw new Error("NATIVE_SCOPE_CHANGED")
    const screen = props.screen ?? ctx.screen.current()

    if (!screen) throw new Error("NATIVE_SCOPE_CHANGED")
    screen.composer.attach({
      type: "note",
      origin: ctx.id,
      commentID: id,
      label,
      icon: "file-tree",
      subject: JSON.stringify(source),
      comment: ctx.t("attachComment"),
    })
  }

  return (
    <section class="markov-workbench" classList={{ "markov-embedded": !!state.embed }} data-scrollable>
      <header class="markov-heading">
        <div>
          <h2>{ctx.t("title")}</h2>
          <p>{ctx.t("description")}</p>
        </div>
        <ctx.ui.Button size="small" onClick={refresh}>
          {ctx.t("refresh")}
        </ctx.ui.Button>
      </header>
      <Show when={ctx.desktop} fallback={<p role="status">{ctx.t("unavailable")}</p>}>
        <div class="markov-actions">
          <ctx.ui.Button
            busy={snapshot()?.local === "starting"}
            variant="contrast"
            onClick={() =>
              void action(
                "personal",
                () => bridge.personal({ signal }),
                () => set({ project: "", workspace: "", selectionConnection: "personal", embed: "" }),
              )
            }
          >
            {ctx.t("personal")}
          </ctx.ui.Button>
          <ctx.ui.Button onClick={() => set({ dialog: "connect", error: "", device: undefined })}>
            {ctx.t("connect")}
          </ctx.ui.Button>
        </div>
        <Show when={snapshot()?.connections.length} fallback={<p>{ctx.t("localMissing")}</p>}>
          <label class="markov-field">
            <span>{ctx.t("connection")}</span>
            <select
              value={connection()}
              onChange={(event) => {
                const id = event.currentTarget.value
                set({
                  project: "",
                  workspace: "",
                  selectionConnection: id,
                  embed: "",
                  task: undefined,
                })
                void action("select", () => bridge.select({ connection: id }, { signal }))
              }}
            >
              <option value="" disabled>
                {ctx.t("connection")}
              </option>
              <For each={snapshot()?.connections}>
                {(item) => (
                  <option value={item.id}>
                    {item.name} · {item.status}
                  </option>
                )}
              </For>
            </select>
          </label>
        </Show>
        <Show when={current()?.kind === "personal"}>
          <p class="markov-note">{ctx.t("localReady")}</p>
        </Show>
        <Show when={current()?.kind === "team"}>
          <div class="markov-actions">
            <Show when={current()?.status === "auth_required"}>
              <ctx.ui.Button
                onClick={() =>
                  void action(
                    "connect",
                    () =>
                      bridge.connect(
                        {
                          connection: connection(),
                          name: current()!.name,
                          url: current()!.url,
                        },
                        { signal },
                      ),
                    (device) => set({ device, dialog: "connect" }),
                  )
                }
              >
                {ctx.t("signIn")}
              </ctx.ui.Button>
            </Show>
            <ctx.ui.Button
              size="small"
              onClick={() =>
                void action(
                  "disconnect",
                  () => bridge.disconnect({ connection: connection() }, { signal }),
                  () => set({ project: "", workspace: "", embed: "" }),
                )
              }
            >
              {ctx.t("disconnect")}
            </ctx.ui.Button>
            <Show when={!current()?.persistentAuth}>
              <small>{ctx.t("memoryAuth")}</small>
            </Show>
          </div>
        </Show>
        <Show when={state.error || resourceError()}>
          <p role="alert" class="markov-error">
            {ctx.t("failed", {
              code: state.error || resourceMessage(),
            })}
          </p>
        </Show>
        <Show when={projects.loading && !projectItems().length}>
          <ctx.ui.Loader />
        </Show>
        <Show when={projectItems().length}>
          <div class="markov-grid">
            <label class="markov-field">
              <span>{ctx.t("project")}</span>
              <select
                value={projectID()}
                onChange={(event) =>
                  set({
                    project: event.currentTarget.value,
                    workspace: "",
                    selectionConnection: connection(),
                    embed: "",
                  })
                }
              >
                <For each={projectItems()}>{(item) => <option value={item.id}>{item.name}</option>}</For>
              </select>
            </label>
            <label class="markov-field">
              <span>{ctx.t("workspace")}</span>
              <select
                value={workspaceID() ?? ""}
                onChange={(event) =>
                  set({
                    workspace: event.currentTarget.value,
                    selectionConnection: connection(),
                    embed: "",
                    task: undefined,
                  })
                }
              >
                <option value="" disabled>
                  {ctx.t("workspace")}
                </option>
                <For each={projectData()?.workspaces}>{(item) => <option value={item.id}>{item.title}</option>}</For>
              </select>
            </label>
          </div>
          <div class="markov-actions">
            <ctx.ui.Button size="small" onClick={() => set("dialog", "space")}>
              {ctx.t("newSpace")}
            </ctx.ui.Button>
            <Show when={props.native && workspaceID()}>
              <ctx.ui.Button
                size="small"
                onClick={() =>
                  void action("bind", () =>
                    bridge.bind(
                      { nativeServer: props.native!.server.id, nativeSession: props.native!.id, ...scope() },
                      { signal },
                    ),
                  )
                }
              >
                {ctx.t("bind")}
              </ctx.ui.Button>
            </Show>
          </div>
        </Show>
        <Show when={snapshot()?.outbox.some((item) => item.connection === connection())}>
          <section class="markov-card">
            <h3>{ctx.t("outbox")}</h3>
            <p>{ctx.t("outboxNote")}</p>
            <For each={snapshot()?.outbox.filter((item) => item.connection === connection())}>
              {(item) => (
                <details>
                  <summary>
                    {item.task} · {item.archived ? ctx.t("archived") : (item.error ?? "pending")}
                  </summary>
                  <ctx.ui.Markdown text={item.payload.result.summary} />
                  <pre>{JSON.stringify(item.payload, null, 2)}</pre>
                  <Show when={!item.archived}>
                    <ctx.ui.Button
                      onClick={() =>
                        void action("archiveResult", () =>
                          bridge.archiveResult({ connection: connection(), id: item.id }, { signal }),
                        )
                      }
                    >
                      {ctx.t("archiveResult")}
                    </ctx.ui.Button>
                  </Show>
                </details>
              )}
            </For>
            <ctx.ui.Button
              onClick={() =>
                void action("retryResults", () => bridge.retryResults({ connection: connection() }, { signal }))
              }
            >
              {ctx.t("retryResults")}
            </ctx.ui.Button>
          </section>
        </Show>
        <Show when={workspace()}>
          {(data) => (
            <>
              <div class="markov-workspace">
                <h3>{data().workspace.title}</h3>
                <p>{data().workspace.goal}</p>
                <label class="markov-field">
                  <span>{ctx.t("runtime")}</span>
                  <select value={runtime()} onChange={(event) => set("runtime", event.currentTarget.value)}>
                    <For each={nativeServers()}>{(server) => <option value={server.id}>{server.name}</option>}</For>
                  </select>
                </label>
              </div>
              <nav class="markov-tabs" aria-label={ctx.t("title")}>
                <For each={["discussion", "queue", "members", "evidence", "capabilities", "inbox"]}>
                  {(view) => (
                    <button
                      type="button"
                      aria-pressed={state.view === view}
                      classList={{ active: state.view === view }}
                      onClick={() => set({ view, embed: "", task: undefined })}
                    >
                      {ctx.t(view)}
                    </button>
                  )}
                </For>
              </nav>
              <Show
                when={state.embed}
                fallback={
                  <>
                    <Show when={state.view === "discussion"}>
                      <div class="markov-actions">
                        <ctx.ui.Button size="small" onClick={() => set("dialog", "message")}>
                          {ctx.t("send")}
                        </ctx.ui.Button>
                        <ctx.ui.Button
                          size="small"
                          disabled={!data().workspace.current_checkpoint_id}
                          onClick={() => set("dialog", "request")}
                        >
                          {ctx.t("ask")}
                        </ctx.ui.Button>
                        <ctx.ui.Button size="small" onClick={() => set({ dialog: "publish" })}>
                          {ctx.t("publish")}
                        </ctx.ui.Button>
                        <ctx.ui.Button
                          size="small"
                          disabled={!data().workspace.current_checkpoint_id}
                          onClick={() => set("dialog", "decision")}
                        >
                          {ctx.t("decision")}
                        </ctx.ui.Button>
                      </div>
                      <Show when={!data().workspace.current_checkpoint_id}>
                        <p class="markov-note">{ctx.t("noCheckpoint")}</p>
                      </Show>
                      <For each={data().messages.slice(-40)}>
                        {(message) => (
                          <article class="markov-card">
                            <strong>
                              {data().principals.find((p) => p.id === text(message, "actor_id"))?.name ??
                                text(message, "actor_kind")}
                            </strong>
                            <ctx.ui.Markdown text={text(message, "body")} />
                          </article>
                        )}
                      </For>
                      <Show when={!data().messages.length}>
                        <p>{ctx.t("noItems")}</p>
                      </Show>
                    </Show>
                    <Show when={state.view === "members"}>
                      <div class="markov-actions">
                        <ctx.ui.Button onClick={() => set("dialog", "agent")}>{ctx.t("newAgent")}</ctx.ui.Button>
                      </div>
                      <p class="markov-note">{ctx.t("nativeLimits")}</p>
                      <For each={data().principals}>
                        {(person) => (
                          <article class="markov-card">
                            <strong>{person.name}</strong>
                            <span>
                              @{person.handle} · {person.kind}
                            </span>
                            <Show
                              when={
                                person.kind === "agent" &&
                                person.owner_id === current()?.user?.id &&
                                projectData()?.agents.find((a) => a.id === person.id)?.execution_mode === "opencode"
                              }
                            >
                              <ctx.ui.Button
                                size="small"
                                onClick={() =>
                                  void action("runAgent", () =>
                                    bridge.runAgent(
                                      {
                                        connection: connection(),
                                        project: projectID()!,
                                        agent: person.id,
                                        runtime: runtime(),
                                      },
                                      { signal },
                                    ),
                                  )
                                }
                              >
                                {ctx.t("startAgent")}
                              </ctx.ui.Button>
                            </Show>
                          </article>
                        )}
                      </For>
                      <For each={snapshot()?.jobs.filter((job) => job.connection === connection())}>
                        {(job) => (
                          <article class="markov-card">
                            <strong>{projectData()?.agents.find((a) => a.id === job.agent)?.name ?? job.agent}</strong>
                            <span>{job.status}</span>
                            <small>
                              {ctx.t("runtime")}: {ctx.servers.get(job.runtime)?.name ?? job.runtime}
                            </small>
                            <Show when={job.error}>
                              <p role="alert">{job.error}</p>
                            </Show>
                            <Show when={!["blocked", "stopped"].includes(job.status)}>
                              <ctx.ui.Button
                                size="small"
                                onClick={() =>
                                  void action("stopAgent", () => bridge.stopAgent({ id: job.id }, { signal }))
                                }
                              >
                                {ctx.t("stopAgent")}
                              </ctx.ui.Button>
                            </Show>
                          </article>
                        )}
                      </For>
                    </Show>
                    <Show when={state.view === "queue"}>
                      <For each={data().tasks}>
                        {(task) => (
                          <article class="markov-card">
                            <div class="markov-row">
                              <strong>{task.title}</strong>
                              <span>{task.status}</span>
                            </div>
                            <p>{task.goal}</p>
                            <ctx.ui.Button
                              size="small"
                              onClick={() =>
                                void action(
                                  "task",
                                  () => bridge.task({ connection: connection(), task: task.id }, { signal }),
                                  selectTask,
                                )
                              }
                            >
                              {ctx.t("inspect")}
                            </ctx.ui.Button>
                          </article>
                        )}
                      </For>
                      <Show when={!data().tasks.length}>
                        <p>{ctx.t("noItems")}</p>
                      </Show>
                    </Show>
                    <Show when={selectedTask()}>
                      {(task) => (
                        <article class="markov-card">
                          <h4>{task().title}</h4>
                          <Show when={task().result}>
                            <ctx.ui.Markdown text={text(task().result!, "summary")} />
                          </Show>
                          <Show when={task().approval && task().status === "approval_required"}>
                            <pre>{JSON.stringify(task().manifest, null, 2)}</pre>
                            <div class="markov-actions">
                              <ctx.ui.Button
                                onClick={() =>
                                  void action(
                                    "approve",
                                    () =>
                                      bridge.approve(
                                        {
                                          connection: connection(),
                                          approval: text(task().approval!, "id"),
                                          hash: task().manifest_sha256,
                                          approved: true,
                                        },
                                        { signal },
                                      ),
                                    selectTask,
                                  )
                                }
                              >
                                {ctx.t("approve")}
                              </ctx.ui.Button>
                              <ctx.ui.Button
                                onClick={() =>
                                  void action(
                                    "decline",
                                    () =>
                                      bridge.approve(
                                        {
                                          connection: connection(),
                                          approval: text(task().approval!, "id"),
                                          hash: task().manifest_sha256,
                                          approved: false,
                                        },
                                        { signal },
                                      ),
                                    selectTask,
                                  )
                                }
                              >
                                {ctx.t("decline")}
                              </ctx.ui.Button>
                            </div>
                          </Show>
                          <Show when={["queued", "approval_required", "running"].includes(task().status)}>
                            <ctx.ui.Button
                              onClick={() =>
                                void action(
                                  "cancelTask",
                                  () =>
                                    bridge.cancelTask(
                                      {
                                        connection: connection(),
                                        task: task().id,
                                      },
                                      { signal },
                                    ),
                                  selectTask,
                                )
                              }
                            >
                              {ctx.t("cancelTask")}
                            </ctx.ui.Button>
                          </Show>
                          <details>
                            <summary>{ctx.t("inspect")}</summary>
                            <pre>{JSON.stringify(task(), null, 2)}</pre>
                          </details>
                        </article>
                      )}
                    </Show>
                    <Show when={state.view === "evidence"}>
                      <ctx.ui.Button
                        variant="contrast"
                        onClick={() =>
                          void action(
                            "research",
                            () => bridge.openResearch(scope(), { signal }),
                            (embed) => set("embed", embed),
                          )
                        }
                      >
                        {ctx.t("research")}
                      </ctx.ui.Button>
                      <For each={data().checkpoints}>
                        {(checkpoint) => (
                          <article class="markov-card">
                            <strong>{text(checkpoint, "title")}</strong>
                            <ctx.ui.Markdown text={text(checkpoint, "summary")} />
                            <Show when={props.native}>
                              <ctx.ui.Button
                                size="small"
                                onClick={() =>
                                  void action("attach", () => attach(text(checkpoint, "title"), checkpoint))
                                }
                              >
                                {ctx.t("attach")}
                              </ctx.ui.Button>
                            </Show>
                          </article>
                        )}
                      </For>
                      <For each={publications()}>
                        {(publication) => (
                          <article class="markov-card">
                            <strong>{text(publication, "title")}</strong>
                            <span>{text(publication, "kind")}</span>
                            <details>
                              <summary>{ctx.t("inspect")}</summary>
                              <pre>{JSON.stringify(publication, null, 2)}</pre>
                            </details>
                            <Show when={props.native}>
                              <ctx.ui.Button
                                size="small"
                                onClick={() =>
                                  void action("attach", () => attach(text(publication, "title"), publication))
                                }
                              >
                                {ctx.t("attach")}
                              </ctx.ui.Button>
                            </Show>
                          </article>
                        )}
                      </For>
                    </Show>
                    <Show when={state.view === "capabilities"}>
                      <Show when={owner()}>
                        <ctx.ui.Button onClick={() => set("dialog", "capability")}>
                          {ctx.t("addCapability")}
                        </ctx.ui.Button>
                      </Show>
                      <div class="markov-capabilities">
                        <For each={catalogItems()}>
                          {(item) => (
                            <article class="markov-card">
                              <span class="markov-category">{text(item, "category")}</span>
                              <h4>{text(item, "title")}</h4>
                              <p>{text(item, "description")}</p>
                              <small>
                                {text(item, "availability")} · {text(item, "verification")}
                              </small>
                              <Show
                                when={text(item, "execution") === "external_link"}
                                fallback={
                                  <ctx.ui.Button
                                    size="small"
                                    onClick={() =>
                                      text(item, "execution") === "analysis_request"
                                        ? set("view", "members")
                                        : void action(
                                            "research",
                                            () => bridge.openResearch(scope(), { signal }),
                                            (embed) => set("embed", embed),
                                          )
                                    }
                                  >
                                    {ctx.t("open")}
                                  </ctx.ui.Button>
                                }
                              >
                                <ctx.ui.Button
                                  size="small"
                                  disabled={item.enabled !== true}
                                  onClick={() => {
                                    const url = URL.parse(text(item, "launch_url"))

                                    if (url?.protocol === "https:" && !url.username && !url.password)
                                      void ctx.system.openExternal(url.href)
                                  }}
                                >
                                  {ctx.t("launch")}
                                </ctx.ui.Button>
                              </Show>
                            </article>
                          )}
                        </For>
                      </div>
                    </Show>
                    <Show when={state.view === "inbox"}>
                      <For each={inboxItems()}>
                        {(item) => (
                          <article class="markov-card">
                            <strong>{text(item, "title")}</strong>
                            <span>{text(item, "kind")}</span>
                            <details>
                              <summary>{ctx.t("inspect")}</summary>
                              <pre>{JSON.stringify(item, null, 2)}</pre>
                            </details>
                          </article>
                        )}
                      </For>
                      <Show when={!inboxItems().length}>
                        <p>{ctx.t("noItems")}</p>
                      </Show>
                    </Show>
                  </>
                }
              >
                <div class="markov-embed">
                  <div class="markov-embed-bar">
                    <strong>
                      {current()?.name} · {data().workspace.title}
                    </strong>
                    <ctx.ui.Button
                      size="small"
                      onClick={() => {
                        void bridge.closeResearch({ id: state.embed })
                        set("embed", "")
                      }}
                    >
                      {ctx.t("close")}
                    </ctx.ui.Button>
                  </div>
                  <ctx.embeds.View
                    class="markov-research-view"
                    id={state.embed}
                    visible={!!state.embed}
                    page={`${connection()}:${workspaceID()}`}
                    radius={8}
                  />
                </div>
              </Show>
            </>
          )}
        </Show>
        <Show when={state.dialog ? `${state.dialog}|${connection()}|${workspaceID()}` : undefined} keyed>
          {(_key) => (
            <Editor
              ctx={ctx}
              mode={state.dialog || "connect"}
              scope={scope()}
              project={projectID() ?? ""}
              workspace={workspace()}
              device={state.device}
              onDevice={(device) => set("device", device)}
              close={() => set({ dialog: "" })}
              action={action}
              refresh={refresh}
            />
          )}
        </Show>
      </Show>
    </section>
  )
}

function Editor(props: {
  ctx: Context
  mode: Mode
  scope: Scope
  project: string
  workspace?: WorkspaceData
  device?: Device
  onDevice(device: Device | undefined): void
  close(): void
  refresh(): void
  action<T>(name: string, run: () => Promise<T>, done?: (value: T) => void): Promise<void>
}) {
  const ctx = props.ctx
  const bridge = ctx.main(Studio)
  const controller = new AbortController()
  const signal = AbortSignal.any([ctx.signal, controller.signal])
  const lifetime = { active: true }
  onCleanup(() => {
    lifetime.active = false
    controller.abort()
  })

  const [form, set] = createStore<EditorState>({
    title: "",
    body: "",
    excerpt: "",
    url: "",
    handle: "",
    target: "",
    category: "application",
    provider: "",
    key: "",
    operation: "",
    acknowledge: false,
    saving: false,
    pending: false,
  })

  const fields = {
    connect: "connect",
    space: "newSpace",
    agent: "newAgent",
    message: "message",
    request: "ask",
    publish: "publish",
    decision: "decision",
    capability: "addCapability",
  } satisfies Record<Mode, string>

  const checkpoint = () => props.workspace?.workspace.current_checkpoint_id ?? null

  const submit = async () => {
    const scope = props.scope
    const mode = props.mode
    const data = { ...form }
    const sourceCheckpoint = checkpoint()

    const close = () => {
      if (lifetime.active) props.close()
    }

    if (mode === "connect") {
      const result = await bridge.connect({ name: data.title, url: data.url }, { signal })

      if (lifetime.active) props.onDevice(result)

      return
    }

    if (mode === "space") {
      await bridge.createWorkspace(
        {
          connection: scope.connection,
          project: props.project,
          title: data.title,
          goal: data.body,
        },
        { signal },
      )
      close()

      return
    }

    if (mode === "agent") {
      await bridge.createAgent(
        {
          connection: scope.connection,
          project: props.project,
          name: data.title,
          handle: data.handle,
        },
        { signal },
      )
      close()

      return
    }

    if (mode === "capability") {
      await bridge.addCapability(
        {
          connection: scope.connection,
          project: props.project,
          title: data.title,
          key: data.key,
          category: data.category,
          provider: data.provider,
          description: data.body,
          url: data.url,
        },
        { signal },
      )
      close()

      return
    }

    if (mode === "publish") {
      if (!data.preview) {
        const preview = await bridge.preview(
          {
            ...scope,
            title: data.title,
            summary: data.body,
            excerpt: data.excerpt,
            checkpoint: sourceCheckpoint,
          },
          { signal },
        )

        if (lifetime.active) set("preview", preview)

        return
      }

      await bridge.publish(
        {
          connection: scope.connection,
          draft: text(data.preview.draft, "id"),
          hash: text(data.preview.draft, "manifest_sha256"),
          acknowledge: data.acknowledge,
        },
        { signal },
      )
      close()

      return
    }

    if (mode === "decision") {
      await bridge.decision(
        { ...scope, checkpoint: sourceCheckpoint!, title: data.title, rationale: data.body },
        { signal },
      )
      close()

      return
    }

    const operation = data.operation || (await bridge.operation({ signal }))
    set("operation", operation)

    if (mode === "message")
      await bridge.message({ ...scope, body: data.body, checkpoint: sourceCheckpoint, operation }, { signal })

    if (mode === "request")
      await bridge.request(
        {
          ...scope,
          checkpoint: sourceCheckpoint!,
          target: data.target || props.workspace?.principals.find((p) => p.kind === "agent")?.id || "",
          title: data.title,
          body: data.body,
          operation,
        },
        { signal },
      )
    close()
  }

  const field = (label: string, control: JSX.Element) => (
    <label class="markov-field">
      <span>{ctx.t(label)}</span>
      {control}
    </label>
  )

  const titleLabel = () =>
    Match.value(props.mode).pipe(
      Match.when("publish", () => "publicationTitle"),
      Match.when("request", () => "requestTitle"),
      Match.when("decision", () => "decisionTitle"),
      Match.orElse(() => "name"),
    )

  const bodyLabel = () =>
    Match.value(props.mode).pipe(
      Match.when("publish", () => "summary"),
      Match.when("request", () => "question"),
      Match.when("decision", () => "rationale"),
      Match.when("space", () => "goal"),
      Match.when("capability", () => "capabilityDescription"),
      Match.orElse(() => "message"),
    )

  return (
    <section class="markov-editor">
      <div class="markov-row">
        <h3>{ctx.t(fields[props.mode] ?? "title")}</h3>
        <ctx.ui.Button size="small" onClick={props.close}>
          {ctx.t("close")}
        </ctx.ui.Button>
      </div>
      <p class="markov-note">{ctx.t("scope")}</p>
      <Show when={props.mode === "connect" && props.device}>
        {(device) => (
          <div class="markov-card">
            <p>{ctx.t("deviceCode", { code: device().userCode })}</p>
            <div class="markov-actions">
              <ctx.ui.Button onClick={() => void ctx.system.openExternal(device().verificationUrl)}>
                {ctx.t("openBrowser")}
              </ctx.ui.Button>
              <ctx.ui.Button
                onClick={() =>
                  void props.action(
                    "connectPoll",
                    () => bridge.connectPoll({ id: device().id }, { signal }),
                    (result) => {
                      if (result.status === "connected") {
                        props.onDevice(undefined)
                        props.close()
                        props.refresh()
                      }

                      if (lifetime.active) set("pending", result.status !== "connected")
                    },
                  )
                }
              >
                {ctx.t("poll")}
              </ctx.ui.Button>
            </div>
            <Show when={form.pending}>
              <p role="status">{ctx.t("authorizationPending")}</p>
            </Show>
          </div>
        )}
      </Show>
      <Show when={props.mode !== "connect" || !props.device}>
        <form
          onSubmit={(event) => {
            event.preventDefault()

            if (form.saving) return
            set("saving", true)
            void props.action(props.mode, submit).finally(() => {
              if (lifetime.active) set("saving", false)
            })
          }}
        >
          <fieldset disabled={form.saving}>
            <Show
              when={form.preview}
              fallback={
                <>
                  <Show when={props.mode !== "message"}>
                    {field(
                      titleLabel(),
                      <input
                        required
                        maxLength={180}
                        value={form.title}
                        onInput={(e) => {
                          set("title", e.currentTarget.value)
                          set("operation", "")
                        }}
                      />,
                    )}
                  </Show>
                  <Show when={props.mode === "connect" || props.mode === "capability"}>
                    {field(
                      props.mode === "connect" ? "url" : "appUrl",
                      <input type="url" required value={form.url} onInput={(e) => set("url", e.currentTarget.value)} />,
                    )}
                  </Show>
                  <Show when={props.mode === "agent"}>
                    {field(
                      "handle",
                      <input
                        required
                        pattern="[a-z][a-z0-9_-]{1,31}"
                        value={form.handle}
                        onInput={(e) => set("handle", e.currentTarget.value)}
                      />,
                    )}
                  </Show>
                  <Show when={props.mode === "request"}>
                    {field(
                      "recipient",
                      <select
                        required
                        value={form.target || props.workspace?.principals.find((p) => p.kind === "agent")?.id || ""}
                        onChange={(e) => {
                          set("target", e.currentTarget.value)
                          set("operation", "")
                        }}
                      >
                        <For each={props.workspace?.principals.filter((p) => p.kind === "agent")}>
                          {(person) => <option value={person.id}>@{person.handle}</option>}
                        </For>
                      </select>,
                    )}
                  </Show>
                  <Show when={props.mode === "capability"}>
                    {field(
                      "capabilityKey",
                      <input
                        required
                        pattern="[a-z][a-z0-9_-]{1,79}"
                        value={form.key}
                        onInput={(e) => set("key", e.currentTarget.value)}
                      />,
                    )}
                    {field(
                      "provider",
                      <input required value={form.provider} onInput={(e) => set("provider", e.currentTarget.value)} />,
                    )}
                    {field(
                      "category",
                      <select
                        value={form.category}
                        onChange={(e) =>
                          set(
                            "category",
                            Schema.decodeUnknownSync(Schema.Literals(["application", "knowledge", "notebook"]))(
                              e.currentTarget.value,
                            ),
                          )
                        }
                      >
                        <option value="application">{ctx.t("capabilities")}</option>
                        <option value="notebook">{ctx.t("notebook")}</option>
                        <option value="knowledge">{ctx.t("evidence")}</option>
                      </select>,
                    )}
                  </Show>
                  <Show when={!["connect", "agent"].includes(props.mode)}>
                    {field(
                      bodyLabel(),
                      <textarea
                        required
                        rows={4}
                        maxLength={100000}
                        value={form.body}
                        onInput={(e) => {
                          set("body", e.currentTarget.value)
                          set("operation", "")
                        }}
                      />,
                    )}
                  </Show>
                  <Show when={props.mode === "publish"}>
                    {field(
                      "excerpt",
                      <textarea
                        rows={7}
                        maxLength={100000}
                        value={form.excerpt}
                        onInput={(e) => set("excerpt", e.currentTarget.value)}
                      />,
                    )}
                    <ctx.ui.Button
                      size="small"
                      onClick={() => set("excerpt", document.getSelection()?.toString() ?? "")}
                    >
                      {ctx.t("copySelection")}
                    </ctx.ui.Button>
                  </Show>
                </>
              }
            >
              <pre>{JSON.stringify(form.preview?.manifest, null, 2)}</pre>
              <For each={form.preview?.warnings}>{(warning) => <p role="alert">{warning}</p>}</For>
              <label class="markov-check">
                <input
                  type="checkbox"
                  checked={form.acknowledge}
                  onChange={(e) => set("acknowledge", e.currentTarget.checked)}
                />
                {ctx.t("acknowledge")}
              </label>
            </Show>
            <div class="markov-actions">
              <ctx.ui.Button type="submit" variant="contrast">
                {ctx.t(form.preview ? "publishConfirm" : (fields[props.mode] ?? "create"))}
              </ctx.ui.Button>
              <ctx.ui.Button onClick={props.close}>{ctx.t("cancel")}</ctx.ui.Button>
            </div>
          </fieldset>
        </form>
      </Show>
    </section>
  )
}

function text(value: Schema.JsonObject, key: string) {
  const item = value[key]

  return Schema.is(Schema.String)(item) ? item : ""
}
