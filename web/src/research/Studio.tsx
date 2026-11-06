import { useState } from 'react'
import './research.css'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  Activity,
  ArrowRight,
  Beaker,
  ChartScatter,
  FileJson2,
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
import { isFigure } from './types'
import type { Campaign, FacilityJob, Pairing, Publication, ResearchRun } from './types'

export function ResearchSpacesPage() {
  const { project, openNewExploration } = useApp()
  return (
    <div className="page">
      <div className="page-heading">
        <div>
          <div className="eyebrow">MARKOVSTUDIO / RESEARCH PREVIEW</div>
          <h1>Research, together.</h1>
          <p>Connect experimental inputs, compute, figures and the next team decision.</p>
        </div>
        <Button icon={Plus} onClick={openNewExploration}>
          New research space
        </Button>
      </div>
      <div className="research-intro">
        <Beaker size={26} />
        <div>
          <h2>A shared state the next researcher can continue.</h2>
          <p>
            Use your existing project audience and independent agents. Pair a local or remote
            runner, freeze an experiment, and discuss its results in context.
          </p>
          <code>markov studio example --help</code>
        </div>
      </div>
      <div className="research-space-grid">
        {project?.workspaces.map((w) => (
          <Link
            className="panel research-space-card"
            key={w.id}
            to={`/explorations/${w.id}?tab=research`}
          >
            <Beaker size={22} />
            <h3>{w.title}</h3>
            <p>{w.goal}</p>
            <span>
              Open research studio <ArrowRight size={14} />
            </span>
          </Link>
        ))}
      </div>
      {!project?.workspaces.length && (
        <Empty
          title="Give your research a shared space."
          action={<Button onClick={openNewExploration}>Create research space</Button>}
        >
          Publish exact inputs, then bring your collaborators and execution endpoints.
        </Empty>
      )}
    </div>
  )
}

export function ResearchStudio({
  state,
  onTask,
}: {
  state: WorkspaceState
  onTask: (id: string) => void
}) {
  const { me } = useApp()
  const eventConnected = useResearchEvents(state.workspace.id)
  const [params, setParams] = useSearchParams()
  const [tab, setTab] = useState(params.get('studio') === 'runs' ? 'runs' : 'definitions')
  const [modal, setModal] = useState('')
  const [revision, setRevision] = useState<Publication>()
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
  const inspect = (id?: string) =>
    setParams(
      (current) => {
        const next = new URLSearchParams(current)
        if (id) next.set('research', id)
        else next.delete('research')
        return next
      },
      { replace: true },
    )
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
  const records = publications.data
  const figures = records.filter(isFigure)
  const close = () => {
    setModal('')
    setRevision(undefined)
  }
  return (
    <div className="research-studio">
      <p className="research-limits" role="status">
        {eventConnected
          ? 'Live research events connected'
          : 'Reconnecting live events · snapshot refresh remains available'}
      </p>
      <SectionHeading
        title="Computational research studio"
        eyebrow="MARKOVSTUDIO v0.2 PREVIEW"
        action={
          <div className="research-actions">
            <Button
              variant="secondary"
              icon={ShieldCheck}
              onClick={() => setModal('decision')}
              disabled={!records.length}
            >
              Research decision
            </Button>
            <Button
              icon={GitCommitHorizontal}
              onClick={() => setModal('checkpoint')}
              disabled={!records.length}
            >
              Research checkpoint
            </Button>
          </div>
        }
      />
      <div className="research-summary">
        {[
          {
            value: records.filter((p) =>
              ['problem', 'candidate', 'spec', 'contract', 'metric'].includes(p.kind),
            ).length,
            label: 'Versioned definitions',
            icon: FileJson2,
          },
          { value: runs.data.length, label: 'Scientific runs', icon: Beaker },
          { value: figures.length, label: 'Published figures', icon: ChartScatter },
          {
            value: pairings.data.filter((p) => p.status === 'active' && !p.expired).length,
            label: 'Active pairings',
            icon: Link2,
          },
        ].map((item) => (
          <div key={item.label}>
            <item.icon size={20} />
            <strong>{item.value}</strong>
            <span>{item.label}</span>
          </div>
        ))}
      </div>
      <div className="segmented research-tabs" role="tablist" aria-label="Research studio views">
        {[
          { id: 'definitions', label: 'Inputs & decisions' },
          { id: 'runs', label: 'Runs & budgets' },
          { id: 'figures', label: 'Figures & discussion' },
          { id: 'connections', label: 'Connections & facilities' },
        ].map((t) => (
          <button
            key={t.id}
            role="tab"
            aria-selected={tab === t.id}
            className={tab === t.id ? 'active' : ''}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>
      {tab === 'definitions' && (
        <section>
          <SectionHeading
            title="Fixed inputs. Explainable decisions."
            action={
              <Button icon={Plus} variant="secondary" onClick={() => setModal('definition')}>
                Publish definition
              </Button>
            }
          />
          {!records.length ? (
            <Empty icon={Beaker} title="Start from a computational question.">
              Publish a problem, contract, candidate and metrics, then freeze an experiment
              specification. The CLI numerical example provides an inspectable starting point.
            </Empty>
          ) : (
            <div className="research-publication-grid">
              {records
                .filter((p) => !['figure', 'result'].includes(p.kind))
                .map((p) => (
                  <button
                    className="panel research-publication-card"
                    key={p.id}
                    onClick={() => inspect(p.id)}
                  >
                    <div className="research-card-heading">
                      <Badge>{p.kind.replaceAll('_', ' ')}</Badge>
                      <Badge>v{p.version}</Badge>
                    </div>
                    <h3>{p.title}</h3>
                    <code>{p.sha256.slice(0, 20)}…</code>
                    <div className="research-card-heading">
                      <small>{timeAgo(p.created_at)}</small>
                      {p.possibly_stale ? (
                        <Badge tone="amber">Inputs superseded</Badge>
                      ) : p.confirmation ? (
                        <Badge tone="sage">Definition confirmed</Badge>
                      ) : (
                        <Badge>Published</Badge>
                      )}
                    </div>
                  </button>
                ))}
            </div>
          )}
        </section>
      )}
      {tab === 'runs' && (
        <section>
          <SectionHeading
            title="Finite plans, visible outcomes"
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
          {campaigns.data.map((c) => (
            <CampaignCard key={c.id} campaign={c} userId={me.user.id} />
          ))}
          <div className="research-run-grid">
            {runs.data.map((run) => (
              <RunCard
                key={run.id}
                run={run}
                onInspect={inspect}
                owner={me.user.id === state.workspace.owner_id}
                canControl={
                  !jobs.data!.some((job) => job.run_id === run.id) &&
                  (me.user.id === run.requester_id ||
                    campaigns.data!.some(
                      (c) => c.owner_id === me.user.id && c.runs.some((r) => r.id === run.id),
                    ))
                }
              />
            ))}
          </div>
          {!runs.data.length && (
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
            title="Ask directly on the evidence"
            action={
              <Button icon={ChartScatter} onClick={() => setModal('figure')}>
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
              exclusion summary.
            </Empty>
          )}
        </section>
      )}
      {tab === 'connections' && (
        <section>
          <SectionHeading
            title="One space, independent execution endpoints"
            action={
              <Button icon={Link2} onClick={() => setModal('pairing')}>
                Pair working copy
              </Button>
            }
          />
          <div className="research-publication-grid">
            {pairings.data.map((p) => (
              <PairingCard key={p.id} pairing={p} userId={me.user.id} />
            ))}
          </div>
          {!pairings.data.length && (
            <Empty icon={Link2} title="Connect your local or remote research copy.">
              Enroll a science or Slurm runner with the CLI, register an opaque working-copy
              reference, then preview and authorize its scope here.
            </Empty>
          )}
          <SectionHeading
            title="Facility jobs"
            eyebrow="OWNER-MANAGED · LIVE FACILITY VERIFICATION PENDING"
          />
          {jobs.data.map((job) => (
            <FacilityCard key={job.id} job={job} userId={me.user.id} />
          ))}
          {!jobs.data.length && (
            <p className="muted">
              No facility submissions. Use a reviewed facility profile and an approved campaign to
              enter the job lifecycle.
            </p>
          )}
        </section>
      )}
      <p className="research-limits">
        View limits: 500 publications, 200 runs, 100 campaigns/jobs. Full authorized state is
        available in the exploration export.
      </p>
      {modal === 'definition' && (
        <DefinitionForm state={state} publications={records} initial={revision} onClose={close} />
      )}
      {modal === 'import' && <ImportForm state={state} publications={records} onClose={close} />}
      {modal === 'campaign' && (
        <CampaignForm
          state={state}
          publications={records}
          pairings={pairings.data}
          onClose={close}
        />
      )}
      {modal === 'figure' && <FigureForm state={state} publications={records} onClose={close} />}
      {modal === 'decision' && (
        <DecisionForm state={state} publications={records} onClose={close} />
      )}
      {modal === 'checkpoint' && (
        <CheckpointForm
          state={state}
          publications={records}
          campaigns={campaigns.data}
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

function CampaignCard({ campaign: c, userId }: { campaign: Campaign; userId: string }) {
  const [approve, setApprove] = useState(false)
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
          {['active', 'paused'].includes(c.status) && (
            <Button
              variant="secondary"
              loading={control.isPending}
              onClick={() => control.mutate(c.status === 'active' ? 'pause' : 'resume')}
            >
              {c.status === 'active' ? 'Pause new runs' : 'Resume plan'}
            </Button>
          )}
          {c.status !== 'stopped' && (
            <Button
              variant="secondary"
              loading={control.isPending}
              onClick={() => control.mutate('stop')}
            >
              Stop new runs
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
          <pre className="research-preview">{JSON.stringify(c.manifest, null, 2)}</pre>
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

function RunCard({
  run,
  onInspect,
  owner,
  canControl,
}: {
  run: ResearchRun
  onInspect: (id: string) => void
  owner: boolean
  canControl: boolean
}) {
  const attempt = run.attempts.at(-1)
  return (
    <article className="panel research-run">
      <div className="research-card-heading">
        <h3>{run.title}</h3>
        <Badge>{run.status.replaceAll('_', ' ')}</Badge>
      </div>
      <div className="research-evidence-strip">
        {attempt ? (
          [
            ['Execution', attempt.execution_status],
            ['Collection', attempt.collection_status],
            ['Parsing', attempt.parse_status],
            ['Validity', attempt.validity_status],
            ['Human', attempt.review_status],
          ].map(([label, value]) => (
            <span key={label}>
              <small>{label}</small>
              <b>{value.replaceAll('_', ' ')}</b>
            </span>
          ))
        ) : (
          <p className="muted">No execution attempt has started.</p>
        )}
      </div>
      <div className="research-actions">
        <Button variant="secondary" onClick={() => onInspect(run.spec_id)}>
          Inspect frozen spec
        </Button>
        {run.result_id && (
          <Button variant="secondary" onClick={() => onInspect(run.result_id!)}>
            Inspect raw result
          </Button>
        )}
      </div>
      {attempt && (
        <p className="muted text-small">
          {run.attempts.length} attempt(s) · {attempt.origin.replaceAll('_', ' ')} ·{' '}
          {attempt.reason}
        </p>
      )}
      <RunControls run={run} owner={owner} canControl={canControl} />
      <JsonDetails value={run.attempts} title="Attempt history" />
    </article>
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
            <pre className="research-preview">{JSON.stringify(p.content, null, 2)}</pre>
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
