import { useState } from 'react'
import './research.css'
import { useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  Activity,
  Beaker,
  ChartScatter,
  GitCommitHorizontal,
  Link2,
  Plus,
  Server,
  ShieldCheck,
} from 'lucide-react'
import { api, fullDate, post, timeAgo } from '../api'
import {
  Badge,
  Button,
  Dialog,
  Empty,
  ErrorState,
  Field,
  Form,
  Loading,
  SectionHeading,
} from '../components'
import { onTabKey } from '../tabs'
import { useAction } from '../hooks'
import { useApp } from '../context'
import type { WorkspaceState } from '../types'
import {
  CampaignForm,
  CheckpointForm,
  DecisionForm,
  DefinitionForm,
  FigureForm,
  ImportForm,
  JsonDetails,
  PairingForm,
} from './Forms'
import { FigureViewer } from './Figure'
import { useResearchEvents } from './useResearchEvents'
import type { LiveState } from './useResearchEvents'
import { isFigure } from './types'
import type { Campaign, FacilityJob, Pairing, Publication, ResearchRun } from './types'

const views = ['figures', 'runs', 'definitions', 'connections'] as const
type View = (typeof views)[number]
const isView = (value: string | null): value is View =>
  !!value && (views as readonly string[]).includes(value)

// Definitions read in the order a scientist states a study: question, rules, methods, measures.
const kindGroups: [string, string][] = [
  ['problem', 'Problems'],
  ['contract', 'Experiment contracts'],
  ['candidate', 'Candidate methods'],
  ['metric', 'Metrics'],
  ['spec', 'Experiment specifications'],
  ['decision', 'Research decisions'],
  ['research_checkpoint', 'Research checkpoints'],
]

export function ResearchStudio({
  state,
  onTask,
}: {
  state: WorkspaceState
  onTask: (id: string) => void
}) {
  const live = useResearchEvents(state.workspace.id)
  const base = `/workspaces/${state.workspace.id}/research`
  const publications = useQuery({
    queryKey: ['research-publications', state.workspace.id],
    queryFn: () => api<Publication[]>(base + '/publications?limit=500'),
    refetchInterval: 5000,
  })
  const runs = useQuery({
    queryKey: ['research-runs', state.workspace.id],
    queryFn: () => api<ResearchRun[]>(base + '/runs?limit=200'),
    refetchInterval: 5000,
  })
  const campaigns = useQuery({
    queryKey: ['research-campaigns', state.workspace.id],
    queryFn: () => api<Campaign[]>(base + '/campaigns'),
    refetchInterval: 5000,
  })
  const pairings = useQuery({
    queryKey: ['research-pairings', state.workspace.id],
    queryFn: () => api<Pairing[]>(`/workspaces/${state.workspace.id}/pairings`),
    refetchInterval: 5000,
  })
  const jobs = useQuery({
    queryKey: ['research-jobs', state.workspace.id],
    queryFn: () => api<FacilityJob[]>(base + '/facility-jobs'),
    refetchInterval: 10000,
  })
  const error = publications.error || runs.error || campaigns.error || pairings.error || jobs.error
  if (error)
    return (
      <ErrorState
        error={error}
        retry={() => {
          void publications.refetch()
          void runs.refetch()
          void campaigns.refetch()
          void pairings.refetch()
          void jobs.refetch()
        }}
      />
    )
  if (!publications.data || !runs.data || !campaigns.data || !pairings.data || !jobs.data)
    return <Loading text="Opening the research state…" />
  return (
    // Keyed by exploration: its default view is chosen anew for each one.
    <ResearchViews
      key={state.workspace.id}
      state={state}
      onTask={onTask}
      live={live}
      records={publications.data}
      runs={runs.data}
      campaigns={campaigns.data}
      pairings={pairings.data}
      jobs={jobs.data}
    />
  )
}

function ResearchViews({
  state,
  onTask,
  live,
  records,
  runs,
  campaigns,
  pairings,
  jobs,
}: {
  state: WorkspaceState
  onTask: (id: string) => void
  live: LiveState
  records: Publication[]
  runs: ResearchRun[]
  campaigns: Campaign[]
  pairings: Pairing[]
  jobs: FacilityJob[]
}) {
  const { me } = useApp()
  const [params, setParams] = useSearchParams()
  const [modal, setModal] = useState('')
  const [revision, setRevision] = useState<Publication>()
  // Without an explicit choice, open on the evidence; a new space starts at its inputs.
  // The default is fixed when the view opens, so a first published figure does not move it.
  const [fallback] = useState<View>(() => (records.some(isFigure) ? 'figures' : 'definitions'))
  const requested = params.get('studio')
  const tab: View = isView(requested) ? requested : fallback
  const updateParams = (key: string, value?: string) =>
    setParams(
      (current) => {
        const next = new URLSearchParams(current)
        if (value) next.set(key, value)
        else next.delete(key)
        return next
      },
      { replace: true },
    )
  const inspect = (id?: string) => updateParams('research', id)
  const figures = records.filter(isFigure)
  const inputs = records.filter((p) => !['figure', 'result'].includes(p.kind))
  const groups = [
    ...kindGroups,
    ...[...new Set(inputs.map((p) => p.kind))]
      .filter((kind) => !kindGroups.some(([known]) => known === kind))
      .map((kind): [string, string] => [kind, kind.replaceAll('_', ' ')]),
  ]
    .map(([kind, label]) => ({ kind, label, items: inputs.filter((p) => p.kind === kind) }))
    .filter((group) => group.items.length)
  const activePairings = pairings.filter((p) => p.status === 'active' && !p.expired)
  const tabs = [
    { id: 'figures', label: 'Figures & discussion', count: figures.length },
    { id: 'runs', label: 'Runs & budgets', count: runs.length },
    { id: 'definitions', label: 'Inputs & decisions', count: inputs.length },
    { id: 'connections', label: 'Compute & facilities', count: activePairings.length },
  ]
  const close = () => {
    setModal('')
    setRevision(undefined)
  }
  return (
    <div className="research-studio">
      <div className="research-toolbar">
        <div
          className="segmented research-tabs"
          role="tablist"
          aria-label="Research views"
          onKeyDown={(event) =>
            onTabKey(
              event,
              tabs.map((t) => t.id),
              tab,
              (id) => updateParams('studio', id),
              'research-view',
            )
          }
        >
          {tabs.map((t) => (
            <button
              key={t.id}
              id={`research-view-${t.id}`}
              role="tab"
              aria-selected={tab === t.id}
              aria-controls="research-view-panel"
              tabIndex={tab === t.id ? 0 : -1}
              className={tab === t.id ? 'active' : ''}
              onClick={() => updateParams('studio', t.id)}
            >
              {t.label}
              <span className="research-tab-count">{t.count}</span>
            </button>
          ))}
        </div>
        <div className="research-actions">
          {/* Live updates are the normal state; only their loss needs attention. */}
          <span className="research-live" role="status">
            {live === 'offline' ? 'Live updates unavailable · refreshing every 5 s' : ''}
          </span>
          <Button
            variant="secondary"
            icon={ShieldCheck}
            onClick={() => setModal('decision')}
            disabled={!records.length}
          >
            Research decision
          </Button>
          <Button
            variant="secondary"
            icon={GitCommitHorizontal}
            onClick={() => setModal('checkpoint')}
            disabled={!records.length}
          >
            Research checkpoint
          </Button>
        </div>
      </div>
      <div role="tabpanel" id="research-view-panel" aria-labelledby={`research-view-${tab}`}>
        {tab === 'definitions' && (
          <section>
            <SectionHeading
              title="Inputs & decisions"
              action={
                <Button icon={Plus} variant="secondary" onClick={() => setModal('definition')}>
                  Publish definition
                </Button>
              }
            />
            {!inputs.length ? (
              <Empty icon={Beaker} title="Start from a computational question.">
                Publish the problem, the experiment contract, candidate methods and metrics, then
                freeze an experiment specification. <code>markov studio example</code> creates a
                complete, inspectable example.
              </Empty>
            ) : (
              groups.map((group) => (
                <div className="research-group" key={group.kind}>
                  <h3>
                    {group.label}
                    <span className="heading-count">{group.items.length}</span>
                  </h3>
                  <div className="research-publication-grid">
                    {group.items.map((p) => (
                      <button
                        className="panel research-publication-card"
                        key={p.id}
                        onClick={() => inspect(p.id)}
                      >
                        <h4>{p.title}</h4>
                        <div className="research-card-heading">
                          <small>
                            v{p.version} · {timeAgo(p.created_at)}
                          </small>
                          {p.possibly_stale ? (
                            <Badge tone="amber">Inputs superseded</Badge>
                          ) : p.confirmation ? (
                            <Badge tone="sage">Confirmed</Badge>
                          ) : (
                            <Badge>Published</Badge>
                          )}
                        </div>
                      </button>
                    ))}
                  </div>
                </div>
              ))
            )}
          </section>
        )}
        {tab === 'runs' && (
          <section>
            <SectionHeading
              title="Runs & budgets"
              action={
                <div className="research-actions">
                  <Button variant="secondary" onClick={() => setModal('import')}>
                    Import result
                  </Button>
                  <Button icon={Plus} onClick={() => setModal('campaign')}>
                    Plan campaign
                  </Button>
                </div>
              }
            />
            {campaigns.map((c) => (
              <CampaignCard key={c.id} campaign={c} userId={me.user.id} />
            ))}
            {runs.length ? (
              <RunTable
                runs={runs}
                records={records}
                onInspect={inspect}
                owner={me.user.id === state.workspace.owner_id}
                canControl={(run) =>
                  !jobs.some((job) => job.run_id === run.id) &&
                  (me.user.id === run.requester_id ||
                    campaigns.some(
                      (c) => c.owner_id === me.user.id && c.runs.some((r) => r.id === run.id),
                    ))
                }
              />
            ) : (
              <Empty icon={Activity} title="No scientific runs yet.">
                Plan bounded work or import existing output. A completed process, parsed metrics,
                scientific validity and human acceptance are recorded separately.
              </Empty>
            )}
          </section>
        )}
        {tab === 'figures' && (
          <section>
            <SectionHeading
              title="Figures & discussion"
              action={
                <Button icon={ChartScatter} variant="secondary" onClick={() => setModal('figure')}>
                  Create comparison
                </Button>
              }
            />
            {figures.length ? (
              figures.map((f) => (
                <FigureViewer
                  key={f.id}
                  figure={f}
                  state={state}
                  onInspect={inspect}
                  onTask={onTask}
                />
              ))
            ) : (
              <Empty icon={ChartScatter} title="Turn results into a shared comparison.">
                Publish a scatter or line figure with fixed metric versions, units and an explicit
                exclusion summary. Colleagues and agents can then discuss individual points.
              </Empty>
            )}
          </section>
        )}
        {tab === 'connections' && (
          <section>
            <SectionHeading
              title="Working copies & pairings"
              action={
                <Button icon={Link2} onClick={() => setModal('pairing')}>
                  Pair working copy
                </Button>
              }
            />
            <div className="research-publication-grid">
              {pairings.map((p) => (
                <PairingCard key={p.id} pairing={p} userId={me.user.id} />
              ))}
            </div>
            {!pairings.length && (
              <Empty icon={Link2} title="Connect your local or remote research copy.">
                Enroll a science or Slurm runner with the CLI, register an opaque working-copy
                reference, then preview and authorize its scope here.
              </Empty>
            )}
            <SectionHeading
              title="Facility jobs"
              eyebrow="OWNER-MANAGED · LIVE FACILITY VERIFICATION PENDING"
            />
            {jobs.map((job) => (
              <FacilityCard key={job.id} job={job} userId={me.user.id} />
            ))}
            {!jobs.length && (
              <p className="muted">
                No facility submissions. Use a reviewed facility profile and an approved campaign to
                enter the job lifecycle.
              </p>
            )}
          </section>
        )}
      </div>
      <p className="research-limits">
        This view shows up to 500 publications, 200 runs and 100 campaigns or jobs. The exploration
        export contains the complete authorized state.
      </p>
      {modal === 'definition' && (
        <DefinitionForm state={state} publications={records} initial={revision} onClose={close} />
      )}
      {modal === 'import' && <ImportForm state={state} publications={records} onClose={close} />}
      {modal === 'campaign' && (
        <CampaignForm state={state} publications={records} pairings={pairings} onClose={close} />
      )}
      {modal === 'figure' && <FigureForm state={state} publications={records} onClose={close} />}
      {modal === 'decision' && (
        <DecisionForm state={state} publications={records} onClose={close} />
      )}
      {modal === 'checkpoint' && (
        <CheckpointForm
          state={state}
          publications={records}
          campaigns={campaigns}
          onClose={close}
        />
      )}
      {modal === 'pairing' && <PairingForm state={state} onClose={close} />}
      {params.get('research') && (
        <PublicationInspector
          key={params.get('research')!}
          id={params.get('research')!}
          owner={me.user.id === state.workspace.owner_id}
          onClose={() => inspect()}
          onInspect={inspect}
          onRevise={(p) => {
            inspect()
            setRevision(p)
            setModal('definition')
          }}
        />
      )}
    </div>
  )
}

// Pause and Stop affect only runs that have not started; with none left they change nothing.
const startsMoreRuns = (campaign: Campaign) =>
  campaign.runs.some((run) => ['planned', 'ready'].includes(run.status))

function CampaignCard({ campaign: c, userId }: { campaign: Campaign; userId: string }) {
  const [approve, setApprove] = useState(false)
  const open = startsMoreRuns(c)
  const submit = useAction(
    () => post(`/research/campaigns/${c.id}/approve`, { manifest_sha256: c.manifest_sha256 }),
    () => setApprove(false),
    'Exact campaign approved and budgets reserved.',
  )
  const control = useAction((action: string) =>
    post(`/research/campaigns/${c.id}/${action}`, {}, { 'If-Match': String(c.version) }),
  )
  return (
    <article className="panel research-campaign">
      <div className="research-card-heading">
        <div>
          <h3>{c.title}</h3>
          <small>
            {c.runs.length} allocated runs · expires {fullDate(c.expires_at)}
          </small>
        </div>
        <Badge tone={c.status === 'proposed' ? 'amber' : 'neutral'}>{c.status}</Badge>
      </div>
      <div className="research-table-wrap">
        <table className="research-table">
          <caption>Unit-separated campaign budget</caption>
          <thead>
            <tr>
              <th>Unit</th>
              <th>Planned</th>
              <th>Reserved</th>
              <th>Actual</th>
              <th>Unknown</th>
              <th>Limit</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(c.budgets).map(([unit, b]) => (
              <tr key={unit}>
                <th>{unit}</th>
                <td>{b.planned.toPrecision(4)}</td>
                <td>{b.reserved.toPrecision(4)}</td>
                <td>{b.actual === null ? 'Unknown' : b.actual.toPrecision(4)}</td>
                <td>{b.unknown_runs} runs</td>
                <td>
                  {b.limit ?? 'Unbounded'}
                  {b.exceeded && <Badge tone="amber">Exceeded</Badge>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {c.stop_reason && <p className="muted">{c.stop_reason}</p>}
      {c.owner_id === userId && (
        <div className="research-actions">
          {c.status === 'proposed' && (
            <Button onClick={() => setApprove(true)}>Review & approve plan</Button>
          )}
          {open && ['active', 'paused'].includes(c.status) && (
            <Button
              variant="secondary"
              loading={control.isPending}
              onClick={() => control.mutate(c.status === 'active' ? 'pause' : 'resume')}
            >
              {c.status === 'active' ? 'Pause new runs' : 'Resume plan'}
            </Button>
          )}
          {(open || c.status === 'proposed') && c.status !== 'stopped' && (
            <Button
              variant="secondary"
              loading={control.isPending}
              onClick={() => control.mutate('stop')}
            >
              {c.status === 'proposed' ? 'Stop plan' : 'Stop new runs'}
            </Button>
          )}
        </div>
      )}
      <JsonDetails value={c.manifest} title="Frozen action manifest" />
      {approve && (
        <Dialog
          title="Approve this exact finite plan"
          description="Confirm scientific definitions in Inputs & decisions before execution. Authorization belongs to the pairing owner."
          onClose={() => setApprove(false)}
          wide
        >
          <pre
            className="research-preview"
            role="region"
            aria-label="Exact plan manifest"
            tabIndex={0}
          >
            {JSON.stringify(c.manifest, null, 2)}
          </pre>
          <p className="mono research-hash">{c.manifest_sha256}</p>
          {submit.error && (
            <p className="inline-error" role="alert">
              {submit.error.message}
            </p>
          )}
          <div className="dialog-actions">
            <Button loading={submit.isPending} onClick={() => submit.mutate()}>
              Approve exact plan
            </Button>
          </div>
        </Dialog>
      )}
    </article>
  )
}

const stateTones: Record<string, string> = {
  completed: 'sage',
  collected: 'sage',
  parsed: 'sage',
  valid: 'sage',
  accepted: 'sage',
  accepted_with_risk: 'amber',
  unknown: 'amber',
  not_observed: 'amber',
  running: 'blue',
  failed: 'red',
  invalid: 'red',
  unparsed: 'red',
  rejected: 'red',
}

const formatValue = (value: unknown) =>
  typeof value === 'number'
    ? Number.isInteger(value)
      ? value.toLocaleString()
      : value.toPrecision(3)
    : value === null || value === undefined
      ? 'not reported'
      : String(value)

function RunTable({
  runs,
  records,
  onInspect,
  owner,
  canControl,
}: {
  runs: ResearchRun[]
  records: Publication[]
  onInspect: (id: string) => void
  owner: boolean
  canControl: (run: ResearchRun) => boolean
}) {
  const byId = new Map(records.map((p) => [p.id, p]))
  return (
    <div className="research-table-wrap run-table-wrap">
      <table className="research-table run-table">
        <caption>
          Each state is recorded separately: a completed process is not a valid or accepted result.
        </caption>
        <thead>
          <tr>
            <th scope="col">Run</th>
            <th scope="col">Method</th>
            <th scope="col">Results</th>
            <th scope="col">Execution</th>
            <th scope="col">Collection</th>
            <th scope="col">Parsing</th>
            <th scope="col">Validity</th>
            <th scope="col">Human review</th>
            <th scope="col">Inspect</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => {
            const spec = byId.get(run.spec_id)
            const candidate = byId.get(String(spec?.content.candidate_id ?? ''))
            const result = run.result_id ? byId.get(run.result_id) : undefined
            const metrics = (result?.content.metrics ?? {}) as Record<string, unknown>
            return (
              <RunRow
                key={run.id}
                run={run}
                method={candidate?.title ?? spec?.title ?? 'Specification not shown'}
                results={Object.entries(metrics).map(([id, value]) => {
                  const metric = byId.get(id)
                  const unit = String(metric?.content.unit ?? '')
                  return {
                    id,
                    text: `${metric?.title ?? 'Metric'}: ${formatValue(value)}${unit && unit !== '1' ? ` ${unit}` : ''}`,
                  }
                })}
                onInspect={onInspect}
                owner={owner}
                canControl={canControl(run)}
              />
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function RunRow({
  run,
  method,
  results,
  onInspect,
  owner,
  canControl,
}: {
  run: ResearchRun
  method: string
  results: { id: string; text: string }[]
  onInspect: (id: string) => void
  owner: boolean
  canControl: boolean
}) {
  const [open, setOpen] = useState(false)
  const attempt = run.attempts.at(-1)
  return (
    <>
      <tr>
        <th scope="row">
          <span className="run-title">{run.title}</span>
          <small>
            {run.status.replaceAll('_', ' ')} · {run.attempts.length}{' '}
            {run.attempts.length === 1 ? 'attempt' : 'attempts'}
          </small>
        </th>
        <td className="run-method">{method}</td>
        <td>
          {results.length ? (
            <ul className="run-results">
              {results.map((line) => (
                <li key={line.id}>{line.text}</li>
              ))}
            </ul>
          ) : (
            <span className="muted">No parsed metrics</span>
          )}
        </td>
        {attempt ? (
          [
            attempt.execution_status,
            attempt.collection_status,
            attempt.parse_status,
            attempt.validity_status,
            attempt.review_status,
          ].map((value, i) => (
            <td key={i}>
              <Badge tone={stateTones[value] ?? 'neutral'}>{value.replaceAll('_', ' ')}</Badge>
            </td>
          ))
        ) : (
          <td colSpan={5} className="muted">
            No execution attempt has started.
          </td>
        )}
        <td>
          <span className="run-actions">
            <button
              className="text-link"
              aria-label={`Inspect the frozen spec of ${run.title}`}
              onClick={() => onInspect(run.spec_id)}
            >
              Spec
            </button>
            {run.result_id && (
              <button
                className="text-link"
                aria-label={`Inspect the raw result of ${run.title}`}
                onClick={() => onInspect(run.result_id!)}
              >
                Result
              </button>
            )}
            <button
              className="text-link"
              aria-expanded={open}
              aria-label={`${open ? 'Hide' : 'Show'} the attempt history of ${run.title}`}
              onClick={() => setOpen(!open)}
            >
              History
            </button>
          </span>
          <RunControls run={run} owner={owner} canControl={canControl} />
        </td>
      </tr>
      {open && (
        <tr className="run-detail-row">
          <td colSpan={9}>
            {attempt && (
              <p className="muted text-small">
                Latest attempt: {attempt.origin.replaceAll('_', ' ')} · {attempt.reason}
              </p>
            )}
            <JsonDetails value={run.attempts} title="Attempt history" />
          </td>
        </tr>
      )}
    </>
  )
}

function RunControls({
  run,
  owner,
  canControl,
}: {
  run: ResearchRun
  owner: boolean
  canControl: boolean
}) {
  const [dialog, setDialog] = useState('')
  const [note, setNote] = useState('')
  const [status, setStatus] = useState('accepted_with_risk')
  const cancel = useAction(() =>
    post(`/research/runs/${run.id}/cancel`, {}, { 'If-Match': String(run.version) }),
  )
  const submit = useAction(
    () =>
      post(
        `/research/runs/${run.id}/${dialog}`,
        dialog === 'assess'
          ? { status, result_id: run.result_id, note }
          : { outcome: status, note },
        { 'If-Match': String(run.version) },
      ),
    () => setDialog(''),
  )
  return (
    <>
      <div className="research-actions">
        {owner && run.result_id && (
          <Button
            variant="secondary"
            onClick={() => {
              setStatus('accepted_with_risk')
              setDialog('assess')
            }}
          >
            Review result
          </Button>
        )}
        {canControl && ['planned', 'ready', 'running'].includes(run.status) && (
          <Button variant="secondary" loading={cancel.isPending} onClick={() => cancel.mutate()}>
            Request run cancellation
          </Button>
        )}
        {canControl && run.status === 'reconciliation_required' && (
          <Button
            variant="secondary"
            onClick={() => {
              setStatus('failed')
              setDialog('reconcile')
            }}
          >
            Record reconciled outcome
          </Button>
        )}
      </div>
      {dialog && (
        <Dialog
          title={dialog === 'assess' ? 'Assess this exact result' : 'Reconcile the uncertain run'}
          onClose={() => setDialog('')}
        >
          <Form
            onSubmit={(e) => {
              e.preventDefault()
              submit.mutate()
            }}
          >
            <Field label="Recorded outcome">
              <select value={status} onChange={(e) => setStatus(e.target.value)}>
                {(dialog === 'assess'
                  ? ['accepted_with_risk', 'accepted', 'rejected']
                  : ['failed', 'cancelled']
                ).map((s) => (
                  <option key={s}>{s}</option>
                ))}
              </select>
            </Field>
            <Field label="Evidence and rationale">
              <textarea required value={note} onChange={(e) => setNote(e.target.value)} />
            </Field>
            <div className="dialog-actions">
              <Button type="submit" loading={submit.isPending}>
                Record human assessment
              </Button>
            </div>
          </Form>
        </Dialog>
      )}
    </>
  )
}

function PairingCard({ pairing: p, userId }: { pairing: Pairing; userId: string }) {
  const change = useAction((action: string) =>
    post(`/pairings/${p.id}/${action}`, {}, { 'If-Match': String(p.version) }),
  )
  return (
    <article className="panel research-pairing">
      <div className="research-card-heading">
        <h3>{p.label}</h3>
        <Badge tone={p.online ? 'sage' : 'amber'}>
          {p.online ? 'Endpoint online' : 'Endpoint offline'}
        </Badge>
      </div>
      <p>
        {p.status} · {p.expired ? 'expired' : `expires ${fullDate(p.expires_at)}`}
      </p>
      <p className="muted">
        Last heartbeat {timeAgo(p.last_seen)} · {p.manifest.profile.replaceAll('_', ' ')}
      </p>
      <div className="research-actions">
        {p.manifest.actions.map((a) => (
          <Badge key={a}>{a.replaceAll('_', ' ')}</Badge>
        ))}
      </div>
      {p.stop_requested_at && (
        <p className="muted">
          {p.stop_acknowledged_at
            ? 'Endpoint acknowledged stop.'
            : 'Stop requested; endpoint acknowledgement pending.'}
        </p>
      )}
      {p.owner_id === userId && p.status !== 'revoked' && (
        <div className="research-actions">
          <Button
            variant="secondary"
            loading={change.isPending}
            onClick={() => change.mutate(p.status === 'active' ? 'pause' : 'resume')}
          >
            {p.status === 'active' ? 'Pause pairing' : 'Resume pairing'}
          </Button>
          <Button
            variant="secondary"
            loading={change.isPending}
            onClick={() => change.mutate('revoke')}
          >
            Revoke pairing
          </Button>
        </div>
      )}
      <JsonDetails value={p.manifest} title="Authorized pairing scope" />
    </article>
  )
}

function FacilityCard({ job, userId }: { job: FacilityJob; userId: string }) {
  const [reconciling, setReconciling] = useState(false)
  const [outcome, setOutcome] = useState('failed')
  const [note, setNote] = useState('')
  const reconcile = useAction(
    () =>
      post(
        `/research/facility-jobs/${job.id}/reconcile`,
        { outcome, note },
        { 'If-Match': String(job.version) },
      ),
    () => setReconciling(false),
    'Facility outcome recorded as an owner reconciliation; usage remains explicit.',
  )
  const cancel = useAction(() =>
    post(
      `/research/facility-jobs/${job.id}/cancel-requests`,
      {},
      { 'If-Match': String(job.version) },
    ),
  )
  return (
    <article className="panel research-facility">
      <div className="research-card-heading">
        <h3>
          <Server size={18} /> {job.facility} / {job.cluster} ·{' '}
          {job.scheduler_id ?? 'Submission ID uncertain'}
        </h3>
        <Badge>{job.status}</Badge>
      </div>
      <p>
        Account {job.account} · raw state {job.raw_state || 'not observed'} · collection{' '}
        {job.collection_status}
      </p>
      <p className="muted">
        {job.observed_at
          ? `Last observed ${timeAgo(job.observed_at)}`
          : 'No scheduler observation yet'}
        {job.observation_stale && ' · monitoring stale; depends on the enrolled runner'}
      </p>
      {job.monitoring_error && <p className="warning-callout">{job.monitoring_error}</p>}
      {job.cancel_requested_at && (
        <p>
          {job.cancellation_confirmed
            ? 'Scheduler cancellation observed.'
            : 'Cancellation requested; awaiting scheduler confirmation.'}
        </p>
      )}
      {job.owner_id === userId &&
        !['completed', 'failed', 'cancelled'].includes(job.status) &&
        !job.cancel_requested_at && (
          <Button variant="secondary" onClick={() => cancel.mutate()} loading={cancel.isPending}>
            Request job cancellation
          </Button>
        )}
      <JsonDetails
        value={{ job_id: job.id, run_id: job.run_id, operation_id: job.operation_id }}
        title="Distinct operation, job and run identifiers"
      />
      {job.owner_id === userId && ['prepared', 'submitting', 'unknown'].includes(job.status) && (
        <Button variant="secondary" onClick={() => setReconciling(true)}>
          Reconcile facility operation
        </Button>
      )}
      {reconciling && (
        <Dialog
          title="Record a facility reconciliation"
          description="Check the operation at the facility, then record the outcome and evidence. This does not retry the job."
          onClose={() => setReconciling(false)}
        >
          <Form
            onSubmit={(e) => {
              e.preventDefault()
              reconcile.mutate()
            }}
          >
            <Field label="Facility outcome">
              <select value={outcome} onChange={(e) => setOutcome(e.target.value)}>
                <option value="failed">Failed / confirmed not submitted</option>
                <option value="cancelled">Cancellation confirmed at facility</option>
              </select>
            </Field>
            <Field label="Facility reconciliation evidence">
              <textarea required value={note} onChange={(e) => setNote(e.target.value)} />
            </Field>
            <div className="dialog-actions">
              <Button type="submit" loading={reconcile.isPending}>
                Record reconciled facility outcome
              </Button>
            </div>
          </Form>
        </Dialog>
      )}
    </article>
  )
}

function PublicationInspector({
  id,
  owner,
  onClose,
  onInspect,
  onRevise,
}: {
  id: string
  owner: boolean
  onClose: () => void
  onInspect: (id: string) => void
  onRevise: (p: Publication) => void
}) {
  const query = useQuery({
    queryKey: ['research-publication', id],
    queryFn: () => api<Publication>(`/research/publications/${id}`),
  })
  const [note, setNote] = useState('')
  const confirm = useAction(
    () => post(`/research/publications/${id}/confirm`, { sha256: query.data!.sha256, note }),
    undefined,
    'Exact scientific definition confirmed.',
  )
  const p = query.data
  const definition = p && ['problem', 'contract', 'candidate', 'metric', 'spec'].includes(p.kind)
  return (
    <Dialog
      title={p?.title ?? 'Research publication'}
      description={p ? `${p.kind} · v${p.version} · immutable publication` : undefined}
      onClose={onClose}
      wide
    >
      {query.isPending ? (
        <Loading />
      ) : query.error ? (
        <ErrorState error={query.error} />
      ) : (
        p && (
          <>
            {p.possibly_stale && (
              <p className="warning-callout">
                Possibly stale: an explicit upstream dependency has a newer published version.
              </p>
            )}
            <pre
              className="research-preview"
              role="region"
              aria-label="Published content"
              tabIndex={0}
            >
              {JSON.stringify(p.content, null, 2)}
            </pre>
            <p className="mono research-hash">sha256 {p.sha256}</p>
            <a
              className="button button-secondary"
              href={`/v1/research/publications/${p.id}/download`}
            >
              Download exact publication
            </a>
            {!!p.input_refs.length && (
              <section>
                <h4>Exact input references</h4>
                <div className="research-reference-list">
                  {p.input_refs.map((ref) =>
                    ref.kind === 'code_checkpoint' ? (
                      <a
                        key={ref.id}
                        className="text-link"
                        href={`/v1/checkpoints/${ref.id}/download.zip`}
                      >
                        Code checkpoint {ref.id.slice(0, 8)} · archive
                      </a>
                    ) : (
                      <button key={ref.id} className="text-link" onClick={() => onInspect(ref.id)}>
                        {ref.kind} {ref.id.slice(0, 8)} · v{ref.version}
                      </button>
                    ),
                  )}
                </div>
              </section>
            )}
            {typeof p.content.raw_artifact_id === 'string' && (
              <a
                className="button button-secondary"
                href={`/v1/artifacts/${p.content.raw_artifact_id}/download`}
              >
                Download original output
              </a>
            )}
            {definition && (
              <div className="research-actions">
                <Button variant="secondary" onClick={() => onRevise(p)}>
                  Create definition revision
                </Button>
                {p.confirmation && <Badge tone="sage">Definition confirmed</Badge>}
              </div>
            )}
            {definition && owner && !p.confirmation && (
              <Form
                onSubmit={(e) => {
                  e.preventDefault()
                  confirm.mutate()
                }}
              >
                <Field label="Scientific confirmation rationale">
                  <textarea
                    required
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    placeholder="Confirm applicability, units, reference and the intended validation scope."
                  />
                </Field>
                <div className="dialog-actions">
                  <Button type="submit" loading={confirm.isPending}>
                    Confirm exact definition
                  </Button>
                </div>
              </Form>
            )}
          </>
        )
      )}
    </Dialog>
  )
}
