import type { Agent, AgentPolicy, Principal, Task } from './types'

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

/** Concise policy label for compact agent cards and popovers. */
export function shortPolicyLabel(policy?: AgentPolicy): string {
  if (policy === 'auto') return 'Automatic'
  if (policy === 'owner_only') return 'Owner only'
  return 'Manual'
}

/** Human-readable execution mode label for compact agent cards and popovers. */
export function executionModeLabel(mode: Agent['execution_mode']): string {
  if (mode === 'hosted') return 'Hosted'
  if (mode === 'acp') return 'ACP'
  if (mode === 'opencode') return 'OpenCode'
  return 'Connector'
}

/** Honest model or profile display string for an agent card/popover. */
export function agentModelLabel(agent: Agent): string {
  if (agent.execution_mode === 'hosted') {
    if (agent.model_profile && agent.model_profile_available === false) {
      return `${agent.model_profile} (unavailable)`
    }
    if (agent.model_provider === 'mock') {
      return agent.model_profile
        ? `${agent.model_profile_label ?? agent.model_profile} (mock)`
        : 'Deterministic mock adapter'
    }
    if (agent.model_profile_label && agent.model && agent.model_profile_label !== agent.model) {
      return `${agent.model_profile_label} (${agent.model})`
    }
    return agent.model_profile_label ?? agent.model ?? agent.model_profile ?? 'Server default'
  }
  if (agent.execution_mode === 'acp') {
    const profileNames = Array.from(
      new Set(
        agent.runners
          .filter((runner) => runner.status === 'active' && runner.adapter === 'acp')
          .flatMap((runner) => (runner.acp_profiles ?? []).map((profile) => profile.name)),
      ),
    )
    return profileNames.length ? profileNames.join(', ') : 'Configured on ACP runner'
  }
  return 'Configured on runner'
}

export interface AgentReadinessInfo {
  tone: 'green' | 'blue' | 'amber' | 'grey'
  shortLabel: string
  label: string
}

/**
 * Live readiness summary for an authorized agent inside an exploration.
 * Dot colours follow one clear mapping:
 * - grey: paused or offline
 * - blue: actively running a task in this exploration
 * - amber: manual / owner approval required for the viewer, or runner auth/profile action needed
 * - green: ready for work
 */
export function agentReadiness(
  principal: Principal,
  agent: Agent | undefined,
  tasks: Task[],
  currentUserId: string,
): AgentReadinessInfo {
  if (principal.paused || agent?.paused) {
    return { tone: 'grey', shortLabel: 'Paused', label: 'Paused' }
  }
  const runningHere = tasks.some(
    (task) =>
      task.agent_id === principal.id &&
      (task.status === 'running' || task.status === 'cancellation_requested'),
  )
  if (runningHere) {
    return { tone: 'blue', shortLabel: 'Running', label: 'Running in this exploration' }
  }
  if (agent) {
    if (agent.execution_mode === 'hosted' && !hasAvailableModelProfile(agent)) {
      return {
        tone: 'amber',
        shortLabel: 'Profile unavailable',
        label: 'Model profile unavailable on server',
      }
    }
    if (agent.execution_mode !== 'hosted') {
      const onlineRunners = agent.runners.filter((runner) => runner.online)
      if (!onlineRunners.length) {
        return { tone: 'grey', shortLabel: 'Offline', label: 'Offline · waiting for a runner' }
      }
      if (agent.execution_mode === 'acp') {
        const onlineProfiles = onlineRunners
          .filter((runner) => runner.adapter === 'acp')
          .flatMap((runner) => runner.acp_profiles ?? [])
        if (!onlineProfiles.some((profile) => profile.status === 'ready')) {
          if (onlineProfiles.some((profile) => profile.status === 'auth_required')) {
            return {
              tone: 'amber',
              shortLabel: 'Auth needed',
              label: 'Sign-in required on ACP runner',
            }
          }
          if (onlineProfiles.some((profile) => profile.status === 'changed')) {
            return {
              tone: 'amber',
              shortLabel: 'Re-enroll needed',
              label: 'ACP profile changed · re-enroll',
            }
          }
          return { tone: 'grey', shortLabel: 'Offline', label: 'Waiting for a ready ACP profile' }
        }
      }
    }
  }
  const policy = agent?.policy ?? principal.policy
  const ownerId = agent?.owner_id ?? principal.owner_id ?? ''
  if (policy === 'manual') {
    return { tone: 'amber', shortLabel: 'Manual approval', label: 'Ready · manual approval' }
  }
  if (policy === 'owner_only' && ownerId && ownerId !== currentUserId) {
    return {
      tone: 'amber',
      shortLabel: 'Approval needed',
      label: 'Ready · owner approval for teammates',
    }
  }
  return { tone: 'green', shortLabel: 'Ready', label: 'Ready for work' }
}

/** Matches server-side MENTION handle syntax while ignoring email addresses. */
const MENTION_HANDLE_RE = /(?:^|[^\w@])@([a-z][a-z0-9_-]{1,31})(?![\w-])/gi

/** Return unique lowercased `@handle` tokens mentioned in `text`, in order of appearance. */
export function extractMentionedHandles(text: string): string[] {
  const seen = new Set<string>()
  const handles: string[] = []
  for (const match of text.matchAll(MENTION_HANDLE_RE)) {
    const handle = match[1].toLowerCase()
    if (!seen.has(handle)) {
      seen.add(handle)
      handles.push(handle)
    }
  }
  return handles
}

/**
 * Return unique authorized, non-paused agent principals referenced either by `@handle` in `body`
 * or in `recipients` (preserving mention order first).
 */
export function findMentionedAgents(
  body: string,
  principals: Principal[],
  recipients?: { kind: string; id: string }[],
): Principal[] {
  const activeAgents = principals.filter((p) => p.kind === 'agent' && !p.paused)
  const byHandle = new Map(activeAgents.map((agent) => [agent.handle.toLowerCase(), agent]))
  const byId = new Map(activeAgents.map((agent) => [agent.id, agent]))
  const seen = new Set<string>()
  const matched: Principal[] = []
  for (const handle of extractMentionedHandles(body)) {
    const agent = byHandle.get(handle)
    if (agent && !seen.has(agent.id)) {
      seen.add(agent.id)
      matched.push(agent)
    }
  }
  for (const recipient of recipients ?? []) {
    if (recipient.kind !== 'agent') continue
    const agent = byId.get(recipient.id)
    if (agent && !seen.has(agent.id)) {
      seen.add(agent.id)
      matched.push(agent)
    }
  }
  return matched
}

/** Derive a concise, clean request title from a discussion message body. */
export function deriveRequestTitle(body: string): string {
  const stripped = body
    .trim()
    .replace(/^(?:@[a-z][a-z0-9_-]{1,31}[\s,:\-—]*)+/i, '')
    .trim()
  const firstLine = (stripped || body.trim())
    .split(/\r?\n/)
    .map((line) => line.trim())
    .find(Boolean)
  if (!firstLine) return 'Follow up on discussion message'
  if (firstLine.length <= 96) return firstLine
  const clipped = firstLine
    .slice(0, 96)
    .replace(/\s+\S*$/, '')
    .trim()
  return `${clipped || firstLine.slice(0, 95)}…`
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

/** Whether an agent has at least one active experiment-capable runner (recipe or acp_execute). */
export function canRunExperiment(agent: Agent): boolean {
  if (agent.paused) return false
  const active = agent.runners.filter((runner) => runner.status === 'active')
  if (agent.execution_mode === 'acp') {
    return active.some(
      (runner) =>
        runner.adapter === 'acp' &&
        (runner.acp_profiles ?? []).some((profile) => profile.operation === 'acp_execute'),
    )
  }
  return active.some((runner) => runner.recipes.length > 0)
}
