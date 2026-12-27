import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  Activity,
  ArrowRight,
  ArrowUpRight,
  Bot,
  CheckCheck,
  CheckCircle2,
  CircleDot,
  FlaskConical,
  GitCommitHorizontal,
  Inbox,
  Layers3,
  MessageSquare,
  Plus,
  Search,
  ShieldCheck,
} from 'lucide-react'
import { api, personName, post, timeAgo } from '../api'
import {
  Avatar,
  Badge,
  Button,
  Empty,
  ErrorState,
  Loading,
  SectionHeading,
  Status,
  TextLink,
} from '../components'
import { useAction } from '../hooks'
import { useWait } from '../useWait'
import { useApp } from '../context'
import { nextStep, useOnboarding } from '../setup'
import type { Event, InboxItem, Workspace } from '../types'

export function Dashboard() {
  const { me, project, projectId, inbox, openNewExploration, openNewProject } = useApp()
  const navigate = useNavigate()
  const [setupHidden, setSetupHidden] = useState(
    () => localStorage.getItem(`markov.setup.hidden.${me.user.id}`) === '1',
  )
  const setup = useOnboarding({ enabled: !setupHidden, interval: 30000 }).data
  const events = useQuery({
    queryKey: ['activity', projectId],
    queryFn: () => api<Event[]>(`/activity?project_id=${projectId}&limit=6`),
    enabled: !!projectId,
    refetchInterval: 30000,
  })
  useWait(
    projectId ? `/activity/wait?project_id=${projectId}` : '',
    [['activity', projectId]],
    !!projectId,
  )
  if (!projectId) return <FirstProject onCreate={openNewProject} />
  if (!project) return <Loading />
  const activeWorkspaces = project.workspaces.filter(
    (w) => w.status !== 'archived' && w.status !== 'accepted',
  )
  const attention = inbox.filter(
    (item) =>
      item.project_id === projectId &&
      !item.resolved_at &&
      ['approval', 'human_request', 'blocked'].includes(item.kind),
  )
  const working = project.tasks.filter((t) =>
    ['queued', 'running', 'approval_required', 'cancellation_requested', 'reconciling'].includes(
      t.status,
    ),
  )
  const hour = new Date().getHours()
  const greeting = hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening'
  const summary = [
    attention.length
      ? `${attention.length} ${attention.length === 1 ? 'item needs' : 'items need'} you`
      : 'Nothing needs your judgment',
    `${working.length} agent ${working.length === 1 ? 'task' : 'tasks'} in progress`,
    `${activeWorkspaces.length} active ${activeWorkspaces.length === 1 ? 'exploration' : 'explorations'}`,
  ].join(' · ')
  return (
    <div className="page home-page">
      <div className="page-heading">
        <div>
          <span className="eyebrow">{project.project.name}</span>
          <h1>
            {greeting}, {me.user.name.split(' ')[0]}.
          </h1>
          <p>{summary}</p>
        </div>
      </div>
      {setup && setup.done < setup.total && !setupHidden && (
        <section className="setup-card" aria-label="Setup progress">
          <div className="setup-meter" aria-hidden="true">
            {Array.from({ length: setup.total }, (_, i) => (
              <span key={i} className={i < setup.done ? 'filled' : ''} />
            ))}
          </div>
          <div>
            <strong>
              Setup · {setup.done} of {setup.total} done
            </strong>
            <span>Next: {nextStep(setup)}</span>
          </div>
          <Button variant="secondary" onClick={() => navigate('/start')}>
            Continue setup
            <ArrowRight size={15} />
          </Button>
          <button
            className="setup-hide"
            onClick={() => {
              localStorage.setItem(`markov.setup.hidden.${me.user.id}`, '1')
              setSetupHidden(true)
            }}
          >
            Hide
          </button>
        </section>
      )}
      <div className="home-grid">
        <div className="home-main">
          <section className="home-section">
            <SectionHeading
              title="Needs you"
              count={attention.length}
              action={<TextLink onClick={() => navigate('/inbox')}>Open inbox</TextLink>}
            />
            {attention.length ? (
              <div className="home-list">
                {attention.slice(0, 5).map((item) => (
                  <button
                    key={item.id}
                    className="home-row needs-row"
                    onClick={() => navigate(inboxDestination(item))}
                  >
                    <Badge tone="amber">{inboxKinds[item.kind] ?? item.kind}</Badge>
                    <span className="home-row-main">
                      <strong>{item.title}</strong>
                      <small>
                        {project.workspaces.find((w) => w.id === item.workspace_id)?.title ??
                          'Project update'}{' '}
                        · {timeAgo(item.created_at)}
                      </small>
                    </span>
                    <ArrowRight size={16} />
                  </button>
                ))}
              </div>
            ) : (
              <p className="home-quiet">
                <CheckCircle2 size={16} />
                Nothing is waiting for your decision, review or approval.
              </p>
            )}
          </section>
          <section className="home-section">
            <SectionHeading
              title="Explorations in progress"
              count={activeWorkspaces.length}
              action={
                <TextLink onClick={() => navigate('/explorations')}>All explorations</TextLink>
              }
            />
            {activeWorkspaces.length ? (
              <div className="home-list">
                {activeWorkspaces.slice(0, 6).map((workspace) => (
                  <ExplorationRow key={workspace.id} workspace={workspace} />
                ))}
              </div>
            ) : (
              <Empty
                icon={FlaskConical}
                title="Start with a question."
                action={
                  <Button icon={Plus} onClick={openNewExploration}>
                    Start your first exploration
                  </Button>
                }
              >
                An exploration holds one research question: its goal, published versions, results,
                discussion and decisions.
              </Empty>
            )}
          </section>
        </div>
        <aside className="home-aside">
          <section className="panel home-panel">
            <SectionHeading title="Agent work" count={working.length} />
            {working.length ? (
              <div className="home-list compact">
                {working.slice(0, 5).map((task) => (
                  <button
                    key={task.id}
                    className="home-row"
                    onClick={() => navigate(`/explorations/${task.workspace_id}?task=${task.id}`)}
                  >
                    <span className="home-row-main">
                      <strong>{task.title}</strong>
                      <small>
                        @{project.agents.find((a) => a.id === task.agent_id)?.handle ?? 'agent'} · c
                        {task.checkpoint_sequence}
                      </small>
                    </span>
                    <Status value={task.status} />
                  </button>
                ))}
              </div>
            ) : (
              <p className="home-quiet">
                <Bot size={16} />
                No agent work in progress.
              </p>
            )}
          </section>
          <section className="panel home-panel">
            <SectionHeading
              title="Recent activity"
              action={<TextLink onClick={() => navigate('/activity')}>All activity</TextLink>}
            />
            {events.data?.length ? (
              <EventList events={events.data.slice(0, 6)} compact />
            ) : (
              <p className="home-quiet">
                <Activity size={16} />
                Published versions, results and decisions will appear here.
              </p>
            )}
          </section>
        </aside>
      </div>
    </div>
  )
}

const inboxKinds: Record<string, string> = {
  approval: 'Approval',
  human_request: 'Question',
  blocked: 'Blocked',
}

function ExplorationRow({ workspace }: { workspace: Workspace }) {
  const { project, me } = useApp()
  const name = personName(workspace.owner_id, project?.members ?? [])
  const open =
    project?.tasks.filter(
      (t) =>
        t.workspace_id === workspace.id &&
        ['queued', 'running', 'approval_required'].includes(t.status),
    ).length ?? 0
  return (
    <Link className="home-row exploration-row" to={`/explorations/${workspace.id}`}>
      <span className="home-row-main">
        <strong>{workspace.title}</strong>
        <small>{workspace.goal}</small>
      </span>
      <span className="exploration-row-meta">
        <Status value={workspace.status} />
        <span title={`${workspace.checkpoint_seq} published checkpoints`}>
          {workspace.checkpoint_seq ? `c${workspace.checkpoint_seq}` : 'No checkpoint'}
        </span>
        <span>{workspace.owner_id === me.user.id ? 'You' : name.split(' ')[0]}</span>
        <time>{timeAgo(workspace.updated_at)}</time>
        {open > 0 && (
          <Badge tone="blue">
            {open} agent {open === 1 ? 'task' : 'tasks'}
          </Badge>
        )}
      </span>
    </Link>
  )
}

function FirstProject({ onCreate }: { onCreate: () => void }) {
  return (
    <div className="first-project">
      <span className="eyebrow">WELCOME</span>
      <h1>Create a project for your team's research.</h1>
      <p>
        A project groups the people, agents and explorations of one research effort. You can invite
        colleagues and connect your own compute afterwards.
      </p>
      <Button icon={Plus} onClick={onCreate}>
        Create your first project
      </Button>
    </div>
  )
}

export function ExplorationCard({ workspace }: { workspace: Workspace }) {
  const { project, me } = useApp()
  const name = personName(workspace.owner_id, project?.members ?? [])
  const activeTasks =
    project?.tasks.filter(
      (t) =>
        t.workspace_id === workspace.id &&
        ['queued', 'running', 'approval_required'].includes(t.status),
    ).length ?? 0
  return (
    <Link className="exploration-card" to={`/explorations/${workspace.id}`}>
      <div className="exploration-card-top">
        <span className="exploration-icon">
          <FlaskConical size={20} strokeWidth={1.7} />
        </span>
        <Status value={workspace.status} />
        <ArrowUpRight size={17} className="card-arrow" />
      </div>
      <h3>{workspace.title}</h3>
      <p>{workspace.goal}</p>
      <div className="tag-row">
        {workspace.tags.slice(0, 2).map((tag) => (
          <span key={tag}>{tag}</span>
        ))}
        {workspace.visibility === 'restricted' && (
          <span>
            <ShieldCheck size={11} />
            Restricted
          </span>
        )}
      </div>
      <div className="exploration-card-bottom">
        <div className="card-participants">
          <Avatar name={name} size="small" />
          <span>{workspace.owner_id === me.user.id ? 'You' : name.split(' ')[0]}</span>
        </div>
        <span title={`${workspace.checkpoint_seq} published checkpoints`}>
          <GitCommitHorizontal size={15} />
          {workspace.checkpoint_seq ? `c${workspace.checkpoint_seq}` : 'No checkpoint'}
        </span>
        <small>{timeAgo(workspace.updated_at)}</small>
      </div>
      {activeTasks > 0 && (
        <div className="card-work-indicator">
          <span />
          {activeTasks} open {activeTasks === 1 ? 'handoff' : 'handoffs'}
        </div>
      )}
    </Link>
  )
}

export function Explorations() {
  const { project, projectId, openNewExploration, openNewProject } = useApp()
  const [filter, setFilter] = useState('all')
  const [query, setQuery] = useState('')
  if (!projectId) return <FirstProject onCreate={openNewProject} />
  if (!project) return <Loading />
  const workspaces = project.workspaces.filter(
    (w) =>
      (filter === 'all' ||
        (filter === 'active'
          ? w.status !== 'archived' && w.status !== 'accepted'
          : w.status === filter)) &&
      (w.title + w.goal).toLowerCase().includes(query.toLowerCase()),
  )
  return (
    <div className="page">
      <div className="page-heading">
        <div>
          <h1>Explorations</h1>
          <p>
            Each exploration is one research question with its published versions, results,
            discussion and decisions.
          </p>
        </div>
        <Button icon={Plus} onClick={openNewExploration}>
          New exploration
        </Button>
      </div>
      <div className="list-toolbar">
        <div className="filter-tabs">
          {[
            ['all', 'All explorations'],
            ['active', 'In progress'],
            ['accepted', 'Accepted'],
            ['archived', 'Archived'],
          ].map(([value, label]) => (
            <button
              key={value}
              className={filter === value ? 'active' : ''}
              onClick={() => setFilter(value)}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="compact-search">
          <Search size={16} />
          <input
            aria-label="Filter explorations"
            placeholder="Find an exploration…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
      </div>
      {workspaces.length ? (
        <div className="exploration-grid exploration-grid-full">
          {workspaces.map((workspace) => (
            <ExplorationCard key={workspace.id} workspace={workspace} />
          ))}
        </div>
      ) : (
        <Empty
          icon={FlaskConical}
          title={query ? 'No exploration matches that search.' : 'Start with a question.'}
          action={
            !query ? (
              <Button icon={Plus} onClick={openNewExploration}>
                Start an exploration
              </Button>
            ) : undefined
          }
        >
          {query
            ? 'Try a different title or goal.'
            : 'Describe the goal, then publish a first checkpoint of the inputs you want others to see.'}
        </Empty>
      )}
    </div>
  )
}

export function EventList({ events, compact = false }: { events: Event[]; compact?: boolean }) {
  const { project } = useApp()
  const navigate = useNavigate()
  const people = [...(project?.members ?? []), ...(project?.agents ?? [])]
  const actorLabel = (event: Event) =>
    event.actor_kind === 'system'
      ? event.kind.startsWith('standing_request.')
        ? 'Standing request'
        : 'System'
      : personName(event.actor_id, people)
  return (
    <div className={`event-list ${compact ? 'event-list-compact' : ''}`}>
      {events.map((event) => {
        const actor = actorLabel(event)
        return (
          <div className="event-row" key={event.id}>
            <div className="event-rail">
              <Avatar
                name={actor}
                agent={event.actor_kind === 'agent' || event.actor_kind === 'system'}
                size="small"
              />
            </div>
            <div className="event-content">
              <button
                className="event-title"
                disabled={!event.workspace_id}
                onClick={() => navigate(`/explorations/${event.workspace_id}?tab=history`)}
              >
                {event.summary}
              </button>
              <div className="event-meta">
                <span>{actor}</span>
                <span>·</span>
                <time dateTime={new Date(event.created_at * 1000).toISOString()}>
                  {timeAgo(event.created_at)}
                </time>
                {!compact && <Badge>{event.kind}</Badge>}
              </div>
              {!compact && (
                <details className="event-refs">
                  <summary>
                    Trace this event
                    <ArrowRight size={12} />
                  </summary>
                  <pre>{JSON.stringify({ event_id: event.id, ...event.refs }, null, 2)}</pre>
                </details>
              )}
            </div>
          </div>
        )
      })}
    </div>
  )
}

export function ActivityPage() {
  const { projectId } = useApp()
  const [type, setType] = useState('all')
  const events = useQuery({
    queryKey: ['activity-full', projectId],
    queryFn: () =>
      api<Event[]>(`/activity${projectId ? `?project_id=${projectId}&limit=300` : ''}`),
    refetchInterval: 30000,
  })
  const filtered = events.data?.filter((e) => type === 'all' || e.kind.startsWith(type)) ?? []
  return (
    <div className="page narrow-page">
      <div className="page-heading">
        <div>
          <h1>Activity</h1>
          <p>Who acted, what changed, and which version it was based on.</p>
        </div>
        <span className="page-heading-icon">
          <Activity size={26} />
        </span>
      </div>
      <div className="filter-tabs standalone">
        {[
          ['all', 'All activity'],
          ['task.', 'Agent work'],
          ['checkpoint.', 'Checkpoints'],
          ['decision.', 'Decisions'],
          ['approval.', 'Approvals'],
        ].map(([value, label]) => (
          <button
            key={value}
            className={type === value ? 'active' : ''}
            onClick={() => setType(value)}
          >
            {label}
          </button>
        ))}
      </div>
      <section className="panel">
        {events.isPending ? (
          <Loading />
        ) : events.error ? (
          <ErrorState error={events.error} retry={() => void events.refetch()} />
        ) : filtered.length ? (
          <EventList events={filtered} />
        ) : (
          <Empty icon={Activity} title="No events in this view yet.">
            Published versions, requests, results and decisions are recorded here.
          </Empty>
        )}
      </section>
    </div>
  )
}

function inboxDestination(item: InboxItem) {
  if (!item.workspace_id) return '/activity'
  if (item.refs.campaign_id) return `/explorations/${item.workspace_id}?tab=research&studio=runs`
  const query =
    item.kind === 'human_request' && item.refs.request_id
      ? `request=${item.refs.request_id}`
      : item.refs.task_id
        ? `task=${item.refs.task_id}`
        : item.refs.standing_request_id
          ? `standing=${item.refs.standing_request_id}`
          : item.refs.artifact_id
            ? `artifact=${item.refs.artifact_id}`
            : 'tab=discussion'
  return `/explorations/${item.workspace_id}?${query}`
}

export function InboxPage() {
  const { inbox, me, project } = useApp()
  const [filter, setFilter] = useState('attention')
  const navigate = useNavigate()
  const readAll = useAction(() => post('/inbox/read-all'), undefined, 'Inbox marked as read.')
  const markRead = useAction((item: InboxItem) => post(`/inbox/${item.id}/read`))
  const attention = (item: InboxItem) =>
    !item.resolved_at && ['approval', 'human_request', 'blocked'].includes(item.kind)
  const items = inbox.filter(
    (item) =>
      filter === 'all' ||
      (filter === 'attention'
        ? attention(item)
        : filter === 'agents'
          ? item.recipient_kind === 'agent'
          : !item.read_at),
  )
  const counts = {
    attention: inbox.filter(attention).length,
    unread: inbox.filter((item) => !item.read_at).length,
  }
  return (
    <div className="page inbox-page">
      <div className="page-heading">
        <div>
          <h1>Inbox</h1>
          <p>Questions, reviews and approvals addressed to you or your agents.</p>
        </div>
        <Button
          variant="secondary"
          icon={CheckCheck}
          onClick={() => readAll.mutate()}
          loading={readAll.isPending}
        >
          Mark all as read
        </Button>
      </div>
      <div className="inbox-layout">
        <aside className="inbox-filters">
          {[
            {
              id: 'attention',
              icon: CircleDot,
              label: 'Needs your input',
              count: counts.attention,
            },
            { id: 'unread', icon: Inbox, label: 'Unread', count: counts.unread },
            { id: 'agents', icon: Bot, label: 'Your agents' },
            { id: 'all', icon: Layers3, label: 'All updates' },
          ].map((item) => (
            <button
              key={item.id}
              className={filter === item.id ? 'active' : ''}
              onClick={() => setFilter(item.id)}
            >
              <item.icon size={17} />
              <span>{item.label}</span>
              {item.count ? <b>{item.count}</b> : null}
            </button>
          ))}
          <div className="inbox-note">
            <ShieldCheck size={20} />
            <p>
              Delivered is not accepted, and approved is not verified. Each step is recorded on its
              own.
            </p>
          </div>
        </aside>
        <section className="panel inbox-list">
          <SectionHeading
            title={
              filter === 'attention'
                ? 'Needs your input'
                : filter === 'agents'
                  ? 'Work addressed to your agents'
                  : filter === 'unread'
                    ? 'Unread updates'
                    : 'All updates'
            }
            count={items.length}
          />
          {items.length ? (
            items.map((item) => {
              const Icon =
                item.kind === 'approval'
                  ? ShieldCheck
                  : item.kind === 'human_request'
                    ? MessageSquare
                    : item.kind === 'result'
                      ? CheckCircle2
                      : item.recipient_kind === 'agent'
                        ? Bot
                        : Inbox
              return (
                <button
                  className={`inbox-row ${!item.read_at ? 'unread' : ''}`}
                  key={item.id}
                  onClick={() => {
                    markRead.mutate(item)
                    navigate(inboxDestination(item))
                  }}
                >
                  <span className={`inbox-kind-icon inbox-kind-${item.kind}`}>
                    <Icon size={20} />
                  </span>
                  <div className="inbox-row-main">
                    <div>
                      <Badge tone={attention(item) ? 'amber' : 'neutral'}>
                        {item.kind.replaceAll('_', ' ')}
                      </Badge>
                      <time>{timeAgo(item.created_at)}</time>
                    </div>
                    <h3>{item.title}</h3>
                    <p>
                      {project?.workspaces.find((w) => w.id === item.workspace_id)?.title ??
                        'Project update'}
                      <span>·</span>
                      {item.recipient_kind === 'agent'
                        ? 'To your agent'
                        : `To ${me.user.name.split(' ')[0]}`}
                      {item.resolved_at && (
                        <>
                          <span>·</span>Handled
                        </>
                      )}
                    </p>
                  </div>
                  <ArrowUpRight size={17} />
                </button>
              )
            })
          ) : (
            <Empty
              icon={CheckCircle2}
              title={filter === 'attention' ? 'Nothing needs your input.' : 'You’re all caught up.'}
            >
              {filter === 'attention'
                ? 'When someone needs your judgment, you’ll find a specific request here — with the context attached.'
                : 'New mentions, results, and requests will show up here.'}
            </Empty>
          )}
        </section>
      </div>
    </div>
  )
}
