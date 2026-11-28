import type { Agent } from './types'

/**
 * Whether an agent can take a shared-context analysis request (see runner_matches_task).
 * Hosted agents always can. Requests to an opencode agent run natively, so only its
 * opencode runners can claim them; other agents need an openai runner. An agent without
 * an active runner can be asked too: the request waits for its owner to start one. An
 * agent whose active runners only compute (science, Slurm) or run recipes cannot answer.
 */
export function canAnalyze(agent: Agent): boolean {
  if (agent.paused) return false
  if (agent.execution_mode === 'hosted') return true
  const active = agent.runners.filter((runner) => runner.status === 'active')
  const native = agent.execution_mode === 'opencode'
  return (
    !active.length ||
    active.some(
      (runner) =>
        runner.capabilities.includes('analyze') && (runner.adapter === 'opencode') === native,
    )
  )
}
