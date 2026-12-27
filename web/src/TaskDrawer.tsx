import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useWait } from './useWait'
import {
  AlertTriangle,
  ArrowRight,
  BookOpen,
  Check,
  FileText,
  GitCommitHorizontal,
  Info,
  ShieldAlert,
  ShieldCheck,
  Square,
  Upload,
} from 'lucide-react'
import {
  ApiError,
  api,
  applySectionReplacement,
  bytes,
  downloadTextFile,
  formatCommentLines,
  fullDate,
  personName,
  post,
} from './api'
import {
  Avatar,
  Badge,
  Button,
  CopyButton,
  Dialog,
  ErrorState,
  Field,
  Loading,
  Markdown,
  Status,
} from './components'
import { DiffViewer } from './DiffViewer'
import { GitFileLinkBar } from './GitBinding'
import { resolveEffectiveGitContext } from './gitRefs'
import type { ResolvedGitContext } from './gitRefs'
import { useAction, useToast } from './hooks'
import { UseInSession } from './DesktopActions'
import { useApp } from './context'
import {
  boundaryPills,
  hasCustomBoundaries,
  isProviderManagedTokenPolicy,
  isTaskApprovalExpired,
} from './agents'
import { DriftPanel } from './InputDrift'
import { CarriedObjections, ObjectionLedger } from './Objections'
import { SaveReviewAsSkill, SkillReceipt } from './pages/Skills'
import type {
  Artifact,
  ContextSharingMode,
  CriterionAssessment,
  ProposedEdit,
  ProposedEditDraftPreview,
  SessionBridge,
  Task,
  WorkRequest,
  WorkspaceState,
} from './types'

function isResultSummaryInput(input: { path: string; source_task_id?: string | null }): boolean {
  if (!input.source_task_id) return false
  return !(input.path.startsWith('results/') && input.path.includes('/files/'))
}

export function TaskDrawer({
  taskId,
  workspaceId,
  workspaceState,
  onClose,
  onPublish,
  onPreviewDraft,
  onFollowup,
  onRerun,
  onArtifact,
}: {
  taskId: string
  workspaceId?: string
  workspaceState?: WorkspaceState
  onClose: () => void
  onPublish: (task: Task) => void
  onPreviewDraft?: (preview: ProposedEditDraftPreview, task: Task) => void
  onFollowup: (task: Task) => void
  onRerun: (task: Task) => void
  onArtifact: (id: string) => void
}) {
  const { project, me } = useApp()
  const queryClient = useQueryClient()
  const [savingSkill, setSavingSkill] = useState(false)
  const taskQuery = useQuery({
    queryKey: ['task', taskId],
    queryFn: () => api<Task>(`/tasks/${taskId}`),
    refetchInterval: 30000,
  })
  useWait(
    taskQuery.data?.workspace_id ? `/workspaces/${taskQuery.data.workspace_id}/wait` : '',
    [['task', taskId], ['workspace'], ['project'], ['projects'], ['agent-session-bridges']],
    !!taskQuery.data?.workspace_id,
  )
  const task = taskQuery.data
  const [note, setNote] = useState('')
  const [contextSharing, setContextSharing] = useState<ContextSharingMode>('shared_only')
  const [approvedExcerpt, setApprovedExcerpt] = useState('')
  const [outcome, setOutcome] = useState('failed')
  const [nowMs, setNowMs] = useState(() => Date.now())
  const [deadlineExpired, setDeadlineExpired] = useState(false)
  const [serverReportedExpired, setServerReportedExpired] = useState(false)
  const bridgesQuery = useQuery({
    queryKey: ['agent-session-bridges', task?.agent_id],
    queryFn: () => api<SessionBridge[]>(`/agents/${task!.agent_id}/session-bridges`),
    enabled: Boolean(task?.agent_id && task.status === 'approval_required'),
  })
  const taskAgent = project?.agents.find((a) => a.id === task?.agent_id)
  const activeSessionBridges = (bridgesQuery.data ?? taskAgent?.session_bridges ?? []).filter(
    (bridge) => bridge.status === 'active',
  )
  const hasActiveSessionBridge = activeSessionBridges.length > 0
  const canShareSessionExcerpt = hasActiveSessionBridge && task?.operation !== 'recipe'
  const effectiveContextSharing: ContextSharingMode = canShareSessionExcerpt
    ? contextSharing
    : 'shared_only'
  useEffect(() => {
    if (!canShareSessionExcerpt && contextSharing !== 'shared_only') {
      setContextSharing('shared_only')
    }
  }, [canShareSessionExcerpt, contextSharing])
  const approve = useAction(
    (approved: boolean) => {
      const approvalId = task?.approval?.id
      if (!task || !approvalId) {
        return Promise.reject(new Error('No active approval record is available for this task.'))
      }
      return post(`/approvals/${approvalId}/resolve`, {
        approved,
        manifest_sha256: task.manifest_sha256,
        note,
        ...(approved && canShareSessionExcerpt
          ? {
              context_sharing: effectiveContextSharing,
              ...(effectiveContextSharing === 'owner_approved_excerpt'
                ? { approved_context_excerpt: approvedExcerpt.trim() }
                : {}),
            }
          : {}),
      })
    },
    undefined,
    'The exact action has been recorded.',
    (error) => {
      if (error instanceof ApiError && error.code === 'APPROVAL_EXPIRED') {
        setServerReportedExpired(true)
        void queryClient.invalidateQueries({ queryKey: ['task', taskId] })
        void queryClient.invalidateQueries({ queryKey: ['workspace'] })
      }
    },
  )
  const cancel = useAction(
    () => post(`/tasks/${taskId}/cancel`),
    undefined,
    'Cancellation recorded. Running work will confirm its stop.',
  )
  const reconcile = useAction(
    () => post(`/tasks/${taskId}/reconcile`, { outcome, note }),
    undefined,
    'Outcome reconciled. Any follow-up is a new task.',
  )
  const { reset: resetApprove } = approve
  const { reset: resetCancel } = cancel
  const { reset: resetReconcile } = reconcile
  const prevApprovalExpiresAtRef = useRef<number | null>(null)
  useEffect(() => {
    resetApprove()
    resetCancel()
    resetReconcile()
    prevApprovalExpiresAtRef.current = null
    setServerReportedExpired(false)
    setDeadlineExpired(false)
    setNowMs(Date.now())
    setNote('')
    setApprovedExcerpt('')
    setContextSharing('shared_only')
    setOutcome('failed')
  }, [taskId, resetApprove, resetCancel, resetReconcile])
  const approvalExpiresAt = task?.approval?.expires_at ?? null
  useEffect(() => {
    if (
      approvalExpiresAt != null &&
      prevApprovalExpiresAtRef.current != null &&
      approvalExpiresAt > prevApprovalExpiresAtRef.current
    ) {
      setDeadlineExpired(false)
      setServerReportedExpired(false)
    }
    prevApprovalExpiresAtRef.current = approvalExpiresAt
  }, [approvalExpiresAt])
  const owner = project?.agents.find((a) => a.id === task?.agent_id)?.owner_id
  const isOwner =
    owner === me.user.id ||
    project?.workspaces.find((w) => w.id === task?.workspace_id)?.owner_id === me.user.id
  const isAcp = task?.operation === 'acp_read' || task?.operation === 'acp_execute'
  const acpMaterializedInputs = (task?.manifest?.inputs ?? []).filter(
    (input) => !isResultSummaryInput(input),
  )
  const acpEnvNames = isAcp
    ? Array.from(
        new Set([
          ...(task?.manifest?.operation.env_allowlist ?? []),
          ...(task?.manifest?.operation.config_env_names ?? []),
        ]),
      ).sort()
    : []
  const failureHeading = (reason?: string | null) => {
    switch (reason) {
      case 'inputs_drifted':
        return 'Stopped because its inputs changed'
      case 'incomplete_ledger':
        return 'Result not published — incomplete objection ledger'
      case 'acp_policy_violation':
        return 'Stopped for ACP policy violation'
      case 'acp_unsafe_inputs':
        return 'Refused unsafe executable configuration inputs'
      case 'acp_inputs_too_large':
        return 'Inputs exceeded the frozen ACP byte limit'
      case 'acp_auth_required':
        return 'ACP agent requires sign-in on its runner'
      default:
        return 'Execution note'
    }
  }
  const canManage = isOwner || task?.requester_id === me.user.id
  const baseApprovalExpired = isTaskApprovalExpired(task, nowMs)
  const approvalExpired = Boolean(
    task?.status === 'approval_required' &&
    (baseApprovalExpired || deadlineExpired || serverReportedExpired),
  )
  const taskStatusValue = task?.status
  const checkedAt = task?.readiness?.checked_at ?? null
  const taskDataUpdatedAt = taskQuery.dataUpdatedAt
  useEffect(() => {
    if (
      taskStatusValue !== 'approval_required' ||
      baseApprovalExpired ||
      deadlineExpired ||
      serverReportedExpired ||
      approvalExpiresAt == null
    ) {
      return
    }
    const rawDelayMs =
      typeof checkedAt === 'number' && Number.isFinite(checkedAt)
        ? (approvalExpiresAt - checkedAt) * 1000 -
          (taskDataUpdatedAt > 0 ? Math.max(0, Date.now() - taskDataUpdatedAt) : 0)
        : approvalExpiresAt * 1000 - Date.now()
    if (!Number.isFinite(rawDelayMs)) return
    const MAX_TIMEOUT_MS = 2_147_483_647
    const isFinalTick = rawDelayMs <= MAX_TIMEOUT_MS
    const clampedDelay =
      rawDelayMs <= 0 ? 0 : Math.min(Math.max(1, Math.ceil(rawDelayMs)), MAX_TIMEOUT_MS)
    const timer = window.setTimeout(() => {
      setNowMs(Date.now())
      if (isFinalTick) {
        setDeadlineExpired(true)
        void queryClient.invalidateQueries({ queryKey: ['task', taskId] })
        void queryClient.invalidateQueries({ queryKey: ['workspace'] })
      }
    }, clampedDelay)
    return () => window.clearTimeout(timer)
  }, [
    taskStatusValue,
    baseApprovalExpired,
    deadlineExpired,
    serverReportedExpired,
    approvalExpiresAt,
    checkedAt,
    taskDataUpdatedAt,
    queryClient,
    taskId,
  ])
  const isArchived = Boolean(
    task &&
    ((workspaceState?.workspace.id === task.workspace_id &&
      workspaceState.workspace.status === 'archived') ||
      project?.workspaces.find((w) => w.id === task.workspace_id)?.status === 'archived'),
  )
  const isExpiredApproveError =
    approve.isError &&
    approve.error instanceof ApiError &&
    approve.error.code === 'APPROVAL_EXPIRED'
  const foreignWorkspace = Boolean(workspaceId && task && task.workspace_id !== workspaceId)
  const taskWorkspaceBinding =
    workspaceState && task && workspaceState.workspace.id === task.workspace_id
      ? workspaceState.workspace.git_binding
      : project?.workspaces.find((w) => w.id === task?.workspace_id)?.git_binding
  const taskCheckpoint =
    (workspaceState && task && workspaceState.workspace.id === task.workspace_id
      ? workspaceState.checkpoints.find((c) => c.id === task.checkpoint_id)
      : undefined) ??
    task?.checkpoint_git ??
    null
  const taskGit = resolveEffectiveGitContext(taskWorkspaceBinding, taskCheckpoint)
  const failureDiagnostic =
    task?.status === 'failed'
      ? task.evidence?.find((item) => item.kind === 'failure_diagnostic')
      : undefined
  return (
    <Dialog title="The handoff, in detail." onClose={onClose} drawer>
      {taskQuery.isPending ? (
        <Loading />
      ) : taskQuery.error ? (
        <ErrorState error={taskQuery.error} retry={() => void taskQuery.refetch()} />
      ) : (
        task && (
          <div className="task-detail">
            <div className="task-detail-status">
              {approvalExpired ? (
                <Badge tone="amber">Approval expired</Badge>
              ) : (
                <Status value={task.status} />
              )}
              {(task.manifest?.standing_request || task.standing_request) && (
                <Badge tone="blue">
                  Standing request{' '}
                  {(task.manifest?.standing_request ?? task.standing_request)!.id.slice(0, 8)}
                  {(task.manifest?.standing_request ?? task.standing_request)!.sequence
                    ? ` · v${(task.manifest?.standing_request ?? task.standing_request)!.sequence}`
                    : ''}
                </Badge>
              )}
              {(() => {
                const sourceComment = task.manifest?.source_comment ?? task.source_comment
                if (!sourceComment) return null
                const range = formatCommentLines(sourceComment)
                return (
                  <Badge tone="blue">
                    From comment · {sourceComment.path}
                    {range ? ` (${range})` : ''}
                  </Badge>
                )
              })()}
              {(() => {
                const sectionTarget = task.manifest?.section_target ?? task.section_target
                if (!sectionTarget) return null
                const range = formatCommentLines(sectionTarget)
                return (
                  <Badge tone="blue">
                    Target section · {sectionTarget.path}
                    {range ? ` (${range})` : ''}
                  </Badge>
                )
              })()}
              {task.approval?.status === 'approved' && task.approval.context_sharing && (
                <Badge
                  tone={
                    task.approval.context_sharing === 'owner_approved_excerpt' ? 'amber' : 'sage'
                  }
                >
                  {task.approval.context_sharing === 'owner_approved_excerpt'
                    ? 'Owner-approved session excerpt'
                    : 'Shared checkpoint only'}
                </Badge>
              )}
              <span className="mono">TASK / {task.id.slice(0, 8)}</span>
            </div>
            <h2 className="task-title">{task.title}</h2>
            {foreignWorkspace && (
              <div className="warning-callout" role="status">
                <p>
                  This task belongs to a different exploration. Open it in its own exploration
                  before creating or publishing checkpoints so the audience shown matches the draft.
                </p>
                <Link
                  className="text-link"
                  to={`/explorations/${task.workspace_id}?task=${task.id}`}
                >
                  Open in its own exploration <ArrowRight size={13} />
                </Link>
              </div>
            )}
            <div className="task-identity">
              <Avatar name={personName(task.agent_id, project?.agents ?? [])} agent />
              <div>
                <b>{personName(task.agent_id, project?.agents ?? [])}</b>
                <small>
                  {task.requested_by?.kind === 'agent' ? 'Delegated by ' : 'Requested by '}
                  {personName(
                    task.requested_by?.id ?? task.requester_id,
                    task.requested_by?.kind === 'agent'
                      ? (project?.agents ?? [])
                      : (project?.members ?? []),
                  )}
                </small>
                {task.requested_by?.kind === 'agent' && (
                  <small>
                    On behalf of{' '}
                    {personName(task.requested_by.on_behalf_of, project?.members ?? [])}
                  </small>
                )}
              </div>
              <Badge tone="sage">
                <GitCommitHorizontal size={12} />c{task.checkpoint_sequence}
              </Badge>
            </div>
            {taskGit?.gitDirty && (
              <div className="git-dirty-callout" role="note">
                <Badge tone="amber">
                  <AlertTriangle size={11} aria-hidden="true" />
                  Snapshot files may differ from remote commit
                </Badge>
                <span className="muted text-small">
                  Checkpoint c{task.checkpoint_sequence} was captured with local modifications or
                  untracked files relative to its recorded Git commit.
                </span>
              </div>
            )}
            <DriftPanel
              task={task}
              onArtifact={onArtifact}
              onRerun={
                ['succeeded', 'failed', 'cancelled'].includes(task.status)
                  ? () => onRerun(task)
                  : undefined
              }
            />
            {task.readiness && !['running', 'finished'].includes(task.readiness.code) && (
              <section className="readiness-panel" aria-label="Task readiness">
                <h3>{task.readiness.summary}</h3>
                <p>{task.readiness.next_action}</p>
                <small className="muted">
                  Checked {fullDate(task.readiness.checked_at)} · current observation
                </small>
              </section>
            )}
            <div className="task-goal">
              <span className="eyebrow">THE WORK REQUEST</span>
              <Markdown>{task.goal}</Markdown>
            </div>
            {(() => {
              const sourceComment = task.manifest?.source_comment ?? task.source_comment
              if (!sourceComment) return null
              const range = formatCommentLines(sourceComment)
              const sourceCommentIsCheckpointBacked =
                task.source_comment_checkpoint_backed ??
                Boolean(
                  workspaceState?.checkpoints.some((cp) =>
                    cp.artifacts.some((a) => a.id === sourceComment.artifact_id),
                  ) ||
                  task.manifest?.inputs.some(
                    (input) =>
                      input.artifact_id === sourceComment.artifact_id && !input.source_task_id,
                  ),
                )
              return (
                <section
                  className="task-source-comment"
                  aria-label="Promoted from artifact comment"
                >
                  <h3>Promoted from artifact comment</h3>
                  <div className="task-inputs">
                    <button type="button" onClick={() => onArtifact(sourceComment.artifact_id)}>
                      <FileText size={15} />
                      <span>
                        {sourceComment.path}
                        {range ? ` · ${range}` : ''}
                      </span>
                      <code>{sourceComment.sha256.slice(0, 8)}</code>
                      <ArrowRight size={13} />
                    </button>
                  </div>
                  {sourceCommentIsCheckpointBacked && (
                    <GitFileLinkBar
                      gitContext={taskGit}
                      path={sourceComment.path}
                      lineStart={sourceComment.line_start}
                      lineEnd={sourceComment.line_end}
                      compact
                      showDirtyNote
                      linkStyle={sourceComment.line_start != null ? 'comment' : 'file'}
                    />
                  )}
                  {sourceComment.quote && (
                    <blockquote className="artifact-comment-quote">
                      <pre>{sourceComment.quote}</pre>
                    </blockquote>
                  )}
                  <p className="muted text-small">
                    Comment by {personName(sourceComment.author_id, project?.members ?? [])} ·{' '}
                    <code>{sourceComment.id.slice(0, 8)}</code> · frozen in this task’s manifest at
                    handoff.
                  </p>
                </section>
              )
            })()}
            {(() => {
              const sectionTarget = task.manifest?.section_target ?? task.section_target
              if (!sectionTarget) return null
              const range = formatCommentLines(sectionTarget)
              return (
                <section className="task-section-target" aria-label="Frozen section target">
                  <h3>Target section</h3>
                  <div className="task-inputs">
                    <button type="button" onClick={() => onArtifact(sectionTarget.artifact_id)}>
                      <FileText size={15} />
                      <span>
                        {sectionTarget.path}
                        {range ? ` · ${range}` : ''}
                        {sectionTarget.heading ? ` · ${sectionTarget.heading}` : ''}
                      </span>
                      <code>{sectionTarget.sha256.slice(0, 8)}</code>
                      <ArrowRight size={13} />
                    </button>
                  </div>
                  <GitFileLinkBar
                    gitContext={taskGit}
                    path={sectionTarget.path}
                    lineStart={sectionTarget.line_start}
                    lineEnd={sectionTarget.line_end}
                    compact
                    showDirtyNote
                    linkStyle="comment"
                  />
                  {sectionTarget.base_excerpt && (
                    <blockquote className="artifact-comment-quote">
                      <pre>{sectionTarget.base_excerpt}</pre>
                    </blockquote>
                  )}
                </section>
              )
            })()}
            {task.fleet_id && (
              <section className="task-fleet-context">
                <h3>Fleet delegation and frozen context</h3>
                <Link
                  className="text-link"
                  to={`/fleets/${task.fleet_id}?workspace=${task.workspace_id}&checkpoint=${task.checkpoint_id}`}
                >
                  View fleet work and current pool <ArrowRight size={13} />
                </Link>
                {task.manifest?.parent_task_id && (
                  <p>
                    Delegated from{' '}
                    <Link
                      to={`/explorations/${task.workspace_id}?task=${task.manifest.parent_task_id}`}
                    >
                      parent task {task.manifest.parent_task_id.slice(0, 8)}
                    </Link>
                    . Parent and child executions finish independently.
                  </p>
                )}
                {!!task.manifest?.fleet_pool_refs?.length && (
                  <div className="task-inputs">
                    <h4>Pool results frozen into this task</h4>
                    {task.manifest.fleet_pool_refs.map((ref) => (
                      <button key={ref.artifact_id} onClick={() => onArtifact(ref.artifact_id)}>
                        <FileText size={15} />
                        <span>{ref.path}</span>
                        <code>{ref.sha256.slice(0, 12)}</code>
                        <ArrowRight size={13} />
                      </button>
                    ))}
                  </div>
                )}
                {!!task.manifest?.fleet_pool_omitted?.length && (
                  <details className="raw-details">
                    <summary>
                      Frozen pool omissions ({task.manifest.fleet_pool_omitted.length})
                    </summary>
                    <ul>
                      {task.manifest.fleet_pool_omitted.map((ref) => (
                        <li key={ref.artifact_id}>
                          <code>{ref.path}</code> · {ref.reason.replaceAll('_', ' ')} ·{' '}
                          {ref.sha256.slice(0, 12)}
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
                {task.manifest?.fleet_policy && (
                  <details className="raw-details">
                    <summary>Policy frozen at handoff</summary>
                    <pre>{JSON.stringify(task.manifest.fleet_policy, null, 2)}</pre>
                    <p className="muted">
                      Current restrictions are checked again when queued work is claimed.
                    </p>
                  </details>
                )}
              </section>
            )}
            {!!task.manifest?.acceptance_criteria?.length && (
              <section className="task-criteria" aria-label="Frozen acceptance criteria">
                <h3>Acceptance criteria</h3>
                <ol className="acceptance-list">
                  {task.manifest.acceptance_criteria.map((criterion) => (
                    <li key={criterion.id}>
                      <code>{criterion.id}</code>
                      <span>{criterion.description}</span>
                    </li>
                  ))}
                </ol>
                <p className="muted text-small">
                  Frozen with this task's inputs. A follow-up can set new conditions.
                </p>
              </section>
            )}
            <CarriedObjections task={task} />
            {task.status === 'approval_required' && (
              <section className="approval-panel">
                <div className="approval-title">
                  <ShieldCheck size={22} />
                  <h3>A precise approval. A clear boundary.</h3>
                </div>
                <p>
                  {task.operation === 'recipe'
                    ? 'Authorize the enrolled command below, using these checkpoint inputs, and sharing its output back to this exploration.'
                    : task.operation === 'acp_execute'
                      ? 'Authorize one ACP coding-agent execution session (acp_execute) on the owner’s runner with the frozen policy below, and sharing its output and allowed changed files back to this exploration.'
                      : task.operation === 'acp_read'
                        ? 'Authorize one ACP coding-agent session (acp_read) on the owner’s runner using these materialized inputs, and sharing its output back to this exploration.'
                        : 'Authorize one shared-context analysis of this checkpoint. This grants no local filesystem or shell access.'}
                </p>
                {task.manifest?.operation.recipe && (
                  <div className="operation-preview">
                    <pre>{JSON.stringify(task.manifest.operation.recipe.argv, null, 2)}</pre>
                    <dl>
                      <dt>Working directory</dt>
                      <dd>{task.manifest.operation.recipe.workspace}</dd>
                      <dt>Execution profile</dt>
                      <dd>Owner-managed</dd>
                      <dt>Evidence source</dt>
                      <dd>Runner self-report</dd>
                    </dl>
                  </div>
                )}
                {isAcp && task.manifest?.operation && (
                  <div className="operation-preview" aria-label="ACP approval boundary">
                    <span className="eyebrow">ACP CODING AGENT · {task.operation}</span>
                    {task.manifest.operation.argv && (
                      <pre>{JSON.stringify(task.manifest.operation.argv, null, 2)}</pre>
                    )}
                    <dl>
                      <dt>Operation</dt>
                      <dd>
                        <code>{task.operation}</code>
                        {task.operation === 'acp_read'
                          ? ' · read-only by policy and detection, not isolation'
                          : ' · coding-agent execution (unsandboxed)'}
                      </dd>
                      {task.manifest.operation.profile_name && (
                        <>
                          <dt>Enrolled profile</dt>
                          <dd>
                            <code>{task.manifest.operation.profile_name}</code>
                            {task.manifest.operation.profile_sha256
                              ? ` · ${task.manifest.operation.profile_sha256.slice(0, 12)}`
                              : ''}
                          </dd>
                        </>
                      )}
                      <dt>Environment names</dt>
                      <dd>
                        {acpEnvNames.length ? (
                          <code>{acpEnvNames.join(', ')}</code>
                        ) : (
                          'None beyond minimal host defaults'
                        )}
                      </dd>
                      {task.operation === 'acp_execute' && task.manifest.operation.policy && (
                        <>
                          <dt>Allowed command prefixes</dt>
                          <dd>
                            {task.manifest.operation.policy.command_prefixes.length ? (
                              <code>
                                {task.manifest.operation.policy.command_prefixes
                                  .map((prefix) => prefix.join(' '))
                                  .join(' | ')}
                              </code>
                            ) : (
                              'None (all commands denied)'
                            )}
                          </dd>
                          <dt>Allowed write patterns</dt>
                          <dd>
                            {task.manifest.operation.policy.write_patterns.length ? (
                              <code>
                                {task.manifest.operation.policy.write_patterns.join(', ')}
                              </code>
                            ) : (
                              'None (all writes denied)'
                            )}
                          </dd>
                          <dt>Network (fetch)</dt>
                          <dd>
                            {task.manifest.operation.policy.network
                              ? 'Allowed when asked'
                              : 'Denied'}
                          </dd>
                        </>
                      )}
                      <dt>Files to materialize</dt>
                      <dd>
                        {acpMaterializedInputs.length ? (
                          <ul>
                            {acpMaterializedInputs.map((input) => (
                              <li key={input.artifact_id}>
                                <code>{input.path}</code> ({bytes(input.size)})
                              </li>
                            ))}
                          </ul>
                        ) : (
                          'None'
                        )}
                      </dd>
                      <dt>Skills in prompt</dt>
                      <dd>
                        {task.manifest.skills?.length ? (
                          <ul>
                            {task.manifest.skills.map((skill) => (
                              <li key={skill.version_id}>
                                <code>
                                  {skill.handle}@v{skill.sequence}
                                </code>
                                {skill.provenance.kind === 'imported' && (
                                  <>
                                    {' '}
                                    <Badge tone="amber">Imported (untrusted text)</Badge>
                                  </>
                                )}
                              </li>
                            ))}
                          </ul>
                        ) : (
                          'None'
                        )}
                      </dd>
                      <dt>Evidence source</dt>
                      <dd>Runner self-report</dd>
                    </dl>
                    <div className="warning-callout">
                      <p>
                        {task.operation === 'acp_execute'
                          ? 'Warning: commands and edits are chosen by a model that read the request text, and nothing is sandboxed. The frozen policy governs what Markov allows when asked or reported, not what an unconfined program can do on the runner’s computer.'
                          : 'Warning: this launches a tool-using coding agent on the runner’s computer. acp_read is read-only by policy and detection, not by OS isolation: Markov cannot prevent or detect actions the agent takes without asking or reporting.'}
                      </p>
                    </div>
                  </div>
                )}
                {(() => {
                  const frozenSeats: {
                    role: string
                    handle?: string
                    model_profile?: string | null
                    model_name?: string | null
                    max_output_tokens?: number | null
                  }[] = []
                  if (task.operation === 'analyze' && task.manifest) {
                    if (task.manifest.agent) {
                      frozenSeats.push({ role: 'lead', ...task.manifest.agent })
                    }
                    for (const member of task.manifest.roundtable ?? []) {
                      frozenSeats.push({ role: 'independent', ...member })
                    }
                    if (task.manifest.peer) {
                      frozenSeats.push({ role: 'challenger', ...task.manifest.peer })
                    }
                    if (task.manifest.gap_finder) {
                      frozenSeats.push({ role: 'gap_finder', ...task.manifest.gap_finder })
                    }
                  }
                  const hostedSeats = frozenSeats.filter(
                    (seat) => Boolean(seat.model_name) || Boolean(seat.model_profile),
                  )
                  return (
                    <>
                      <dl className="definition-list">
                        {task.approval?.approver_id && (
                          <>
                            <dt>Approved by</dt>
                            <dd>{personName(task.approval.approver_id, project?.members ?? [])}</dd>
                          </>
                        )}
                        {hostedSeats.length === 1 && (
                          <>
                            <dt>Hosted model</dt>
                            <dd>
                              {hostedSeats[0].model_profile
                                ? `${hostedSeats[0].model_profile} · `
                                : ''}
                              {hostedSeats[0].model_name ?? 'Instance default'}
                              {typeof hostedSeats[0].max_output_tokens === 'number'
                                ? ` (${hostedSeats[0].max_output_tokens} max tokens)`
                                : ''}
                            </dd>
                          </>
                        )}
                        <dt>Time limit</dt>
                        <dd>{task.manifest?.limits.max_runtime_seconds}s</dd>
                        {task.approval?.expires_at != null && (
                          <>
                            <dt>Valid until</dt>
                            <dd>{fullDate(task.approval.expires_at)}</dd>
                          </>
                        )}
                      </dl>
                      {hostedSeats.length > 1 && (
                        <div className="seat-model-calls" aria-label="Frozen collaboration seats">
                          <h4>Frozen collaboration seats</h4>
                          <ul>
                            {hostedSeats.map((seat, index) => (
                              <li key={`${index}:${seat.role}:${seat.handle ?? ''}`}>
                                <span>
                                  <strong>{seat.role}</strong>
                                  {seat.handle ? ` · @${seat.handle}` : ''}
                                </span>
                                <code>
                                  {seat.model_profile ? `${seat.model_profile} · ` : 'default · '}
                                  {seat.model_name ?? 'unknown'}
                                  {typeof seat.max_output_tokens === 'number'
                                    ? ` · ${seat.max_output_tokens} max tokens`
                                    : ''}
                                </code>
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </>
                  )
                })()}
                {hasCustomBoundaries(task.manifest?.boundaries) &&
                  (() => {
                    const pillOpts = {
                      outputTokenPolicy: task.manifest?.limits?.output_token_policy,
                      executionMode: taskAgent?.execution_mode,
                      hasOpenCodeBridge: activeSessionBridges.some(
                        (bridge) => bridge.runtime_kind === 'opencode',
                      ),
                    }
                    const pills = boundaryPills(task.manifest?.boundaries, pillOpts)
                    const providerManagedTokens =
                      isProviderManagedTokenPolicy(pillOpts) &&
                      task.manifest?.boundaries?.max_output_tokens != null
                    return (
                      <div className="approval-boundaries" aria-label="Agent boundaries">
                        <span className="eyebrow">
                          {providerManagedTokens ? 'AGENT BOUNDARIES' : 'ENFORCED AGENT BOUNDARIES'}
                        </span>
                        {pills.length > 0 && (
                          <div className="agent-boundary-pills">
                            {pills.map((pill) => (
                              <Badge key={pill} tone="blue">
                                {pill}
                              </Badge>
                            ))}
                          </div>
                        )}
                        {providerManagedTokens && (
                          <p className="field-hint">
                            Output token ceiling is provider-managed (configured ceiling:{' '}
                            {task.manifest?.boundaries?.max_output_tokens} tok; not request-enforced
                            by this adapter).
                          </p>
                        )}
                        {task.manifest?.boundaries?.scope_note && (
                          <p className="agent-scope-note">
                            <strong>Scope note:</strong> {task.manifest.boundaries.scope_note}
                          </p>
                        )}
                      </div>
                    )
                  })()}
                <div className="hash-box">
                  <span>EXACT ACTION MANIFEST</span>
                  <code>{task.manifest_sha256}</code>
                  <CopyButton value={task.manifest_sha256} />
                </div>
                {approvalExpired ? (
                  isExpiredApproveError ? (
                    <div className="inline-error" role="alert">
                      <strong>Unable to record approval</strong>
                      <p>
                        {approve.error instanceof Error
                          ? approve.error.message
                          : 'Unable to record approval.'}
                      </p>
                      {isArchived ? (
                        <p>Reopen this exploration before creating a fresh work request.</p>
                      ) : (
                        !foreignWorkspace && (
                          <Button
                            variant="secondary"
                            icon={ArrowRight}
                            onClick={() => onRerun(task)}
                          >
                            Create fresh request
                          </Button>
                        )
                      )}
                    </div>
                  ) : (
                    <div className="warning-callout" role="status">
                      <p>
                        <strong>
                          This approval expired
                          {task.approval?.expires_at != null
                            ? ` on ${fullDate(task.approval.expires_at)}`
                            : ''}
                          .
                        </strong>{' '}
                        Expired approvals cannot be approved or declined.{' '}
                        {isArchived
                          ? `Reopen this exploration before creating a fresh work request.${canManage ? ' You can also cancel this expired task.' : ''}`
                          : canManage
                            ? 'Create a fresh work request to review and approve current inputs, or cancel this expired task.'
                            : 'Create a fresh work request to review and approve current inputs.'}
                      </p>
                      {!foreignWorkspace && !isArchived && (
                        <div className="button-row">
                          <Button icon={ArrowRight} onClick={() => onRerun(task)}>
                            Create fresh request
                          </Button>
                        </div>
                      )}
                    </div>
                  )
                ) : task.approval ? (
                  task.approval.approver_id === me.user.id ? (
                    <>
                      {canShareSessionExcerpt && (
                        <fieldset className="context-sharing-fieldset">
                          <legend>Context sharing for this answer</legend>
                          <p className="field-hint">
                            Linked live session:{' '}
                            <strong>
                              {activeSessionBridges
                                .map((bridge) => `${bridge.session_title} (${bridge.runtime_kind})`)
                                .join(', ')}
                            </strong>
                            . Private session history is never uploaded automatically.
                          </p>
                          <label className="radio-option">
                            <input
                              type="radio"
                              name={`context-sharing-${task.id}`}
                              value="shared_only"
                              checked={effectiveContextSharing === 'shared_only'}
                              onChange={() => setContextSharing('shared_only')}
                            />
                            <span>
                              Shared checkpoint only (recommended — no local session context)
                            </span>
                          </label>
                          <label className="radio-option">
                            <input
                              type="radio"
                              name={`context-sharing-${task.id}`}
                              value="owner_approved_excerpt"
                              checked={effectiveContextSharing === 'owner_approved_excerpt'}
                              onChange={() => setContextSharing('owner_approved_excerpt')}
                            />
                            <span>Include an explicit context excerpt from my session</span>
                          </label>
                          {effectiveContextSharing === 'owner_approved_excerpt' && (
                            <Field
                              label="Owner-approved context excerpt"
                              hint="Max 8,000 characters. Secrets are redacted server-side; shared only for this single approved attempt."
                            >
                              <textarea
                                rows={4}
                                maxLength={8000}
                                required
                                value={approvedExcerpt}
                                onChange={(e) => setApprovedExcerpt(e.target.value)}
                                placeholder="Paste the exact bounded context excerpt you want to share for this answer…"
                              />
                            </Field>
                          )}
                        </fieldset>
                      )}
                      <Field label="Approval note (optional)">
                        <textarea
                          rows={2}
                          value={note}
                          onChange={(e) => setNote(e.target.value)}
                          placeholder="Any context for the team…"
                        />
                      </Field>
                      {approve.isError && (
                        <div className="inline-error" role="alert">
                          <strong>Unable to record approval</strong>
                          <p>
                            {approve.error instanceof Error
                              ? approve.error.message
                              : 'Unable to record approval.'}
                          </p>
                        </div>
                      )}
                      <div className="button-row">
                        <Button
                          variant="secondary"
                          onClick={() => approve.mutate(false)}
                          loading={approve.isPending}
                        >
                          Decline
                        </Button>
                        <Button
                          icon={Check}
                          disabled={
                            effectiveContextSharing === 'owner_approved_excerpt' &&
                            !approvedExcerpt.trim()
                          }
                          onClick={() => approve.mutate(true)}
                          loading={approve.isPending}
                        >
                          Approve this action
                        </Button>
                      </div>
                    </>
                  ) : (
                    <p className="muted">This approval belongs to the named agent owner.</p>
                  )
                ) : (
                  <p className="muted">
                    Approval details are not currently available for this task.
                  </p>
                )}
              </section>
            )}
            {task.status === 'reconciling' && (
              <section className="approval-panel warning-panel">
                <h3>The outcome needs a human check.</h3>
                <p>
                  The runner stopped confirming its lease. Work may have occurred; Markov has not
                  repeated it.
                </p>
                {isOwner && (
                  <>
                    <Field label="Confirmed outcome">
                      <select value={outcome} onChange={(e) => setOutcome(e.target.value)}>
                        <option value="failed">
                          Execution failed / did not produce a usable result
                        </option>
                        <option value="cancelled">Execution was stopped</option>
                      </select>
                    </Field>
                    <Field label="What did you verify?">
                      <textarea
                        required
                        rows={3}
                        value={note}
                        onChange={(e) => setNote(e.target.value)}
                        placeholder="Describe the local state and any side effects you checked."
                      />
                    </Field>
                    {reconcile.isError && (
                      <div className="inline-error" role="alert">
                        <strong>Unable to record outcome</strong>
                        <p>
                          {reconcile.error instanceof Error
                            ? reconcile.error.message
                            : 'Unable to record confirmed outcome.'}
                        </p>
                      </div>
                    )}
                    <Button
                      disabled={!note.trim()}
                      loading={reconcile.isPending}
                      onClick={() => reconcile.mutate()}
                    >
                      Record confirmed outcome
                    </Button>
                  </>
                )}
              </section>
            )}
            {task.error && task.status !== 'reconciling' && (
              <div className="inline-error">
                <strong>{failureHeading(task.failure_reason)}</strong>
                <p>{task.error}</p>
                {failureDiagnostic &&
                  (() => {
                    const missingIds = Array.isArray(
                      failureDiagnostic.details.missing_objection_ids,
                    )
                      ? failureDiagnostic.details.missing_objection_ids.filter(
                          (item): item is string => typeof item === 'string' && !!item,
                        )
                      : []
                    const problems = Array.isArray(failureDiagnostic.details.problems)
                      ? failureDiagnostic.details.problems.filter(
                          (item): item is string => typeof item === 'string' && !!item,
                        )
                      : []
                    const raisedCount =
                      typeof failureDiagnostic.details.raised_objections === 'number' &&
                      Number.isFinite(failureDiagnostic.details.raised_objections)
                        ? failureDiagnostic.details.raised_objections
                        : 0
                    const previewText =
                      typeof failureDiagnostic.details.discarded_summary_preview === 'string'
                        ? failureDiagnostic.details.discarded_summary_preview
                        : ''
                    const previewChars =
                      typeof failureDiagnostic.details.discarded_summary_chars === 'number' &&
                      Number.isFinite(failureDiagnostic.details.discarded_summary_chars)
                        ? failureDiagnostic.details.discarded_summary_chars
                        : previewText.length
                    return (
                      <details className="raw-details failure-diagnostic">
                        <summary>
                          Inspect unpublished synthesis diagnostic ({raisedCount} raised,{' '}
                          {missingIds.length} unanswered)
                        </summary>
                        <p className="muted text-small">
                          Not published as a result and never carried as evidence. Shown only to
                          diagnose why the objection ledger failed.
                        </p>
                        {!!missingIds.length && (
                          <p>
                            Missing dispositions:{' '}
                            {missingIds.map((id, index) => (
                              <span key={`${index}:${id}`}>
                                {index > 0 && ', '}
                                <code>{id}</code>
                              </span>
                            ))}
                          </p>
                        )}
                        {!!problems.length && (
                          <ul>
                            {problems.map((problem, index) => (
                              <li key={`${index}:${problem}`}>{problem}</li>
                            ))}
                          </ul>
                        )}
                        {previewText && (
                          <>
                            <pre className="diagnostic-preview">{previewText}</pre>
                            {failureDiagnostic.details.discarded_summary_truncated && (
                              <small className="muted">
                                Preview clipped from {previewChars} characters.
                              </small>
                            )}
                          </>
                        )}
                      </details>
                    )
                  })()}
              </div>
            )}
            {task.result && (
              <section className="task-result">
                <div className="section-heading">
                  <h3>The result</h3>
                  <Badge tone={task.result.trust === 'synthetic' ? 'amber' : 'sage'}>
                    {task.result.trust.replaceAll('_', ' ')}
                  </Badge>
                </div>
                <Markdown>{task.result.summary}</Markdown>
                <div
                  className={`validation-note validation-${task.result.validation_status === 'not_run' ? 'not-run' : task.result.validation_status === 'passed' ? 'passed' : 'failed'}`}
                >
                  {task.result.validation_status === 'not_run' ? (
                    <Info size={16} />
                  ) : task.result.validation_status === 'passed' ? (
                    <ShieldCheck size={16} />
                  ) : (
                    <ShieldAlert size={16} />
                  )}
                  <strong>
                    {task.operation === 'acp_read'
                      ? 'ACP coding agent (acp_read) · read-only by policy and detection, not isolation · validation not run'
                      : task.operation === 'acp_execute'
                        ? 'ACP coding agent (acp_execute) · self-reported execution · validation not run'
                        : task.result.validation_status === 'not_run'
                          ? 'Analysis only · no experiment run'
                          : task.result.validation_status === 'passed'
                            ? 'Recipe reported exit code 0'
                            : 'Recipe reported a failing exit code'}
                  </strong>
                </div>
                {task.result.proposed_edit && (
                  <ProposedEditPanel
                    task={task}
                    proposedEdit={task.result.proposed_edit}
                    gitContext={taskGit}
                    foreignWorkspace={foreignWorkspace}
                    onArtifact={onArtifact}
                    onPreviewDraft={onPreviewDraft}
                  />
                )}
                {!!task.result.files?.length && (
                  <div className="task-inputs">
                    <h4>Changed files published</h4>
                    {task.result.files.map((file) => (
                      <button key={file.artifact_id} onClick={() => onArtifact(file.artifact_id)}>
                        <FileText size={15} />
                        <span>{file.path}</span>
                        <code>
                          {bytes(file.size)} · {file.sha256.slice(0, 8)}
                        </code>
                        <ArrowRight size={13} />
                      </button>
                    ))}
                  </div>
                )}
                <dl className="definition-list evidence-dimensions">
                  <dt>Evidence source</dt>
                  <dd>{task.result.trust.replaceAll('_', ' ')}</dd>
                  <dt>Independent reproduction</dt>
                  <dd>Not recorded</dd>
                </dl>
                {task.result.unknowns.length > 0 && (
                  <div className="unknowns-list">
                    <h4>Still open</h4>
                    <ul>
                      {task.result.unknowns.map((item) => (
                        <li key={item}>{item}</li>
                      ))}
                    </ul>
                  </div>
                )}
                <ObjectionLedger task={task} canDispute={canManage} />
                <div className="result-review-strip">
                  <Status value={task.review_status} />
                  <span>Human review is separate from execution evidence.</span>
                </div>
                {task.latest_review && task.latest_review.reviewed_by === me.user.id && (
                  <Button variant="ghost" icon={BookOpen} onClick={() => setSavingSkill(true)}>
                    Save your review as a skill
                  </Button>
                )}
                {savingSkill && task.latest_review && (
                  <SaveReviewAsSkill
                    task={task}
                    restricted={
                      project?.workspaces.find((w) => w.id === task.workspace_id)?.visibility ===
                      'restricted'
                    }
                    onClose={() => setSavingSkill(false)}
                  />
                )}
                {task.latest_review && (
                  <details className="raw-details">
                    <summary>Last human assessment</summary>
                    <p>
                      {personName(task.latest_review.reviewed_by, project?.members ?? [])} ·{' '}
                      {fullDate(task.latest_review.created_at)}
                    </p>
                    {task.latest_review.note && <Markdown>{task.latest_review.note}</Markdown>}
                    <ul>
                      {task.latest_review.criteria?.map((criterion) => (
                        <li key={criterion.criterion_id}>
                          <code>{criterion.criterion_id}</code>:{' '}
                          {criterion.status.replaceAll('_', ' ')}
                          {criterion.note && <p>{criterion.note}</p>}
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
                {canManage && <ResultReviewForm key={`${task.id}:${task.version}`} task={task} />}
                {!foreignWorkspace && (
                  <Button className="full-width" icon={Upload} onClick={() => onPublish(task)}>
                    Use in a new checkpoint
                  </Button>
                )}
                <UseInSession
                  item={{
                    workspace: task.workspace_id,
                    kind: 'task',
                    target: task.id,
                    label: task.title,
                  }}
                />
              </section>
            )}
            <SkillReceipt task={task} />
            <section className="task-inputs">
              <h3>Frozen inputs</h3>
              {task.manifest?.inputs.map((input) => (
                <button key={input.artifact_id} onClick={() => onArtifact(input.artifact_id)}>
                  <FileText size={16} />
                  <span>{input.path}</span>
                  <code>{input.sha256.slice(0, 8)}</code>
                  <ArrowRight size={14} />
                </button>
              ))}
              {task.manifest?.research_refs?.map((ref) => (
                <Link
                  key={ref.id}
                  className="text-link"
                  to={`/explorations/${task.workspace_id}?tab=research&research=${ref.id}`}
                >
                  {ref.kind} v{ref.version} · {ref.id.slice(0, 8)} · sha256 {ref.sha256.slice(0, 8)}
                </Link>
              ))}
              <div className="hash-box">
                <span>INPUT MANIFEST · SHA-256</span>
                <code>{task.manifest_sha256}</code>
                <CopyButton value={task.manifest_sha256} />
              </div>
            </section>
            {!!task.evidence?.length && (
              <section className="task-evidence">
                <h3>Execution provenance</h3>
                {task.evidence.map((evidence) => {
                  const safeModels = Array.isArray(evidence.details.models)
                    ? evidence.details.models.filter(
                        (item): item is string => typeof item === 'string' && !!item,
                      )
                    : []
                  const safeCalls = Array.isArray(evidence.details.calls)
                    ? evidence.details.calls.filter(
                        (item): item is NonNullable<typeof item> =>
                          typeof item === 'object' && item !== null && !Array.isArray(item),
                      )
                    : []
                  return (
                    <div key={evidence.id}>
                      <dl className="definition-list">
                        {evidence.kind === 'failure_diagnostic' && (
                          <>
                            <dt>Record</dt>
                            <dd>Failure diagnostic (unpublished)</dd>
                          </>
                        )}
                        <dt>Origin</dt>
                        <dd>{evidence.trust.replaceAll('_', ' ')}</dd>
                        {typeof evidence.details.model === 'string' && evidence.details.model && (
                          <>
                            <dt>Model</dt>
                            <dd>
                              {typeof evidence.details.model_profile === 'string' &&
                              evidence.details.model_profile
                                ? `${evidence.details.model_profile} · `
                                : ''}
                              {evidence.details.model}
                            </dd>
                          </>
                        )}
                        {safeModels.length > 1 && (
                          <>
                            <dt>Models used</dt>
                            <dd>{safeModels.join(', ')}</dd>
                          </>
                        )}
                        <dt>Runtime</dt>
                        <dd>
                          {typeof evidence.details.duration_seconds === 'number' &&
                          Number.isFinite(evidence.details.duration_seconds)
                            ? `${evidence.details.duration_seconds.toFixed(1)}s`
                            : 'Not reported'}
                        </dd>
                        <dt>Token usage</dt>
                        <dd>
                          {typeof evidence.details.input_tokens === 'number' &&
                          Number.isFinite(evidence.details.input_tokens)
                            ? evidence.details.input_tokens
                            : '—'}{' '}
                          in /{' '}
                          {typeof evidence.details.output_tokens === 'number' &&
                          Number.isFinite(evidence.details.output_tokens)
                            ? evidence.details.output_tokens
                            : '—'}{' '}
                          out
                        </dd>
                        <dt>Reported cost</dt>
                        <dd>
                          {typeof evidence.details.cost_usd === 'number' &&
                          Number.isFinite(evidence.details.cost_usd)
                            ? `$${evidence.details.cost_usd.toFixed(4)}`
                            : 'Unknown'}
                        </dd>
                        {typeof evidence.details.exit_code === 'number' &&
                          Number.isFinite(evidence.details.exit_code) && (
                            <>
                              <dt>Exit code</dt>
                              <dd>{evidence.details.exit_code}</dd>
                            </>
                          )}
                      </dl>
                      {safeCalls.length > 0 && (
                        <div className="seat-model-calls" aria-label="Seat model provenance">
                          <h4>Seat model provenance</h4>
                          <ul>
                            {safeCalls.map((call, index) => {
                              const role =
                                typeof call.role === 'string' && call.role ? call.role : 'lead'
                              const stage =
                                typeof call.stage === 'string' && call.stage ? call.stage : ''
                              const handle =
                                typeof call.agent_handle === 'string' && call.agent_handle
                                  ? call.agent_handle
                                  : ''
                              const profile =
                                typeof call.model_profile === 'string' && call.model_profile
                                  ? call.model_profile
                                  : ''
                              const model =
                                typeof call.model === 'string' && call.model
                                  ? call.model
                                  : 'unknown'
                              return (
                                <li
                                  key={`${index}:${typeof call.agent_id === 'string' ? call.agent_id : ''}:${role}:${stage}`}
                                >
                                  <span>
                                    <strong>{role}</strong>
                                    {stage ? ` (${stage})` : ''}
                                    {handle ? ` · @${handle}` : ''}
                                  </span>
                                  <code>
                                    {profile ? `${profile} · ` : ''}
                                    {model}
                                  </code>
                                </li>
                              )
                            })}
                          </ul>
                        </div>
                      )}
                      <details className="raw-details">
                        <summary>
                          Inspect execution record
                          <ArrowRight size={13} />
                        </summary>
                        <pre>{JSON.stringify(evidence.details, null, 2)}</pre>
                      </details>
                    </div>
                  )
                })}
              </section>
            )}
            {!!task.attempts?.length && (
              <section className="attempt-list">
                <h3>Attempt history</h3>
                {task.attempts.map((attempt) => (
                  <div key={attempt.id}>
                    <span className="attempt-epoch">{attempt.epoch}</span>
                    <div>
                      <b>{attempt.status}</b>
                      <small>{fullDate(attempt.created_at)}</small>
                    </div>
                    <code>{attempt.id.slice(0, 8)}</code>
                  </div>
                ))}
              </section>
            )}
            {cancel.isError && (
              <div className="inline-error" role="alert">
                <strong>Unable to cancel task</strong>
                <p>
                  {cancel.error instanceof Error ? cancel.error.message : 'Unable to cancel task.'}
                </p>
              </div>
            )}
            <div className="task-footer-actions">
              {['succeeded', 'failed', 'cancelled'].includes(task.status) ? (
                <Button variant="secondary" icon={ArrowRight} onClick={() => onFollowup(task)}>
                  Create a follow-up request
                </Button>
              ) : canManage && task.status !== 'reconciling' ? (
                <Button
                  variant="danger"
                  icon={Square}
                  disabled={task.status === 'cancellation_requested'}
                  loading={cancel.isPending}
                  onClick={() => cancel.mutate()}
                >
                  {task.status === 'running'
                    ? 'Request cancellation'
                    : task.status === 'cancellation_requested'
                      ? 'Waiting for stop confirmation'
                      : 'Cancel task'}
                </Button>
              ) : null}
            </div>
          </div>
        )
      )}
    </Dialog>
  )
}

function ProposedEditPanel({
  task,
  proposedEdit,
  gitContext,
  foreignWorkspace,
  onArtifact,
  onPreviewDraft,
}: {
  task: Task
  proposedEdit: ProposedEdit
  gitContext: ResolvedGitContext | null
  foreignWorkspace: boolean
  onArtifact: (id: string) => void
  onPreviewDraft?: (preview: ProposedEditDraftPreview, task: Task) => void
}) {
  const [previewError, setPreviewError] = useState<Error | null>(null)
  const baseInput = task.manifest?.inputs.find(
    (input) =>
      !input.source_task_id &&
      input.path === proposedEdit.path &&
      input.sha256 === proposedEdit.base_sha256,
  )
  const baseArtifactQuery = useQuery({
    queryKey: ['artifact', baseInput?.artifact_id],
    queryFn: () => api<Artifact>(`/artifacts/${baseInput!.artifact_id}`),
    enabled: Boolean(baseInput?.artifact_id),
  })
  const previewDraft = useMutation({
    mutationFn: () =>
      post<ProposedEditDraftPreview>(`/tasks/${task.id}/proposed-edit/preview-draft`, {}),
    networkMode: 'always',
    retry: false,
    onMutate: () => setPreviewError(null),
    onSuccess: (result) => {
      onPreviewDraft?.(result, task)
    },
    onError: (error) => {
      setPreviewError(
        error instanceof Error ? error : new Error('Unable to create draft checkpoint.'),
      )
    },
  })
  const rangeLabel = formatCommentLines(proposedEdit)
  const baseContent = baseArtifactQuery.data?.content
  const proposedContent =
    baseContent !== undefined
      ? applySectionReplacement(
          baseContent,
          proposedEdit.line_start,
          proposedEdit.line_end,
          proposedEdit.replacement,
        )
      : undefined
  const baseFilename = proposedEdit.path.split('/').pop() || 'artifact.txt'
  const isStaleError =
    previewError instanceof ApiError && previewError.code === 'STALE_BASE_ARTIFACT'
  return (
    <section className="proposed-edit-panel" aria-label="Proposed section edit">
      <div className="proposed-edit-head">
        <h4>Proposed section edit</h4>
        <Badge tone="amber">Suggested edit — not published</Badge>
      </div>
      <div className="proposed-edit-meta">
        {baseInput ? (
          <button
            type="button"
            className="text-link"
            onClick={() => onArtifact(baseInput.artifact_id)}
          >
            <code>{proposedEdit.path}</code>
          </button>
        ) : (
          <code>{proposedEdit.path}</code>
        )}
        <Badge tone="blue">{rangeLabel}</Badge>
        <code className="muted">{proposedEdit.base_sha256.slice(0, 8)}</code>
      </div>
      <GitFileLinkBar
        gitContext={gitContext}
        path={proposedEdit.path}
        lineStart={proposedEdit.line_start}
        lineEnd={proposedEdit.line_end}
        compact
        showDirtyNote
        linkStyle="comment"
      />
      {proposedEdit.rationale && (
        <p className="proposed-edit-rationale">{proposedEdit.rationale}</p>
      )}
      {baseArtifactQuery.isPending ? (
        <Loading text="Loading frozen base artifact for diff…" />
      ) : baseArtifactQuery.error ? (
        <ErrorState
          error={baseArtifactQuery.error}
          retry={() => void baseArtifactQuery.refetch()}
        />
      ) : baseContent !== undefined && proposedContent !== undefined ? (
        <DiffViewer
          oldText={baseContent}
          newText={proposedContent}
          oldTitle={`c${task.checkpoint_sequence} · ${proposedEdit.path}`}
          newTitle="Proposed edit"
          downloads={{
            oldLabel: `Download c${task.checkpoint_sequence} base`,
            newLabel: 'Download proposed text',
            onDownloadOld: () =>
              downloadTextFile(`c${task.checkpoint_sequence}-${baseFilename}`, baseContent),
            onDownloadNew: () => downloadTextFile(`proposed-${baseFilename}`, proposedContent),
          }}
        />
      ) : null}
      {previewError && (
        <div className="inline-error" role="alert">
          <strong>
            {isStaleError
              ? 'Base file changed in a newer checkpoint'
              : 'Could not create draft checkpoint'}
          </strong>
          <p>{previewError.message}</p>
        </div>
      )}
      <div className="proposed-edit-actions">
        {foreignWorkspace ? (
          <Link className="text-link" to={`/explorations/${task.workspace_id}?task=${task.id}`}>
            Open this task in its own exploration to create a draft checkpoint{' '}
            <ArrowRight size={13} />
          </Link>
        ) : (
          <>
            <Button
              icon={GitCommitHorizontal}
              loading={previewDraft.isPending}
              onClick={() => previewDraft.mutate()}
            >
              Create draft checkpoint &amp; review…
            </Button>
            <span className="muted text-small">
              Creates an author-only draft for diff inspection; nothing is published until you
              confirm.
            </span>
          </>
        )}
      </div>
    </section>
  )
}

function ResultReviewForm({ task }: { task: Task }) {
  const [note, setNote] = useState(task.review_note ?? '')
  const [criteria, setCriteria] = useState<CriterionAssessment[]>(
    () =>
      task.manifest?.acceptance_criteria?.map((criterion) => ({
        criterion_id: criterion.id,
        status:
          task.latest_review?.criteria?.find((item) => item.criterion_id === criterion.id)
            ?.status ?? 'not_assessed',
        note:
          task.latest_review?.criteria?.find((item) => item.criterion_id === criterion.id)?.note ??
          '',
      })) ?? [],
  )
  const review = useAction(
    (status: string) =>
      post(
        `/tasks/${task.id}/review`,
        { status, note, criteria },
        { 'If-Match': String(task.version) },
      ),
    undefined,
    'Your version-bound assessment is recorded with this result.',
  )
  const update = (id: string, changes: Partial<CriterionAssessment>) => {
    setCriteria((current) =>
      current.map((item) => (item.criterion_id === id ? { ...item, ...changes } : item)),
    )
  }
  const allMet = criteria.every((criterion) => criterion.status === 'met')
  return (
    <div className="result-review-form">
      {criteria.map((criterion) => (
        <div className="criterion-assessment" key={criterion.criterion_id}>
          <Field
            label={`Assessment for ${criterion.criterion_id}`}
            hint={
              task.manifest?.acceptance_criteria?.find((item) => item.id === criterion.criterion_id)
                ?.description
            }
          >
            <select
              value={criterion.status}
              onChange={(event) =>
                update(criterion.criterion_id, {
                  status: event.target.value as CriterionAssessment['status'],
                })
              }
            >
              <option value="not_assessed">Not assessed</option>
              <option value="met">Met</option>
              <option value="not_met">Not met</option>
            </select>
          </Field>
          <Field label={`Evidence or rationale for ${criterion.criterion_id} (optional)`}>
            <textarea
              rows={2}
              maxLength={2000}
              value={criterion.note}
              onChange={(event) => update(criterion.criterion_id, { note: event.target.value })}
              placeholder="Reference the source or execution record behind your judgment."
            />
          </Field>
        </div>
      ))}
      <Field label="Review note (optional)">
        <textarea
          value={note}
          onChange={(event) => setNote(event.target.value)}
          rows={2}
          maxLength={4000}
          placeholder="What should the team know about this result?"
        />
      </Field>
      {!allMet && (
        <p className="muted text-small">
          Assess every criterion as met to accept, or request changes.
        </p>
      )}
      <div className="button-row">
        <Button
          variant="secondary"
          loading={review.isPending}
          onClick={() => review.mutate('changes_requested')}
        >
          Request changes
        </Button>
        <Button
          variant="secondary"
          icon={Check}
          loading={review.isPending}
          disabled={!allMet}
          onClick={() => review.mutate('accepted')}
        >
          Accept result
        </Button>
      </div>
    </div>
  )
}

export function HumanRequestDialog({
  request,
  state,
  onClose,
}: {
  request: WorkRequest
  state: WorkspaceState
  onClose: () => void
}) {
  const { me } = useApp()
  const toast = useToast()
  const [response, setResponse] = useState('')
  const [continueAgent, setContinueAgent] = useState(true)
  const [continuationNotice, setContinuationNotice] = useState<string | null>(null)
  const canContinue =
    request.actor_kind === 'agent' &&
    state.tasks.some((task) => task.id === request.task_id && task.status === 'succeeded')
  const answer = useAction(
    (outcome: string) =>
      post<WorkRequest & { continuation_notice?: string }>(`/requests/${request.id}/resolve`, {
        response,
        outcome,
        continue_agent: canContinue && continueAgent,
      }),
    (resolved) => {
      if (resolved.continuation_notice) {
        setContinuationNotice(resolved.continuation_notice)
        toast(resolved.continuation_notice)
      } else {
        toast('Your response is back in the shared thread.')
        onClose()
      }
    },
  )
  const cp = state.checkpoints.find((c) => c.id === request.checkpoint_id)
  return (
    <Dialog
      title={
        request.kind === 'decision' ? 'Your judgment belongs here.' : 'A clear question, for you.'
      }
      description={`From ${personName(request.actor_id, state.principals)} · based on c${cp?.sequence ?? '?'}`}
      onClose={onClose}
    >
      <div className="human-request">
        <Badge tone="amber">{request.kind} request</Badge>
        <h3>{request.title}</h3>
        <Markdown>{request.body}</Markdown>
        {continuationNotice ? (
          <>
            <div className="warning-callout" role="status">
              <p>{continuationNotice}</p>
            </div>
            <div className="dialog-actions">
              <Button onClick={onClose}>Done</Button>
            </div>
          </>
        ) : request.status === 'pending' && request.target_id === me.user.id ? (
          <>
            <Field
              label={request.kind === 'decision' ? 'Your decision & rationale' : 'Your response'}
            >
              <textarea
                autoFocus
                rows={5}
                required
                value={response}
                onChange={(e) => setResponse(e.target.value)}
                placeholder="A direct answer, with any context that matters…"
              />
            </Field>
            {canContinue && (
              <label className="checkbox-line">
                <input
                  type="checkbox"
                  checked={continueAgent}
                  onChange={(event) => setContinueAgent(event.target.checked)}
                />
                Return this answer to the agent as a new, bounded analysis task.
              </label>
            )}
            <div className="dialog-actions">
              <Button
                variant="secondary"
                disabled={!response.trim()}
                loading={answer.isPending}
                onClick={() => answer.mutate('declined')}
              >
                Decline with a note
              </Button>
              <Button
                icon={ArrowRight}
                disabled={!response.trim()}
                loading={answer.isPending}
                onClick={() => answer.mutate('answered')}
              >
                Share response
              </Button>
            </div>
          </>
        ) : request.response ? (
          <div className="response-panel">
            <h4>Recorded response</h4>
            <Markdown>{request.response}</Markdown>
          </div>
        ) : (
          <p className="muted">
            Waiting for {personName(request.target_id, state.principals)} to respond.
          </p>
        )}
      </div>
    </Dialog>
  )
}
