interface AppService {
  RegisterMarkovEmbedAuth(origin: string, token: string): string
  ClearMarkovEmbedAuth(handle?: string): boolean
}

interface EmbedCreateOptions {
  allowedOrigin?: string
  originAuthRef?: string
}

interface MarkovLocationInfo {
  id: string
  kind: "personal" | "team"
  name: string
  status: string
  url: string | null
  persistentAuth?: boolean
  runtime?: string
  runtimeName?: string | null
  user?: { id: string; handle?: string; name?: string } | null
}

interface MarkovCallResult {
  ok: boolean
  value?: any
  error?: string
}

interface MarkovPendingDeviceInfo {
  connectionId: string | null
  name: string
  userCode: string
  verificationUri: string
  expiresAt: number
}

interface MarkovBridgeContract {
  locations: {
    personal: MarkovLocationInfo
    connections: MarkovLocationInfo[]
    selected: string
  }
  context: {
    engineVersion: string
    location: MarkovLocationInfo
    workspaceUrl: string | null
    runtime: string
    runtimeName: string | null
    user: { id: string; handle?: string; name?: string } | null
    session: { title: string; workspace: string | null } | null
    jobs: any[]
    workers: any[]
    outbox: any[]
    bindings: Array<{ nativeSession: string; connection: string; workspace: string }>
    credentialStorage: string
    memoryAuth: boolean
    pendingDevice: MarkovPendingDeviceInfo | null
  }
  localError: string | null
  results: Record<string, MarkovCallResult>
  request(kind: string, payload?: any): string
}

interface ContractsService {
  Use(id: "markovstudio.bridge"): Live<MarkovBridgeContract>
}
