import { useQuery } from '@tanstack/react-query'
import { api } from './api'
import { useApp } from './context'
import type { Agent, Runner, Workspace } from './types'

export interface ApiToken {
  id: string
  name: string
  expires_at: number
  created_at: number
}

// The exploration created by `markov studio example` (src/markov/research_example.py).
const EXAMPLE_TITLE = 'Numerical convergence'

export interface SetupState {
  ready: boolean
  /** Active CLI/MCP credentials of the signed-in person. */
  tokens: ApiToken[]
  example?: Workspace
  /** A hosted analysis identity that can answer questions about shared evidence. */
  analyst?: Agent
  asked: boolean
  collaborators: number
  runners: (Runner & { agent: Agent })[]
  completed: { terminal: boolean; example: boolean; ask: boolean; team: boolean }
  done: number
  total: number
}

/** Setup progress derived only from state the server reports; nothing is assumed. */
export function useSetup(): SetupState {
  const { me, project } = useApp()
  const tokens = useQuery({
    queryKey: ['tokens'],
    queryFn: () => api<ApiToken[]>('/auth/tokens'),
    refetchInterval: 10000,
  })
  const now = Date.now() / 1000
  const active = (tokens.data ?? []).filter((token) => token.expires_at > now)
  const example = project?.workspaces.find((w) => w.title.startsWith(EXAMPLE_TITLE))
  const mine = project?.agents.filter((agent) => agent.owner_id === me.user.id) ?? []
  const analyst =
    mine.find((agent) => agent.execution_mode === 'hosted' && !agent.paused) ??
    project?.agents.find((agent) => agent.execution_mode === 'hosted' && !agent.paused)
  const completed = {
    terminal: active.length > 0,
    example: !!example,
    ask: project?.tasks.some((task) => task.requester_id === me.user.id) ?? false,
    team: (project?.members.length ?? 0) > 1,
  }
  const done = Object.values(completed).filter(Boolean).length
  return {
    ready: !!project && !tokens.isPending,
    tokens: active,
    example,
    analyst,
    asked: completed.ask,
    collaborators: project?.members.length ?? 0,
    runners: mine
      .filter((agent) => agent.execution_mode === 'connector')
      .flatMap((agent) => agent.runners.map((runner) => ({ ...runner, agent }))),
    completed,
    done,
    total: Object.keys(completed).length,
  }
}
