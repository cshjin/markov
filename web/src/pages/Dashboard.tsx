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
  Compass,
  FileText,
  GitCommitHorizontal,
  Inbox,
  Layers3,
  MessageSquare,
  Network,
  Plus,
  Search,
  ShieldCheck,
  Users,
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
import type { Event, InboxItem, Workspace } from '../types'

export function Dashboard() {
  const { me, project, projectId, inbox, openNewExploration, openNewProject } = useApp()
  const navigate = useNavigate()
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
  const activeWorkspaces = project.workspaces.filter((w) => w.status !== 'archived')
  const attention = inbox.filter(
    (item) =>
      item.project_id === projectId &&
      !item.resolved_at &&
      ['approval', 'human_request', 'blocked'].includes(item.kind),
  )
  const activeTasks = project.tasks.filter((t) => ['queued', 'running'].includes(t.status))
  const completedTasks = project.tasks.filter((t) => t.status === 'succeeded')
  const greeting =
    new Date().getHours() < 12
      ? 'Good morning'
      : new Date().getHours() < 18
        ? 'Good afternoon'
        : 'Good evening'
  return (
    <div className="page dashboard-page">
      <div className="page-heading">
        <div>
          <div className="eyebrow">YOUR WORKSPACE, AT A GLANCE</div>
          <h1>
            {greeting}, {me.user.name.split(' ')[0]}
            <span className="greeting-dot">.</span>
          </h1>
          <p>Here's where the work stands. And where it can go next.</p>
        </div>
        <div className="date-label">
          <span className="date-line" />
          {new Date().toLocaleDateString('en-US', {
            weekday: 'long',
            month: 'long',
            day: 'numeric',
          })}
        </div>
      </div>
      <div className="dashboard-hero">
        <div className="hero-copy">
          <span className="hero-eyebrow">
            <span />
            THE SPACE BETWEEN GREAT IDEAS & GOOD WORK
          </span>
          <h2>
            Shared state.
            <br />
            Independent minds.
          </h2>
          <p>
            Keep your own context. Give the team a clear place to pick up, contribute, and move
            forward.
          </p>
          <button
            onClick={() =>
              activeWorkspaces[0]
                ? navigate(`/explorations/${activeWorkspaces[0].id}`)
                : openNewExploration()
            }
          >
            {activeWorkspaces[0]
              ? 'Pick up the latest exploration'
              : 'Start your first exploration'}
            <ArrowRight size={16} />
          </button>
        </div>
        <div className="hero-visual" aria-hidden="true">
          <svg className="hero-lines" viewBox="0 0 440 220">
            <path d="M100 62 C180 62 140 112 220 112 S300 62 345 62 M100 168 C180 168 140 112 220 112 S290 168 345 168" />
            <circle cx="220" cy="112" r="68" />
            <circle cx="220" cy="112" r="96" />
          </svg>
          <div className="hero-person hp-one">
            <Avatar name={me.user.name} />
            <div>
              <b>{me.user.name.split(' ')[0]}</b>
              <small>Human judgment</small>
            </div>
          </div>
          <div className="hero-person hp-two">
            <Avatar name={project.members.find((m) => m.id !== me.user.id)?.name ?? 'Your team'} />
            <div>
              <b>
                {project.members.find((m) => m.id !== me.user.id)?.name.split(' ')[0] ??
                  'Your team'}
              </b>
              <small>A shared direction</small>
            </div>
          </div>
          <div className="hero-center">
            <img src="/markov.svg" width={46} alt="" />
            <span>Connected work</span>
          </div>
          <div className="hero-agent ha-one">
            <Bot size={21} />
            <span>Your agent</span>
            <span className="little-node" />
          </div>
          <div className="hero-agent ha-two">
            <Bot size={21} />
            <span>Their agent</span>
            <span className="little-node" />
          </div>
          <div className="hero-footnote">
            <LockKeyholeSmall />
            Private contexts stay independent.
          </div>
        </div>
      </div>
      <div className="stat-grid">
        {[
          {
            icon: Compass,
            label: 'Active explorations',
            value: activeWorkspaces.length,
            detail: 'Ideas with a shared starting point',
            tone: 'sage',
            path: '/explorations',
          },
          {
            icon: Bot,
            label: 'Work in motion',
            value: activeTasks.length,
            detail: `${project.tasks.filter((t) => t.status === 'running').length} running · ${project.tasks.filter((t) => t.status === 'queued').length} queued`,
            tone: 'blue',
            path: '/explorations',
          },
          {
            icon: CircleDot,
            label: 'Needs your input',
            value: attention.length,
            detail: 'A decision, a review, or a next step',
            tone: 'amber',
            path: '/inbox',
          },
          {
            icon: CheckCircle2,
            label: 'Results to build on',
            value: completedTasks.length,
            detail: 'With sources & a traceable handoff',
            tone: 'lavender',
            path: '/activity',
          },
        ].map((stat) => (
          <button className="stat-card" key={stat.label} onClick={() => navigate(stat.path)}>
            <div>
              <span>{stat.label}</span>
              <span className={`stat-icon tone-${stat.tone}`}>
                <stat.icon size={17} />
              </span>
            </div>
            <strong>{stat.value.toString().padStart(2, '0')}</strong>
            <small>{stat.detail}</small>
          </button>
        ))}
      </div>
      {attention.length > 0 && (
        <section className="attention-strip">
          <div className="attention-mark">
            <CircleDot size={19} />
          </div>
          <div>
            <strong>A little human judgment goes a long way.</strong>
            <span>
              {attention.length} {attention.length === 1 ? 'item is' : 'items are'} waiting for your
              input. Specific questions, with their context already attached.
            </span>
          </div>
          <Button variant="secondary" onClick={() => navigate('/inbox')}>
            Open your inbox
            <ArrowRight size={15} />
          </Button>
        </section>
      )}
      <section className="section-block">
        <SectionHeading
          title="Active explorations"
          count={activeWorkspaces.length}
          action={
            <TextLink onClick={() => navigate('/explorations')}>View all explorations</TextLink>
          }
        />
        {activeWorkspaces.length ? (
          <div className="exploration-grid">
            {activeWorkspaces.slice(0, 3).map((workspace) => (
              <ExplorationCard key={workspace.id} workspace={workspace} />
            ))}
            <button className="new-exploration-card" onClick={openNewExploration}>
              <span>
                <Plus size={23} />
              </span>
              <strong>Room for your next idea.</strong>
              <small>
                Start an exploration
                <ArrowRight size={13} />
              </small>
            </button>
          </div>
        ) : (
          <Empty
            icon={Compass}
            title="An idea deserves a starting point."
            action={
              <Button icon={Plus} onClick={openNewExploration}>
                Start an exploration
              </Button>
            }
          >
            Define a goal, share a checkpoint, and invite your people and agents to build on it.
          </Empty>
        )}
      </section>
      <div className="dashboard-bottom">
        <section className="panel activity-panel">
          <SectionHeading
            title="The latest handoffs"
            action={<TextLink onClick={() => navigate('/activity')}>All activity</TextLink>}
          />
          {events.data?.length ? (
            <EventList events={events.data.slice(0, 5)} compact />
          ) : (
            <Empty icon={Activity} title="The story starts here.">
              Your team's checkpoints, decisions, and handoffs will appear here.
            </Empty>
          )}
        </section>
        <section className="panel team-panel">
          <SectionHeading
            title="People behind the progress"
            action={
              <button
                className="icon-button"
                aria-label="View people and agents"
                onClick={() => navigate('/team')}
              >
                <ArrowUpRight size={18} />
              </button>
            }
          />
          <div className="team-preview">
            {project.members.slice(0, 3).map((member) => {
              const agent = project.agents.find((a) => a.owner_id === member.id)
              return (
                <div className="team-preview-row" key={member.id}>
                  <Avatar name={member.name} />
                  <div>
                    <strong>
                      {member.name}
                      {member.id === me.user.id && <span className="you-label">you</span>}
                    </strong>
                    <small>{agent ? `@${agent.handle}` : `@${member.handle}`}</small>
                  </div>
                  {agent && (
                    <span
                      className={`agent-connection ${agent.paused ? 'paused' : agent.runners.some((r) => r.online) ? 'online' : ''}`}
                    >
                      <Bot size={14} />
                      {agent.paused
                        ? 'Paused'
                        : agent.runners.some((r) => r.online)
                          ? 'Ready'
                          : 'Offline'}
                    </span>
                  )}
                </div>
              )
            })}
          </div>
          <div className="team-panel-note">
            <Network size={18} />
            <p>
              Different tools. Different contexts.
              <br />
              <strong>One place to move forward.</strong>
            </p>
          </div>
          <TextLink onClick={() => navigate('/team')}>Manage people & agents</TextLink>
        </section>
      </div>
    </div>
  )
}

function LockKeyholeSmall() {
  return <ShieldCheck size={12} />
}

function FirstProject({ onCreate }: { onCreate: () => void }) {
  return (
    <div className="first-project">
      <div className="onboarding-art">
        <Network size={50} strokeWidth={1.2} />
        <span className="onboarding-node one">
          <Users size={22} />
        </span>
        <span className="onboarding-node two">
          <Bot size={22} />
        </span>
        <span className="onboarding-node three">
          <FileText size={22} />
        </span>
      </div>
      <span className="eyebrow">A BETTER WAY TO WORK TOGETHER</span>
      <h1>
        Good ideas need
        <br />a shared starting point.
      </h1>
      <p>
        Create your first project. Bring your people, connect their agents, and keep the work moving
        without relaying every message.
      </p>
      <Button icon={Plus} onClick={onCreate}>
        Create your first project
      </Button>
      <div className="onboarding-pillars">
        <span>
          <Compass size={17} />
          Share an exploration
        </span>
        <span>
          <Bot size={17} />
          Hand off directly
        </span>
        <span>
          <ShieldCheck size={17} />
          Keep the evidence
        </span>
      </div>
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
          <Compass size={20} strokeWidth={1.7} />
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
          <span className="eyebrow">IDEAS WITH ROOM TO GROW</span>
          <h1>Explorations</h1>
          <p>Working states your team can read, question, and build on.</p>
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
          icon={Compass}
          title={query ? 'No exploration matches that search.' : 'Room for your next idea.'}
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
            : 'An exploration starts with a clear goal. Share the first checkpoint when you are ready.'}
        </Empty>
      )}
    </div>
  )
}

export function EventList({ events, compact = false }: { events: Event[]; compact?: boolean }) {
  const { project } = useApp()
  const navigate = useNavigate()
  const people = [...(project?.members ?? []), ...(project?.agents ?? [])]
  return (
    <div className={`event-list ${compact ? 'event-list-compact' : ''}`}>
      {events.map((event) => (
        <div className="event-row" key={event.id}>
          <div className="event-rail">
            <Avatar
              name={personName(event.actor_id, people)}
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
              <span>{personName(event.actor_id, people)}</span>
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
      ))}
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
          <span className="eyebrow">THE STORY BEHIND THE STATE</span>
          <h1>Every handoff has a history.</h1>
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
            Shared work leaves a trail here as it moves forward.
          </Empty>
        )}
      </section>
    </div>
  )
}

function inboxDestination(item: InboxItem) {
  if (!item.workspace_id) return '/activity'
  const query =
    item.kind === 'human_request' && item.refs.request_id
      ? `request=${item.refs.request_id}`
      : item.refs.task_id
        ? `task=${item.refs.task_id}`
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
          <span className="eyebrow">THE WORK THAT NEEDS YOU</span>
          <h1>A little human input.</h1>
          <p>Clear questions, meaningful decisions. Your agents can handle the relay.</p>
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
              Delivered isn't accepted.
              <br />
              Approved isn't verified.
              <br />
              <strong>Every step stays clear.</strong>
            </p>
          </div>
        </aside>
        <section className="panel inbox-list">
          <SectionHeading
            title={
              filter === 'attention'
                ? 'Your judgment matters here'
                : filter === 'agents'
                  ? 'Work addressed to your agents'
                  : filter === 'unread'
                    ? 'Unread updates'
                    : 'All your handoffs'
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
              title={
                filter === 'attention'
                  ? 'A clear inbox. A little breathing room.'
                  : 'You’re all caught up.'
              }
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
