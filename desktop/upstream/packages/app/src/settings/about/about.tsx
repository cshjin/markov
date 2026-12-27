import { createEffect, createResource, onCleanup } from "solid-js"
import { createStore } from "solid-js/store"
import { useDialog } from "@opencode/ui/context/dialog"
import { Tooltip } from "@opencode/ui/tooltip"
import { Mark } from "@opencode/ui/logo"
import { Wordmark } from "@opencode/ui/wordmark"
import { useLanguage } from "@/runtime/i18n/language"
import { usePlatform } from "@/runtime/platform/platform"
import { ExternalLink } from "@/runtime/platform/external-link"
import { showToast } from "@/shell/notifications/toast"

const DOCS = "https://cshjin.github.io/markov/opencode-desktop/"

const SOURCE = "https://github.com/cshjin/markov"

const ENGINE = "https://github.com/anomalyco/opencode"

const COPY = {
  en: {
    description: "MarkovStudio is a local-first workbench where people and their agents share versioned research.",
    local: "Local keeps your personal research and private sessions on this computer. A server adds a team.",
    data: (home: string) => `Settings, history and engine data stay in ${home}.`,
    docs: "Documentation",
    source: "Source and issues",
    engine: "Built on the OpenCode engine",
    attribution:
      "MarkovStudio includes OpenCode by Anomaly Innovations under the MIT License. OpenCode is a trademark of Anomaly Innovations, Inc. MarkovStudio is an independent distribution and is not affiliated with or endorsed by Anomaly.",
    copyright: "© 2026 Markov contributors",
  },
  zh: {
    description: "MarkovStudio 是本地优先的研究工作台，人与各自的 Agent 在这里共享有版本的研究成果。",
    local: "Local 把个人研究和私有会话保存在这台电脑上；连接服务器即可与团队协作。",
    data: (home: string) => `设置、历史和引擎数据保存在 ${home}。`,
    docs: "使用文档",
    source: "源代码与问题反馈",
    engine: "基于 OpenCode 引擎",
    attribution:
      "MarkovStudio 依据 MIT 许可证包含 Anomaly Innovations 的 OpenCode。OpenCode 是 Anomaly Innovations, Inc. 的商标。MarkovStudio 是独立发行版，与 Anomaly 无隶属或背书关系。",
    copyright: "© 2026 Markov 贡献者",
  },
} as const

export function SettingsAbout(props: { active: boolean }) {
  const language = useLanguage()
  const platform = usePlatform()
  const dialog = useDialog()
  const [copy, setCopy] = createStore({ pending: false, copied: false, forceCopied: false })
  const text = () => (language.locale().startsWith("zh") ? COPY.zh : COPY.en)
  const [home] = createResource<string | null>(() => window.markovImport?.home() ?? Promise.resolve(null))
  // Both are build-time constants of the desktop renderer; the web build has neither.
  const version = () => import.meta.env.MARKOV_STUDIO_VERSION ?? language.t("settings.about.devVersion")
  const versionLabel = () => `MarkovStudio ${version()}`
  const engine = () => import.meta.env.OPENCODE_VERSION ?? platform.version ?? "2.5.1"

  createEffect(() => {
    if (!copy.copied) return

    const close = setTimeout(() => setCopy("forceCopied", false), 2000)
    const reset = setTimeout(() => setCopy("copied", false), 2120)

    onCleanup(() => {
      clearTimeout(close)
      clearTimeout(reset)
    })
  })

  const copyVersion = async () => {
    if (copy.pending) return

    setCopy({ pending: true, copied: false, forceCopied: false })

    await (platform.writeClipboardText?.(versionLabel()) ?? navigator.clipboard.writeText(versionLabel()))
      .then(() => setCopy({ copied: true, forceCopied: true }))
      .catch(() =>
        showToast({
          variant: "error",
          title: language.t("settings.about.copyVersionFailed"),
        }),
      )
      .finally(() => setCopy("pending", false))
  }

  const showNotices = async () => {
    // The license texts load only when someone reads them.
    const loaded = await import("./notices/dialog").catch(() => undefined)

    if (!loaded) {
      showToast({ variant: "error", title: language.t("settings.about.notices.loadFailed") })

      return
    }

    void dialog.show(() => <loaded.default />)
  }

  return (
    <div class="settings-about-content" data-active={props.active}>
      <div class="flex items-center gap-3">
        <Mark class="size-10 shrink-0" />
        <Wordmark muted={false} fade={false} class="h-7 w-auto text-v2-text-text-strong" />
      </div>
      <div class="settings-about-intro">
        <div class="settings-about-version-line">
          <Tooltip
            value={language.t(copy.copied ? "common.copied" : "ui.message.copy")}
            placement="top"
            forceOpen={copy.forceCopied ? true : undefined}
          >
            <button
              type="button"
              class="settings-about-version"
              disabled={copy.pending}
              aria-label={language.t(copy.copied ? "common.copied" : "ui.message.copy")}
              onClick={() => void copyVersion()}
            >
              <span>
                <bdi dir="ltr">{versionLabel()}</bdi>
              </span>
            </button>
          </Tooltip>
        </div>
        <p>{text().description}</p>
        <p>{text().local}</p>
        <p>{text().data(home() ?? "~/.markov")}</p>
      </div>

      <div class="settings-about-details">
        <p>
          <ExternalLink href={DOCS}>{text().docs}</ExternalLink>
          {" · "}
          <ExternalLink href={SOURCE}>{text().source}</ExternalLink>
        </p>
        <p>
          <ExternalLink href={ENGINE}>
            {text().engine} <bdi dir="ltr">{engine()}</bdi>
          </ExternalLink>
        </p>
        <p class="settings-about-faint">{text().attribution}</p>
        <p>
          <button type="button" class="settings-about-link" onClick={() => void showNotices()}>
            {language.t("settings.about.notices.title")}
          </button>
        </p>
      </div>

      <div class="settings-about-copyright">
        <p>{text().copyright}</p>
      </div>
    </div>
  )
}
