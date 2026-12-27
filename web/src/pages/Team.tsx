import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { HANDLE_PATTERN } from '../patterns'
import {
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
import { desktop } from '../desktop'
import { policyLabel } from '../agents'
import type {
  Agent,
  AgentAudit,
  AgentAuditEntry,
  AgentPolicy,
  PublicConfig,
  Runner,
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
  const [connecting, setConnecting] = useState<Agent | undefined>()
  const [skillsFor, setSkillsFor] = useState<Agent | undefined>()
  const [auditFor, setAuditFor] = useState<Agent | undefined>()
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
  const isOwner = project.project.owner_id === me.user.id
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
            <Button variant="secondary" icon={Plus} onClick={() => setNewAgent(true)}>
              Add your agent
            </Button>
          }
        />
        <div className="agent-grid">
          {project.agents.map((agent) => {
            const owned = agent.owner_id === me.user.id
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
                        onClick={() => setConnecting(agent)}
                      >
                        Connect a runner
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
        <ConnectRunnerModal agent={connecting} onClose={() => setConnecting(undefined)} />
      )}
      {skillsFor && <AgentSkillsDialog agent={skillsFor} onClose={() => setSkillsFor(undefined)} />}
      {auditFor && <AgentAuditDialog agent={auditFor} onClose={() => setAuditFor(undefined)} />}
    </div>
  )
}

function auditKindTone(kind: string): string {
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
                return (
                  <li key={entry.id} className="audit-entry">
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

function AgentModal({ existing, onClose }: { existing?: Agent; onClose: () => void }) {
  const { me, projectId } = useApp()
  const config = useQuery({
    queryKey: ['public-config'],
    queryFn: () => api<PublicConfig>('/config'),
    staleTime: Infinity,
  })
  const modelProfiles = config.data?.model_profiles ?? me.model.profiles ?? []
  const [name, setName] = useState(existing?.name ?? `${me.user.name.split(' ')[0]}'s agent`)
  const [handle, setHandle] = useState(existing?.handle ?? `${me.user.handle.slice(0, 26)}-agent`)
  const [description, setDescription] = useState(existing?.description ?? '')
  const [tagline, setTagline] = useState(existing?.tagline ?? '')
  const [capabilityText, setCapabilityText] = useState((existing?.capabilities ?? []).join(', '))
  const [instructions, setInstructions] = useState(existing?.instructions ?? '')
  const [mode, setMode] = useState(existing?.execution_mode ?? (desktop ? 'opencode' : 'hosted'))
  const [modelProfile, setModelProfile] = useState(existing?.model_profile ?? '')
  const [policy, setPolicy] = useState<AgentPolicy>(existing?.policy ?? 'auto')
  const capabilities = capabilityText
    .split(',')
    .map((item) => item.trim().toLowerCase())
    .filter(Boolean)
    .slice(0, 8)
  const action = useAction(
    () =>
      existing
        ? patch(`/agents/${existing.id}`, {
            name,
            description,
            instructions,
            policy,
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
            ...(mode === 'hosted' && modelProfile ? { model_profile: modelProfile } : {}),
          }),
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
                setMode(next)
                if (next !== 'hosted') setModelProfile('')
                if (next === 'acp') setPolicy('manual')
              }}
            >
              {desktop && (
                <option value="opencode">
                  MarkovStudio · my own engine, on this location's runtime
                </option>
              )}
              <option value="hosted">Markov hosted · shared-context analysis</option>
              <option value="connector">My own environment · enroll a connector</option>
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
          <Button type="submit" loading={action.isPending} icon={existing ? Check : Plus}>
            {existing ? 'Save delegation' : 'Create agent identity'}
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}

function ConnectRunnerModal({ agent, onClose }: { agent: Agent; onClose: () => void }) {
  const isAcpAgent = agent.execution_mode === 'acp'
  const [mode, setMode] = useState(isAcpAgent ? 'acp' : 'openai')
  const enroll = useAction(() =>
    post<{ enrollment_token: string; expires_at: number }>(`/agents/${agent.id}/enrollments`),
  )
  const command = enroll.data
    ? isAcpAgent
      ? `markov runner enroll --url ${window.location.origin} --enrollment-token ${enroll.data.enrollment_token} --acp-profiles ./acp.toml`
      : `markov runner enroll --url ${window.location.origin} --enrollment-token ${enroll.data.enrollment_token}${mode === 'recipes' ? ' --recipes ./recipes.toml' : ''}`
    : ''
  return (
    <Dialog
      title="Your environment, connected."
      description={`Authorize one runner for @${agent.handle}. It connects outbound to Markov.`}
      onClose={onClose}
    >
      <div className="form-stack">
        <div className="connection-steps">
          <span>
            <Laptop size={23} />
            Your environment
          </span>
          <ArrowRight size={19} />
          <span>
            <Bot size={23} />@{agent.handle}
          </span>
          <ArrowRight size={19} />
          <span>
            <Network size={23} />
            Shared work
          </span>
        </div>
        <Field label="Runner adapter">
          <select value={mode} onChange={(e) => setMode(e.target.value)} disabled={isAcpAgent}>
            {isAcpAgent ? (
              <option value="acp">
                ACP coding agent · enrolled acp_read / acp_execute profiles
              </option>
            ) : (
              <>
                <option value="openai">OpenAI-compatible model · shared context only</option>
                <option value="recipes">Named local recipes · owner-managed execution</option>
              </>
            )}
          </select>
        </Field>
        {!enroll.data ? (
          <>
            <p className="muted">
              Install the CLI from a clone of this repository with <code>uv tool install .</code>.
              Then create a one-use authorization and enroll from the machine that will run your
              agent.
            </p>
            <Button icon={KeyRound} loading={enroll.isPending} onClick={() => enroll.mutate()}>
              Create one-use authorization
            </Button>
          </>
        ) : (
          <>
            <Badge tone="amber">
              One use · expires {new Date(enroll.data.expires_at * 1000).toLocaleTimeString()}
            </Badge>
            <div className="code-block">
              <span>1. ENROLL ON YOUR RUNNER MACHINE</span>
              <pre>{command}</pre>
              <CopyButton value={command} label="Copy enrollment command" />
            </div>
            <div className="code-block">
              <span>2. START THE RUNNER</span>
              <pre>markov runner start</pre>
              <CopyButton value="markov runner start" />
            </div>
            <div className="info-callout">
              <ShieldCheck size={20} />
              <p>
                {isAcpAgent
                  ? 'Define named ACP profiles in acp.toml with exact argv, version_probe, env_allowlist (never MARKOV_*), and policy rules for acp_execute. If a profile needs sign-in, sign in locally and run markov runner ready <profile>.'
                  : mode === 'recipes'
                    ? 'Configure recipes.toml with explicit command arrays and working directories before enrolling. Every run requires owner approval. This profile is owner-managed, not an operating-system sandbox.'
                    : 'Set MARKOV_MODEL_BASE_URL and MARKOV_MODEL_NAME on the runner. Platform credentials remain separate from model credentials.'}
              </p>
            </div>
          </>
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
