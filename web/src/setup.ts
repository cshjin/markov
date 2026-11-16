import { useQuery } from '@tanstack/react-query'
import { api } from './api'
import { useApp } from './context'
import type { Agent, Runner } from './types'

/** Setup progress computed by the server from recorded state (GET /projects/{id}/onboarding). */
export interface Onboarding {
  steps: {
    terminal: { done: boolean; clients: { name: string; expires_at: number }[] }
    study: { done: boolean; workspace_id: string | null; figure_id: string | null }
    ask: { done: boolean }
    team: { done: boolean; members: number; can_invite: boolean }
  }
  done: number
  total: number
}

export const nextStep = (progress: Onboarding) =>
  !progress.steps.terminal.done
    ? 'Connect your terminal'
    : !progress.steps.study.done
      ? 'Run a study from your machine'
      : !progress.steps.ask.done
        ? 'Ask an agent about the evidence'
        : 'Bring in a colleague'

export function useOnboarding(enabled = true) {
  const { projectId } = useApp()
  return useQuery({
    queryKey: ['onboarding', projectId],
    queryFn: () => api<Onboarding>(`/projects/${projectId}/onboarding`),
    enabled: enabled && !!projectId,
    // Poll only while something is left to do.
    refetchInterval: (query) =>
      query.state.data && query.state.data.done === query.state.data.total ? false : 5000,
  })
}

/** Context for the commands on Get started; it never marks a step done. */
export function useSetupContext() {
  const { me, project } = useApp()
  const mine = project?.agents.filter((agent) => agent.owner_id === me.user.id) ?? []
  const analyst: Agent | undefined =
    mine.find((agent) => agent.execution_mode === 'hosted' && !agent.paused) ??
    project?.agents.find((agent) => agent.execution_mode === 'hosted' && !agent.paused)
  // The research example's one-shot runner is not "your own compute".
  const runners: (Runner & { agent: Agent })[] = mine
    .filter((agent) => agent.execution_mode === 'connector')
    .flatMap((agent) => agent.runners.map((runner) => ({ ...runner, agent })))
    .filter((runner) => runner.adapter !== 'science')
  return { analyst, runners }
}
