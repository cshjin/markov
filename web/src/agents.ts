import type { Agent } from './types'

/**
 * Whether an agent can take a shared-context analysis request (see runner_matches_task).
 * Hosted agents always can. A connector agent without an active runner can too: the
 * request waits for its owner to start one. An agent whose active runners only compute
 * (science or Slurm) or only run recipes cannot answer questions.
 */
export function canAnalyze(agent: Agent): boolean {
  if (agent.paused) return false
  if (agent.execution_mode === 'hosted') return true
  const active = agent.runners.filter((runner) => runner.status === 'active')
  return !active.length || active.some((runner) => runner.capabilities.includes('analyze'))
}
