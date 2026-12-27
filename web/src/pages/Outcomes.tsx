import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  ClipboardList,
  Clock,
  Coins,
  Plus,
  ShieldAlert,
} from 'lucide-react'
import { api } from '../api'
import { Badge, Button, Empty, ErrorState, Loading } from '../components'
import { useApp } from '../context'
import { AgentAuditDialog } from './Team'
import type { FailureClass, OutcomeUsage, ProjectOutcomes } from '../types'

const FAILURE_CLASS_META: Record<FailureClass, { label: string; description: string }> = {
  model_budget: {
    label: 'Model / context budget',
    description: 'Output token limit, context budget, or maximum task runtime reached.',
  },
  model_error: {
    label: 'Model endpoint error',
    description: 'Upstream HTTP failure, timeout, unreachable endpoint, or invalid response.',
  },
  incomplete_ledger: {
    label: 'Incomplete objection ledger',
    description: 'Critique synthesis left an objection without a usable disposition after repair.',
  },
  acp_policy_violation: {
    label: 'ACP policy violation',
    description: 'Coding agent attempted a disallowed tool call or left unauthorized changes.',
  },
  acp_unsafe_inputs: {
    label: 'ACP unsafe inputs',
    description: 'Frozen checkpoint contained executable agent/hook/editor config paths.',
  },
  acp_inputs_too_large: {
    label: 'ACP inputs too large',
    description: 'Materialized inputs exceeded the frozen ACP input size ceiling.',
  },
  acp_auth_required: {
    label: 'ACP sign-in required',
    description: 'Coding-agent profile on the runner required local re-authentication.',
  },
  lease_reconciled: {
    label: 'Lease lost & reconciled',
    description: 'Runner stopped renewing its lease and an owner confirmed the outcome.',
  },
  cancelled: {
    label: 'Cancelled',
    description: 'Stopped by requester/owner or declined at approval.',
  },
  validation_failed: {
    label: 'Validation failed',
    description: 'Completed recipe reported a non-zero exit code (tests/checks failed).',
  },
  other: {
    label: 'Other failure',
    description: 'Runner failure such as input drift stop or an unclassified error.',
  },
}

const FAILURE_CLASS_ORDER = Object.keys(FAILURE_CLASS_META) as FailureClass[]

function formatDuration(seconds: number | null): string {
  if (seconds === null) return '—'
  if (seconds < 60) return `${seconds.toFixed(1)}s`
  if (seconds < 3600) return `${(seconds / 60).toFixed(1)}m`
  if (seconds < 86400) return `${(seconds / 3600).toFixed(1)}h`
  return `${(seconds / 86400).toFixed(1)}d`
}

function formatTokens(usage: OutcomeUsage): string {
  const prefix = usage.incomplete_usage ? '≥ ' : ''
  if (usage.input_tokens === null && usage.output_tokens === null) return 'Unreported'
  const inputPart =
    usage.input_tokens !== null
      ? `${prefix}${usage.input_tokens.toLocaleString()} in`
      : 'in unreported'
  const outputPart =
    usage.output_tokens !== null
      ? `${prefix}${usage.output_tokens.toLocaleString()} out`
      : 'out unreported'
  return `${inputPart} · ${outputPart}`
}

const MAX_SAFE_COST_USD = 1e12

function floorDecimalString(value: number, decimals: number): string {
  // Exact decimal-string truncation (handles scientific notation like 4e-7) so a ≥ lower bound
  // never rounds upward due to float scaling or epsilon nudges.
  const raw = value.toString().toLowerCase()
  const [coeff, expPart] = raw.split('e')
  const exp = expPart ? Number(expPart) : 0
  const [intRaw, fracRaw = ''] = coeff.split('.')
  const digits = `${intRaw}${fracRaw}`
  const point = intRaw.length + exp
  let intPart: string
  let fracPart: string
  if (point <= 0) {
    intPart = '0'
    fracPart = '0'.repeat(-point) + digits
  } else if (point >= digits.length) {
    intPart = digits + '0'.repeat(point - digits.length)
    fracPart = ''
  } else {
    intPart = digits.slice(0, point)
    fracPart = digits.slice(point)
  }
  intPart = intPart.replace(/^0+(?=\d)/, '') || '0'
  const truncatedFrac = fracPart.slice(0, decimals).padEnd(decimals, '0')
  return decimals > 0 ? `${intPart}.${truncatedFrac}` : intPart
}

function formatCost(usage: OutcomeUsage): string {
  if (usage.cost_usd === null) return 'Unreported'
  const cost = usage.cost_usd
  if (!Number.isFinite(cost) || cost < 0 || cost > MAX_SAFE_COST_USD) return 'Unreported'
  if (!usage.incomplete_usage) {
    if (cost > 0 && cost < 0.0001) return `$${cost.toPrecision(2)}`
    return `$${cost.toFixed(4)}`
  }
  if (cost <= 0) return '≥ $0.0000'
  const decimals = cost >= 0.0001 ? 4 : cost >= 0.000001 ? 6 : 8
  return `≥ $${floorDecimalString(cost, decimals)}`
}

export function OutcomesPage() {
  const { project, projectId, openNewProject } = useApp()
  const [days, setDays] = useState(30)
  const [workspaceId, setWorkspaceId] = useState('')
  const [auditAgent, setAuditAgent] = useState<
    { id: string; name: string; handle: string } | undefined
  >()

  const outcomes = useQuery({
    queryKey: ['project-outcomes', projectId, days, workspaceId],
    queryFn: () => {
      const params = new URLSearchParams({ days: String(days) })
      if (workspaceId) params.set('workspace_id', workspaceId)
      return api<ProjectOutcomes>(`/projects/${projectId}/outcomes?${params}`)
    },
    enabled: !!projectId,
    refetchInterval: 30000,
  })

  if (!projectId) {
    return (
      <Empty
        icon={BarChart3}
        title="Outcomes belong to a project."
        action={
          <Button icon={Plus} onClick={openNewProject}>
            Create a project
          </Button>
        }
      >
        Create a project to track accepted work, review turnaround, failure classes, and reported
        usage.
      </Empty>
    )
  }
  if (!project) return <Loading />

  const data = outcomes.data
  const failureEntries = data
    ? FAILURE_CLASS_ORDER.map((key) => ({
        key,
        count: data.failure_classes[key] ?? 0,
        ...FAILURE_CLASS_META[key],
      }))
    : []
  const totalFailures = failureEntries.reduce((sum, entry) => sum + entry.count, 0)
  const nonZeroFailures = failureEntries
    .filter((entry) => entry.count > 0)
    .sort((a, b) => b.count - a.count)

  return (
    <div className="page outcomes-page">
      <div className="page-heading">
        <div>
          <span className="eyebrow">{project.project.name}</span>
          <h1>Outcomes</h1>
          <p>
            Work completed, human review judgments, failure classes, and honest usage across
            explorations you can open. Outcomes come before volume.
          </p>
        </div>
        <div className="outcomes-controls">
          <label className="outcomes-select">
            <span>Tasks created</span>
            <select
              aria-label="Outcomes time window"
              value={days}
              onChange={(e) => setDays(Number(e.target.value))}
            >
              <option value={7}>Last 7 days</option>
              <option value={30}>Last 30 days</option>
              <option value={90}>Last 90 days</option>
              <option value={365}>Last 365 days</option>
            </select>
          </label>
          <label className="outcomes-select">
            <span>Exploration</span>
            <select
              aria-label="Filter outcomes by exploration"
              value={workspaceId}
              onChange={(e) => setWorkspaceId(e.target.value)}
            >
              <option value="">All visible explorations ({project.workspaces.length})</option>
              {project.workspaces.map((ws) => (
                <option key={ws.id} value={ws.id}>
                  {ws.title}
                </option>
              ))}
            </select>
          </label>
        </div>
      </div>

      {outcomes.isPending ? (
        <Loading text="Computing authorized outcomes…" />
      ) : outcomes.error ? (
        <ErrorState error={outcomes.error} retry={() => void outcomes.refetch()} />
      ) : data ? (
        <div className="outcomes-stack">
          <section className="outcomes-kpi-grid" aria-label="Primary outcome metrics">
            <article className="panel outcomes-kpi outcomes-kpi-ok">
              <div className="outcomes-kpi-label">
                <CheckCircle2 size={16} aria-hidden="true" />
                <span>Accepted</span>
              </div>
              <strong>{data.tasks.accepted}</strong>
              <small>
                {data.tasks.succeeded} succeeded · {data.tasks.awaiting_review} awaiting review ·{' '}
                {data.tasks.changes_requested} changes requested
              </small>
            </article>

            <article className="panel outcomes-kpi">
              <div className="outcomes-kpi-label">
                <AlertTriangle size={16} aria-hidden="true" />
                <span>Failed &amp; stopped</span>
              </div>
              <strong>{data.tasks.failed}</strong>
              <small>
                {data.tasks.cancelled} cancelled · {data.tasks.reconciling} reconciling ·{' '}
                {data.tasks.active} active ({data.tasks.total} total)
              </small>
            </article>

            <article className="panel outcomes-kpi">
              <div className="outcomes-kpi-label">
                <Clock size={16} aria-hidden="true" />
                <span>Median time to decision</span>
              </div>
              <strong>{formatDuration(data.median_time_to_decision_seconds)}</strong>
              <small>
                Attempts / finished task:{' '}
                {data.attempts_per_task !== null ? data.attempts_per_task.toFixed(2) : '—'}
              </small>
            </article>

            <article className="panel outcomes-kpi">
              <div className="outcomes-kpi-label">
                <Coins size={16} aria-hidden="true" />
                <span>Reported usage</span>
                {data.usage.incomplete_usage && <Badge tone="amber">Partial (≥)</Badge>}
              </div>
              <strong className="outcomes-usage-cost">{formatCost(data.usage)}</strong>
              <small>{formatTokens(data.usage)}</small>
            </article>
          </section>

          {data.usage.incomplete_usage && (
            <div className="outcomes-usage-note" role="note">
              <ShieldAlert size={17} aria-hidden="true" />
              <p>
                <strong>Usage is a lower bound (≥).</strong> {data.usage.unreported_tasks} completed
                or failed {data.usage.unreported_tasks === 1 ? 'task did' : 'tasks did'} not report
                token counts or pricing. Unreported work is never recorded as $0.
              </p>
            </div>
          )}

          <section className="panel outcomes-section" aria-labelledby="outcomes-failure-heading">
            <div className="outcomes-section-head">
              <div>
                <h2 id="outcomes-failure-heading">
                  Failure classes
                  <span className="heading-count">{totalFailures}</span>
                </h2>
                <p>
                  Tasks created in the last {data.window_days} days across{' '}
                  {data.visible_explorations} visible{' '}
                  {data.visible_explorations === 1 ? 'exploration' : 'explorations'}: deterministic
                  breakdown of failed, cancelled, reconciled, and validation-failed tasks.
                </p>
              </div>
            </div>
            {nonZeroFailures.length ? (
              <ul className="failure-class-list">
                {nonZeroFailures.map((entry) => {
                  const pct = totalFailures ? Math.round((entry.count / totalFailures) * 100) : 0
                  return (
                    <li key={entry.key} className="failure-class-row">
                      <div className="failure-class-head">
                        <div>
                          <strong>{entry.label}</strong>
                          <code className="failure-class-code">{entry.key}</code>
                        </div>
                        <span className="failure-class-count">
                          {entry.count} ({pct}%)
                        </span>
                      </div>
                      <p>{entry.description}</p>
                      <div className="failure-class-bar" aria-hidden="true">
                        <span style={{ width: `${Math.max(4, pct)}%` }} />
                      </div>
                    </li>
                  )
                })}
              </ul>
            ) : (
              <p className="outcomes-quiet">
                <CheckCircle2 size={16} aria-hidden="true" />
                No failures, cancellations, or failed validations recorded in this window.
              </p>
            )}
          </section>

          <section className="panel outcomes-section" aria-labelledby="outcomes-agents-heading">
            <div className="outcomes-section-head">
              <div>
                <h2 id="outcomes-agents-heading">
                  Outcomes by agent
                  <span className="heading-count">{data.by_agent.length}</span>
                </h2>
                <p>Computed strictly over explorations you can open.</p>
              </div>
            </div>
            {data.by_agent.length ? (
              <div className="outcomes-table-wrap">
                <table className="outcomes-table" aria-labelledby="outcomes-agents-heading">
                  <thead>
                    <tr>
                      <th scope="col">Agent</th>
                      <th scope="col">Accepted</th>
                      <th scope="col">Awaiting review</th>
                      <th scope="col">Changes</th>
                      <th scope="col">Failed</th>
                      <th scope="col">Cancelled</th>
                      <th scope="col">Attempts / task</th>
                      <th scope="col">Median decision</th>
                      <th scope="col">Reported usage</th>
                      <th scope="col">Audit</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.by_agent.map((row) => (
                      <tr key={row.agent_id}>
                        <th scope="row">
                          <strong>{row.name}</strong>
                          <small>
                            @{row.handle} · {row.execution_mode}
                          </small>
                        </th>
                        <td className="num">{row.tasks.accepted}</td>
                        <td className="num">{row.tasks.awaiting_review}</td>
                        <td className="num">{row.tasks.changes_requested}</td>
                        <td className="num">{row.tasks.failed}</td>
                        <td className="num">{row.tasks.cancelled}</td>
                        <td className="num">
                          {row.attempts_per_task !== null ? row.attempts_per_task.toFixed(2) : '—'}
                        </td>
                        <td className="num">
                          {formatDuration(row.median_time_to_decision_seconds)}
                        </td>
                        <td>
                          <div className="outcomes-table-usage">
                            <span>{formatCost(row.usage)}</span>
                            <small>{formatTokens(row.usage)}</small>
                          </div>
                        </td>
                        <td>
                          {row.can_audit ? (
                            <Button
                              variant="ghost"
                              icon={ClipboardList}
                              onClick={() =>
                                setAuditAgent({
                                  id: row.agent_id,
                                  name: row.name,
                                  handle: row.handle,
                                })
                              }
                            >
                              Audit
                            </Button>
                          ) : (
                            <span className="outcomes-unavailable">Former member&apos;s agent</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <Empty icon={BarChart3} title="No agents in this project yet.">
                Connect an agent in People &amp; agents to track its outcomes.
              </Empty>
            )}
          </section>
        </div>
      ) : null}

      {auditAgent && (
        <AgentAuditDialog agent={auditAgent} onClose={() => setAuditAgent(undefined)} />
      )}
    </div>
  )
}
