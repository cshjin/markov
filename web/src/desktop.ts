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
const RUNE_RPC_TIMEOUT_MS = 45_000
const BRIDGE_POLL_INTERVAL_MS = 25
const BRIDGE_POLL_MAX_ATTEMPTS = 40

const runePending = new Map<
  string,
  { resolve(value: unknown): void; reject(error: Error): void; timer: number }
>()
const runeListeners = new Set<() => void>()
const readyListeners = new Set<() => void>()
let runeSequence = 0
let runeReady = false
let runeEventInstalled = false
let bridgePollTimer: number | null = null
let bridgePollAttempts = 0

function notifyReadyListeners() {
  readyListeners.forEach((listener) => listener())
}

function hasRuneHost(): boolean {
  return (
    typeof window !== 'undefined' &&
    Boolean((window as WindowWithDesktop).opencode?.postMessage)
  )
}

function stopBridgePoll() {
  if (bridgePollTimer !== null && typeof window !== 'undefined') {
    window.clearInterval(bridgePollTimer)
    bridgePollTimer = null
  }
}

function startBridgePoll() {
  if (typeof window === 'undefined' || hasRuneHost() || bridgePollTimer !== null) return
  bridgePollAttempts = 0
  bridgePollTimer = window.setInterval(() => {
    bridgePollAttempts += 1
    if (hasRuneHost()) {
      runeReady = true
      stopBridgePoll()
      notifyReadyListeners()
      runeListeners.forEach((listener) => listener())
    } else if (bridgePollAttempts >= BRIDGE_POLL_MAX_ATTEMPTS) {
      stopBridgePoll()
    }
  }, BRIDGE_POLL_INTERVAL_MS)
}

function dispatchRune(message: RuneEnvelope) {
  if (message.channel === runeReadyEvent || message.method === 'ready') {
    runeReady = true
    if (hasRuneHost()) {
      stopBridgePoll()
      notifyReadyListeners()
      runeListeners.forEach((listener) => listener())
    } else {
      // Rune's CDP BRIDGE_INSTALL_JS may run shortly after the initial markov:ready event.
      startBridgePoll()
      notifyReadyListeners()
    }
    return
  }
  if (message.channel === runeChangedChannel || message.method === 'changed') {
    if (hasRuneHost()) {
      runeReady = true
      notifyReadyListeners()
    }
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
  const onReadySignal = () => {
    runeReady = true
    if (hasRuneHost()) {
      stopBridgePoll()
      notifyReadyListeners()
      runeListeners.forEach((listener) => listener())
    } else {
      startBridgePoll()
      notifyReadyListeners()
    }
  }
  window.addEventListener(runeReadyEvent, onReadySignal)
  window.addEventListener('opencode:ready', onReadySignal)
  if ((window as WindowWithDesktop).__markovDesktopReady === true || hasRuneHost()) {
    runeReady = true
  }
}

installRuneListener()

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
    }, RUNE_RPC_TIMEOUT_MS)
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
export const desktop: Bridge | undefined =
  typeof window !== 'undefined' ? (window as WindowWithDesktop).markovDesktop : undefined
const runeBridge = makeRuneBridge()

export function desktopAvailable(): boolean {
  return Boolean(desktop || hasRuneHost() || runeReady)
}

export function useDesktopBridge(): Bridge | undefined {
  const [bridge, setBridge] = useState<Bridge | undefined>(() =>
    desktop ? desktop : hasRuneHost() ? runeBridge : undefined,
  )
  useEffect(() => {
    if (desktop) {
      setBridge(desktop)
      return
    }
    installRuneListener()
    const refresh = () => {
      if (hasRuneHost()) {
        runeReady = true
        stopBridgePoll()
        setBridge(runeBridge)
      } else if (runeReady) {
        startBridgePoll()
      }
    }
    readyListeners.add(refresh)
    refresh()
    return () => {
      readyListeners.delete(refresh)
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
