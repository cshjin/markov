import { For, Show } from "solid-js"
import { createStore } from "solid-js/store"
import type { Plugin } from "@opencode/plugin/gui"
import type { ConnectionInfo } from "./contract.ts"
import type definition from "./index.ts"
import { describe } from "./where.ts"

type Context = Parameters<Plugin.Setup<typeof definition>>[0]

type Device = { id: string; userCode: string; verificationUrl: string }

const REQUEST_FAILED = "REQUEST_FAILED"

/** Browser device authorization for a server: the credential stays in the desktop's main process. */
export function SignIn(props: {
  ctx: Context
  connection?: ConnectionInfo
  name?: string
  url?: string
  onDone?: () => void
}) {
  const ctx = props.ctx
  const where = describe(ctx)
  const [form, set] = createStore<{ device?: Device; note: string; busy: boolean }>({ note: "", busy: false })

  const start = async () => {
    set({ busy: true, note: "" })

    try {
      const device = await where.bridge.connect({
        connection: props.connection?.id,
        name: props.connection?.name ?? props.name ?? "",
        url: props.connection?.url ?? props.url ?? "",
      })

      set("device", device)
      ctx.system.openExternal(device.verificationUrl)
    } catch (error) {
      set("note", ctx.t("failed", { code: error instanceof Error ? error.message : REQUEST_FAILED }))
    } finally {
      set("busy", false)
    }
  }

  const poll = async () => {
    const device = form.device

    if (!device) return
    set({ busy: true, note: "" })

    try {
      const result = await where.bridge.connectPoll({ id: device.id })

      if (result.status === "connected") {
        set("device", undefined)
        props.onDone?.()
      } else if (result.status === "expired") {
        set({ device: undefined, note: ctx.t("expired") })
      } else {
        set("note", ctx.t("pending"))
      }
    } catch (error) {
      set("note", ctx.t("failed", { code: error instanceof Error ? error.message : REQUEST_FAILED }))
    } finally {
      set("busy", false)
    }
  }

  return (
    <div class="markov-signin">
      <Show
        when={form.device}
        fallback={
          <ctx.ui.Button variant="contrast" busy={form.busy} onClick={() => void start()}>
            {props.connection ? ctx.t("signIn") : ctx.t("connect")}
          </ctx.ui.Button>
        }
      >
        {(device) => (
          <>
            <p>{ctx.t("deviceCode", { code: device().userCode })}</p>
            <div class="markov-actions">
              <ctx.ui.Button onClick={() => ctx.system.openExternal(device().verificationUrl)}>
                {ctx.t("openBrowser")}
              </ctx.ui.Button>
              <ctx.ui.Button variant="contrast" busy={form.busy} onClick={() => void poll()}>
                {ctx.t("checkSignIn")}
              </ctx.ui.Button>
              <ctx.ui.Button onClick={() => set("device", undefined)}>{ctx.t("cancel")}</ctx.ui.Button>
            </div>
          </>
        )}
      </Show>
      <Show when={form.note}>
        <p class="markov-note" role="status">
          {form.note}
        </p>
      </Show>
    </div>
  )
}

/** Settings: Local and servers, the runtime each server's agent work uses, and saved agent results. */
export default function Locations(props: { ctx: Context }) {
  const ctx = props.ctx
  const where = describe(ctx)
  const [form, set] = createStore({ name: "", url: "", error: "", busy: "" })

  const runtimes = () => [
    { id: "sidecar", name: ctx.t("thisComputer") },
    ...ctx.servers.list().flatMap((id) => {
      const server = ctx.servers.get(id)

      return server && !server.builtin ? [{ id: server.id, name: server.name }] : []
    }),
  ]

  const act = async (name: string, run: () => Promise<void>) => {
    set({ busy: name, error: "" })

    try {
      await run()
    } catch (error) {
      set("error", ctx.t("failed", { code: error instanceof Error ? error.message : REQUEST_FAILED }))
    } finally {
      set("busy", "")
    }
  }

  const remove = async (connection: ConnectionInfo) => {
    const confirmed = await ctx.dialogs.confirm({
      title: ctx.t("removeConfirm", { name: connection.name }),
      description: ctx.t("removeDescription"),
      confirm: ctx.t("remove"),
      danger: true,
    })

    if (confirmed) await act("forget", () => where.bridge.forget({ connection: connection.id }))
  }

  const teams = () => (where.state()?.connections ?? []).filter((item) => item.kind === "team")
  const outbox = () => (where.state()?.outbox ?? []).filter((item) => !item.archived)

  const nameOf = (connection: string) =>
    connection === "personal"
      ? ctx.t("local")
      : (where.state()?.connections.find((item) => item.id === connection)?.name ?? connection)

  return (
    <section class="markov-settings">
      <header>
        <h2>{ctx.t("title")}</h2>
        <p>{ctx.t("settings")}</p>
      </header>
      <Show when={ctx.desktop} fallback={<p role="status">{ctx.t("unavailable")}</p>}>
        <Show when={form.error}>
          <p class="markov-error" role="alert">
            {form.error}
          </p>
        </Show>
        <article class="markov-location-card" data-selected={where.selected() === "personal"}>
          <div>
            <h3>
              {ctx.t("local")} · {ctx.t("thisComputer")}
            </h3>
            <p>{ctx.t("localDescription")}</p>
            <small>{ctx.t("runsOn", { runtime: ctx.t("thisComputer") })}</small>
          </div>
          <ctx.ui.Button
            variant={where.selected() === "personal" ? "ghost" : "contrast"}
            disabled={where.selected() === "personal"}
            onClick={() => void act("select", () => where.bridge.select({ connection: "personal" }))}
          >
            {where.selected() === "personal" ? ctx.t("current") : ctx.t("switchTo", { name: ctx.t("local") })}
          </ctx.ui.Button>
        </article>
        <For each={teams()}>
          {(connection) => (
            <article class="markov-location-card" data-selected={where.selected() === connection.id}>
              <div>
                <h3>{connection.name}</h3>
                <p>
                  {connection.url}
                  <Show when={connection.user}>{(user) => <> · @{user().handle}</>}</Show> · {where.status(connection)}
                </p>
                <label class="markov-field">
                  <span>{ctx.t("runtime")}</span>
                  <select
                    value={connection.runtime}
                    onChange={(event) => {
                      const runtime = event.currentTarget.value
                      void act("runtime", () => where.bridge.setRuntime({ connection: connection.id, runtime }))
                    }}
                  >
                    <For each={runtimes()}>{(runtime) => <option value={runtime.id}>{runtime.name}</option>}</For>
                  </select>
                  <small>{ctx.t("runtimeHint")}</small>
                </label>
                <Show when={connection.status === "auth_required"}>
                  <SignIn ctx={ctx} connection={connection} />
                </Show>
                <Show when={connection.status === "ready" && !connection.persistentAuth}>
                  <small>{ctx.t("memoryAuth")}</small>
                </Show>
              </div>
              <div class="markov-actions">
                <ctx.ui.Button
                  variant={where.selected() === connection.id ? "ghost" : "contrast"}
                  disabled={where.selected() === connection.id}
                  onClick={() => void act("select", () => where.bridge.select({ connection: connection.id }))}
                >
                  {where.selected() === connection.id ? ctx.t("current") : ctx.t("switchTo", { name: connection.name })}
                </ctx.ui.Button>
                <Show when={connection.status !== "auth_required"}>
                  <ctx.ui.Button
                    onClick={() => void act("disconnect", () => where.bridge.disconnect({ connection: connection.id }))}
                  >
                    {ctx.t("signOut")}
                  </ctx.ui.Button>
                </Show>
                <ctx.ui.Button onClick={() => void remove(connection)}>{ctx.t("remove")}</ctx.ui.Button>
              </div>
            </article>
          )}
        </For>
        <article class="markov-location-card markov-add">
          <div>
            <h3>{ctx.t("addServer")}</h3>
            <p>{ctx.t("serverDescription")}</p>
            <div class="markov-grid">
              <label class="markov-field">
                <span>{ctx.t("serverName")}</span>
                <input value={form.name} maxLength={180} onInput={(event) => set("name", event.currentTarget.value)} />
              </label>
              <label class="markov-field">
                <span>{ctx.t("serverUrl")}</span>
                <input
                  value={form.url}
                  placeholder="https://markov.example.org"
                  onInput={(event) => set("url", event.currentTarget.value)}
                />
              </label>
            </div>
            <small>{ctx.t("serverUrlHint")}</small>
            <Show when={form.name.trim() && form.url.trim()}>
              <SignIn
                ctx={ctx}
                name={form.name.trim()}
                url={form.url.trim()}
                onDone={() => set({ name: "", url: "" })}
              />
            </Show>
          </div>
        </article>
        <h3>{ctx.t("agentWork")}</h3>
        <Show when={where.state()?.jobs.length} fallback={<p class="markov-note">{ctx.t("noAgentWork")}</p>}>
          <For each={where.state()?.jobs}>
            {(job) => (
              <article class="markov-row">
                <span>
                  {nameOf(job.connection)} · {job.agent.slice(0, 8)} · {job.status} · {where.runtime(job.runtime)}
                </span>
                <Show when={!["stopped", "blocked"].includes(job.status)}>
                  <ctx.ui.Button
                    size="small"
                    onClick={() => void act("stop", () => where.bridge.stopAgent({ id: job.id }))}
                  >
                    {ctx.t("stop")}
                  </ctx.ui.Button>
                </Show>
              </article>
            )}
          </For>
        </Show>
        <Show when={outbox().length}>
          <h3>{ctx.t("outbox")}</h3>
          <p class="markov-note">{ctx.t("outboxNote")}</p>
          <For each={outbox()}>
            {(item) => (
              <article class="markov-row">
                <span>
                  {nameOf(item.connection)} · {item.task.slice(0, 8)}
                  <Show when={item.error}> · {item.error}</Show>
                </span>
                <div class="markov-actions">
                  <ctx.ui.Button
                    size="small"
                    onClick={() => void act("retry", () => where.bridge.retryResults({ connection: item.connection }))}
                  >
                    {ctx.t("retryDelivery")}
                  </ctx.ui.Button>
                  <ctx.ui.Button
                    size="small"
                    onClick={() =>
                      void act("archive", () =>
                        where.bridge.archiveResult({ connection: item.connection, id: item.id }),
                      )
                    }
                  >
                    {ctx.t("archive")}
                  </ctx.ui.Button>
                </div>
              </article>
            )}
          </For>
        </Show>
      </Show>
    </section>
  )
}
