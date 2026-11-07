import { lazy, Show, Suspense } from "solid-js"
import {
  Command,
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

const setup: Plugin.Setup<typeof definition> = (ctx) => {
  const Page = lazy(() => import("./page.tsx"))

  const tab: PanelTab = {
    id: "collaboration",
    get title() {
      return ctx.t("title")
    },
    closable: "compact",
    fallback: true,
  }

  ctx.add(Style, css)

  const open = () => {
    const session = ctx.sessions.current()

    if (session) return ctx.layout.open(`${ctx.id}:collaboration`, session)
    ctx.layout.settings("markovstudio")
  }

  ctx.add(
    TitlebarItem,
    (): TitlebarItem => ({ id: "research", label: ctx.t("title"), title: ctx.t("open"), icon: "server", run: open }),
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
    MenuItem,
    (): MenuItem => ({
      menu: "session.panel",
      id: "collaboration",
      title: ctx.t("title"),
      icon: "server",
      opened:
        !!ctx.sessions.current() && ctx.layout.state(`${ctx.id}:collaboration`, ctx.sessions.current()!) !== "closed",
      run: () => {
        const session = ctx.sessions.current()

        if (session) ctx.layout.open(`${ctx.id}:collaboration`, session)
      },
    }),
  )
  ctx.add(Panel, {
    id: "collaboration",
    region: "side",
    wide: true,
    mobile: {
      get title() {
        return ctx.t("title")
      },
      order: 50,
      kind: "menu",
      icon: "server",
    },
    list: (input) => (input.open.includes("collaboration") ? [tab] : []),
    render: (props) => (
      <Suspense fallback={<ctx.ui.Loader />}>
        <Show when={props.session.key} keyed>
          {(_key) => <Page ctx={ctx} native={props.session} screen={props.screen} />}
        </Show>
      </Suspense>
    ),
  })
  ctx.add(SettingsPage, {
    id: "markovstudio",
    icon: "server",
    get title() {
      return ctx.t("settings")
    },
    get entries() {
      return [
        {
          id: "connections",
          title: ctx.t("connect"),
          keywords: "local remote team research agents",
        },
      ]
    },
    render: () => (
      <Suspense fallback={<ctx.ui.Loader />}>
        <Page ctx={ctx} />
      </Suspense>
    ),
  })
  ctx.add(Slot, {
    at: "session.header",
    order: 50,
    render: () => <span class="markov-session-label">{ctx.t("privateSession")}</span>,
  })
}

export default setup
