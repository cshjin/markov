import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowLeft,
  ArrowRight,
  Clock,
  Edit3,
  History,
  Pause,
  Play,
  Plus,
  ShieldCheck,
  XCircle,
} from 'lucide-react'
import { api, fullDate, patch, personName, post, timeAgo } from './api'
import {
  Badge,
  Button,
  Dialog,
  Empty,
  ErrorState,
  Field,
  Form,
  Loading,
  Status,
} from './components'
import { useApp } from './context'
import { autoAcceptsFor, hasAvailableModelProfile } from './agents'
import { useToast } from './hooks'
import type {
  ProjectState,
  Skill,
  StandingRequest,
  StandingTemplate,
  StandingTriggerKind,
  WorkspaceState,
} from './types'

const TERMINAL_STATUSES = ['succeeded', 'failed', 'cancelled']

const ONE_SHOT: StandingTriggerKind[] = ['task_ended', 'fleet_barrier', 'request_answered']

const TRIGGER_LABELS: Record<StandingTriggerKind, string> = {
  checkpoint_published: 'Next checkpoint published',
  task_ended: 'A named task ends',
  fleet_barrier: 'A fleet task and all its children end',
  request_answered: 'A named human request is answered',
}

export function WaitingForBanner({
  rules,
  onManage,
}: {
  rules: StandingRequest[]
  onManage: (ruleId?: string) => void
}) {
  if (!rules.length) return null
  return (
    <section className="standing-banner" aria-label="Waiting for">
      <div className="standing-banner-head">
        <Clock size={16} aria-hidden="true" />
        <strong>
          Waiting for ({rules.length} active standing request{rules.length === 1 ? '' : 's'})
        </strong>
        <button type="button" className="standing-banner-action" onClick={() => onManage()}>
          Manage standing requests
          <ArrowRight size={13} aria-hidden="true" />
        </button>
      </div>
      <ul className="standing-banner-list">
        {rules.slice(0, 3).map((rule) => (
          <li key={rule.id}>
            <button
              type="button"
              className="standing-banner-item"
              onClick={() => onManage(rule.id)}
            >
              <span>{rule.summary}</span>
              <small>
                {rule.firings_used}/{rule.max_firings} firing{rule.max_firings === 1 ? '' : 's'}
              </small>
            </button>
          </li>
        ))}
        {rules.length > 3 && (
          <li className="standing-banner-more">
            +{rules.length - 3} more active rule{rules.length - 3 === 1 ? '' : 's'}
          </li>
        )}
      </ul>
    </section>
  )
}

export function StandingRequestsDialog({
  state,
  initialRuleId,
  onClose,
  onOpenTask,
}: {
  state: WorkspaceState
  initialRuleId?: string
  onClose: () => void
  onOpenTask: (taskId: string) => void
}) {
  const { me, project: projectCtx } = useApp()
  const toast = useToast()
  const queryClient = useQueryClient()
  const [view, setView] = useState<'list' | 'create' | 'edit' | 'detail'>(
    initialRuleId ? 'detail' : 'list',
  )
  const [selectedId, setSelectedId] = useState<string | undefined>(initialRuleId)
  const [editing, setEditing] = useState<StandingRequest | undefined>()

  const workspaceId = state.workspace.id
  const cached = queryClient.getQueriesData<ProjectState>({ queryKey: ['project'] })
  const project =
    cached
      .map(([, data]) => data)
      .find((data) => data?.project.id === state.workspace.project_id) ?? projectCtx

  const ownAgents = (project?.agents ?? []).filter(
    (agent) => agent.owner_id === me.user.id && state.principals.some((p) => p.id === agent.id),
  )

  const listQuery = useQuery({
    queryKey: ['standing-requests', workspaceId],
    queryFn: () => api<StandingRequest[]>(`/workspaces/${workspaceId}/standing-requests`),
  })

  const detailQuery = useQuery({
    queryKey: ['standing-request', selectedId],
    queryFn: () => api<StandingRequest>(`/standing-requests/${selectedId}`),
    enabled: view === 'detail' && !!selectedId,
  })

  const refreshAll = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['standing-requests', workspaceId] }),
      queryClient.invalidateQueries({ queryKey: ['standing-request'] }),
      queryClient.invalidateQueries({ queryKey: ['workspace', workspaceId] }),
      queryClient.invalidateQueries({ queryKey: ['brief', workspaceId] }),
    ])
  }

  const pauseMutation = useMutation({
    mutationFn: (ruleId: string) => post<StandingRequest>(`/standing-requests/${ruleId}/pause`, {}),
    onSuccess: async () => {
      await refreshAll()
      toast('Standing request paused.')
    },
    onError: (err) =>
      toast(err instanceof Error ? err.message : 'Unable to pause standing request.', true),
  })

  const resumeMutation = useMutation({
    mutationFn: (ruleId: string) =>
      post<StandingRequest>(`/standing-requests/${ruleId}/resume`, {}),
    onSuccess: async () => {
      await refreshAll()
      toast('Standing request resumed from the latest event.')
    },
    onError: (err) =>
      toast(err instanceof Error ? err.message : 'Unable to resume standing request.', true),
  })

  const cancelMutation = useMutation({
    mutationFn: (ruleId: string) =>
      post<StandingRequest>(`/standing-requests/${ruleId}/cancel`, {}),
    onSuccess: async () => {
      await refreshAll()
      toast('Standing request cancelled.')
    },
    onError: (err) =>
      toast(err instanceof Error ? err.message : 'Unable to cancel standing request.', true),
  })

  const busy = pauseMutation.isPending || resumeMutation.isPending || cancelMutation.isPending

  const rules = listQuery.data ?? state.standing_requests ?? []

  return (
    <Dialog
      title={
        view === 'create'
          ? 'New standing request'
          : view === 'edit'
            ? 'Edit standing request'
            : view === 'detail'
              ? 'Standing request detail'
              : 'Standing requests'
      }
      description={
        view === 'create'
          ? 'A bounded rule in this exploration that files an ordinary request in your name.'
          : view === 'edit'
            ? 'Saving adds a new immutable version. Earlier firings stay unchanged; trigger and expiry stay fixed.'
            : view === 'detail'
              ? 'Immutable versions and recorded firings for this rule.'
              : 'Rules scoped to this exploration that file ordinary requests when a Markov event occurs.'
      }
      onClose={onClose}
      wide
    >
      {view === 'list' && (
        <div className="standing-panel">
          <div className="standing-toolbar">
            <p className="muted text-small">
              Every named agent must be your own. Approvals, queue limits, and manifest freezing
              still apply.
            </p>
            <Button
              icon={Plus}
              disabled={state.workspace.status === 'archived' || !ownAgents.length}
              onClick={() => {
                setEditing(undefined)
                setView('create')
              }}
            >
              New standing request
            </Button>
          </div>
          {!ownAgents.length && (
            <div className="info-callout">
              <ShieldCheck size={17} aria-hidden="true" />
              <p>
                Create an agent of your own in this project first. Standing requests can only name
                your own agents.
              </p>
            </div>
          )}
          {listQuery.isPending ? (
            <Loading text="Loading standing requests…" />
          ) : listQuery.error ? (
            <ErrorState error={listQuery.error} retry={() => void listQuery.refetch()} />
          ) : rules.length ? (
            <ul className="standing-list">
              {rules.map((rule) => (
                <li key={rule.id} className="standing-card">
                  <div className="standing-card-top">
                    <Status value={rule.status} />
                    <Badge>{TRIGGER_LABELS[rule.trigger_kind]}</Badge>
                    <span className="mono">{rule.id.slice(0, 8)}</span>
                  </div>
                  <h3>{rule.summary}</h3>
                  <div className="standing-meta">
                    <span>By {personName(rule.creator_id, state.principals)}</span>
                    <span>
                      {rule.firings_used}/{rule.max_firings} firings
                    </span>
                    <span>
                      {rule.expired
                        ? `Expired ${fullDate(rule.expires_at)}`
                        : `Expires ${fullDate(rule.expires_at)}`}
                    </span>
                    {rule.current_version && <span>v{rule.current_version.sequence}</span>}
                  </div>
                  {rule.status === 'paused' && rule.paused_reason && (
                    <p className="standing-reason">Paused reason: {rule.paused_reason}</p>
                  )}
                  <div className="standing-actions">
                    <Button
                      variant="secondary"
                      icon={History}
                      onClick={() => {
                        setSelectedId(rule.id)
                        setView('detail')
                      }}
                    >
                      Inspect
                    </Button>
                    {rule.can_edit && (
                      <Button
                        variant="secondary"
                        icon={Edit3}
                        onClick={() => {
                          setEditing(rule)
                          setView('edit')
                        }}
                      >
                        Edit
                      </Button>
                    )}
                    {rule.can_pause && (
                      <Button
                        variant="secondary"
                        icon={Pause}
                        loading={busy}
                        onClick={() => pauseMutation.mutate(rule.id)}
                      >
                        Pause
                      </Button>
                    )}
                    {rule.can_resume && (
                      <Button
                        variant="secondary"
                        icon={Play}
                        loading={busy}
                        onClick={() => resumeMutation.mutate(rule.id)}
                      >
                        Resume
                      </Button>
                    )}
                    {rule.can_cancel && (
                      <Button
                        variant="danger"
                        icon={XCircle}
                        loading={busy}
                        onClick={() => cancelMutation.mutate(rule.id)}
                      >
                        Cancel rule
                      </Button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <Empty icon={Clock} title="No standing requests in this exploration.">
              Create one to file a bounded follow-up request when a checkpoint is published, a task
              or fleet barrier ends, or a human request is answered.
            </Empty>
          )}
        </div>
      )}

      {(view === 'create' || view === 'edit') && (
        <StandingRequestForm
          state={state}
          ownAgents={ownAgents}
          editing={view === 'edit' ? editing : undefined}
          onBack={() => setView('list')}
          onSaved={async (saved) => {
            await refreshAll()
            setSelectedId(saved.id)
            setView('detail')
          }}
        />
      )}

      {view === 'detail' && selectedId && (
        <div className="standing-detail">
          <button type="button" className="back-link" onClick={() => setView('list')}>
            <ArrowLeft size={14} aria-hidden="true" />
            All standing requests
          </button>
          {detailQuery.isPending ? (
            <Loading text="Loading rule details…" />
          ) : detailQuery.error || !detailQuery.data ? (
            <ErrorState error={detailQuery.error} retry={() => void detailQuery.refetch()} />
          ) : (
            <StandingRuleDetail
              rule={detailQuery.data}
              state={state}
              busy={busy}
              onEdit={() => {
                setEditing(detailQuery.data)
                setView('edit')
              }}
              onPause={() => pauseMutation.mutate(detailQuery.data.id)}
              onResume={() => resumeMutation.mutate(detailQuery.data.id)}
              onCancel={() => cancelMutation.mutate(detailQuery.data.id)}
              onOpenTask={(taskId) => {
                onClose()
                onOpenTask(taskId)
              }}
            />
          )}
        </div>
      )}
    </Dialog>
  )
}

function StandingRuleDetail({
  rule,
  state,
  busy,
  onEdit,
  onPause,
  onResume,
  onCancel,
  onOpenTask,
}: {
  rule: StandingRequest
  state: WorkspaceState
  busy: boolean
  onEdit: () => void
  onPause: () => void
  onResume: () => void
  onCancel: () => void
  onOpenTask: (taskId: string) => void
}) {
  const versionMap = new Map((rule.versions ?? []).map((v) => [v.id, v]))
  return (
    <div className="standing-detail-body">
      <div className="standing-card-top">
        <Status value={rule.status} />
        <Badge>{TRIGGER_LABELS[rule.trigger_kind]}</Badge>
        <span className="mono">{rule.id.slice(0, 8)}</span>
      </div>
      <h3>{rule.summary}</h3>
      <dl className="definition-list">
        <dt>Creator</dt>
        <dd>{personName(rule.creator_id, state.principals)}</dd>
        <dt>Firings</dt>
        <dd>
          {rule.firings_used} of {rule.max_firings} used
        </dd>
        <dt>Consecutive refusals</dt>
        <dd>{rule.consecutive_failures}</dd>
        <dt>Event cursor</dt>
        <dd>seq {rule.cursor_seq}</dd>
        <dt>Expires</dt>
        <dd>{fullDate(rule.expires_at)}</dd>
      </dl>
      {rule.status === 'paused' && rule.paused_reason && (
        <div className="warning-callout">
          <strong>Paused:</strong> {rule.paused_reason}
        </div>
      )}
      <div className="standing-actions">
        {rule.can_edit && (
          <Button variant="secondary" icon={Edit3} onClick={onEdit}>
            Edit template
          </Button>
        )}
        {rule.can_pause && (
          <Button variant="secondary" icon={Pause} loading={busy} onClick={onPause}>
            Pause
          </Button>
        )}
        {rule.can_resume && (
          <Button variant="secondary" icon={Play} loading={busy} onClick={onResume}>
            Resume
          </Button>
        )}
        {rule.can_cancel && (
          <Button variant="danger" icon={XCircle} loading={busy} onClick={onCancel}>
            Cancel rule
          </Button>
        )}
      </div>

      <section className="standing-history" aria-label="Firing history">
        <h4>Firing history ({rule.firings?.length ?? 0})</h4>
        {rule.firings?.length ? (
          <ul className="standing-history-list">
            {rule.firings.map((firing) => {
              const ver = versionMap.get(firing.version_id)
              return (
                <li key={firing.id} className="standing-history-item">
                  <div>
                    <Badge
                      tone={
                        firing.outcome === 'fired'
                          ? 'sage'
                          : firing.outcome === 'refused'
                            ? 'red'
                            : 'amber'
                      }
                    >
                      {firing.outcome}
                    </Badge>{' '}
                    {ver && <span className="mono">v{ver.sequence}</span>}{' '}
                    <small className="muted">{timeAgo(firing.created_at)}</small>
                  </div>
                  {firing.reason && <p className="text-small">{firing.reason}</p>}
                  {firing.task_id && (
                    <button
                      type="button"
                      className="text-link"
                      onClick={() => onOpenTask(firing.task_id!)}
                    >
                      Open filed task
                      <ArrowRight size={13} aria-hidden="true" />
                    </button>
                  )}
                </li>
              )
            })}
          </ul>
        ) : (
          <p className="muted text-small">This rule has not fired yet.</p>
        )}
      </section>

      <section className="standing-history" aria-label="Immutable versions">
        <h4>Immutable versions ({rule.versions?.length ?? 0})</h4>
        {rule.versions?.length ? (
          <ul className="standing-history-list">
            {rule.versions.map((ver) => (
              <li key={ver.id} className="standing-history-item">
                <div>
                  <strong>
                    v{ver.sequence} · {ver.template.title}
                  </strong>{' '}
                  {ver.id === rule.current_version_id && <Badge tone="blue">current</Badge>}
                </div>
                <p className="text-small muted">
                  Target: {personName(ver.template.target_id, state.principals)} ·{' '}
                  {ver.template.kind} · sha256 <code>{ver.sha256.slice(0, 12)}</code> ·{' '}
                  {fullDate(ver.created_at)}
                </p>
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted text-small">No versions recorded.</p>
        )}
      </section>
    </div>
  )
}

function StandingRequestForm({
  state,
  ownAgents,
  editing,
  onBack,
  onSaved,
}: {
  state: WorkspaceState
  ownAgents: ProjectState['agents']
  editing?: StandingRequest
  onBack: () => void
  onSaved: (rule: StandingRequest) => Promise<void>
}) {
  const { me } = useApp()
  const toast = useToast()
  const initialTemplate = editing?.current_version?.template
  const [triggerKind, setTriggerKind] = useState<StandingTriggerKind>(
    editing?.trigger_kind ?? 'checkpoint_published',
  )
  const [taskId, setTaskId] = useState(editing?.trigger_config?.task_id ?? '')
  const [taskMode, setTaskMode] = useState<'succeeded' | 'ended'>(
    (editing?.trigger_config?.mode as 'succeeded' | 'ended') ?? 'succeeded',
  )
  const [requestId, setRequestId] = useState(editing?.trigger_config?.request_id ?? '')
  const [targetId, setTargetId] = useState(initialTemplate?.target_id ?? ownAgents[0]?.id ?? '')
  const [kind, setKind] = useState<'analysis' | 'experiment'>(initialTemplate?.kind ?? 'analysis')
  const [recipeKey, setRecipeKey] = useState(
    initialTemplate?.runner_id && initialTemplate?.recipe_id
      ? `${initialTemplate.runner_id}:${initialTemplate.recipe_id}`
      : '',
  )
  const [title, setTitle] = useState(initialTemplate?.title ?? '')
  const [body, setBody] = useState(initialTemplate?.body ?? '')
  const [acceptance, setAcceptance] = useState(
    initialTemplate?.acceptance_criteria?.join('\n') ?? '',
  )
  const [peerId, setPeerId] = useState(initialTemplate?.peer_agent_id ?? '')
  const [gapFinderId, setGapFinderId] = useState(initialTemplate?.gap_finder_agent_id ?? '')
  const [roundtableIds, setRoundtableIds] = useState<string[]>(
    initialTemplate?.roundtable_agent_ids ?? [],
  )
  const [collabMode, setCollabMode] = useState<'solo' | 'peer' | 'roundtable'>(
    initialTemplate?.roundtable_agent_ids?.length
      ? 'roundtable'
      : initialTemplate?.peer_agent_id || initialTemplate?.gap_finder_agent_id
        ? 'peer'
        : 'solo',
  )
  const [skillIds, setSkillIds] = useState<string[]>(initialTemplate?.skill_ids ?? [])
  const [maxFirings, setMaxFirings] = useState(editing?.max_firings ?? 1)
  const [lifetimeDays, setLifetimeDays] = useState(7)

  const skillsQuery = useQuery({
    queryKey: ['skills', state.workspace.project_id],
    queryFn: () => api<Skill[]>(`/projects/${state.workspace.project_id}/skills`),
  })
  const projectSkills = skillsQuery.data ?? []

  const openTasks = state.tasks.filter((task) => !TERMINAL_STATUSES.includes(task.status))
  const openParentIds = new Set(
    openTasks
      .map((task) => task.parent_task_id ?? task.manifest?.parent_task_id)
      .filter((id): id is string => !!id),
  )
  // A fleet barrier is valid while the fleet task OR any direct child is still open.
  const openFleetTasks = state.tasks.filter(
    (task) =>
      !!task.fleet_id && (!TERMINAL_STATUSES.includes(task.status) || openParentIds.has(task.id)),
  )
  const openHumanRequests = state.requests.filter(
    (request) => request.target_kind === 'human' && request.status === 'pending',
  )

  const selectedAgent = ownAgents.find((agent) => agent.id === targetId)
  const recipes =
    selectedAgent?.runners
      .filter((runner) => runner.status === 'active')
      .flatMap((runner) =>
        runner.recipes.map((recipe) => ({
          key: `${runner.id}:${recipe.id}`,
          runner,
          recipe,
        })),
      ) ?? []
  const selectedRecipe = recipes.find((item) => item.key === recipeKey)
  const ownHostedPeers = ownAgents.filter(
    (agent) =>
      agent.id !== targetId &&
      agent.execution_mode === 'hosted' &&
      autoAcceptsFor(agent, me.user.id) &&
      hasAvailableModelProfile(agent) &&
      !agent.paused,
  )
  const seatOption = (agentId: string) => {
    const owned = ownAgents.find((a) => a.id === agentId)
    if (owned) {
      const note = owned.paused
        ? 'paused'
        : !hasAvailableModelProfile(owned)
          ? 'model profile unavailable'
          : owned.execution_mode !== 'hosted' || !autoAcceptsFor(owned, me.user.id)
            ? 'unavailable'
            : null
      return { id: owned.id, handle: owned.handle, name: owned.name, note }
    }
    const principal = state.principals.find((p) => p.id === agentId)
    return {
      id: agentId,
      handle: principal?.handle ?? agentId.slice(0, 8),
      name: principal?.name ?? 'Unavailable agent',
      note: 'unavailable',
    }
  }
  // Keep any currently-selected peer/gap-finder/roundtable seat visible even if it
  // became paused or unavailable, so editing never silently drops seats or downgrades
  // a peer/roundtable rule to solo.
  const seatChoices = (() => {
    const byId = new Map(
      ownHostedPeers.map((a) => [
        a.id,
        { id: a.id, handle: a.handle, name: a.name, note: null as string | null },
      ]),
    )
    for (const selectedId of [peerId, gapFinderId, ...roundtableIds]) {
      if (selectedId && selectedId !== targetId && !byId.has(selectedId)) {
        byId.set(selectedId, seatOption(selectedId))
      }
    }
    return Array.from(byId.values())
  })()
  const isHostedAnalysis = kind === 'analysis' && selectedAgent?.execution_mode === 'hosted'
  const effectivePeer =
    isHostedAnalysis && collabMode === 'peer' && peerId && peerId !== targetId ? peerId : ''
  const effectiveRoundtable =
    isHostedAnalysis && collabMode === 'roundtable'
      ? roundtableIds.filter((id) => id && id !== targetId).slice(0, 3)
      : []
  const effectiveGapFinder =
    isHostedAnalysis &&
    collabMode !== 'solo' &&
    gapFinderId &&
    gapFinderId !== targetId &&
    gapFinderId !== effectivePeer &&
    !effectiveRoundtable.includes(gapFinderId)
      ? gapFinderId
      : ''
  const patternIncomplete =
    isHostedAnalysis &&
    ((collabMode === 'peer' && !effectivePeer && !effectiveGapFinder) ||
      (collabMode === 'roundtable' && !effectiveRoundtable.length))
  const unavailableModelSeat =
    kind === 'analysis'
      ? [targetId, effectivePeer, effectiveGapFinder, ...effectiveRoundtable]
          .filter(Boolean)
          .map((id) => ownAgents.find((a) => a.id === id))
          .find((a) => a && !hasAvailableModelProfile(a))
      : undefined
  const isOneShot = ONE_SHOT.includes(triggerKind)

  const save = useMutation({
    mutationFn: async () => {
      const template: StandingTemplate = {
        title: title.trim(),
        body: body.trim(),
        target_id: targetId,
        kind,
        runner_id: kind === 'experiment' ? (selectedRecipe?.runner.id ?? null) : null,
        recipe_id: kind === 'experiment' ? (selectedRecipe?.recipe.id ?? null) : null,
        acceptance_criteria: acceptance
          .split('\n')
          .map((line) => line.trim())
          .filter(Boolean),
        skill_ids: kind === 'analysis' ? skillIds : [],
        peer_agent_id: effectivePeer || null,
        gap_finder_agent_id: effectiveGapFinder || null,
        roundtable_agent_ids: effectiveRoundtable,
      }
      if (editing) {
        const nextMax = isOneShot ? 1 : maxFirings
        const templateChanged =
          !initialTemplate || JSON.stringify(template) !== JSON.stringify(initialTemplate)
        const patchBody: { template?: StandingTemplate; max_firings?: number } = {
          max_firings: nextMax,
        }
        if (templateChanged) {
          patchBody.template = template
        }
        return patch<StandingRequest>(
          `/standing-requests/${editing.id}`,
          patchBody,
          editing.version,
        )
      }
      const trigger: Record<string, string> = { kind: triggerKind }
      if (triggerKind === 'task_ended') {
        trigger.task_id = taskId
        trigger.mode = taskMode
      } else if (triggerKind === 'fleet_barrier') {
        trigger.task_id = taskId
      } else if (triggerKind === 'request_answered') {
        trigger.request_id = requestId
      }
      return post<StandingRequest>(`/workspaces/${state.workspace.id}/standing-requests`, {
        trigger,
        template,
        max_firings: isOneShot ? 1 : maxFirings,
        lifetime_days: lifetimeDays,
      })
    },
    onSuccess: async (rule) => {
      toast(editing ? 'Saved new standing request version.' : 'Standing request created.')
      await onSaved(rule)
    },
    onError: (err) =>
      toast(err instanceof Error ? err.message : 'Unable to save standing request.', true),
  })

  const triggerReady =
    editing ||
    triggerKind === 'checkpoint_published' ||
    ((triggerKind === 'task_ended' || triggerKind === 'fleet_barrier') && !!taskId) ||
    (triggerKind === 'request_answered' && !!requestId)

  return (
    <Form
      onSubmit={(event) => {
        event.preventDefault()
        save.mutate()
      }}
    >
      <button type="button" className="back-link" onClick={onBack}>
        <ArrowLeft size={14} aria-hidden="true" />
        Back to list
      </button>

      {editing ? (
        <div className="info-callout">
          <Clock size={17} aria-hidden="true" />
          <p>
            <strong>Trigger (fixed):</strong> {TRIGGER_LABELS[editing.trigger_kind]} · Expires{' '}
            {fullDate(editing.expires_at)}
          </p>
        </div>
      ) : (
        <>
          <Field label="When should this fire?">
            <select
              value={triggerKind}
              onChange={(event) => {
                const next = event.target.value as StandingTriggerKind
                setTriggerKind(next)
                setTaskId('')
                setRequestId('')
                if (ONE_SHOT.includes(next)) setMaxFirings(1)
              }}
            >
              <option value="checkpoint_published">Next checkpoint published</option>
              <option value="task_ended">A named task ends (one-shot)</option>
              <option value="fleet_barrier">
                A fleet task and all its children end (one-shot)
              </option>
              <option value="request_answered">A named human request is answered (one-shot)</option>
            </select>
          </Field>

          {triggerKind === 'task_ended' && (
            <div className="form-row">
              <Field label="Named open task">
                <select required value={taskId} onChange={(event) => setTaskId(event.target.value)}>
                  <option value="" disabled>
                    {openTasks.length ? 'Select an open task' : 'No open tasks in this exploration'}
                  </option>
                  {openTasks.map((task) => (
                    <option key={task.id} value={task.id}>
                      {task.title} ({task.status})
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="Trigger condition">
                <select
                  value={taskMode}
                  onChange={(event) => setTaskMode(event.target.value as 'succeeded' | 'ended')}
                >
                  <option value="succeeded">Only if it succeeds</option>
                  <option value="ended">Any terminal outcome</option>
                </select>
              </Field>
            </div>
          )}

          {triggerKind === 'fleet_barrier' && (
            <Field label="Named open fleet task">
              <select required value={taskId} onChange={(event) => setTaskId(event.target.value)}>
                <option value="" disabled>
                  {openFleetTasks.length
                    ? 'Select an open fleet task'
                    : 'No open fleet tasks in this exploration'}
                </option>
                {openFleetTasks.map((task) => (
                  <option key={task.id} value={task.id}>
                    {task.title} ({task.status})
                  </option>
                ))}
              </select>
            </Field>
          )}

          {triggerKind === 'request_answered' && (
            <Field label="Named pending human request">
              <select
                required
                value={requestId}
                onChange={(event) => setRequestId(event.target.value)}
              >
                <option value="" disabled>
                  {openHumanRequests.length
                    ? 'Select a pending human request'
                    : 'No pending human requests'}
                </option>
                {openHumanRequests.map((request) => (
                  <option key={request.id} value={request.id}>
                    {request.title}
                  </option>
                ))}
              </select>
            </Field>
          )}
        </>
      )}

      <div className="form-row">
        <Field
          label="Ask your agent"
          hint="Only agents you own can be named in a standing request."
        >
          <select
            required
            value={targetId}
            onChange={(event) => {
              const nextTarget = event.target.value
              setTargetId(nextTarget)
              setPeerId((cur) => (cur === nextTarget ? '' : cur))
              setGapFinderId((cur) => (cur === nextTarget ? '' : cur))
              setRoundtableIds((cur) => cur.filter((id) => id !== nextTarget))
              const nextAgent = ownAgents.find((a) => a.id === nextTarget)
              if (nextAgent?.execution_mode !== 'hosted') {
                setCollabMode('solo')
                setPeerId('')
                setGapFinderId('')
                setRoundtableIds([])
              }
              setRecipeKey('')
            }}
          >
            <option value="" disabled>
              Select your agent
            </option>
            {ownAgents.map((agent) => (
              <option
                key={agent.id}
                value={agent.id}
                disabled={kind === 'analysis' && !hasAvailableModelProfile(agent)}
              >
                @{agent.handle} · {agent.name}
                {kind === 'analysis' && !hasAvailableModelProfile(agent)
                  ? ' (model profile unavailable)'
                  : ''}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Request kind">
          <select
            value={kind}
            onChange={(event) => {
              const nextKind = event.target.value as 'analysis' | 'experiment'
              setKind(nextKind)
              if (nextKind === 'experiment') {
                setCollabMode('solo')
                setPeerId('')
                setGapFinderId('')
                setRoundtableIds([])
                setSkillIds([])
              }
              setRecipeKey('')
            }}
          >
            <option value="analysis">Shared-context analysis</option>
            <option value="experiment">Named experiment (requires approval)</option>
          </select>
        </Field>
      </div>

      {kind === 'experiment' && (
        <Field label="Enrolled recipe">
          <select required value={recipeKey} onChange={(event) => setRecipeKey(event.target.value)}>
            <option value="" disabled>
              {recipes.length
                ? 'Select an enrolled recipe'
                : 'No active recipe runner on this agent'}
            </option>
            {recipes.map((entry) => (
              <option key={entry.key} value={entry.key}>
                {entry.recipe.name} · {entry.runner.name}
              </option>
            ))}
          </select>
        </Field>
      )}

      <Field label="Request title">
        <input
          required
          maxLength={180}
          placeholder="e.g. Check new checkpoint for untested assumptions"
          value={title}
          onChange={(event) => setTitle(event.target.value)}
        />
      </Field>

      <Field
        label="Request body"
        hint="Up to 15,000 characters; Markov appends a provenance line when the rule fires."
      >
        <textarea
          required
          rows={4}
          maxLength={15000}
          placeholder="What should your agent inspect when this event happens?"
          value={body}
          onChange={(event) => setBody(event.target.value)}
        />
      </Field>

      <Field label="Acceptance criteria (optional, one per line)">
        <textarea
          rows={2}
          maxLength={6000}
          placeholder="Cite changed source paths."
          value={acceptance}
          onChange={(event) => setAcceptance(event.target.value)}
        />
      </Field>

      {kind === 'analysis' && projectSkills.length > 0 && (
        <Field
          label="Project skills for this request (optional)"
          hint="Resolved to their latest immutable version at each firing (up to 10)."
        >
          <div className="roundtable-choices">
            {projectSkills.map((skill) => {
              const checked = skillIds.includes(skill.id)
              return (
                <label key={skill.id} className={checked ? 'checked' : ''}>
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={!checked && skillIds.length >= 10}
                    onChange={() =>
                      setSkillIds((current) =>
                        checked
                          ? current.filter((id) => id !== skill.id)
                          : [...current, skill.id].slice(0, 10),
                      )
                    }
                  />
                  <span>
                    <b>{skill.handle}</b>
                    <small>{skill.title}</small>
                  </span>
                </label>
              )
            })}
          </div>
        </Field>
      )}

      {isHostedAnalysis && seatChoices.length > 0 && (
        <Field
          label="Collaboration pattern (optional, your agents only)"
          hint={
            patternIncomplete
              ? 'Choose at least one seat for this collaboration pattern, or switch to Solo.'
              : 'Choose solo, a challenger, or up to 3 independent roundtable peers; either can add a gap-finder.'
          }
        >
          <div
            className="segmented pattern-picker"
            role="radiogroup"
            aria-label="Standing request collaboration pattern"
          >
            {(
              [
                ['solo', 'Solo'],
                ['peer', 'Peer review'],
                ['roundtable', 'Roundtable'],
              ] as const
            ).map(([value, label]) => (
              <button
                key={value}
                type="button"
                role="radio"
                aria-checked={collabMode === value}
                className={collabMode === value ? 'active' : ''}
                onClick={() => {
                  setCollabMode(value)
                  if (value !== 'peer') setPeerId('')
                  if (value !== 'roundtable') setRoundtableIds([])
                  if (value === 'solo') setGapFinderId('')
                }}
              >
                {label}
              </button>
            ))}
          </div>
          {collabMode === 'peer' && (
            <select
              value={effectivePeer}
              onChange={(event) => {
                setPeerId(event.target.value)
                if (event.target.value === gapFinderId) setGapFinderId('')
              }}
              aria-label="Challenger agent"
            >
              <option value="">Choose a challenger…</option>
              {seatChoices.map((agent) => (
                <option key={agent.id} value={agent.id}>
                  @{agent.handle}
                  {agent.note ? ` (${agent.note})` : ''}
                </option>
              ))}
            </select>
          )}
          {collabMode === 'roundtable' && (
            <div className="roundtable-choices">
              {seatChoices.map((agent) => {
                const checked = effectiveRoundtable.includes(agent.id)
                return (
                  <label key={agent.id} className={checked ? 'checked' : ''}>
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={!checked && (effectiveRoundtable.length >= 3 || !!agent.note)}
                      onChange={() =>
                        setRoundtableIds((current) => {
                          const next = checked
                            ? current.filter((id) => id !== agent.id)
                            : [...current, agent.id].slice(0, 3)
                          if (next.includes(gapFinderId)) setGapFinderId('')
                          return next
                        })
                      }
                    />
                    <span>
                      <b>
                        @{agent.handle}
                        {agent.note ? ` (${agent.note})` : ''}
                      </b>
                      <small>{agent.name}</small>
                    </span>
                  </label>
                )
              })}
              <small className="muted">{effectiveRoundtable.length}/3 roundtable peers</small>
            </div>
          )}
          {collabMode !== 'solo' && (
            <select
              value={effectiveGapFinder}
              onChange={(event) => setGapFinderId(event.target.value)}
              aria-label="Gap-finder agent"
            >
              <option value="">No gap-finder</option>
              {seatChoices
                .filter(
                  (agent) => agent.id !== effectivePeer && !effectiveRoundtable.includes(agent.id),
                )
                .map((agent) => (
                  <option key={agent.id} value={agent.id}>
                    Gap-finder: @{agent.handle}
                    {agent.note ? ` (${agent.note})` : ''}
                  </option>
                ))}
            </select>
          )}
        </Field>
      )}

      <div className="form-row">
        <Field
          label="Maximum firings"
          hint={
            isOneShot
              ? 'One-shot triggers fire once.'
              : `Between ${editing ? Math.max(1, editing.firings_used) : 1} and 10.`
          }
        >
          <input
            type="number"
            min={editing ? Math.max(1, editing.firings_used) : 1}
            max={10}
            disabled={isOneShot}
            value={isOneShot ? 1 : maxFirings}
            onChange={(event) => setMaxFirings(Number(event.target.value) || 1)}
          />
        </Field>
        {!editing && (
          <Field label="Lifetime (days)" hint="Default 7 days; maximum 30 days.">
            <input
              type="number"
              min={1}
              max={30}
              value={lifetimeDays}
              onChange={(event) => setLifetimeDays(Number(event.target.value) || 7)}
            />
          </Field>
        )}
      </div>

      {unavailableModelSeat && (
        <div className="warning-callout" role="alert">
          <p>
            @{unavailableModelSeat.handle} is bound to model profile “
            {unavailableModelSeat.model_profile}”, which is unavailable on this server. Update that
            agent’s profile on People &amp; agents or choose another agent.
          </p>
        </div>
      )}

      <div className="dialog-actions">
        <Button type="button" variant="secondary" onClick={onBack}>
          Cancel
        </Button>
        <Button
          type="submit"
          loading={save.isPending}
          disabled={
            !triggerReady ||
            !targetId ||
            !title.trim() ||
            !body.trim() ||
            patternIncomplete ||
            Boolean(unavailableModelSeat) ||
            (kind === 'experiment' && !selectedRecipe)
          }
        >
          {editing ? 'Save new version' : 'Create standing request'}
        </Button>
      </div>
    </Form>
  )
}
