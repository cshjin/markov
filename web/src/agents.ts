import type { Agent, AgentBoundaries } from './types'

export const DEFAULT_AGENT_BOUNDARIES: AgentBoundaries = {
  allowed_operations: null,
  max_output_tokens: null,
  max_runtime_seconds: null,
  allow_secondary_seats: true,
  allow_section_edits: true,
  allow_standing_requests: true,
  allow_external_network: false,
  allowed_paths: null,
  scope_note: null,
}

/** Concise, honest boundary pills shown on agent cards and approval panels. */
export function boundaryPills(boundaries?: AgentBoundaries | null): string[] {
  if (!boundaries) return []
  const pills: string[] = []
  if (boundaries.allowed_operations && boundaries.allowed_operations.length > 0) {
    if (
      boundaries.allowed_operations.length === 1 &&
      boundaries.allowed_operations[0] === 'analyze'
    ) {
      pills.push('Analysis only')
    } else {
      pills.push(`Ops: ${boundaries.allowed_operations.join(', ')}`)
    }
  }
  if (boundaries.max_output_tokens != null) {
    pills.push(`Max ${boundaries.max_output_tokens} tok`)
  }
  if (boundaries.max_runtime_seconds != null) {
    pills.push(`Max ${boundaries.max_runtime_seconds}s`)
  }
  if (boundaries.allow_secondary_seats === false) {
    pills.push('No secondary seats')
  }
  if (boundaries.allow_section_edits === false) {
    pills.push('No section edits')
  }
  if (boundaries.allow_standing_requests === false) {
    pills.push('No standing rules')
  }
  if (boundaries.allow_external_network === true) {
    pills.push('External network allowed')
  }
  if (boundaries.allowed_paths && boundaries.allowed_paths.length > 0) {
    const shown = boundaries.allowed_paths.slice(0, 2).join(', ')
    const extra =
      boundaries.allowed_paths.length > 2 ? ` +${boundaries.allowed_paths.length - 2}` : ''
    pills.push(`Paths: ${shown}${extra}`)
  }
  return pills
}

export function hasCustomBoundaries(boundaries?: AgentBoundaries | null): boolean {
  return boundaryPills(boundaries).length > 0 || Boolean(boundaries?.scope_note)
}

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
  const allowedOps = agent.boundaries?.allowed_operations
  if (allowedOps && allowedOps.length > 0) {
    const needed = agent.execution_mode === 'acp' ? 'acp_read' : 'analyze'
    if (!allowedOps.includes(needed)) return false
  }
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
