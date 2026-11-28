// Preload for the embedded MarkovStudio workspace. It exposes only narrow, scoped requests to the
// desktop: the main process checks that the caller is its own embed and applies that embed's location.
import { contextBridge, ipcRenderer } from "electron"

type Attachment = {
  readonly workspace: string
  readonly kind: "exploration" | "checkpoint" | "artifact" | "task" | "publication"
  readonly target: string
  readonly label: string
}

type DesktopRequest =
  | { readonly method: "context" }
  | { readonly method: "link"; readonly workspace: string }
  | { readonly method: "attach"; readonly item: Attachment }
  | { readonly method: "runAgent"; readonly agent: string; readonly project: string }
  | { readonly method: "stopAgent"; readonly agent: string }
  | { readonly method: "openExternal"; readonly url: string }

const call = (request: DesktopRequest) => ipcRenderer.invoke("markovstudio:desktop", request)

contextBridge.exposeInMainWorld("markovDesktop", {
  version: 1,
  context: () => call({ method: "context" }),
  link: (workspace: string) => call({ method: "link", workspace }),
  attach: (item: Attachment) => call({ method: "attach", item }),
  runAgent: (agent: string, project: string) => call({ method: "runAgent", agent, project }),
  stopAgent: (agent: string) => call({ method: "stopAgent", agent }),
  openExternal: (url: string) => call({ method: "openExternal", url }),
  onChange: (listener: () => void) => {
    const handler = () => listener()

    ipcRenderer.on("markovstudio:changed", handler)

    return () => {
      ipcRenderer.removeListener("markovstudio:changed", handler)
    }
  },
})
