import type { Agent } from './types'

/** Whether `agent`'s current policy auto-accepts shared analysis from `userId`. */
export function autoAcceptsFor(agent: Pick<Agent, 'policy' | 'owner_id'>, userId: string): boolean {
  if (agent.policy === 'auto') return true
  if (agent.policy === 'owner_only') return agent.owner_id === userId
  return false
}

/** Honest, plain-language label for an agent's acceptance policy. */
export function policyLabel(agent: Pick<Agent, 'policy' | 'execution_mode'>): string {
  if (agent.policy === 'auto') {
    return agent.execution_mode === 'acp'
      ? 'Auto-accept acp_read (acp_execute asks)'
      : 'Automatic for project members'
  }
  if (agent.policy === 'owner_only') {
    return agent.execution_mode === 'acp'
      ? 'Automatic for owner (acp_read); approval for teammates'
      : 'Automatic for owner; approval for teammates'
  }
  return 'Manual approval for every request'
}

/** Whether a hosted agent's bound model profile is currently available on this server. */
export function hasAvailableModelProfile(
  agent: Pick<Agent, 'execution_mode' | 'model_profile' | 'model_profile_available'>,
): boolean {
  return (
    agent.execution_mode !== 'hosted' ||
    !agent.model_profile ||
    agent.model_profile_available !== false
  )
}

/**
 * Whether an agent can take an analysis request (see runner_matches_task).
 * Hosted agents can when their bound model profile is available. Requests to an opencode agent run natively, so only its
 * opencode runners can claim them; ACP agents use acp runners with an acp_read profile;
 * other agents need an openai runner. An agent without an active runner can be asked
 * too (or shown with its ACP profile state). An agent whose active runners only compute
 * (science, Slurm) or run recipes cannot answer.
 */
export function canAnalyze(agent: Agent): boolean {
  if (agent.paused) return false
  if (agent.execution_mode === 'hosted') return hasAvailableModelProfile(agent)
  const active = agent.runners.filter((runner) => runner.status === 'active')
  if (agent.execution_mode === 'acp') {
    return (
      !active.length ||
      active.some(
        (runner) =>
          runner.adapter === 'acp' &&
          (runner.acp_profiles ?? []).some((profile) => profile.operation === 'acp_read'),
      )
    )
  }
  const native = agent.execution_mode === 'opencode'
  return (
    !active.length ||
    active.some(
      (runner) =>
        runner.capabilities.includes('analyze') && (runner.adapter === 'opencode') === native,
    )
  )
}
