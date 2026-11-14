import { Button } from "@opencode/ui/button"
import { Dialog, DialogBody, DialogFooter, DialogHeader, DialogTitleGroup } from "@opencode/ui/dialog"
import { useDialog } from "@opencode/ui/context/dialog"
import { Icon } from "@opencode/ui/icon"
import { For, Show, createMemo, createResource, createSignal, type Component } from "solid-js"
import { createStore } from "solid-js/store"
import { showToast } from "@/shell/notifications/toast"
import { useLanguage } from "@/runtime/i18n/language"
import type { ServerConnection } from "@/runtime/server/registry"

type ImportSource = "opencode" | "claude" | "antigravity"

type ImportProject = {
  readonly source: ImportSource
  readonly directory: string
  readonly name: string
  readonly lastUsed?: number
  readonly sessions?: number
}

type ImportSourceScan = {
  readonly source: ImportSource
  readonly label: string
  readonly detected: boolean
  readonly config?: { readonly path: string; readonly format: "json" | "jsonc" }
  readonly projects: readonly ImportProject[]
  readonly note?: string
}

type ImportScan = { readonly home: string; readonly sources: readonly ImportSourceScan[] }

type ImportRequest = {
  readonly config?: boolean
  readonly projects?: readonly { readonly source: string; readonly directory: string }[]
}

type ImportResult = {
  readonly config?: { readonly path: string; readonly backup?: string }
  readonly projects: readonly { readonly source: ImportSource; readonly directory: string }[]
  readonly ledger: string
}

type ImportBridge = {
  scan(): Promise<ImportScan>
  apply(request: ImportRequest): Promise<ImportResult>
}

declare global {
  interface Window {
    markovImport?: ImportBridge
  }
}

const COPY = {
  en: {
    title: "Import from another agent",
    description:
      "Add projects from OpenCode, Claude Code or Antigravity to MarkovStudio. Only project names and folders are read; conversations stay in the other app.",
    data: (home: string) => `MarkovStudio data: ${home}`,
    config: "Import OpenCode configuration",
    configHint: "Providers, models, MCP servers and permissions. Sign in to each provider again in MarkovStudio.",
    select: "Select all",
    clear: "Clear",
    sessions: (count: number) => `${count} ${count === 1 ? "conversation" : "conversations"}`,
    cancel: "Cancel",
    import: "Import selected",
    importing: "Importing…",
    none: "No importable projects were found.",
    checked: "Checked ~/.config/opencode, ~/.claude and ~/.gemini on this computer.",
    unavailable: "Importing is available in the MarkovStudio desktop app.",
    failed: (code: string) => `Could not import: ${code}`,
    done: (projects: number, config: boolean) =>
      [
        projects ? `${projects} ${projects === 1 ? "project" : "projects"} added.` : "",
        config ? "OpenCode configuration imported. Restart MarkovStudio to use it." : "",
      ]
        .filter(Boolean)
        .join(" "),
    labels: { opencode: "OpenCode", claude: "Claude Code", antigravity: "Antigravity" },
  },
  zh: {
    title: "从其他 agent 导入",
    description:
      "把 OpenCode、Claude Code 或 Antigravity 中的项目加入 MarkovStudio。只读取项目名称和目录，对话内容仍留在原应用。",
    data: (home: string) => `MarkovStudio 数据目录：${home}`,
    config: "导入 OpenCode 配置",
    configHint: "提供商、模型、MCP 服务器和权限。导入后仍需在 MarkovStudio 中重新登录各提供商。",
    select: "全选",
    clear: "清空",
    sessions: (count: number) => `${count} 个对话`,
    cancel: "取消",
    import: "导入所选",
    importing: "正在导入…",
    none: "没有找到可导入的项目。",
    checked: "已检查本机的 ~/.config/opencode、~/.claude 和 ~/.gemini。",
    unavailable: "导入功能仅在 MarkovStudio 桌面端可用。",
    failed: (code: string) => `未能导入：${code}`,
    done: (projects: number, config: boolean) =>
      [projects ? `已加入 ${projects} 个项目。` : "", config ? "已导入 OpenCode 配置，重启 MarkovStudio 后生效。" : ""]
        .filter(Boolean)
        .join(" "),
    labels: { opencode: "OpenCode", claude: "Claude Code", antigravity: "Antigravity" },
  },
} as const

/** The Home project list is the one place that can add a directory to MarkovStudio's projects. */
export const DialogImportProjects: Component<{
  server: ServerConnection.Any
  add: (directories: string[]) => Promise<void>
}> = (props) => {
  const dialog = useDialog()
  const language = useLanguage()
  const copy = () => (language.locale().startsWith("zh") ? COPY.zh : COPY.en)
  const [scan] = createResource<ImportScan | undefined>(() => window.markovImport?.scan())
  const [deselected, setDeselected] = createStore<Record<string, boolean>>({})
  const [config, setConfig] = createSignal(true)
  const [busy, setBusy] = createSignal(false)
  const [error, setError] = createSignal("")

  const key = (project: ImportProject) => `${project.source}:${project.directory}`
  const sources = createMemo(() => (scan()?.sources ?? []).filter((source) => source.detected))
  const projects = createMemo(() => sources().flatMap((source) => source.projects))
  const selected = createMemo(() => projects().filter((project) => !deselected[key(project)]))
  const opencode = createMemo(() => sources().find((source) => source.source === "opencode"))
  const canImport = createMemo(() => selected().length > 0 || (config() && !!opencode()?.config))

  const toggle = (project: ImportProject) => setDeselected(key(project), !deselected[key(project)])

  const toggleSource = (source: ImportSourceScan) => {
    const all = source.projects.every((project) => !deselected[key(project)])

    for (const project of source.projects) setDeselected(key(project), all)
  }

  const run = async () => {
    const bridge = window.markovImport

    if (!bridge || busy()) return
    setBusy(true)
    setError("")

    const chosen = selected()

    try {
      await props.add(chosen.map((project) => project.directory))

      const result = await bridge.apply({
        config: config() && !!opencode()?.config,
        projects: chosen.map(({ source, directory }) => ({ source, directory })),
      })

      showToast({
        variant: "success",
        title: copy().done(result.projects.length, !!result.config),
      })
      dialog.close()
    } catch (cause) {
      const text =
        cause instanceof Error
          ? cause.message.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, "").trim()
          : ""

      setError(copy().failed(text || "IMPORT_FAILED"))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog size="large">
      <DialogHeader>
        <DialogTitleGroup title={copy().title} description={copy().description} />
      </DialogHeader>
      <DialogBody class="max-h-[62vh] overflow-y-auto">
        <Show
          when={window.markovImport}
          fallback={<p class="text-13-regular text-v2-text-text-muted">{copy().unavailable}</p>}
        >
          <Show
            when={!scan.loading}
            fallback={<p class="text-13-regular text-v2-text-text-muted">{copy().importing}</p>}
          >
            <Show when={scan()}>
              {(result) => (
                <div class="flex min-w-0 flex-col gap-5">
                  <p class="m-0 text-11-regular text-v2-text-text-muted [overflow-wrap:anywhere]">
                    {copy().data(result().home)}
                  </p>
                  <Show when={sources().length > 0} fallback={<p class="text-13-regular">{copy().none}</p>}>
                    <For each={sources()}>
                      {(source) => (
                        <section class="flex min-w-0 flex-col gap-2">
                          <div class="flex items-center justify-between gap-3">
                            <div class="flex items-center gap-2">
                              <Icon name="folder" size="small" />
                              <span class="text-13-medium">{copy().labels[source.source]}</span>
                              <span class="text-11-regular text-v2-text-text-muted">{source.projects.length}</span>
                            </div>
                            <Show when={source.projects.length > 0}>
                              <button
                                type="button"
                                class="text-11-regular text-v2-text-text-muted hover:text-v2-text-text-base"
                                onClick={() => toggleSource(source)}
                              >
                                {source.projects.every((project) => !deselected[key(project)])
                                  ? copy().clear
                                  : copy().select}
                              </button>
                            </Show>
                          </div>
                          <Show when={source.config}>
                            {(found) => (
                              <label class="flex items-start gap-2 rounded-[6px] bg-v2-background-bg-layer-01 p-2.5">
                                <input
                                  type="checkbox"
                                  checked={config()}
                                  onChange={(event) => setConfig(event.currentTarget.checked)}
                                />
                                <span class="flex min-w-0 flex-col gap-0.5">
                                  <span class="text-12-regular">{copy().config}</span>
                                  <span class="text-11-regular text-v2-text-text-muted">{copy().configHint}</span>
                                  <span class="text-11-regular text-v2-text-text-muted [overflow-wrap:anywhere]">
                                    {found().path}
                                  </span>
                                </span>
                              </label>
                            )}
                          </Show>
                          <For each={source.projects}>
                            {(project) => (
                              <label class="flex min-w-0 items-start gap-2 rounded-[6px] px-1 py-1 hover:bg-v2-background-bg-layer-01">
                                <input
                                  type="checkbox"
                                  checked={!deselected[key(project)]}
                                  onChange={() => toggle(project)}
                                  class="mt-0.5"
                                />
                                <span class="flex min-w-0 flex-1 flex-col gap-0.5">
                                  <span class="text-12-regular truncate">{project.name}</span>
                                  <span class="text-11-regular text-v2-text-text-muted [overflow-wrap:anywhere]">
                                    {project.directory}
                                  </span>
                                </span>
                                <Show when={project.sessions}>
                                  {(count) => (
                                    <span class="shrink-0 text-11-regular text-v2-text-text-muted">
                                      {copy().sessions(count())}
                                    </span>
                                  )}
                                </Show>
                              </label>
                            )}
                          </For>
                          <Show when={source.projects.length === 0}>
                            <p class="m-0 text-11-regular text-v2-text-text-muted">{source.note ?? copy().none}</p>
                          </Show>
                        </section>
                      )}
                    </For>
                  </Show>
                  <Show when={sources().length === 0}>
                    <p class="m-0 text-11-regular text-v2-text-text-muted">{copy().checked}</p>
                  </Show>
                  <Show when={error()}>
                    <p class="m-0 text-12-regular text-[var(--v2-state-fg-danger)]">{error()}</p>
                  </Show>
                </div>
              )}
            </Show>
          </Show>
        </Show>
      </DialogBody>
      <DialogFooter>
        <Button type="button" variant="neutral" autofocus onClick={() => dialog.close()}>
          {copy().cancel}
        </Button>
        <Button type="button" variant="contrast" disabled={!canImport() || busy()} onClick={() => void run()}>
          {busy() ? copy().importing : copy().import}
        </Button>
      </DialogFooter>
    </Dialog>
  )
}
