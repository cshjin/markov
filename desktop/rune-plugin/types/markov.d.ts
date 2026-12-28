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
  runtime?: string
  runtimeName?: string | null
  user?: { id: string; handle?: string; name?: string } | null
}

interface MarkovCallResult {
  ok: boolean
  value?: any
  error?: string
}

interface MarkovBridgeContract {
  locations: {
    personal: MarkovLocationInfo
    connections: MarkovLocationInfo[]
    selected: string
  }
  context: {
    location: MarkovLocationInfo
    workspaceUrl: string | null
    runtime: string
    runtimeName: string | null
    user: { id: string; handle?: string; name?: string } | null
    session: { title: string; workspace: string | null } | null
    jobs: any[]
    workers: any[]
    outbox: any[]
    credentialStorage: string
  }
  localError: string | null
  results: Record<string, MarkovCallResult>
  request(kind: string, payload?: any): string
  revokeEmbedAuths(): boolean
}

interface ContractsService {
  Use(id: "markovstudio.bridge"): Live<MarkovBridgeContract>
}
