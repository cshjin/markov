import type { Plugin } from "@opencode/plugin/gui"
import { Studio, type ConnectionInfo } from "./contract.ts"
import type definition from "./index.ts"

type Context = Parameters<Plugin.Setup<typeof definition>>[0]

/** Shared wording for a location and the runtime its agent work uses. */
export function describe(ctx: Context) {
  const bridge = ctx.main(Studio)
  const state = () => bridge.state()
  const runtime = (id: string) => (id === "sidecar" ? ctx.t("thisComputer") : (ctx.servers.get(id)?.name ?? id))

  const status = (connection: ConnectionInfo) => {
    const labels = {
      ready: ctx.t("status.ready"),
      offline: ctx.t("status.offline"),
      auth_required: ctx.t("status.auth_required"),
    }

    return labels[connection.status]
  }

  const selected = () => state()?.selected ?? "personal"
  const location = () => state()?.connections.find((item) => item.id === selected())
  const name = () => (selected() === "personal" ? ctx.t("local") : (location()?.name ?? ctx.t("local")))

  const choose = async () => {
    const current = state()

    const value = await ctx.dialogs.select({
      title: ctx.t("chooseLocation"),
      current: selected(),
      options: [
        {
          title: `${ctx.t("local")} · ${ctx.t("thisComputer")}`,
          description: ctx.t("localDescription"),
          value: "personal",
        },
        ...(current?.connections ?? [])
          .filter((item) => item.kind === "team")
          .map((item) => ({
            title: item.name,
            description: `${status(item)} · ${ctx.t("runsOn", { runtime: runtime(item.runtime) })}`,
            value: item.id,
          })),
        { title: ctx.t("addServer"), value: "__manage" },
      ],
    })

    if (!value) return

    if (value === "__manage") return ctx.layout.settings("markovstudio")
    await bridge.select({ connection: value })
  }

  return { bridge, state, runtime, status, selected, location, name, choose }
}
