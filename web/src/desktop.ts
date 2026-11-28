import { useEffect, useState } from 'react'

/** What MarkovStudio reports to its embedded workspace: the location and the session its window shows. */
export type DesktopContext = {
  location?: { id: string; kind: 'personal' | 'team'; name: string }
  runtime: string
  /** Null when agent work runs on this computer. */
  runtimeName: string | null
  session: { title: string; workspace: string | null } | null
  jobs: { id: string; agent: string; status: string; task?: string; error?: string }[]
}

export type DesktopAttachment = {
  workspace: string
  kind: 'exploration' | 'checkpoint' | 'artifact' | 'task' | 'publication'
  target: string
  label: string
}

type Bridge = {
  version: 1
  context(): Promise<DesktopContext>
  link(workspace: string): Promise<void>
  attach(item: DesktopAttachment): Promise<void>
  runAgent(agent: string, project: string): Promise<null>
  stopAgent(agent: string): Promise<void>
  openExternal(url: string): Promise<null>
  onChange(listener: () => void): () => void
}

/** Present only inside MarkovStudio, whose preload exposes this narrow bridge. */
export const desktop: Bridge | undefined = (window as unknown as { markovDesktop?: Bridge })
  .markovDesktop

export function useDesktop(): DesktopContext | undefined {
  const [context, setContext] = useState<DesktopContext>()
  useEffect(() => {
    if (!desktop) return
    let active = true
    const load = () =>
      void desktop!
        .context()
        .then((value) => {
          if (active) setContext(value)
        })
        .catch(() => undefined)
    load()
    const stop = desktop.onChange(load)
    return () => {
      active = false
      stop()
    }
  }, [])
  return context
}

/** Electron prefixes errors thrown across its IPC; show the stable code. */
export function desktopError(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error)
  return message.replace(/^Error invoking remote method '[^']+': (?:\w*Error: )?/, '')
}
