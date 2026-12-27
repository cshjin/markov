import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import {
  ArrowLeft,
  ArrowRight,
  Bot,
  Check,
  CheckCircle2,
  FileCode2,
  FileText,
  GitCommitHorizontal,
  LockKeyhole,
  Plus,
  RefreshCw,
  ShieldCheck,
  Terminal,
  Upload,
  Users,
  X,
} from 'lucide-react'
import {
  api,
  bytes,
  downloadTextFile,
  formatCommentLines,
  idempotency,
  post,
  splitArtifactLines,
} from './api'
import { Badge, Button, CopyButton, Dialog, Field, Form, Loading, Markdown } from './components'
import { DiffViewer } from './DiffViewer'
import { useAction, useToast } from './hooks'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useApp } from './context'
import { autoAcceptsFor, canAnalyze, hasAvailableModelProfile } from './agents'
import type {
  Artifact,
  ArtifactComment,
  Checkpoint,
  DraftPreview,
  Principal,
  Project,
  ProposedEditDraftPreview,
  RequestInput,
  Snapshot,
  SnapshotFile,
  Task,
  ProjectState,
  WorkRequest,
  Workspace,
  WorkspaceState,
} from './types'

export function NewProjectModal({ onClose }: { onClose: () => void }) {
  const { me, setProjectId } = useApp()
  const navigate = useNavigate()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [repository, setRepository] = useState('')
  const [team, setTeam] = useState(me.teams.find((t) => t.owner_id === me.user.id)?.id ?? '')
  const action = useAction(
    () => post<Project>('/projects', { tenant_id: team, name, description, repository }),
    (result) => {
      setProjectId(result.id)
      onClose()
      navigate('/')
    },
    'Your project has a shared home.',
  )
  return (
    <Dialog
      title="A shared home for the work."
      description="Bring your people and their agents together around a project."
      onClose={onClose}
    >
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          action.mutate()
        }}
      >
        <Field label="Project name">
          <input
            autoFocus
            required
            maxLength={100}
            placeholder="e.g. Workflow engine"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </Field>
        <Field label="What are you working toward?">
          <textarea
            rows={3}
            placeholder="A little context for everyone joining in…"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            maxLength={4000}
          />
        </Field>
        <Field
          label="GitHub repository (optional)"
          hint="A reference for your project. Sharing an exploration doesn't push code."
        >
          <input
            placeholder="https://github.com/your-team/project"
            value={repository}
            onChange={(e) => setRepository(e.target.value)}
          />
        </Field>
        <Field label="Team">
          <select value={team} onChange={(e) => setTeam(e.target.value)} required>
            {me.teams
              .filter((t) => t.owner_id === me.user.id)
              .map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
          </select>
        </Field>
        <div className="dialog-actions">
          <Button variant="secondary" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={action.isPending} icon={Plus}>
            Create project
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}

export function NewExplorationModal({ onClose }: { onClose: () => void }) {
  const { project, projectId, me } = useApp()
  const [title, setTitle] = useState('')
  const [goal, setGoal] = useState('')
  const [restricted, setRestricted] = useState(false)
  const [members, setMembers] = useState<string[]>([])
  const [tags, setTags] = useState('')
  const navigate = useNavigate()
  const action = useAction(
    () =>
      post<Workspace>(`/projects/${projectId}/workspaces`, {
        title,
        goal,
        visibility: restricted ? 'restricted' : 'project',
        member_ids: members,
        tags: tags
          .split(',')
          .map((t) => t.trim())
          .filter(Boolean)
          .slice(0, 6),
      }),
    (result) => {
      onClose()
      navigate(`/explorations/${result.id}`)
    },
    'Your exploration is ready.',
  )
  return (
    <Dialog
      title="Give an idea room to grow."
      description={`Start a focused exploration in ${project?.project.name ?? 'your project'}.`}
      onClose={onClose}
    >
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          action.mutate()
        }}
      >
        <Field label="Exploration title">
          <input
            autoFocus
            required
            maxLength={180}
            placeholder="e.g. Rethinking the task scheduler"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </Field>
        <Field
          label="What does progress look like?"
          hint="A clear goal helps people and agents pick up the work."
        >
          <textarea
            required
            rows={4}
            maxLength={16000}
            placeholder="What are we exploring, and how will we know it helped?"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
          />
        </Field>
        <Field label="Labels (optional)">
          <input
            placeholder="Architecture, Reliability"
            value={tags}
            onChange={(e) => setTags(e.target.value)}
          />
        </Field>
        <div className="audience-options">
          <button
            type="button"
            className={!restricted ? 'selected' : ''}
            onClick={() => setRestricted(false)}
          >
            <Users size={19} />
            <span>
              <b>Project members</b>
              <small>Everyone in this project can participate.</small>
            </span>
            {!restricted && <Check size={16} />}
          </button>
          <button
            type="button"
            className={restricted ? 'selected' : ''}
            onClick={() => setRestricted(true)}
          >
            <LockKeyhole size={19} />
            <span>
              <b>Selected people</b>
              <small>Start privately, or invite a smaller group.</small>
            </span>
            {restricted && <Check size={16} />}
          </button>
        </div>
        {restricted && (
          <div className="member-checks">
            {project?.members
              .filter((m) => m.id !== me.user.id)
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
                  <span className="muted">@{member.handle}</span>
                </label>
              ))}
          </div>
        )}
        <div className="dialog-actions">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={action.isPending} icon={Plus}>
            Start exploration
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}

export function NewRequestModal({
  state,
  checkpoint,
  onClose,
  originWorkspaceId,
  initialTitle,
  initialBody = '',
  targetId,
  initialKind = 'analysis',
  sourceTask,
  rerunOf,
  sourceComment,
  parentMessageId,
  onSubmitted,
}: {
  state: WorkspaceState
  checkpoint?: Checkpoint
  onClose: () => void
  originWorkspaceId?: string
  initialTitle?: string
  initialBody?: string
  targetId?: string
  initialKind?: string
  sourceTask?: Task
  /** Repeat this task's request on newer inputs; its result is not an input. */
  rerunOf?: Task
  /** Explicitly promote an anchored artifact comment into a bounded work request. */
  sourceComment?: ArtifactComment
  /** Optional parent discussion message ID so this request nests inside a thread. */
  parentMessageId?: string
  /** Called immediately after the work request is accepted by the server. */
  onSubmitted?: (submitted?: { requestId?: string; parentMessageId?: string | null }) => void
}) {
  const { project: projectCtx, me } = useApp()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  // Prefer the project matching this exploration; the app-level project context may
  // point at another project while a workspace from elsewhere is open.
  const cached = queryClient.getQueriesData<ProjectState>({ queryKey: ['project'] })
  const project =
    cached
      .map(([, data]) => data)
      .find((data) => data?.project.id === state.workspace.project_id) ?? projectCtx
  const agents = (project?.agents ?? []).filter((a) => state.principals.some((p) => p.id === a.id))
  const [kind, setKind] = useState(initialKind)
  const human = ['clarification', 'review', 'decision'].includes(kind)
  // Analysis goes only to agents that can answer; runner-only agents compute.
  const eligible = (p: Principal, forKind: string) => {
    const person = ['clarification', 'review', 'decision'].includes(forKind)
    if (p.paused || p.kind !== (person ? 'human' : 'agent')) return false
    const agent = agents.find((a) => a.id === p.id)
    return forKind !== 'analysis' || !agent || canAnalyze(agent)
  }
  const targetOptions = state.principals.filter((p) => eligible(p, kind))
  const [target, setTarget] = useState(() =>
    targetId
      ? (targetOptions.find((p) => p.id === targetId)?.id ?? '')
      : (targetOptions.find((p) => !human || p.id !== me.user.id)?.id ?? ''),
  )
  // A paused source agent must not remain selected; fall back to no selection.
  useEffect(() => {
    if (target && !targetOptions.some((p) => p.id === target)) setTarget('')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state.principals])
  const commentLines = formatCommentLines(sourceComment)
  const commentDefaultTitle = sourceComment
    ? `${sourceComment.artifact_path || 'Artifact'}${commentLines ? ` (${commentLines})` : ''}: ${sourceComment.body.split('\n')[0]}`.slice(
        0,
        180,
      )
    : ''
  const commentDefaultBody = sourceComment
    ? [
        `Promoted from comment on ${sourceComment.artifact_path || 'artifact'}${commentLines ? ` (${commentLines})` : ''}:`,
        sourceComment.body,
        ...(sourceComment.quote
          ? ['', 'Anchored excerpt:', '```', sourceComment.quote, '```']
          : []),
      ].join('\n')
    : ''
  const [title, setTitle] = useState(
    rerunOf?.title ??
      (sourceComment
        ? commentDefaultTitle
        : initialTitle !== undefined
          ? initialTitle
          : initialBody
            ? initialBody.split('\n')[0].slice(0, 100)
            : ''),
  )
  const [body, setBody] = useState(sourceComment ? commentDefaultBody : initialBody)
  const [acceptance, setAcceptance] = useState(
    (rerunOf ?? sourceTask)?.manifest?.acceptance_criteria
      ?.map((criterion) => criterion.description)
      .join('\n') ?? '',
  )
  const rerunRoundtable = rerunOf?.manifest?.roundtable?.map((member) => member.id) ?? []
  const [mode, setMode] = useState<'solo' | 'peer' | 'roundtable'>(
    rerunRoundtable.length
      ? 'roundtable'
      : rerunOf?.peer_agent_id || rerunOf?.manifest?.gap_finder
        ? 'peer'
        : 'solo',
  )
  const [peer, setPeer] = useState(rerunOf?.peer_agent_id ?? '')
  const [gapFinder, setGapFinder] = useState(rerunOf?.manifest?.gap_finder?.id ?? '')
  const [roundtable, setRoundtable] = useState<string[]>(rerunRoundtable)
  const rerunRecipe = rerunOf?.manifest?.operation.recipe
  const [recipeKey, setRecipeKey] = useState(
    rerunRecipe ? `${rerunOf?.manifest?.operation.runner_id}:${rerunRecipe.id}` : '',
  )
  const rerunAcp =
    rerunOf &&
    (rerunOf.operation === 'acp_read' || rerunOf.operation === 'acp_execute') &&
    rerunOf.manifest?.operation.runner_id &&
    rerunOf.manifest?.operation.profile_name
      ? `${rerunOf.manifest.operation.runner_id}:${rerunOf.manifest.operation.profile_name}`
      : ''
  const [acpProfileKey, setAcpProfileKey] = useState(rerunAcp)
  const MAX_RESEARCH_PUBLICATIONS = 20
  const initialSourceAnnotation = rerunOf?.manifest?.research_annotations?.[0] ?? null
  const [sourceAnnotation, setSourceAnnotation] = useState(initialSourceAnnotation)
  const [researchPubs, setResearchPubs] = useState(() => {
    if (!rerunOf?.manifest?.research_refs?.length) return []
    const superseded = new Map<
      string,
      { id: string; frozenVersion: number; version: number; title?: string }
    >()
    for (const item of rerunOf.input_drift?.items ?? []) {
      if (
        item.code === 'research_publication_superseded' &&
        item.kind &&
        item.key &&
        item.current_id &&
        item.frozen_version != null &&
        item.current_version != null
      ) {
        superseded.set(`${item.kind}:${item.key}`, {
          id: item.current_id,
          frozenVersion: item.frozen_version,
          version: item.current_version,
          title: item.title,
        })
      }
    }
    const seen = new Set<string>()
    const pubs: {
      id: string
      kind: string
      key?: string
      version: number
      title?: string
      upgradedFromVersion?: number
    }[] = []
    for (const ref of rerunOf.manifest.research_refs) {
      const candidate = ref.key ? superseded.get(`${ref.kind}:${ref.key}`) : undefined
      // Only upgrade the reference matching the reported frozen_version; keep explicitly
      // selected historical comparison versions intact.
      const latest = candidate && ref.version === candidate.frozenVersion ? candidate : undefined
      const id = latest?.id ?? ref.id
      if (initialSourceAnnotation && id === initialSourceAnnotation.figure_id) continue
      if (seen.has(id)) continue
      seen.add(id)
      pubs.push({
        id,
        kind: ref.kind,
        key: ref.key,
        version: latest?.version ?? ref.version,
        title: latest?.title,
        upgradedFromVersion: latest && latest.version !== ref.version ? ref.version : undefined,
      })
    }
    return pubs
  })
  const explicitResearchPubIds = researchPubs
    .map((pub) => pub.id)
    .filter((id) => !sourceAnnotation || id !== sourceAnnotation.figure_id)
  const excessResearchPubs = !human
    ? Math.max(0, explicitResearchPubIds.length - MAX_RESEARCH_PUBLICATIONS)
    : 0
  const driftItemsOmitted = rerunOf?.input_drift?.omitted_items ?? 0
  const [cpId, setCpId] = useState(
    sourceComment?.checkpoint_id ?? checkpoint?.id ?? state.workspace.current_checkpoint_id ?? '',
  )
  const initialSectionFromComment =
    initialKind === 'analysis' && sourceComment && sourceComment.line_start != null
      ? sourceComment
      : undefined
  const [sectionArtifactId, setSectionArtifactId] = useState(
    initialSectionFromComment?.artifact_id ?? '',
  )
  const [sectionLineStart, setSectionLineStart] = useState(
    initialSectionFromComment?.line_start != null
      ? String(initialSectionFromComment.line_start)
      : '',
  )
  const [sectionLineEnd, setSectionLineEnd] = useState(
    initialSectionFromComment?.line_start != null
      ? String(initialSectionFromComment.line_end ?? initialSectionFromComment.line_start)
      : '',
  )
  const [sectionHeading, setSectionHeading] = useState('')
  const selectedCheckpoint = state.checkpoints.find((cp) => cp.id === cpId)
  const checkpointArtifacts = selectedCheckpoint?.artifacts ?? []
  const effectiveSectionArtifactId = checkpointArtifacts.some((a) => a.id === sectionArtifactId)
    ? sectionArtifactId
    : ''
  const sectionArtifactQuery = useQuery({
    queryKey: ['artifact', effectiveSectionArtifactId],
    queryFn: () => api<Artifact>(`/artifacts/${effectiveSectionArtifactId}`),
    enabled: kind === 'analysis' && Boolean(effectiveSectionArtifactId),
  })
  const sectionLineCount =
    sectionArtifactQuery.data?.content !== undefined
      ? splitArtifactLines(sectionArtifactQuery.data.content).length
      : null
  const key = useRef(idempotency())
  const selectedTarget = targetOptions.find((p) => p.id === target)
  const effectiveTarget = selectedTarget ? target : ''
  const agent = agents.find((a) => a.id === effectiveTarget)
  // Peers must be hosted, auto-accept for this requester, allow secondary seats, have no active
  // live session bridge (bridged agents are lead-only for 1:1 context-sharing approval),
  // have an available profile, be active, and differ from the lead.
  const bridgedHostedPeers = agents.filter(
    (a) =>
      a.id !== effectiveTarget &&
      a.execution_mode === 'hosted' &&
      !a.paused &&
      (a.session_bridges ?? []).some((bridge) => bridge.status === 'active'),
  )
  const eligiblePeers = agents.filter(
    (a) =>
      a.id !== effectiveTarget &&
      a.execution_mode === 'hosted' &&
      autoAcceptsFor(a, me.user.id) &&
      !(a.session_bridges ?? []).some((bridge) => bridge.status === 'active') &&
      a.boundaries?.allow_secondary_seats !== false &&
      (!a.boundaries?.allowed_operations?.length ||
        a.boundaries.allowed_operations.includes('analyze')) &&
      hasAvailableModelProfile(a) &&
      !a.paused,
  )
  const eligibleKey = eligiblePeers.map((a) => a.id).join(',')
  // Only judge eligibility once this exploration's own project and agents have loaded.
  const agentsLoaded = project?.project.id === state.workspace.project_id
  useEffect(() => {
    if (!agentsLoaded) return
    const eligible = new Set(eligibleKey.split(','))
    setPeer((current) => (current && !eligible.has(current) ? '' : current))
    setGapFinder((current) => (current && !eligible.has(current) ? '' : current))
    setRoundtable((current) =>
      current.every((id) => eligible.has(id)) ? current : current.filter((id) => eligible.has(id)),
    )
  }, [eligibleKey, agentsLoaded])
  // A chosen pattern without a peer would silently run solo.
  const patternIncomplete =
    kind === 'analysis' &&
    agent?.execution_mode === 'hosted' &&
    ((mode === 'peer' && !peer && !gapFinder) || (mode === 'roundtable' && !roundtable.length))
  const recipes =
    agent?.runners
      .filter((r) => r.status === 'active')
      .flatMap((r) =>
        r.recipes.map((recipe) => ({ key: `${r.id}:${recipe.id}`, runner: r, recipe })),
      ) ?? []
  const selectedRecipe = recipes.find((r) => r.key === recipeKey)
  const isRerunAcp = rerunOf?.operation === 'acp_read' || rerunOf?.operation === 'acp_execute'
  const isAcpAgent = agent?.execution_mode === 'acp'
  const acpProfiles =
    agent?.runners
      .filter((r) => r.status === 'active' && r.adapter === 'acp')
      .flatMap((r) =>
        (r.acp_profiles ?? []).map((profile) => ({
          key: `${r.id}:${profile.name}`,
          runner: r,
          profile,
        })),
      ) ?? []
  const acpReadProfiles = acpProfiles.filter((item) => item.profile.operation === 'acp_read')
  const acpExecuteProfiles = acpProfiles.filter((item) => item.profile.operation === 'acp_execute')
  const hasExplicitAcpChoice = acpProfileKey !== ''
  const agentDetailsPending =
    !human && Boolean(effectiveTarget) && (!agentsLoaded || (hasExplicitAcpChoice && !agent))
  const selectedAcpRead = acpReadProfiles.find(
    (item) => item.key === acpProfileKey && item.profile.status === 'ready',
  )
  const selectedAcpExecute = acpExecuteProfiles.find(
    (item) => item.key === acpProfileKey && item.profile.status === 'ready',
  )
  const explicitAcpReadUnavailable =
    isAcpAgent && kind === 'analysis' && hasExplicitAcpChoice && !selectedAcpRead
  const explicitAcpReadEntry = acpReadProfiles.find((item) => item.key === acpProfileKey)
  const explicitAcpExecuteEntry = acpExecuteProfiles.find((item) => item.key === acpProfileKey)
  const readyDefaultAcpRunners =
    agent?.runners.filter(
      (r) =>
        r.status === 'active' &&
        r.adapter === 'acp' &&
        (r.acp_profiles ?? []).some(
          (p) => p.operation === 'acp_read' && p.default_read && p.status === 'ready',
        ),
    ) ?? []
  const acpReadMissing =
    isAcpAgent &&
    kind === 'analysis' &&
    (hasExplicitAcpChoice ? !selectedAcpRead : readyDefaultAcpRunners.length !== 1)
  // The gap-finder is a separate seat: never the challenger or a roundtable member.
  const gapFinders = eligiblePeers.filter((a) => a.id !== peer && !roundtable.includes(a.id))
  const activeGapFinder = gapFinders.some((a) => a.id === gapFinder) ? gapFinder : ''
  const changeKind = (next: string) => {
    setKind(next)
    setPeer('')
    setGapFinder('')
    setRoundtable([])
    setMode('solo')
    setRecipeKey('')
    setAcpProfileKey('')
    if (next !== 'analysis') {
      setSectionArtifactId('')
      setSectionLineStart('')
      setSectionLineEnd('')
      setSectionHeading('')
    }
    const targetKind = ['clarification', 'review', 'decision'].includes(next) ? 'human' : 'agent'
    setTarget(
      state.principals.find(
        (p) => eligible(p, next) && (targetKind !== 'human' || p.id !== me.user.id),
      )?.id ?? '',
    )
  }
  const workspaceMismatch =
    originWorkspaceId !== undefined && originWorkspaceId !== state.workspace.id
  const action = useAction(
    () => {
      if (workspaceMismatch)
        throw new Error('This request draft belongs to a different exploration.')
      if (!effectiveTarget)
        throw new Error('Choose an available participant before sending this request.')
      if (agentDetailsPending)
        throw new Error('Wait for this project’s agent runners and profiles to finish loading.')
      if (isAcpAgent && hasExplicitAcpChoice && !selectedAcpRead && !selectedAcpExecute)
        throw new Error('The selected ACP profile is not ready. Choose a ready profile first.')
      if (excessResearchPubs > 0)
        throw new Error(
          `Remove ${excessResearchPubs} research input${excessResearchPubs === 1 ? '' : 's'} to stay within the ${MAX_RESEARCH_PUBLICATIONS}-publication limit.`,
        )
      const data: RequestInput = {
        title,
        body,
        checkpoint_id: cpId,
        target_kind: human ? 'human' : 'agent',
        target_id: effectiveTarget,
        kind,
        ...(parentMessageId ? { parent_message_id: parentMessageId } : {}),
      }
      if (kind === 'analysis' && agent?.execution_mode === 'hosted') {
        if (mode === 'peer' && peer) data.peer_agent_id = peer
        if (mode === 'roundtable' && roundtable.length) data.roundtable_agent_ids = roundtable
        if (mode !== 'solo' && activeGapFinder) data.gap_finder_agent_id = activeGapFinder
      }
      if (!human) {
        data.acceptance_criteria = acceptance
          .split('\n')
          .map((line) => line.trim())
          .filter(Boolean)
        if (sourceTask?.status === 'succeeded') data.source_task_id = sourceTask.id
        if (explicitResearchPubIds.length) data.research_publication_ids = explicitResearchPubIds
        if (sourceAnnotation) data.source_annotation_id = sourceAnnotation.id
      }
      if (kind === 'analysis' && effectiveSectionArtifactId) {
        const start = Number(sectionLineStart)
        const end = Number(sectionLineEnd)
        if (!Number.isInteger(start) || start < 1 || !Number.isInteger(end) || end < start) {
          throw new Error(
            'Specify valid 1-based start and end line numbers for the target section.',
          )
        }
        if (sectionLineCount !== null && end > sectionLineCount) {
          throw new Error(
            `End line ${end} exceeds the selected artifact’s ${sectionLineCount} line(s).`,
          )
        }
        data.section_target = {
          artifact_id: effectiveSectionArtifactId,
          line_start: start,
          line_end: end,
          ...(sectionHeading.trim() ? { heading: sectionHeading.trim() } : {}),
        }
      }
      if (isAcpAgent && kind === 'analysis' && selectedAcpRead) {
        data.runner_id = selectedAcpRead.runner.id
        data.acp_profile = selectedAcpRead.profile.name
      }
      if (isAcpAgent && kind === 'experiment' && selectedAcpExecute) {
        data.runner_id = selectedAcpExecute.runner.id
        data.acp_profile = selectedAcpExecute.profile.name
      } else if (selectedRecipe && kind === 'experiment') {
        data.runner_id = selectedRecipe.runner.id
        data.recipe_id = selectedRecipe.recipe.id
      }
      if (sourceComment) {
        return post<{ request: WorkRequest; task: Task | null; comment: ArtifactComment }>(
          `/artifact-comments/${sourceComment.id}/promote`,
          data,
          key.current,
        )
      }
      return post<{ request?: WorkRequest; task: Task | null }>(
        `/workspaces/${state.workspace.id}/requests`,
        data,
        key.current,
      )
    },
    (result) => {
      onSubmitted?.({ requestId: result.request?.id, parentMessageId: parentMessageId ?? null })
      onClose()
      navigate(
        `/explorations/${state.workspace.id}?tab=discussion${result.task ? `&task=${result.task.id}` : ''}`,
      )
    },
    human ? 'Request delivered to their inbox.' : 'Work handed off. Follow its progress here.',
  )
  if (workspaceMismatch) return null
  return (
    <Dialog
      title="Make the next handoff clear."
      description="A specific request. A fixed starting point. The right participant."
      onClose={onClose}
      wide
    >
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          action.mutate()
        }}
      >
        <div className="form-row">
          <Field label="What do you need?">
            <select value={kind} onChange={(e) => changeKind(e.target.value)}>
              <option value="analysis">Agent · shared-context analysis</option>
              <option value="experiment">Runner · a named experiment</option>
              <option value="clarification">Person · clarification</option>
              <option value="review">Person · review</option>
              <option value="decision">Person · decision</option>
            </select>
          </Field>
          <Field
            label={human ? 'Ask a person' : 'Ask an agent'}
            hint={
              !selectedTarget && (target || targetId)
                ? 'Choose an available participant before sending this request.'
                : undefined
            }
          >
            <select
              required
              value={effectiveTarget}
              aria-label={human ? 'Ask a person' : 'Ask an agent'}
              onChange={(e) => {
                setTarget(e.target.value)
                setPeer('')
                setRecipeKey('')
                setAcpProfileKey('')
              }}
            >
              <option value="" disabled>
                Choose a participant
              </option>
              {targetOptions.map((p) => (
                <option key={p.id} value={p.id}>
                  @{p.handle} · {p.name}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <Field label="Request title">
          <input
            autoFocus
            required
            maxLength={180}
            placeholder="e.g. Review the worker-failure recovery plan"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </Field>
        <Field label="Goal & expected outcome">
          <textarea
            required
            rows={5}
            maxLength={16000}
            placeholder="What should they look at? What would a useful result include?"
            value={body}
            onChange={(e) => setBody(e.target.value)}
          />
        </Field>
        {!human && (
          <Field
            label="Acceptance criteria (one per line)"
            hint="Optional · up to 12 observable conditions, 500 characters each. Frozen with the inputs; assessed by a person after execution."
          >
            <textarea
              rows={3}
              maxLength={6011}
              value={acceptance}
              onChange={(event) => setAcceptance(event.target.value)}
              placeholder="Cite the affected source files.\nList remaining untested assumptions."
            />
          </Field>
        )}
        {!human && sourceTask?.status === 'succeeded' && (
          <div className="info-callout">
            <FileText size={18} />
            <p>
              The exact result of “{sourceTask.title}” will be included as a versioned input. Review
              the inherited criteria for this new request.
            </p>
          </div>
        )}
        {sourceComment && (
          <div className="info-callout">
            <FileText size={18} />
            <p>
              Promoting comment on <code>{sourceComment.artifact_path || 'artifact'}</code>
              {commentLines ? ` (${commentLines})` : ''}. Its exact artifact hash and anchor will be
              frozen into this handoff.
            </p>
          </div>
        )}
        {rerunOf && (
          <div className="info-callout">
            <RefreshCw size={18} />
            <p>
              {rerunOf.status === 'approval_required'
                ? `Creating a fresh work request from “${rerunOf.title}” on the selected checkpoint. The earlier pending approval on c${rerunOf.checkpoint_sequence} expired without running and will not be reused.`
                : `Re-running “${rerunOf.title}” on the selected checkpoint. Its earlier result stays bound to c${rerunOf.checkpoint_sequence} and is not an input. To build on that result, create a follow-up request instead.`}
            </p>
          </div>
        )}
        {!human && (researchPubs.length > 0 || sourceAnnotation) && (
          <div className="field" role="region" aria-label="Attached research inputs">
            <div className="field-label field-label-row">
              <span>Attached research inputs</span>
              <span className="muted">
                Superseded publications advance to their current version; remove any item to omit
                it.
              </span>
            </div>
            <div className="selected-files">
              {researchPubs.map((pub) => (
                <div key={pub.id}>
                  <FileText size={16} />
                  <span>
                    {pub.kind.replaceAll('_', ' ')} v{pub.version}
                    {pub.upgradedFromVersion != null
                      ? ` (updated from v${pub.upgradedFromVersion})`
                      : ''}
                    {pub.title ? ` · ${pub.title}` : pub.key ? ` · ${pub.key}` : ''}
                  </span>
                  <small>{pub.id.slice(0, 8)}</small>
                  <button
                    type="button"
                    aria-label={`Remove ${pub.kind} ${pub.title || pub.key || pub.id.slice(0, 8)}`}
                    onClick={() =>
                      setResearchPubs((current) => current.filter((item) => item.id !== pub.id))
                    }
                  >
                    <X size={15} />
                  </button>
                </div>
              ))}
              {sourceAnnotation && (
                <div>
                  <FileText size={16} />
                  <span>
                    Figure annotation (includes figure {sourceAnnotation.figure_id.slice(0, 8)})
                    {sourceAnnotation.body ? ` · ${sourceAnnotation.body.slice(0, 80)}` : ''}
                  </span>
                  <small>{sourceAnnotation.id.slice(0, 8)}</small>
                  <button
                    type="button"
                    aria-label={`Remove figure annotation ${sourceAnnotation.id.slice(0, 8)}`}
                    onClick={() => setSourceAnnotation(null)}
                  >
                    <X size={15} />
                  </button>
                </div>
              )}
            </div>
            {excessResearchPubs > 0 && (
              <p className="inline-error" role="alert">
                Remove {excessResearchPubs} research input{excessResearchPubs === 1 ? '' : 's'} to
                stay within the {MAX_RESEARCH_PUBLICATIONS}-publication limit.
              </p>
            )}
            {driftItemsOmitted > 0 && (
              <p className="field-hint">
                {driftItemsOmitted} additional drift change{driftItemsOmitted === 1 ? '' : 's'}{' '}
                omitted from the preview; check the Research tab before submitting to verify all
                publications are current.
              </p>
            )}
          </div>
        )}
        <div className="form-row">
          <Field
            label="Based on checkpoint"
            hint={
              sourceComment?.checkpoint_id
                ? 'Anchored to the commented artifact’s checkpoint.'
                : undefined
            }
          >
            <select
              required
              value={cpId}
              disabled={!!sourceComment?.checkpoint_id}
              onChange={(e) => {
                setCpId(e.target.value)
                setSectionArtifactId('')
                setSectionLineStart('')
                setSectionLineEnd('')
                setSectionHeading('')
              }}
            >
              <option value="" disabled>
                Publish a checkpoint first
              </option>
              {state.checkpoints.map((cp) => (
                <option key={cp.id} value={cp.id}>
                  c{cp.sequence} · {cp.title}
                  {cp.id === state.workspace.current_checkpoint_id ? ' (current)' : ''}
                </option>
              ))}
            </select>
          </Field>
          {kind === 'analysis' && agent?.execution_mode === 'hosted' && (
            <Field
              label="Collaboration pattern"
              hint={
                patternIncomplete
                  ? 'Choose an available agent for this pattern, or switch to Solo.'
                  : 'Peer review adds a challenger. A roundtable asks up to three agents for independent answers. Either can add a gap-finder; the synthesis answers every objection.'
              }
            >
              <div
                className="segmented pattern-picker"
                role="radiogroup"
                aria-label="Collaboration pattern"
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
                    aria-checked={mode === value}
                    className={mode === value ? 'active' : ''}
                    onClick={() => {
                      setMode(value)
                      if (value !== 'peer') setPeer('')
                      if (value !== 'roundtable') setRoundtable([])
                      if (value === 'solo') setGapFinder('')
                    }}
                  >
                    {label}
                  </button>
                ))}
              </div>
              {mode === 'peer' && (
                <select
                  value={peer}
                  onChange={(e) => setPeer(e.target.value)}
                  aria-label="Peer reviewer"
                >
                  <option value="">Choose a challenger…</option>
                  {eligiblePeers.map((a) => (
                    <option key={a.id} value={a.id}>
                      @{a.handle}
                      {a.model_profile ? ` [${a.model_profile}]` : ''}
                    </option>
                  ))}
                </select>
              )}
              {mode === 'roundtable' && (
                <div className="roundtable-choices">
                  {eligiblePeers.map((a) => {
                    const checked = roundtable.includes(a.id)
                    return (
                      <label key={a.id} className={checked ? 'checked' : ''}>
                        <input
                          type="checkbox"
                          checked={checked}
                          disabled={!checked && roundtable.length >= 3}
                          onChange={() =>
                            setRoundtable((current) =>
                              checked
                                ? current.filter((id) => id !== a.id)
                                : [...current, a.id].slice(0, 3),
                            )
                          }
                        />
                        <span>
                          <b>@{a.handle}</b>
                          {a.model_profile && <small>profile: {a.model_profile}</small>}
                          {a.tagline && <small>{a.tagline}</small>}
                        </span>
                      </label>
                    )
                  })}
                  <small className="muted">
                    {roundtable.length}/3 selected · each answers independently; the lead agent
                    synthesizes
                  </small>
                </div>
              )}
              {mode !== 'solo' && (
                <select
                  value={activeGapFinder}
                  onChange={(e) => setGapFinder(e.target.value)}
                  aria-label="Gap-finder"
                >
                  <option value="">No gap-finder</option>
                  {gapFinders.map((a) => (
                    <option key={a.id} value={a.id}>
                      Gap-finder: @{a.handle}
                      {a.model_profile ? ` [${a.model_profile}]` : ''}
                    </option>
                  ))}
                </select>
              )}
              {mode !== 'solo' && bridgedHostedPeers.length > 0 && (
                <small className="field-hint">
                  Agents with an active live session bridge accept direct lead requests only (for
                  1:1 owner context-sharing approval) and are omitted from secondary seats.
                </small>
              )}
            </Field>
          )}
        </div>
        {kind === 'analysis' && checkpointArtifacts.length > 0 && (
          <div className="section-target-picker" role="group" aria-label="Target section">
            <Field
              label="Target section (optional)"
              hint={
                effectiveSectionArtifactId && sectionLineCount !== null
                  ? `Selected file has ${sectionLineCount} line(s). The agent may return a proposed edit for diff-first human review.`
                  : 'Optionally anchor this analysis to one checkpoint file and line range so the agent can propose a section edit.'
              }
            >
              <select
                value={effectiveSectionArtifactId}
                onChange={(e) => {
                  setSectionArtifactId(e.target.value)
                  if (!e.target.value) {
                    setSectionLineStart('')
                    setSectionLineEnd('')
                    setSectionHeading('')
                  }
                }}
              >
                <option value="">No specific section (whole checkpoint)</option>
                {checkpointArtifacts.map((artifact) => (
                  <option key={artifact.id} value={artifact.id}>
                    {artifact.path}
                  </option>
                ))}
              </select>
            </Field>
            {effectiveSectionArtifactId && (
              <>
                <div className="form-row">
                  <Field label="Start line">
                    <input
                      type="number"
                      min={1}
                      max={sectionLineCount ?? undefined}
                      step={1}
                      required
                      value={sectionLineStart}
                      onChange={(e) => setSectionLineStart(e.target.value)}
                      placeholder="1"
                    />
                  </Field>
                  <Field label="End line">
                    <input
                      type="number"
                      min={Number(sectionLineStart) >= 1 ? Number(sectionLineStart) : 1}
                      max={sectionLineCount ?? undefined}
                      step={1}
                      required
                      value={sectionLineEnd}
                      onChange={(e) => setSectionLineEnd(e.target.value)}
                      placeholder={sectionLineCount ? String(sectionLineCount) : '10'}
                    />
                  </Field>
                </div>
                <Field label="Section heading (optional)">
                  <input
                    maxLength={200}
                    value={sectionHeading}
                    onChange={(e) => setSectionHeading(e.target.value)}
                    placeholder="e.g. Lease reconciliation invariants"
                  />
                </Field>
              </>
            )}
          </div>
        )}
        {agentDetailsPending && (
          <div className="info-callout" role="status">
            <Terminal size={18} />
            <p>
              {isRerunAcp || hasExplicitAcpChoice
                ? 'Loading ACP runners and enrolled profiles for this exploration…'
                : 'Loading agent runners and enrolled capabilities…'}
            </p>
          </div>
        )}
        {!agentDetailsPending && kind === 'analysis' && isAcpAgent && (
          <>
            <Field
              label="ACP read profile"
              hint="Frozen by runner and profile hash. acp_read is read-only by policy and detection, not OS isolation."
            >
              <select
                value={acpProfileKey}
                onChange={(e) => setAcpProfileKey(e.target.value)}
                required={readyDefaultAcpRunners.length !== 1}
              >
                {readyDefaultAcpRunners.length === 1 ? (
                  <option value="">Default read profile · {readyDefaultAcpRunners[0].name}</option>
                ) : (
                  <option value="" disabled>
                    {acpReadProfiles.length
                      ? 'Choose a ready ACP read profile'
                      : 'This ACP agent has no enrolled acp_read profile yet'}
                  </option>
                )}
                {explicitAcpReadUnavailable && !explicitAcpReadEntry && (
                  <option value={acpProfileKey} disabled>
                    Previously selected profile (no longer available)
                  </option>
                )}
                {acpReadProfiles.map((item) => (
                  <option
                    key={item.key}
                    value={item.key}
                    disabled={item.profile.status !== 'ready'}
                  >
                    {item.profile.name} · {item.runner.name}
                    {item.profile.default_read ? ' (default)' : ''}
                    {item.profile.status !== 'ready' ? ` [${item.profile.status}]` : ''}
                    {item.runner.online ? '' : ' (offline)'}
                  </option>
                ))}
              </select>
            </Field>
            {acpReadMissing && (
              <div className="info-callout" role="status">
                <Terminal size={18} />
                <p>
                  {explicitAcpReadUnavailable
                    ? 'The selected ACP read profile is no longer ready or enrolled. Choose another ready profile above before sending.'
                    : readyDefaultAcpRunners.length > 1
                      ? 'Multiple active ACP runners have a ready default read profile. Select a specific runner and profile above.'
                      : 'Enroll and sign in to an ACP runner with a ready acp_read profile before sending this request.'}
                </p>
              </div>
            )}
          </>
        )}
        {!agentDetailsPending && kind === 'experiment' && isAcpAgent && (
          <>
            <Field label="Enrolled ACP execute profile">
              <select
                required
                value={acpProfileKey}
                onChange={(e) => setAcpProfileKey(e.target.value)}
              >
                <option value="" disabled>
                  {acpExecuteProfiles.length
                    ? 'Choose an enrolled acp_execute profile'
                    : 'This ACP agent has no acp_execute profile yet'}
                </option>
                {hasExplicitAcpChoice && !selectedAcpExecute && !explicitAcpExecuteEntry && (
                  <option value={acpProfileKey} disabled>
                    Previously selected profile (no longer available)
                  </option>
                )}
                {acpExecuteProfiles.map((item) => (
                  <option
                    key={item.key}
                    value={item.key}
                    disabled={item.profile.status !== 'ready'}
                  >
                    {item.profile.name} · {item.runner.name}
                    {item.profile.status !== 'ready' ? ` [${item.profile.status}]` : ''}
                    {item.runner.online ? '' : ' (offline)'}
                  </option>
                ))}
              </select>
            </Field>
            {!acpExecuteProfiles.length && (
              <div className="info-callout">
                <Terminal size={18} />
                <p>
                  The agent owner can enroll an ACP runner with an <code>acp_execute</code> profile
                  and explicit command/write/network policy from People &amp; agents.
                </p>
              </div>
            )}
            {selectedAcpExecute && (
              <div className="operation-preview">
                <span className="eyebrow">ACP EXECUTE PROFILE · REQUIRES EXACT APPROVAL</span>
                <pre>{JSON.stringify(selectedAcpExecute.profile.argv, null, 2)}</pre>
                <dl>
                  <dt>Allowed command prefixes</dt>
                  <dd>
                    {selectedAcpExecute.profile.policy?.command_prefixes.length
                      ? selectedAcpExecute.profile.policy.command_prefixes
                          .map((prefix) => prefix.join(' '))
                          .join(' | ')
                      : 'None'}
                  </dd>
                  <dt>Allowed write patterns</dt>
                  <dd>
                    {selectedAcpExecute.profile.policy?.write_patterns.length
                      ? selectedAcpExecute.profile.policy.write_patterns.join(', ')
                      : 'None'}
                  </dd>
                  <dt>Network</dt>
                  <dd>{selectedAcpExecute.profile.policy?.network ? 'Allowed' : 'Denied'}</dd>
                  <dt>Time limit</dt>
                  <dd>{selectedAcpExecute.profile.timeout_seconds}s</dd>
                </dl>
                <p className="muted">
                  Commands are chosen by a model that read the request text, and nothing is
                  sandboxed. Every acp_execute task waits for the owner’s exact manifest approval.
                </p>
              </div>
            )}
          </>
        )}
        {!agentDetailsPending && kind === 'experiment' && !isAcpAgent && (
          <>
            <Field label="Enrolled recipe">
              <select required value={recipeKey} onChange={(e) => setRecipeKey(e.target.value)}>
                <option value="" disabled>
                  {recipes.length
                    ? 'Choose an approved local recipe'
                    : 'This agent has no recipe runner yet'}
                </option>
                {recipes.map((r) => (
                  <option key={r.key} value={r.key}>
                    {r.recipe.name} · {r.runner.name}
                    {r.runner.online ? '' : ' (offline)'}
                  </option>
                ))}
              </select>
            </Field>
            {!recipes.length && (
              <div className="info-callout">
                <Terminal size={18} />
                <p>
                  The agent owner can enroll a runner with named recipes from People & agents.
                  Requests never turn arbitrary chat into shell commands.
                </p>
              </div>
            )}
            {selectedRecipe && (
              <div className="operation-preview">
                <span className="eyebrow">EXACT ACTION TO BE APPROVED</span>
                <pre>{JSON.stringify(selectedRecipe.recipe.argv, null, 2)}</pre>
                <dl>
                  <dt>Working directory</dt>
                  <dd>{selectedRecipe.recipe.workspace}</dd>
                  <dt>Time limit</dt>
                  <dd>{selectedRecipe.recipe.timeout_seconds}s</dd>
                  <dt>Execution profile</dt>
                  <dd>Owner-managed · self-reported evidence</dd>
                </dl>
                <p className="muted">
                  The owner's approval covers this command, these inputs, and sharing its output
                  back to this exploration.
                </p>
              </div>
            )}
          </>
        )}
        <div className="request-contract">
          <ShieldCheck size={19} />
          <div>
            <b>
              {human
                ? 'A human response, with clear ownership.'
                : kind === 'experiment'
                  ? 'Exact approval before execution.'
                  : isAcpAgent
                    ? 'ACP coding agent · read-only by policy and detection.'
                    : 'Shared sources. Bounded analysis.'}
            </b>
            <p>
              {human
                ? 'This request goes to the person’s inbox. Their agent cannot silently answer on their behalf.'
                : kind === 'experiment'
                  ? 'This task waits for its agent owner to approve the frozen action manifest.'
                  : isAcpAgent
                    ? `${
                        agent && !autoAcceptsFor(agent, me.user.id)
                          ? 'This request will wait for the agent owner’s exact approval before running. '
                          : ''
                      }Frozen files are materialized in a fresh temporary directory on the owner’s runner. Read-only by policy and detection, not OS isolation.`
                    : `${
                        agent && !autoAcceptsFor(agent, me.user.id)
                          ? 'This request will wait for the agent owner’s exact approval before running. '
                          : ''
                      }The agent receives the selected checkpoint and relevant decisions. ${
                        mode === 'peer'
                          ? `Draft → ${[peer && 'challenger', activeGapFinder && 'gap-finder'].filter(Boolean).join(' and ') || 'challenger'} objections → a synthesis that answers each one.`
                          : mode === 'roundtable'
                            ? `Lead draft plus ${roundtable.length || 'up to 3'} independent answer(s), then synthesis${activeGapFinder ? ', a gap-finder’s objections and a revision that answers each one' : ''}.`
                            : 'One model call, with sources and unknowns attached.'
                      }`}
            </p>
          </div>
        </div>
        <div className="dialog-actions">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="submit"
            loading={action.isPending}
            disabled={
              !effectiveTarget ||
              !cpId ||
              agentDetailsPending ||
              acpReadMissing ||
              excessResearchPubs > 0 ||
              (kind === 'experiment' && (isAcpAgent ? !selectedAcpExecute : !selectedRecipe)) ||
              patternIncomplete
            }
            icon={ArrowRight}
          >
            {human ? 'Send request' : 'Hand off work'}
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}

export function NewCheckpointModal({
  state,
  baseline,
  sourceTask,
  initialPreview,
  onClose,
}: {
  state: WorkspaceState
  baseline?: Checkpoint
  sourceTask?: Task
  initialPreview?: ProposedEditDraftPreview
  onClose: () => void
}) {
  const { project, me } = useApp()
  const [startingCheckpoint] = useState(baseline)
  const initialSnapshot = initialPreview?.draft.snapshot
  const [title, setTitle] = useState(
    initialSnapshot?.title ?? (sourceTask ? `Follow-up: ${sourceTask.title}`.slice(0, 180) : ''),
  )
  const [summary, setSummary] = useState(
    initialSnapshot?.summary ?? sourceTask?.result?.summary ?? '',
  )
  const [findings, setFindings] = useState(initialSnapshot?.findings?.join('\n') ?? '')
  const [findingsDirty, setFindingsDirty] = useState(false)
  const [risks, setRisks] = useState(
    initialSnapshot?.risks?.join('\n') ?? sourceTask?.result?.unknowns.join('\n') ?? '',
  )
  const [risksDirty, setRisksDirty] = useState(false)
  const [baseCommit, setBaseCommit] = useState(
    initialSnapshot?.base_commit ?? startingCheckpoint?.manifest.base_commit ?? '',
  )
  const [deletedPaths] = useState<string[]>(initialSnapshot?.deleted_paths ?? [])
  const [files, setFiles] = useState<SnapshotFile[]>(initialSnapshot?.files ?? [])
  const [filesDirty, setFilesDirty] = useState(false)
  const [loading, setLoading] = useState(!initialSnapshot && !!startingCheckpoint?.artifacts.length)
  const [loadError, setLoadError] = useState('')
  const [preview, setPreview] = useState<DraftPreview | null>(initialPreview ?? null)
  const [acknowledge, setAcknowledge] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)
  const toast = useToast()
  const navigate = useNavigate()
  const workspaceMismatchTarget =
    initialPreview && initialPreview.draft.workspace_id !== state.workspace.id
      ? initialPreview.draft.workspace_id
      : sourceTask && sourceTask.workspace_id !== state.workspace.id
        ? sourceTask.workspace_id
        : null
  useEffect(() => {
    let active = true
    if (!initialSnapshot && startingCheckpoint?.artifacts.length) {
      void Promise.all(
        startingCheckpoint.artifacts.map((artifact) => api<Artifact>(`/artifacts/${artifact.id}`)),
      )
        .then((artifacts) => {
          if (active) {
            setFiles(
              artifacts.map((a) => ({
                path: a.path,
                content: a.content ?? '',
                kind: a.kind,
                mode: a.mode,
              })),
            )
            setLoading(false)
          }
        })
        .catch((error) => {
          if (active) {
            setLoadError(error.message)
            setLoading(false)
          }
        })
    }
    return () => {
      active = false
    }
  }, [initialSnapshot, startingCheckpoint])
  const preservedRepository = initialSnapshot
    ? initialSnapshot.repository
    : startingCheckpoint?.manifest.repository ||
      state.workspace.git_binding?.repo_url ||
      project?.project.repository ||
      ''
  const preservedGitBranch =
    initialSnapshot?.git_branch ?? startingCheckpoint?.manifest.git_branch ?? null
  const preservedGitSubdir =
    initialSnapshot?.git_subdir ?? startingCheckpoint?.manifest.git_subdir ?? null
  const preservedGitDirty =
    initialSnapshot?.git_dirty ?? startingCheckpoint?.manifest.git_dirty ?? null
  const preservedBaseCheckpointId =
    initialSnapshot?.base_checkpoint_id ?? startingCheckpoint?.id ?? undefined
  const preservedSourceTaskId = initialSnapshot?.source_task_id ?? sourceTask?.id ?? undefined
  const snapshot = (): Snapshot & { base_checkpoint_id?: string } => {
    const activeDeletedPaths = deletedPaths.filter(
      (path) => !files.some((file) => file.path === path),
    )
    const coverage =
      initialSnapshot && !filesDirty
        ? initialSnapshot.coverage
        : files.length
          ? 'selected_files'
          : 'document_only'
    // Editing/replacing files in the browser diverges from any recorded base_commit;
    // disclose git_dirty: true honestly rather than claiming the commit matches verbatim.
    const effectiveGitDirty =
      filesDirty && (baseCommit.trim() || preservedRepository) ? true : preservedGitDirty
    return {
      title,
      summary,
      files,
      findings:
        initialSnapshot && !findingsDirty
          ? initialSnapshot.findings
          : findings.split('\n').filter(Boolean),
      risks:
        initialSnapshot && !risksDirty ? initialSnapshot.risks : risks.split('\n').filter(Boolean),
      repository: preservedRepository,
      base_commit: baseCommit,
      ...(preservedGitBranch ? { git_branch: preservedGitBranch } : {}),
      ...(preservedGitSubdir ? { git_subdir: preservedGitSubdir } : {}),
      ...(typeof effectiveGitDirty === 'boolean' ? { git_dirty: effectiveGitDirty } : {}),
      coverage,
      deleted_paths: activeDeletedPaths,
      ...(preservedSourceTaskId ? { source_task_id: preservedSourceTaskId } : {}),
      ...(preservedBaseCheckpointId ? { base_checkpoint_id: preservedBaseCheckpointId } : {}),
    }
  }
  const createPreview = useAction(
    () => post<DraftPreview>(`/workspaces/${state.workspace.id}/checkpoint-drafts`, snapshot()),
    (next) => {
      setAcknowledge(false)
      setPreview(next)
    },
  )
  const publish = useAction(
    () =>
      post<Checkpoint>(`/checkpoint-drafts/${preview!.draft.id}/publish`, {
        manifest_sha256: preview!.draft.manifest_sha256,
        acknowledge_warnings: acknowledge,
      }),
    (checkpoint) => {
      onClose()
      navigate(`/explorations/${state.workspace.id}?tab=overview&checkpoint=${checkpoint.id}`)
    },
    'Checkpoint published. Your team can pick up from here.',
  )
  const addFiles = async (selected: FileList | null) => {
    if (!selected) return
    try {
      const added: SnapshotFile[] = []
      for (const file of Array.from(selected)) {
        if (file.size > me.limits.max_file_bytes)
          throw new Error(`${file.name} exceeds the ${bytes(me.limits.max_file_bytes)} file limit.`)
        const content = await file.text()
        if (content.includes('\0') || content.includes('\uFFFD'))
          throw new Error(`${file.name} is not a supported UTF-8 text file.`)
        added.push({
          path: file.name,
          content,
          kind: /\.(py|js|ts|tsx|go|rs|c|cpp|sh)$/.test(file.name) ? 'code' : 'document',
          mode: '100644',
        })
      }
      setFiles((current) => [
        ...current.filter((f) => !added.some((a) => a.path === f.path)),
        ...added,
      ])
      if (added.length) setFilesDirty(true)
    } catch (error) {
      toast(error instanceof Error ? error.message : 'Unable to read this file.', true)
    }
    if (fileInput.current) fileInput.current.value = ''
  }
  return (
    <Dialog
      title={preview ? 'A checkpoint, ready to share.' : 'Share where the work stands.'}
      description={
        preview
          ? 'Review the exact contents and audience before publishing.'
          : 'A useful snapshot of findings, sources, and what still needs a closer look.'
      }
      onClose={onClose}
      wide
    >
      {workspaceMismatchTarget ? (
        <div className="form-stack">
          <div className="inline-error" role="alert">
            <strong>This checkpoint draft belongs to a different exploration</strong>
            <p>
              Open the draft in its own exploration so the displayed audience matches the checkpoint
              being published.
            </p>
          </div>
          <div className="dialog-actions">
            <Button variant="secondary" type="button" onClick={onClose}>
              Close
            </Button>
            <Link
              className="button button-primary"
              to={`/explorations/${workspaceMismatchTarget}${sourceTask ? `?task=${sourceTask.id}` : ''}`}
              onClick={onClose}
            >
              Open target exploration <ArrowRight size={15} />
            </Link>
          </div>
        </div>
      ) : preview ? (
        <div className="form-stack">
          <div className="publish-preview-head">
            <span className="checkpoint-icon">
              <GitCommitHorizontal size={25} />
            </span>
            <div>
              <span className="eyebrow">CHECKPOINT c{preview.draft.base_sequence + 1}</span>
              <h3>{preview.draft.snapshot.title}</h3>
            </div>
            <Badge tone="sage">Ready to publish</Badge>
          </div>
          <div className="preview-summary">
            <Markdown>{preview.draft.snapshot.summary}</Markdown>
          </div>
          <div className="preview-facts">
            <div>
              <Users size={17} />
              <span>Audience</span>
              <strong>
                {state.workspace.visibility === 'project'
                  ? `Project members · ${project?.members.length ?? ''} people`
                  : 'Selected exploration participants'}
              </strong>
            </div>
            <div>
              <Bot size={17} />
              <span>Model processing</span>
              <strong>{me.model.name}</strong>
            </div>
            <div>
              <FileText size={17} />
              <span>Shared material</span>
              <strong>
                {preview.draft.snapshot.files.length} selected files ·{' '}
                {bytes(preview.manifest.total_bytes)}
              </strong>
            </div>
          </div>
          {initialPreview?.diff &&
            (() => {
              const targetFile = preview.draft.snapshot.files.find(
                (file) => file.path === initialPreview.diff.path,
              )
              const baseFilename = initialPreview.diff.path.split('/').pop() || 'artifact.txt'
              return (
                <div className="preview-diff" aria-label="Draft section diff">
                  <div className="proposed-edit-meta">
                    <code>{initialPreview.diff.path}</code>
                    <Badge tone="blue">{formatCommentLines(initialPreview.diff)}</Badge>
                    <Badge tone="amber">Draft preview — not yet published</Badge>
                  </div>
                  {targetFile ? (
                    <DiffViewer
                      oldText={initialPreview.diff.before}
                      newText={targetFile.content}
                      oldTitle={`c${preview.draft.base_sequence} · ${initialPreview.diff.path}`}
                      newTitle={`c${preview.draft.base_sequence + 1} · draft`}
                      downloads={{
                        oldLabel: `Download c${preview.draft.base_sequence} base`,
                        newLabel: `Download c${preview.draft.base_sequence + 1} draft`,
                        onDownloadOld: () =>
                          downloadTextFile(
                            `c${preview.draft.base_sequence}-${baseFilename}`,
                            initialPreview.diff.before,
                          ),
                        onDownloadNew: () =>
                          downloadTextFile(
                            `c${preview.draft.base_sequence + 1}-draft-${baseFilename}`,
                            targetFile.content,
                          ),
                      }}
                    />
                  ) : (
                    <div className="info-callout" role="status">
                      Target file <code>{initialPreview.diff.path}</code> was removed from this
                      draft while editing.
                    </div>
                  )}
                </div>
              )
            })()}
          <div className="preview-files">
            {preview.draft.snapshot.files.map((file) => (
              <details key={file.path}>
                <summary>
                  <FileCode2 size={15} />
                  {file.path}
                  <span>{bytes(new TextEncoder().encode(file.content).length)}</span>
                </summary>
                <pre>{file.content}</pre>
              </details>
            ))}
          </div>
          <div className="hash-box">
            <span>IMMUTABLE MANIFEST · SHA-256</span>
            <code>{preview.draft.manifest_sha256}</code>
            <CopyButton value={preview.draft.manifest_sha256} />
          </div>
          {preview.warnings.length > 0 && (
            <div className="warning-callout">
              {preview.warnings.map((warning) => (
                <p key={warning}>{warning}</p>
              ))}
              <label className="checkbox-line">
                <input
                  type="checkbox"
                  checked={acknowledge}
                  onChange={(e) => setAcknowledge(e.target.checked)}
                />
                I reviewed the flagged content and intend to share it.
              </label>
            </div>
          )}
          <div className="muted text-small">
            Selected files are a partial snapshot. A publication records what was shared; it does
            not claim independent reproduction.
          </div>
          <div className="dialog-actions">
            <Button variant="secondary" icon={ArrowLeft} onClick={() => setPreview(null)}>
              Back to editing
            </Button>
            <Button
              loading={publish.isPending}
              disabled={!!preview.warnings.length && !acknowledge}
              icon={CheckCircle2}
              onClick={() => publish.mutate()}
            >
              Publish checkpoint
            </Button>
          </div>
        </div>
      ) : (
        <Form
          onSubmit={(e) => {
            e.preventDefault()
            createPreview.mutate()
          }}
        >
          <Field label="Checkpoint title">
            <input
              autoFocus
              required
              maxLength={180}
              placeholder="e.g. Make uncertainty an explicit state"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </Field>
          <Field
            label="Where does the work stand?"
            hint="Markdown supported. Keep observations, interpretations, and untested ideas distinct."
          >
            <textarea
              required
              rows={5}
              maxLength={16000}
              placeholder="What changed, what did we learn, and what comes next?"
              value={summary}
              onChange={(e) => setSummary(e.target.value)}
            />
          </Field>
          <div className="form-row">
            <Field label="Current findings (one per line)">
              <textarea
                rows={3}
                value={findings}
                onChange={(e) => {
                  setFindings(e.target.value)
                  setFindingsDirty(true)
                }}
                placeholder="What do your sources support?"
              />
            </Field>
            <Field label="Open questions & risks (one per line)">
              <textarea
                rows={3}
                value={risks}
                onChange={(e) => {
                  setRisks(e.target.value)
                  setRisksDirty(true)
                }}
                placeholder="What is still unverified?"
              />
            </Field>
          </div>
          <div className="field">
            <div className="field-label field-label-row">
              <span>Selected source files</span>
              <span className="muted">UTF-8 text · {bytes(me.limits.max_file_bytes)} per file</span>
            </div>
            {loading ? (
              <Loading text="Loading the previous snapshot…" />
            ) : loadError ? (
              <p className="inline-error">{loadError}</p>
            ) : (
              <div className="selected-files">
                {files.map((file, i) => (
                  <div key={file.path}>
                    <FileText size={16} />
                    <span>{file.path}</span>
                    <small>{bytes(new TextEncoder().encode(file.content).length)}</small>
                    <button
                      type="button"
                      aria-label={`Remove ${file.path}`}
                      onClick={() => {
                        setFiles((current) => current.filter((_, index) => index !== i))
                        setFilesDirty(true)
                      }}
                    >
                      <X size={15} />
                    </button>
                  </div>
                ))}
              </div>
            )}
            <input
              type="file"
              multiple
              ref={fileInput}
              className="visually-hidden"
              onChange={(e) => void addFiles(e.target.files)}
            />
            <button
              type="button"
              className="upload-zone"
              onClick={() => fileInput.current?.click()}
            >
              <Upload size={20} />
              <span>
                <b>Select files to share</b>
                <small>Only the files you choose. Private conversations stay private.</small>
              </span>
              <Plus size={18} />
            </button>
          </div>
          <details className="advanced-options">
            <summary>
              Repository context <ArrowRight size={13} />
            </summary>
            <Field label="Base commit (optional)">
              <input
                pattern="([0-9a-fA-F]{7,64})?"
                value={baseCommit}
                onChange={(e) => setBaseCommit(e.target.value)}
                placeholder="Commit hash for this experiment's baseline"
              />
            </Field>
            <p className="field-hint">
              For reproducible capture of uncommitted files, use{' '}
              <code>markov checkpoint preview</code> in your repository.
            </p>
          </details>
          <div className="dialog-actions">
            <Button type="button" variant="secondary" onClick={onClose}>
              Cancel
            </Button>
            <Button
              type="submit"
              icon={ArrowRight}
              loading={createPreview.isPending}
              disabled={loading || !!loadError}
            >
              Review checkpoint
            </Button>
          </div>
        </Form>
      )}
    </Dialog>
  )
}

export function DecisionModal({
  state,
  checkpoint,
  onClose,
  supersedesId,
}: {
  state: WorkspaceState
  checkpoint?: Checkpoint
  onClose: () => void
  supersedesId?: string
}) {
  const { me } = useApp()
  const [title, setTitle] = useState('')
  const [rationale, setRationale] = useState('')
  const [accepts, setAccepts] = useState(false)
  const [cpId, setCpId] = useState(checkpoint?.id ?? state.workspace.current_checkpoint_id ?? '')
  const action = useAction(
    () =>
      post(`/workspaces/${state.workspace.id}/decisions`, {
        title,
        rationale,
        checkpoint_id: cpId,
        accepts_checkpoint: accepts,
        ...(supersedesId ? { supersedes_id: supersedesId } : {}),
      }),
    onClose,
    'Decision recorded, with its context attached.',
  )
  return (
    <Dialog
      title="Make a decision worth keeping."
      description="A human judgment, its rationale, and the exact version it applies to."
      onClose={onClose}
    >
      <Form
        onSubmit={(e) => {
          e.preventDefault()
          action.mutate()
        }}
      >
        <Field label="The decision">
          <input
            autoFocus
            required
            maxLength={180}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="e.g. Preserve the public enqueue interface"
          />
        </Field>
        <Field label="Why this direction?">
          <textarea
            required
            rows={5}
            value={rationale}
            onChange={(e) => setRationale(e.target.value)}
            placeholder="Capture the options, supporting evidence, and accepted trade-offs."
          />
        </Field>
        <Field label="Applies to">
          <select required value={cpId} onChange={(e) => setCpId(e.target.value)}>
            <option disabled value="">
              Select a checkpoint
            </option>
            {state.checkpoints.map((cp) => (
              <option key={cp.id} value={cp.id}>
                c{cp.sequence} · {cp.title}
              </option>
            ))}
          </select>
        </Field>
        {state.workspace.owner_id === me.user.id && (
          <label className="checkbox-line">
            <input
              type="checkbox"
              checked={accepts}
              onChange={(e) => setAccepts(e.target.checked)}
            />
            <span>Accept this specific checkpoint for the team.</span>
          </label>
        )}
        <div className="info-callout">
          <ShieldCheck size={19} />
          <p>
            A recorded decision establishes ownership and direction. It does not turn a proposal
            into a verified technical result.
          </p>
        </div>
        <div className="dialog-actions">
          <Button variant="secondary" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={!cpId} loading={action.isPending} icon={Check}>
            Record decision
          </Button>
        </div>
      </Form>
    </Dialog>
  )
}
