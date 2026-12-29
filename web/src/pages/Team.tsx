import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { HANDLE_PATTERN } from '../patterns'
import { onTabKey } from '../tabs'
import {
  AlertTriangle,
  ArrowRight,
  BarChart3,
  BookOpen,
  Bot,
  Check,
  CheckCircle2,
  ClipboardList,
  Code2,
  Cpu,
  ExternalLink,
  KeyRound,
  Laptop,
  Link2,
  LockKeyhole,
  MessageSquare,
  Network,
  Pause,
  Play,
  Plus,
  Settings2,
  ShieldAlert,
  ShieldCheck,
  Terminal,
  Trash2,
  Unplug,
  UserPlus,
  Users,
} from 'lucide-react'
import { api, fullDate, patch, personName, post, timeAgo } from '../api'
import { AgentSkillsDialog, SkillChips } from './Skills'
import {
  Avatar,
  Badge,
  Button,
  CopyButton,
  Dialog,
  Empty,
  ErrorState,
  Field,
  Form,
  IconButton,
  Loading,
  SectionHeading,
} from '../components'
import { useAction } from '../hooks'
import { useApp } from '../context'
import { AgentRuntime } from '../DesktopActions'
import { useDesktopBridge } from '../desktop'
import {
  DEFAULT_AGENT_BOUNDARIES,
  boundaryPills,
  hasCustomBoundaries,
  policyLabel,
} from '../agents'
import type {
  Agent,
  AgentAudit,
  AgentAuditEntry,
  AgentBoundaries,
  AgentOperation,
  AgentPolicy,
  AgentSuspendReceipt,
  ProjectKillSwitchReceipt,
  PublicConfig,
  Runner,
  SessionBridge,
  SlackLinkCodeResponse,
  SlackManifestResponse,
  SlackStatus,
} from '../types'

export function TeamPage() {
  const { project, projectId, me, openNewProject } = useApp()
  const navigate = useNavigate()
  const [invite, setInvite] = useState(false)
  const [newAgent, setNewAgent] = useState(false)
  const [editing, setEditing] = useState<Agent | undefined>()
  const [connecting, setConnecting] = useState<{ agent?: Agent } | null>(null)
  const [skillsFor, setSkillsFor] = useState<Agent | undefined>()
  const [auditFor, setAuditFor] = useState<Agent | undefined>()
  const [suspending, setSuspending] = useState<Agent | undefined>()
  const [killSwitchOpen, setKillSwitchOpen] = useState(false)
  const pause = useAction(
    (agent: Agent) => patch(`/agents/${agent.id}`, { paused: !agent.paused }),
    undefined,
    'Agent delegation updated.',
  )
  const revoke = useAction(
    (runner: Runner) => post(`/runners/${runner.id}/revoke`),
    undefined,
    'Runner revoked. Future platform access is blocked.',
  )
  const disconnectBridge = useAction(
    (bridge: SessionBridge) => post(`/session-bridges/${bridge.id}/disconnect`),
    undefined,
    'Live session disconnected.',
  )
  if (!projectId)
    return (
      <Empty
        icon={Users}
        title="A team needs a shared project."
        action={
          <Button icon={Plus} onClick={openNewProject}>
            Create a project
          </Button>
        }
      >
        Then invite people and connect their agents.
      </Empty>
    )
  if (!project) return <Loading />
  const myMembership = project.members.find((m) => m.id === me.user.id)
  const isOwner = project.project.owner_id === me.user.id || myMembership?.role === 'owner'
  const isProjectOrTeamOwner = isOwner || project.team.owner_id === me.user.id
  return (
    <div className="page team-page">
      <div className="page-heading">
        <div>
          <h1>People &amp; agents</h1>
          <p>
            Everyone in this project and the agents they own. An agent keeps the same identity
            whichever model or machine does its work.
          </p>
        </div>
        <div className="team-heading-actions">
          <Button variant="secondary" icon={BarChart3} onClick={() => navigate('/outcomes')}>
            Outcomes
          </Button>
          {isOwner && (
            <Button icon={UserPlus} onClick={() => setInvite(true)}>
              Invite a teammate
            </Button>
          )}
          {isProjectOrTeamOwner && (
            <Button variant="danger" icon={ShieldAlert} onClick={() => setKillSwitchOpen(true)}>
              Emergency stop
            </Button>
          )}
        </div>
      </div>
      <section className="section-block">
        <SectionHeading title="Your team" count={project.members.length} />
        <div className="member-grid">
          {project.members.map((member) => (
            <article className="panel member-card" key={member.id}>
              <Avatar name={member.name} size="large" />
              <div>
                <h3>
                  {member.name}
                  {member.id === me.user.id && <Badge>you</Badge>}
                </h3>
                <p>@{member.handle}</p>
                <span className="member-role">
                  {member.role === 'owner' ? <ShieldCheck size={13} /> : <Users size={13} />}
                  {member.role === 'owner' ? 'Project owner' : 'Collaborator'}
                </span>
              </div>
              <div className="member-agent-count">
                <Bot size={17} />
                <span>{project.agents.filter((a) => a.owner_id === member.id).length}</span>
              </div>
            </article>
          ))}
        </div>
      </section>
      <section className="section-block">
        <SectionHeading
          title="Connected agents"
          count={project.agents.length}
          action={
            <div className="section-heading-actions">
              <Button
                variant="secondary"
                icon={Link2}
                onClick={() => setConnecting({ agent: undefined })}
              >
                Connect existing session / runner
              </Button>
              <Button variant="secondary" icon={Plus} onClick={() => setNewAgent(true)}>
                Add your agent
              </Button>
            </div>
          }
        />
        <div className="agent-grid">
          {project.agents.map((agent) => {
            const owned = agent.owner_id === me.user.id
            const canSuspend = owned || isProjectOrTeamOwner
            const onlineRunners = agent.runners.filter((r) => r.online)
            const onlineAcpProfiles =
              agent.execution_mode === 'acp'
                ? onlineRunners
                    .filter((r) => r.adapter === 'acp')
                    .flatMap((r) => r.acp_profiles ?? [])
                : []
            const online =
              agent.execution_mode === 'acp'
                ? onlineAcpProfiles.some((profile) => profile.status === 'ready')
                : onlineRunners.length > 0
            const connectionLabel = agent.paused
              ? 'Paused'
              : online
                ? 'Ready for work'
                : agent.execution_mode === 'acp' &&
                    onlineAcpProfiles.some((profile) => profile.status === 'auth_required')
                  ? 'Sign-in required on runner'
                  : agent.execution_mode === 'acp' &&
                      onlineAcpProfiles.some((profile) => profile.status === 'changed')
                    ? 'Profile changed · re-enroll'
                    : 'Waiting for a runner'
            const taskCount = project.tasks.filter(
              (t) =>
                t.agent_id === agent.id &&
                ['running', 'queued', 'approval_required'].includes(t.status),
            ).length
            const activeBridges = (agent.session_bridges ?? []).filter(
              (bridge) => bridge.status === 'active',
            )
            const pills = boundaryPills(agent.boundaries, {
              executionMode: agent.execution_mode,
              hasOpenCodeBridge: activeBridges.some((bridge) => bridge.runtime_kind === 'opencode'),
            })
            return (
              <article className="panel agent-card" key={agent.id}>
                <div className="agent-card-header">
                  <Avatar agent name={agent.name} size="large" />
                  <div>
                    <h3>{agent.name}</h3>
                    <span>@{agent.handle}</span>
                  </div>
                  {owned && (
                    <IconButton
                      icon={Settings2}
                      label={`Configure ${agent.name}`}
                      onClick={() => setEditing(agent)}
                    />
                  )}
                </div>
                {agent.tagline && <p className="agent-tagline">{agent.tagline}</p>}
                <p className="agent-description">
                  {agent.description || 'A personal agent with a shared collaboration identity.'}
                </p>
                {!!agent.capabilities?.length && (
                  <div className="agent-capabilities">
                    {agent.capabilities.map((capability) => (
                      <span key={capability}>{capability}</span>
                    ))}
                  </div>
                )}
                <SkillChips skills={agent.skills} />
                <div className="agent-card-badges">
                  <span className={`agent-connection ${!agent.paused && online ? 'online' : ''}`}>
                    <span className="status-dot" />
                    {connectionLabel}
                  </span>
                  <Badge>
                    {agent.execution_mode === 'hosted'
                      ? 'Shared-context runtime'
                      : agent.execution_mode === 'opencode'
                        ? 'MarkovStudio runtime'
                        : agent.execution_mode === 'acp'
                          ? 'ACP coding agent'
                          : 'Own connector'}
                  </Badge>
                  {agent.execution_mode === 'hosted' && agent.model_profile && (
                    <Badge tone={agent.model_profile_available === false ? 'amber' : 'blue'}>
                      {agent.model_profile_available === false
                        ? `profile: ${agent.model_profile} (unavailable)`
                        : `profile: ${agent.model_profile}`}
                    </Badge>
                  )}
                </div>
                {pills.length > 0 && (
                  <div className="agent-boundary-pills" aria-label="Agent boundaries">
                    {pills.map((pill) => (
                      <Badge key={pill} tone="blue">
                        {pill}
                      </Badge>
                    ))}
                  </div>
                )}
                {agent.boundaries?.scope_note && (
                  <p className="agent-scope-note">
                    <strong>Scope:</strong> {agent.boundaries.scope_note}
                  </p>
                )}
                {activeBridges.length > 0 && (
                  <div className="agent-session-bridges" aria-label="Linked live sessions">
                    {activeBridges.map((bridge) => (
                      <div className="session-bridge-row" key={bridge.id}>
                        <span className="runner-dot online" />
                        <div>
                          <b>
                            Live {bridge.runtime_kind} session · {bridge.session_title}
                          </b>
                          <small>
                            {bridge.context_sharing_default === 'owner_approved_excerpt'
                              ? 'Owner-approved excerpt option'
                              : 'Shared checkpoint default'}{' '}
                            · seen {timeAgo(bridge.last_seen)}
                          </small>
                        </div>
                        {owned && (
                          <Button
                            variant="ghost"
                            icon={Unplug}
                            loading={disconnectBridge.isPending}
                            onClick={() => disconnectBridge.mutate(bridge)}
                          >
                            Disconnect
                          </Button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
                <dl className="agent-properties">
                  <dt>Belongs to</dt>
                  <dd>
                    <Avatar name={personName(agent.owner_id, project.members)} size="small" />
                    {personName(agent.owner_id, project.members)}
                  </dd>
                  <dt>Delegation</dt>
                  <dd>{policyLabel(agent)}</dd>
                  <dt>Model</dt>
                  <dd>
                    {agent.execution_mode === 'hosted'
                      ? agent.model_profile && agent.model_profile_available === false
                        ? `Profile “${agent.model_profile}” unavailable on this server`
                        : agent.model_provider === 'mock'
                          ? agent.model_profile
                            ? `${agent.model_profile_label ?? agent.model} (mock)`
                            : 'Deterministic mock adapter'
                          : agent.model_profile_label && agent.model_profile_label !== agent.model
                            ? `${agent.model_profile_label} (${agent.model})`
                            : (agent.model ?? 'Configured on the server')
                      : 'Configured on the runner'}
                  </dd>
                  <dt>Open handoffs</dt>
                  <dd>{taskCount}</dd>
                  <dt>History</dt>
                  <dd>
                    {agent.stats
                      ? `${agent.stats.succeeded} completed · ${agent.stats.accepted} accepted`
                      : 'Not yet available'}
                  </dd>
                </dl>
                {agent.runners.length > 0 && (
                  <div className="agent-runners">
                    {agent.runners.map((runner) => (
                      <div key={runner.id}>
                        <span className={runner.online ? 'runner-dot online' : 'runner-dot'} />
                        <div>
                          <b>{runner.name}</b>
                          <small>
                            {runner.platform} · {runner.profile.replaceAll('_', ' ')} ·{' '}
                            {runner.status === 'revoked'
                              ? 'revoked'
                              : runner.online
                                ? 'online'
                                : `last seen ${timeAgo(runner.last_seen)}`}
                            {runner.adapter === 'acp' && runner.acp_profiles?.length
                              ? ` · profiles: ${runner.acp_profiles
                                  .map((p) => `${p.name} (${p.operation}, ${p.status})`)
                                  .join(', ')}`
                              : ''}
                          </small>
                        </div>
                        {owned && runner.adapter !== 'hosted' && runner.status !== 'revoked' && (
                          <IconButton
                            icon={Unplug}
                            label={`Revoke ${runner.name}`}
                            onClick={() => revoke.mutate(runner)}
                          />
                        )}
                      </div>
                    ))}
                  </div>
                )}
                {owned && agent.execution_mode === 'opencode' && (
                  <AgentRuntime agent={agent.id} project={project.project.id} />
                )}
                <div className="agent-card-footer">
                  <Button
                    variant="secondary"
                    icon={ClipboardList}
                    onClick={() => setAuditFor(agent)}
                  >
                    Audit
                  </Button>
                  {owned && (
                    <>
                      <Button
                        variant="secondary"
                        icon={Terminal}
                        onClick={() => setConnecting({ agent })}
                      >
                        Connect session / runner
                      </Button>
                      <Button
                        variant="ghost"
                        icon={agent.paused ? Play : Pause}
                        loading={pause.isPending}
                        onClick={() => pause.mutate(agent)}
                      >
                        {agent.paused ? 'Resume' : 'Pause'}
                      </Button>
                      <Button variant="ghost" icon={BookOpen} onClick={() => setSkillsFor(agent)}>
                        Skills
                      </Button>
                    </>
                  )}
                  {canSuspend && (
                    <Button
                      variant="danger"
                      icon={AlertTriangle}
                      onClick={() => setSuspending(agent)}
                    >
                      Suspend
                    </Button>
                  )}
                </div>
              </article>
            )
          })}
          <button className="add-agent-card" onClick={() => setNewAgent(true)}>
            <span>
              <Bot size={29} strokeWidth={1.4} />
              <Plus size={13} />
            </span>
            <h3>Your tools, with a shared identity.</h3>
            <p>Use a hosted, shared-context agent, or connect a runner in your own environment.</p>
            <b>
              Add your agent
              <ArrowRight size={15} />
            </b>
          </button>
        </div>
      </section>
      <section className="section-block">
        <SlackAccountPanel />
      </section>
      <div className="identity-note">
        <Network size={23} />
        <div>
          <h3>An identity is more than a running process.</h3>
          <p>
            Change your model, move machines, or restart a session. The agent's identity, assigned
            work, and shared history remain connected.
          </p>
        </div>
      </div>
      {invite && <InviteModal onClose={() => setInvite(false)} />}
      {(newAgent || editing) && (
        <AgentModal
          existing={editing}
          onClose={() => {
            setNewAgent(false)
            setEditing(undefined)
          }}
        />
      )}
      {connecting && (
        <ConnectRunnerModal
          initialAgent={connecting.agent}
          ownedAgents={project.agents.filter((a) => a.owner_id === me.user.id)}
          onClose={() => setConnecting(null)}
        />
      )}
      {skillsFor && <AgentSkillsDialog agent={skillsFor} onClose={() => setSkillsFor(undefined)} />}
      {auditFor && <AgentAuditDialog agent={auditFor} onClose={() => setAuditFor(undefined)} />}
      {suspending && (
        <SuspendAgentDialog
          agent={suspending}
          onClose={() => setSuspending(undefined)}
          onOpenAudit={(target) => {
            setSuspending(undefined)
            setAuditFor(target)
          }}
        />
      )}
      {killSwitchOpen && (
        <ProjectKillSwitchDialog
          projectId={project.project.id}
          projectName={project.project.name}
          onClose={() => setKillSwitchOpen(false)}
        />
      )}
    </div>
  )
}

function auditKindTone(kind: string): string {
  if (kind === 'agent.suspended' || kind === 'project.kill_switch_activated') {
    return 'red'
  }
  if (kind.includes('failed') || kind.includes('revoked') || kind.includes('reconcil')) {
    return 'amber'
  }
  if (kind.includes('completed') || kind.includes('approved') || kind.includes('enrolled')) {
    return 'sage'
  }
  if (kind.includes('approval') || kind.includes('standing_request')) {
    return 'blue'
  }
  return 'neutral'
}

const GOVERNANCE_DETAIL_LABELS: readonly [string, string][] = [
  ['paused_agents', 'Agents paused'],
  ['revoked_runners', 'Runners revoked'],
]

function GovernanceAuditDetails({ entry }: { entry: AgentAuditEntry }) {
  const details = entry.details ?? {}
  const reason = typeof details.reason === 'string' && details.reason ? details.reason : null
  const counts = GOVERNANCE_DETAIL_LABELS.filter(([key]) => typeof details[key] === 'number').map(
    ([key, label]) => ({ key, label, value: details[key] as number }),
  )
  return (
    <div className="audit-governance-box">
      <div className="audit-governance-title">
        <ShieldAlert size={14} aria-hidden="true" />
        <span>
          {entry.kind === 'project.kill_switch_activated'
            ? 'Project emergency kill switch activated'
            : 'Instant agent suspension'}
        </span>
      </div>
      {reason && (
        <p className="audit-governance-reason">
          <strong>Reason:</strong> {reason}
        </p>
      )}
      {counts.length > 0 && (
        <ul className="audit-governance-counts">
          {counts.map((item) => (
            <li key={item.key}>
              <span>{item.label}:</span> <strong>{item.value}</strong>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

function SuspendAgentDialog({
  agent,
  onClose,
  onOpenAudit,
}: {
  agent: Agent
  onClose: () => void
  onOpenAudit: (agent: Agent) => void
}) {
  const [reason, setReason] = useState('')
  const [revokeRunners, setRevokeRunners] = useState(true)
  const [cancelActiveTasks, setCancelActiveTasks] = useState(true)
  const [pauseStandingRequests, setPauseStandingRequests] = useState(true)
  const suspend = useAction(
    () =>
      post<AgentSuspendReceipt>(`/agents/${agent.id}/suspend`, {
        reason: reason.trim(),
        revoke_runners: revokeRunners,
        cancel_active_tasks: cancelActiveTasks,
        pause_standing_requests: pauseStandingRequests,
      }),
    undefined,
    `Suspended @${agent.handle}.`,
  )
  const receipt = suspend.data

  return (
    <Dialog
      title={receipt ? `Suspended ${agent.name}` : `Suspend ${agent.name}`}
      description={`@${agent.handle} · Instant audited agent suspension.`}
      onClose={onClose}
    >
      {receipt ? (
        <div className="kill-switch-receipt" role="status">
          <div className="danger-callout">
            <ShieldAlert size={20} aria-hidden="true" />
            <div>
              <strong>@{agent.handle} is now paused and audited.</strong>
              <p>Reason recorded: {receipt.reason}</p>
            </div>
          </div>
          <dl className="kill-switch-receipt-grid" aria-label="Agent suspension receipt">
            <div>
              <dt>Runners revoked</dt>
              <dd>{receipt.revoked_runners}</dd>
            </div>
            <div>
              <dt>Tasks cancelled</dt>
              <dd>{receipt.cancelled_tasks}</dd>
            </div>
            <div>
              <dt>Running stops requested</dt>
              <dd>{receipt.cancellation_requested_tasks}</dd>
            </div>
            <div>
              <dt>Standing requests paused</dt>
              <dd>{receipt.paused_standing_requests}</dd>
            </div>
          </dl>
          <p className="field-hint">
            Audit event <code className="mono">{receipt.event_id}</code> recorded in the project
            history. Task and standing-request counts reflect explorations you can open. Running
            attempts keep their lease state until acknowledged or reconciled, and any
            already-submitted external HPC/facility jobs (such as Slurm) may keep running on the
            external scheduler until cancelled there or reconciled by their owner.
          </p>
          <div className="dialog-actions">
            <Button
              variant="secondary"
              icon={ClipboardList}
              onClick={() => onOpenAudit(receipt.agent)}
            >
              View audit timeline
            </Button>
            <Button onClick={onClose}>Done</Button>
          </div>
        </div>
      ) : (
        <Form
          onSubmit={(e) => {
            e.preventDefault()
            if (!reason.trim()) return
            suspend.mutate()
          }}
        >
          <div className="danger-callout">
            <AlertTriangle size={20} aria-hidden="true" />
            <div>
              <strong>This immediately stops @{agent.handle} in one audited transaction:</strong>
              <ul>
                <li>Pauses @{agent.handle} so it cannot accept or claim new work.</li>
                <li>
                  Revokes all non-revoked external runner credentials (active or paused) and
                  invalidates pending enrollment tokens.
                </li>
                <li>
                  Immediately cancels queued and awaiting-approval tasks naming @{agent.handle} (as
                  lead or collaboration seat, resolving pending approvals), and requests
                  cancellation on running tasks without deleting attempts.
                </li>
                <li>
                  Pauses active standing requests in this project that name @{agent.handle} (as
                  target, challenger, gap-finder, or roundtable).
                </li>
                <li>
                  Already-submitted external HPC/facility jobs (such as Slurm jobs) may continue
                  running on the external scheduler and require facility-side cancellation or manual
                  owner reconciliation.
                </li>
              </ul>
            </div>
          </div>
          <fieldset className="kill-switch-options">
            <legend>Actions to perform</legend>
            <label className="checkbox-line">
              <input
                type="checkbox"
                checked={revokeRunners}
                onChange={(e) => setRevokeRunners(e.target.checked)}
              />
              <span>Revoke active runner credentials and pending enrollments</span>
            </label>
            <label className="checkbox-line">
              <input
                type="checkbox"
                checked={cancelActiveTasks}
                onChange={(e) => setCancelActiveTasks(e.target.checked)}
              />
              <span>Cancel queued / awaiting-approval tasks and request stop on running work</span>
            </label>
            <label className="checkbox-line">
              <input
                type="checkbox"
                checked={pauseStandingRequests}
                onChange={(e) => setPauseStandingRequests(e.target.checked)}
              />
              <span>Pause active standing requests naming @{agent.handle}</span>
            </label>
          </fieldset>
          <Field
            label="Audit reason"
            hint="Required (1–500 characters). Recorded in the agent's audit timeline; secrets are redacted."
          >
            <textarea
              autoFocus
              required
              rows={3}
              maxLength={500}
              placeholder="Explain why this agent is being suspended…"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </Field>
          <div className="dialog-actions">
            <Button variant="secondary" type="button" onClick={onClose}>
              Cancel
            </Button>
            <Button
              variant="danger"
              type="submit"
              icon={AlertTriangle}
              loading={suspend.isPending}
              disabled={!reason.trim()}
            >
              Suspend agent
            </Button>
          </div>
        </Form>
      )}
    </Dialog>
  )
}

function ProjectKillSwitchDialog({
  projectId,
  projectName,
  onClose,
}: {
  projectId: string
  projectName: string
  onClose: () => void
}) {
  const [reason, setReason] = useState('')
  const [revokeRunners, setRevokeRunners] = useState(true)
  const [cancelActiveTasks, setCancelActiveTasks] = useState(true)
  const [pauseStandingRequests, setPauseStandingRequests] = useState(true)
  const [pausePairings, setPausePairings] = useState(true)
  const activate = useAction(
    () =>
      post<ProjectKillSwitchReceipt>(`/projects/${projectId}/kill-switch`, {
        reason: reason.trim(),
        revoke_runners: revokeRunners,
        cancel_active_tasks: cancelActiveTasks,
        pause_standing_requests: pauseStandingRequests,
        pause_pairings: pausePairings,
      }),
    undefined,
    'Project emergency stop activated.',
  )
  const receipt = activate.data

  return (
    <Dialog
      title={receipt ? 'Emergency stop activated' : 'Project emergency stop'}
      description={`${projectName} · Project-wide audited kill switch.`}
      onClose={onClose}
    >
      {receipt ? (
        <div className="kill-switch-receipt" role="status">
          <div className="danger-callout">
            <ShieldAlert size={20} aria-hidden="true" />
            <div>
              <strong>All selected automation in {projectName} has been halted.</strong>
              <p>Reason recorded: {receipt.reason}</p>
            </div>
          </div>
          <dl className="kill-switch-receipt-grid" aria-label="Emergency stop receipt">
            <div>
              <dt>Agents paused</dt>
              <dd>{receipt.paused_agents}</dd>
            </div>
            <div>
              <dt>Runners revoked</dt>
              <dd>{receipt.revoked_runners}</dd>
            </div>
            <div>
              <dt>Tasks cancelled</dt>
              <dd>{receipt.cancelled_tasks}</dd>
            </div>
            <div>
              <dt>Running stops requested</dt>
              <dd>{receipt.cancellation_requested_tasks}</dd>
            </div>
            <div>
              <dt>Standing requests paused</dt>
              <dd>{receipt.paused_standing_requests}</dd>
            </div>
            <div>
              <dt>Pairings paused</dt>
              <dd>{receipt.paused_pairings}</dd>
            </div>
          </dl>
          <p className="field-hint">
            Audit event <code className="mono">{receipt.event_id}</code> recorded for the project.
            Exploration counts reflect explorations you can open. Owners must explicitly resume
            agents, re-enroll runners, or resume standing requests and pairings when ready, and
            already-submitted external HPC/facility jobs (such as Slurm) may continue running on the
            external scheduler until cancelled there or manually reconciled.
          </p>
          <div className="dialog-actions">
            <Button onClick={onClose}>Done</Button>
          </div>
        </div>
      ) : (
        <Form
          onSubmit={(e) => {
            e.preventDefault()
            if (!reason.trim()) return
            activate.mutate()
          }}
        >
          <div className="danger-callout">
            <ShieldAlert size={20} aria-hidden="true" />
            <div>
              <strong>
                This immediately halts every agent and active automation in {projectName}:
              </strong>
              <ul>
                <li>Pauses every agent identity in this project.</li>
                <li>
                  Revokes all non-revoked external runner credentials (active or paused) and
                  invalidates pending enrollments.
                </li>
                <li>
                  Cancels queued and awaiting-approval tasks (resolving pending approvals), and
                  requests cancellation on running tasks without deleting attempts.
                </li>
                <li>
                  Pauses all active standing requests across every exploration in the project.
                </li>
                <li>
                  Pauses all active MarkovStudio working-copy pairings and any active campaigns
                  bound to them.
                </li>
                <li>
                  Already-submitted external HPC/facility jobs (such as Slurm jobs) may continue
                  running on the external scheduler and require facility-side cancellation or manual
                  owner reconciliation.
                </li>
              </ul>
            </div>
          </div>
          <fieldset className="kill-switch-options">
            <legend>Emergency stop scope</legend>
            <label className="checkbox-line">
              <input
                type="checkbox"
                checked={revokeRunners}
                onChange={(e) => setRevokeRunners(e.target.checked)}
              />
              <span>Revoke all active runner credentials and pending enrollments</span>
            </label>
            <label className="checkbox-line">
              <input
                type="checkbox"
                checked={cancelActiveTasks}
                onChange={(e) => setCancelActiveTasks(e.target.checked)}
              />
              <span>Cancel queued / awaiting-approval tasks and request stop on running work</span>
            </label>
            <label className="checkbox-line">
              <input
                type="checkbox"
                checked={pauseStandingRequests}
                onChange={(e) => setPauseStandingRequests(e.target.checked)}
              />
              <span>Pause all active standing requests in this project</span>
            </label>
            <label className="checkbox-line">
              <input
                type="checkbox"
                checked={pausePairings}
                onChange={(e) => setPausePairings(e.target.checked)}
              />
              <span>Pause all active working-copy pairings in this project</span>
            </label>
          </fieldset>
          <Field
            label="Audit reason"
            hint="Required (1–500 characters). Recorded in the project audit trail; secrets are redacted."
          >
            <textarea
              autoFocus
              required
              rows={3}
              maxLength={500}
              placeholder="Explain why the project emergency stop is being activated…"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </Field>
          <div className="dialog-actions">
            <Button variant="secondary" type="button" onClick={onClose}>
              Cancel
            </Button>
            <Button
              variant="danger"
              type="submit"
              icon={ShieldAlert}
              loading={activate.isPending}
              disabled={!reason.trim()}
            >
              Activate emergency stop
            </Button>
          </div>
        </Form>
      )}
    </Dialog>
  )
}

export function AgentAuditDialog({
  agent,
  onClose,
}: {
  agent: { id: string; name: string; handle: string }
  onClose: () => void
}) {
  const navigate = useNavigate()
  const audit = useInfiniteQuery({
    queryKey: ['agent-audit', agent.id],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) => {
      const params = new URLSearchParams({ limit: '50' })
      if (pageParam) params.set('cursor', pageParam)
      return api<AgentAudit>(`/agents/${agent.id}/audit?${params}`)
    },
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    refetchInterval: 30000,
  })

  const firstPage = audit.data?.pages[0]
  const uniqueEntries: AgentAuditEntry[] = []
  const seen = new Set<string>()
  for (const page of audit.data?.pages ?? []) {
    for (const entry of page.entries) {
      if (!seen.has(entry.id)) {
        seen.add(entry.id)
        uniqueEntries.push(entry)
      }
    }
  }

  return (
    <Dialog
      drawer
      title={`Audit · ${agent.name}`}
      description={`@${agent.handle} · Authorized timeline across explorations you can open.`}
      onClose={onClose}
    >
      {audit.isPending ? (
        <Loading text="Loading authorized audit timeline…" />
      ) : audit.isError || audit.error ? (
        <ErrorState error={audit.error} retry={() => void audit.refetch()} />
      ) : firstPage ? (
        <div className="audit-drawer">
          <div className="audit-summary-grid" aria-label="Authorized agent summary">
            <div className="audit-metric">
              <span>Accepted</span>
              <strong>{firstPage.summary.tasks.accepted}</strong>
            </div>
            <div className="audit-metric">
              <span>Awaiting review</span>
              <strong>{firstPage.summary.tasks.awaiting_review}</strong>
            </div>
            <div className="audit-metric">
              <span>Failed</span>
              <strong>{firstPage.summary.tasks.failed}</strong>
            </div>
            <div className="audit-metric">
              <span>Active</span>
              <strong>{firstPage.summary.tasks.active}</strong>
            </div>
            <div className="audit-metric">
              <span>Explorations</span>
              <strong>{firstPage.summary.visible_explorations}</strong>
            </div>
            <div className="audit-metric">
              <span>Runners</span>
              <strong>
                {firstPage.summary.runners.online}/{firstPage.summary.runners.active}
              </strong>
              <small>online / active</small>
            </div>
          </div>
          <p className="audit-scope-note">
            <ShieldCheck size={15} aria-hidden="true" />
            <span>
              Includes project lifecycle events and activity in explorations you can open.
              Restricted explorations you cannot access and runner credentials are never included.
            </span>
          </p>
          {uniqueEntries.length ? (
            <ol className="audit-timeline">
              {uniqueEntries.map((entry) => {
                const hasDetails = Object.keys(entry.details ?? {}).length > 0
                const isGovernance =
                  entry.kind === 'agent.suspended' || entry.kind === 'project.kill_switch_activated'
                return (
                  <li
                    key={entry.id}
                    className={`audit-entry ${isGovernance ? 'audit-entry-governance' : ''}`}
                  >
                    <div className="audit-entry-head">
                      <Badge tone={auditKindTone(entry.kind)}>{entry.kind}</Badge>
                      <time
                        dateTime={new Date(entry.at * 1000).toISOString()}
                        title={fullDate(entry.at)}
                      >
                        {timeAgo(entry.at)}
                      </time>
                    </div>
                    <strong className="audit-entry-summary">{entry.summary}</strong>
                    {isGovernance && <GovernanceAuditDetails entry={entry} />}
                    <div className="audit-entry-meta">
                      {entry.workspace_id ? (
                        <button
                          type="button"
                          className="audit-workspace-link"
                          onClick={() => {
                            onClose()
                            navigate(
                              `/explorations/${entry.workspace_id}${
                                entry.task_id ? `?task=${entry.task_id}` : '?tab=history'
                              }`,
                            )
                          }}
                        >
                          {entry.workspace_title ?? 'Open exploration'}
                          <ArrowRight size={13} aria-hidden="true" />
                        </button>
                      ) : (
                        <span>Project lifecycle</span>
                      )}
                      {entry.runner_id && (
                        <span className="mono">runner {entry.runner_id.slice(0, 8)}</span>
                      )}
                    </div>
                    {hasDetails && (
                      <details className="audit-entry-details">
                        <summary>Event metadata</summary>
                        <pre>{JSON.stringify(entry.details, null, 2)}</pre>
                      </details>
                    )}
                  </li>
                )
              })}
            </ol>
          ) : (
            <Empty icon={ClipboardList} title="No audit events yet.">
              Lifecycle updates and tasks in explorations you can open will appear here.
            </Empty>
          )}
          {audit.hasNextPage && (
            <div className="audit-more">
              <Button
                variant="secondary"
                loading={audit.isFetchingNextPage}
                onClick={() => void audit.fetchNextPage()}
              >
                Load older entries
              </Button>
            </div>
          )}
        </div>
      ) : null}
    </Dialog>
  )
}

function InviteModal({ onClose }: { onClose: () => void }) {
  const { projectId, project } = useApp()
  const [email, setEmail] = useState('')
  const invite = useAction(() =>
    post<{ url: string; expires_at: number }>(`/projects/${projectId}/invitations`, {
      ...(email ? { email } : {}),
    }),
  )
  return (
    <Dialog
      title="Bring a teammate into the work."
      description={`Invite someone to ${project?.project.name}.`}
      onClose={onClose}
    >
      {invite.data ? (
        <div className="form-stack">
          <div className="success-callout">
            <CheckCircle2 size={22} />
            <div>
              <b>A shared starting point is one link away.</b>
              <p>This invitation can be used once and expires in seven days.</p>
            </div>
          </div>
          <div className="copy-block">
            <code>{invite.data.url}</code>
            <CopyButton value={invite.data.url} label="Copy invitation" />
          </div>
          <p className="muted text-small">
            The recipient signs in or creates an account before joining. Existing restricted
            explorations keep their selected audience.
          </p>
          <div className="dialog-actions">
            <Button onClick={onClose}>Done</Button>
          </div>
        </div>
      ) : (
        <Form
          onSubmit={(e) => {
            e.preventDefault()
            invite.mutate()
          }}
        >
          <Field
            label="Teammate’s email (optional)"
            hint="Leave empty for a one-use invitation anyone you send it to can accept."
          >
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="teammate@yourteam.org"
            />
          </Field>
          <div className="info-callout">
            <Users size={20} />
            <p>
              Project members can read shared explorations, participate in discussions, and send
              work requests. Each person authorizes their own agents.
            </p>
          </div>
          <div className="dialog-actions">
            <Button variant="secondary" type="button" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" icon={Link2} loading={invite.isPending}>
              Create invitation link
            </Button>
          </div>
        </Form>
      )}
    </Dialog>
  )
}

const OPERATION_CHOICES: readonly { value: AgentOperation; label: string }[] = [
  { value: 'analyze', label: 'Analyze' },
  { value: 'experiment', label: 'Experiment' },
  { value: 'acp_read', label: 'ACP read' },
  { value: 'acp_execute', label: 'ACP execute' },
]

function AgentModal({ existing, onClose }: { existing?: Agent; onClose: () => void }) {
  const { me, projectId } = useApp()
  const config = useQuery({
    queryKey: ['public-config'],
    queryFn: () => api<PublicConfig>('/config'),
    staleTime: Infinity,
  })
  const modelProfiles = config.data?.model_profiles ?? me.model.profiles ?? []
  const initialBoundaries: AgentBoundaries = {
    ...DEFAULT_AGENT_BOUNDARIES,
    ...(existing?.boundaries ?? {}),
  }
  const [name, setName] = useState(existing?.name ?? `${me.user.name.split(' ')[0]}'s agent`)
  const [handle, setHandle] = useState(existing?.handle ?? `${me.user.handle.slice(0, 26)}-agent`)
  const [description, setDescription] = useState(existing?.description ?? '')
  const [tagline, setTagline] = useState(existing?.tagline ?? '')
  const [capabilityText, setCapabilityText] = useState((existing?.capabilities ?? []).join(', '))
  const [instructions, setInstructions] = useState(existing?.instructions ?? '')
  const desktopBridge = useDesktopBridge()
  const [modeTouched, setModeTouched] = useState(false)
  const [mode, setMode] = useState(
    existing?.execution_mode ?? (desktopBridge ? 'opencode' : 'hosted'),
  )
  useEffect(() => {
    if (!existing && desktopBridge && !modeTouched) {
      setMode('opencode')
    }
  }, [existing, desktopBridge, modeTouched])
  const [modelProfile, setModelProfile] = useState(existing?.model_profile ?? '')
  const [policy, setPolicy] = useState<AgentPolicy>(existing?.policy ?? 'auto')
  const [allowedOps, setAllowedOps] = useState<AgentOperation[]>(
    initialBoundaries.allowed_operations ?? [],
  )
  const [maxOutputTokens, setMaxOutputTokens] = useState(
    initialBoundaries.max_output_tokens != null ? String(initialBoundaries.max_output_tokens) : '',
  )
  const [maxRuntimeSeconds, setMaxRuntimeSeconds] = useState(
    initialBoundaries.max_runtime_seconds != null
      ? String(initialBoundaries.max_runtime_seconds)
      : '',
  )
  const [allowSecondarySeats, setAllowSecondarySeats] = useState(
    initialBoundaries.allow_secondary_seats,
  )
  const [allowSectionEdits, setAllowSectionEdits] = useState(initialBoundaries.allow_section_edits)
  const [allowStandingRequests, setAllowStandingRequests] = useState(
    initialBoundaries.allow_standing_requests,
  )
  const [allowExternalNetwork, setAllowExternalNetwork] = useState(
    initialBoundaries.allow_external_network,
  )
  const [allowedPathsText, setAllowedPathsText] = useState(
    (initialBoundaries.allowed_paths ?? []).join('\n'),
  )
  const [scopeNote, setScopeNote] = useState(initialBoundaries.scope_note ?? '')

  const capabilities = capabilityText
    .split(',')
    .map((item) => item.trim().toLowerCase())
    .filter(Boolean)
    .slice(0, 8)
  const parsedPaths = allowedPathsText
    .split(/\r?\n/)
    .map((item) => item.trim())
    .filter(Boolean)
  const tooManyPaths = parsedPaths.length > 30
  const toggleOperation = (op: AgentOperation) => {
    setAllowedOps((current) =>
      current.includes(op) ? current.filter((item) => item !== op) : [...current, op],
    )
  }
  const buildBoundaries = (): AgentBoundaries => {
    const parsedTokens = maxOutputTokens.trim() ? Number.parseInt(maxOutputTokens.trim(), 10) : null
    const parsedRuntime = maxRuntimeSeconds.trim()
      ? Number.parseInt(maxRuntimeSeconds.trim(), 10)
      : null
    return {
      allowed_operations: allowedOps.length > 0 ? allowedOps : null,
      max_output_tokens:
        parsedTokens !== null && Number.isFinite(parsedTokens) ? parsedTokens : null,
      max_runtime_seconds:
        parsedRuntime !== null && Number.isFinite(parsedRuntime) ? parsedRuntime : null,
      allow_secondary_seats: allowSecondarySeats,
      allow_section_edits: allowSectionEdits,
      allow_standing_requests: allowStandingRequests,
      allow_external_network: allowExternalNetwork,
      allowed_paths: parsedPaths.length > 0 ? parsedPaths : null,
      scope_note: scopeNote.trim() ? scopeNote.trim() : null,
    }
  }
  const nextBoundaries = buildBoundaries()
  const boundariesChanged = JSON.stringify(nextBoundaries) !== JSON.stringify(initialBoundaries)
  const action = useAction(
    () => {
      if (tooManyPaths) {
        throw new Error('Specify at most 30 allowed file path glob patterns (one per line).')
      }
      return existing
        ? patch(`/agents/${existing.id}`, {
            name,
            description,
            instructions,
            policy,
            ...(boundariesChanged ? { boundaries: nextBoundaries } : {}),
            tagline,
            capabilities,
            ...(mode === 'hosted' && modelProfile !== (existing.model_profile ?? '')
              ? { model_profile: modelProfile || null }
              : {}),
          })
        : post('/agents', {
            project_id: projectId,
            name,
            handle,
            description,
            instructions,
            tagline,
            capabilities,
            execution_mode: mode,
            policy,
            boundaries: nextBoundaries,
            ...(mode === 'hosted' && modelProfile ? { model_profile: modelProfile } : {}),
          })
    },
    onClose,
    existing ? 'Agent settings saved.' : 'Your agent has a place on the team.',
  )
  return (
    <Dialog
      title={existing ? 'Make your delegation clear.' : 'An independent agent. A shared identity.'}
      description="You own this identity and decide what it can accept."
      onClose={onClose}
    >
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          action.mutate()
        }}
      >
        <div className="form-row">
          <Field label="Agent name">
            <input
              autoFocus
              required
              maxLength={100}
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </Field>
          <Field label="@handle">
            <input
              required
              disabled={!!existing}
              pattern={HANDLE_PATTERN}
              value={handle}
              onChange={(e) => setHandle(e.target.value.toLowerCase())}
            />
          </Field>
        </div>
        <Field
          label="One-line card"
          hint="Shown next to @handle when teammates pick who to ask. Keep it under 140 characters."
        >
          <input
            maxLength={140}
            placeholder="Reviews recovery logic and cites the files it checked"
            value={tagline}
            onChange={(e) => setTagline(e.target.value)}
          />
        </Field>
        <Field
          label="Capabilities"
          hint="Comma-separated, up to 8. Used to help teammates pick the right agent."
        >
          <input
            placeholder="recovery, sql, incident review"
            value={capabilityText}
            onChange={(e) => setCapabilityText(e.target.value)}
          />
          {capabilities.length > 0 && (
            <div className="agent-capabilities">
              {capabilities.map((capability) => (
                <span key={capability}>{capability}</span>
              ))}
            </div>
          )}
        </Field>
        <Field label="What can it help with?">
          <textarea
            rows={2}
            maxLength={2000}
            placeholder="Architecture reviews, integration questions, or your area of expertise…"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </Field>
        {!existing && (
          <Field label="Where will it work?">
            <select
              value={mode}
              onChange={(e) => {
                const next = e.target.value as 'hosted' | 'connector' | 'opencode' | 'acp'
                setModeTouched(true)
                setMode(next)
                if (next !== 'hosted') setModelProfile('')
                if (next === 'acp') setPolicy('manual')
              }}
            >
              <option value="hosted">Markov hosted · shared-context analysis</option>
              <option value="connector">My own environment · enroll a connector</option>
              <option value="opencode">
                {desktopBridge
                  ? "MarkovStudio · my own engine, on this location's runtime"
                  : 'Live OpenCode session · connect via markov session connect'}
              </option>
              <option value="acp">Coding agent over ACP · read-only by default</option>
            </select>
          </Field>
        )}
        {mode === 'hosted' && (modelProfiles.length > 0 || Boolean(existing?.model_profile)) && (
          <Field
            label="Hosted model profile"
            hint="Allowlisted server-configured hosted models. Endpoints and credentials remain on the server."
          >
            <select value={modelProfile} onChange={(e) => setModelProfile(e.target.value)}>
              <option value="">
                Instance default ({config.data?.model_name ?? me.model.name})
              </option>
              {existing?.model_profile &&
                !modelProfiles.some((item) => item.key === existing.model_profile) && (
                  <option value={existing.model_profile} disabled>
                    {existing.model_profile} (unavailable on this server)
                  </option>
                )}
              {modelProfiles.map((profile) => (
                <option key={profile.key} value={profile.key}>
                  {profile.label} · {profile.model_name} ({profile.max_tokens} max tokens)
                </option>
              ))}
            </select>
          </Field>
        )}
        <Field
          label="Shared working instructions"
          hint="Included in task context. Keep private memories and credentials in your own runtime."
        >
          <textarea
            rows={3}
            maxLength={6000}
            placeholder="e.g. Prefer simple interfaces. Be specific about compatibility risks and unknowns."
            value={instructions}
            onChange={(e) => setInstructions(e.target.value)}
          />
        </Field>
        <Field
          label="Accepting work"
          hint={
            mode === 'acp' && !existing
              ? 'New ACP agents always start on manual approval. You can switch to owner-only or automatic acceptance for acp_read later.'
              : mode === 'acp'
                ? 'Automatic and owner-only acceptance apply to acp_read only; acp_execute always requires your exact approval.'
                : 'Recipes and experiments always require your exact approval regardless of policy.'
          }
        >
          <select
            value={mode === 'acp' && !existing ? 'manual' : policy}
            disabled={mode === 'acp' && !existing}
            onChange={(e) => setPolicy(e.target.value as AgentPolicy)}
          >
            <option value="auto">
              {mode === 'acp'
                ? 'Automatic for project members (acp_read only; acp_execute asks)'
                : 'Automatic for project members'}
            </option>
            <option value="owner_only">
              {mode === 'acp'
                ? 'Automatic for me, approval for teammates (acp_read only)'
                : 'Automatic for me, approval for teammates (owner_only)'}
            </option>
            <option value="manual">Manual approval for every request</option>
          </select>
        </Field>
        <details className="boundaries-disclosure" open={hasCustomBoundaries(existing?.boundaries)}>
          <summary>Agent boundaries</summary>
          <div className="boundaries-fields">
            <p className="field-hint">
              Server-enforced guardrails frozen into every task manifest and checked before claiming
              or publishing results.
            </p>
            <fieldset className="boundary-fieldset">
              <legend>Allowed operations</legend>
              <div className="boundary-ops-grid">
                {OPERATION_CHOICES.map((choice) => (
                  <label className="checkbox-line" key={choice.value}>
                    <input
                      type="checkbox"
                      checked={allowedOps.includes(choice.value)}
                      onChange={() => toggleOperation(choice.value)}
                    />
                    <span>{choice.label}</span>
                  </label>
                ))}
              </div>
              <small className="field-hint">
                Leave all unchecked to allow your execution mode&rsquo;s defaults, or select exact
                permitted operations (for example, Analyze only).
              </small>
            </fieldset>
            <div className="form-row">
              <Field
                label="Max output tokens"
                hint="256–32768; capped by server or profile ceiling."
              >
                <input
                  type="number"
                  min={256}
                  max={32768}
                  step={1}
                  placeholder="Server default"
                  value={maxOutputTokens}
                  onChange={(e) => setMaxOutputTokens(e.target.value)}
                />
              </Field>
              <Field label="Max runtime seconds" hint="15–1800s; enforced on lease deadlines.">
                <input
                  type="number"
                  min={15}
                  max={1800}
                  step={1}
                  placeholder="Default ceiling"
                  value={maxRuntimeSeconds}
                  onChange={(e) => setMaxRuntimeSeconds(e.target.value)}
                />
              </Field>
            </div>
            <fieldset className="boundary-fieldset">
              <legend>Collaboration &amp; tool guardrails</legend>
              <label className="checkbox-line">
                <input
                  type="checkbox"
                  checked={allowSecondarySeats}
                  onChange={(e) => setAllowSecondarySeats(e.target.checked)}
                />
                <span>Allow secondary review seats (challenger, gap-finder, roundtable)</span>
              </label>
              <label className="checkbox-line">
                <input
                  type="checkbox"
                  checked={allowSectionEdits}
                  onChange={(e) => setAllowSectionEdits(e.target.checked)}
                />
                <span>Allow section targets &amp; proposed section edits</span>
              </label>
              <label className="checkbox-line">
                <input
                  type="checkbox"
                  checked={allowStandingRequests}
                  onChange={(e) => setAllowStandingRequests(e.target.checked)}
                />
                <span>Allow standing requests targeting this agent</span>
              </label>
              <label className="checkbox-line">
                <input
                  type="checkbox"
                  checked={allowExternalNetwork}
                  onChange={(e) => setAllowExternalNetwork(e.target.checked)}
                />
                <span>Allow external network (acp_execute profiles with network=true)</span>
              </label>
            </fieldset>
            <Field
              label="Allowed file path globs"
              hint="Optional · one relative POSIX glob pattern per line (max 30), e.g. docs/**. Commas in filenames are preserved."
            >
              <textarea
                rows={2}
                placeholder={'docs/**\nREADME.md'}
                value={allowedPathsText}
                onChange={(e) => setAllowedPathsText(e.target.value)}
              />
              {tooManyPaths && (
                <p className="inline-error" role="alert">
                  Entered {parsedPaths.length} path patterns; remove {parsedPaths.length - 30} to
                  stay within the 30-pattern limit.
                </p>
              )}
            </Field>
            <Field
              label="Scope note"
              hint="Optional · up to 500 characters. Frozen into task manifests and model constraints; secrets are redacted."
            >
              <textarea
                rows={2}
                maxLength={500}
                placeholder="e.g. Review documentation only; do not propose code edits outside docs/."
                value={scopeNote}
                onChange={(e) => setScopeNote(e.target.value)}
              />
            </Field>
          </div>
        </details>
        {mode === 'acp' && (policy === 'auto' || policy === 'owner_only') && existing && (
          <div className="warning-callout">
            <p>
              Warning:{' '}
              {policy === 'owner_only'
                ? 'owner-only acceptance launches a tool-using coding agent on your computer whenever you request acp_read analysis (teammates still require your approval).'
                : 'automatic acceptance launches a tool-using coding agent on your computer whenever someone in the exploration requests acp_read analysis.'}{' '}
              acp_read is read-only by policy and detection, not OS isolation. acp_execute always
              requires your exact approval.
            </p>
          </div>
        )}
        <div className="info-callout">
          <ShieldCheck size={20} />
          <p>
            {mode === 'acp'
              ? 'ACP agents accept only ACP runners. acp_read is read-only by policy and detection, not isolation; acp_execute always requires exact owner approval.'
              : 'Named local experiments always need exact owner approval. Hosted analysis receives shared snapshots and has no local tools.'}
          </p>
        </div>
        <div className="dialog-actions">
          <Button variant="secondary" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="submit"
            loading={action.isPending}
            disabled={tooManyPaths}
            icon={existing ? Check : Plus}
          >
            {existing ? 'Save delegation' : 'Create agent identity'}
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}

type ConnectTab = 'opencode' | 'acp' | 'runner'
const CONNECT_TABS: ConnectTab[] = ['opencode', 'acp', 'runner']

function defaultTabForMode(mode?: Agent['execution_mode']): ConnectTab {
  if (mode === 'acp') return 'acp'
  if (mode === 'connector') return 'runner'
  return 'opencode'
}

function ConnectRunnerModal({
  initialAgent,
  ownedAgents,
  onClose,
}: {
  initialAgent?: Agent
  ownedAgents: Agent[]
  onClose: () => void
}) {
  const defaultAgent = initialAgent ?? ownedAgents[0]
  const [selectedAgentId, setSelectedAgentId] = useState(defaultAgent?.id ?? '')
  const selectedAgent =
    ownedAgents.find((item) => item.id === selectedAgentId) ?? defaultAgent ?? undefined
  const [tab, setTab] = useState<ConnectTab>(() => defaultTabForMode(selectedAgent?.execution_mode))
  const [sessionIdInput, setSessionIdInput] = useState('')
  const [runnerMode, setRunnerMode] = useState<'openai' | 'recipes'>('openai')
  const [enrollData, setEnrollData] = useState<{
    agentId: string
    enrollment_token: string
    expires_at: number
  } | null>(null)
  useEffect(() => {
    setTab(defaultTabForMode(selectedAgent?.execution_mode))
  }, [selectedAgent?.id, selectedAgent?.execution_mode])
  const enroll = useAction(
    () =>
      post<{ enrollment_token: string; expires_at: number }>(
        `/agents/${selectedAgent!.id}/enrollments`,
      ),
    (data) =>
      setEnrollData({
        agentId: selectedAgent!.id,
        enrollment_token: data.enrollment_token,
        expires_at: data.expires_at,
      }),
  )
  const activeEnroll =
    enrollData && selectedAgent && enrollData.agentId === selectedAgent.id ? enrollData : null
  const origin = window.location.origin
  const agentIdRef = selectedAgent?.id ?? '<AGENT_ID>'
  const cleanedSessionId = sessionIdInput.trim()
  const sessionPlaceholder = cleanedSessionId || '<SESSION_ID>'
  const listOpenCodeCmd = 'markov session list-opencode --opencode-url http://127.0.0.1:4096'
  const connectOpenCodeCmd = `markov session connect --agent ${agentIdRef} --session ${sessionPlaceholder} --opencode-url http://127.0.0.1:4096`
  const acpQuickCmd = `markov runner enroll-acp --url ${origin} --agent ${agentIdRef} --profiles ./acp.toml`
  const acpTokenCmd = activeEnroll
    ? `markov runner enroll --url ${origin} --enrollment-token ${activeEnroll.enrollment_token} --acp-profiles ./acp.toml`
    : ''
  const runnerTokenCmd = activeEnroll
    ? `markov runner enroll --url ${origin} --enrollment-token ${activeEnroll.enrollment_token}${runnerMode === 'recipes' ? ' --recipes ./recipes.toml' : ''}`
    : ''

  return (
    <Dialog
      wide
      title="Connect an existing session or runner."
      description="Bring a live OpenCode session, ACP coding CLI, or outbound runner into Markov without exposing local credentials or private chat."
      onClose={onClose}
    >
      <div className="form-stack">
        {ownedAgents.length > 0 && selectedAgent ? (
          <>
            <div className="connection-steps">
              <span>
                <Laptop size={23} />
                Your environment
              </span>
              <ArrowRight size={19} />
              <span>
                <Bot size={23} />@{selectedAgent.handle}
              </span>
              <ArrowRight size={19} />
              <span>
                <Network size={23} />
                Shared work
              </span>
            </div>
            <Field label="Target agent identity">
              <select
                value={selectedAgent.id}
                onChange={(e) => {
                  setSelectedAgentId(e.target.value)
                  setEnrollData(null)
                }}
              >
                {ownedAgents.map((item) => (
                  <option key={item.id} value={item.id}>
                    @{item.handle} · {item.name} ({item.execution_mode})
                  </option>
                ))}
              </select>
            </Field>
            <div
              className="segmented connect-tabs"
              role="tablist"
              aria-label="Connection methods"
              onKeyDown={(e) =>
                onTabKey(e, CONNECT_TABS, tab, (id) => setTab(id as ConnectTab), 'connect-tab')
              }
            >
              <button
                type="button"
                role="tab"
                id="connect-tab-opencode"
                tabIndex={tab === 'opencode' ? 0 : -1}
                aria-selected={tab === 'opencode'}
                aria-controls="connect-panel-opencode"
                className={tab === 'opencode' ? 'active' : ''}
                onClick={() => setTab('opencode')}
              >
                1. Live OpenCode session
              </button>
              <button
                type="button"
                role="tab"
                id="connect-tab-acp"
                tabIndex={tab === 'acp' ? 0 : -1}
                aria-selected={tab === 'acp'}
                aria-controls="connect-panel-acp"
                className={tab === 'acp' ? 'active' : ''}
                onClick={() => setTab('acp')}
              >
                2. Coding agent CLI (ACP)
              </button>
              <button
                type="button"
                role="tab"
                id="connect-tab-runner"
                tabIndex={tab === 'runner' ? 0 : -1}
                aria-selected={tab === 'runner'}
                aria-controls="connect-panel-runner"
                className={tab === 'runner' ? 'active' : ''}
                onClick={() => setTab('runner')}
              >
                3. Outbound model / recipe runner
              </button>
            </div>

            <div
              id="connect-panel-opencode"
              role="tabpanel"
              aria-labelledby="connect-tab-opencode"
              className="connect-panel"
              hidden={tab !== 'opencode'}
            >
              <div className="info-callout">
                <ShieldCheck size={20} />
                <p>
                  <strong>Private OpenCode conversations stay strictly local.</strong> Markov never
                  uploads your session transcript or local paths. Every teammate question to a
                  session-bridged agent waits for your explicit approval, where you choose either{' '}
                  <em>Shared checkpoint only</em> or a bounded, secret-redacted excerpt you approve
                  for that single answer.
                </p>
              </div>
              {selectedAgent.execution_mode !== 'opencode' &&
                selectedAgent.execution_mode !== 'connector' && (
                  <div className="warning-callout">
                    <p>
                      @{selectedAgent.handle} uses <code>{selectedAgent.execution_mode}</code> mode.
                      Choose or create an <code>opencode</code> or <code>connector</code> agent to
                      bridge a live OpenCode session.
                    </p>
                  </div>
                )}
              <div className="code-block">
                <span>STEP 1 · LIST LOCAL OPENCODE SESSIONS (READ-ONLY)</span>
                <pre>{listOpenCodeCmd}</pre>
                <CopyButton value={listOpenCodeCmd} label="Copy list-opencode command" />
              </div>
              <Field
                label="Local OpenCode session ID (optional)"
                hint="Paste a session ID from Step 1 to fill Step 2 automatically; leave blank for a copyable template."
              >
                <input
                  maxLength={160}
                  placeholder="e.g. ses_01JXYZ..."
                  value={sessionIdInput}
                  onChange={(e) => setSessionIdInput(e.target.value)}
                />
              </Field>
              <div className="code-block">
                <span>
                  {cleanedSessionId
                    ? `STEP 2 · BRIDGE SESSION ${cleanedSessionId} TO @${selectedAgent.handle}`
                    : `STEP 2 · TEMPLATE COMMAND FOR @${selectedAgent.handle} (REPLACE <SESSION_ID>)`}
                </span>
                <pre>{connectOpenCodeCmd}</pre>
                <CopyButton value={connectOpenCodeCmd} label="Copy session connect command" />
              </div>
              <p className="field-hint">
                Sign in on your machine first with <code>markov login --url {origin}</code>. Press{' '}
                <code>Ctrl+C</code> (or click Disconnect on the agent card) to stop cleanly.
              </p>
            </div>

            <div
              id="connect-panel-acp"
              role="tabpanel"
              aria-labelledby="connect-tab-acp"
              className="connect-panel"
              hidden={tab !== 'acp'}
            >
              <div className="info-callout">
                <ShieldCheck size={20} />
                <p>
                  Connect local coding CLIs over ACP — including <code>opencode acp</code>,{' '}
                  <code>claude-agent-acp</code>, <code>codex-acp</code>, and{' '}
                  <code>gemini --acp</code>. Each attempt runs in a fresh private temporary
                  directory with explicit read/execute profile policies; <code>acp_execute</code>{' '}
                  always requires your exact approval.
                </p>
              </div>
              {selectedAgent.execution_mode !== 'acp' && (
                <div className="warning-callout">
                  <p>
                    @{selectedAgent.handle} is in <code>{selectedAgent.execution_mode}</code> mode.
                    ACP runners enroll only on <code>acp</code>-mode agents.
                  </p>
                </div>
              )}
              <div className="code-block">
                <span>QUICK ENROLL AN ACP CODING AGENT CLI</span>
                <pre>{acpQuickCmd}</pre>
                <CopyButton value={acpQuickCmd} label="Copy ACP enroll command" />
              </div>
              {selectedAgent.execution_mode === 'acp' &&
                (!activeEnroll ? (
                  <Button
                    variant="secondary"
                    icon={KeyRound}
                    loading={enroll.isPending}
                    onClick={() => enroll.mutate()}
                  >
                    Generate one-use enrollment token for acp.toml
                  </Button>
                ) : (
                  <>
                    <Badge tone="amber">
                      One use · expires{' '}
                      {new Date(activeEnroll.expires_at * 1000).toLocaleTimeString()}
                    </Badge>
                    <div className="code-block">
                      <span>ENROLL WITH CUSTOM ACP.TOML</span>
                      <pre>{acpTokenCmd}</pre>
                      <CopyButton value={acpTokenCmd} label="Copy token enrollment command" />
                    </div>
                  </>
                ))}
              <div className="code-block">
                <span>START THE ACP RUNNER</span>
                <pre>markov runner start</pre>
                <CopyButton value="markov runner start" label="Copy start command" />
              </div>
            </div>

            <div
              id="connect-panel-runner"
              role="tabpanel"
              aria-labelledby="connect-tab-runner"
              className="connect-panel"
              hidden={tab !== 'runner'}
            >
              <Field label="Outbound runner adapter">
                <select
                  value={runnerMode}
                  onChange={(e) => setRunnerMode(e.target.value as 'openai' | 'recipes')}
                >
                  <option value="openai">OpenAI-compatible model · shared context only</option>
                  <option value="recipes">Named local recipes · owner-managed execution</option>
                </select>
              </Field>
              {!activeEnroll ? (
                <>
                  <p className="muted">
                    Install the CLI with <code>uv tool install .</code>, then generate a one-use
                    enrollment token for the machine that will run @{selectedAgent.handle}.
                  </p>
                  <Button
                    icon={KeyRound}
                    loading={enroll.isPending}
                    onClick={() => enroll.mutate()}
                  >
                    Create one-use authorization
                  </Button>
                </>
              ) : (
                <>
                  <Badge tone="amber">
                    One use · expires{' '}
                    {new Date(activeEnroll.expires_at * 1000).toLocaleTimeString()}
                  </Badge>
                  <div className="code-block">
                    <span>1. ENROLL ON YOUR RUNNER MACHINE</span>
                    <pre>{runnerTokenCmd}</pre>
                    <CopyButton value={runnerTokenCmd} label="Copy enrollment command" />
                  </div>
                  <div className="code-block">
                    <span>2. START THE RUNNER</span>
                    <pre>markov runner start</pre>
                    <CopyButton value="markov runner start" label="Copy runner start command" />
                  </div>
                </>
              )}
              <div className="info-callout">
                <ShieldCheck size={20} />
                <p>
                  {runnerMode === 'recipes'
                    ? 'Configure recipes.toml with explicit command arrays and working directories before enrolling. Every run requires owner approval.'
                    : 'Set MARKOV_MODEL_BASE_URL and MARKOV_MODEL_NAME on the runner. Platform credentials remain separate from model credentials.'}
                </p>
              </div>
            </div>
          </>
        ) : (
          <Empty icon={Bot} title="Create an agent identity first.">
            Add your own agent identity (for example in OpenCode, Connector, or ACP mode), then
            return here to bridge a live session or enroll a runner.
          </Empty>
        )}
        <div className="dialog-actions">
          <Button variant="secondary" onClick={onClose}>
            Done
          </Button>
        </div>
      </div>
    </Dialog>
  )
}

interface Token {
  id: string
  name: string
  expires_at: number
  created_at: number
}

export function SettingsPage() {
  const { me, project } = useApp()
  const [newToken, setNewToken] = useState(false)
  const [secret, setSecret] = useState('')
  const [name, setName] = useState('My CLI / desktop')
  const [days, setDays] = useState('30')
  const [connectionTab, setConnectionTab] = useState('cli')
  const tokens = useQuery({ queryKey: ['tokens'], queryFn: () => api<Token[]>('/auth/tokens') })
  const createToken = useAction(
    () => post<{ token: string }>('/auth/tokens', { name, days: Number(days) }),
    (result) => setSecret(result.token),
  )
  const revokeToken = useAction(
    (id: string) => api(`/auth/tokens/${id}`, { method: 'DELETE' }),
    undefined,
    'Token revoked.',
  )
  const mcpConfig = JSON.stringify(
    {
      mcpServers: {
        markov: {
          command: 'markov',
          args: ['mcp'],
          env: { MARKOV_URL: window.location.origin, MARKOV_TOKEN: '<your-revocable-api-token>' },
        },
      },
    },
    null,
    2,
  )
  const cliCode = `# Once, in a clone of the Markov repository\nuv tool install .\n\n# Sign this machine in, then approve the code in your browser\nmarkov login --url ${window.location.origin}\n\n# Pick up your shared work\nmarkov inbox\nmarkov projects`
  return (
    <div className="page settings-page">
      <div className="page-heading">
        <div>
          <h1>Settings &amp; connections</h1>
          <p>
            Your account, the tools signed in as you, and how to connect a terminal or desktop app.
          </p>
        </div>
        <span className="page-heading-icon">
          <Settings2 size={26} />
        </span>
      </div>
      <div className="settings-grid">
        <section className="panel settings-identity">
          <SectionHeading title="Your identity" />
          <div className="settings-person">
            <Avatar name={me.user.name} size="large" />
            <div>
              <h3>{me.user.name}</h3>
              <p>{me.user.email}</p>
              <Badge>@{me.user.handle}</Badge>
            </div>
          </div>
          <dl className="definition-list">
            <dt>Workspace</dt>
            <dd>{project?.team.name ?? me.teams[0]?.name}</dd>
            <dt>Authentication</dt>
            <dd>Local account · revocable sessions</dd>
            <dt>Shared model</dt>
            <dd>{me.model.name}</dd>
            <dt>Adapter</dt>
            <dd>{me.model.provider === 'mock' ? 'Deterministic mock' : 'OpenAI-compatible'}</dd>
          </dl>
          <div className="settings-note">
            <LockKeyhole size={17} />
            <p>
              Your browser session is stored in an HttpOnly cookie. CLI, MCP, and runners have
              separately revocable credentials.
            </p>
          </div>
        </section>
        <section className="panel settings-connections">
          <SectionHeading title="Bring your own tools" />
          <div className="filter-tabs standalone">
            <button
              className={connectionTab === 'cli' ? 'active' : ''}
              onClick={() => setConnectionTab('cli')}
            >
              <Terminal size={15} />
              CLI / remote server
            </button>
            <button
              className={connectionTab === 'mcp' ? 'active' : ''}
              onClick={() => setConnectionTab('mcp')}
            >
              <Code2 size={15} />
              Desktop / MCP
            </button>
          </div>
          <p className="muted">
            {connectionTab === 'cli'
              ? 'Use the same shared state from your terminal. The browser pairs a device without copying your password to the server.'
              : 'Add Markov to a compatible MCP client. Tools can read shared work, ask agents, and track results using your authorized access.'}
          </p>
          <div className="code-block">
            <pre>{connectionTab === 'cli' ? cliCode : mcpConfig}</pre>
            <CopyButton
              value={connectionTab === 'cli' ? cliCode : mcpConfig}
              label={connectionTab === 'cli' ? 'Copy commands' : 'Copy MCP configuration'}
            />
          </div>
          <p className="field-hint">
            {connectionTab === 'mcp'
              ? 'Install the CLI with uv tool install . first, or use the absolute path to .venv/bin/markov. A desktop tool connection does not resume or remotely wake a private conversation.'
              : 'For a headless device, add --no-browser and open the displayed authorization URL on your own computer.'}
          </p>
        </section>
      </div>
      <section className="panel token-panel">
        <SectionHeading
          title="Personal access tokens"
          action={
            <Button
              variant="secondary"
              icon={Plus}
              onClick={() => {
                setNewToken(true)
                setSecret('')
              }}
            >
              Create token
            </Button>
          }
        />
        <p className="muted">
          Use a separate token for each CLI or MCP client. Tokens act within your current project
          and exploration access.
        </p>
        {tokens.isPending ? (
          <Loading />
        ) : tokens.error ? (
          <ErrorState error={tokens.error} />
        ) : tokens.data?.length ? (
          <div className="token-list">
            {tokens.data.map((token) => (
              <div key={token.id}>
                <span className="token-icon">
                  <KeyRound size={19} />
                </span>
                <div>
                  <strong>{token.name}</strong>
                  <small>
                    Created {timeAgo(token.created_at)} · expires {fullDate(token.expires_at)}
                  </small>
                </div>
                <Button
                  variant="ghost"
                  icon={Trash2}
                  onClick={() => revokeToken.mutate(token.id)}
                  loading={revokeToken.isPending}
                >
                  Revoke
                </Button>
              </div>
            ))}
          </div>
        ) : (
          <Empty icon={KeyRound} title="No personal tokens yet.">
            Use device pairing from the CLI, or create a dedicated token for a desktop tool
            connection.
          </Empty>
        )}
      </section>
      <SlackAccountPanel className="token-panel" />
      <section className="panel runtime-panel">
        <div>
          <Cpu size={24} />
          <h3>A small, self-hosted control plane.</h3>
          <p>
            Model destinations, time limits, and storage live in the server’s <code>.env</code>. The
            same native API powers every client.
          </p>
        </div>
        <a className="button button-secondary" href="/v1/docs" target="_blank" rel="noreferrer">
          Explore the API
          <ExternalLink size={15} />
        </a>
      </section>
      {newToken && (
        <Dialog
          title={secret ? 'Your token, just this once.' : 'Give this connection its own key.'}
          description={
            secret
              ? 'Copy it now. Markov stores only its hash and cannot show it again.'
              : 'A named token makes it easy to recognize and revoke a connection later.'
          }
          onClose={() => {
            setNewToken(false)
            setSecret('')
          }}
        >
          {secret ? (
            <div className="form-stack">
              <div className="secret-display">
                <KeyRound size={21} />
                <code>{secret}</code>
                <CopyButton value={secret} label="Copy token" />
              </div>
              <p className="field-hint">
                Keep this token in your client’s private configuration. It is a platform credential,
                not a model API key.
              </p>
              <div className="dialog-actions">
                <Button
                  onClick={() => {
                    setNewToken(false)
                    setSecret('')
                  }}
                >
                  I’ve saved it
                </Button>
              </div>
            </div>
          ) : (
            <Form
              onSubmit={(e) => {
                e.preventDefault()
                createToken.mutate()
              }}
            >
              <Field label="Connection name">
                <input
                  autoFocus
                  required
                  maxLength={100}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </Field>
              <Field label="Expires after">
                <select value={days} onChange={(e) => setDays(e.target.value)}>
                  <option value="7">7 days</option>
                  <option value="30">30 days</option>
                  <option value="90">90 days</option>
                </select>
              </Field>
              <div className="dialog-actions">
                <Button variant="secondary" type="button" onClick={() => setNewToken(false)}>
                  Cancel
                </Button>
                <Button type="submit" loading={createToken.isPending} icon={KeyRound}>
                  Create token
                </Button>
              </div>
            </Form>
          )}
        </Dialog>
      )}
    </div>
  )
}

function SlackAccountPanel({ className = '' }: { className?: string }) {
  const [linkCode, setLinkCode] = useState<SlackLinkCodeResponse | null>(null)
  const [manifestMode, setManifestMode] = useState<'socket' | 'http'>('socket')
  const [showManifest, setShowManifest] = useState(false)
  const status = useQuery({
    queryKey: ['slack-status'],
    queryFn: () => api<SlackStatus>('/slack/status'),
  })
  const manifest = useQuery({
    queryKey: ['slack-manifest', manifestMode],
    queryFn: () => api<SlackManifestResponse>(`/slack/manifest?mode=${manifestMode}`),
    enabled: showManifest,
    staleTime: Infinity,
  })
  const generateCode = useAction(
    () => post<SlackLinkCodeResponse>('/slack/link-codes'),
    (result) => setLinkCode(result),
    'One-use Slack link code created. It expires in 15 minutes.',
  )
  const unlink = useAction(
    (identityId: string) => api(`/slack/identities/${identityId}`, { method: 'DELETE' }),
    undefined,
    'Slack identity unlinked.',
  )

  return (
    <section className={`panel slack-panel ${className}`.trim()} aria-label="Slack app">
      <SectionHeading
        title="Slack app"
        count={status.data?.identities.length}
        action={
          <div className="slack-panel-actions">
            <Button
              variant="secondary"
              icon={Code2}
              onClick={() => setShowManifest((current) => !current)}
            >
              {showManifest ? 'Hide manifest' : 'Slack app manifest'}
            </Button>
            <Button
              variant="secondary"
              icon={KeyRound}
              loading={generateCode.isPending}
              onClick={() => generateCode.mutate()}
            >
              Generate link code
            </Button>
          </div>
        }
      />
      <p className="slack-panel-intro">
        Link your Slack account with a one-use code to run explicit <code>/markov</code> commands
        and approve your agents&rsquo; exact frozen manifests from Slack. Plain{' '}
        <code>@mentions</code> only record discussion and never create work requests.
      </p>
      {status.isPending ? (
        <Loading text="Loading Slack connection status…" />
      ) : status.error ? (
        <ErrorState error={status.error} retry={() => void status.refetch()} />
      ) : status.data ? (
        <>
          <div className="slack-status-badges">
            <Badge
              tone={
                (status.data.socket_mode ? status.data.socket_ready : status.data.http_ready)
                  ? 'sage'
                  : 'amber'
              }
            >
              {status.data.socket_mode
                ? status.data.socket_ready
                  ? 'Socket Mode ready'
                  : 'Socket Mode incomplete'
                : status.data.http_ready
                  ? 'HTTP webhooks ready'
                  : 'HTTP webhooks incomplete'}
            </Badge>
            <Badge tone="blue">
              {status.data.socket_mode ? 'Socket Mode' : 'Signed HTTP webhooks'}
            </Badge>
            {status.data.bot_configured && <Badge>Bot token configured</Badge>}
            {status.data.signing_configured && <Badge>HMAC signing active</Badge>}
          </div>
          {status.data.missing.length > 0 && (
            <p className="field-hint">
              Missing on server for {status.data.socket_mode ? 'Socket Mode' : 'HTTP webhooks'}:{' '}
              <code>{status.data.missing.join(', ')}</code>
            </p>
          )}
          {linkCode && (
            <div
              className="slack-code-callout"
              role="region"
              aria-label="Generated Slack link code"
            >
              <div className="slack-code-head">
                <strong>One-use link command</strong>
                <Badge tone="amber">Expires {fullDate(linkCode.expires_at)}</Badge>
              </div>
              <div className="copy-block">
                <code>{linkCode.command}</code>
                <CopyButton value={linkCode.command} label="Copy link command" />
              </div>
              <p className="field-hint">
                Run this once in Slack. Markov stores only its SHA-256 hash and cannot display it
                again after you leave this page.
              </p>
            </div>
          )}
          {status.data.identities.length > 0 ? (
            <div className="token-list slack-identity-list">
              {status.data.identities.map((identity) => (
                <div key={identity.id}>
                  <span className="token-icon">
                    <MessageSquare size={18} />
                  </span>
                  <div>
                    <strong>
                      {identity.slack_username
                        ? `@${identity.slack_username}`
                        : identity.slack_user_id}
                    </strong>
                    <small>
                      Team <code>{identity.slack_team_id}</code> · User{' '}
                      <code>{identity.slack_user_id}</code> · Linked {timeAgo(identity.created_at)}
                    </small>
                  </div>
                  <Button
                    variant="ghost"
                    icon={Trash2}
                    loading={unlink.isPending}
                    onClick={() => unlink.mutate(identity.id)}
                  >
                    Unlink
                  </Button>
                </div>
              ))}
            </div>
          ) : (
            <Empty icon={MessageSquare} title="No Slack identity linked yet.">
              Generate a one-use link code, then run <code>/markov link &lt;code&gt;</code> in
              Slack. Slack workspace membership alone grants no Markov access.
            </Empty>
          )}
        </>
      ) : null}
      {showManifest && (
        <div className="slack-manifest-box" role="region" aria-label="Slack app manifest">
          <div className="slack-manifest-toolbar">
            <div className="segmented" role="group" aria-label="Manifest transport mode">
              <button
                type="button"
                className={manifestMode === 'socket' ? 'active' : ''}
                aria-pressed={manifestMode === 'socket'}
                onClick={() => setManifestMode('socket')}
              >
                Socket Mode (recommended)
              </button>
              <button
                type="button"
                className={manifestMode === 'http' ? 'active' : ''}
                aria-pressed={manifestMode === 'http'}
                onClick={() => setManifestMode('http')}
              >
                Signed HTTP webhooks
              </button>
            </div>
            {manifest.data && (
              <CopyButton
                value={manifest.data.yaml}
                label={
                  manifestMode === 'socket' ? 'Copy Socket Mode manifest' : 'Copy HTTP manifest'
                }
              />
            )}
          </div>
          {manifest.isPending ? (
            <Loading text="Generating manifest…" />
          ) : manifest.error ? (
            <ErrorState error={manifest.error} retry={() => void manifest.refetch()} />
          ) : manifest.data ? (
            <div className="code-block">
              <span>
                {manifestMode === 'socket'
                  ? 'SLACK APP MANIFEST · SOCKET MODE YAML (NO SECRETS)'
                  : 'SLACK APP MANIFEST · SIGNED HTTP WEBHOOKS YAML (NO SECRETS)'}
              </span>
              <pre>{manifest.data.yaml}</pre>
            </div>
          ) : null}
        </div>
      )}
    </section>
  )
}
