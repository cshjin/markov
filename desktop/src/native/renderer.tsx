import { lazy, Show, Suspense } from "solid-js"
import {
  Command,
  createKeyed,
  MenuItem,
  Panel,
  SettingsPage,
  Slot,
  Style,
  TitlebarItem,
  type PanelTab,
  type Plugin,
} from "@opencode/plugin/gui"
import type definition from "./index.ts"
import css from "./style.css?inline"
import { describe } from "./where.ts"

const setup: Plugin.Setup<typeof definition> = (ctx) => {
  const StudioPanel = lazy(() => import("./studio.tsx"))
  const Locations = lazy(() => import("./locations.tsx"))
  const where = describe(ctx)

  const tab: PanelTab = {
    id: "studio",
    get title() {
      return ctx.t("title")
    },
    pinned: true,
    closable: false,
    fallback: true,
  }

  ctx.add(Style, css)

  const open = () => {
    const session = ctx.sessions.current()

    if (session) return ctx.layout.open(`${ctx.id}:studio`, session)
    ctx.layout.settings("markovstudio")
  }

  const runtimes = () =>
    ctx.servers.list().flatMap((id) => {
      const server = ctx.servers.get(id)

      return server ? [{ id: server.id, name: server.name }] : []
    })

  // The embedded workspace links and attaches to the session this window shows.
  createKeyed(
    () => {
      const session = ctx.sessions.current()

      return session
        ? {
            server: session.server.id,
            session: session.id,
            title:
              session.listedProject?.name ??
              session.directory.split(/[\\/]/).filter(Boolean).at(-1) ??
              session.directory,
          }
        : undefined
    },
    (session) => void where.bridge.context({ session, runtimes: runtimes() }).catch(() => undefined),
    {
      otherwise: () => void where.bridge.context({ session: null, runtimes: runtimes() }).catch(() => undefined),
      equals: (previous, next) =>
        previous.server === next.server && previous.session === next.session && previous.title === next.title,
    },
  )

  // Evidence the workspace asked to use goes into this window's private draft; sending stays explicit.
  createKeyed(
    () => (where.state()?.attachments ?? []).map((item) => item.id).join(",") || undefined,
    () => {
      for (const item of where.state()?.attachments ?? []) {
        const screen = ctx.screen.current()
        const location = where.state()?.connections.find((entry) => entry.id === item.connection)

        if (screen && location) {
          screen.composer.attach({
            type: "note",
            origin: ctx.id,
            commentID: item.id,
            label: item.label,
            icon: "file-tree",
            subject: JSON.stringify({
              markov: { location: location.name, url: location.url, kind: item.kind, id: item.target },
              workspace: item.workspace,
            }),
            comment: ctx.t("attachComment"),
          })
          ctx.toast.show({ title: ctx.t("attached", { label: item.label }) })
        } else {
          ctx.toast.show({ title: ctx.t("noSession") })
        }

        void where.bridge.settleAttachment({ id: item.id }).catch(() => undefined)
      }
    },
  )

  ctx.add(
    TitlebarItem,
    (): TitlebarItem => ({
      id: "location",
      label: `${ctx.t("title")} · ${where.name()}`,
      title: ctx.t("switchLocation"),
      icon: where.selected() === "personal" ? "monitor" : "globe",
      run: () => void where.choose(),
    }),
  )
  ctx.add(
    Command,
    (): Command => ({
      id: "open",
      title: ctx.t("open"),
      group: ctx.t("title"),
      featured: true,
      run: open,
    }),
  )
  ctx.add(
    Command,
    (): Command => ({
      id: "location",
      title: ctx.t("switchLocation"),
      group: ctx.t("title"),
      featured: true,
      run: () => void where.choose(),
    }),
  )
  ctx.add(
    MenuItem,
    (): MenuItem => ({
      menu: "session.panel",
      id: "studio",
      title: ctx.t("title"),
      icon: "flask",
      opened: !!ctx.sessions.current() && ctx.layout.state(`${ctx.id}:studio`, ctx.sessions.current()!) !== "closed",
      run: () => {
        const session = ctx.sessions.current()

        if (session) ctx.layout.open(`${ctx.id}:studio`, session)
      },
    }),
  )
  ctx.add(Panel, {
    id: "studio",
    region: "side",
    wide: true,
    mobile: {
      get title() {
        return ctx.t("title")
      },
      order: 10,
      kind: "menu",
      icon: "flask",
    },
    list: () => [tab],
    render: (props) => (
      <Suspense fallback={<ctx.ui.Loader />}>
        <Show when={props.session.key} keyed>
          {(_key) => <StudioPanel ctx={ctx} native={props.session} />}
        </Show>
      </Suspense>
    ),
  })
  ctx.add(SettingsPage, {
    id: "markovstudio",
    icon: "globe",
    get title() {
      return ctx.t("settings")
    },
    get entries() {
      return [{ id: "locations", title: ctx.t("settings"), keywords: "markov local server team hub runtime agents" }]
    },
    render: () => (
      <Suspense fallback={<ctx.ui.Loader />}>
        <Locations ctx={ctx} />
      </Suspense>
    ),
  })
  // The always-visible location: where collaboration happens and where agent work runs.
  ctx.add(Slot, {
    at: "window.bottom",
    order: 50,
    render: () => (
      <Show when={ctx.desktop}>
        <footer class="markov-status" aria-label={ctx.t("location")}>
          <span class="markov-status-mark" aria-hidden="true" />
          <button type="button" class="markov-status-location" onClick={() => void where.choose()}>
            <strong>{where.name()}</strong>
            <Show when={where.location()}>{(location) => <span>· {where.status(location())}</span>}</Show>
          </button>
          <span class="markov-status-runtime">
            {ctx.t("runsOn", { runtime: where.runtime(where.location()?.runtime ?? "sidecar") })}
          </span>
          <button type="button" class="markov-status-open" onClick={open}>
            {ctx.sessions.current() ? ctx.t("open") : ctx.t("settings")}
          </button>
        </footer>
      </Show>
    ),
  })
  ctx.add(Slot, {
    at: "session.header",
    order: 50,
    render: () => <span class="markov-session-label">{ctx.t("privateSession")}</span>,
  })
}

export default setup
