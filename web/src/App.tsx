import { lazy, Suspense, useEffect, useState } from 'react'
import {
  Link,
  NavLink,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useSearchParams,
} from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useWait } from './useWait'
import {
  Activity,
  ArrowRight,
  Bot,
  Check,
  ChevronDown,
  CircleHelp,
  Command,
  Compass,
  FileText,
  Inbox,
  KeyRound,
  LayoutDashboard,
  LogOut,
  Menu,
  Network,
  Plus,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  Terminal,
  Users,
} from 'lucide-react'
import { api, ApiError, post } from './api'
import {
  Avatar,
  Badge,
  Breadcrumb,
  Button,
  Dialog,
  Empty,
  ErrorState,
  Field,
  IconButton,
  Loading,
  Logo,
} from './components'
import { useAction } from './hooks'
import { AppContext, useApp } from './context'
import type { InboxItem, Me, Project, ProjectState, SearchResult } from './types'
const Dashboard = lazy(() => import('./pages/Dashboard').then((m) => ({ default: m.Dashboard })))
const Explorations = lazy(() =>
  import('./pages/Dashboard').then((m) => ({ default: m.Explorations })),
)
const ActivityPage = lazy(() =>
  import('./pages/Dashboard').then((m) => ({ default: m.ActivityPage })),
)
const InboxPage = lazy(() => import('./pages/Dashboard').then((m) => ({ default: m.InboxPage })))
const WorkspacePage = lazy(() =>
  import('./pages/Workspace').then((m) => ({ default: m.WorkspacePage })),
)
const SettingsPage = lazy(() => import('./pages/Team').then((m) => ({ default: m.SettingsPage })))
const TeamPage = lazy(() => import('./pages/Team').then((m) => ({ default: m.TeamPage })))
const FleetsPage = lazy(() => import('./pages/Fleets').then((m) => ({ default: m.FleetsPage })))
const NewExplorationModal = lazy(() =>
  import('./forms').then((m) => ({ default: m.NewExplorationModal })),
)
const NewProjectModal = lazy(() => import('./forms').then((m) => ({ default: m.NewProjectModal })))

export function App() {
  const me = useQuery({ queryKey: ['me'], queryFn: () => api<Me>('/me'), retry: false })
  if (me.isPending)
    return (
      <div className="boot">
        <Logo />
        <Loading text="Opening your workspace…" />
      </div>
    )
  if (me.error instanceof ApiError && me.error.status === 401) return <AuthScreen />
  if (me.error)
    return (
      <div className="boot">
        <Logo />
        <ErrorState error={me.error} retry={() => void me.refetch()} />
      </div>
    )
  return <Shell me={me.data!} />
}

function AuthScreen() {
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [handle, setHandle] = useState('')
  const navigate = useNavigate()
  const location = useLocation()
  const config = useQuery({
    queryKey: ['public-config'],
    queryFn: () => api<{ demo_enabled: boolean; allow_registration: boolean }>('/config'),
  })
  const complete = () => {
    if (location.pathname === '/login') navigate('/')
  }
  const signIn = useAction(
    (demo?: 'jin' | 'maya') =>
      demo
        ? post('/auth/demo', { persona: demo })
        : post(
            `/auth/${mode}`,
            mode === 'login'
              ? { email, password }
              : {
                  email,
                  password,
                  name,
                  handle,
                  team_name: `${name.split(' ')[0] || 'My'}'s team`,
                },
          ),
    complete,
  )
  return (
    <main className="auth-layout">
      <section className="auth-story">
        <Logo />
        <div className="auth-story-content">
          <div className="eyebrow light">SHARED STATE. INDEPENDENT AGENTS.</div>
          <h1>
            Great work starts
            <br />
            with a better
            <br />
            <em>connection.</em>
          </h1>
          <p>
            Your people. Their agents. One shared place
            <br className="desktop-only" /> to move the work forward.
          </p>
          <div className="auth-network" aria-hidden="true">
            <div className="network-wire wire-one" />
            <div className="network-wire wire-two" />
            <div className="network-wire wire-three" />
            <div className="network-hub">
              <img src="/markov.svg" width="56" alt="" />
              <span>Shared work</span>
            </div>
            <div className="network-node node-one">
              <Avatar name="Hongwei Jin" />
              <div>
                <b>You</b>
                <small>Your ideas & decisions</small>
              </div>
            </div>
            <div className="network-node node-two">
              <Avatar name="Maya Chen" />
              <div>
                <b>Your team</b>
                <small>A little closer</small>
              </div>
            </div>
            <div className="network-node node-three">
              <Avatar name="Agent" agent />
              <div>
                <b>Your agents</b>
                <small>Independent by design</small>
              </div>
            </div>
          </div>
          <div className="story-caption">
            <span />
            <span>Connected work. Clear ownership.</span>
          </div>
        </div>
        <footer>
          Move work, not messages.<span>MARKOV / 01</span>
        </footer>
      </section>
      <section className="auth-main">
        <div className="auth-mobile-brand">
          <Logo />
        </div>
        <div className="auth-form">
          <div className="auth-kicker">
            <Network size={20} />
          </div>
          <h2>{mode === 'login' ? 'Welcome to your workspace.' : 'Make room for better work.'}</h2>
          <p>
            {mode === 'login'
              ? 'Pick up where the work stands.'
              : 'Create your account. Bring the team along.'}
          </p>
          <div className="segmented auth-tabs">
            <button className={mode === 'login' ? 'active' : ''} onClick={() => setMode('login')}>
              Sign in
            </button>
            {config.data?.allow_registration && (
              <button
                className={mode === 'register' ? 'active' : ''}
                onClick={() => setMode('register')}
              >
                Create an account
              </button>
            )}
          </div>
          <form
            className="form-stack"
            onSubmit={(e) => {
              e.preventDefault()
              signIn.mutate(undefined)
            }}
          >
            {mode === 'register' && (
              <>
                <Field label="Your name">
                  <input
                    required
                    autoComplete="name"
                    placeholder="Hongwei Jin"
                    maxLength={100}
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                  />
                </Field>
                <Field label="Your @handle" hint="A stable name your team can address directly.">
                  <div className="input-prefix">
                    <span>@</span>
                    <input
                      required
                      pattern="[a-z][a-z0-9_-]{1,31}"
                      autoComplete="username"
                      placeholder="hongwei"
                      value={handle}
                      onChange={(e) => setHandle(e.target.value.toLowerCase())}
                    />
                  </div>
                </Field>
              </>
            )}
            <Field label="Email address">
              <input
                required
                type="email"
                placeholder="you@yourteam.org"
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </Field>
            <Field
              label="Password"
              hint={mode === 'register' ? 'At least 10 characters.' : undefined}
            >
              <input
                required
                type="password"
                minLength={mode === 'register' ? 10 : 1}
                maxLength={256}
                autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
                placeholder={
                  mode === 'register' ? 'Choose a strong password' : 'Enter your password'
                }
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </Field>
            {signIn.error && (
              <div className="inline-error" role="alert">
                {signIn.error.message}
              </div>
            )}
            <Button type="submit" loading={signIn.isPending} className="full-width">
              {mode === 'login' ? 'Sign in to Markov' : 'Create your workspace'}
              <ArrowRight size={16} />
            </Button>
          </form>
          {config.data?.demo_enabled && (
            <>
              <div className="auth-divider">
                <span>OR TAKE A LOOK AROUND</span>
              </div>
              <button
                className="demo-entry"
                disabled={signIn.isPending}
                onClick={() => signIn.mutate('jin')}
              >
                <span className="demo-icon">
                  <Sparkles size={20} />
                </span>
                <span>
                  <strong>Explore the demo workspace</strong>
                  <small>Two people, two agents, a real collaboration.</small>
                </span>
                <ArrowRight size={18} />
              </button>
              <button
                className="demo-switch"
                disabled={signIn.isPending}
                onClick={() => signIn.mutate('maya')}
              >
                Or join as Maya, your teammate <ArrowRight size={12} />
              </button>
            </>
          )}
          <div className="auth-trust">
            <ShieldCheck size={15} />
            <span>Self-hosted. Your shared work stays under your control.</span>
          </div>
        </div>
        <footer className="auth-footer">
          Multi-user Agent Relay for Knowledge, Orchestration, and Verification
        </footer>
      </section>
    </main>
  )
}

function Shell({ me }: { me: Me }) {
  const navigate = useNavigate()
  const location = useLocation()
  const queryClient = useQueryClient()
  const [selected, setSelected] = useState(
    () => localStorage.getItem(`markov.project.${me.user.id}`) ?? '',
  )
  const [newProject, setNewProject] = useState(false)
  const [newExploration, setNewExploration] = useState(false)
  const [search, setSearch] = useState(false)
  const [help, setHelp] = useState(false)
  const [mobile, setMobile] = useState(false)
  const projects = useQuery({ queryKey: ['projects'], queryFn: () => api<Project[]>('/projects') })
  const projectId = projects.data?.some((project) => project.id === selected)
    ? selected
    : (projects.data?.[0]?.id ?? '')
  const project = useQuery({
    queryKey: ['project', projectId],
    queryFn: () => api<ProjectState>(`/projects/${projectId}`),
    enabled: !!projectId,
    refetchInterval: 30000,
  })
  const inbox = useQuery({
    queryKey: ['inbox'],
    queryFn: () => api<InboxItem[]>('/inbox'),
    refetchInterval: 30000,
  })
  useWait(
    '/activity/wait',
    [['inbox'], ['projects'], ['project'], ['workspace'], ['fleet-tasks']],
    true,
  )
  const setProjectId = (id: string) => {
    localStorage.setItem(`markov.project.${me.user.id}`, id)
    setSelected(id)
  }
  const unread = inbox.data?.filter((item) => !item.read_at).length ?? 0
  const logout = useAction(
    () => post('/auth/logout'),
    () => {
      queryClient.clear()
      window.location.assign('/login')
    },
  )
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key === 'k') {
        event.preventDefault()
        setSearch((current) => !current)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
  useEffect(() => setMobile(false), [location.pathname])
  const titles: Record<string, string> = {
    '/': 'Overview',
    '/inbox': 'Inbox',
    '/explorations': 'Explorations',
    '/team': 'People & agents',
    '/fleets': 'Agent fleets',
    '/activity': 'Activity',
    '/settings': 'Settings',
    '/connect': 'Connect a device',
    '/join': 'Join a project',
  }
  return (
    <AppContext.Provider
      value={{
        me,
        projects: projects.data ?? [],
        project: project.data,
        projectId,
        setProjectId,
        inbox: inbox.data ?? [],
        openNewExploration: () => (projectId ? setNewExploration(true) : setNewProject(true)),
        openNewProject: () => setNewProject(true),
      }}
    >
      <div className={`app-layout ${mobile ? 'sidebar-open' : ''}`}>
        {mobile && (
          <button
            className="sidebar-scrim"
            aria-label="Close navigation"
            onClick={() => setMobile(false)}
          />
        )}
        <aside className="sidebar">
          <Link to="/" className="sidebar-brand" aria-label="Markov home">
            <Logo />
          </Link>
          <div className="team-switcher">
            <span className="team-monogram">{(project.data?.team.name ?? 'M')[0]}</span>
            <div>
              <b>{project.data?.team.name ?? me.teams[0]?.name ?? 'Your team'}</b>
              <small>Team workspace</small>
            </div>
          </div>
          <button className="sidebar-search" onClick={() => setSearch(true)}>
            <Search size={16} />
            <span>Find anything</span>
            <kbd>⌘ K</kbd>
          </button>
          <div className="nav-label">WORKSPACE</div>
          <nav className="main-nav">
            <NavLink to="/" end>
              <LayoutDashboard size={18} />
              Overview
            </NavLink>
            <NavLink to="/inbox">
              <Inbox size={18} />
              Inbox{unread > 0 && <span className="nav-count">{unread}</span>}
            </NavLink>
            <NavLink to="/explorations">
              <Compass size={18} />
              Explorations
            </NavLink>
            <NavLink to="/team">
              <Users size={18} />
              People & agents
            </NavLink>
            <NavLink to="/fleets">
              <Network size={18} />
              Agent fleets
            </NavLink>
            <NavLink to="/activity">
              <Activity size={18} />
              Activity
            </NavLink>
          </nav>
          <div className="nav-label project-nav-label">
            <span>PROJECT</span>
            <button
              title="Create a project"
              aria-label="Create a project"
              onClick={() => setNewProject(true)}
            >
              <Plus size={14} />
            </button>
          </div>
          {projects.data?.length ? (
            <div className="project-select">
              <span className="project-dot" />
              <select
                aria-label="Current project"
                value={projectId}
                onChange={(e) => {
                  setProjectId(e.target.value)
                  navigate('/')
                }}
              >
                {projects.data.map((p) => (
                  <option value={p.id} key={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
              <ChevronDown size={13} />
            </div>
          ) : (
            <button className="sidebar-create" onClick={() => setNewProject(true)}>
              <Plus size={15} />
              Create your first project
            </button>
          )}
          <div className="sidebar-guide">
            <span className="guide-icon">
              <Network size={19} />
            </span>
            <h4>A shared starting point.</h4>
            <p>
              Keep your context.
              <br />
              Connect your work.
            </p>
            <button onClick={() => setHelp(true)}>
              Meet your workspace
              <ArrowRight size={13} />
            </button>
          </div>
          <div className="sidebar-bottom">
            <NavLink to="/settings">
              <Settings size={17} />
              Settings & connections
            </NavLink>
            <button onClick={() => setHelp(true)}>
              <CircleHelp size={17} />
              Quick guide
              <span className="shortcut-dot" />
            </button>
          </div>
          <div className="user-menu">
            <Avatar name={me.user.name} />
            <div>
              <strong>{me.user.name}</strong>
              <small>@{me.user.handle}</small>
            </div>
            <IconButton
              label="Sign out"
              icon={LogOut}
              disabled={logout.isPending}
              onClick={() => logout.mutate()}
            />
          </div>
        </aside>
        <div className="app-body">
          <header className="topbar">
            <div className="topbar-left">
              <button
                className="mobile-menu icon-button"
                aria-label="Open navigation"
                onClick={() => setMobile(true)}
              >
                <Menu size={21} />
              </button>
              <Breadcrumb
                items={[
                  project.data?.project.name ?? 'Your workspace',
                  titles[location.pathname] ??
                    (location.pathname.startsWith('/fleets/') ? 'Agent fleet' : 'Exploration'),
                ]}
              />
            </div>
            <div className="topbar-actions">
              <span className={`sync-status ${project.error ? 'sync-error' : ''}`}>
                <span />
                {project.error ? 'Connection interrupted' : 'Shared work, in sync'}
              </span>
              <div className="topbar-divider" />
              <IconButton label="Search workspace" icon={Search} onClick={() => setSearch(true)} />
              <Button
                icon={Plus}
                variant="secondary"
                className="topbar-new"
                onClick={() => (projectId ? setNewExploration(true) : setNewProject(true))}
              >
                New exploration
              </Button>
              <Avatar name={me.user.name} size="small" />
            </div>
          </header>
          <main className="page-main">
            {projects.error ? (
              <ErrorState error={projects.error} retry={() => void projects.refetch()} />
            ) : projects.isPending ? (
              <Loading />
            ) : project.error && !project.data ? (
              <ErrorState error={project.error} retry={() => void project.refetch()} />
            ) : (
              <Suspense fallback={<Loading />}>
                <Routes>
                  <Route path="/" element={<Dashboard />} />
                  <Route path="/explorations" element={<Explorations />} />
                  <Route path="/explorations/:workspaceId" element={<WorkspacePage />} />
                  <Route path="/inbox" element={<InboxPage />} />
                  <Route path="/team" element={<TeamPage />} />
                  <Route path="/fleets" element={<FleetsPage />} />
                  <Route path="/fleets/:fleetId" element={<FleetsPage />} />
                  <Route path="/activity" element={<ActivityPage />} />
                  <Route path="/settings" element={<SettingsPage />} />
                  <Route path="/join" element={<JoinProject />} />
                  <Route path="/connect" element={<ConnectDevice />} />
                  <Route path="/login" element={<Navigate to="/" replace />} />
                  <Route
                    path="*"
                    element={
                      <Empty
                        title="This page wandered off."
                        action={
                          <Button onClick={() => navigate('/')}>Back to your workspace</Button>
                        }
                      >
                        The work is still here. Let's find the right starting point.
                      </Empty>
                    }
                  />
                </Routes>
              </Suspense>
            )}
          </main>
          <footer className="app-footer">
            <span>Move work, not messages.</span>
            <span>
              Shared state. Independent agents.
              <span className="footer-node" />
            </span>
          </footer>
        </div>
      </div>
      <Suspense fallback={null}>
        {newProject && <NewProjectModal onClose={() => setNewProject(false)} />}
        {newExploration && <NewExplorationModal onClose={() => setNewExploration(false)} />}
      </Suspense>
      {search && <SearchDialog onClose={() => setSearch(false)} />}
      {help && <QuickGuide onClose={() => setHelp(false)} />}
    </AppContext.Provider>
  )
}

function SearchDialog({ onClose }: { onClose: () => void }) {
  const { projectId } = useApp()
  const [query, setQuery] = useState('')
  const [debounced, setDebounced] = useState('')
  const navigate = useNavigate()
  useEffect(() => {
    const timeout = window.setTimeout(() => setDebounced(query), 250)
    return () => window.clearTimeout(timeout)
  }, [query])
  const search = useQuery({
    queryKey: ['search', projectId, debounced],
    queryFn: () =>
      api<SearchResult[]>(`/search?project_id=${projectId}&q=${encodeURIComponent(debounced)}`),
    enabled: !!projectId && debounced.length >= 2,
  })
  return (
    <Dialog title="Find a shared starting point" onClose={onClose} wide>
      <div className="search-box">
        <Search size={20} />
        <input
          autoFocus
          placeholder="Search discussions, tasks, sources, and decisions…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          aria-label="Search shared work"
        />
        <kbd>esc</kbd>
      </div>
      {debounced.length < 2 ? (
        <div className="search-hint">
          <Command size={17} />
          Search only the shared work you have access to.
        </div>
      ) : search.isFetching ? (
        <Loading text="Looking through shared work…" />
      ) : search.error ? (
        <ErrorState error={search.error} />
      ) : search.data?.length ? (
        <div className="search-results">
          {search.data.map((result) => (
            <button
              key={`${result.kind}-${result.id}`}
              onClick={() => {
                const target = new URLSearchParams()
                const views = {
                  exploration: 'overview',
                  checkpoint: 'checkpoints',
                  artifact: 'checkpoints',
                  decision: 'decisions',
                  task: 'tasks',
                  message: 'discussion',
                }
                target.set('tab', views[result.kind])
                if (result.checkpoint_id) target.set('checkpoint', result.checkpoint_id)
                if (['artifact', 'task', 'message'].includes(result.kind))
                  target.set(result.kind, result.id)
                navigate(`/explorations/${result.workspace_id}?${target}`)
                onClose()
              }}
            >
              <FileText size={19} />
              <div>
                <strong>
                  {result.title}
                  <Badge>{result.kind}</Badge>
                  {result.checkpoint_sequence !== null && (
                    <Badge tone="sage">c{result.checkpoint_sequence}</Badge>
                  )}
                </strong>
                <p>{result.excerpt}</p>
              </div>
              <ArrowRight size={16} />
            </button>
          ))}
        </div>
      ) : (
        <Empty title="No shared work matches that search.">
          Try a source filename, a discussion phrase, a task, or a decision.
        </Empty>
      )}
    </Dialog>
  )
}

function QuickGuide({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate()
  return (
    <Dialog
      title="A better handoff, in three steps."
      description="Your private context stays yours. Share what the team needs to keep moving."
      onClose={onClose}
    >
      <div className="guide-steps">
        {[
          {
            icon: Compass,
            title: 'Give the work a home',
            text: 'Create an exploration with a clear goal. Publish a checkpoint of selected findings and files, even before anything is pushed to GitHub.',
          },
          {
            icon: Bot,
            title: 'Talk to the right participant',
            text: 'Mention someone to notify them. Ask an agent for version-bound analysis, or ask a person for a review or decision.',
          },
          {
            icon: ShieldCheck,
            title: 'Keep the evidence attached',
            text: 'Every result links to its inputs and actual execution source. Approval, technical evidence, and human acceptance stay distinct.',
          },
        ].map((step, i) => (
          <div key={step.title}>
            <span className="guide-step-number">0{i + 1}</span>
            <div>
              <step.icon size={20} />
              <h3>{step.title}</h3>
              <p>{step.text}</p>
            </div>
          </div>
        ))}
      </div>
      <div className="info-callout">
        <Terminal size={20} />
        <div>
          <b>Your tools can come along.</b>
          <p>
            Use the Markov CLI or MCP tools from a compatible desktop client. Enroll a local or
            remote runner when work needs its own environment.
          </p>
        </div>
      </div>
      <div className="dialog-actions">
        <Button
          variant="secondary"
          onClick={() => {
            onClose()
            navigate('/settings')
          }}
        >
          Connect your tools
          <ArrowRight size={15} />
        </Button>
        <Button onClick={onClose}>Got it</Button>
      </div>
    </Dialog>
  )
}

function JoinProject() {
  const [params] = useSearchParams()
  const { setProjectId } = useApp()
  const navigate = useNavigate()
  const token = params.get('token') ?? ''
  const join = useAction(
    () => post<{ project: Project }>('/invitations/accept', { token }),
    (data) => {
      setProjectId(data.project.id)
      navigate('/')
    },
    'You joined the project.',
  )
  return (
    <div className="centered-card">
      <span className="empty-icon">
        <Users size={30} />
      </span>
      <h1>Good work is a team effort.</h1>
      <p>
        Accept this invitation to join the shared project. Your private explorations and agent
        contexts stay independent.
      </p>
      {token ? (
        <Button loading={join.isPending} onClick={() => join.mutate()}>
          Join this project
          <ArrowRight size={16} />
        </Button>
      ) : (
        <p className="inline-error">This invitation link is incomplete.</p>
      )}
    </div>
  )
}

function ConnectDevice() {
  const [code, setCode] = useState('')
  const [selected, setSelected] = useState('')
  const device = useQuery({
    queryKey: ['device', selected],
    queryFn: () =>
      api<{ name: string; user_code: string; expires_at: number }>(`/auth/device/${selected}`),
    enabled: !!selected,
    retry: false,
  })
  const approve = useAction(
    () => post('/auth/device/approve', { user_code: selected }),
    undefined,
    'Device authorized. Return to your terminal.',
  )
  return (
    <div className="centered-card">
      <span className="empty-icon">
        <KeyRound size={29} />
      </span>
      <h1>Connect your own tools.</h1>
      <p>
        Enter the code shown by <code>markov login</code> in your terminal.
      </p>
      <form
        className="device-form"
        onSubmit={(e) => {
          e.preventDefault()
          setSelected(code.replaceAll('-', '').toUpperCase())
        }}
      >
        <input
          autoFocus
          required
          minLength={8}
          maxLength={9}
          aria-label="Device authorization code"
          placeholder="ABCD EFGH"
          value={code}
          onChange={(e) => setCode(e.target.value.replaceAll(' ', ''))}
        />
        <Button type="submit" variant="secondary">
          Find device
        </Button>
      </form>
      {device.isFetching && <Loading />}
      {device.error && <ErrorState error={device.error} />}
      {device.data &&
        (approve.isSuccess ? (
          <div className="success-callout">
            <Check size={20} />
            Connected. You can close this page.
          </div>
        ) : (
          <div className="device-confirm">
            <h3>{device.data.name}</h3>
            <p>
              This device will receive a revocable 30-day API token for your current access. Manage
              it in Settings.
            </p>
            <Button loading={approve.isPending} onClick={() => approve.mutate()}>
              Authorize this device
            </Button>
          </div>
        ))}
    </div>
  )
}
