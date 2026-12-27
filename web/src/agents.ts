import type { Agent, AgentBoundaries, AgentPolicy, Message, Principal, Task } from './types'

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

export interface BoundaryPillOptions {
  outputTokenPolicy?: 'request_enforced' | 'native_provider_configuration'
  executionMode?: Agent['execution_mode']
  hasOpenCodeBridge?: boolean
}

export function isProviderManagedTokenPolicy(opts?: BoundaryPillOptions): boolean {
  if (!opts) return false
  if (opts.outputTokenPolicy === 'native_provider_configuration') return true
  if (opts.outputTokenPolicy === 'request_enforced') return false
  return (
    opts.executionMode === 'opencode' ||
    opts.executionMode === 'acp' ||
    Boolean(opts.hasOpenCodeBridge)
  )
}

export function hasActiveSessionBridge(agent?: Pick<Agent, 'session_bridges'> | null): boolean {
  return Boolean((agent?.session_bridges ?? []).some((bridge) => bridge.status === 'active'))
}

/** Concise, honest boundary pills shown on agent cards, WorkspaceOrg popovers, and approval panels. */
export function boundaryPills(
  boundaries?: AgentBoundaries | null,
  opts?: BoundaryPillOptions,
): string[] {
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
    if (isProviderManagedTokenPolicy(opts)) {
      pills.push(
        `Provider-managed (configured ceiling: ${boundaries.max_output_tokens} tok; not request-enforced)`,
      )
    } else {
      pills.push(`Max ${boundaries.max_output_tokens} tok`)
    }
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

export const formatBoundaryPills = boundaryPills

export function hasCustomBoundaries(boundaries?: AgentBoundaries | null): boolean {
  return boundaryPills(boundaries).length > 0 || Boolean(boundaries?.scope_note)
}

/** Whether `agent`'s current policy auto-accepts shared analysis from `userId`. */
export function autoAcceptsFor(
  agent: Pick<Agent, 'policy' | 'owner_id' | 'session_bridges'>,
  userId: string,
): boolean {
  if (hasActiveSessionBridge(agent) && agent.owner_id !== userId) return false
  if (agent.policy === 'auto') return true
  if (agent.policy === 'owner_only') return agent.owner_id === userId
  return false
}

/** Honest, plain-language label for an agent's effective acceptance policy. */
export function policyLabel(
  agent: Pick<Agent, 'policy' | 'execution_mode' | 'session_bridges'>,
): string {
  const hasBridge = hasActiveSessionBridge(agent)
  if (hasBridge && agent.policy === 'auto') {
    return 'Owner approval required for teammates (live session connected)'
  }
  if (hasBridge && agent.policy === 'owner_only') {
    return 'Automatic for owner; approval for teammates (live session connected)'
  }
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

export const effectiveAcceptanceLabel = policyLabel

/** Concise policy label for compact agent cards and popovers. */
export function shortPolicyLabel(policy?: AgentPolicy, hasBridge = false): string {
  if (hasBridge && policy !== 'manual') {
    return 'Live session · owner approval for teammates'
  }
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
 * - amber: manual / owner approval required for the viewer, boundary restrictions, or runner auth/profile action needed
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
    const allowedOps = agent.boundaries?.allowed_operations
    if (allowedOps && allowedOps.length > 0) {
      const validForMode =
        agent.execution_mode === 'acp'
          ? allowedOps.some((op) => op === 'acp_read' || op === 'acp_execute')
          : agent.execution_mode === 'hosted'
            ? allowedOps.includes('analyze')
            : allowedOps.some((op) => op === 'analyze' || op === 'experiment')
      if (!validForMode) {
        return {
          tone: 'amber',
          shortLabel: 'Restricted',
          label: 'Operations restricted by agent boundaries',
        }
      }
    }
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
  const hasBridge = hasActiveSessionBridge(agent)
  if (policy === 'manual') {
    return {
      tone: 'amber',
      shortLabel: 'Manual approval',
      label: hasBridge
        ? 'Live session connected · manual approval required'
        : 'Ready · manual approval',
    }
  }
  if (hasBridge && ownerId && ownerId !== currentUserId) {
    return {
      tone: 'amber',
      shortLabel: 'Approval needed',
      label: 'Live session connected · owner approval required',
    }
  }
  if (policy === 'owner_only' && ownerId && ownerId !== currentUserId) {
    return {
      tone: 'amber',
      shortLabel: 'Approval needed',
      label: 'Ready · owner approval for teammates',
    }
  }
  return {
    tone: 'green',
    shortLabel: hasBridge ? 'Live session' : 'Ready',
    label: hasBridge ? 'Live session connected · ready for owner' : 'Ready for work',
  }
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
  const allowedOps = agent.boundaries?.allowed_operations
  if (agent.execution_mode === 'hosted') {
    if (allowedOps && allowedOps.length > 0 && !allowedOps.includes('analyze')) {
      return {
        eligible: false,
        route: 'unavailable',
        reason: 'This agent’s boundaries disallow analysis operations.',
      }
    }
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
    const acpReadAllowed = !allowedOps || allowedOps.length === 0 || allowedOps.includes('acp_read')
    const acpExecAllowed =
      !allowedOps || allowedOps.length === 0 || allowedOps.includes('acp_execute')
    const activeAcp = agent.runners.filter(
      (runner) => runner.status === 'active' && runner.adapter === 'acp',
    )
    const readyDefaultReadRunners = activeAcp.filter((runner) =>
      (runner.acp_profiles ?? []).some(
        (profile) =>
          profile.operation === 'acp_read' && profile.default_read && profile.status === 'ready',
      ),
    )
    if (acpReadAllowed && readyDefaultReadRunners.length === 1) {
      return { eligible: true, route: 'inline_analysis', kind: 'analysis' }
    }
    const allProfiles = activeAcp.flatMap((runner) => runner.acp_profiles ?? [])
    if (
      acpReadAllowed &&
      allProfiles.some((profile) => profile.operation === 'acp_read' && profile.status === 'ready')
    ) {
      return { eligible: true, route: 'modal_analysis', kind: 'analysis' }
    }
    if (
      acpExecAllowed &&
      allProfiles.some(
        (profile) => profile.operation === 'acp_execute' && profile.status === 'ready',
      )
    ) {
      return { eligible: true, route: 'modal_experiment', kind: 'experiment' }
    }
    if (!acpReadAllowed && !acpExecAllowed) {
      return {
        eligible: false,
        route: 'unavailable',
        reason: 'This agent’s boundaries disallow ACP read and execute operations.',
      }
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
      reason: 'This ACP agent has no ready profile allowed by its boundaries yet.',
    }
  }
  if (canAnalyze(agent)) {
    return { eligible: true, route: 'inline_analysis', kind: 'analysis' }
  }
  if (canRunExperiment(agent)) {
    return { eligible: true, route: 'modal_experiment', kind: 'experiment' }
  }
  if (allowedOps && allowedOps.length > 0 && !allowedOps.includes('analyze')) {
    return {
      eligible: false,
      route: 'unavailable',
      reason:
        'This agent’s boundaries disallow analysis operations (and no allowed recipes are enrolled).',
    }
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

/** Whether an agent has at least one active experiment-capable runner allowed by its boundaries. */
export function canRunExperiment(agent: Agent): boolean {
  if (agent.paused) return false
  const allowedOps = agent.boundaries?.allowed_operations
  if (allowedOps && allowedOps.length > 0) {
    const needed = agent.execution_mode === 'acp' ? 'acp_execute' : 'experiment'
    if (!allowedOps.includes(needed)) return false
  }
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

/**
 * Whether a task waiting on owner approval (`status === 'approval_required'`) has an expired
 * approval. Returns `false` for already-approved queued tasks so they stay distinct.
 */
export function isTaskApprovalExpired(
  task:
    | {
        status: string
        approval?: { expires_at: number } | null
        readiness?: { code: string; checked_at?: number | null } | null
      }
    | null
    | undefined,
  nowMs = Date.now(),
): boolean {
  if (!task || task.status !== 'approval_required') return false
  if (task.readiness?.code === 'approval_expired') return true
  if (task.approval) {
    if (
      typeof task.readiness?.checked_at === 'number' &&
      Number.isFinite(task.readiness.checked_at)
    ) {
      return task.approval.expires_at <= task.readiness.checked_at
    }
    return task.approval.expires_at * 1000 <= nowMs
  }
  return false
}
