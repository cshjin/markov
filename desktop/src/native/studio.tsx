import { Match, onCleanup, Show, Switch } from "solid-js"
import { createStore } from "solid-js/store"
import { createKeyed, type MountedSession, type Plugin } from "@opencode/plugin/gui"
import type definition from "./index.ts"
import { SignIn } from "./locations.tsx"
import { describe } from "./where.ts"

type Context = Parameters<Plugin.Setup<typeof definition>>[0]

/**
 * The side panel: the selected location's own workspace, the same interface its server shows in a browser,
 * with the location bar above it. A session linked to an exploration opens that exploration.
 */
export default function StudioPanel(props: { ctx: Context; native: MountedSession }) {
  const ctx = props.ctx
  const where = describe(ctx)
  const claim = crypto.randomUUID()
  const lifetime = new AbortController()
  const [view, set] = createStore({ embed: "", error: "", attempt: 0 })

  const binding = () =>
    where
      .state()
      ?.bindings.find((item) => item.nativeServer === props.native.server.id && item.nativeSession === props.native.id)

  const elsewhere = () => {
    const linked = binding()

    return linked && linked.connection !== where.selected() ? linked : undefined
  }

  const elsewhereName = () =>
    elsewhere()?.connection === "personal"
      ? ctx.t("local")
      : (where.state()?.connections.find((item) => item.id === elsewhere()?.connection)?.name ?? "")

  const path = () => {
    const linked = binding()

    return linked && linked.connection === where.selected() ? `/explorations/${linked.workspace}` : "/"
  }

  const phase = () => {
    if (where.selected() === "personal") {
      const local = { ready: "ready", failed: "failed", starting: "starting", stopped: "starting" } as const

      return local[where.state()?.local ?? "stopped"]
    }

    const team = { auth_required: "sign-in", offline: "offline", ready: "ready" } as const

    return team[where.location()?.status ?? "ready"]
  }

  const problem = () => {
    if (phase() === "failed") return ctx.t("localFailed")

    if (view.error === "HUB_UNAVAILABLE" || phase() === "offline") return ctx.t("offline", { name: where.name() })

    return ctx.t("failed", { code: view.error })
  }

  const release = () => {
    if (view.embed) void where.bridge.closeWorkspace({ id: view.embed, claim }).catch(() => undefined)
    set("embed", "")
  }

  onCleanup(() => {
    lifetime.abort()
    release()
  })

  const shown = { connection: "" }

  createKeyed(
    () => [where.selected(), phase(), path(), view.attempt].join("\n"),
    (key) => {
      const [connection, current, target] = key.split("\n")

      if (shown.connection && shown.connection !== connection) release()
      shown.connection = connection

      if (current === "starting" && where.state()?.local !== "starting") {
        void where.bridge.personal({ signal: lifetime.signal }).catch(fail)

        return
      }

      if (current !== "ready" && current !== "offline") return
      set("error", "")
      void where.bridge
        .showWorkspace({ connection, path: target, claim }, { signal: lifetime.signal })
        .then((id) => {
          if (!lifetime.signal.aborted && connection === where.selected()) set("embed", id)
        })
        .catch(fail)
    },
  )

  function fail(error: Error) {
    if (lifetime.signal.aborted) return
    set("error", error.message || "WORKSPACE_VIEW_UNAVAILABLE")
  }

  return (
    <section class="markov-studio">
      <header class="markov-studio-bar">
        <button type="button" class="markov-location" onClick={() => void where.choose()}>
          <span class="markov-location-dot" data-phase={phase()} aria-hidden="true" />
          <strong>{where.name()}</strong>
          <span>{ctx.t("runsOn", { runtime: where.runtime(where.location()?.runtime ?? "sidecar") })}</span>
        </button>
        <span class="markov-link-state" data-linked={!!binding() && !elsewhere()}>
          {binding() && !elsewhere() ? ctx.t("linked") : ctx.t("unlinked")}
        </span>
      </header>
      <Show when={elsewhere()}>
        {(linked) => (
          <div class="markov-notice">
            <span>{ctx.t("linkedElsewhere", { name: elsewhereName() })}</span>
            <ctx.ui.Button size="small" onClick={() => void where.bridge.select({ connection: linked().connection })}>
              {ctx.t("switchTo", { name: elsewhereName() })}
            </ctx.ui.Button>
          </div>
        )}
      </Show>
      <Switch>
        <Match when={phase() === "sign-in" && where.location()}>
          {(location) => (
            <div class="markov-empty">
              <p>{ctx.t("signInRequired", { name: location().name })}</p>
              <SignIn ctx={ctx} connection={location()} />
            </div>
          )}
        </Match>
        <Match when={view.error || phase() === "failed"}>
          <div class="markov-empty" role="alert">
            <p>{problem()}</p>
            <ctx.ui.Button size="small" onClick={() => set("attempt", (value) => value + 1)}>
              {ctx.t("retry")}
            </ctx.ui.Button>
          </div>
        </Match>
        <Match when={!view.embed}>
          <div class="markov-empty">
            <ctx.ui.Loader />
            <Show when={where.selected() === "personal"}>
              <p>{ctx.t("startingLocal")}</p>
            </Show>
          </div>
        </Match>
      </Switch>
      <ctx.embeds.View
        class="markov-studio-view"
        id={view.embed || undefined}
        visible={!!view.embed && !view.error}
        page={`${where.selected()}:${path()}`}
        radius={8}
      />
    </section>
  )
}
