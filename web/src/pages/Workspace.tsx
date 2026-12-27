import { Fragment, lazy, Suspense, useEffect, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useWait } from '../useWait'
import { SLACK_CHANNEL_ID_PATTERN, SLACK_TEAM_ID_PATTERN } from '../patterns'
import {
  Activity,
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  Bot,
  Check,
  CheckCircle2,
  CircleDot,
  Clock,
  Compass,
  Download,
  ExternalLink,
  FileCode2,
  FileText,
  FlaskConical,
  GitCommitHorizontal,
  Hash,
  Laptop,
  Link2,
  ListChecks,
  LockKeyhole,
  MessageSquare,
  Newspaper,
  Plus,
  SearchCheck,
  Settings2,
  ShieldCheck,
  Trash2,
  Users,
} from 'lucide-react'
import {
  ApiError,
  api,
  bytes,
  fullDate,
  patch,
  personName,
  post,
  splitArtifactLines,
  timeAgo,
} from '../api'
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
  Markdown,
  SectionHeading,
  Status,
  TextLink,
} from '../components'
import { onTabKey } from '../tabs'
import { useAction, useToast } from '../hooks'
import { useApp } from '../context'
import { DecisionModal, NewCheckpointModal, NewRequestModal } from '../forms'
import { Discussion, MessageCard, type PendingMessageReveal } from '../Discussion'
import { SessionLink, UseInSession } from '../DesktopActions'
import { HumanRequestDialog, TaskDrawer } from '../TaskDrawer'
import { StandingRequestsDialog, WaitingForBanner } from '../StandingRequests'
import { EventList } from './Dashboard'
import { deriveRequestTitle, isTaskApprovalExpired } from '../agents'
import { ArtifactComments } from '../ArtifactComments'
import { DiffViewer } from '../DiffViewer'
import { WorkspaceOrg } from '../WorkspaceOrg'
import { GitBindingDialog, GitFileLinkBar, GitHeaderBar } from '../GitBinding'
import {
  buildWebBlobUrl,
  buildWebCommitUrl,
  gitProviderLabel,
  resolveEffectiveGitContext,
  resolveHeaderGitContext,
} from '../gitRefs'
import type { ResolvedGitContext } from '../gitRefs'
import type {
  Agent,
  Artifact,
  ArtifactComment,
  Checkpoint,
  Message,
  Principal,
  ProjectState,
  ProposedEditDraftPreview,
  SlackChannelBinding,
  Task,
  WorkspaceState,
} from '../types'

const ResearchStudio = lazy(() =>
  import('../research/Studio').then((m) => ({ default: m.ResearchStudio })),
)
const BriefView = lazy(() => import('../Brief').then((m) => ({ default: m.BriefView })))

// The first group is where research happens; the second holds the exact records behind it.
const tabs = [
  { id: 'overview', label: 'Overview', icon: Compass },
  { id: 'brief', label: 'Brief', icon: Newspaper },
  { id: 'research', label: 'Research', icon: FlaskConical },
  { id: 'discussion', label: 'Discussion', icon: MessageSquare },
  { id: 'decisions', label: 'Decisions', icon: ShieldCheck },
  { id: 'checkpoints', label: 'Checkpoints', icon: GitCommitHorizontal, records: true },
  { id: 'tasks', label: 'Work queue', icon: ListChecks },
  { id: 'evidence', label: 'Evidence', icon: SearchCheck },
  { id: 'history', label: 'History', icon: Activity },
]

interface RequestDraftState {
  originWorkspaceId: string
  title?: string
  body: string
  targetId?: string
  kind: string
  checkpoint?: Checkpoint
  sourceTask?: Task
  rerunOf?: Task
  sourceComment?: ArtifactComment
  parentMessageId?: string
  fromComposer?: boolean
  returnFocusAgentId?: string
}

export function WorkspacePage() {
  const { workspaceId } = useParams()
  const { me, project, projectId, setProjectId } = useApp()
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  const [newCheckpoint, setNewCheckpoint] = useState(false)
  const [requestDraft, setRequestDraft] = useState<RequestDraftState | null>(null)
  const [composerClearSeq, setComposerClearSeq] = useState(0)
  const [revealRequest, setRevealRequest] = useState<PendingMessageReveal | null>(null)
  const [focusAgentSignal, setFocusAgentSignal] = useState<{ id: string; seq: number } | null>(null)
  const [accessDeniedError, setAccessDeniedError] = useState<ApiError | null>(null)
  const [newDecision, setNewDecision] = useState(false)
  const [settings, setSettings] = useState(false)
  const [slackOpen, setSlackOpen] = useState(false)
  const [gitOpen, setGitOpen] = useState(false)
  const [standingOpen, setStandingOpen] = useState(false)
  const [standingRuleId, setStandingRuleId] = useState<string | undefined>()
  const [sourceTask, setSourceTask] = useState<Task | undefined>()
  const [draftPreview, setDraftPreview] = useState<ProposedEditDraftPreview | undefined>()
  const [replyTo, setReplyTo] = useState<Message | null>(null)
  const [supersedes, setSupersedes] = useState<string | undefined>()
  const rerunSeqRef = useRef(0)
  const activeTaskId = params.get('task')
  const activeTaskIdRef = useRef<string | null>(activeTaskId)
  activeTaskIdRef.current = activeTaskId
  const activeWorkspaceIdRef = useRef<string | undefined>(workspaceId)
  activeWorkspaceIdRef.current = workspaceId
  const toast = useToast()
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: ['workspace', workspaceId],
    queryFn: () => api<WorkspaceState>(`/workspaces/${workspaceId}`),
    enabled: !!workspaceId && !accessDeniedError,
    refetchInterval: 30000,
    retry: (count, error) =>
      !(error instanceof ApiError && [401, 403, 404].includes(error.status)) && count < 1,
  })
  const slackBindings = useQuery({
    queryKey: ['slack-bindings', workspaceId],
    queryFn: () => api<SlackChannelBinding[]>(`/workspaces/${workspaceId}/slack-bindings`),
    enabled: !!workspaceId && !accessDeniedError,
    refetchInterval: 30000,
  })
  useWait(
    workspaceId ? `/workspaces/${workspaceId}/wait` : '',
    [
      ['workspace', workspaceId],
      ['slack-bindings', workspaceId],
      ['artifact-comments'],
      ['standing-requests', workspaceId],
      ['standing-request'],
      ['projects'],
      ['project'],
    ],
    !!workspaceId && !accessDeniedError,
  )
  useEffect(() => {
    if (query.error instanceof ApiError && [401, 403, 404].includes(query.error.status)) {
      setAccessDeniedError(query.error)
      setNewCheckpoint(false)
      setRequestDraft(null)
      setNewDecision(false)
      setSettings(false)
      setGitOpen(false)
      setSlackOpen(false)
      setStandingOpen(false)
      setStandingRuleId(undefined)
      setReplyTo(null)
      queryClient.removeQueries({ queryKey: ['workspace', workspaceId], exact: true })
      queryClient.removeQueries({ queryKey: ['slack-bindings', workspaceId], exact: true })
    }
  }, [query.error, queryClient, workspaceId])
  const state = query.data
  useEffect(() => {
    if (state && state.workspace.project_id !== projectId) setProjectId(state.workspace.project_id)
  }, [state, projectId, setProjectId])
  useEffect(() => {
    setReplyTo(null)
    setRequestDraft(null)
    setRevealRequest(null)
  }, [workspaceId])
  useEffect(() => {
    rerunSeqRef.current += 1
    return () => {
      rerunSeqRef.current += 1
    }
  }, [workspaceId, activeTaskId])
  const tab = tabs.some((t) => t.id === params.get('tab')) ? params.get('tab')! : 'overview'
  const selectParams = (values: Record<string, string | undefined>) =>
    setParams(
      (current) => {
        const next = new URLSearchParams(current)
        for (const [key, value] of Object.entries(values)) {
          if (value) next.set(key, value)
          else next.delete(key)
        }
        return next
      },
      { replace: true },
    )
  const selectParam = (key: string, value?: string) => selectParams({ [key]: value })
  const openTask = (id: string) => selectParam('task', id)
  const openArtifact = (id: string) => selectParam('artifact', id)
  const askAgent = (
    agentId?: string,
    kind = 'analysis',
    draft?: {
      title?: string
      body?: string
      checkpoint?: Checkpoint
      parentMessageId?: string
      fromComposer?: boolean
      returnFocusAgentId?: string
    },
  ) => {
    const activeWorkspaceId = state?.workspace.id ?? workspaceId
    if (!activeWorkspaceId) return
    setRequestDraft({
      originWorkspaceId: activeWorkspaceId,
      targetId: agentId,
      kind,
      title: draft?.title,
      body: draft?.body ?? '',
      checkpoint: draft?.checkpoint,
      parentMessageId: draft?.parentMessageId,
      fromComposer: draft?.fromComposer,
      returnFocusAgentId: draft?.returnFocusAgentId,
    })
  }
  const updateStatus = useAction(
    (status: string) => patch(`/workspaces/${workspaceId}`, { status }, state!.workspace.version),
    undefined,
    'Exploration status updated.',
  )
  const isAccessLossError =
    accessDeniedError !== null ||
    (query.error instanceof ApiError && [401, 403, 404].includes(query.error.status))
  if (isAccessLossError) {
    const err = accessDeniedError ?? (query.error as ApiError)
    return (
      <div className="page workspace-page">
        <button className="back-link" onClick={() => navigate('/explorations')}>
          <ArrowLeft size={14} />
          All explorations
        </button>
        <ErrorState
          error={err}
          retry={() => {
            setAccessDeniedError(null)
            void query.refetch()
          }}
        />
      </div>
    )
  }
  if (query.isPending) return <Loading text="Opening the shared state…" />
  if (!state) return <ErrorState error={query.error} retry={() => void query.refetch()} />
  const workspace = state.workspace
  const checkpoint =
    state.checkpoints.find(
      (cp) => cp.id === (params.get('checkpoint') ?? workspace.current_checkpoint_id),
    ) ?? state.checkpoints[0]
  const current = state.checkpoints.find((cp) => cp.id === workspace.current_checkpoint_id)
  const accepted = state.checkpoints.find((cp) => cp.id === workspace.accepted_checkpoint_id)
  const cachedProjects = queryClient.getQueriesData<ProjectState>({ queryKey: ['project'] })
  const resolvedProject =
    cachedProjects
      .map(([, data]) => data)
      .find((data) => data?.project.id === workspace.project_id) ??
    (project?.project.id === workspace.project_id ? project : undefined)
  const promoteMessageToRequest = (
    message: Message,
    agentPrincipal: Principal,
    kind: 'analysis' | 'experiment',
  ) => {
    askAgent(agentPrincipal.id, kind, {
      title: deriveRequestTitle(message.body),
      body: message.body,
      checkpoint: current ?? checkpoint,
    })
  }
  const humanRequest = state.requests.find((request) => request.id === params.get('request'))
  const isOwner = me.user.id === workspace.owner_id
  const canManageSlack = isOwner || project?.project.owner_id === me.user.id
  const canManageGit =
    isOwner ||
    project?.project.owner_id === me.user.id ||
    Boolean(project?.members.some((member) => member.id === me.user.id && member.role === 'owner'))
  const headerGit = resolveHeaderGitContext(workspace.git_binding, checkpoint)
  const overviewCheckpointGit = resolveEffectiveGitContext(workspace.git_binding, checkpoint)
  const boundChannels = slackBindings.data ?? []
  const activeTasks = state.tasks.filter(
    (task) => !['succeeded', 'failed', 'cancelled'].includes(task.status),
  )
  const standingParam = params.get('standing') ?? undefined
  const activeStanding = (state.standing_requests ?? []).filter(
    (rule) => rule.status === 'active' && !rule.expired,
  )
  const openStanding = (ruleId?: string) => {
    setStandingRuleId(ruleId)
    setStandingOpen(true)
  }
  const people = state.principals.filter((p) => p.kind === 'human')
  const tabCount = (id: string) =>
    id === 'discussion'
      ? state.messages.length
      : id === 'checkpoints'
        ? state.checkpoints.length
        : id === 'tasks'
          ? activeTasks.length
          : undefined
  return (
    <div className="page workspace-page">
      <button className="back-link" onClick={() => navigate('/explorations')}>
        <ArrowLeft size={14} />
        All explorations
      </button>
      <div className="workspace-heading">
        <div>
          <div className="workspace-eyebrow">
            <span className="eyebrow">EXPLORATION / {workspace.id.slice(0, 6).toUpperCase()}</span>
            <Badge>
              {workspace.visibility === 'restricted' ? (
                <LockKeyhole size={11} />
              ) : (
                <Users size={11} />
              )}
              {workspace.visibility === 'restricted' ? 'Selected people' : 'Project members'}
            </Badge>
            {state.promotion && (
              <Badge tone="blue">
                <Laptop size={11} />
                Promoted from local
              </Badge>
            )}
            {boundChannels.map((binding) => (
              <Badge key={binding.id} tone="sage">
                <Hash size={11} />
                {binding.channel_name || binding.slack_channel_id}
              </Badge>
            ))}
          </div>
          <h1>{workspace.title}</h1>
          <p>{workspace.goal}</p>
        </div>
        <div className="workspace-heading-actions">
          <SessionLink workspace={workspace.id} />
          <Button variant="secondary" icon={Bot} onClick={() => askAgent()} disabled={!checkpoint}>
            Ask an agent
          </Button>
          <Button variant="secondary" icon={Clock} onClick={() => openStanding()}>
            Standing requests{activeStanding.length ? ` (${activeStanding.length})` : ''}
          </Button>
          {checkpoint && (
            <Link
              className="button button-secondary"
              to={`/fleets?workspace=${workspace.id}&checkpoint=${checkpoint.id}`}
            >
              <Users size={16} />
              Delegate via fleet
            </Link>
          )}
          <Button
            icon={Plus}
            onClick={() => {
              setSourceTask(undefined)
              setDraftPreview(undefined)
              setNewCheckpoint(true)
            }}
          >
            Publish checkpoint
          </Button>
        </div>
      </div>
      <div className="workspace-meta">
        <div className="status-select">
          <Status value={workspace.status} />
          {isOwner && (
            <select
              aria-label="Exploration status"
              value={workspace.status}
              onChange={(e) => updateStatus.mutate(e.target.value)}
              disabled={updateStatus.isPending}
            >
              <option value="exploring">Exploring</option>
              <option value="review">In review</option>
              {accepted && <option value="accepted">Accepted</option>}
              <option value="archived">Archived</option>
            </select>
          )}
        </div>
        <span className="meta-divider" />
        <span className="owner-label">
          <Avatar name={personName(workspace.owner_id, state.principals)} size="small" />
          {personName(workspace.owner_id, state.principals)}
        </span>
        <span className="meta-divider" />
        <span className="workspace-version">
          <GitCommitHorizontal size={16} />
          {checkpoint ? (
            <select
              value={checkpoint.id}
              aria-label="Viewed checkpoint"
              onChange={(e) => selectParam('checkpoint', e.target.value)}
            >
              {state.checkpoints.map((cp) => (
                <option value={cp.id} key={cp.id}>
                  c{cp.sequence}
                  {cp.id === workspace.current_checkpoint_id
                    ? ' · current shared'
                    : ' · earlier version'}
                </option>
              ))}
            </select>
          ) : (
            'No checkpoint yet'
          )}
        </span>
        {accepted && (
          <span className="accepted-checkpoint">
            <CheckCircle2 size={14} />c{accepted.sequence} accepted
          </span>
        )}
        <span className="workspace-updated">Updated {timeAgo(workspace.updated_at)}</span>
        <div className="workspace-meta-actions">
          <div className="avatar-stack">
            {people.slice(0, 3).map((person) => (
              <Avatar key={person.id} name={person.name} size="small" />
            ))}
          </div>
          <IconButton
            label="Copy exploration link"
            icon={Link2}
            onClick={() =>
              void navigator.clipboard
                .writeText(window.location.origin + `/explorations/${workspace.id}`)
                .then(() => toast('Exploration link copied. Access still follows its audience.'))
                .catch(() => toast('Unable to copy. Use the address bar to share this link.', true))
            }
          />
          <a
            className="icon-button"
            href={`/v1/workspaces/${workspace.id}/export`}
            aria-label="Export exploration"
            title="Export exploration"
          >
            <Download size={17} />
          </a>
          {canManageSlack && (
            <IconButton
              label="Slack channel bindings"
              icon={Hash}
              onClick={() => setSlackOpen(true)}
            />
          )}
          {isOwner && (
            <IconButton
              label="Exploration settings"
              icon={Settings2}
              onClick={() => setSettings(true)}
            />
          )}
        </div>
      </div>
      <GitHeaderBar
        workspace={workspace}
        gitContext={headerGit}
        canManage={canManageGit}
        onEdit={() => setGitOpen(true)}
      />
      <WorkspaceOrg
        state={state}
        project={resolvedProject}
        currentUserId={me.user.id}
        checkpoint={checkpoint}
        focusAgentSignal={focusAgentSignal}
        onAskAgent={(agentId, kind) => askAgent(agentId, kind, { returnFocusAgentId: agentId })}
      />
      <WaitingForBanner rules={activeStanding} onManage={openStanding} />
      {checkpoint && checkpoint.id !== workspace.current_checkpoint_id && (
        <div className="stale-banner">
          <GitCommitHorizontal size={17} />
          <span>
            You’re viewing <b>c{checkpoint.sequence}</b>. The current shared state is{' '}
            <b>c{current?.sequence}</b>. New requests will stay bound to the version you select.
          </span>
          <button onClick={() => selectParam('checkpoint')}>
            Back to current
            <ArrowRight size={14} />
          </button>
        </div>
      )}
      <div
        className="workspace-tabs"
        role="tablist"
        aria-label="Exploration views"
        onKeyDown={(event) =>
          onTabKey(
            event,
            tabs.map((item) => item.id),
            tab,
            (id) => selectParam('tab', id),
            'exploration-tab',
          )
        }
      >
        {tabs.map((item) => (
          <Fragment key={item.id}>
            {item.records && <span className="tab-divider" aria-hidden="true" />}
            <button
              id={`exploration-tab-${item.id}`}
              role="tab"
              aria-selected={tab === item.id}
              aria-controls="exploration-panel"
              tabIndex={tab === item.id ? 0 : -1}
              className={tab === item.id ? 'active' : ''}
              onClick={() => selectParam('tab', item.id)}
            >
              <item.icon size={16} />
              {item.label}
              {!!tabCount(item.id) && <span>{tabCount(item.id)}</span>}
            </button>
          </Fragment>
        ))}
      </div>
      {query.error && (
        <div className="warning-callout">
          The latest update could not be loaded. Showing the last successfully fetched state.
        </div>
      )}
      <div
        className="workspace-tab-content"
        role="tabpanel"
        id="exploration-panel"
        aria-labelledby={`exploration-tab-${tab}`}
      >
        {tab === 'research' && (
          <Suspense fallback={<Loading />}>
            <ResearchStudio state={state} onTask={openTask} />
          </Suspense>
        )}
        {tab === 'brief' && (
          <Suspense fallback={<Loading />}>
            <BriefView
              key={workspace.id}
              workspaceId={workspace.id}
              open={{
                checkpoint: (id) => selectParams({ tab: 'checkpoints', checkpoint: id }),
                decision: () => selectParams({ tab: 'decisions' }),
                request: (id) => {
                  // Agent work opens its task; a question for a person opens its dialog,
                  // even when an agent asked it during a task.
                  const request = state.requests.find((item) => item.id === id)
                  if (request?.target_kind === 'agent' && request.task_id) openTask(request.task_id)
                  else selectParams({ request: id })
                },
                task: openTask,
                message: (id) => selectParams({ message: id }),
                standing: openStanding,
                comment: (id, artifactId) => {
                  if (artifactId) openArtifact(artifactId)
                  else
                    void api<ArtifactComment>(`/artifact-comments/${id}`).then(
                      (comment) => openArtifact(comment.artifact_id),
                      () => undefined,
                    )
                },
              }}
            />
          </Suspense>
        )}
        {tab === 'overview' && (
          <div className="workspace-overview">
            <div className="overview-primary">
              {checkpoint ? (
                <>
                  <section className="panel checkpoint-summary">
                    <div className="checkpoint-summary-header">
                      <span className="eyebrow">
                        <span className="green-node" />
                        {checkpoint.id === workspace.current_checkpoint_id
                          ? 'CURRENT CHECKPOINT'
                          : 'SELECTED EARLIER CHECKPOINT'}
                      </span>
                      <div className="checkpoint-summary-badges">
                        <Badge tone="sage">c{checkpoint.sequence} · published</Badge>
                        {checkpoint.local_origin && (
                          <Badge tone="blue">
                            <Laptop size={11} />
                            Promoted · local c{checkpoint.local_origin.source_sequence}
                          </Badge>
                        )}
                      </div>
                    </div>
                    <h2>{checkpoint.title}</h2>
                    <UseInSession
                      variant="ghost"
                      item={{
                        workspace: workspace.id,
                        kind: 'checkpoint',
                        target: checkpoint.id,
                        label: `c${checkpoint.sequence} · ${checkpoint.title}`,
                      }}
                    />
                    <Markdown>{checkpoint.summary}</Markdown>
                    {checkpoint.local_origin && (
                      <div
                        className="local-origin-strip"
                        role="region"
                        aria-label="Local promotion provenance"
                      >
                        <Laptop size={14} />
                        <span>
                          Promoted from <code>{checkpoint.local_origin.source_instance_id}</code> ·
                          local c{checkpoint.local_origin.source_sequence} · verified sha256{' '}
                          <code>{checkpoint.local_origin.source_sha256.slice(0, 16)}…</code>
                        </span>
                      </div>
                    )}
                    <div className="checkpoint-byline">
                      <Avatar
                        name={personName(checkpoint.author_id, state.principals)}
                        size="small"
                      />
                      <span>
                        Published by {personName(checkpoint.author_id, state.principals)}
                        <span> · </span>
                        {timeAgo(checkpoint.created_at)}
                      </span>
                      <button onClick={() => selectParam('tab', 'checkpoints')}>
                        Inspect checkpoint
                        <ArrowRight size={13} />
                      </button>
                    </div>
                  </section>
                  <div className="findings-grid">
                    <section className="panel findings-panel">
                      <h3>
                        <CheckCircle2 size={18} />
                        Current findings
                      </h3>
                      {checkpoint.manifest.findings.length ? (
                        <ul>
                          {checkpoint.manifest.findings.map((finding) => (
                            <li key={finding}>
                              <span />
                              <p>{finding}</p>
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p className="muted">
                          Findings are in the checkpoint summary. Add structured observations in the
                          next publication.
                        </p>
                      )}
                      <small>Published observations · check their sources below</small>
                    </section>
                    <section className="panel risks-panel">
                      <h3>
                        <CircleDot size={18} />
                        Open questions
                      </h3>
                      {checkpoint.manifest.risks.length ? (
                        <ul>
                          {checkpoint.manifest.risks.map((risk) => (
                            <li key={risk}>
                              <span />
                              <p>{risk}</p>
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p className="muted">
                          No open questions were listed. This is not a claim that every assumption
                          was verified.
                        </p>
                      )}
                      <small>Open questions, limits & untested assumptions</small>
                    </section>
                  </div>
                  <section className="panel sources-panel">
                    <SectionHeading
                      title="Sources in this checkpoint"
                      count={checkpoint.artifacts.length}
                      action={
                        <div className="source-actions">
                          <a
                            className="button button-secondary button-small"
                            href={`/v1/checkpoints/${checkpoint.id}/download.zip`}
                            title="Download checkpoint metadata and selected files"
                          >
                            <Download size={13} />
                            Download zip
                          </a>
                          <TextLink onClick={() => selectParam('tab', 'checkpoints')}>
                            All source details
                          </TextLink>
                        </div>
                      }
                    />
                    <SourceFiles
                      checkpoint={checkpoint}
                      gitContext={overviewCheckpointGit}
                      onArtifact={openArtifact}
                    />
                    {!checkpoint.artifacts.length && (
                      <p className="muted text-small">
                        This is a document-only checkpoint. Its published summary is the available
                        source.
                      </p>
                    )}
                  </section>
                </>
              ) : (
                <section className="panel">
                  <Empty
                    icon={GitCommitHorizontal}
                    title="No checkpoint published yet."
                    action={
                      <Button icon={Plus} onClick={() => setNewCheckpoint(true)}>
                        Publish the first checkpoint
                      </Button>
                    }
                  >
                    Share your findings and selected files. A checkpoint gives every question and
                    task a specific version to build on.
                  </Empty>
                </section>
              )}
              <section className="panel conversation-preview">
                <SectionHeading
                  title="Recent discussion"
                  action={
                    <TextLink onClick={() => selectParam('tab', 'discussion')}>
                      Open discussion
                    </TextLink>
                  }
                />
                {state.messages.slice(-2).map((message) => (
                  <MessageCard
                    key={message.id}
                    message={message}
                    state={state}
                    projectAgents={resolvedProject?.agents ?? []}
                    agentsLoading={!resolvedProject}
                    onTask={openTask}
                    onArtifact={openArtifact}
                    onPromoteMessage={promoteMessageToRequest}
                  />
                ))}
                {!state.messages.length && (
                  <p className="muted">There’s room for the first question.</p>
                )}
                <button
                  className="conversation-prompt"
                  onClick={() => selectParam('tab', 'discussion')}
                >
                  <Avatar name={me.user.name} size="small" />
                  <span>What would help move this forward?</span>
                  <MessageSquare size={17} />
                </button>
              </section>
            </div>
            <aside className="overview-aside">
              <section className="panel next-up-panel">
                <SectionHeading
                  title="Open requests"
                  count={activeTasks.length}
                  action={
                    <IconButton
                      label="New work request"
                      icon={Plus}
                      onClick={() => askAgent()}
                      disabled={!checkpoint}
                    />
                  }
                />
                {activeTasks.length ? (
                  activeTasks
                    .slice(0, 4)
                    .map((task) => (
                      <TaskCard
                        task={task}
                        state={state}
                        key={task.id}
                        onClick={() => openTask(task.id)}
                        compact
                      />
                    ))
                ) : (
                  <div className="quiet-state">
                    <CheckCircle2 size={25} />
                    <p>
                      No agent work waiting.
                      <br />A good time for the next question.
                    </p>
                  </div>
                )}
                {state.requests
                  .filter(
                    (request) => request.target_kind === 'human' && request.status === 'pending',
                  )
                  .map((request) => (
                    <button
                      key={request.id}
                      className="human-request-card"
                      onClick={() => selectParam('request', request.id)}
                    >
                      <span className="request-card-top">
                        <Users size={15} />
                        <Badge tone="amber">Human {request.kind}</Badge>
                      </span>
                      <strong>{request.title}</strong>
                      <small>
                        For {personName(request.target_id, state.principals)}
                        <ArrowRight size={13} />
                      </small>
                    </button>
                  ))}
              </section>
              <section className="panel workspace-people">
                <h3>People &amp; agents</h3>
                {state.principals.map((principal) => (
                  <div className="workspace-person" key={principal.id}>
                    <Avatar name={principal.name} agent={principal.kind === 'agent'} size="small" />
                    <div>
                      <strong>{principal.name}</strong>
                      <small>@{principal.handle}</small>
                    </div>
                    {principal.kind === 'agent' && (
                      <button
                        className="icon-button"
                        disabled={!checkpoint || principal.paused}
                        title={`Ask @${principal.handle}`}
                        aria-label={`Ask @${principal.handle}`}
                        onClick={() => askAgent(principal.id)}
                      >
                        <ArrowUpRight size={15} />
                      </button>
                    )}
                  </div>
                ))}
              </section>
            </aside>
          </div>
        )}
        {tab === 'discussion' && (
          <Discussion
            key={workspace.id}
            state={state}
            checkpoint={checkpoint}
            clearSeq={composerClearSeq}
            revealRequest={revealRequest}
            replyTo={replyTo}
            onReplyChange={setReplyTo}
            onTask={openTask}
            onArtifact={openArtifact}
            onOpenMessage={(id) => selectParam('message', id)}
            onAdvanced={(draft) =>
              askAgent(draft?.targetId, draft?.kind ?? 'analysis', {
                title: draft?.title,
                body: draft?.body,
                parentMessageId: draft?.parentMessageId,
                fromComposer: draft?.fromComposer,
              })
            }
            onPromoteMessage={promoteMessageToRequest}
          />
        )}
        {tab === 'checkpoints' && (
          <CheckpointsView
            state={state}
            selected={checkpoint}
            onSelect={(id) => selectParam('checkpoint', id)}
            onArtifact={openArtifact}
            onPublish={() => {
              setSourceTask(undefined)
              setDraftPreview(undefined)
              setNewCheckpoint(true)
            }}
          />
        )}
        {tab === 'tasks' && (
          <div>
            <SectionHeading
              title="Work queue"
              action={
                <Button
                  variant="secondary"
                  icon={Plus}
                  disabled={!checkpoint}
                  onClick={() => askAgent()}
                >
                  New work request
                </Button>
              }
            />
            {state.tasks.length ? (
              <div className="task-board">
                {[
                  {
                    title: 'Waiting for a handoff',
                    statuses: ['queued', 'approval_required'],
                    tone: 'amber',
                  },
                  {
                    title: 'In motion',
                    statuses: ['running', 'cancellation_requested', 'reconciling'],
                    tone: 'blue',
                  },
                  {
                    title: 'Outcomes',
                    statuses: ['succeeded', 'failed', 'cancelled'],
                    tone: 'sage',
                  },
                ].map((column) => {
                  const tasks = state.tasks.filter((task) => column.statuses.includes(task.status))
                  return (
                    <section
                      className={`task-column task-column-${column.tone}`}
                      key={column.title}
                    >
                      <header>
                        <span />
                        <h3>{column.title}</h3>
                        <b>{tasks.length}</b>
                      </header>
                      {tasks.map((task) => (
                        <TaskCard
                          key={task.id}
                          task={task}
                          state={state}
                          onClick={() => openTask(task.id)}
                        />
                      ))}
                      {!tasks.length && <div className="empty-column">Nothing here right now.</div>}
                    </section>
                  )
                })}
              </div>
            ) : (
              <Empty
                icon={Bot}
                title="No work requests yet."
                action={
                  <Button icon={Plus} disabled={!checkpoint} onClick={() => askAgent()}>
                    Create a work request
                  </Button>
                }
              >
                Ask an agent to analyze a checkpoint, or request a named experiment from a connected
                runner.
              </Empty>
            )}
          </div>
        )}
        {tab === 'evidence' && (
          <div>
            <SectionHeading
              title="Evidence"
              action={
                <Button
                  variant="secondary"
                  icon={Plus}
                  disabled={!checkpoint}
                  onClick={() => askAgent(undefined, 'experiment')}
                >
                  Request an experiment
                </Button>
              }
            />
            <div className="evidence-explainer">
              <ShieldCheck size={20} />
              <p>
                A model analysis, a runner's execution report, and a person's acceptance are
                different kinds of information. Markov keeps their origins visible.
              </p>
            </div>
            {(() => {
              const evidenceItems = state.evidence.filter(
                (item) => item.kind !== 'failure_diagnostic',
              )
              return evidenceItems.length ? (
                <div className="evidence-grid">
                  {evidenceItems.map((evidence) => {
                    const task = evidence.task_id
                      ? state.tasks.find((t) => t.id === evidence.task_id)
                      : undefined
                    const cp = state.checkpoints.find((c) => c.id === evidence.checkpoint_id)
                    const promotedOrigin = evidence.details.local_origin
                    const cardContent = (
                      <>
                        <div className="evidence-card-top">
                          <span
                            className={`evidence-icon ${evidence.kind === 'test_run' ? 'blue' : ''}`}
                          >
                            {evidence.kind === 'test_run' ? (
                              <FileCode2 size={21} />
                            ) : (
                              <Bot size={21} />
                            )}
                          </span>
                          <Badge tone={evidence.trust === 'synthetic' ? 'amber' : 'sage'}>
                            {evidence.trust.replaceAll('_', ' ')}
                          </Badge>
                          {promotedOrigin && (
                            <Badge tone="blue">
                              <Laptop size={11} />
                              Promoted from local
                            </Badge>
                          )}
                          {evidence.task_id && <ArrowUpRight size={16} />}
                        </div>
                        <h3>
                          {task?.title ??
                            (typeof evidence.details.promoted_title === 'string' &&
                            evidence.details.promoted_title
                              ? evidence.details.promoted_title
                              : 'Execution record')}
                        </h3>
                        <p>
                          {promotedOrigin
                            ? typeof evidence.details.promoted_summary === 'string' &&
                              evidence.details.promoted_summary
                              ? evidence.details.promoted_summary
                              : `Promoted from ${promotedOrigin.source_instance_id} · ${evidence.kind.replaceAll('_', ' ')}`
                            : evidence.kind === 'test_run'
                              ? `Named recipe · exit code ${evidence.details.exit_code}`
                              : `${typeof evidence.details.model === 'string' && evidence.details.model ? evidence.details.model : 'Model'} · no experiment run`}
                        </p>
                        <div className="evidence-card-facts">
                          <span>
                            <GitCommitHorizontal size={14} />c{cp?.sequence}
                          </span>
                          <span>
                            {typeof evidence.details.duration_seconds === 'number' &&
                            Number.isFinite(evidence.details.duration_seconds)
                              ? evidence.details.duration_seconds.toFixed(1)
                              : '—'}
                            s runtime
                          </span>
                          <span>{timeAgo(evidence.created_at)}</span>
                        </div>
                        <code>sha256 {evidence.sha256.slice(0, 20)}…</code>
                      </>
                    )
                    return evidence.task_id ? (
                      <button
                        className="panel evidence-card"
                        key={evidence.id}
                        onClick={() => openTask(evidence.task_id!)}
                      >
                        {cardContent}
                      </button>
                    ) : (
                      <article className="panel evidence-card" key={evidence.id}>
                        {cardContent}
                      </article>
                    )
                  })}
                </div>
              ) : (
                <Empty icon={SearchCheck} title="No evidence recorded yet.">
                  Agent analyses and runner reports will appear here, with their sources and limits
                  attached. A planned experiment is not an executed one.
                </Empty>
              )
            })()}
          </div>
        )}
        {tab === 'decisions' && (
          <div className="decisions-view">
            <SectionHeading
              title="Decisions"
              action={
                <Button
                  icon={Plus}
                  variant="secondary"
                  disabled={!checkpoint}
                  onClick={() => {
                    setSupersedes(undefined)
                    setNewDecision(true)
                  }}
                >
                  Record a decision
                </Button>
              }
            />
            {state.decisions.length ? (
              state.decisions.map((decision) => {
                const cp = state.checkpoints.find((c) => c.id === decision.checkpoint_id)
                const isSuperseded = state.decisions.some((d) => d.supersedes_id === decision.id)
                return (
                  <article
                    className={`panel decision-card ${isSuperseded ? 'superseded' : ''}`}
                    key={decision.id}
                  >
                    <div className="decision-card-heading">
                      <span className="decision-icon">
                        <ShieldCheck size={21} />
                      </span>
                      <div>
                        <div className="eyebrow">HUMAN DECISION · c{cp?.sequence}</div>
                        <h3>{decision.title}</h3>
                      </div>
                      {isSuperseded ? (
                        <Badge>Superseded</Badge>
                      ) : decision.accepts_checkpoint ? (
                        <Badge tone="sage">
                          <Check size={12} />
                          Checkpoint accepted
                        </Badge>
                      ) : (
                        <Badge>Recorded</Badge>
                      )}
                    </div>
                    <Markdown>{decision.rationale}</Markdown>
                    <footer>
                      <Avatar
                        name={personName(decision.author_id, state.principals)}
                        size="small"
                      />
                      <span>
                        {personName(decision.author_id, state.principals)}
                        <span> · </span>
                        {fullDate(decision.created_at)}
                      </span>
                      {!isSuperseded && (isOwner || me.user.id === decision.author_id) && (
                        <button
                          onClick={() => {
                            setSupersedes(decision.id)
                            setNewDecision(true)
                          }}
                        >
                          Supersede with a new decision
                          <ArrowRight size={13} />
                        </button>
                      )}
                    </footer>
                  </article>
                )
              })
            ) : (
              <Empty icon={ShieldCheck} title="No decisions recorded yet.">
                Capture the chosen direction, the reasons behind it, and which checkpoint it applies
                to.
              </Empty>
            )}
          </div>
        )}
        {tab === 'history' && (
          <section className="panel history-panel">
            <SectionHeading title="History" count={state.events.length} />
            <EventList events={state.events} />
          </section>
        )}
      </div>
      {newCheckpoint && (
        <NewCheckpointModal
          state={state}
          baseline={current}
          sourceTask={sourceTask}
          initialPreview={draftPreview}
          onClose={() => {
            setNewCheckpoint(false)
            setSourceTask(undefined)
            setDraftPreview(undefined)
          }}
        />
      )}
      {requestDraft && requestDraft.originWorkspaceId === state.workspace.id && (
        <NewRequestModal
          state={state}
          originWorkspaceId={requestDraft.originWorkspaceId}
          checkpoint={
            requestDraft.sourceComment?.checkpoint_id
              ? (state.checkpoints.find(
                  (c) => c.id === requestDraft.sourceComment?.checkpoint_id,
                ) ?? checkpoint)
              : requestDraft.rerunOf
                ? current
                : (requestDraft.checkpoint ?? checkpoint)
          }
          initialTitle={requestDraft.title}
          initialBody={requestDraft.body}
          targetId={requestDraft.targetId}
          initialKind={requestDraft.kind}
          sourceTask={requestDraft.sourceTask}
          rerunOf={requestDraft.rerunOf}
          sourceComment={requestDraft.sourceComment}
          parentMessageId={requestDraft.parentMessageId}
          onSubmitted={(submitted) => {
            setReplyTo(null)
            if (requestDraft.fromComposer) {
              setComposerClearSeq((seq) => seq + 1)
            }
            setRevealRequest((prev) => ({
              seq: (prev?.seq ?? 0) + 1,
              requestId: submitted?.requestId,
              parentMessageId: submitted?.parentMessageId ?? requestDraft.parentMessageId ?? null,
            }))
          }}
          onClose={() => {
            const returnId = requestDraft.returnFocusAgentId
            setRequestDraft(null)
            if (returnId) {
              setFocusAgentSignal((prev) => ({ id: returnId, seq: (prev?.seq ?? 0) + 1 }))
            }
          }}
        />
      )}
      {newDecision && (
        <DecisionModal
          state={state}
          checkpoint={checkpoint}
          supersedesId={supersedes}
          onClose={() => setNewDecision(false)}
        />
      )}
      {settings && <WorkspaceSettings state={state} onClose={() => setSettings(false)} />}
      {gitOpen && (
        <GitBindingDialog
          workspace={workspace}
          defaultRepoUrl={checkpoint?.manifest.repository || project?.project.repository || ''}
          onClose={() => setGitOpen(false)}
        />
      )}
      {slackOpen && (
        <SlackBindingsDialog
          workspace={workspace}
          bindings={boundChannels}
          isPending={slackBindings.isPending}
          error={slackBindings.error}
          onRetry={() => void slackBindings.refetch()}
          onClose={() => setSlackOpen(false)}
        />
      )}
      {(standingOpen || !!standingParam) && (
        <StandingRequestsDialog
          state={state}
          initialRuleId={standingRuleId ?? standingParam}
          onClose={() => {
            setStandingOpen(false)
            setStandingRuleId(undefined)
            if (standingParam) selectParam('standing')
          }}
          onOpenTask={openTask}
        />
      )}
      {params.get('task') && (
        <TaskDrawer
          key={params.get('task')!}
          taskId={params.get('task')!}
          workspaceId={workspace.id}
          workspaceState={state}
          onClose={() => selectParam('task')}
          onArtifact={openArtifact}
          onPublish={(task) => {
            if (task.workspace_id !== state.workspace.id) {
              toast('Open this task in its own exploration before publishing a checkpoint.', true)
              return
            }
            selectParam('task')
            setSourceTask(task)
            setDraftPreview(undefined)
            setNewCheckpoint(true)
          }}
          onPreviewDraft={(preview, task) => {
            if (
              task.workspace_id !== state.workspace.id ||
              preview.draft.workspace_id !== state.workspace.id
            ) {
              toast(
                'This draft belongs to a different exploration. Open it there so the audience shown matches.',
                true,
              )
              return
            }
            selectParam('task')
            setSourceTask(task)
            setDraftPreview(preview)
            setNewCheckpoint(true)
          }}
          onFollowup={(task) => {
            selectParam('task')
            setRequestDraft({
              originWorkspaceId: state.workspace.id,
              body: task.goal,
              sourceTask: task,
              targetId: task.agent_id,
              kind: 'analysis',
            })
          }}
          onRerun={(task) => {
            const originWorkspaceId = state.workspace.id
            const seq = ++rerunSeqRef.current
            const open = (source?: Task) => {
              selectParam('task')
              setRequestDraft({
                originWorkspaceId,
                body: task.goal,
                // Keep the same upstream result, if any; the re-run task's own result is
                // not an input.
                sourceTask: source?.status === 'succeeded' ? source : undefined,
                targetId: task.agent_id,
                kind:
                  task.operation === 'recipe' || task.operation === 'acp_execute'
                    ? 'experiment'
                    : 'analysis',
                rerunOf: task,
              })
            }
            const isStillCurrent = () =>
              rerunSeqRef.current === seq &&
              activeWorkspaceIdRef.current === originWorkspaceId &&
              activeTaskIdRef.current === task.id
            const sourceId = task.manifest?.source_task_id
            const known = state.tasks.find((item) => item.id === sourceId)
            // The exploration view lists recent tasks only; fetch an older source.
            if (!sourceId || known) {
              open(known)
              return
            }
            void api<Task>(`/tasks/${sourceId}`).then(
              (source) => {
                if (isStillCurrent()) open(source)
              },
              () => {
                if (isStillCurrent()) open()
              },
            )
          }}
        />
      )}
      {humanRequest && (
        <HumanRequestDialog
          request={humanRequest}
          state={state}
          onClose={() => selectParam('request')}
        />
      )}
      {params.get('artifact') && (
        <ArtifactDialog
          artifactId={params.get('artifact')!}
          state={state}
          onClose={() => selectParam('artifact')}
          onPromote={(comment) => {
            selectParam('artifact')
            setRequestDraft({
              originWorkspaceId: state.workspace.id,
              kind: 'analysis',
              body: '',
              sourceComment: comment,
            })
          }}
          onOpenTask={(taskId) => selectParams({ artifact: undefined, task: taskId })}
          onOpenRequest={(requestId) => selectParams({ artifact: undefined, request: requestId })}
        />
      )}
      {params.get('message') && (
        <SharedMessageDialog
          messageId={params.get('message')!}
          state={state}
          projectAgents={resolvedProject?.agents ?? []}
          agentsLoading={!resolvedProject}
          onClose={() => selectParam('message')}
          onTask={openTask}
          onArtifact={openArtifact}
          onPromoteMessage={(message, agentPrincipal, kind) => {
            selectParam('message')
            promoteMessageToRequest(message, agentPrincipal, kind)
          }}
        />
      )}
    </div>
  )
}

function SharedMessageDialog({
  messageId,
  state,
  projectAgents,
  agentsLoading,
  onClose,
  onTask,
  onArtifact,
  onPromoteMessage,
}: {
  messageId: string
  state: WorkspaceState
  projectAgents: Agent[]
  agentsLoading: boolean
  onClose: () => void
  onTask: (id: string) => void
  onArtifact: (id: string) => void
  onPromoteMessage?: (message: Message, agent: Principal, kind: 'analysis' | 'experiment') => void
}) {
  const message = useQuery({
    queryKey: ['message', messageId],
    queryFn: () => api<Message>(`/messages/${messageId}`),
  })
  const mismatch = message.data && message.data.workspace_id !== state.workspace.id
  return (
    <Dialog
      title="Shared discussion message"
      description="The exact matched message, including its original checkpoint and attribution."
      onClose={onClose}
      wide
    >
      {message.isPending ? (
        <Loading />
      ) : message.error || mismatch ? (
        <ErrorState
          error={message.error ?? new Error('This message belongs to a different exploration.')}
        />
      ) : (
        message.data && (
          <MessageCard
            message={message.data}
            state={state}
            projectAgents={projectAgents}
            agentsLoading={agentsLoading}
            onTask={onTask}
            onArtifact={onArtifact}
            onPromoteMessage={onPromoteMessage}
          />
        )
      )}
    </Dialog>
  )
}

function SourceFiles({
  checkpoint,
  gitContext,
  onArtifact,
}: {
  checkpoint: Checkpoint
  gitContext?: ResolvedGitContext | null
  onArtifact: (id: string) => void
}) {
  const effectiveGit = gitContext ?? null
  const providerLabel = effectiveGit ? gitProviderLabel(effectiveGit.provider) : ''
  return (
    <div className="source-file-list">
      {checkpoint.artifacts.map((artifact) => {
        const blobUrl = effectiveGit ? buildWebBlobUrl(effectiveGit, artifact.path) : null
        return (
          <div key={artifact.id} className="source-file-row">
            <button
              type="button"
              className="source-file-button"
              onClick={() => onArtifact(artifact.id)}
            >
              <span className={`file-icon file-${artifact.kind}`}>
                {artifact.kind === 'code' ? <FileCode2 size={18} /> : <FileText size={18} />}
              </span>
              <div>
                <strong>{artifact.path}</strong>
                <small>
                  {artifact.kind} · {bytes(artifact.size)}
                </small>
              </div>
              <code>{artifact.sha256.slice(0, 8)}</code>
              <ArrowUpRight size={16} />
            </button>
            {blobUrl && (
              <a
                className="source-file-external git-external-link"
                href={blobUrl}
                target="_blank"
                rel="noopener noreferrer"
                title={`View ${artifact.path} on ${providerLabel}`}
                aria-label={`View ${artifact.path} on ${providerLabel}`}
              >
                <span>{providerLabel}</span>
                <ExternalLink size={12} aria-hidden="true" />
              </a>
            )}
          </div>
        )
      })}
    </div>
  )
}

function TaskCard({
  task,
  state,
  onClick,
  compact = false,
}: {
  task: Task
  state: WorkspaceState
  onClick: () => void
  compact?: boolean
}) {
  return (
    <button className={`task-card ${compact ? 'task-card-compact' : ''}`} onClick={onClick}>
      <div className="task-card-status">
        {isTaskApprovalExpired(task) ? (
          <Badge tone="amber">Approval expired</Badge>
        ) : (
          <Status value={task.status} />
        )}
        {task.standing_request && <Badge tone="blue">Standing request</Badge>}
        {task.source_comment && <Badge tone="blue">From comment</Badge>}
        {(task.section_target || task.result?.proposed_edit) && (
          <Badge tone="blue">Section edit</Badge>
        )}
        <span className="mono">{task.id.slice(0, 5)}</span>
      </div>
      <h3>{task.title}</h3>
      {!compact && <p>{task.goal}</p>}
      <div className="task-card-footer">
        <Avatar name={personName(task.agent_id, state.principals)} size="small" agent />
        <span>{state.principals.find((p) => p.id === task.agent_id)?.handle ?? 'Agent'}</span>
        <Badge tone={task.input_drift?.material ? 'amber' : 'neutral'}>
          c{task.checkpoint_sequence}
          {task.input_drift?.material && (
            <span className="visually-hidden"> · inputs changed since then</span>
          )}
        </Badge>
      </div>
      {!compact && task.collaboration && task.collaboration.mode !== 'solo' && (
        <div className="task-peer">
          <Users size={12} />
          {collaborationLabel(task.collaboration.roles)}
        </div>
      )}
    </button>
  )
}

function collaborationLabel(roles: string[]) {
  const independent = roles.filter((role) => role === 'independent').length
  const critics = [
    roles.includes('challenger') ? 'a challenger' : '',
    roles.includes('gap_finder') ? 'a gap-finder' : '',
  ].filter(Boolean)
  const table = independent
    ? `Roundtable with ${independent} independent reviewer${independent === 1 ? '' : 's'}`
    : ''
  if (table) return critics.length ? `${table}, plus ${critics.join(' and ')}` : table
  return `With ${critics.join(' and ')}`
}

function CheckpointsView({
  state,
  selected,
  onSelect,
  onArtifact,
  onPublish,
}: {
  state: WorkspaceState
  selected?: Checkpoint
  onSelect: (id: string) => void
  onArtifact: (id: string) => void
  onPublish: () => void
}) {
  if (!selected)
    return (
      <Empty
        icon={GitCommitHorizontal}
        title="No checkpoint published yet."
        action={
          <Button icon={Plus} onClick={onPublish}>
            Publish a checkpoint
          </Button>
        }
      >
        Choose the findings and source files worth sharing.
      </Empty>
    )
  const previous = state.checkpoints.find((cp) => cp.id === selected.parent_id)
  const changed = selected.artifacts.filter(
    (a) => previous?.artifacts.find((p) => p.path === a.path)?.sha256 !== a.sha256,
  ).length
  const selectedGit = resolveEffectiveGitContext(state.workspace.git_binding, selected)
  const selectedCommitUrl = buildWebCommitUrl(
    selectedGit,
    selected.manifest.base_commit || undefined,
  )
  return (
    <div className="checkpoint-layout">
      <aside className="checkpoint-versions">
        <div className="eyebrow">PUBLISHED CHECKPOINTS</div>
        {state.checkpoints.map((cp) => (
          <button
            key={cp.id}
            onClick={() => onSelect(cp.id)}
            className={selected.id === cp.id ? 'active' : ''}
          >
            <span className="version-node">c{cp.sequence}</span>
            <div>
              <strong>{cp.title}</strong>
              <small>
                {timeAgo(cp.created_at)}
                {cp.id === state.workspace.current_checkpoint_id && ' · current shared'}
                {cp.local_origin && ` · local c${cp.local_origin.source_sequence}`}
              </small>
            </div>
          </button>
        ))}
        <button className="checkpoint-new" onClick={onPublish}>
          <Plus size={16} />
          Publish a new checkpoint
        </button>
      </aside>
      <div className="checkpoint-content">
        <section className="panel">
          <div className="checkpoint-summary-header">
            <div className="checkpoint-summary-badges">
              <Badge tone="sage">c{selected.sequence}</Badge>
              {selected.local_origin && (
                <Badge tone="blue">
                  <Laptop size={11} />
                  Promoted from local · local c{selected.local_origin.source_sequence}
                </Badge>
              )}
            </div>
            <span className="muted text-small">{fullDate(selected.created_at)}</span>
          </div>
          <h2>{selected.title}</h2>
          <UseInSession
            variant="ghost"
            item={{
              workspace: selected.workspace_id,
              kind: 'checkpoint',
              target: selected.id,
              label: `c${selected.sequence} · ${selected.title}`,
            }}
          />
          <Markdown>{selected.summary}</Markdown>
          <div className="checkpoint-properties">
            <div>
              <span>Published by</span>
              <strong>{personName(selected.author_id, state.principals)}</strong>
            </div>
            <div>
              <span>Coverage</span>
              <strong>
                {selected.manifest.coverage === 'document_only'
                  ? 'Document only'
                  : 'Selected files · partial snapshot'}
              </strong>
            </div>
            <div>
              <span>Code baseline</span>
              <strong className="mono">
                {selected.manifest.base_commit ? (
                  selectedCommitUrl ? (
                    <a
                      className="git-external-link"
                      href={selectedCommitUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      {selected.manifest.base_commit.slice(0, 12)}
                      <ExternalLink size={12} aria-hidden="true" />
                    </a>
                  ) : (
                    selected.manifest.base_commit
                  )
                ) : (
                  'Not specified'
                )}
                {selected.manifest.git_branch ? ` · ${selected.manifest.git_branch}` : ''}
              </strong>
            </div>
            <div>
              <span>Source changes</span>
              <strong>
                {changed} added or changed files{previous ? ` since c${previous.sequence}` : ''}
              </strong>
            </div>
          </div>
          {selected.manifest.git_dirty && (
            <div className="git-dirty-callout" role="note">
              <Badge tone="amber">
                <AlertTriangle size={11} aria-hidden="true" />
                Snapshot files may differ from remote commit
              </Badge>
              <span className="muted text-small">
                Captured from a working tree with uncommitted changes; unpushed edits are stored in
                this Markov checkpoint only.
              </span>
            </div>
          )}
          {selected.manifest.repository && (
            <div className="repository-reference">
              <FileCode2 size={15} />
              <span>{selected.manifest.repository}</span>
              <Badge>Repository reference</Badge>
            </div>
          )}
          <div className="hash-box">
            <span>IMMUTABLE MANIFEST · SHA-256</span>
            <code>{selected.manifest_sha256}</code>
            <CopyButton value={selected.manifest_sha256} />
          </div>
          {selected.local_origin && (
            <section className="local-origin-box" aria-label="Local origin provenance">
              <div className="local-origin-box-header">
                <span>LOCAL ORIGIN PROVENANCE · VERIFIED SOURCE SHA-256</span>
                <CopyButton value={selected.local_origin.source_sha256} />
              </div>
              <dl className="local-origin-meta">
                <div>
                  <dt>Source instance</dt>
                  <dd>
                    <code>{selected.local_origin.source_instance_id}</code>
                  </dd>
                </div>
                <div>
                  <dt>Source exploration</dt>
                  <dd>
                    <code>{selected.local_origin.source_workspace_id}</code>
                  </dd>
                </div>
                <div>
                  <dt>Original checkpoint</dt>
                  <dd>
                    local c{selected.local_origin.source_sequence} ·{' '}
                    <code>{selected.local_origin.source_checkpoint_id.slice(0, 12)}</code>
                  </dd>
                </div>
                <div>
                  <dt>Promoted by</dt>
                  <dd>
                    {personName(selected.local_origin.promoted_by, state.principals)} ·{' '}
                    {fullDate(selected.local_origin.promoted_at)}
                  </dd>
                </div>
              </dl>
              <code className="local-origin-hash">{selected.local_origin.source_sha256}</code>
              <p className="local-origin-note">
                Promoted from a local Markov instance. Source content hash verified; promotion does
                not imply team acceptance or independent verification.
              </p>
            </section>
          )}
        </section>
        <section className="panel sources-panel">
          <SectionHeading
            title="Selected source files"
            count={selected.artifacts.length}
            action={
              <a
                className="button button-secondary button-small"
                href={`/v1/checkpoints/${selected.id}/download.zip`}
                title="Download checkpoint metadata and selected files"
              >
                <Download size={13} />
                Download archive (.zip)
              </a>
            }
          />
          <SourceFiles checkpoint={selected} gitContext={selectedGit} onArtifact={onArtifact} />
          {!!selected.manifest.deleted_paths.length && (
            <div className="deleted-paths">
              <h4>Explicitly deleted paths</h4>
              {selected.manifest.deleted_paths.map((path) => (
                <code key={path}>{path}</code>
              ))}
            </div>
          )}
        </section>
        <div className="info-callout">
          <ShieldCheck size={19} />
          <p>
            This immutable publication can be cited and inspected. A content hash establishes
            version integrity; it does not prove that a test ran or that a claim is true.
          </p>
        </div>
      </div>
    </div>
  )
}

function ArtifactDialog({
  artifactId,
  state,
  onClose,
  onPromote,
  onOpenTask,
  onOpenRequest,
}: {
  artifactId: string
  state: WorkspaceState
  onClose: () => void
  onPromote: (comment: ArtifactComment) => void
  onOpenTask: (taskId: string) => void
  onOpenRequest: (requestId: string) => void
}) {
  const [view, setView] = useState('preview')
  const [lineStartInput, setLineStartInput] = useState('')
  const [lineEndInput, setLineEndInput] = useState('')
  const [selectionAnchorLine, setSelectionAnchorLine] = useState<number | null>(null)
  const [focusedLine, setFocusedLine] = useState(1)
  const lineButtonRefs = useRef<Map<number, HTMLButtonElement>>(new Map())
  useEffect(() => {
    setLineStartInput('')
    setLineEndInput('')
    setSelectionAnchorLine(null)
    setFocusedLine(1)
  }, [artifactId])
  const artifact = useQuery({
    queryKey: ['artifact', artifactId],
    queryFn: () => api<Artifact>(`/artifacts/${artifactId}`),
  })
  const cp = state.checkpoints.find((c) => c.id === artifact.data?.checkpoint_id)
  const previous = state.checkpoints.find((c) => c.id === cp?.parent_id)
  const earlier = previous?.artifacts.find((a) => a.path === artifact.data?.path)
  const old = useQuery({
    queryKey: ['artifact', earlier?.id],
    queryFn: () => api<Artifact>(`/artifacts/${earlier!.id}`),
    enabled: view === 'compare' && !!earlier,
  })
  const sourceLines = splitArtifactLines(artifact.data?.content)
  const wrongExploration = Boolean(
    artifact.data && artifact.data.workspace_id !== state.workspace.id,
  )
  // Only attach repository links to checkpoint-backed artifacts, never generated task results.
  const isCheckpointBacked = Boolean(
    artifact.data && artifact.data.checkpoint_id && !artifact.data.task_id && !wrongExploration,
  )
  const artifactGit = isCheckpointBacked
    ? resolveEffectiveGitContext(state.workspace.git_binding, cp)
    : null

  const selectedLines: { start: number; end: number } | null = (() => {
    const startTrim = lineStartInput.trim()
    if (!startTrim || sourceLines.length === 0) return null
    const startNum = Number.parseInt(startTrim, 10)
    if (!Number.isInteger(startNum) || startNum < 1 || startNum > sourceLines.length) return null
    const endTrim = lineEndInput.trim()
    if (!endTrim) return { start: startNum, end: startNum }
    const endNum = Number.parseInt(endTrim, 10)
    if (!Number.isInteger(endNum) || endNum < startNum || endNum > sourceLines.length) return null
    return { start: startNum, end: endNum }
  })()

  const clearLineSelection = () => {
    setLineStartInput('')
    setLineEndInput('')
    setSelectionAnchorLine(null)
  }

  const handleLineStartChange = (value: string) => {
    setLineStartInput(value)
    const parsed = Number.parseInt(value.trim(), 10)
    setSelectionAnchorLine(Number.isInteger(parsed) && parsed >= 1 ? parsed : null)
  }

  const handleLineClick = (lineNum: number, shiftKey: boolean) => {
    setFocusedLine(lineNum)
    if (shiftKey && selectionAnchorLine !== null) {
      const start = Math.min(selectionAnchorLine, lineNum)
      const end = Math.max(selectionAnchorLine, lineNum)
      setLineStartInput(String(start))
      setLineEndInput(String(end))
      return
    }
    if (selectedLines && selectedLines.start === lineNum && selectedLines.end === lineNum) {
      clearLineSelection()
      return
    }
    if (selectedLines && selectedLines.start === selectedLines.end) {
      const anchor = selectionAnchorLine ?? selectedLines.start
      const start = Math.min(anchor, lineNum)
      const end = Math.max(anchor, lineNum)
      setSelectionAnchorLine(anchor)
      setLineStartInput(String(start))
      setLineEndInput(String(end))
      return
    }
    setSelectionAnchorLine(lineNum)
    setLineStartInput(String(lineNum))
    setLineEndInput(String(lineNum))
  }

  const handleLineKeyDown = (event: KeyboardEvent<HTMLButtonElement>, lineNum: number) => {
    const maxLine = sourceLines.length
    let targetLine: number | null = null
    if (event.key === 'ArrowDown') targetLine = Math.min(maxLine, lineNum + 1)
    else if (event.key === 'ArrowUp') targetLine = Math.max(1, lineNum - 1)
    else if (event.key === 'Home') targetLine = 1
    else if (event.key === 'End') targetLine = maxLine
    if (targetLine === null) return
    event.preventDefault()
    setFocusedLine(targetLine)
    lineButtonRefs.current.get(targetLine)?.focus()
    if (event.shiftKey) {
      const anchor = selectionAnchorLine ?? lineNum
      setSelectionAnchorLine(anchor)
      setLineStartInput(String(Math.min(anchor, targetLine)))
      setLineEndInput(String(Math.max(anchor, targetLine)))
    }
  }

  const activeTabLine =
    sourceLines.length > 0 ? Math.min(sourceLines.length, Math.max(1, focusedLine)) : 1
  return (
    <Dialog
      title={artifact.data?.path ?? 'Shared source'}
      description={
        artifact.data
          ? `${artifact.data.kind} · ${bytes(artifact.data.size)} · ${cp ? `checkpoint c${cp.sequence}` : 'task result'}`
          : undefined
      }
      onClose={onClose}
      wide
    >
      {artifact.isPending ? (
        <Loading />
      ) : artifact.error ? (
        <ErrorState error={artifact.error} />
      ) : (
        artifact.data && (
          <>
            <div className="artifact-toolbar">
              <div className="segmented">
                <button
                  className={view === 'preview' ? 'active' : ''}
                  aria-pressed={view === 'preview'}
                  onClick={() => setView('preview')}
                >
                  Preview
                </button>
                <button
                  className={view === 'source' ? 'active' : ''}
                  aria-pressed={view === 'source'}
                  onClick={() => setView('source')}
                >
                  Source
                </button>
                {previous && (
                  <button
                    className={view === 'compare' ? 'active' : ''}
                    aria-pressed={view === 'compare'}
                    onClick={() => setView('compare')}
                  >
                    Compare to c{previous.sequence}
                  </button>
                )}
              </div>
              <div className="artifact-downloads">
                {view === 'compare' && earlier && (
                  <a
                    className="button button-secondary button-small"
                    href={`/v1/artifacts/${earlier.id}/download`}
                  >
                    Download c{previous?.sequence}
                  </a>
                )}
                <a
                  className="button button-secondary button-small"
                  href={`/v1/artifacts/${artifactId}/download`}
                >
                  <Download size={14} />
                  Download{view === 'compare' && cp ? ` c${cp.sequence}` : ''}
                </a>
              </div>
            </div>
            {artifactGit && (
              <div className="artifact-git-header">
                <GitFileLinkBar
                  gitContext={artifactGit}
                  path={artifact.data.path}
                  lineStart={selectedLines?.start}
                  lineEnd={selectedLines?.end}
                  showDirtyNote
                  onClearLines={selectedLines ? clearLineSelection : undefined}
                />
              </div>
            )}
            {view === 'compare' ? (
              old.isFetching ? (
                <Loading />
              ) : old.error ? (
                <ErrorState error={old.error} />
              ) : (
                <DiffViewer
                  key={`${artifactId}:${earlier?.id ?? 'absent'}`}
                  oldText={earlier ? old.data?.content : ''}
                  newText={artifact.data.content ?? ''}
                  oldTitle={`c${previous?.sequence} · earlier`}
                  newTitle={`c${cp?.sequence} · selected`}
                  oldPresent={!!earlier}
                />
              )
            ) : view === 'source' ||
              artifact.data.kind === 'code' ||
              artifact.data.kind === 'log' ||
              !artifact.data.path.endsWith('.md') ? (
              <div className="artifact-code" role="region" aria-label="Artifact source lines">
                {sourceLines.length ? (
                  <ol className="artifact-line-list">
                    {sourceLines.map((line, index) => {
                      const lineNum = index + 1
                      const isLineSelected = Boolean(
                        selectedLines &&
                        lineNum >= selectedLines.start &&
                        lineNum <= selectedLines.end,
                      )
                      return (
                        <li
                          key={index}
                          className={`artifact-code-line ${isLineSelected ? 'artifact-code-line-selected' : ''}`}
                        >
                          <button
                            ref={(node) => {
                              if (node) lineButtonRefs.current.set(lineNum, node)
                              else lineButtonRefs.current.delete(lineNum)
                            }}
                            type="button"
                            tabIndex={lineNum === activeTabLine ? 0 : -1}
                            className="artifact-line-no artifact-line-no-btn"
                            aria-pressed={isLineSelected}
                            aria-label={`Select line ${lineNum}`}
                            title="Click or use arrow keys + Enter/Shift to select a line or range"
                            onFocus={() => setFocusedLine(lineNum)}
                            onKeyDown={(event) => handleLineKeyDown(event, lineNum)}
                            onClick={(event) => handleLineClick(lineNum, event.shiftKey)}
                          >
                            {lineNum}
                          </button>
                          <code>{line || ' '}</code>
                        </li>
                      )
                    })}
                  </ol>
                ) : (
                  <p className="muted text-small">Empty artifact.</p>
                )}
              </div>
            ) : (
              <div className="artifact-preview">
                <Markdown>{artifact.data.content ?? ''}</Markdown>
              </div>
            )}
            <div className="hash-box">
              <span>CONTENT · SHA-256</span>
              <code>{artifact.data.sha256}</code>
              <CopyButton value={artifact.data.sha256} />
            </div>
            {wrongExploration ? (
              <div className="info-callout" role="note">
                <FileText size={18} />
                <p>
                  This artifact belongs to a different exploration.{' '}
                  <Link
                    to={`/explorations/${artifact.data.workspace_id}?artifact=${artifact.data.id}`}
                  >
                    Open its own exploration
                  </Link>{' '}
                  to view, add, resolve, or promote comments.
                </p>
              </div>
            ) : (
              <ArtifactComments
                artifact={artifact.data}
                state={state}
                gitContext={artifactGit}
                lineStart={lineStartInput}
                lineEnd={lineEndInput}
                onLineStartChange={handleLineStartChange}
                onLineEndChange={setLineEndInput}
                onClearLineRange={clearLineSelection}
                onPromote={onPromote}
                onOpenTask={onOpenTask}
                onOpenRequest={onOpenRequest}
              />
            )}
          </>
        )
      )}
    </Dialog>
  )
}

function WorkspaceSettings({ state, onClose }: { state: WorkspaceState; onClose: () => void }) {
  const { project, me } = useApp()
  const [title, setTitle] = useState(state.workspace.title)
  const [goal, setGoal] = useState(state.workspace.goal)
  const [visibility, setVisibility] = useState(state.workspace.visibility)
  const [members, setMembers] = useState(state.workspace.member_ids)
  const save = useAction(
    () =>
      patch(
        `/workspaces/${state.workspace.id}`,
        { title, goal, visibility, member_ids: members },
        state.workspace.version,
      ),
    onClose,
    'Exploration settings saved.',
  )
  return (
    <Dialog
      title="Exploration settings"
      description="The audience controls every checkpoint, message, and result in this exploration."
      onClose={onClose}
    >
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          save.mutate()
        }}
      >
        <Field label="Title">
          <input
            required
            maxLength={180}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </Field>
        <Field label="Goal">
          <textarea required rows={4} value={goal} onChange={(e) => setGoal(e.target.value)} />
        </Field>
        <Field label="Audience">
          <select
            value={visibility}
            onChange={(e) => setVisibility(e.target.value as 'project' | 'restricted')}
          >
            <option value="project">All project members</option>
            <option value="restricted">Selected people</option>
          </select>
        </Field>
        {visibility === 'restricted' && (
          <div className="member-checks">
            {project?.members
              .filter((member) => member.id !== me.user.id)
              .map((member) => (
                <label key={member.id}>
                  <input
                    type="checkbox"
                    checked={members.includes(member.id)}
                    onChange={(e) =>
                      setMembers((current) =>
                        e.target.checked
                          ? [...current, member.id]
                          : current.filter((id) => id !== member.id),
                      )
                    }
                  />
                  {member.name}
                </label>
              ))}
          </div>
        )}
        <div className="dialog-actions">
          <Button variant="secondary" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={save.isPending}>
            Save changes
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}

function SlackBindingsDialog({
  workspace,
  bindings,
  isPending,
  error,
  onRetry,
  onClose,
}: {
  workspace: WorkspaceState['workspace']
  bindings: SlackChannelBinding[]
  isPending: boolean
  error: unknown
  onRetry: () => void
  onClose: () => void
}) {
  const [teamId, setTeamId] = useState('')
  const [channelId, setChannelId] = useState('')
  const [channelName, setChannelName] = useState('')
  const archived = workspace.status === 'archived'
  const bind = useAction(
    () =>
      post<SlackChannelBinding>(`/workspaces/${workspace.id}/slack-bindings`, {
        slack_team_id: teamId.trim().toUpperCase(),
        slack_channel_id: channelId.trim().toUpperCase(),
        channel_name: channelName.trim().replace(/^#/, ''),
      }),
    () => {
      setTeamId('')
      setChannelId('')
      setChannelName('')
    },
    'Slack channel bound to this exploration.',
  )
  const unbind = useAction(
    (bindingId: string) => api(`/slack-bindings/${bindingId}`, { method: 'DELETE' }),
    undefined,
    'Slack channel unbound.',
  )

  return (
    <Dialog
      title="Slack channel bindings"
      description="Bind a Slack channel to this exploration. Access still follows each linked member’s current Markov audience."
      onClose={onClose}
    >
      <div className="slack-bindings-section">
        {isPending ? (
          <Loading text="Loading Slack channel bindings…" />
        ) : error ? (
          <ErrorState error={error} retry={onRetry} />
        ) : bindings.length > 0 ? (
          <ul className="slack-binding-list" aria-label="Bound Slack channels">
            {bindings.map((binding) => (
              <li key={binding.id} className="slack-binding-row">
                <div>
                  <strong>#{binding.channel_name || binding.slack_channel_id}</strong>
                  <small>
                    Team <code>{binding.slack_team_id}</code> · Channel{' '}
                    <code>{binding.slack_channel_id}</code>
                  </small>
                </div>
                <Button
                  variant="ghost"
                  icon={Trash2}
                  loading={unbind.isPending}
                  onClick={() => unbind.mutate(binding.id)}
                >
                  Unbind
                </Button>
              </li>
            ))}
          </ul>
        ) : (
          <Empty icon={Hash} title="No Slack channel bound yet.">
            Bind one Slack channel to run <code>/markov status</code>, <code>/markov ask</code>, and
            receive threaded summaries with hub links.
          </Empty>
        )}
        {archived ? (
          <div className="warning-callout" role="note">
            <p>Reopen this exploration before binding a new Slack channel.</p>
          </div>
        ) : (
          <Form
            onSubmit={(e) => {
              e.preventDefault()
              bind.mutate()
            }}
          >
            <div className="form-row">
              <Field label="Slack team ID" hint="Starts with T or E (for example T01234ABCDE).">
                <input
                  required
                  pattern={SLACK_TEAM_ID_PATTERN}
                  placeholder="T01234ABCDE"
                  value={teamId}
                  onChange={(e) => setTeamId(e.target.value.toUpperCase())}
                />
              </Field>
              <Field label="Slack channel ID" hint="Starts with C or G (for example C01234ABCDE).">
                <input
                  required
                  pattern={SLACK_CHANNEL_ID_PATTERN}
                  placeholder="C01234ABCDE"
                  value={channelId}
                  onChange={(e) => setChannelId(e.target.value.toUpperCase())}
                />
              </Field>
            </div>
            <Field label="Channel label (optional)" hint="Display name only, such as #scheduler.">
              <input
                maxLength={128}
                placeholder="#scheduler-redesign"
                value={channelName}
                onChange={(e) => setChannelName(e.target.value)}
              />
            </Field>
            <div className="dialog-actions">
              <Button variant="secondary" type="button" onClick={onClose}>
                Done
              </Button>
              <Button type="submit" icon={Hash} loading={bind.isPending}>
                Bind Slack channel
              </Button>
            </div>
          </Form>
        )}
      </div>
    </Dialog>
  )
}
