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

type RuneEnvelope = {
  channel?: string
  id?: string
  method?: string
  payload?: unknown
  ok?: boolean
  data?: unknown
  error?: string
}

type RuneHost = {
  postMessage?: (payload: unknown) => void
}

type WindowWithDesktop = Window & {
  markovDesktop?: Bridge
  opencode?: RuneHost
  __markovDesktopReady?: boolean
}

const runeChannel = 'markovstudio:desktop'
const runeReplyChannel = 'markovstudio:desktop:reply'
const runeChangedChannel = 'markovstudio:desktop:changed'
const runeReadyEvent = 'markov:ready'
const runePending = new Map<
  string,
  { resolve(value: unknown): void; reject(error: Error): void; timer: number }
>()
const runeListeners = new Set<() => void>()
let runeSequence = 0
let runeReady = false
let runeEventInstalled = false

function dispatchRune(message: RuneEnvelope) {
  if (message.channel === runeReadyEvent || message.method === 'ready') {
    runeReady = true
    runeListeners.forEach((listener) => listener())
    return
  }
  if (message.channel === runeChangedChannel || message.method === 'changed') {
    runeListeners.forEach((listener) => listener())
    return
  }
  if (message.channel !== runeReplyChannel || typeof message.id !== 'string') return
  const pending = runePending.get(message.id)
  if (!pending) return
  window.clearTimeout(pending.timer)
  runePending.delete(message.id)
  if (message.ok === false) pending.reject(new Error(message.error || 'Desktop request failed.'))
  else pending.resolve(message.data)
}

function installRuneListener() {
  if (runeEventInstalled || typeof window === 'undefined') return
  runeEventInstalled = true
  window.addEventListener('opencode:message', (event) => {
    const detail = (event as CustomEvent<unknown>).detail
    if (detail && typeof detail === 'object') dispatchRune(detail as RuneEnvelope)
  })
  window.addEventListener('message', (event) => {
    if (event.source === window && event.data && typeof event.data === 'object') {
      dispatchRune(event.data as RuneEnvelope)
    }
  })
  if ((window as WindowWithDesktop).__markovDesktopReady === true) runeReady = true
}

function runeCall<T>(method: string, payload?: unknown): Promise<T> {
  installRuneListener()
  const host = (window as WindowWithDesktop).opencode
  if (!host || typeof host.postMessage !== 'function') {
    return Promise.reject(new Error('MarkovStudio Rune bridge is not ready.'))
  }
  const id = `ms-${Date.now().toString(36)}-${(++runeSequence).toString(36)}`
  return new Promise<T>((resolve, reject) => {
    const timer = window.setTimeout(() => {
      runePending.delete(id)
      reject(new Error('MarkovStudio request timed out.'))
    }, 15_000)
    runePending.set(id, { resolve: (value) => resolve(value as T), reject, timer })
    try {
      host.postMessage!({ channel: runeChannel, id, method, payload })
    } catch (error) {
      window.clearTimeout(timer)
      runePending.delete(id)
      reject(error instanceof Error ? error : new Error(String(error)))
    }
  })
}

function makeRuneBridge(): Bridge {
  return {
    version: 1,
    context: () => runeCall<DesktopContext>('context'),
    link: (workspace) => runeCall<void>('link', { workspace }),
    attach: (item) => runeCall<void>('attach', item),
    runAgent: (agent, project) => runeCall<null>('runAgent', { agent, project }),
    stopAgent: (agent) => runeCall<void>('stopAgent', { agent }),
    openExternal: (url) => runeCall<null>('openExternal', { url }),
    onChange(listener) {
      installRuneListener()
      runeListeners.add(listener)
      return () => runeListeners.delete(listener)
    },
  }
}

/** Synchronous Electron compatibility; Rune availability is asynchronous and exposed via hooks. */
export const desktop: Bridge | undefined = (window as WindowWithDesktop).markovDesktop
const runeBridge = makeRuneBridge()

export function desktopAvailable(): boolean {
  return Boolean(desktop || runeReady || (window as WindowWithDesktop).opencode?.postMessage)
}

export function useDesktopBridge(): Bridge | undefined {
  const [bridge, setBridge] = useState<Bridge | undefined>(() => desktop)
  useEffect(() => {
    if (desktop) {
      setBridge(desktop)
      return
    }
    installRuneListener()
    const refresh = () => {
      const available = Boolean((window as WindowWithDesktop).opencode?.postMessage)
      if (available) {
        runeReady = true
        setBridge(runeBridge)
      }
    }
    runeListeners.add(refresh)
    window.addEventListener(runeReadyEvent, refresh)
    window.addEventListener('opencode:ready', refresh)
    window.addEventListener('message', refresh)
    window.addEventListener('opencode:message', refresh)
    refresh()
    return () => {
      runeListeners.delete(refresh)
      window.removeEventListener(runeReadyEvent, refresh)
      window.removeEventListener('opencode:ready', refresh)
      window.removeEventListener('message', refresh)
      window.removeEventListener('opencode:message', refresh)
    }
  }, [])
  return bridge
}

export function useDesktop(): DesktopContext | undefined {
  const bridge = useDesktopBridge()
  const [context, setContext] = useState<DesktopContext>()
  useEffect(() => {
    if (!bridge) return
    let active = true
    const load = () =>
      void bridge
        .context()
        .then((value) => {
          if (active) setContext(value)
        })
        .catch(() => undefined)
    load()
    const stop = bridge.onChange(load)
    return () => {
      active = false
      stop()
    }
  }, [bridge])
  return context
}

/** Electron prefixes errors thrown across its IPC; show the stable code. */
export function desktopError(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error)
  return message.replace(/^Error invoking remote method '[^']+': (?:\w*Error: )?/, '')
}
