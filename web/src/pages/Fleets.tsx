import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import {
  ArrowLeft,
  ArrowRight,
  Check,
  FileText,
  Network,
  Pause,
  Play,
  Plus,
  Settings2,
  Trash2,
} from 'lucide-react'
import { api, ApiError, bytes, fullDate, idempotency, patch, personName, post } from '../api'
import { hasAvailableModelProfile, isTaskApprovalExpired } from '../agents'
import { HANDLE_PATTERN } from '../patterns'
import {
  Avatar,
  Badge,
  Button,
  Dialog,
  Empty,
  ErrorState,
  Field,
  Form,
  Loading,
  SectionHeading,
  Status,
} from '../components'
import { useApp } from '../context'
import { useWait } from '../useWait'
import { useAction } from '../hooks'
import type {
  Agent,
  ArtifactKind,
  Checkpoint,
  Fleet,
  FleetDelegation,
  FleetDelegationResult,
  FleetPool,
  FleetPoolPolicy,
  SavedFleetPolicy,
  Task,
  WorkspaceState,
} from '../types'

export function FleetsPage() {
  const { fleetId } = useParams()
  const { project, projectId, setProjectId, me, openNewProject } = useApp()
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const [editing, setEditing] = useState<Fleet | 'new' | null>(null)
  // Fleet metadata and fleet lists refresh via the fleet-detail poll below; this
  // component only waits on the workspace the operator is actually watching.
  const fleets = useQuery({
    queryKey: ['fleets', projectId],
    queryFn: () => api<Fleet[]>(`/fleets?project_id=${encodeURIComponent(projectId)}`),
    enabled: !!projectId,
    refetchInterval: 30000,
  })
  const detail = useQuery({
    queryKey: ['fleet', fleetId],
    queryFn: () => api<Fleet>(`/fleets/${fleetId}`),
    enabled: !!fleetId,
    refetchInterval: 30000,
  })
  useEffect(() => {
    if (detail.data && !detail.error && detail.data.project_id !== projectId)
      setProjectId(detail.data.project_id)
  }, [detail.data, detail.error, projectId, setProjectId])
  const pause = useAction(
    (fleet: Fleet) =>
      patch(
        `/fleets/${fleet.id}`,
        { status: fleet.status === 'active' ? 'paused' : 'active' },
        fleet.version,
      ),
    undefined,
    'Fleet delegation updated.',
  )
  if (!projectId && !fleetId)
    return (
      <Empty
        icon={Network}
        title="Start with a shared project."
        action={<Button onClick={openNewProject}>Create a project</Button>}
      >
        Then group your own agents into an explicit fleet.
      </Empty>
    )
  if (fleetId && detail.error)
    return <ErrorState error={detail.error} retry={() => void detail.refetch()} />
  if (fleets.error) return <ErrorState error={fleets.error} retry={() => void fleets.refetch()} />
  if (
    !project ||
    !fleets.data ||
    (fleetId && (!detail.data || detail.data.project_id !== projectId))
  )
    return <Loading text="Opening agent fleets…" />
  const fleet = fleetId ? detail.data : undefined
  const owned = fleet?.owner_id === me.user.id
  return (
    <div className="page fleet-page">
      {fleet && (
        <Link className="back-link" to="/fleets">
          <ArrowLeft size={14} />
          All fleets
        </Link>
      )}
      <div className="page-heading">
        <div>
          {fleet && <span className="eyebrow">AGENT FLEET</span>}
          <h1>{fleet ? fleet.name : 'Agent fleets'}</h1>
          <p>
            {fleet
              ? `@${fleet.handle} · owned by ${personName(fleet.owner_id, project.members)}`
              : 'Group your own agents to split bounded work and reuse each other’s published results.'}
          </p>
        </div>
        <Button icon={Plus} onClick={() => setEditing('new')}>
          Create fleet
        </Button>
      </div>
      {fleet ? (
        <>
          <section className="panel fleet-summary">
            <div className="section-heading">
              <div className="fleet-badges">
                <Badge tone={fleet.status === 'paused' ? 'amber' : 'sage'}>{fleet.status}</Badge>
                <Badge>{fleet.member_count} members</Badge>
                <Badge>One owner · one project</Badge>
              </div>
              {owned && (
                <div className="button-row">
                  <Button variant="secondary" icon={Settings2} onClick={() => setEditing(fleet)}>
                    Edit fleet
                  </Button>
                  <Button
                    variant="secondary"
                    icon={fleet.status === 'active' ? Pause : Play}
                    loading={pause.isPending}
                    onClick={() => pause.mutate(fleet)}
                  >
                    {fleet.status === 'active' ? 'Pause fleet' : 'Resume fleet'}
                  </Button>
                </div>
              )}
            </div>
            {fleet.description && <p>{fleet.description}</p>}
            {fleet.status === 'paused' && (
              <p className="fleet-notice">
                New work and queued claims are paused. Running attempts keep their existing lease
                and cancellation rules.
              </p>
            )}
            {!owned && (
              <p className="muted">
                This fleet is managed by its owner. You can inspect work within your current
                exploration audience.
              </p>
            )}
            <dl className="definition-list">
              <dt>Shared analysis</dt>
              <dd>
                {fleet.effective_policy.auto_accept_analysis &&
                !fleet.effective_policy.require_approval_for.includes('analysis')
                  ? 'May auto-accept; manual agents still require approval'
                  : 'Owner approval required'}
              </dd>
              <dt>Named recipes</dt>
              <dd>Exact owner approval required</dd>
              <dt>Agent delegation</dt>
              <dd>
                {fleet.effective_policy.max_delegation_depth
                  ? 'One hop, bound to the current lease'
                  : 'Disabled by effective policy'}
              </dd>
              <dt>Task budget</dt>
              <dd>{fleet.effective_policy.max_fleet_tasks_per_checkpoint} per checkpoint</dd>
              <dt>Context pool</dt>
              <dd>
                {fleet.effective_policy.context_pool.max_pool_items} results ·{' '}
                {fleet.effective_policy.context_pool.max_pool_chars.toLocaleString()} characters ·
                same checkpoint
              </dd>
            </dl>
            <details className="raw-details">
              <summary>Inspect saved and effective policy</summary>
              <pre>
                {JSON.stringify(
                  { saved: fleet.delegation_policy, effective: fleet.effective_policy },
                  null,
                  2,
                )}
              </pre>
            </details>
          </section>
          <FleetMembers
            key={fleet.id}
            fleet={fleet}
            fleets={fleets.data}
            agents={project.agents}
            owned={owned}
          />
          <FleetWork key={fleet.id} fleet={fleet} owned={owned} />
        </>
      ) : fleets.data.length ? (
        <div className="fleet-grid">
          {fleets.data.map((item) => (
            <Link
              className="panel fleet-card"
              to={`/fleets/${item.id}${params.size ? `?${params}` : ''}`}
              key={item.id}
            >
              <div className="section-heading">
                <Network size={24} />
                <Badge tone={item.status === 'paused' ? 'amber' : 'sage'}>{item.status}</Badge>
              </div>
              <h2>{item.name}</h2>
              <p>
                @{item.handle} · {personName(item.owner_id, project.members)}
              </p>
              <p>{item.description || 'An explicit group of personal agent identities.'}</p>
              <div className="fleet-badges">
                <Badge>{item.member_count} members</Badge>
                <span>
                  {
                    item.members.filter(
                      (agent) => !agent.paused && agent.runners.some((runner) => runner.online),
                    ).length
                  }{' '}
                  with recent runner heartbeat
                </span>
              </div>
              <span className="text-link">
                Open fleet <ArrowRight size={14} />
              </span>
            </Link>
          ))}
        </div>
      ) : (
        <Empty
          icon={Network}
          title="A shared effort starts with an explicit group."
          action={<Button onClick={() => setEditing('new')}>Create your first fleet</Button>}
        >
          Add your agents, choose an exploration, and delegate work against a fixed checkpoint.
        </Empty>
      )}
      {editing && (
        <FleetEditor
          key={editing === 'new' ? 'new' : `${editing.id}:${editing.version}`}
          fleet={editing === 'new' ? undefined : editing}
          onClose={() => setEditing(null)}
          onCreated={(created) => {
            setEditing(null)
            navigate(`/fleets/${created.id}${params.size ? `?${params}` : ''}`)
          }}
        />
      )}
    </div>
  )
}

function FleetMembers({
  fleet,
  fleets,
  agents,
  owned,
}: {
  fleet: Fleet
  fleets: Fleet[]
  agents: Agent[]
  owned: boolean
}) {
  const [selected, setSelected] = useState('')
  const assigned = new Set(fleets.flatMap((item) => item.members.map((agent) => agent.id)))
  const available = agents.filter(
    (agent) => agent.owner_id === fleet.owner_id && !assigned.has(agent.id),
  )
  const add = useAction(
    () => {
      if (!available.some((agent) => agent.id === selected))
        throw new Error('Choose an available agent owned by this fleet owner.')
      return post(`/fleets/${fleet.id}/members`, { agent_id: selected })
    },
    () => setSelected(''),
    'Fleet member added.',
  )
  const remove = useAction(
    (id: string) => api(`/fleets/${fleet.id}/members/${id}`, { method: 'DELETE' }),
    undefined,
    'Membership removed. Existing task inputs are retained.',
  )
  return (
    <section className="panel fleet-members" aria-label="Fleet members">
      <SectionHeading title="Fleet members" count={fleet.member_count} />
      {fleet.members.length ? (
        <div className="fleet-member-list">
          {fleet.members.map((agent) => (
            <div className="fleet-member-row" key={agent.id}>
              <Avatar name={agent.name} agent />
              <div>
                <b>{agent.name}</b>
                <small>
                  @{agent.handle} ·{' '}
                  {agent.paused
                    ? 'agent paused'
                    : agent.runners.some((runner) => runner.online)
                      ? 'recent runner heartbeat'
                      : 'no recent runner heartbeat'}{' '}
                  ·{' '}
                  {agent.policy === 'manual'
                    ? 'manual acceptance'
                    : agent.policy === 'owner_only'
                      ? 'auto for owner, approval for teammates'
                      : 'shared-analysis delegation'}
                </small>
              </div>
              {owned && (
                <Button
                  variant="ghost"
                  icon={Trash2}
                  loading={remove.isPending}
                  onClick={() => remove.mutate(agent.id)}
                  aria-label={`Remove ${agent.name} from fleet`}
                >
                  Remove
                </Button>
              )}
            </div>
          ))}
        </div>
      ) : (
        <p className="muted">
          No members yet. Membership is explicit and does not grant exploration access.
        </p>
      )}
      {owned && (
        <Form
          onSubmit={(event) => {
            event.preventDefault()
            add.mutate()
          }}
        >
          <Field
            label="Add an agent to this fleet"
            hint="Only your agents in this project that do not already belong to a fleet, including paused fleets."
          >
            <select
              required
              value={available.some((agent) => agent.id === selected) ? selected : ''}
              onChange={(event) => setSelected(event.target.value)}
            >
              <option value="" disabled>
                {available.length ? 'Choose your agent' : 'No unassigned agents available'}
              </option>
              {available.map((agent) => (
                <option key={agent.id} value={agent.id}>
                  @{agent.handle} · {agent.name}
                </option>
              ))}
            </select>
          </Field>
          <Button
            type="submit"
            icon={Plus}
            loading={add.isPending}
            disabled={!available.some((agent) => agent.id === selected)}
          >
            Add member
          </Button>
        </Form>
      )}
    </section>
  )
}

function FleetEditor({
  fleet,
  onClose,
  onCreated,
}: {
  fleet?: Fleet
  onClose: () => void
  onCreated: (fleet: Fleet) => void
}) {
  const { projectId } = useApp()
  const [name, setName] = useState(fleet?.name ?? '')
  const [handle, setHandle] = useState(fleet?.handle ?? '')
  const [description, setDescription] = useState(fleet?.description ?? '')
  const [changes, setChanges] = useState<SavedFleetPolicy>({})
  const policy = fleet
    ? {
        ...fleet.effective_policy,
        ...fleet.delegation_policy,
        ...changes,
        context_pool: {
          ...fleet.effective_policy.context_pool,
          ...fleet.delegation_policy.context_pool,
          ...changes.context_pool,
        },
      }
    : undefined
  const changePool = (next: Partial<FleetPoolPolicy>) =>
    setChanges((current) => ({ ...current, context_pool: { ...current.context_pool, ...next } }))
  const save = useAction(
    () =>
      fleet
        ? patch<Fleet>(
            `/fleets/${fleet.id}`,
            {
              name,
              description,
              ...(Object.keys(changes).length
                ? {
                    delegation_policy: {
                      ...fleet.delegation_policy,
                      ...changes,
                      ...(changes.context_pool
                        ? {
                            context_pool: {
                              ...fleet.delegation_policy.context_pool,
                              ...changes.context_pool,
                            },
                          }
                        : {}),
                    },
                  }
                : {}),
            },
            fleet.version,
          )
        : post<Fleet>('/fleets', { project_id: projectId, name, handle, description }),
    (saved) => (fleet ? onClose() : onCreated(saved)),
    fleet ? 'Fleet settings saved.' : 'Fleet created. Add your agent identities next.',
  )
  return (
    <Dialog
      title={fleet ? 'Set the boundaries for this fleet.' : 'Name a shared effort.'}
      onClose={onClose}
      wide={!!fleet}
    >
      <Form
        onSubmit={(event) => {
          event.preventDefault()
          save.mutate()
        }}
      >
        <div className="form-row">
          <Field label="Fleet name">
            <input
              required
              autoFocus
              maxLength={100}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </Field>
          <Field label="Fleet @handle">
            <input
              required
              disabled={!!fleet}
              pattern={HANDLE_PATTERN}
              maxLength={32}
              value={handle}
              onChange={(event) => setHandle(event.target.value.toLowerCase())}
            />
          </Field>
        </div>
        <Field label="Fleet purpose">
          <textarea
            rows={2}
            maxLength={2000}
            value={description}
            onChange={(event) => setDescription(event.target.value)}
          />
        </Field>
        {policy ? (
          <>
            <p className="muted">
              Changed policy fields override instance defaults. Instance ceilings still apply;
              unchanged inherited settings keep following the instance.
            </p>
            <label className="checkbox-line">
              <input
                type="checkbox"
                checked={
                  policy.auto_accept_analysis && !policy.require_approval_for.includes('analysis')
                }
                onChange={(event) =>
                  setChanges((current) => ({
                    ...current,
                    auto_accept_analysis: event.target.checked,
                    require_approval_for: event.target.checked
                      ? policy.require_approval_for.filter((kind) => kind !== 'analysis')
                      : Array.from(
                          new Set([...policy.require_approval_for, 'analysis'] as (
                            'analysis' | 'experiment'
                          )[]),
                        ),
                  }))
                }
              />
              Allow automatic shared analysis
            </label>
            <label className="checkbox-line">
              <input
                type="checkbox"
                checked={policy.max_delegation_depth === 1}
                onChange={(event) =>
                  setChanges((current) => ({
                    ...current,
                    max_delegation_depth: event.target.checked ? 1 : 0,
                  }))
                }
              />
              Allow one-hop agent-to-agent delegation
            </label>
            <Field
              label="Maximum tasks per checkpoint"
              hint={`Current effective limit: ${fleet!.effective_policy.max_fleet_tasks_per_checkpoint}`}
            >
              <input
                required
                type="number"
                min={1}
                max={200}
                value={policy.max_fleet_tasks_per_checkpoint}
                onChange={(event) =>
                  setChanges((current) => ({
                    ...current,
                    max_fleet_tasks_per_checkpoint: Number(event.target.value),
                  }))
                }
              />
            </Field>
            <div className="form-row">
              <Field
                label="Maximum pooled results"
                hint={`Current effective limit: ${fleet!.effective_policy.context_pool.max_pool_items}`}
              >
                <input
                  required
                  type="number"
                  min={1}
                  max={100}
                  value={policy.context_pool.max_pool_items}
                  onChange={(event) => changePool({ max_pool_items: Number(event.target.value) })}
                />
              </Field>
              <Field
                label="Maximum pool characters"
                hint={`Current effective limit: ${fleet!.effective_policy.context_pool.max_pool_chars}`}
              >
                <input
                  required
                  type="number"
                  min={1}
                  max={200000}
                  value={policy.context_pool.max_pool_chars}
                  onChange={(event) => changePool({ max_pool_chars: Number(event.target.value) })}
                />
              </Field>
            </div>
            <fieldset className="fleet-kinds">
              <legend>Result kinds included in the pool</legend>
              {(['document', 'code', 'log', 'data'] as ArtifactKind[]).map((kind) => (
                <label className="checkbox-line" key={kind}>
                  <input
                    type="checkbox"
                    checked={policy.context_pool.include_kinds.includes(kind)}
                    onChange={(event) =>
                      changePool({
                        include_kinds: event.target.checked
                          ? [...policy.context_pool.include_kinds, kind]
                          : policy.context_pool.include_kinds.filter((item) => item !== kind),
                      })
                    }
                  />
                  {kind}
                </label>
              ))}
            </fieldset>
            <p className="muted">
              Manual agents and named recipes always need exact owner approval. The context pool
              stays within one exploration and checkpoint.
            </p>
          </>
        ) : (
          <p className="muted">
            The new fleet uses instance defaults. Inspect its effective policy before delegating
            work; you can edit it after creation.
          </p>
        )}
        <div className="dialog-actions">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" icon={Check} loading={save.isPending}>
            {fleet ? 'Save fleet' : 'Create fleet'}
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}

function FleetWork({ fleet, owned }: { fleet: Fleet; owned: boolean }) {
  const { project } = useApp()
  const [params, setParams] = useSearchParams()
  const [status, setStatus] = useState('')
  const [delegating, setDelegating] = useState(false)
  const workspaceId = params.get('workspace') ?? ''
  useWait(
    workspaceId ? `/workspaces/${workspaceId}/wait` : '',
    [
      ['fleet-tasks', fleet.id, workspaceId],
      ['workspace', workspaceId],
      ['fleet-pool', fleet.id, workspaceId],
    ],
    !!workspaceId,
  )
  const workspace = project?.workspaces.find((item) => item.id === workspaceId)
  const state = useQuery({
    queryKey: ['workspace', workspaceId],
    queryFn: () => api<WorkspaceState>(`/workspaces/${workspaceId}`),
    enabled: !!workspace,
    refetchInterval: 30000,
    retry: false,
  })
  // A previously selected exploration may have become restricted for this viewer; drop
  // the stale id from the URL so the selector falls back to "choose an exploration".
  const dropped = useRef(false)
  useEffect(() => {
    if (!workspaceId || !state.error || dropped.current) return
    dropped.current = true
    setParams(
      (previous) => {
        const next = new URLSearchParams(previous)
        next.delete('workspace')
        next.delete('checkpoint')
        return next
      },
      { replace: true },
    )
  }, [workspaceId, state.error, setParams])
  const checkpoint = state.data?.checkpoints.find(
    (item) => item.id === (params.get('checkpoint') ?? state.data.workspace.current_checkpoint_id),
  )
  const tasks = useQuery({
    queryKey: ['fleet-tasks', fleet.id, workspaceId, status],
    queryFn: () =>
      api<Task[]>(
        `/fleets/${fleet.id}/tasks?${new URLSearchParams({ workspace_id: workspaceId, ...(status ? { status } : {}), limit: '100' })}`,
      ),
    enabled: !!workspace && !!state.data && !state.error,
    refetchInterval: 30000,
  })
  const pool = useQuery({
    queryKey: ['fleet-pool', fleet.id, workspaceId, checkpoint?.id],
    queryFn: () =>
      api<FleetPool>(
        `/fleets/${fleet.id}/context-pool?${new URLSearchParams({ workspace_id: workspaceId, checkpoint_id: checkpoint!.id })}`,
      ),
    enabled: !!workspace && !!checkpoint && !state.error,
    refetchInterval: 30000,
  })
  const chooseWorkspace = (id: string) => {
    setDelegating(false)
    setParams((previous) => {
      const next = new URLSearchParams(previous)
      if (id) next.set('workspace', id)
      else next.delete('workspace')
      next.delete('checkpoint')
      return next
    })
  }
  const error = state.error || tasks.error || pool.error
  return (
    <section className="panel fleet-work" aria-label="Fleet work and context">
      <SectionHeading title="Shared work and context" />
      <div className="form-row">
        <Field label="Fleet exploration">
          <select
            value={workspace?.id ?? ''}
            onChange={(event) => chooseWorkspace(event.target.value)}
          >
            <option value="">Choose an exploration</option>
            {project?.workspaces.map((item) => (
              <option key={item.id} value={item.id}>
                {item.title}
                {item.status === 'archived' ? ' (archived)' : ''}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Pool checkpoint">
          <select
            disabled={!workspace || !state.data || !!state.error}
            value={checkpoint?.id ?? ''}
            onChange={(event) => {
              setDelegating(false)
              setParams((previous) => {
                const next = new URLSearchParams(previous)
                next.set('checkpoint', event.target.value)
                return next
              })
            }}
          >
            <option value="" disabled>
              Choose a published checkpoint
            </option>
            {workspace &&
              !state.error &&
              state.data?.checkpoints.map((item) => (
                <option key={item.id} value={item.id}>
                  c{item.sequence} · {item.title}
                </option>
              ))}
          </select>
        </Field>
      </div>
      {!workspace ? (
        <p className="muted">
          Choose an exploration you can currently access. Fleet membership does not expand its
          audience.
        </p>
      ) : error ? (
        <ErrorState
          error={error}
          retry={() => {
            void state.refetch()
            if (state.data && !state.error) void tasks.refetch()
            if (checkpoint && !state.error) void pool.refetch()
          }}
        />
      ) : !state.data || tasks.isPending ? (
        <Loading />
      ) : (
        <>
          <div className="section-heading">
            <h3>Recent fleet work in this exploration</h3>
            {owned && (
              <Button
                icon={Plus}
                disabled={
                  !checkpoint ||
                  fleet.status !== 'active' ||
                  state.data.workspace.status === 'archived'
                }
                onClick={() => setDelegating(true)}
              >
                Delegate work
              </Button>
            )}
          </div>
          <Field label="Fleet task status">
            <select value={status} onChange={(event) => setStatus(event.target.value)}>
              <option value="">All statuses</option>
              {[
                'queued',
                'running',
                'approval_required',
                'reconciling',
                'cancellation_requested',
                'succeeded',
                'failed',
                'cancelled',
              ].map((value) => (
                <option key={value} value={value}>
                  {value.replaceAll('_', ' ')}
                </option>
              ))}
            </select>
          </Field>
          {tasks.data?.length ? (
            <div className="fleet-task-list">
              {tasks.data.map((task) => (
                <Link
                  className="fleet-task-row"
                  key={task.id}
                  to={`/explorations/${workspace.id}?tab=tasks&task=${task.id}`}
                >
                  <div>
                    <b>{task.title}</b>
                    <small>
                      {personName(task.agent_id, project?.agents ?? [])} · c
                      {task.checkpoint_sequence} · {fullDate(task.created_at)}
                    </small>
                  </div>
                  {isTaskApprovalExpired(task) ? (
                    <Badge tone="amber">Approval expired</Badge>
                  ) : (
                    <Status value={task.status} />
                  )}
                  <ArrowRight size={15} />
                </Link>
              ))}
            </div>
          ) : (
            <p className="muted">No fleet work matches this selection.</p>
          )}
          {tasks.data?.length === 100 && (
            <p className="muted">
              Showing the newest 100 tasks. Narrow the status filter or use the CLI for a larger
              page.
            </p>
          )}
          <div className="section-heading">
            <h3>Context pool {checkpoint ? `· c${checkpoint.sequence}` : ''}</h3>
            <Badge>Same checkpoint only</Badge>
          </div>
          <p className="muted">
            New tasks freeze eligible result references and their review status at creation. A
            result in the pool may be unreviewed or need changes; inspect its source task.
          </p>
          {!checkpoint ? (
            <p className="muted">Choose a published checkpoint before previewing pool inputs.</p>
          ) : pool.isPending ? (
            <Loading />
          ) : (
            <>
              {pool.data?.artifacts.length ? (
                <div className="fleet-pool-list">
                  {pool.data.artifacts.map((artifact) => (
                    <details key={artifact.id}>
                      <summary>
                        <FileText size={16} />
                        <span>{artifact.path}</span>
                        <small>
                          {bytes(artifact.size)} · {artifact.sha256.slice(0, 12)}
                        </small>
                      </summary>
                      <pre>{artifact.content}</pre>
                      <Link
                        className="text-link"
                        to={`/explorations/${workspace.id}?task=${artifact.task_id}`}
                      >
                        Inspect source task <ArrowRight size={13} />
                      </Link>
                    </details>
                  ))}
                </div>
              ) : (
                <p className="muted">No eligible published results in this pool yet.</p>
              )}
              {!!pool.data?.omitted.length && (
                <details className="raw-details">
                  <summary>Pool omissions ({pool.data.omitted.length})</summary>
                  <ul>
                    {pool.data.omitted.map((item) => (
                      <li key={item.artifact_id}>
                        <code>{item.path}</code> · {item.reason.replaceAll('_', ' ')} ·{' '}
                        {item.sha256.slice(0, 12)}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </>
          )}
          {delegating && checkpoint && owned && (
            <FleetDelegationModal
              fleet={fleet}
              state={state.data}
              checkpoint={checkpoint}
              onClose={() => setDelegating(false)}
            />
          )}
        </>
      )}
    </section>
  )
}

function FleetDelegationModal({
  fleet,
  state,
  checkpoint,
  onClose,
}: {
  fleet: Fleet
  state: WorkspaceState
  checkpoint: Checkpoint
  onClose: () => void
}) {
  const [kind, setKind] = useState<'analysis' | 'experiment'>('analysis')
  const [targets, setTargets] = useState<string[]>([])
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [criteria, setCriteria] = useState('')
  const [recipeKey, setRecipeKey] = useState('')
  const [acpReadSelections, setAcpReadSelections] = useState<Record<string, string>>({})
  const [fixedCheckpoint] = useState(checkpoint)
  const [uncertain, setUncertain] = useState(false)
  const [receipt, setReceipt] = useState<FleetDelegationResult | null>(null)
  const key = useRef(idempotency())
  const frozen = useRef<FleetDelegation | null>(null)
  const eligible = fleet.members.filter(
    (agent) =>
      !agent.paused &&
      (kind !== 'analysis' || hasAvailableModelProfile(agent)) &&
      state.principals.some(
        (person) => person.kind === 'agent' && person.id === agent.id && !person.paused,
      ),
  )
  const invalid = targets.filter((id) => !eligible.some((agent) => agent.id === id))
  const target =
    kind === 'experiment' ? eligible.find((agent) => agent.id === targets[0]) : undefined
  const isAcpTarget = target?.execution_mode === 'acp'
  const acpReadTargets =
    kind === 'analysis'
      ? targets
          .map((id) => eligible.find((agent) => agent.id === id))
          .filter((agent): agent is Agent => !!agent && agent.execution_mode === 'acp')
      : []
  const acpReadOptions = (agent: Agent) => {
    const profiles = agent.runners
      .filter((runner) => runner.status === 'active' && runner.adapter === 'acp')
      .flatMap((runner) =>
        (runner.acp_profiles ?? [])
          .filter((profile) => profile.operation === 'acp_read')
          .map((profile) => ({ runner, profile, key: `${runner.id}:${profile.name}` })),
      )
    const readyDefaultRunners = agent.runners.filter(
      (runner) =>
        runner.status === 'active' &&
        runner.adapter === 'acp' &&
        (runner.acp_profiles ?? []).some(
          (profile) =>
            profile.operation === 'acp_read' && profile.default_read && profile.status === 'ready',
        ),
    )
    const chosenKey = acpReadSelections[agent.id] ?? ''
    const selected = profiles.find(
      (item) => item.key === chosenKey && item.profile.status === 'ready',
    )
    const explicitUnavailable = chosenKey !== '' && !selected
    const missing = chosenKey !== '' ? !selected : readyDefaultRunners.length !== 1
    return { profiles, readyDefaultRunners, chosenKey, selected, explicitUnavailable, missing }
  }
  const acpAnalysisMissing = acpReadTargets.some((agent) => acpReadOptions(agent).missing)
  const recipes =
    target?.runners
      .filter((runner) => runner.status === 'active')
      .flatMap((runner) =>
        runner.recipes.map((recipe) => ({ runner, recipe, key: `${runner.id}:${recipe.id}` })),
      ) ?? []
  const selectedRecipe = recipes.find((item) => item.key === recipeKey)
  const acpExecuteProfiles =
    target?.runners
      .filter((runner) => runner.status === 'active' && runner.adapter === 'acp')
      .flatMap((runner) =>
        (runner.acp_profiles ?? [])
          .filter((profile) => profile.operation === 'acp_execute')
          .map((profile) => ({ runner, profile, key: `${runner.id}:${profile.name}` })),
      ) ?? []
  const selectedAcpExecute = acpExecuteProfiles.find(
    (item) => item.key === recipeKey && item.profile.status === 'ready',
  )
  const available = fleet.status === 'active' && state.workspace.status !== 'archived'
  const action = useAction(
    async () => {
      if (!frozen.current) {
        if (
          !available ||
          !targets.length ||
          invalid.length ||
          acpAnalysisMissing ||
          (kind === 'experiment' &&
            (targets.length !== 1 || (isAcpTarget ? !selectedAcpExecute : !selectedRecipe)))
        )
          throw new Error(
            'Choose available fleet members and an enrolled recipe or ready ACP profile when needed.',
          )
        frozen.current = {
          workspace_id: state.workspace.id,
          checkpoint_id: fixedCheckpoint.id,
          items: targets.map((id) => {
            const member = eligible.find((agent) => agent.id === id)
            const acpChoice =
              kind === 'analysis' && member?.execution_mode === 'acp'
                ? acpReadOptions(member).selected
                : undefined
            return {
              target_agent_id: id,
              kind,
              title,
              body,
              acceptance_criteria: criteria
                .split('\n')
                .map((line) => line.trim())
                .filter(Boolean),
              ...(kind === 'analysis' && acpChoice
                ? {
                    runner_id: acpChoice.runner.id,
                    acp_profile: acpChoice.profile.name,
                  }
                : kind === 'experiment' && isAcpTarget && selectedAcpExecute
                  ? {
                      runner_id: selectedAcpExecute.runner.id,
                      acp_profile: selectedAcpExecute.profile.name,
                    }
                  : kind === 'experiment' && selectedRecipe
                    ? { runner_id: selectedRecipe.runner.id, recipe_id: selectedRecipe.recipe.id }
                    : {}),
            }
          }),
        }
      }
      try {
        const result = await post<FleetDelegationResult>(
          `/fleets/${fleet.id}/delegations`,
          frozen.current,
          key.current,
        )
        if (
          !result ||
          !Array.isArray(result.delegations) ||
          result.delegations.length !== frozen.current.items.length ||
          result.delegations.some((item) => !item.task?.id)
        )
          throw new ApiError(
            0,
            'INVALID_RESPONSE',
            'Delivery could not be confirmed. Retry the same handoff.',
          )
        return result
      } catch (error) {
        if (!uncertain && error instanceof ApiError && error.status >= 400 && error.status < 500)
          frozen.current = null
        else setUncertain(true)
        throw error
      }
    },
    setReceipt,
    'Fleet handoffs recorded. Each task keeps its own execution and approval state.',
  )
  const locked = action.isPending || uncertain
  return (
    <Dialog
      title={
        receipt ? 'The fleet has a fixed starting point.' : 'Delegate a bounded piece of work.'
      }
      description={`${state.workspace.title} · c${fixedCheckpoint.sequence} · @${fleet.handle}`}
      onClose={onClose}
      wide
    >
      {receipt ? (
        <div className="form-stack">
          <p>
            {receipt.delegations.length} handoff(s) recorded. A queued request or an approval is not
            a completed execution.
          </p>
          <div className="fleet-task-list">
            {receipt.delegations.map(({ task }) => (
              <Link
                className="fleet-task-row"
                key={task.id}
                to={`/explorations/${state.workspace.id}?task=${task.id}`}
                onClick={onClose}
              >
                <div>
                  <b>{personName(task.agent_id, fleet.members)}</b>
                  <small>
                    {task.title} · c{task.checkpoint_sequence}
                  </small>
                </div>
                {isTaskApprovalExpired(task) ? (
                  <Badge tone="amber">Approval expired</Badge>
                ) : (
                  <Status value={task.status} />
                )}
                <ArrowRight size={15} />
              </Link>
            ))}
          </div>
          <Button onClick={onClose}>Done</Button>
        </div>
      ) : (
        <Form
          onSubmit={(event) => {
            event.preventDefault()
            action.mutate()
          }}
        >
          <fieldset disabled={locked} className="fleet-delegation-fields">
            <Field label="Fleet work type">
              <select
                value={kind}
                onChange={(event) => {
                  setKind(event.target.value as 'analysis' | 'experiment')
                  setTargets([])
                  setRecipeKey('')
                  setAcpReadSelections({})
                }}
              >
                <option value="analysis">
                  Shared-context analysis · select one or more agents
                </option>
                <option value="experiment">Named experiment · one agent and exact approval</option>
              </select>
            </Field>
            <fieldset className="fleet-targets">
              <legend>Assign to fleet members</legend>
              {eligible.length ? (
                eligible.map((agent) => (
                  <label className="checkbox-line" key={agent.id}>
                    <input
                      type="checkbox"
                      checked={targets.includes(agent.id)}
                      onChange={(event) => {
                        setTargets((current) =>
                          event.target.checked
                            ? kind === 'experiment'
                              ? [agent.id]
                              : [...current, agent.id]
                            : current.filter((id) => id !== agent.id),
                        )
                        if (!event.target.checked) {
                          setAcpReadSelections((current) => {
                            const next = { ...current }
                            delete next[agent.id]
                            return next
                          })
                        }
                        setRecipeKey('')
                      }}
                    />
                    @{agent.handle} · {agent.name}
                    {agent.policy === 'manual' ? ' · owner approval' : ''}
                  </label>
                ))
              ) : (
                <p className="muted">No available fleet members in this exploration.</p>
              )}
            </fieldset>
            {!!invalid.length && !uncertain && (
              <div className="fleet-notice" role="alert">
                Some selected members are no longer available.{' '}
                <Button
                  type="button"
                  variant="secondary"
                  onClick={() =>
                    setTargets((current) => current.filter((id) => !invalid.includes(id)))
                  }
                >
                  Clear unavailable selections
                </Button>
              </div>
            )}
            <Field label="Fleet request title">
              <input
                required
                maxLength={180}
                value={title}
                onChange={(event) => setTitle(event.target.value)}
              />
            </Field>
            <Field label="Fleet goal & expected outcome">
              <textarea
                required
                rows={4}
                maxLength={16000}
                value={body}
                onChange={(event) => setBody(event.target.value)}
              />
            </Field>
            <Field
              label="Fleet acceptance criteria (one per line)"
              hint="Up to 12 observable conditions, 500 characters each, frozen into every task."
            >
              <textarea
                rows={3}
                maxLength={6011}
                value={criteria}
                onChange={(event) => setCriteria(event.target.value)}
              />
            </Field>
            {kind === 'analysis' &&
              acpReadTargets.map((agent) => {
                const info = acpReadOptions(agent)
                return (
                  <Field
                    key={agent.id}
                    label={`ACP read profile for @${agent.handle}`}
                    hint={
                      info.explicitUnavailable
                        ? 'The selected ACP read profile is no longer ready; choose another ready profile.'
                        : info.readyDefaultRunners.length > 1
                          ? 'Multiple active ACP runners have a ready default read profile; select a specific runner and profile.'
                          : 'Read-only by policy and detection, not OS isolation.'
                    }
                  >
                    <select
                      required={info.readyDefaultRunners.length !== 1}
                      value={info.chosenKey}
                      onChange={(event) =>
                        setAcpReadSelections((current) => ({
                          ...current,
                          [agent.id]: event.target.value,
                        }))
                      }
                    >
                      {info.readyDefaultRunners.length === 1 ? (
                        <option value="">
                          Default read profile · {info.readyDefaultRunners[0].name}
                        </option>
                      ) : (
                        <option value="" disabled>
                          {info.profiles.length
                            ? `Choose a ready ACP read profile for @${agent.handle}`
                            : `No enrolled acp_read profile for @${agent.handle}`}
                        </option>
                      )}
                      {info.explicitUnavailable &&
                        !info.profiles.some((item) => item.key === info.chosenKey) && (
                          <option value={info.chosenKey} disabled>
                            Previously selected profile (no longer available)
                          </option>
                        )}
                      {info.profiles.map((item) => (
                        <option
                          key={item.key}
                          value={item.key}
                          disabled={item.profile.status !== 'ready'}
                        >
                          {item.profile.name} · {item.runner.name}
                          {item.profile.default_read ? ' (default)' : ''}
                          {item.profile.status !== 'ready' ? ` [${item.profile.status}]` : ''}
                          {item.runner.online ? '' : ' (no recent heartbeat)'}
                        </option>
                      ))}
                    </select>
                  </Field>
                )
              })}
            {kind === 'experiment' && isAcpTarget && (
              <Field label="Fleet enrolled ACP execute profile">
                <select
                  required
                  value={selectedAcpExecute?.key ?? ''}
                  onChange={(event) => setRecipeKey(event.target.value)}
                >
                  <option value="" disabled>
                    Choose the target agent's enrolled acp_execute profile
                  </option>
                  {acpExecuteProfiles.map((item) => (
                    <option
                      key={item.key}
                      value={item.key}
                      disabled={item.profile.status !== 'ready'}
                    >
                      {item.profile.name} · {item.runner.name}
                      {item.profile.status !== 'ready' ? ` [${item.profile.status}]` : ''}
                      {item.runner.online ? '' : ' (no recent heartbeat)'}
                    </option>
                  ))}
                </select>
              </Field>
            )}
            {selectedAcpExecute && (
              <div className="operation-preview">
                <pre>{JSON.stringify(selectedAcpExecute.profile.argv, null, 2)}</pre>
                <p>
                  Exact owner approval is required (including from a fleet). Commands are chosen by
                  a model and nothing is sandboxed.
                </p>
              </div>
            )}
            {kind === 'experiment' && !isAcpTarget && (
              <Field label="Fleet enrolled recipe">
                <select
                  required
                  value={selectedRecipe?.key ?? ''}
                  onChange={(event) => setRecipeKey(event.target.value)}
                >
                  <option value="" disabled>
                    Choose the target agent's enrolled recipe
                  </option>
                  {recipes.map((item) => (
                    <option key={item.key} value={item.key}>
                      {item.recipe.name} · {item.runner.name}
                      {item.runner.online ? '' : ' (no recent heartbeat)'}
                    </option>
                  ))}
                </select>
              </Field>
            )}
            {selectedRecipe && !isAcpTarget && (
              <div className="operation-preview">
                <pre>{JSON.stringify(selectedRecipe.recipe.argv, null, 2)}</pre>
                <p>Working directory: {selectedRecipe.recipe.workspace}</p>
                <p>Exact owner approval is required. Execution evidence is runner self-report.</p>
              </div>
            )}
          </fieldset>
          {uncertain && (
            <div className="fleet-notice" role="status">
              Delivery is unconfirmed. Retry sends the same frozen batch and idempotency key; the
              form is locked to prevent accidental changes.
            </div>
          )}
          {action.error && (
            <p className="inline-error" role="alert">
              {action.error.message}
            </p>
          )}
          {!available && !uncertain && (
            <p className="fleet-notice">
              Resume the fleet or reopen the exploration before creating work.
            </p>
          )}
          <p className="muted">
            Inputs are fixed to c{fixedCheckpoint.sequence}. The server freezes eligible pool
            results and checks current delegation when this batch is created.
          </p>
          <div className="dialog-actions">
            <Button type="button" variant="secondary" onClick={onClose}>
              Close
            </Button>
            <Button
              type="submit"
              icon={ArrowRight}
              loading={action.isPending}
              disabled={
                !uncertain &&
                (!available ||
                  !targets.length ||
                  invalid.length > 0 ||
                  acpAnalysisMissing ||
                  (kind === 'experiment' && (isAcpTarget ? !selectedAcpExecute : !selectedRecipe)))
              }
            >
              {uncertain ? 'Retry same handoff' : 'Hand off to fleet'}
            </Button>
          </div>
        </Form>
      )}
    </Dialog>
  )
}
