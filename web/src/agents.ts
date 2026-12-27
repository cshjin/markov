import type { Agent, AgentPolicy, Message, Principal, Task } from './types'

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
 * - grey: paused, offline, or loading metadata
 * - blue: actively running a task in this exploration
 * - amber: manual / owner approval required for the viewer, or runner auth/profile action needed
 * - green: ready for work
 */
export function agentReadiness(
  principal: Principal,
  agent: Agent | undefined,
  tasks: Task[],
  currentUserId: string,
  agentsLoading = false,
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
  if (agentsLoading && !agent) {
    return { tone: 'grey', shortLabel: 'Loading…', label: 'Loading agent capabilities…' }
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

export type AgentRequestRoute =
  | {
      eligible: true
      /**
       * - `inline_analysis`: safe to switch into the inline Discussion composer directly
       * - `modal_analysis`: requires NewRequestModal so an explicit ACP runner/profile can be chosen
       * - `modal_experiment`: requires NewRequestModal with `kind='experiment'` (recipe / acp_execute only)
       */
      route: 'inline_analysis' | 'modal_analysis' | 'modal_experiment'
      kind: 'analysis' | 'experiment'
    }
  | {
      eligible: false
      route: 'unavailable'
      reason: string
    }

/**
 * Single source of truth for agent request eligibility and routing used identically by
 * WorkspaceOrg, Discussion composer mention assist, inline target filtering, and posted-message promotion.
 */
export function resolveAgentRequestRoute(
  principal: Principal,
  agent: Agent | undefined,
  options: {
    agentsLoading: boolean
    hasCheckpoint: boolean
    isArchived: boolean
  },
): AgentRequestRoute {
  if (options.isArchived) {
    return { eligible: false, route: 'unavailable', reason: 'This exploration is archived.' }
  }
  if (!options.hasCheckpoint) {
    return {
      eligible: false,
      route: 'unavailable',
      reason: 'Publish a checkpoint before starting an agent work request.',
    }
  }
  if (principal.paused || agent?.paused) {
    return { eligible: false, route: 'unavailable', reason: 'This agent is paused.' }
  }
  if (options.agentsLoading && !agent) {
    return { eligible: false, route: 'unavailable', reason: 'Loading agent capabilities…' }
  }
  if (!agent) {
    return {
      eligible: false,
      route: 'unavailable',
      reason: 'Agent configuration is currently unavailable.',
    }
  }
  if (agent.execution_mode === 'hosted') {
    if (!hasAvailableModelProfile(agent)) {
      return {
        eligible: false,
        route: 'unavailable',
        reason: 'This agent’s configured model profile is unavailable on this server.',
      }
    }
    return { eligible: true, route: 'inline_analysis', kind: 'analysis' }
  }
  if (agent.execution_mode === 'acp') {
    const activeAcp = agent.runners.filter(
      (runner) => runner.status === 'active' && runner.adapter === 'acp',
    )
    const readyDefaultReadRunners = activeAcp.filter((runner) =>
      (runner.acp_profiles ?? []).some(
        (profile) =>
          profile.operation === 'acp_read' && profile.default_read && profile.status === 'ready',
      ),
    )
    if (readyDefaultReadRunners.length === 1) {
      return { eligible: true, route: 'inline_analysis', kind: 'analysis' }
    }
    const allProfiles = activeAcp.flatMap((runner) => runner.acp_profiles ?? [])
    if (
      allProfiles.some((profile) => profile.operation === 'acp_read' && profile.status === 'ready')
    ) {
      return { eligible: true, route: 'modal_analysis', kind: 'analysis' }
    }
    if (
      allProfiles.some(
        (profile) => profile.operation === 'acp_execute' && profile.status === 'ready',
      )
    ) {
      return { eligible: true, route: 'modal_experiment', kind: 'experiment' }
    }
    if (allProfiles.some((profile) => profile.status === 'auth_required')) {
      return {
        eligible: false,
        route: 'unavailable',
        reason: 'Sign-in is required on this ACP runner before starting work.',
      }
    }
    if (allProfiles.some((profile) => profile.status === 'changed')) {
      return {
        eligible: false,
        route: 'unavailable',
        reason: 'This ACP profile changed and must be re-enrolled before starting work.',
      }
    }
    return {
      eligible: false,
      route: 'unavailable',
      reason: 'This ACP agent has no ready profile enrolled yet.',
    }
  }
  if (canAnalyze(agent)) {
    return { eligible: true, route: 'inline_analysis', kind: 'analysis' }
  }
  if (canRunExperiment(agent)) {
    return { eligible: true, route: 'modal_experiment', kind: 'experiment' }
  }
  return {
    eligible: false,
    route: 'unavailable',
    reason:
      'This agent’s active runners only compute and have no enrolled recipes or analysis mode.',
  }
}

/**
 * Mirrors server-side `MENTION = re.compile(r"(?<![\w@])@([a-z][a-z0-9_-]{1,31})\b")`
 * in `src/markov/collaboration.py`: strictly case-sensitive lowercase handles with
 * Unicode-aware word boundaries so frontend assist never diverges from server recipients.
 */
const MENTION_HANDLE_RE = /(?<![\p{L}\p{N}_@])@([a-z][a-z0-9_-]{1,31})(?![\p{L}\p{N}_-])/gu

/** Return unique case-sensitive `@handle` tokens mentioned in `text`, in order of appearance. */
export function extractMentionedHandles(text: string): string[] {
  const seen = new Set<string>()
  const handles: string[] = []
  for (const match of text.matchAll(MENTION_HANDLE_RE)) {
    const handle = match[1]
    if (!seen.has(handle)) {
      seen.add(handle)
      handles.push(handle)
    }
  }
  return handles
}

/**
 * Return unique authorized, non-paused agent principals referenced by exact lowercase `@handle`
 * in composer draft `body` (in order of appearance).
 */
export function findMentionedAgents(body: string, principals: Principal[]): Principal[] {
  const activeAgents = principals.filter((p) => p.kind === 'agent' && !p.paused)
  const byHandle = new Map(activeAgents.map((agent) => [agent.handle, agent]))
  const seen = new Set<string>()
  const matched: Principal[] = []
  for (const handle of extractMentionedHandles(body)) {
    const agent = byHandle.get(handle)
    if (agent && !seen.has(agent.id)) {
      seen.add(agent.id)
      matched.push(agent)
    }
  }
  return matched
}

/**
 * Return authorized, non-paused agent principals for a posted human discussion message,
 * trusting authoritative server-resolved `message.recipients` (ordered by appearance in `message.body`).
 */
export function findPostedMessageAgents(
  message: Pick<Message, 'body' | 'recipients'>,
  principals: Principal[],
): Principal[] {
  const activeAgents = principals.filter((p) => p.kind === 'agent' && !p.paused)
  const byId = new Map(activeAgents.map((agent) => [agent.id, agent]))
  const recipientAgents: Principal[] = []
  const seen = new Set<string>()
  for (const recipient of message.recipients ?? []) {
    if (recipient.kind !== 'agent') continue
    const agent = byId.get(recipient.id)
    if (agent && !seen.has(agent.id)) {
      seen.add(agent.id)
      recipientAgents.push(agent)
    }
  }
  if (!recipientAgents.length) return []
  const bodyOrder = extractMentionedHandles(message.body)
  return recipientAgents.sort((a, b) => {
    const ia = bodyOrder.indexOf(a.handle)
    const ib = bodyOrder.indexOf(b.handle)
    if (ia === -1 && ib === -1) return 0
    if (ia === -1) return 1
    if (ib === -1) return -1
    return ia - ib
  })
}

/** Derive a concise, guaranteed non-empty request title from a message or composer body. */
export function deriveRequestTitle(body: string): string {
  const stripped = body
    .trim()
    .replace(/^(?:@[a-z][a-z0-9_-]{1,31}[\s,:\-—]*)+/, '')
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
        (runner.acp_profiles ?? []).some(
          (profile) => profile.operation === 'acp_execute' && profile.status === 'ready',
        ),
    )
  }
  return active.some((runner) => runner.recipes.length > 0)
}
